"""Operational invariants shared by interactive requests and the title worker."""

import math
import multiprocessing
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from kb import models, titles, vectors
from kb.db import Store, generation
from kb.originals import blob_path
from kb.pdf_review import Review
from kb.review_policy import configure
from tests.test_models import deadline, seed, settings, simulate
from tests.test_semantic import Probe


@pytest.fixture
def model(store, admin, tmp_path):
    seed(store)
    probe = Probe()
    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    try:
        yield rt, probe.requests
    finally:
        rt.close()


def test_title_watcher_cannot_send_from_a_superseded_policy(store, model):
    rt, requests = model
    changed = replace(store, pdf_review=Review({"a" * 64: "source_only"}))
    plan = configure(changed)
    configure(changed, plan["head"], plan["candidate"])
    with pytest.raises(HTTPException, match="Review policy mismatch"):
        vectors.refresh(store, rt)
    assert not requests
    assert vectors.refresh(changed, rt)["embedded"] > 0
    assert requests


def test_status_validates_seals_and_invalidates_aggregates_on_wal_change(store, model, monkeypatch):
    rt, requests = model
    vectors.refresh(store, rt)
    checks = 0
    validate = titles.valid

    def counted(*args):
        nonlocal checks
        checks += 1
        return validate(*args)

    monkeypatch.setattr(titles, "valid", counted)
    with store.connect(index=True) as idx:
        # Hold the WAL open. The main SQLite file can remain byte-identical.
        idx.execute("SELECT count(*) FROM titles").fetchone()
        first = vectors.status(store, rt)
        assert first["state"] == "ready"
        first["titles"]["unique"] = -1
        for _ in range(3):
            assert vectors.status(store, rt)["titles"]["unique"] == 6
        assert checks == 1
        # Counts are reusable. Provider authorization is always live.
        rt.settings.key_file.chmod(0o644)
        assert vectors.status(store, rt)["state"] == "degraded"
        rt.settings.key_file.chmod(0o600)
        assert vectors.status(store, rt)["state"] == "ready"
        assert checks == 1
        idx.execute("DELETE FROM titles WHERE kind='document'")
        assert vectors.status(store, rt)["state"] == "degraded"
        assert vectors.status(store, rt)["state"] == "degraded"
        assert checks == 2
        with pytest.raises(models.Unavailable, match="invalid_title"):
            vectors.refresh(store, rt)
        assert len(requests) == 1


def test_damaged_line_numbers_are_rejected_and_repair_is_observed(store, model):
    rt, requests = model
    vectors.refresh(store, rt)
    with store.connect(index=True) as idx:
        line = idx.execute("SELECT min(line) FROM titles WHERE kind='field'").fetchone()[0]
        idx.execute("UPDATE titles SET line='invalid' WHERE kind='field' AND line=?", (line,))
        assert vectors.status(store, rt)["state"] == "degraded"
        with pytest.raises(models.Unavailable, match="invalid_title"):
            vectors.refresh(store, rt)
        idx.execute("UPDATE titles SET line=? WHERE line='invalid'", (line,))
        assert vectors.status(store, rt)["state"] == "ready"
        assert len(requests) == 1


def test_admin_requests_share_only_one_validation_per_version(store, model, monkeypatch):
    rt, _ = model
    vectors.refresh(store, rt)
    calls = []
    validate = titles.valid

    def counted(*args):
        calls.append(1)
        return validate(*args)

    monkeypatch.setattr(titles, "valid", counted)
    with ThreadPoolExecutor(max_workers=6) as pool:
        states = list(pool.map(lambda _: vectors.status(store, rt)["state"], range(15)))
    assert set(states) == {"ready"}
    assert len(calls) == 1


def test_batch_completing_during_status_does_not_report_a_failure(store, model, monkeypatch):
    rt, _ = model
    original = vectors.scan

    def during(*args, **kwargs):
        result = original(*args, **kwargs)
        if not kwargs.get("verify"):
            vectors.refresh(store, rt)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(vectors, "scan", during)
        assert vectors.status(store, rt)["state"] == "warming"
    assert vectors.status(store, rt)["state"] == "ready"


def test_full_scan_does_not_fill_the_query_cache(store, model):
    rt, requests = model
    vectors.refresh(store, rt)
    label = titles.hash_label("Device")
    vector = vectors.stored(store.root, [label])
    assert label in vector
    previous = vectors._decode.cache_info()
    assert vectors.status(store, rt)["state"] == "ready"
    assert not vectors.refresh(store, rt)["batches"]
    assert vectors._decode.cache_info() == previous
    assert len(requests) == 1


