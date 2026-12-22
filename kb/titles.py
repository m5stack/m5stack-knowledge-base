"""Source-bound document, section and field titles. Never synthesize a title from prose."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote

from .parsers import Parsed, _plain

MAX_TITLE = 150
SCHEMA = """
CREATE TABLE IF NOT EXISTS titles(
    asset_id TEXT NOT NULL, kind TEXT NOT NULL, line INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT NOT NULL, breadcrumb TEXT NOT NULL,
    text_hash TEXT NOT NULL, PRIMARY KEY(asset_id,kind,line,label)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS titles_hash ON titles(text_hash);
CREATE TABLE IF NOT EXISTS title_seals(
    asset_id TEXT PRIMARY KEY, checksum TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS table_headers(
    asset_id TEXT NOT NULL, line INTEGER NOT NULL, header_line INTEGER NOT NULL,
    PRIMARY KEY(asset_id,line)
) WITHOUT ROWID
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


def body(snippet, starts_with_heading):
    """Strip only a recognized heading for scoring. The cited snippet stays intact."""
    if starts_with_heading:
        return re.sub(r"^#{1,6}[ \t]+[^\n]*(?:\n|$)", "", snippet, count=1)
    return snippet


def split_field(snippet, label):
    """Only split an exact printed first cell. Never split arbitrary prose or conditions."""
    if label:
        first, separator, value = snippet.lstrip().removeprefix("|").partition("|")
        if separator and first.strip() == label:
            return label, value
    return "", snippet


def _seal(rows, headers):
    return hash_label(
        json.dumps((sorted(rows), sorted(headers)), ensure_ascii=False, separators=(",", ":"))
    )


def publish(db, asset, parsed):
    roots = iter(derive(asset, parsed))
    root = next(roots)
    sid = asset["asset_id"]
    rows = [root.record(sid), *(t.record(sid) for t in roots)]
    headers = [(sid, n, h) for n, h in parsed.table_headers.items()]
    db.executemany("INSERT INTO titles VALUES(?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO table_headers VALUES(?,?,?)", headers)
    db.execute("INSERT INTO title_seals VALUES(?,?)", (sid, _seal(rows, headers)))
    return root


def valid(db, asset_ids, *, exact=False, sealed=True):
    """A damaged title catalog must not be promoted as a complete index."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='titles'").fetchone():
        return False
    expected = set(asset_ids)
    # Exact validation must see stray rows. For a subset, restrict both sides
    # before SQLite counts lines or returns titles. ?1 reuses one bound ID list.
    scope = "" if exact else " WHERE asset_id IN (SELECT value FROM json_each(?1))"
    params = () if exact else (json.dumps(sorted(expected)),)
    roots = set()
    records = {}
    bounds = {}
    for sid, kind, line, name, source, breadcrumb, checksum, lines in db.execute(
        f"""WITH sizes AS MATERIALIZED (
            SELECT asset_id,length(text)-length(replace(text,char(10),''))+1 AS n FROM extracted{scope}
        )
        SELECT t.asset_id,kind,line,label,source,breadcrumb,text_hash,n FROM titles t
        LEFT JOIN sizes USING(asset_id){scope}""",
        params,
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
        records.setdefault(sid, []).append((sid, kind, line, name, source, breadcrumb, checksum))
        bounds[sid] = lines
    if roots != expected or not sealed:
        return roots == expected
    headers = {}
    for sid, line, first in db.execute("SELECT * FROM table_headers" + scope, params):
        if sid not in expected:
            if exact:
                return False
            continue
        if not 1 <= first < line <= bounds[sid]:
            return False
        headers.setdefault(sid, []).append((sid, line, first))
    checksums = dict(db.execute("SELECT * FROM title_seals" + scope, params))
    if exact and set(checksums) != expected:
        return False
    return all(checksums.get(sid) == _seal(records[sid], headers.get(sid, [])) for sid in expected)


def at(db, row):
    """Resolve a result on its immutable asset, independently of display and download rights."""
    cite = row["citation"]
    sid, line = cite["asset_id"], cite["line_start"]
    doc = db.execute(
        "SELECT label,source,line FROM titles WHERE asset_id=? AND kind='document'", (sid,)
    ).fetchone()
    if not doc:
        raise sqlite3.DatabaseError("Missing document title")
    section = db.execute(
        """SELECT label,breadcrumb,line FROM titles WHERE asset_id=? AND kind='section'
        AND line<=? ORDER BY line DESC LIMIT 1""",
        (sid, line),
    ).fetchone()
    info = {"document": doc[0], "source": doc[1]}
    if doc[2]:
        info["document_line"] = doc[2]
    if section:
        info["section_line"] = section[2]
        if section[1]:
            info.update(section=section[1])
    field = row.get("attribute") or row.get("field_title")
    if not field and cite["line_end"] == line:
        anchor = db.execute(
            "SELECT label FROM titles WHERE asset_id=? AND kind='field' AND line=? LIMIT 1", (sid, line)
        ).fetchone()
        if anchor:
            field = split_field(row.get("snippet", ""), anchor[0])[0]
    if field:
        info.update(field=clean(field))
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
            text = body(
                row.get("snippet") or "", info.get("section_line") == row["citation"]["line_start"]
            )
            _, content = split_field(text, info.get("field"))
        scores = row.setdefault("scores", {})
        scores.update(title=fraction(title), content=fraction(content))


# Reject data that must not be used as public model input. The primary boundary
# remains the explicit collection allowlist and source/ACL checks at each request.
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.IGNORECASE)
_PRIVATE = re.compile(
    r"(?i)(?:https?://|www\.|sk-[a-z0-9_-]{12}|kb_[a-z0-9_-]{20}|(?:bearer|authorization)\s+\S+"
    r"|(?:gh[pousr]_|glpat-|github_pat_|hf_|xox[baprs]-)[a-z0-9._-]{10,}"
    r"|-----BEGIN|\[REDACTED\]"
    r"|(?:passw(?:or)?d|passphrase|(?:api|private)[_ -]?key|access[_ -]?key(?:[_ -]?id)?"
    r"|token|secret|authorization|cookie|credential|session[_ -]?id|pwd|psk)['\"]?\s*[:=]"
    r"|--(?:password|token|api-key|secret|user)\s+\S+"
    r"|(?:密码|密钥|秘钥|口令|凭据|凭证|令牌|订阅码)\s*(?:[:=]|是|为)"
    r"|(?<!\d)(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01])|127\.\d+|169\.254)\.\d+\.\d+(?!\d)"
    r"|(?<![\da-f])(?:f[cd][\da-f]{2}|fe[89ab][\da-f]):[\da-f:]*:"
    r"|(?:\.local(?:domain)?|(?<![a-z\d])localhost)(?![a-z\d_-])"
    r"|(?:ssh|scp)\s+[^@\s]+@|(?:/Users/|/home/|[a-z]:\\Users\\|(?:ssh|file|socks5?|ftp|wss?)://))"
)
_ESCAPE = re.compile(r"%[a-fA-F0-9]{2}")


def public_text(text: str) -> bool:
    # Unicode word boundaries do not separate Latin credential prefixes from CJK.
    normalized = unicodedata.normalize("NFKC", text)
    # Check what a configuration editor or URL decoder would display as well
    # as the literal input. Never substitute decoded text in an actual request.
    for depth in range(3):
        normalized = normalized.replace("\\/", "/").replace("\\:", ":")
        if _PRIVATE.search(normalized) or ("@" in normalized and _EMAIL.search(normalized)):
            return False
        if not normalized.isprintable() and any(
            ch not in "\t\n\r" and unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in normalized
        ):
            return False
        if not _ESCAPE.search(normalized):
            return True
        if depth < 2:
            try:
                normalized = unicodedata.normalize("NFKC", unquote(normalized, errors="strict"))
            except UnicodeError:
                return False
    return False
