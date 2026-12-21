"""Source-bound document, section and field titles. Never synthesize a title from prose."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

from .parsers import Parsed, _plain

MAX_TITLE = 150
SCHEMA = """
CREATE TABLE IF NOT EXISTS titles(
    asset_id TEXT NOT NULL, kind TEXT NOT NULL, line INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT NOT NULL, breadcrumb TEXT NOT NULL,
    text_hash TEXT NOT NULL, PRIMARY KEY(asset_id,kind,line,label)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS titles_hash ON titles(text_hash)
"""


def clean(s: str) -> str:
    """Normalize presentation, preserving case, SKU punctuation and measurement symbols."""
    s = unicodedata.normalize("NFC", s)
    return " ".join("".join(c for c in s if unicodedata.category(c) != "Cf").split())[:MAX_TITLE]


def hash_label(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Title:
    kind: str
    line: int
    label: str
    source: str
    breadcrumb: str = ""

    def record(self, sid):
        return (
            sid,
            self.kind,
            self.line,
            self.label,
            self.source,
            self.breadcrumb,
            hash_label(self.label),
        )


def document(asset: dict, parsed: Parsed) -> Title:
    # Only use explicit titles, trusted heading syntax or metadata. No first-paragraph fallback.
    declared = clean(_plain(asset.get("title") or ""))
    if declared:
        return Title("document", 0, declared, "metadata")
    for line, level, name in parsed.headings:
        if level == 1 and (label := clean(name)):
            return Title("document", line, label, "h1")
    for source in ("product", "subject", "sku"):
        if label := clean(asset.get(source) or ""):
            return Title("document", 0, label, source)
    stem = clean(PurePosixPath(asset.get("path") or "").stem)
    if stem:
        return Title("document", 0, stem, "filename")
    return Title("document", 0, "未命名文档", "fallback")


def derive(asset: dict, parsed: Parsed):
    """A heading belongs to its own line and subsequent lines until the next heading."""
    root = document(asset, parsed)
    yield root
    parents = []
    for line, level, name in parsed.headings:
        while parents and parents[-1][0] >= level:
            parents.pop()
        label = clean(name)
        if not label:
            continue
        # Keep even a repeated H1 as a boundary. Embedding storage deduplicates by text.
        path = [text for _, text in parents if text != root.label]
        if label != root.label:
            path.append(label)
        parents.append((level, label))
        yield Title("section", line, label, f"h{level}", " › ".join(path))
    # The printed row/column heading is the title. Never include the value, unit
    # column, row's condition or comparison product. One anchor per label and line.
    seen = set()
    for f in parsed.facts:
        label = clean(f.attribute)
        key = (f.line, label)
        if label and key not in seen:
            seen.add(key)
            yield Title("field", f.line, label, "attribute")


def publish(db, asset, parsed):
    roots = iter(derive(asset, parsed))
    root = next(roots)
    sid = asset["asset_id"]
    db.execute("INSERT INTO titles VALUES(?,?,?,?,?,?,?)", root.record(sid))
    db.executemany("INSERT INTO titles VALUES(?,?,?,?,?,?,?)", (t.record(sid) for t in roots))
    return root


def valid(db, asset_ids, *, exact=False):
    """A damaged title catalog must not be promoted as a complete index."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='titles'").fetchone():
        return False
    expected = set(asset_ids)
    roots = set()
    for sid, kind, line, name, source, checksum, lines in db.execute(
        """WITH sizes AS MATERIALIZED (
            SELECT asset_id,length(text)-length(replace(text,char(10),''))+1 AS n FROM extracted
        )
        SELECT t.asset_id,kind,line,label,source,text_hash,n FROM titles t
        LEFT JOIN sizes USING(asset_id)"""
    ):
        if sid not in expected:
            if exact:
                return False
            continue
        if not name or len(name) > MAX_TITLE or checksum != hash_label(name) or not lines:
            return False
        if kind == "document":
            if sid in roots or not 0 <= line <= lines or (source == "h1") != bool(line):
                return False
            roots.add(sid)
        elif kind not in ("section", "field") or not 1 <= line <= lines:
            return False
    return roots == expected


def at(db, row):
    """Resolve a result on its immutable asset, independently of display and download rights."""
    cite = row["citation"]
    sid, line = cite["asset_id"], cite["line_start"]
    doc = db.execute(
        "SELECT label,source,line FROM titles WHERE asset_id=? AND kind='document'", (sid,)
    ).fetchone()
    if not doc:
        raise ValueError("Missing document title")
    section = db.execute(
        """SELECT label,breadcrumb,line FROM titles WHERE asset_id=? AND kind='section'
        AND line<=? ORDER BY line DESC LIMIT 1""",
        (sid, line),
    ).fetchone()
    info = {"document": doc[0], "source": doc[1]}
    if doc[2]:
        info["document_line"] = doc[2]
    if section and section[1]:
        info.update(section=section[1], section_line=section[2])
    if row.get("attribute"):
        info.update(field=clean(row["attribute"]))
    return info


def label(info: dict) -> str:
    return " › ".join(dict.fromkeys(info[k] for k in ("document", "section", "field") if info.get(k)))


def score(db, query, results, tokenize):
    """Return comparable query coverage, separate from BM25 and any probabilistic model."""
    words = tuple(dict.fromkeys(tokenize(query)))[:48]

    def fraction(text):
        if not words:
            return 0.0
        present = set(tokenize(text))
        return round(sum(term in present for term in words) / len(words), 6)

    for row in results:
        info = at(db, row)
        title = label(info)
        row.update(title=title, title_source=info)
        # Coverage counts distinct query terms. Term repetitions never produce a score above 1.
        # A structured fact's value and conditions are content. Its attribute is the field title.
        if row["type"] == "fact":
            content = " ".join(row.get(k) or "" for k in ("value", "unit", "condition"))
        else:
            content = row.get("snippet") or ""
        scores = row.setdefault("scores", {})
        scores.update(title=fraction(title), content=fraction(content))


# Reject data that must not be used as public model input. The primary boundary
# remains the explicit collection allowlist and source/ACL checks at each request.
_PRIVATE = re.compile(
    r"(?i)(?:\b(?:https?://|www\.|sk-[\w-]{12}|kb_[a-z0-9_-]{20}|bearer\s+\S+)"
    r"|-----BEGIN|(?:passw(?:or)?d|api[_ -]?key|token|secret)\s*[:=]|(?:密码|密钥)\s*[:：=]"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:^|\D)(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01])|127\.0)\.\d+\.\d+\b)"
)


def public_text(text: str) -> bool:
    return not _PRIVATE.search(text) and all(ch in "\t\n\r" or ord(ch) >= 32 for ch in text)
