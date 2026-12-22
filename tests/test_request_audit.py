"""Exercise real WAL contention. The event must be durable before returning a result."""

import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kb import recovery
from kb import request_audit as journal
from kb.app import create_app
from kb.db import Store, transaction
from tests.test_lan import HOST, ME, PRODUCTS, session


def queued(store):
    with journal._pending(store) as pending:
        if pending:
            return pending[0].execute("SELECT seq,event FROM pending ORDER BY seq").fetchall()
    return []


def events(db):
    return list(db.execute("SELECT timestamp,actor,action,result,query_hash FROM audit ORDER BY id"))


def held(db):
    db.execute("BEGIN IMMEDIATE")


def put(store, i):
    journal.record(store, "test", "GET /example", 200, {"asset_id": str(i), "body": "never-persist"})


def test_only_journal_upgrade_is_retried(monkeypatch):
    db = Mock()
    locked = sqlite3.OperationalError()
    locked.sqlite_errorcode = sqlite3.SQLITE_BUSY
    ready = Mock()
    ready.fetchone.return_value = ("wal",)
    db.execute.side_effect = [locked, locked, ready]
    journal._wal(db)
    assert [c.args for c in db.execute.call_args_list] == [("PRAGMA journal_mode=WAL",)] * 3
    db.execute.side_effect = locked
    monkeypatch.setattr(journal.time, "monotonic", iter([0, 3]).__next__)
    with pytest.raises(sqlite3.OperationalError):
        journal._wal(db)
    assert db.execute.call_count == 4


def test_immediate_extended_lock_uses_one_bounded_backoff(store, admin, monkeypatch):
    waits = []
    clock = SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append)
    locked = sqlite3.OperationalError()
    locked.sqlite_errorcode = sqlite3.SQLITE_LOCKED_SHAREDCACHE
    pending = Mock(side_effect=[locked] * 10)
    monkeypatch.setattr(journal, "time", clock)
    monkeypatch.setattr(journal, "WAIT_MS", 0)
    monkeypatch.setattr(journal, "QUEUE_SECONDS", 0.1)
    monkeypatch.setattr(journal, "_pending", pending)
    with store.connect() as db, transaction(db), pytest.raises(sqlite3.OperationalError):
        put(store, 1)
    assert sum(waits) == pytest.approx(0.1)
    assert 1 < pending.call_count < 10
    assert all(0 < delay <= 0.05 for delay in waits)


def test_diagnostics_never_format_exception_text_or_arbitrary_labels(caplog):
    exc = sqlite3.OperationalError("private-error")
    exc.audit_stage = "private-stage"
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    exc.sqlite_errorname = "SQLITE_private-data"
    journal.log_failure(exc)
    assert "stage=record code=5" in caplog.text and "private" not in caplog.text


def test_wal_pressure_preserves_auth_denials_and_drains_without_new_requests(store, admin, monkeypatch):
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", PRODUCTS)
    secret = "bogus-private-value"
    with session(create_app(store)) as http, store.connect() as db:
        before = len(events(db))
        held(db)
        try:
            assert http.get(ME).json()["guest"] is True
            assert http.get(ME, headers={"Authorization": "Bearer " + secret}).status_code == 401
            assert http.get("/api/v1/admin/audit").status_code == 403
            assert http.get("/healthz").status_code == 200
            queue = queued(store)
            assert len(queue) == 3
            assert secret not in str(queue)
            assert (store.root / journal.FILE).stat().st_mode & 0o077 == 0
            assert len(events(db)) == before
        finally:
            db.rollback()
        end = time.monotonic() + 5
        while queued(store) and time.monotonic() < end:
            time.sleep(0.02)
        assert not queued(store)
        rows = events(db)[before:]
        assert [row["result"] for row in rows] == [200, 401, 403]
        assert [row["timestamp"] for row in rows] == [json.loads(event)[0] for _, event in queue]
        assert len(rows) == 3


