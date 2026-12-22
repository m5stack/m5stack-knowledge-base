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
from contextlib import ExitStack, closing, contextmanager, nullcontext

from .db import AUDIT_INSERT, audit_values, busy, canonical, transaction, uid

FILE = "pending-audit.sqlite"
PREFIX = "request-audit:"
WAIT_MS = 75
# Request acquisition only. Draining, backup and post-acquisition operations
# keep their shorter limits, including during service shutdown.
QUEUE_SECONDS = 5.0
MAINTENANCE_SECONDS = 2.0
BATCH = 256
log = logging.getLogger(__name__)


def log_failure(exc, *, replay=False):
    """Only use internal stage labels and SQLite's numeric/symbolic error codes."""
    message = "Cannot merge pending request audit" if replay else "Request audit unavailable"
    stage = getattr(exc, "audit_stage", "")
    if not isinstance(stage, str) or not re.fullmatch(
        "(manifest|queue)_(begin|wal|insert|commit)", stage
    ):
        stage = "replay" if replay else "record"
    code = getattr(exc, "sqlite_errorcode", None)
    name = getattr(exc, "sqlite_errorname", None)
    if type(code) is not int:
        code = name = None
    elif (
        not isinstance(name, str)
        or not name.startswith("SQLITE_")
        or getattr(sqlite3, name, None) != code
    ):
        name = None
    elapsed = getattr(exc, "audit_elapsed_ms", None)
    elapsed = elapsed if type(elapsed) is int and elapsed >= 0 else None
    log.error(
        "%s (%s) stage=%s code=%s name=%s elapsed_ms=%s",
        message,
        type(exc).__name__,
        stage,
        code,
        name,
        elapsed,
    )


def _wal(db, *, retry=True):
    # Two processes opening the empty file can both hold a read lock.
    # SQLite skips busy_timeout for that lock upgrade. Retry only the
    # idempotent journal selection, never a request or event insertion.
    end = time.monotonic() + MAINTENANCE_SECONDS
    delay = 0.005
    while True:
        try:
            mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode != "wal":
                raise sqlite3.DatabaseError("Audit journal unavailable")
            return
        except sqlite3.DatabaseError as exc:
            if not retry or not busy(exc) or time.monotonic() >= end:
                exc.audit_stage = "queue_wal"
                raise
            time.sleep(delay)
            delay = min(0.1, delay * 2)


@contextmanager
def _pending(store, *, create=False, timeout=None):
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
            # A last-close WAL checkpoint can unlink a sidecar during lstat
            # (observed on macOS). Reinspect the path once; never accept an
            # unlinked file or retry an unsafe mode, link or queue database.
            if (
                name != path
                and info.st_nlink == 0
                and stat.S_ISREG(info.st_mode)
                and not info.st_mode & 0o077
            ):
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
    wait = MAINTENANCE_SECONDS if timeout is None else timeout
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=rw", timeout=wait, uri=True, isolation_level=None)
    ) as q:
        q.execute("PRAGMA trusted_schema=OFF")
        if create:
            # Requests have a single deadline covering both WAL setup and BEGIN.
            _wal(q, retry=timeout is None)
            q.execute("PRAGMA synchronous=FULL")
        else:
            q.execute("BEGIN")
        # Keep the writer through the insert or acknowledgement. Releasing
        # it after initialization would require a second, unprotected lock.
        with transaction(q) if create else nullcontext():
            if timeout is not None:
                q.execute(f"PRAGMA busy_timeout={int(MAINTENANCE_SECONDS * 1000)}")
            if not q.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                if not create:
                    yield None
                    return
                q.execute("CREATE TABLE origin(id TEXT PRIMARY KEY)")
                q.execute("INSERT INTO origin VALUES(?)", (uid("queue"),))
                q.execute(
                    "CREATE TABLE pending(seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL)"
                )
            row = q.execute("SELECT id FROM origin").fetchall()
            if (
                len(row) != 1
                or not isinstance(row[0][0], str)
                or not re.fullmatch(r"queue_[a-f0-9]{32}", row[0][0])
            ):
                raise sqlite3.DatabaseError("Invalid audit origin")
            yield q, PREFIX + row[0][0]


@contextmanager
def _manifest(store, wait_ms):
    with store.connect() as db:
        db.execute(f"PRAGMA busy_timeout={wait_ms}")
        with transaction(db):
            if wait_ms != WAIT_MS:
                db.execute(f"PRAGMA busy_timeout={WAIT_MS}")
            yield db


def _writer(store, stack):
    """Only acquire a writer here. No event or COMMIT is ever retried."""

    def primary(wait_ms):
        try:
            return stack.enter_context(_manifest(store, wait_ms))
        except (sqlite3.Error, OSError) as exc:
            if not busy(exc):
                exc.audit_stage = "manifest_begin"
                raise
            return None

    db = primary(WAIT_MS)
    if db is not None:
        return db, "manifest"
    deadline = time.monotonic() + QUEUE_SECONDS
    delay = 0.005
    while True:
        # Short slices let the manifest resume accepting requests before a
        # contended queue consumes the entire acquisition budget.
        wait = min(0.125, max(0, deadline - time.monotonic()))
        try:
            queue, _ = stack.enter_context(_pending(store, create=True, timeout=wait))
            return queue, "queue"
        except sqlite3.DatabaseError as exc:
            if not busy(exc):
                raise
            db = primary(0)
            if db is not None:
                return db, "manifest"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            # SQLite may reject a lock upgrade without calling its busy handler.
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.05)


def record(store, actor, action, code, fields):
    event = audit_values(actor, action, code, **fields)
    start = time.monotonic()
    stage = "queue_begin"
    try:
        with ExitStack() as stack:
            db, target = _writer(store, stack)
            acquired = time.monotonic()
            stage = target + "_insert"
            if target == "manifest":
                db.execute(AUDIT_INSERT, event)
            else:
                db.execute("INSERT INTO pending(event) VALUES(?)", (canonical(event),))
            stage = target + "_commit"
    except (sqlite3.Error, OSError) as exc:
        exc.audit_stage = getattr(exc, "audit_stage", stage)
        exc.audit_elapsed_ms = round((time.monotonic() - start) * 1000)
        raise
    finished = time.monotonic()
    if finished - start >= 1:
        # Use fixed labels and timings only. A slow fsync or connection close
        # can overlap unrelated queue waits on the same storage volume.
        log.warning(
            "Request audit delayed target=%s acquire_ms=%d write_ms=%d",
            target,
            round((acquired - start) * 1000),
            round((finished - acquired) * 1000),
        )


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
            log_failure(exc, replay=True)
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
