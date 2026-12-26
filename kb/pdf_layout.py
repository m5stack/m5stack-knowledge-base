"""Read page-local structure only after evidence has passed the ordinary search filters."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import pdf_index, pdf_query, pdf_sections
from .parsers import PARSER_VERSION
from .titles import MAX_TITLE

# Bound online work even for pathological single-page CAD exports.
MAX_PAGE = 128 * 1024
KINDS = {"paragraph", "figure", "table", "code"}


@contextmanager
def _open():
    db = None
    path = os.environ.get("KB_PDF_LAYOUT")
    if path and Path(path).is_absolute():
        try:
            db = sqlite3.connect(Path(path).as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024**2)
        except (OSError, sqlite3.Error, ValueError):
            db = None
    try:
        yield db
    finally:
        if db is not None:
            db.close()


def _cache(db, asset, page, text, lines):
    """The cache is optional. Never let its page, bytes or labels replace the original."""
    if db is None or not (extraction := (asset.get("media") or {}).get("text_sha256")):
        return None
    try:
        result = db.execute(
            "SELECT blocks FROM layout WHERE sha=? AND extraction=? AND page=? AND digest=?",
            (asset["sha256"], extraction, page, hashlib.sha256(text.encode()).hexdigest()),
        ).fetchone()
        if not result:
            return None
        blocks = json.loads(result[0])
        if not isinstance(blocks, list) or len(blocks) > len(lines):
            return None
        end = 0
        for b in blocks:
            if (
                not isinstance(b, dict)
                or b["page"] != page
                or b["kind"] not in KINDS
                or type(b["first"]) is not int
                or type(b["last"]) is not int
                or not end < b["first"] <= b["last"] <= len(lines)
                or any(
                    not isinstance(b[k], str) or len(b[k]) > MAX_TITLE for k in ("heading", "header")
                )
            ):
                return None
            end = b["last"]
        return blocks
    except (sqlite3.Error, ValueError, KeyError, TypeError, RecursionError):
        return None


def _match(blocks, lines, first, cite, terms, tokenize, focus):
    start = cite["line_start"] - first + 1
    end = cite["line_end"] - first + 1
    if not 1 <= start <= end <= len(lines):
        return None
    candidates = []
    for b in blocks:
        lo, hi = max(start, b["first"]), min(end, b["last"])
        if lo > hi:
            continue
        # Only count words within the part of this block actually shown.
        direct = len(terms.intersection(tokenize(" ".join(lines[lo - 1 : hi])))) if terms else 0
        labels = b["heading"] + " " + b["header"]
        score = len(terms.intersection(tokenize(labels))) if terms else 0
        pinned = focus is not None and lo <= focus - first + 1 <= hi
        candidates.append(((pinned, direct, score, hi - lo if terms else bool(labels.strip())), b))
    if not candidates:
        return None
    _, b = max(candidates, key=lambda a: a[0])
    # Check the printed labels too, including wrapped headings and multi-row headers.
    source = " ".join(lines[: b["last"]])
    if any(label and label not in source for label in [*b["heading"].split(" › "), b["header"]]):
        return None
    return {
        "kind": b["kind"],
        "line_start": first + b["first"] - 1,
        "line_end": first + b["last"] - 1,
        **{k: b[k] for k in ("heading", "header") if b[k]},
    }


def annotate(idx, assets, rows, query, tokenize, *, focus=None):
    pages = [
        r
        for r in rows
        if (c := r.get("citation"))
        and c.get("page")
        and c.get("page_end", c["page"]) == c["page"]
        and c["asset_id"] in assets
    ]
    if not pages:
        return
    terms = set(tokenize(query or "")[:48]) - {
        "pdf",
        "page",
        "the",
        "of",
        "which",
        "pages",
        "第几",
        "几页",
        "哪页",
        "一页",
        "哪一",
    }
    with _open() as db:
        for row in pages:
            c = row["citation"]
            a = assets[c["asset_id"]]
            part = pdf_index.read(idx, c["asset_id"], PARSER_VERSION, c["page"])
            if not part or not part[0] or len(part[0]) > MAX_PAGE:
                continue
            text, _, first, _ = part
            lines = [s.strip() for s in text.split("\n")]
            blocks = _cache(db, a, c["page"], text, lines)
            if blocks is None:
                blocks = pdf_sections.segment([text])
            block = _match(blocks, lines, first, c, terms, tokenize, focus)
            if block:
                row["pdf_block"] = block
                if (
                    "heading" in row
                    and not row["heading"]
                    and block.get("heading")
                    and block["line_start"] <= c["line_start"]
                    and block["line_end"] >= c["line_end"]
                ):
                    row["heading"] = block["heading"]


def prefer_section(rows, terms):
    """Promote a directly named section only within one original's supported page results."""
    if not terms or len(rows) < 2 or len({r["citation"]["asset_id"] for r in rows}) != 1:
        return

    # A chapter that names the exact variant can distinguish adjacent
    # siblings in a family manual. Product and source filters still apply.
    codes = [
        pdf_query.literal(t)
        for t in terms
        if re.fullmatch(r"[a-z][a-z0-9_.+-]{3,}", t) and any(c.isdigit() for c in t)
    ]

    def named(r):
        block = r.get("pdf_block") or {}
        heading = block.get("heading", "").casefold()
        return (
            bool(codes and all(p.search(heading) for p in codes)),
            heading.split(" › ")[-1] == " ".join(terms),
            bool(heading and all(pdf_query.word(t.casefold()).search(heading) for t in terms)),
        )

    rows.sort(key=named, reverse=True)


def rank(idx, assets, result, query, limit, tokenize, word):
    """Use the same candidate pool for compact and full search. Never boost a filename as a section."""
    hits = result["results"]
    if not hits:
        return
    text, phrases = pdf_query.quoted(query)
    filename = (result.get("resolved_filters") or {}).get("filename")
    if filename:
        text = text.casefold().replace(filename.casefold(), " ", 1)
    focus = " ".join([pdf_query.focus(text.casefold()), *phrases]).casefold()
    annotate(idx, assets, hits, focus, tokenize)
    if not result.get("identification"):
        words = pdf_query.words(focus, word)
        if words and len(words) <= 16 and all(len(w) >= 2 for w in words):
            first = hits[:8]
            prefer_section(first, words)
            hits[:8] = first
    del hits[limit:]