def test_replay_after_exit_between_commit_and_ack(store, admin, monkeypatch):
    monkeypatch.setattr(journal, "WAIT_MS", 1)
    monkeypatch.setattr(journal, "BATCH", 2)
    with store.connect() as db:
        baseline = len(events(db))
        with transaction(db):
            for i in range(5):
                put(store, i)
        rows = queued(store)
        assert len(rows) == 5 and "never-persist" not in str(rows)
        with journal._pending(store) as (_, key), transaction(db):
            journal._merge(db, key, rows[:2])
        assert len(events(db)) == baseline + 2
        assert queued(store) == rows
        with session(create_app(store)):
            end = time.monotonic() + 5
            while queued(store) and time.monotonic() < end:
                time.sleep(0.02)
        assert queued(store) == []
        assert len(events(db)) == baseline + 5
        with transaction(db):
            put(store, 5)
        assert queued(store)[0][0] > rows[-1][0]
        assert journal.drain(store) == 1
        assert journal.drain(store) == 0
        assert len(events(db)) == baseline + 6
        assert [
            r[0] for r in db.execute("SELECT asset_id FROM audit WHERE actor='test' ORDER BY id")
        ] == list(map(str, range(6)))


def test_concurrent_drainers_and_queued_writers_preserve_every_entry(store, admin, monkeypatch):
    monkeypatch.setattr(journal, "BATCH", 5)
    monkeypatch.setattr(journal, "WAIT_MS", 20)
    with store.connect() as db, ThreadPoolExecutor(max_workers=12) as pool:
        with transaction(db):
            list(pool.map(lambda i: put(store, i), range(64)))
        assert len(queued(store)) == 64
        list(pool.map(lambda _: journal.recover(store), range(24)))
        while journal.drain(store):
            pass
        rows = [int(r[0]) for r in db.execute("SELECT asset_id FROM audit WHERE actor='test'")]
        assert sorted(rows) == list(range(64))


def test_existing_queue_can_outlast_a_two_second_writer_stall(store, admin, monkeypatch, caplog):
    """Both writers are temporarily unavailable. Never replay a completed request."""
    with journal._pending(store, create=True):
        pass
    started = threading.Event()
    pending = journal._pending

    def observe(*args, **kwargs):
        if kwargs.get("create"):
            started.set()
        return pending(*args, **kwargs)

    monkeypatch.setattr(journal, "_pending", observe)
    with (
        session(create_app(store)) as http,
        store.connect() as db,
        closing(sqlite3.connect(store.root / journal.FILE, isolation_level=None)) as queue,
        ThreadPoolExecutor(1) as pool,
    ):
        before = len(events(db))
        held(db)
        held(queue)
        pending_response = pool.submit(http.get, ME + "?q=unlogged-text", headers=admin)
        assert started.wait(3)
        time.sleep(2.35)
        queue.rollback()
        response = pending_response.result(timeout=6)
        assert response.status_code == 200
        assert len(queued(store)) == 1 and len(events(db)) == before
        db.rollback()
    while journal.drain(store):
        pass
    with store.connect() as db:
        assert len(events(db)) == before + 1
    assert not queued(store)
    messages = [r.getMessage() for r in caplog.records if r.name == journal.log.name]
    assert len(messages) == 1
    assert "target=queue acquire_ms=" in messages[0] and "write_ms=" in messages[0]
    assert all(value not in messages[0] for value in (ME, "unlogged-text", str(store.root)))


@pytest.mark.parametrize("warm", [False, True], ids=["initial-wal", "existing-queue"])
@pytest.mark.parametrize("release", ["manifest", "queue", "neither"])
def test_both_writers_contended(store, admin, monkeypatch, caplog, warm, release):
    """Only release a writer after the request actually reaches the locked queue."""
    path = store.root / journal.FILE
    if warm:
        with journal._pending(store, create=True):
            pass
    else:
        path.touch(mode=0o600)
    pending = journal._pending
    entered = threading.Event()
    retried = threading.Event()

    def observe(*args, **kwargs):
        if kwargs.get("create"):
            (retried if entered.is_set() else entered).set()
        return pending(*args, **kwargs)

    monkeypatch.setattr(journal, "_pending", observe)
    monkeypatch.setattr(journal, "QUEUE_SECONDS", 0.8)
    with (
        session(create_app(store)) as http,
        store.connect() as db,
        closing(sqlite3.connect(path, isolation_level=None)) as queue,
        ThreadPoolExecutor(1) as pool,
    ):
        before = len(events(db))
        held(db)
        queue.execute("BEGIN IMMEDIATE" if warm else "BEGIN EXCLUSIVE")
        request = pool.submit(http.get, ME + "?q=unlogged-text", headers=admin)
        assert entered.wait(3)
        if release == "manifest":
            db.rollback()
        elif release == "queue":
            assert retried.wait(3)
            queue.rollback()
        response = request.result(timeout=5)
        if release == "neither":
            assert response.status_code == 503
            assert response.headers["cache-control"] == "private, no-store"
            assert "scopes" not in response.text
            errors = [r.getMessage() for r in caplog.records if r.name == journal.log.name]
            assert len(errors) == 1
            assert "SQLITE_BUSY" in errors[0] and "code=5" in errors[0]
            assert int(errors[0].split("elapsed_ms=")[-1]) >= 700
            assert ("queue_begin" if warm else "queue_wal") in errors[0]
            assert all(value not in errors[0] for value in (ME, "unlogged-text", str(store.root)))
        else:
            assert response.status_code == 200
        if release == "queue":
            assert len(queued(store)) == 1
        assert len(events(db)) == before + (release == "manifest")
        queue.rollback()
        db.rollback()
    journal.drain(store)
    with store.connect() as db:
        assert len(events(db)) == before + (release != "neither")
    assert queued(store) == []


