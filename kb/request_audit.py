"""Keep request audits durable when a publisher holds the manifest writer.

Only HTTP observations can take this path. Audit entries for mutations remain
inside their original transactions. A committed queue sequence is recorded in
the same manifest transaction as its entries, before acknowledging the queue.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import re
import sqlite3
import stat
import threading
import time
from concurrent.futures import Future
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager, nullcontext

import anyio
from starlette.concurrency import run_in_threadpool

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
        if db.execute("PRAGMA synchronous").fetchone()[0] < 2:
            db.execute("PRAGMA synchronous=FULL")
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
    if isinstance(store, _Session):
        store.check_location()
    deadline = time.monotonic() + QUEUE_SECONDS
    delay = 0.005
    while True:
        # Short slices let the manifest resume accepting requests before a
        # contended queue consumes the entire acquisition budget.
        wait = min(0.125, max(0, deadline - time.monotonic()))
        if isinstance(store, _Session):
            store.check_location()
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


def _event(actor, action, code, fields):
    entry = audit_values(actor, action, code, **fields)
    detail = fields.get("_detail")
    return entry + (canonical(detail),) if detail else entry


def ensure_metrics(db):
    db.execute("""CREATE TABLE IF NOT EXISTS request_metrics(
        audit_id INTEGER PRIMARY KEY REFERENCES audit(id) ON DELETE CASCADE,
        detail TEXT NOT NULL CHECK(json_valid(detail)))""")


def _insert(db, event):
    # Legacy pending records have eleven items. The optional last item is
    # stored separately, never returned by the raw audit or failure listings.
    result = db.execute(AUDIT_INSERT, event[:11])
    if result.rowcount == 1 and len(event) == 12:
        if not isinstance(event[11], str):
            raise sqlite3.DatabaseError("Invalid pending metrics")
        fields = json.loads(event[11])
        if not isinstance(fields, dict):
            raise sqlite3.DatabaseError("Invalid pending metrics")
        sample = fields.pop("storage_sample", None)
        if sample is not None:
            if not (
                isinstance(sample, list)
                and len(sample) == 2
                and isinstance(sample[0], str)
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", sample[0])
                and type(sample[1]) is int
                and sample[1] >= 0
            ):
                raise sqlite3.DatabaseError("Invalid storage sample")
            db.execute(
                "INSERT OR IGNORE INTO settings(k,v) VALUES(?,?)",
                ("usage:size:" + sample[0], str(sample[1])),
            )
        if fields:
            ensure_metrics(db)
            db.execute("INSERT INTO request_metrics VALUES(?,?)", (result.lastrowid, canonical(fields)))
    return result


def record(store, actor, action, code, fields):
    _commit(store, [_event(actor, action, code, fields)])


def _commit(store, events):
    start = time.monotonic()
    stage = "queue_begin"
    try:
        with ExitStack() as stack:
            db, target = _writer(store, stack)
            if target == "queue" and isinstance(store, _Session):
                store.check_location()
            acquired = time.monotonic()
            stage = target + "_insert"
            for event in events:
                if target == "manifest":
                    result = _insert(db, event)
                else:
                    result = db.execute("INSERT INTO pending(event) VALUES(?)", (canonical(event),))
                if result.rowcount != 1:
                    raise sqlite3.DatabaseError("Incomplete request audit")
            stage = target + "_commit"
        if target == "queue" and isinstance(store, _Session):
            store.check_location()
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


def batch_size():
    size = int(os.environ.get("KB_AUDIT_BATCH_SIZE", "1"))
    if not 1 <= size <= 64:
        raise ValueError("KB_AUDIT_BATCH_SIZE must be between 1 and 64")
    return size


class _Session:
    """One connection on the writer thread, no transaction between commits.

    Reopening a WAL for every group adds directory syncs on some filesystems.
    Keep SQLite's FULL commit protocol and its regular automatic checkpoints.
    Any failed operation discards the connection before the next group.
    """

    def __init__(self, store):
        self.store = store
        self.root = store.root
        self.path = store.root / "manifest.sqlite"
        self.stack = ExitStack()
        self.db = None
        self.identity = None
        self.sidecars = {}

    def check_location(self):
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or (
            self.identity and not os.path.samestat(self.identity, info)
        ):
            raise OSError("Audit manifest changed")
        self.identity = info
        for path, original in self.sidecars.items():
            if not os.path.samestat(original, path.lstat()):
                raise OSError("Audit WAL changed")

    def _pin(self):
        # SQLite creates the sidecars on its first read. A checkpoint may
        # legitimately truncate a WAL, never replace an open descriptor.
        paths = [self.path.with_name(self.path.name + suffix) for suffix in ("-wal", "-shm")]
        before = {}
        for path in paths:
            try:
                before[path] = path.lstat()
            except FileNotFoundError:
                pass
        self.db.execute(f"PRAGMA busy_timeout={WAIT_MS}")
        self.db.execute("PRAGMA user_version").fetchall()
        if self.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            for path in paths:
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode):
                    raise OSError("Invalid audit WAL")
                if path in before and not os.path.samestat(before[path], st):
                    raise OSError("Audit WAL changed during first read")
                self.sidecars[path] = st

    @contextmanager
    def connect(self):
        try:
            self.check_location()
            if self.db is None:
                self.db = self.stack.enter_context(self.store.connect())
                self._pin()
                self.check_location()
            yield self.db
            self.check_location()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.db = None
        self.stack.close()
        self.sidecars.clear()


class _Group:
    """One writer per service lifespan. Only whitelisted event tuples cross threads."""

    def __init__(self, store, size):
        self.store = store
        self.pid = os.getpid()
        self.pending = queue.Queue(maxsize=size)
        self.admission = threading.Lock()
        self.closed = False
        self.loop = None

    def attach(self):
        self.loop = asyncio.get_running_loop()
        self.producer = asyncio.Lock()
        self.drained = asyncio.Event()
        self.waiting = 0
        self.stopping = False

    async def enqueue(self, actor, action, code, fields):
        loop = asyncio.get_running_loop()
        if loop is not self.loop:
            return await run_in_threadpool(self.submit, actor, action, code, fields)
        if self.stopping:
            raise OSError("Request audit shut down")
        # Waiting requests retain their own event. Only one blocking put may
        # reach the executor, even if storage stalls and the queue stays full.
        event = _event(actor, action, code, fields)
        self.waiting += 1
        cancelled = None
        try:
            with anyio.CancelScope(shield=True):
                while True:
                    try:
                        await self.producer.acquire()
                        break
                    except asyncio.CancelledError as exc:
                        cancelled = exc
                try:
                    # Delay direct task cancellation as well as scope cancellation
                    # until this one put finishes. Never submit the event twice.
                    admission = loop.run_in_executor(None, self._admit, event)
                    while not admission.done():
                        try:
                            await asyncio.shield(admission)
                        except asyncio.CancelledError as exc:
                            cancelled = exc
                    done = admission.result()
                finally:
                    self.producer.release()
        finally:
            self.waiting -= 1
            if self.stopping and not self.waiting:
                self.drained.set()
        if cancelled is not None:
            raise cancelled
        return done

    async def stop_admission(self):
        self.stopping = True
        cancelled = None
        with anyio.CancelScope(shield=True):
            while self.waiting:
                try:
                    await self.drained.wait()
                except asyncio.CancelledError as exc:
                    cancelled = exc
        if cancelled is not None:
            raise cancelled

    def submit(self, actor, action, code, fields):
        return self._admit(_event(actor, action, code, fields))

    def _admit(self, event):
        done = Future()
        # A disconnected client must not cancel an admitted database write.
        done.set_running_or_notify_cancel()
        with self.admission:
            if self.closed:
                raise OSError("Request audit shut down")
            self.pending.put((event, done))
        return done

    def run(self):
        with closing(_Session(self.store)) as session:
            self._consume(session)

    def _consume(self, session):
        while (item := self.pending.get()) is not None:
            # Take only requests already waiting. Never wait for a batch to fill.
            rows = [item]
            while len(rows) < self.pending.maxsize:
                try:
                    item = self.pending.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    break
                rows.append(item)
            self._flush(session, rows)
            if item is None:
                break
            del rows, item
        self.pending.task_done()  # Stop marker.

    def _flush(self, session, rows):
        try:
            _commit(session, [event for event, _ in rows])
        except Exception as exc:  # noqa: BLE001 - fail all waiters and keep the writer alive
            # Never retry a batch, even if the COMMIT result is ambiguous.
            log_failure(exc)
            success = False
        else:
            success = True
        for _, done in rows:
            done.set_result(success)
            self.pending.task_done()


@contextmanager
def group(store, size):
    if size == 1:
        yield None
        return
    writer = _Group(store, size)
    thread = threading.Thread(target=writer.run, name="request-audit-writer", daemon=True)
    thread.start()
    try:
        yield writer
    finally:
        # Keep the stop marker after all admissions, including blocked producers.
        with writer.admission:
            writer.closed = True
            writer.pending.put(None)
        thread.join()


@asynccontextmanager
async def serving(store, size):
    with group(store, size) as writer:
        if writer is not None:
            writer.attach()
        try:
            yield writer
        finally:
            if writer is not None:
                await writer.stop_admission()


async def dispatch(writer, store, actor, action, code, fields):
    """Await a durable result on this request's own loop, even on the grouped path."""
    try:
        if writer is None or writer.pid != os.getpid() or writer.store is not store:
            await run_in_threadpool(record, store, actor, action, code, fields)
            return True
        done = await writer.enqueue(actor, action, code, fields)
        return await asyncio.wrap_future(done)
    except (sqlite3.Error, OSError) as exc:
        log_failure(exc)
        return False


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
            if not isinstance(event, list) or len(event) not in (11, 12):
                raise sqlite3.DatabaseError("Invalid pending audit")
            if _insert(db, event).rowcount != 1:
                raise sqlite3.DatabaseError("Incomplete audit replay")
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
    with _manifest(store, WAIT_MS) as db:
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