@pytest.mark.parametrize("squared_first", [True, False])
def test_checked_float32_vectors_keep_the_original_norm_boundaries(monkeypatch, squared_first):
    calls = []

    def measured(*values):
        calls.append(1)
        return math.hypot(*values)

    monkeypatch.setattr(vectors, "_SQUARED_NORM_FIRST", squared_first)
    monkeypatch.setattr(vectors, "math", SimpleNamespace(hypot=measured))
    key = titles.hash_label("dense example")
    dense = vectors.PACK.pack(*([1 / math.sqrt(models.DIMENSIONS)] * models.DIMENSIONS))
    expected = vectors.checksum(key, dense)
    assert vectors.read_vector((key, dense, "0" * 64), cache=False) is None
    assert vectors.read_vector(("other", dense, expected), cache=False) is None
    assert not calls
    assert vectors.read_vector((key, dense, expected), cache=False) == vectors.PACK.unpack(dense)
    assert len(calls) == int(not squared_first)

    edges = (0.99989, 0.9999, 0.99991, 1.00009, 1.0001, 1.00011)
    for x in (*edges, 0, 3.4e38, math.inf, -math.inf, math.nan):
        calls.clear()
        data = vectors.PACK.pack(x, *([0] * (models.DIMENSIONS - 1)))
        vector = vectors.PACK.unpack(data)
        wanted = vector if 0.9999 < math.hypot(*vector) < 1.0001 else None
        assert vectors.read_vector((key, data, vectors.checksum(key, data)), cache=False) == wanted
        assert len(calls) == 1

    # Neither endpoint is exactly representable as a single float32 coordinate.
    for edge in (0.9999, 1.0001):
        data = vectors.PACK.pack(edge, *([0] * (models.DIMENSIONS - 1)))
        monkeypatch.setattr(vectors.math, "hypot", lambda *values, norm=edge: norm)
        assert vectors.read_vector((key, data, vectors.checksum(key, data)), cache=False) is None


class StopWatch(Exception):
    pass


def watch_for(store, rt, monkeypatch, actions):
    steps = iter(actions)

    def tick(seconds):
        assert seconds == 30
        action = next(steps, None)
        if action is None:
            raise StopWatch
        action()

    monkeypatch.setattr(vectors.Settings, "from_env", lambda: rt.settings)
    monkeypatch.setattr(vectors, "Runtime", lambda *_: rt)
    monkeypatch.setattr(vectors, "time", SimpleNamespace(sleep=tick))
    with pytest.raises(StopWatch):
        vectors.maintain(store)


def test_watch_repairs_cache_even_when_catalog_and_parser_are_unchanged(store, model, monkeypatch):
    rt, requests = model
    cache = store.root / "title_vectors.sqlite"
    with store.connect() as db:
        start = generation(db)

    def corrupt():
        assert vectors.status(store, rt)["state"] == "ready"
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute(
                "UPDATE vectors SET data=x'00' WHERE text_hash=(SELECT min(text_hash) FROM vectors)"
            )
        assert vectors.status(store, rt)["titles"]["pending"] == 1

    def remove():
        assert vectors.status(store, rt)["state"] == "ready"
        cache.unlink()
        assert vectors.status(store, rt)["titles"]["pending"] == 6

    def healthy():
        assert vectors.status(store, rt)["state"] == "ready"

    watch_for(store, rt, monkeypatch, [corrupt, remove, healthy, healthy])
    assert [len(r["input"]) for r in requests] == [6, 1, 6]
    with store.connect() as db:
        assert generation(db) == start


def test_watch_survives_a_missing_original_without_sending_it(store, model, monkeypatch):
    rt, requests = model
    with store.connect() as db:
        sha = db.execute("SELECT sha256 FROM assets").fetchone()[0]
    blob_path(store, sha).unlink()

    def replace_document():
        assert not requests
        with store.connect() as db:
            assert db.execute("SELECT availability FROM assets").fetchone()[0] == "unavailable"
        seed(store, "# Replacement", expected=1)

    watch_for(store, rt, monkeypatch, [replace_document])
    assert [r["input"] for r in requests] == [["Replacement"]]


def hold_worker(root, config, entered):
    """Hold both locks at a real mock-transport boundary until the parent kills this process."""

    def provider(request):
        entered.set()
        time.sleep(30)
        return simulate(request)

    worker = models.Runtime(root, config, transport=httpx.MockTransport(provider))
    try:
        vectors.refresh(Store(root), worker)
    finally:
        worker.close()


@pytest.mark.parametrize("limit", [1, 2])
def test_cross_process_admission_recovers_after_worker_is_killed(store, admin, tmp_path, limit):
    seed(store)
    config = settings(tmp_path, concurrency=limit)
    rt = models.Runtime(store.root, config, transport=httpx.MockTransport(simulate))
    context = multiprocessing.get_context("spawn")
    entered = context.Event()
    worker = context.Process(target=hold_worker, args=(store.root, config, entered))
    worker.start()
    try:
        try:
            assert entered.wait(timeout=10)
            # No second build, even with spare provider capacity.
            with pytest.raises(models.Unavailable, match="busy"):
                vectors.refresh(store, rt)
            if limit == 1:
                with pytest.raises(models.Unavailable, match="busy"):
                    rt.encode(["query"], deadline=deadline())
            else:
                assert len(rt.encode(["query"], deadline=deadline())) == models.DIMENSIONS
            assert rt.usage.today()["requests"] == limit
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join(timeout=5)
        assert not worker.is_alive()
        assert vectors.refresh(store, rt)["batches"] == 1
        assert vectors.refresh(store, rt)["batches"] == 0
        assert rt.usage.today()["requests"] == limit + 1
    finally:
        rt.close()
        worker.close()