@pytest.mark.parametrize("target", ["manifest", "queue"])
@pytest.mark.parametrize("stage", ["insert", "commit"])
def test_busy_after_audit_insert_is_not_retried(store, admin, monkeypatch, caplog, target, stage):
    """A failure reported after a real commit must never create a second record."""
    connect = sqlite3.connect
    writes = []

    class Fault(sqlite3.Connection):
        wrote = False

        def fail(self):
            exc = sqlite3.OperationalError("private-error-text")
            exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
            exc.sqlite_errorname = "SQLITE_BUSY"
            raise exc

        def execute(self, sql, *args):
            result = super().execute(sql, *args)
            if sql == journal.AUDIT_INSERT or sql.startswith("INSERT INTO pending"):
                assert self.in_transaction
                if target == "queue":
                    assert super().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                    assert super().execute("PRAGMA synchronous").fetchone()[0] == 2
                writes.append("manifest" if sql == journal.AUDIT_INSERT else "queue")
                self.wrote = True
                if stage == "insert":
                    self.fail()
            return result

        def commit(self):
            super().commit()
            if self.wrote and stage == "commit":
                self.fail()

    with store.connect() as db, closing(session(create_app(store))) as http:
        before = len(events(db))
        if target == "queue":
            held(db)
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Fault, **kw))
            response = http.get(ME, headers=admin)
        assert response.status_code == 503
        assert writes == [target]
        assert f"{target}_{stage}" in caplog.text
        assert "private-error-text" not in response.text + caplog.text
        db.rollback()
        journal.drain(store)
        assert len(events(db)) == before + (stage == "commit")
        assert not queued(store)


@pytest.mark.parametrize("kind", ["wal", "shm", "unsafe", "persistent", "database"])
def test_reinspect_only_unlinked_private_sidecars(store, admin, monkeypatch, kind):
    with journal._pending(store, create=True):
        pass
    database = store.root / journal.FILE
    path = (
        database
        if kind == "database"
        else database.with_name(journal.FILE + ("-shm" if kind == "shm" else "-wal"))
    )
    if kind == "unsafe":
        path.symlink_to(database)
    stale = SimpleNamespace(st_mode=database.stat().st_mode, st_nlink=0)
    original = Path.lstat
    seen = 0

    def lstat(current):
        nonlocal seen
        if current == path:
            seen += 1
            if seen == 1 or kind == "persistent":
                return stale
        return original(current)

    monkeypatch.setattr(Path, "lstat", lstat)
    if kind in {"wal", "shm"}:
        assert queued(store) == []
    else:
        with pytest.raises(OSError, match="Unsafe audit storage"):
            queued(store)
    assert seen == (1 if kind == "database" else 2)


