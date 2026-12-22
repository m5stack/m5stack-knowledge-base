"""Exercise grouped HTTP observations with real SQLite commits and in-process ASGI."""

import asyncio
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from unittest.mock import Mock

import anyio
import pytest

from kb import recovery
from kb import request_audit as journal
from kb.app import create_app
from kb.db import Store, transaction
from tests.test_lan import ME, session
from tests.test_request_audit import events, held, queued


def until(check):
    deadline = time.monotonic() + 5
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.mark.parametrize("size", ["", "-1", "0", "65", "1.5"])
def test_invalid_batch_size_fails_at_startup(store, admin, monkeypatch, size):
    monkeypatch.setenv("KB_AUDIT_BATCH_SIZE", size)
    with pytest.raises(ValueError):
        create_app(store)


def test_legacy_writer_is_default_and_fallback(store, admin, monkeypatch):
    record = Mock(wraps=journal.record)
    monkeypatch.setattr(journal, "record", record)
    monkeypatch.delenv("KB_AUDIT_BATCH_SIZE", raising=False)
    with session(create_app(store)) as http:
        assert "audit_writer" not in http.app_state
        assert http.get(ME, headers=admin).status_code == 200
    monkeypatch.setenv("KB_AUDIT_BATCH_SIZE", "64")
    with closing(session(create_app(store))) as no_lifespan:
        assert no_lifespan.get(ME, headers=admin).status_code == 200
    with journal.group(store, 4) as writer:
        assert asyncio.run(journal.dispatch(writer, replace(store), "test", "read", 200, {}))
        writer.pid += 1
        assert asyncio.run(journal.dispatch(writer, store, "test", "read", 200, {}))
    assert record.call_count == 4


@pytest.mark.parametrize("target", ["manifest", "queue"])
@pytest.mark.parametrize("fault", [None, "insert", "commit"])
def test_no_http_reply_before_full_commit(store, admin, monkeypatch, caplog, target, fault):
    monkeypatch.setenv("KB_AUDIT_BATCH_SIZE", "8")
    monkeypatch.setattr(journal, "WAIT_MS", 2)
    entered = threading.Event()
    release = threading.Event()
    batches = []
    connect = sqlite3.connect
    expect_manifest = target == "manifest"

    class Monitor(sqlite3.Connection):
        writes = 0

        def execute(self, sql, *args):
            result = super().execute(sql, *args)
            if threading.current_thread().name == "request-audit-writer" and (
                sql == journal.AUDIT_INSERT or sql.startswith("INSERT INTO pending")
            ):
                assert (sql == journal.AUDIT_INSERT) == expect_manifest
                assert self.in_transaction
                assert super().execute("PRAGMA synchronous").fetchone()[0] >= 2
                self.writes += 1
                if fault == "insert" and self.writes == 2:
                    raise sqlite3.OperationalError("private-data")
            return result

        def commit(self):
            count, self.writes = self.writes, 0
            if count:
                batches.append(count)
                if len(batches) == 1:
                    entered.set()
                    assert release.wait(8)
            super().commit()
            if count > 1 and fault == "commit":
                # Indeterminate outcome. A retry here would duplicate the whole group.
                raise sqlite3.OperationalError("private-data")

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Monitor, **kw))
    with session(create_app(store)) as http, store.connect() as db, ThreadPoolExecutor(4) as pool:
        n = len(events(db))
        if target == "queue":
            held(db)
        first = pool.submit(http.get, ME, headers=admin)
        try:
            assert entered.wait(5)
            tail = [
                pool.submit(http.get, ME, headers=admin),
                pool.submit(http.get, ME, headers={"Authorization": "Bearer private-data"}),
                pool.submit(http.get, "/api/v1/admin/audit", headers=admin),
            ]
            until(lambda: http.app_state["audit_writer"].pending.qsize() == len(tail))
            assert not any(f.done() for f in [first, *tail])
            assert len(events(db)) == n
            assert http.get("/healthz").status_code == 200
        finally:
            release.set()
        assert first.result(timeout=5).status_code == 200
        responses = [f.result(timeout=5) for f in tail]
        assert [r.status_code for r in responses] == ([503] * 3 if fault else [200, 401, 200])
        assert batches == ([1] if fault == "insert" else [1, 3])
        if fault:
            assert f"stage={target}_{fault}" in caplog.text
            assert all("Audit unavailable" in r.text for r in responses)
        expected = 1 if fault == "insert" else 4
        if target == "queue":
            assert len(events(db)) == n
            assert len(queued(store)) == expected
            assert "private-data" not in str(queued(store))
            db.rollback()
            until(lambda: not queued(store))  # No new HTTP traffic to trigger replay.
            expect_manifest = True
        assert queued(store) == []
        results = sorted(r["result"] for r in events(db)[n:])
        assert results == ([200] if fault == "insert" else [200, 200, 200, 401])
        assert "private-data" not in caplog.text
        healthy = http.get(ME, headers=admin)
        assert healthy.status_code == 200
        assert len(events(db)) == n + expected + 1


