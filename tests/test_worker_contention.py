"""Exercise manifest and derived-index writer contention without a service."""

import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from kb import worker
from kb.db import Store, advance, generation, now, transaction
from kb.originals import blob_path, lookup, publish, stage


@pytest.fixture
def queue(store, monkeypatch):
    store.migrate()
    worker.ensure_index(store)
    connect = Store.connect

    @contextmanager
    def immediate(self, **kw):
        with connect(self, **kw) as db:
            # Exercise genuine SQLite timeout failures without a 15s test stall.
            db.execute("PRAGMA busy_timeout=0")
            yield db

    monkeypatch.setattr(Store, "connect", immediate)
    return store


def enqueue(store):
    blob = stage(store, "probe.md", b"# Offline fixture\n\nConcurrency probe.\n")
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "products-docs",
            "probe",
            {"path": "probe.md", "kind": "document", "source": "fixture", "source_rev": "1"},
            blob,
            expected=0,
        )


def receipt(db, job):
    return tuple(
        db.execute("SELECT status,claim,error FROM jobs WHERE job_id=?", (job["job_id"],)).fetchone()
    )


def test_idle_cli_does_not_take_a_manifest_write_lock(queue):
    with queue.connect() as writer, transaction(writer):
        # Separate interpreter with the normal Store timeout and worker CLI.
        result = subprocess.run(
            [sys.executable, "-m", "kb.cli", "worker", "--once"],
            cwd=Path(worker.__file__).resolve().parents[1],
            env={"KB_HOME": str(queue.root), "PYTHONDONTWRITEBYTECODE": "1"},
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.stdout.strip() == "{}"


def test_idle_including_fresh_ticket_and_already_pruned_rows_is_read_only(queue):
    doc = enqueue(queue)
    with queue.connect() as db, queue.connect() as writer:
        ticket = worker.claim(db)
        with transaction(writer):
            assert worker.claim(db) is None
            assert worker.run(queue, once=True) == {}
        assert worker.process(queue, db, ticket) == "ready"
        with transaction(writer):
            writer.execute("UPDATE documents SET deleted_at=? WHERE doc_id=?", (now(), doc["doc_id"]))
            advance(writer)
        before = generation(db)
        assert worker.run(queue, once=True) == {}
        assert generation(db).index == before.index + 1
        with queue.connect(index=True) as index:
            assert not index.execute("SELECT 1 FROM extracted").fetchone()
        with transaction(writer):
            assert worker.run(queue, once=True) == {}
            assert generation(db).index == before.index + 1


def test_claim_rechecks_winner_and_never_replays_an_expired_ticket(queue):
    enqueue(queue)
    with queue.connect() as db, queue.connect() as other:
        winner = []

        def race(sql):
            if sql == "BEGIN IMMEDIATE" and not winner:
                winner.append(worker.claim(other))

        # The other writer wins precisely between the probe and our transaction.
        db.set_trace_callback(race)
        assert worker.claim(db) is None
        db.set_trace_callback(None)
        (first,) = winner
        assert receipt(db, first) == ("processing", first["claim"], None)
        with transaction(other):
            other.execute("UPDATE jobs SET updated_at='2000-01-01' WHERE job_id=?", (first["job_id"],))
        second = worker.claim(db)
        assert second["job_id"] == first["job_id"] and second["claim"] != first["claim"]
        before = generation(db)
        assert worker.process(queue, other, first) == "superseded"
        assert receipt(db, second) == ("processing", second["claim"], None)
        assert worker.process(queue, db, second) == "ready"
        assert worker.process(queue, other, second) == "superseded"
        assert receipt(db, second) == ("ready", None, None)
        assert generation(db).index == before.index + 1


def test_once_timeout_is_not_success_or_an_index_failure(queue, monkeypatch):
    doc = enqueue(queue)
    monkeypatch.setattr(worker.time, "sleep", lambda _: pytest.fail("unexpected additional wait"))
    with queue.connect() as db, queue.connect() as writer:
        with transaction(writer), pytest.raises(sqlite3.OperationalError) as exc:
            worker.run(queue, once=True)
        assert exc.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert receipt(db, doc) == ("pending", None, None)
        job = worker.claim(db)
        with queue.connect(index=True) as index, transaction(index):
            with pytest.raises(sqlite3.OperationalError) as exc:
                worker.process(queue, db, job)
            assert exc.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert not db.in_transaction
        assert receipt(db, doc) == ("processing", job["claim"], None)
        assert lookup(db, doc["asset_id"])["parse_status"] == "pending"
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 0
        assert worker.process(queue, db, job) == "ready"


@pytest.mark.parametrize("supersede", [False, True])
def test_busy_index_retries_the_same_ticket_outside_transactions(queue, monkeypatch, supersede):
    doc = enqueue(queue)
    calls = []
    parse = worker.parse_source

    def count(*args):
        calls.append("parse")
        return parse(*args)

    monkeypatch.setattr(worker, "parse_source", count)
    with queue.connect() as db, queue.connect() as other, queue.connect(index=True) as writer:
        job = worker.claim(db)
        writer.execute("BEGIN IMMEDIATE")

        def release(seconds):
            assert seconds > 0 and not db.in_transaction
            calls.append("backoff")
            with transaction(other):
                assert receipt(other, doc) == ("processing", job["claim"], None)
                assert lookup(other, doc["asset_id"])["parse_status"] == "pending"
                if supersede:
                    assert worker.reindex(other, "fixture", doc_id=doc["doc_id"]) == 1
            writer.rollback()

        monkeypatch.setattr(worker.time, "sleep", release)
        expected = "superseded" if supersede else "ready"
        assert worker.process(queue, db, job, wait=True) == expected
        assert calls == ["parse", "backoff"]
        assert receipt(db, doc) == (expected, None, None)
        assert writer.execute("SELECT count(*) FROM extracted").fetchone()[0] == int(not supersede)
        if supersede:
            assert worker.run(queue, once=True) == {"ready": 1}


def test_source_contention_extended_codes_and_capped_delays(queue, monkeypatch):
    doc = enqueue(queue)
    parse = worker.parse_source
    pauses = []

    def transient(*args):
        if len(pauses) < 8:
            code = (sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED_SHAREDCACHE)[len(pauses) % 2]
            error = sqlite3.OperationalError("unrelated message")
            error.sqlite_errorcode = code
            raise error
        return parse(*args)

    monkeypatch.setattr(worker, "parse_source", transient)
    monkeypatch.setattr(worker.time, "sleep", pauses.append)
    with queue.connect() as db:
        assert worker.process(queue, db, worker.claim(db), wait=True) == "ready"
        assert receipt(db, doc) == ("ready", None, None)
        assert pauses == [0.25, 0.5, 1, 2, 4, 5, 5, 5]
        assert not db.execute("SELECT 1 FROM incidents").fetchone()


def test_permanent_index_error_still_records_failure(queue, monkeypatch):
    doc = enqueue(queue)
    monkeypatch.setattr(worker.time, "sleep", lambda _: pytest.fail("not lock contention"))
    with queue.connect() as db:
        job = worker.claim(db)
        (queue.root / "index.sqlite").write_bytes(b"not a sqlite database" * 100)
        assert worker.process(queue, db, job, wait=True) == "failed"
        assert receipt(db, doc) == ("failed", None, "index_unavailable")
        item = lookup(db, doc["asset_id"])
        assert item["parse_status"] == "failed" and item["availability"] == "available"
        with pytest.raises(sqlite3.DatabaseError) as exc:
            worker.run(queue)
        assert exc.value.sqlite_errorcode == sqlite3.SQLITE_NOTADB


@pytest.mark.parametrize("phase", ["startup", "claim", "prune"])
def test_daemon_retries_then_returns_to_idle(queue, monkeypatch, phase):
    class StopWorker(Exception):
        pass

    doc = enqueue(queue)
    if phase == "prune":
        assert worker.run(queue, once=True) == {"ready": 1}
        with queue.connect() as db, transaction(db):
            db.execute("UPDATE documents SET deleted_at=? WHERE doc_id=?", (now(), doc["doc_id"]))
            advance(db)

    pauses = []
    with queue.connect(index=phase == "startup") as writer:
        writer.execute("BEGIN IMMEDIATE")

        def pause(seconds):
            pauses.append(seconds)
            if len(pauses) == 1:
                writer.rollback()
                return
            raise StopWorker

        monkeypatch.setattr(worker.time, "sleep", pause)
        with pytest.raises(StopWorker):
            worker.run(queue)
        assert pauses == [0.25, 1]
    with queue.connect() as db, queue.connect(index=True) as index:
        assert receipt(db, doc) == ("ready", None, None)
        assert index.execute("SELECT count(*) FROM extracted").fetchone()[0] == int(phase != "prune")


def test_recheck_if_an_original_was_repaired_during_contention(queue, monkeypatch):
    doc = enqueue(queue)
    with queue.connect() as db, queue.connect() as writer:
        job = worker.claim(db)
        item = lookup(db, doc["asset_id"])
        file = blob_path(queue, item["sha256"])
        saved = file.with_suffix(".saved")
        file.rename(saved)
        writer.execute("BEGIN IMMEDIATE")
        paused = []

        def release(seconds):
            assert seconds > 0 and not paused
            paused.append(seconds)
            assert receipt(db, job) == ("processing", job["claim"], None)
            assert not db.execute("SELECT 1 FROM incidents").fetchone()
            saved.rename(file)
            writer.rollback()

        monkeypatch.setattr(worker.time, "sleep", release)
        assert worker.process(queue, db, job, wait=True) == "ready"
        assert paused and receipt(db, doc) == ("ready", None, None)
        assert lookup(db, doc["asset_id"])["availability"] == "available"
        assert not db.execute("SELECT 1 FROM incidents").fetchone()


def test_publication_encoding_error_rolls_back_and_marks_job_failed(queue, monkeypatch):
    doc = enqueue(queue)
    publish_index = worker.knowledge.publish

    def invalid_after_insert(*args):
        publish_index(*args)
        "\ud800".encode()

    monkeypatch.setattr(worker.knowledge, "publish", invalid_after_insert)
    assert worker.run(queue, once=True) == {"failed": 1}
    with queue.connect() as db, queue.connect(index=True) as index:
        assert receipt(db, doc) == ("failed", None, "parse_failed")
        assert not index.execute("SELECT 1 FROM extracted").fetchone()


@pytest.mark.parametrize("phase", ["parse", "publish"])
def test_heartbeat_retains_ticket_during_long_work(queue, monkeypatch, phase):
    from threading import Event

    enqueue(queue)
    renewed = Event()
    renew = worker._renew
    operation = "parse_source" if phase == "parse" else "finish"
    original = getattr(worker, operation)

    def observe(*args):
        result = renew(*args)
        if result:
            renewed.set()
        return result

    def slow(*args):
        with queue.connect() as other:
            other.execute("UPDATE jobs SET updated_at='2000-01-01'")
            renewed.clear()
            assert renewed.wait(3)
            assert worker.claim(other) is None
        return original(*args)

    monkeypatch.setattr(worker, "_HEARTBEAT_SECONDS", 0.025)
    monkeypatch.setattr(worker, "_renew", observe)
    monkeypatch.setattr(worker, operation, slow)
    assert worker.run(queue, once=True) == {"ready": 1}


def test_failed_heartbeat_cannot_retake_replaced_ticket(queue, monkeypatch):
    from threading import Event

    enqueue(queue)
    failed = Event()
    renew = worker._renew
    parse = worker.parse_source

    def break_renewal(*args):
        failed.set()
        raise OSError("unavailable")

    with queue.connect() as db, queue.connect() as other:
        first = worker.claim(db)

        def replace(*args):
            assert failed.wait(3)
            other.execute("UPDATE jobs SET updated_at='2000-01-01'")
            second = worker.claim(other)
            assert second["claim"] != first["claim"]
            assert not renew(queue, first)
            parsed = parse(*args)
            assert worker.finish(queue, other, second, parsed) == "ready"
            return parsed

        monkeypatch.setattr(worker, "_HEARTBEAT_SECONDS", 0.025)
        monkeypatch.setattr(worker, "_renew", break_renewal)
        monkeypatch.setattr(worker, "parse_source", replace)
        assert worker.process(queue, db, first) == "superseded"
        assert receipt(db, first) == ("ready", None, None)


def test_expired_attempts_are_bounded_and_reindex_starts_fresh(queue):
    doc = enqueue(queue)
    with queue.connect() as db:
        for _ in range(worker._MAX_ATTEMPTS):
            job = worker.claim(db)
            assert job["job_id"] == doc["job_id"]
            db.execute("UPDATE jobs SET updated_at='2000-01-01'")
        with transaction(db):
            publish(db, "products-docs", "next", {"path": "next.md"}, stage(queue, "next.md", b"OK"))
        assert worker.run(queue, once=True) == {"failed": 1, "ready": 1}
        assert receipt(db, doc) == ("failed", None, "lease_expired")
        assert lookup(db, doc["asset_id"])["parse_status"] == "failed"
        assert worker.process(queue, db, job) == "superseded"
        with transaction(db):
            assert worker.reindex(db, "fixture", doc_id=doc["doc_id"]) == 1
        assert worker.run(queue, once=True) == {"ready": 1}
        assert receipt(db, doc) == ("failed", None, "lease_expired")
