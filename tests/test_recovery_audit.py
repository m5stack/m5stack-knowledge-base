"""Restore the exact authoritative audit, even when the backup has forked."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from kb import recovery, request_audit
from kb.db import Store, audit, busy, transaction
from tests.test_request_audit import put, queued


def events(db):
    return [tuple(r) for r in db.execute("SELECT * FROM audit ORDER BY id")]


@pytest.mark.parametrize("journal", ["wal", "delete"])
def test_fresh_backup_does_not_stage_a_second_full_copy_in_wal(tmp_path, monkeypatch, journal):
    source = Store(tmp_path / "authority")
    source.migrate()
    capture = request_audit.capture
    observed = []

    @contextmanager
    def during(store):
        with capture(store) as include:

            def inspect(db):
                path = db.execute("PRAGMA database_list").fetchone()[2]
                wal = Path(path + "-wal")
                observed.append(wal.stat().st_size if wal.exists() else 0)
                assert db.execute("PRAGMA synchronous").fetchone()[0] >= 2
                include(db)

            yield inspect

    monkeypatch.setattr(request_audit, "capture", during)
    with source.connect() as db:
        assert db.execute(f"PRAGMA journal_mode={journal}").fetchone()[0] == journal
        db.execute("INSERT INTO settings(k,v) VALUES('fixture',zeroblob(7340032))")
        snapshot = tmp_path / "copy"
        result = recovery.backup(source, snapshot)
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == journal
    assert len(observed) == 1 and observed[0] < 65536
    assert recovery.verify_backup(snapshot, expected=result["manifest_sha256"])["pinned"]
    target = tmp_path / "restored"
    assert recovery.restore(source, snapshot, target, expected=result["manifest_sha256"])["pinned"]
    with Store(target).connect() as db:
        assert db.execute("SELECT length(v) FROM settings WHERE k='fixture'").fetchone()[0] == 7340032
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.parametrize("journal", ["wal", "delete"])
def test_same_count_and_max_id_do_not_prove_a_shared_prefix(tmp_path, journal):
    source = Store(tmp_path / "authority %23 # ? 合成")
    source.migrate()
    snapshot = tmp_path / "before"
    dest = Store(tmp_path / "restored")
    with source.connect() as live:
        assert live.execute(f"PRAGMA journal_mode={journal}").fetchone()[0] == journal
        live.execute("PRAGMA wal_autocheckpoint=0")
        original = ["stamp", "one", "first", 201, "group", "doc", 1, "asset", "job", 1024, "hash"]
        changed = ["now", "ONE", "first\0extra", 403, None, "", 2, b"asset", "任务", 0, "different"]
        with transaction(live):
            for n in (*range(1, 12), 14, 2**40):
                live.execute("INSERT INTO audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", [n, *original])
            live.execute("INSERT INTO settings VALUES('request-audit:stale','29')")
        receipt = recovery.backup(source, snapshot)
        with transaction(live):
            # Change each non-ID field in its own row. Also move a row across
            # a gap, leaving the total, first positive ID and final row intact.
            for i, value in enumerate(changed):
                entry = original.copy()
                entry[i] = value
                live.execute(
                    "INSERT OR REPLACE INTO audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", [i + 1, *entry]
                )
            live.execute("UPDATE audit SET id=-7 WHERE id=14")
            live.execute("DELETE FROM settings WHERE k='request-audit:stale'")
        expected = events(live)
        if journal == "wal":
            assert (source.root / "manifest.sqlite-wal").stat().st_size > 0
        recovery.restore(source, snapshot, dest.root, expected=receipt["manifest_sha256"])
        assert events(live) == expected
        with dest.connect() as db:
            actual = events(db)
            assert actual[:-1] == expected
            assert actual[-1][0] == 2**40 + 1 and actual[-1][2:5] == ("local", "restore", 200)
            assert not db.execute("SELECT 1 FROM settings WHERE k='request-audit:stale'").fetchone()


def test_pending_committed_but_unacknowledged_and_new_events(store, tmp_path, monkeypatch):
    store.migrate()
    monkeypatch.setattr(request_audit, "WAIT_MS", 1)
    snapshot = tmp_path / "archive"
    dest = Store(tmp_path / "restored")
    with store.connect() as live:
        with transaction(live):
            put(store, 1)
        receipt = recovery.backup(store, snapshot)
        # A previous drainer committed the event and cursor, then exited
        # before acknowledging its queue. The backup also captured this row.
        with request_audit.capture(store) as include, transaction(live):
            include(live)
        with transaction(live):
            audit(live, "admin", "revoke", 200)
            put(store, 2)
        before = queued(store)
        assert len(before) == 2
        recovery.restore(store, snapshot, dest.root, expected=receipt["manifest_sha256"])
        assert queued(store) == before
        assert [r[8] for r in events(live)] == ["1", None]
        with dest.connect() as db:
            rows = events(db)
            assert rows[:2] == events(live)
            assert [r[8] for r in rows] == ["1", None, "2", None]
            assert rows[-1][3] == "restore"
            assert (
                db.execute("SELECT v FROM settings WHERE k GLOB 'request-audit:*'").fetchone()[0] == "2"
            )
        assert request_audit.drain(store) == 2
        assert events(live) == rows[:-1]


def test_pending_snapshot_is_stable_while_the_manifest_writer_is_held(store, tmp_path, monkeypatch):
    store.migrate()
    archive = tmp_path / "archive"
    receipt = recovery.backup(store, archive)
    capture = request_audit.capture
    monkeypatch.setattr(request_audit, "WAIT_MS", 1)

    @contextmanager
    def concurrent(source):
        put(source, 1)
        with capture(source) as include:
            put(source, 2)
            yield include

    monkeypatch.setattr(request_audit, "capture", concurrent)
    dest = Store(tmp_path / "restored")
    recovery.restore(store, archive, dest.root, expected=receipt["manifest_sha256"])
    with dest.connect() as db:
        restored = events(db)
        assert [r[8] for r in restored] == ["1", None]
        assert restored[-1][3] == "restore"
    assert len(queued(store)) == 2
    assert request_audit.drain(store) == 2
    with store.connect() as db:
        assert [r[8] for r in events(db)] == ["1", "2"]


def copy_before_change(source, tmp_path):
    source.migrate()
    dest = Store(tmp_path / "destination")
    dest.migrate()
    with source.connect() as live, dest.connect() as db:
        audit(live, "test", "before", 200)
        live.backup(db)
        audit(live, "test", "after", 200)
    return dest


@pytest.mark.parametrize("crash", [False, True])
def test_writer_exclusion_readonly_origin_and_rollback(store, tmp_path, monkeypatch, crash):
    dest = copy_before_change(store, tmp_path)
    capture = request_audit.capture
    entered = []

    class Interrupted(BaseException):
        pass

    @contextmanager
    def observe(authority):
        with capture(authority) as include:

            def inspect(db):
                entered.append(True)
                assert db.in_transaction
                for source in (authority, dest):
                    with source.connect() as other:
                        other.execute("PRAGMA busy_timeout=0")
                        with pytest.raises(sqlite3.OperationalError) as caught:
                            other.execute("BEGIN IMMEDIATE")
                        assert busy(caught.value)
                with pytest.raises(sqlite3.OperationalError) as denied:
                    db.execute("DELETE FROM audit_origin.audit")
                assert denied.value.sqlite_errorcode & 255 == sqlite3.SQLITE_READONLY
                assert [row[3] for row in events(db)] == ["before", "after"]
                include(db)
                if crash:
                    raise Interrupted

            yield inspect

    monkeypatch.setattr(request_audit, "capture", observe)
    with dest.connect() as db:
        if crash:
            with pytest.raises(Interrupted):
                recovery.reconcile(store, db)
        else:
            recovery.reconcile(store, db)
        assert entered == [True] and not db.in_transaction
        assert "audit_origin" not in {r[1] for r in db.execute("PRAGMA database_list")}
        assert [r[3] for r in events(db)] == (["before"] if crash else ["before", "after", "restore"])
    with store.connect() as live, transaction(live):
        assert [r[3] for r in events(live)] == ["before", "after"]


@pytest.mark.parametrize(
    "trigger",
    [
        "BEFORE INSERT ON audit WHEN NEW.action='after' BEGIN SELECT RAISE(IGNORE); END",
        "AFTER INSERT ON audit BEGIN UPDATE audit SET actor='changed' WHERE id=NEW.id; END",
    ],
)
def test_unexpected_changes_cannot_publish_an_incorrect_audit(store, tmp_path, trigger):
    dest = copy_before_change(store, tmp_path)
    with dest.connect() as db:
        db.execute("CREATE TRIGGER wrong_insert " + trigger)
        with pytest.raises(HTTPException, match="Audit copy failed"):
            recovery.reconcile(store, db)
        assert [r[3] for r in events(db)] == ["before"]
        assert not db.in_transaction


@pytest.mark.parametrize(
    "trigger",
    [
        "BEFORE DELETE ON audit BEGIN SELECT RAISE(IGNORE); END",
        """AFTER DELETE ON audit BEGIN
             INSERT INTO audit(id,timestamp,actor,action,result) VALUES(OLD.id,'old','stale','old',200);
           END""",
    ],
)
def test_failed_deletion_must_not_silently_keep_a_fork(store, tmp_path, trigger):
    dest = copy_before_change(store, tmp_path)
    with dest.connect() as db:
        db.execute("UPDATE audit SET actor='wrong branch'")
        db.execute("CREATE TRIGGER keep_old " + trigger)
        with pytest.raises(HTTPException, match="Audit branch mismatch"):
            recovery.reconcile(store, db)
        assert not db.in_transaction
        assert [r[2] for r in events(db)] == ["wrong branch"]
        assert not db.execute("SELECT 1 FROM sqlite_temp_master WHERE name='stale_audit'").fetchone()


def test_replaced_authority_path_aborts_before_publication(store, tmp_path, monkeypatch):
    store.migrate()
    other = Store(tmp_path / "other")
    other.migrate()
    archive = tmp_path / "backup"
    receipt = recovery.backup(store, archive)
    authority = Store(tmp_path / "alias")
    authority.root.symlink_to(store.root, target_is_directory=True)
    capture = request_audit.capture

    @contextmanager
    def swapped(source):
        with capture(source) as include:
            yield include
        authority.root.unlink()
        authority.root.symlink_to(other.root, target_is_directory=True)

    monkeypatch.setattr(request_audit, "capture", swapped)
    target = tmp_path / "unpublished"
    with pytest.raises(HTTPException, match="Authority changed"):
        recovery.restore(authority, archive, target, expected=receipt["manifest_sha256"])
    assert not target.exists() and not list(tmp_path.glob(".kb-partial-*"))
