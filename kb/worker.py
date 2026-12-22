"""Claim immutable revisions, parse outside write locks and discard obsolete work."""

from __future__ import annotations

import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException

from . import knowledge, pdf_text
from .db import Store, advance, canonical, generation, now, transaction, uid
from .originals import ASSET, as_asset, extraction, indexable, lookup, queue, verified_bytes
from .parsers import pdf_pages


def ensure_index(store):
    with store.connect(index=True, create=True) as index, transaction(index):
        knowledge.init_index(index)


def reindex(db, actor, collection=None, doc_id=None):
    rows = db.execute(
        ASSET
        + """ AND a.revision=d.current_revision AND availability='available'
                      AND (? IS NULL OR collection=?) AND (? IS NULL OR a.doc_id=?)""",
        (collection, collection, doc_id, doc_id),
    ).fetchall()
    count = 0
    for row in rows:
        asset = as_asset(row)
        if not indexable(asset["collection"], asset["path"], asset.get("media")):
            continue
        # Replacing a job cancels an in-flight attempt as well as its publication ticket.
        db.execute(
            """UPDATE jobs SET status='superseded',updated_at=?,claim=NULL WHERE asset_id=?
                   AND status IN ('pending','processing')""",
            (now(), asset["asset_id"]),
        )
        db.execute(
            "UPDATE assets SET parse_status='pending',indexed_version=NULL WHERE asset_id=?",
            (asset["asset_id"],),
        )
        queue(db, asset["asset_id"], actor, "pending")
        count += 1
    if count:
        advance(db, "index_generation", collection=collection)
    return count


_ELIGIBLE = "status='pending' OR (status='processing' AND updated_at<?)"


def claim(db):
    stale = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="milliseconds")
    # Empty polls must not queue behind a writer. This read is only a hint:
    # another worker can win before BEGIN IMMEDIATE, so select again under the lock.
    if not db.execute(f"SELECT 1 FROM jobs WHERE {_ELIGIBLE} LIMIT 1", (stale,)).fetchone():
        return None
    with transaction(db):
        row = db.execute(
            f"SELECT * FROM jobs WHERE {_ELIGIBLE} ORDER BY created_at,rowid LIMIT 1", (stale,)
        ).fetchone()
        if not row:
            return None
        ticket = uid("work")
        db.execute(
            "UPDATE jobs SET status='processing',updated_at=?,claim=? WHERE job_id=?",
            (now(), ticket, row["job_id"]),
        )
        return dict(dict(row), claim=ticket, parser=knowledge.PARSER_VERSION)


def is_current(asset):
    return bool(asset and asset["revision"] == asset["current_revision"])


def finish(store, db, job, parsed=None, error=None):
    with transaction(db):
        active = db.execute(
            "SELECT 1 FROM jobs WHERE job_id=? AND claim=? AND status='processing'",
            (job["job_id"], job["claim"]),
        ).fetchone()
        if not active:
            return "superseded"
        item = lookup(db, job["asset_id"])
        version = None
        if not is_current(item) or job["parser"] != knowledge.PARSER_VERSION:
            status = "superseded"
        elif error or item["availability"] != "available" or parsed is None:
            status = "failed"
        else:
            # Commit the derived rows first. Readers also require the manifest's ready flag.
            # A crash between commits leaves a replayable claim, never a stale pointer.
            with store.connect(index=True) as index, transaction(index):
                knowledge.publish(index, item, parsed)
            version = knowledge.PARSER_VERSION
            status = "ready"
        db.execute(
            "UPDATE jobs SET status=?,updated_at=?,error=?,claim=NULL WHERE job_id=?",
            (status, now(), error, job["job_id"]),
        )
        if item and (status != "superseded" or item["parse_status"] == "pending"):
            db.execute(
                "UPDATE assets SET parse_status=?,indexed_version=? WHERE asset_id=?",
                (status, version, job["asset_id"]),
            )
        advance(db, "index_generation", collection=item["collection"] if item else None)
        return status


