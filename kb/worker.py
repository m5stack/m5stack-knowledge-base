"""Claim immutable revisions, parse outside write locks and discard obsolete work."""

from __future__ import annotations

import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

from fastapi import HTTPException

from . import knowledge, pdf_text
from .db import Store, advance, busy, canonical, generation, now, transaction, uid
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


_LEASE_SECONDS = 300
_HEARTBEAT_SECONDS = 60
_MAX_ATTEMPTS = 5
_ELIGIBLE = "status='pending' OR (status='processing' AND updated_at<?)"


def claim(db, counts=None):
    stale = (datetime.now(UTC) - timedelta(seconds=_LEASE_SECONDS)).isoformat(timespec="milliseconds")
    # 空轮询不占写锁。写事务中再选一次，避免两个进程同时领取。
    while db.execute(f"SELECT 1 FROM jobs WHERE {_ELIGIBLE} LIMIT 1", (stale,)).fetchone():
        with transaction(db):
            row = db.execute(
                f"SELECT * FROM jobs WHERE {_ELIGIBLE} ORDER BY created_at,rowid LIMIT 1", (stale,)
            ).fetchone()
            if not row:
                return None
            # 尝试次数只在同一任务的租期内有效。无后缀的旧凭据视为第一次领取。
            attempt = 1
            if row["status"] == "processing":
                previous = (row["claim"] or "").partition(":")[2]
                attempt = int(previous or "1") + 1
            if attempt <= _MAX_ATTEMPTS:
                ticket = f"{uid('work')}:{attempt}"
                db.execute(
                    "UPDATE jobs SET status='processing',updated_at=?,claim=? WHERE job_id=?",
                    (now(), ticket, row["job_id"]),
                )
                return dict(dict(row), claim=ticket, parser=knowledge.PARSER_VERSION)
            item = lookup(db, row["asset_id"])
            status = "failed" if is_current(item) else "superseded"
            _record(db, row, item, status, "lease_expired")
        if counts is not None:
            counts[status] = counts.get(status, 0) + 1
    return None


def _renew(store, job):
    with store.connect() as db:
        db.execute("PRAGMA busy_timeout=1000")
        return (
            db.execute(
                """UPDATE jobs SET updated_at=?
               WHERE job_id=? AND claim=? AND status='processing'""",
                (now(), job["job_id"], job["claim"]),
            ).rowcount
            == 1
        )


def _heartbeat(store, job, stopped):
    while not stopped.wait(_HEARTBEAT_SECONDS):
        try:
            if not _renew(store, job):
                return
        except (sqlite3.DatabaseError, OSError) as exc:
            # 不允许续租失败绕过发布事务中的凭据复核。遇到锁争用留待下一轮。
            if not busy(exc):
                print("Index worker could not renew lease.", file=sys.stderr, flush=True)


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
        return _record(db, job, item, status, error, version)


def _record(db, job, item, status, error, version=None):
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


def _retry(wait, operation, /, *args):
    delay = 0.25
    while True:
        try:
            return operation(*args)
        except sqlite3.DatabaseError as exc:
            if not wait or not busy(exc):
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
        if busy(exc):
            raise
        # Parsers can raise format-specific exceptions containing untrusted document data.
        return None, "parse_failed"


def process(store, db, job, *, wait=False):
    stopped = Event()
    heartbeat = Thread(target=_heartbeat, args=(store, job, stopped), daemon=True)
    heartbeat.start()
    try:
        return _process(store, db, job, wait=wait)
    finally:
        stopped.set()
        heartbeat.join()


def _process(store, db, job, *, wait):
    # Retry publication with the same ticket and parsed data. finish() rechecks
    # both the ticket and revision even after a long wait or a concurrent reindex.
    parsed, error = _retry(wait, _prepare, store, db, job)
    try:
        return _retry(wait, finish, store, db, job, parsed, error)
    except (ValueError, OverflowError):
        # 派生字段在入库时才暴露的格式错误也应隔离在当前任务内。
        if parsed is None:
            raise
        return _retry(wait, finish, store, db, job, None, "parse_failed")
    except (sqlite3.DatabaseError, OSError) as exc:
        if busy(exc) or parsed is None:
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
            job = _retry(not once, claim, db, counts)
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