def test_grouped_pending_is_in_backup_before_replay(store, admin, monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "WAIT_MS", 1)
    folder = tmp_path / "snapshot"
    values = [str(i) for i in range(16)]
    query = "SELECT asset_id FROM audit WHERE actor='test' ORDER BY id"
    with store.connect() as db:
        with transaction(db), journal.group(store, 8) as writer:
            done = [
                writer.submit("test", "read", 200, {"asset_id": i, "body": "private-data"})
                for i in values
            ]
        assert all(f.result(timeout=0) for f in done)
        assert "private-data" not in str(queued(store))
        receipt = recovery.backup(store, folder)
        assert recovery.verify_backup(folder, expected=receipt["manifest_sha256"])["pinned"]
        assert len(queued(store)) == len(values) and not db.execute(query).fetchall()
        snapshot = (folder / "snapshot.sqlite").as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(snapshot, uri=True)) as saved:
            assert [r[0] for r in saved.execute(query)] == values
        assert journal.drain(store) == len(values)
        assert journal.drain(store) == 0
        assert [r[0] for r in db.execute(query)] == values


def test_missing_observation_fails_closed_without_retrying_mutation(store, admin, monkeypatch):
    monkeypatch.setenv("KB_AUDIT_BATCH_SIZE", "4")
    with session(create_app(store)) as http, store.connect() as db:
        n = len(events(db))
        db.execute(
            "CREATE TRIGGER skip_observation BEFORE INSERT ON audit "
            "WHEN NEW.action LIKE 'POST %' BEGIN SELECT RAISE(IGNORE); END"
        )
        reply = http.post("/api/v1/admin/keys", headers=admin, json={"name": "sample", "scopes": []})
        assert reply.status_code == 503
        assert "Audit unavailable" in reply.text and "token" not in reply.text
        rows = events(db)[n:]
        assert len(rows) == 1 and rows[0]["action"].startswith("key.issue:")
        assert rows[0]["result"] == 201
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 2
        assert not queued(store)


def test_skipped_replay_insert_does_not_ack_or_partial_commit(store, admin, monkeypatch):
    monkeypatch.setattr(journal, "WAIT_MS", 1)
    with store.connect() as db:
        n = len(events(db))
        with transaction(db), journal.group(store, 4) as writer:
            done = [writer.submit("test", "read", 200, {"asset_id": str(i)}) for i in range(3)]
        assert all(f.result(timeout=0) for f in done)
        db.execute(
            "CREATE TRIGGER skip_one BEFORE INSERT ON audit "
            "WHEN NEW.asset_id='1' BEGIN SELECT RAISE(IGNORE); END"
        )
        with pytest.raises(sqlite3.DatabaseError, match="Incomplete audit replay"):
            journal.drain(store)
        assert len(queued(store)) == 3 and len(events(db)) == n
        db.execute("DROP TRIGGER skip_one")
        assert journal.drain(store) == 3 and len(events(db)) == n + 3