def parse_source(store, db, item, data):
    """All build, worker and recovery paths use the same immutable extraction."""
    media = item.get("media")
    if not media:
        return knowledge.parse(item, data)
    row = extraction(db, item["sha256"], media["text_sha256"])
    if not row:
        raise ValueError("Missing PDF extraction")
    pages = pdf_text.decode(verified_bytes(store, db, row), item["sha256"], media)
    return pdf_pages(item, pages)


def _busy(exc):
    # Extended SQLite result codes carry the primary result in the low byte.
    return isinstance(exc, sqlite3.DatabaseError) and getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


def _retry(wait, operation, /, *args):
    delay = 0.25
    while True:
        try:
            return operation(*args)
        except sqlite3.DatabaseError as exc:
            if not wait or not _busy(exc):
                raise
        # Each operation has already left its transaction. Keep the caller's
        # SQLite timeout intact and never spin on immediate SQLITE_LOCKED.
        if delay == 0.25:
            print("Index worker waiting for a SQLite lock.", file=sys.stderr, flush=True)
        time.sleep(delay)
        delay = min(5, delay * 2)


def _prepare(store, db, job):
    item = lookup(db, job["asset_id"])
    if not is_current(item):
        return None, None
    try:
        data = verified_bytes(store, db, item)
        return parse_source(store, db, item, data), None
    except HTTPException:
        return None, "original_unavailable"
    except Exception as exc:
        if _busy(exc):
            raise
        # Parsers can raise format-specific exceptions containing untrusted document data.
        return None, "parse_failed"


def process(store, db, job, *, wait=False):
    # Retry publication with the same ticket and parsed data. finish() rechecks
    # both the ticket and revision even after a long wait or a concurrent reindex.
    parsed, error = _retry(wait, _prepare, store, db, job)
    try:
        return _retry(wait, finish, store, db, job, parsed, error)
    except (sqlite3.DatabaseError, OSError) as exc:
        if _busy(exc) or parsed is None:
            raise
        return _retry(wait, finish, store, db, job, None, "index_unavailable")


def _withdrawn(db, index):
    retired = [
        row[0]
        for row in db.execute(
            """SELECT asset_id FROM assets
               WHERE doc_id IN (SELECT doc_id FROM documents WHERE deleted_at IS NOT NULL)"""
        )
    ]
    if not retired:
        return []
    return index.execute(
        "SELECT asset_id FROM extracted WHERE asset_id IN (SELECT value FROM json_each(?))",
        (canonical(retired),),
    ).fetchall()


def prune_withdrawn(db, index):
    """Retire derived text after the manifest has already revoked access.

    Restarting after either commit is harmless. A later publication at the
    same path has a different document ID. Keep every live document's history.
    """
    # A new worker, or a catalog change unrelated to withdrawals, should be
    # able to finish an empty poll without taking either database's write lock.
    if not _withdrawn(db, index):
        return
    with transaction(db), transaction(index):
        stale = _withdrawn(db, index)
        for row in stale:
            knowledge.discard(index, row[0])
        if stale:
            advance(db, "index_generation")


def run(store: Store, *, once=False):
    # Opening WAL connections and initializing the derived tables can also
    # collide with a writer. The explicit drain keeps its original timeout.
    return _retry(not once, _work, store, once)


def _work(store, once):
    counts = {}
    # Keep the derived database open while idle, without holding a transaction.
    # The last SQLite connection otherwise removes and recreates WAL sidecars
    # between independent reads. Writers still use their own short transactions.
    with store.connect() as db, store.connect(index=True, create=True) as keeper:
        with transaction(keeper):
            knowledge.init_index(keeper)
        checked = None
        while True:
            job = _retry(not once, claim, db)
            if not job:
                current = _retry(not once, generation, db).catalog
                if current != checked:
                    _retry(not once, prune_withdrawn, db, keeper)
                    checked = current
                if once:
                    return counts
                time.sleep(1)
                continue
            outcome = process(store, db, job, wait=not once)
            counts[outcome] = counts.get(outcome, 0) + 1
