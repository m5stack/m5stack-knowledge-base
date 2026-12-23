"""Optional PDF page offsets into the existing UTF-8 extraction.

The caller controls publication and authorization. There is no second copy of
the document. Missing offsets select the old reader. A present but inconsistent
entry must never select different text or give it the wrong citation.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from itertools import pairwise, zip_longest

from .parsers import MAX_LINES, MAX_TEXT
from .pdf_text import MAX_PAGES

_TABLE = """CREATE TABLE IF NOT EXISTS pdf_page_index(
    asset_id TEXT NOT NULL, page INTEGER NOT NULL,
    char_start INTEGER NOT NULL, char_count INTEGER NOT NULL,
    byte_start INTEGER NOT NULL, byte_count INTEGER NOT NULL,
    first_line INTEGER NOT NULL, total_chars INTEGER NOT NULL,
    total_bytes INTEGER NOT NULL, seal BLOB NOT NULL,
    PRIMARY KEY(asset_id,page)
) WITHOUT ROWID"""

# A previous page could be edited without changing its byte length, leaving
# the requested page intact but changing all following line or character offsets.
_INVALIDATE = """CREATE TRIGGER IF NOT EXISTS invalidate_pdf_pages
    AFTER UPDATE OF text, page_starts, asset_id, parser ON extracted
    BEGIN UPDATE pdf_page_index SET seal=X'' WHERE asset_id=OLD.asset_id; END"""
_REPLACE = """CREATE TRIGGER IF NOT EXISTS replace_pdf_pages
    AFTER INSERT ON extracted
    BEGIN UPDATE pdf_page_index SET seal=X'' WHERE asset_id=NEW.asset_id; END"""


def init(db):
    db.execute(_TABLE)
    db.execute(_INVALIDATE)
    db.execute(_REPLACE)


def present(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pdf_page_index'"
        ).fetchone()
        is not None
    )


def _check(ok):
    if not ok:
        raise sqlite3.DatabaseError("Invalid PDF page index")


def _seal(parser, coordinates, data):
    value = hashlib.sha256(json.dumps([parser, *coordinates], separators=(",", ":")).encode())
    value.update(data)
    return value.digest()


def positions(sid, parser, text, starts_json):
    """Scan separators once, keeping physical blank pages and one-based lines."""
    try:
        starts = json.loads(starts_json)
    except (ValueError, TypeError, RecursionError):
        raise sqlite3.DatabaseError("Invalid PDF page boundaries") from None
    _check(
        isinstance(text, str)
        and len(text) <= MAX_TEXT + MAX_PAGES
        and isinstance(starts_json, str)
        and isinstance(starts, list)
        and 1 <= len(starts) <= MAX_PAGES
        and starts[0] == 1
        and all(type(n) is int and 1 <= n <= MAX_LINES for n in starts)
        and all(a < b for a, b in pairwise(starts))
    )
    total_bytes = len(text.encode())
    char = byte = 0
    for page, line in enumerate(starts, 1):
        if page == len(starts):
            stop = len(text)
        else:
            stop = char - 1
            for _ in range(starts[page] - line):
                stop = text.find("\n", stop + 1)
                _check(stop >= 0)
        data = text[char:stop].encode()
        coords = (sid, page, char, stop - char, byte, len(data), line, len(text), total_bytes)
        yield (*coords, _seal(parser, coords, data))
        char = stop + 1
        byte += len(data) + 1


def discard(db, sid):
    if not present(db):
        # A live rollback can install a pre-offset database while a worker runs.
        init(db)
    db.execute("DELETE FROM pdf_page_index WHERE asset_id=?", (sid,))


def insert(db, entries):
    db.executemany("INSERT INTO pdf_page_index VALUES (?,?,?,?,?,?,?,?,?,?)", entries)


def matches(db, sid, entries):
    rows = db.execute("SELECT * FROM pdf_page_index WHERE asset_id=? ORDER BY page", (sid,))
    return all(row is not None and tuple(row) == entry for row, entry in zip_longest(rows, entries))


def validated_count(db, *, complete=False, asset_ids=None):
    """Return None on damage, or the number of validated pages including history."""
    try:
        return _validate(db, complete, asset_ids)
    except (sqlite3.DatabaseError, ValueError, TypeError, OverflowError):
        return None


def _validate(db, complete, asset_ids):
    if not present(db):
        _check(not complete)
        return 0
    _check(
        db.execute(
            """SELECT count(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='extracted'
               AND name IN ('invalidate_pdf_pages','replace_pdf_pages')"""
        ).fetchone()[0]
        == 2
    )
    # 在线校验与正文共用就绪修订范围，封存包仍全量核对孤立页和页边界。
    scope = "" if asset_ids is None else " AND asset_id IN (SELECT value FROM json_each(?))"
    params = () if asset_ids is None else (json.dumps(list(asset_ids)),)
    _check(
        not db.execute(
            f"""SELECT 1 FROM pdf_page_index p LEFT JOIN extracted e USING(asset_id)
               WHERE e.asset_id IS NULL{scope} LIMIT 1""",
            params,
        ).fetchone()
    )
    where = "EXISTS(SELECT 1 FROM pdf_page_index p WHERE p.asset_id=e.asset_id)"
    if complete:
        where += " OR e.page_starts <> '[]'"
    total = 0
    for sid, parser, text, starts in db.execute(
        f"SELECT asset_id,parser,text,page_starts FROM extracted e WHERE ({where}){scope}", params
    ):
        _check(matches(db, sid, positions(sid, parser, text, starts)))
        total += len(json.loads(starts))
    return total


def read(db, sid, parser, page):
    """Look up the rowid and read its byte interval in one SQLite snapshot."""
    own = not db.in_transaction
    if own:
        db.execute("BEGIN")
    try:
        if not present(db):
            return None
        # The legacy line array follows the TEXT cell. Fetching that column
        # would walk all SQLite overflow pages even for a one-line request.
        row = db.execute(
            """SELECT d.rowid,p.char_start,p.char_count,p.byte_start,
                      p.byte_count,p.first_line,p.total_chars,p.total_bytes,p.seal
               FROM pdf_page_index p JOIN extracted d USING(asset_id)
               WHERE p.asset_id=? AND p.page=? AND d.parser=?""",
            (sid, page, parser),
        ).fetchone()
        if row is None:
            return None
        rid, char, count, byte, size, first, total, length, seal = row
        coords = (sid, page, char, count, byte, size, first, total, length)
        _check(
            all(type(n) is int for n in coords[1:])
            and 0 <= char <= char + count <= total <= MAX_TEXT + MAX_PAGES
            and 0 <= byte <= byte + size <= length <= 4 * total
            and 1 <= first <= MAX_LINES
            and count <= size <= 4 * count
        )
        with db.blobopen("extracted", "text", rid, readonly=True) as blob:
            _check(len(blob) == length)
            blob.seek(byte)
            raw = blob.read(size)
        _check(_seal(parser, coords, raw) == seal)
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            raise sqlite3.DatabaseError("Invalid PDF page encoding") from None
        _check(len(text) == count)
        return text, char, first, total
    finally:
        if own:
            db.execute("ROLLBACK")