def test_group_reuses_idle_connection_and_fails_closed_on_swap(store, admin, monkeypatch):
    opened = []
    closed = []
    connect = sqlite3.connect

    class Monitor(sqlite3.Connection):
        def close(self):
            super().close()
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                self.execute("SELECT 1")
            closed.append(self)

    def observe(*args, **kwargs):
        if threading.current_thread().name == "request-audit-writer":
            db = connect(*args, **kwargs, factory=Monitor)
            opened.append(db)
            return db
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", observe)
    with store.connect() as db, journal.group(store, 4) as writer:
        before = len(events(db))
        for _ in range(4):
            assert writer.submit("test", "read", 200, {}).result(5)
            # A completed call cannot hold a write lock.
            with transaction(db):
                pass
        assert len(opened) == 1
        check = journal._Session.check_location

        def changed(self):
            raise OSError("Audit manifest changed")

        monkeypatch.setattr(journal._Session, "check_location", changed)
        assert not writer.submit("test", "read", 200, {}).result(5)
        monkeypatch.setattr(journal._Session, "check_location", check)
        assert writer.submit("test", "read", 200, {}).result(5)
        assert len(opened) == 2
        assert len(events(db)) == before + 5
    assert opened == closed


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
@pytest.mark.parametrize("replace_file", [False, True])
def test_group_rejects_replaced_journal_after_checkpoint(store, admin, suffix, replace_file):
    with store.connect() as db, journal.group(store, 8) as writer:
        n = len(events(db))
        assert writer.submit("test", "read", 200, {}).result(5)
        assert tuple(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()) == (0, 0, 0)
        assert writer.submit("test", "read", 201, {}).result(5)
        assert tuple(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()) == (0, 0, 0)
        path = store.root / ("manifest.sqlite" + suffix)
        saved = store.root / "held-journal"
        path.rename(saved)
        try:
            if replace_file:
                path.touch(mode=0o600)
            assert not writer.submit("test", "read", 202, {}).result(5)
        finally:
            saved.replace(path)
        assert len(events(db)) == n + 2


