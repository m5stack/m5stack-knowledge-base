"""Claim immutable revisions, parse outside write locks and discard obsolete work."""

from __future__ import annotations

import sqlite3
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


def claim(db):
    stale = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="milliseconds")
    with transaction(db):
        row = db.execute(
            """SELECT * FROM jobs WHERE status='pending'
                         OR (status='processing' AND updated_at<?) ORDER BY created_at,rowid LIMIT 1""",
            (stale,),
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


def process(store, db, job):
    item = lookup(db, job["asset_id"])
    if not is_current(item):
        return finish(store, db, job)
    try:
        data = verified_bytes(store, db, item)
        parsed = parse_source(store, db, item, data)
    except HTTPException:
        return finish(store, db, job, error="original_unavailable")
    except Exception:  # noqa: BLE001
        # Parsers can raise format-specific exceptions containing untrusted document data.
        return finish(store, db, job, error="parse_failed")
    try:
        return finish(store, db, job, parsed)
    except (sqlite3.DatabaseError, OSError):
        return finish(store, db, job, error="index_unavailable")


def prune_withdrawn(db, index):
    """Retire derived text after the manifest has already revoked access.

    Restarting after either commit is harmless. A later publication at the
    same path has a different document ID. Keep every live document's history.
    """
    with transaction(db):
        retired = [
            row[0]
            for row in db.execute(
                """SELECT asset_id FROM assets JOIN documents USING(doc_id)
                   WHERE deleted_at IS NOT NULL"""
            )
        ]
        if not retired:
            return
        with transaction(index):
            stale = index.execute(
                "SELECT asset_id FROM extracted WHERE asset_id IN (SELECT value FROM json_each(?))",
                (canonical(retired),),
            ).fetchall()
            for row in stale:
                knowledge.discard(index, row[0])
        if stale:
            advance(db, "index_generation")


def run(store: Store, *, once=False):
    counts = {}
    # Keep the derived database open while idle, without holding a transaction.
    # The last SQLite connection otherwise removes and recreates WAL sidecars
    # between independent reads. Writers still use their own short transactions.
    with store.connect() as db, store.connect(index=True, create=True) as keeper:
        with transaction(keeper):
            knowledge.init_index(keeper)
        checked = None
        while True:
            job = claim(db)
            if not job:
                current = generation(db).catalog
                if current != checked:
                    prune_withdrawn(db, keeper)
                    checked = current
                if once:
                    return counts
                time.sleep(1)
                continue
            outcome = process(store, db, job)
            counts[outcome] = counts.get(outcome, 0) + 1
