"""Keep request audits durable when a publisher holds the manifest writer.

Only HTTP observations can take this path. Audit entries for mutations remain
inside their original transactions. A committed queue sequence is recorded in
the same manifest transaction as its entries, before acknowledging the queue.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager

from .db import AUDIT_INSERT, audit_values, busy, canonical, transaction, uid

FILE = "pending-audit.sqlite"
PREFIX = "request-audit:"
WAIT_MS = 75
BATCH = 256
log = logging.getLogger(__name__)


def _wal(db):
    # Two processes opening the empty file can both hold a read lock.
    # SQLite skips busy_timeout for that lock upgrade. Retry only the
    # idempotent journal selection, never a request or event insertion.
    end = time.monotonic() + 2
    delay = 0.005
    while True:
        try:
            mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.OperationalError as exc:
            if not busy(exc) or time.monotonic() >= end:
                raise
            time.sleep(delay)
            delay = min(0.1, delay * 2)
        else:
            if mode != "wal":
                raise sqlite3.DatabaseError("Audit journal unavailable")
            return


@contextmanager
def _pending(store, *, create=False):
    path = store.root / FILE
    if create:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    for name in (path, *(path.with_name(FILE + ext) for ext in ("-journal", "-wal", "-shm"))):
        try:
            info = name.lstat()
        except FileNotFoundError:
            if name == path:
                if create:
                    raise
                yield None
                return
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            raise OSError("Unsafe audit storage")
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=rw", timeout=2, uri=True, isolation_level=None)
    ) as q:
        q.execute("PRAGMA trusted_schema=OFF")
        if create:
            _wal(q)
            q.execute("PRAGMA synchronous=FULL")
            with transaction(q):
                if not q.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    q.execute("CREATE TABLE origin(id TEXT PRIMARY KEY)")
                    q.execute("INSERT INTO origin VALUES(?)", (uid("queue"),))
                    q.execute(
                        "CREATE TABLE pending(seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL)"
                    )
        else:
            q.execute("BEGIN")
            if not q.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                yield None
                return
        row = q.execute("SELECT id FROM origin").fetchall()
        if (
            len(row) != 1
            or not isinstance(row[0][0], str)
            or not re.fullmatch(r"queue_[a-f0-9]{32}", row[0][0])
        ):
            raise sqlite3.DatabaseError("Invalid audit origin")
        yield q, PREFIX + row[0][0]


def record(store, actor, action, code, fields):
    event = audit_values(actor, action, code, **fields)
    try:
        with store.connect() as db:
            db.execute(f"PRAGMA busy_timeout={WAIT_MS}")
            with transaction(db):
                db.execute(AUDIT_INSERT, event)
        return
    except sqlite3.OperationalError as exc:
        if not busy(exc):
            raise
    with _pending(store, create=True) as (queue, _):
        queue.execute("INSERT INTO pending(event) VALUES(?)", (canonical(event),))


def _merge(db, key, rows):
    if not rows:
        return
    cursor = db.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
    last = int(cursor[0]) if cursor else 0
    if last >= rows[-1][0]:
        return
    for number, body in rows:
        if number > last:
            event = json.loads(body)
            if not isinstance(event, list) or len(event) != 11:
                raise sqlite3.DatabaseError("Invalid pending audit")
            db.execute(AUDIT_INSERT, event)
    db.execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (key, str(rows[-1][0])))


@contextmanager
def capture(store):
    """Pin pending rows *before* copying the manifest. Include them only in the copy."""
    with _pending(store) as pending:

        def include(dest):
            if pending:
                queue, key = pending
                cursor = queue.execute("SELECT seq,event FROM pending ORDER BY seq")
                while rows := cursor.fetchmany(BATCH):
                    _merge(dest, key, rows)

        yield include


def drain(store):
    with _pending(store) as pending:
        if not pending:
            return 0
        queue, key = pending
        rows = queue.execute("SELECT seq,event FROM pending ORDER BY seq LIMIT ?", (BATCH,)).fetchall()
    if not rows:
        return 0
    with store.connect() as db:
        db.execute(f"PRAGMA busy_timeout={WAIT_MS}")
        with transaction(db):
            _merge(db, key, rows)
    # Duplicate drainers or a crash here are harmless. A restarted queue
    # is never acknowledged on behalf of an older queue with another ID.
    with _pending(store, create=True) as (queue, current):
        if key == current:
            queue.execute("DELETE FROM pending WHERE seq<=?", (rows[-1][0],))
    return len(rows)


def recover(store):
    """One bounded attempt. Do not log request fields or rejected local data."""
    try:
        return drain(store)
    except (sqlite3.Error, OSError, ValueError) as exc:
        if not busy(exc):
            log.error("Cannot merge pending request audit (%s)", type(exc).__name__)
        return 0


@contextmanager
def replay(store):
    """One independent drainer per serving process, including process restarts."""
    stop = threading.Event()

    def run():
        delay = 0
        while not stop.wait(delay):
            delay = 0.5 if recover(store) < BATCH else 0.02

    thread = threading.Thread(target=run, name="request-audit", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)