def test_disconnect_and_shutdown_keep_admitted_rows(store, admin, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    commit = journal._commit
    sizes = []

    def gated(store, rows):
        sizes.append(len(rows))
        if len(sizes) == 1:
            entered.set()
            assert release.wait(8)
        commit(store, rows)

    async def disconnected():
        task = asyncio.create_task(journal.dispatch(writer, store, "test", "read", 200, {}))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(journal, "_commit", gated)
    with ThreadPoolExecutor(1) as pool, journal.group(store, 2) as writer:
        try:
            asyncio.run(disconnected())  # Original request loop closes before the commit.
            done = [writer.submit("test", "read", 200, {}) for _ in range(2)]
            assert writer.pending.full()
            assert not done[0].cancel()
            blocked = pool.submit(writer.submit, "test", "read", 200, {})
            until(writer.admission.locked)
            assert not blocked.done()
        finally:
            release.set()
    assert all(f.result(timeout=0) for f in [*done, blocked.result()])
    assert sizes == [1, 2, 1]
    with pytest.raises(OSError):
        writer.submit("test", "read", 200, {})
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM audit WHERE actor='test'").fetchone()[0] == 4


@pytest.mark.parametrize("phase", ["busy", "acquired", "committed"])
def test_manifest_swap_during_queue_fallback_is_never_acknowledged(tmp_path, monkeypatch, phase):
    store, spare, old = (Store(tmp_path / name) for name in ("active", "spare", "old"))
    store.migrate()
    spare.migrate()
    manifest, pending = journal._manifest, journal._pending

    def swap():
        store.root.rename(old.root)
        spare.root.rename(store.root)

    @contextmanager
    def enter_manifest(*args, **kwargs):
        try:
            with manifest(*args, **kwargs) as db:
                yield db
        except sqlite3.OperationalError as exc:
            if phase == "busy" and journal.busy(exc):
                swap()
            raise

    @contextmanager
    def enter_queue(*args, **kwargs):
        with pending(*args, **kwargs) as result:
            if phase == "acquired":
                swap()
            yield result
        if phase == "committed":
            swap()

    with store.connect() as lock, journal.group(store, 4) as writer:
        assert writer.submit("test", "first", 200, {}).result(5)
        with transaction(lock), monkeypatch.context() as patch:
            patch.setattr(journal, "WAIT_MS", 1)
            patch.setattr(journal, "_manifest", enter_manifest)
            patch.setattr(journal, "_pending", enter_queue)
            assert not writer.submit("test", "second", 200, {}).result(5)
        assert old.root.exists()
        assert not writer.submit("test", "third", 200, {}).result(5)
    assert not queued(store)
    assert len(queued(old)) == (phase == "committed")


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
def test_pin_rejects_changed_existing_file_during_first_read(tmp_path, monkeypatch, suffix):
    store = Store(tmp_path / "active")
    store.migrate()
    path = store.root / ("manifest.sqlite" + suffix)
    saved = store.root / "held"
    connect = sqlite3.connect

    class Swap(sqlite3.Connection):
        def execute(self, sql, *args):
            result = super().execute(sql, *args)
            if sql == "PRAGMA user_version" and not saved.exists():
                path.rename(saved)
                path.touch(mode=0o600)
            return result

    def observe(*args, **kwargs):
        if threading.current_thread().name == "request-audit-writer":
            return connect(*args, **kwargs, factory=Swap)
        return connect(*args, **kwargs)

    with store.connect() as idle, journal.group(store, 4) as writer:
        idle.execute("PRAGMA user_version").fetchall()
        assert tuple(idle.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()) == (0, 0, 0)
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", observe)
            try:
                assert not writer.submit("test", "first", 200, {}).result(5)
            finally:
                saved.replace(path)
        assert writer.submit("test", "second", 200, {}).result(5)
        assert [r[0] for r in idle.execute("SELECT action FROM audit")] == ["second"]


def test_saturated_audit_queue_leaves_workers_available(store, admin, monkeypatch):
    monkeypatch.setenv("KB_AUDIT_BATCH_SIZE", "2")
    entered, release = threading.Event(), threading.Event()
    commit = journal._commit

    def hold(session, rows):
        entered.set()
        assert release.wait(8)
        commit(session, rows)

    async def flood(writer):
        n = anyio.to_thread.current_default_thread_limiter().total_tokens + 8
        responses = await asyncio.gather(
            *(journal.dispatch(writer, writer.store, "test", "read", 200, {}) for _ in range(n))
        )
        assert all(responses)
        return len(responses)

    monkeypatch.setattr(journal, "_commit", hold)
    with session(create_app(store)) as http, store.connect() as db, ThreadPoolExecutor(2) as pool:
        count = len(events(db))
        writer = http.app_state["audit_writer"]
        try:
            jobs = pool.submit(http.portal.call, flood, writer)
            assert entered.wait(5)
            until(lambda: writer.pending.full() and writer.admission.locked())
            assert pool.submit(http.get, "/healthz").result(timeout=2).status_code == 200
            assert not jobs.done() and len(events(db)) == count
        finally:
            release.set()
        completed = jobs.result(timeout=5)
        assert len(events(db)) == count + completed


def test_cancelled_full_queue_drains_before_shutdown(store, admin, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    commit = journal._commit

    def hold(session, rows):
        entered.set()
        assert release.wait(8)
        commit(session, rows)

    async def start():
        async with journal.serving(store, 2) as writer:
            first = writer.submit("test", "read", 200, {"asset_id": "first"})
            assert await asyncio.to_thread(entered.wait, 3)
            jobs = [
                asyncio.create_task(
                    journal.dispatch(writer, store, "test", "read", 200, {"asset_id": str(i)})
                )
                for i in range(10)
            ]
            await asyncio.to_thread(until, lambda: writer.pending.full() and writer.admission.locked())
            for _ in range(2):
                for job in jobs:
                    job.cancel()
                await asyncio.sleep(0)

            async def unblock():
                await asyncio.sleep(0)
                assert not writer.closed
                release.set()

            releasing = asyncio.create_task(unblock())
        await releasing
        assert first.result(timeout=0)
        cancelled = await asyncio.gather(*jobs, return_exceptions=True)
        assert all(isinstance(exc, asyncio.CancelledError) for exc in cancelled)
        assert writer.pending.maxsize == 2 and not writer.pending.unfinished_tasks

    monkeypatch.setattr(journal, "_commit", hold)
    try:
        asyncio.run(start())
    finally:
        release.set()
    with store.connect() as db:
        rows = db.execute("SELECT asset_id FROM audit WHERE actor='test'").fetchall()
        assert sorted(row[0] for row in rows) == [*map(str, range(10)), "first"]