@pytest.mark.parametrize("reuse", [True, False])
def test_backup_and_current_authority_include_unmerged_audit(
    store, admin, tmp_path, monkeypatch, reuse
):
    monkeypatch.setattr(journal, "WAIT_MS", 1)
    folder = tmp_path / "snapshot"
    options = {}
    if reuse:
        previous = tmp_path / "previous"
        receipt = recovery.backup(store, previous)
        options.update(link_from=previous, expected=receipt["manifest_sha256"])
    with store.connect() as db:
        n = len(events(db))
        with transaction(db):
            put(store, 1)
        receipt = recovery.backup(store, folder, **options)
        assert len(queued(store)) == 1 and len(events(db)) == n
        archived = folder / "snapshot.sqlite"
        with closing(sqlite3.connect(archived.as_uri() + "?mode=ro&immutable=1", uri=True)) as saved:
            assert len(events(saved)) == n + 1
        assert recovery.verify_backup(folder, expected=receipt["manifest_sha256"])["pinned"]
        with transaction(db):
            put(store, 2)
        # Copying a backup is not a queue acknowledgement.
        recovered = Store(tmp_path / "restored")
        recovery.restore(store, folder, recovered.root, expected=receipt["manifest_sha256"])
        assert len(queued(store)) == 2 and len(events(db)) == n
        with recovered.connect() as conn:
            assert len(events(conn)) == n + 3  # includes the restore audit
            assert [
                r[0] for r in conn.execute("SELECT asset_id FROM audit WHERE actor='test' ORDER BY id")
            ] == ["1", "2"]
        assert journal.drain(store) == 2
        assert len(events(db)) == n + 2


def test_frozen_pending_view_never_reinserts_drained_events(store, admin, monkeypatch):
    monkeypatch.setattr(journal, "WAIT_MS", 1)
    with store.connect() as db:
        with transaction(db):
            put(store, 1)
        with journal.capture(store) as include:
            assert journal.drain(store) == 1
            with transaction(db):
                include(db)
        assert db.execute("SELECT count(*) FROM audit WHERE actor='test'").fetchone()[0] == 1


@pytest.mark.parametrize("bad", ["symlink", "hardlink", "permissions", "damaged", "sidecar"])
def test_cannot_record_returns_no_success_body_or_secret(store, admin, tmp_path, bad, monkeypatch):
    monkeypatch.setattr(journal, "WAIT_MS", 5)
    file = store.root / journal.FILE
    other = tmp_path / "foreign"
    other.write_bytes(b"private-example")
    other.chmod(0o600)
    if bad == "symlink":
        file.symlink_to(other)
    elif bad == "hardlink":
        os.link(other, file)
    elif bad == "permissions":
        file.touch()
        file.chmod(0o644)
    elif bad == "damaged":
        file.write_bytes(b"not a database" * 40)
        file.chmod(0o600)
    else:
        file.with_name(file.name + "-wal").symlink_to(other)
    with session(create_app(store)) as http, store.connect() as db, transaction(db):
        reply = http.get(ME, headers=admin)
        assert reply.status_code == 503
        assert reply.headers["cache-control"] == "private, no-store"
        assert "scopes" not in reply.text and "private-example" not in reply.text
        assert str(tmp_path) not in reply.text
    assert other.read_bytes() == b"private-example"


def test_no_queue_for_success_or_permanent_database_failures(store, admin):
    put(store, 1)
    assert not (store.root / journal.FILE).exists()
    with store.connect() as db:
        db.execute(
            "CREATE TRIGGER deny BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT,'fixture'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        put(store, 2)
    assert not (store.root / journal.FILE).exists()


def test_invalid_queue_is_not_bypassed_when_manifest_recovers(store, admin, monkeypatch):
    path = store.root / journal.FILE
    path.write_bytes(b"not a database" * 40)
    path.chmod(0o600)
    original = journal._pending
    monkeypatch.setattr(journal, "WAIT_MS", 0)
    with store.connect() as db:
        before = events(db)
        held(db)

        def unlock(*args, **kwargs):
            db.rollback()
            return original(*args, **kwargs)

        monkeypatch.setattr(journal, "_pending", unlock)
        with pytest.raises(sqlite3.DatabaseError) as failed:
            put(store, 1)
        assert failed.value.sqlite_errorcode == sqlite3.SQLITE_NOTADB
        assert events(db) == before


def test_corrupt_pending_event_is_retained_and_stops_backup(store, admin, monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "WAIT_MS", 5)
    with store.connect() as db, transaction(db):
        put(store, 1)
    with journal._pending(store, create=True) as (q, _):
        q.execute("UPDATE pending SET event='[]'")
    assert journal.recover(store) == 0 and len(queued(store)) == 1
    with pytest.raises(sqlite3.DatabaseError):
        recovery.backup(store, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
