"""Exercise real WAL contention. The event must be durable before returning a result."""

import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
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
