"""Rotation and validation at the last local boundary before an upstream call."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import httpx
import pytest
from fastapi import HTTPException

from kb import models, titles, vectors
from kb.access import Policy, identify, issue, revoke
from kb.db import advance, transaction
from tests.test_models import PRODUCTS, deadline, seed, settings, simulate


@contextmanager
def waiting(runtime, monkeypatch, operation):
    """Pause a real request at the shared usage database, not in the transport."""
    entered = threading.Event()
    reserve = runtime.usage.reserve

    def start(name):
        entered.set()
        return reserve(name)

    monkeypatch.setattr(runtime.usage, "reserve", start)
    with ThreadPoolExecutor(max_workers=1) as pool, closing(runtime.usage.connect()) as meter:
        meter.execute("BEGIN IMMEDIATE")
        future = pool.submit(operation)
        try:
            assert entered.wait(timeout=3)
            yield future
        finally:
            meter.commit()


@pytest.mark.parametrize("kind", ["query", "identify", "judge"])
def test_revoking_user_during_reservation_prevents_transmission(
    store, admin, tmp_path, monkeypatch, kind
):
    with store.connect() as db, transaction(db):
        grant = issue(
            db,
            Policy(name="reader", scopes=["search"], search_collections=[PRODUCTS]),
            actor="fixture",
        )
    sent = []

    def provider(request):
        sent.append(request.url.path)
        return simulate(request)

    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(provider))

    def operation():
        with store.connect() as db:
            reader = identify(db, token=grant["token"])

            def check_source():
                reader.recheck(db)

            if kind == "query":
                return rt.encode(["test"], deadline=deadline(), before_send=check_source)
            return rt.choose(
                "test", ["sample"], deadline(), identify=kind == "identify", before_send=check_source
            )

    try:
        with waiting(rt, monkeypatch, operation) as job, store.connect() as db, transaction(db):
            revoke(db, "fixture", grant["id"], rotate=True)
        with pytest.raises(HTTPException) as exc:
            job.result()
        assert exc.value.status_code == 401
        assert not sent
        meter = rt.usage.today()
        assert (meter["requests"], meter["failed"], meter["active"]) == (0, 0, 0)
    finally:
        rt.close()


def test_title_eligibility_changes_while_waiting(store, admin, tmp_path, monkeypatch):
    seed(store)
    sent = []

    def provider(request):
        sent.append(request.url.path)
        return simulate(request)

    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(provider))
    try:
        with (
            waiting(rt, monkeypatch, lambda: vectors.refresh(store, rt)) as job,
            store.connect() as db,
        ):
            advance(db)
        with pytest.raises(models.Unavailable, match="catalog_changed"):
            job.result()
        assert not sent and not rt.usage.today()["requests"]
        assert vectors.refresh(store, rt)["pending"] == 0
        assert len(sent) == 1 and rt.usage.today()["requests"] == 1
    finally:
        rt.close()


def test_new_provider_key_is_used_after_waiting(tmp_path, monkeypatch):
    config = settings(tmp_path)
    # simulate checks the current fixture header. The previous file must never be sent.
    replacement = tmp_path / "replacement"
    replacement.write_bytes(config.key_file.read_bytes())
    replacement.chmod(0o600)
    config.key_file.write_bytes(b"outdated-mock-value")
    rt = models.Runtime(tmp_path, config, transport=httpx.MockTransport(simulate))
    try:
        with waiting(rt, monkeypatch, lambda: rt.encode(["Title"])) as job:
            replacement.replace(config.key_file)
        assert len(job.result()) == 1
    finally:
        rt.close()


def test_private_file_checks_do_not_open_a_pipe_or_truncate_oversize_input(tmp_path):
    config = settings(tmp_path)
    config.key_file.write_bytes(b"synthetic-input" + b" " * 512)
    with pytest.raises(models.Unavailable, match="credential"):
        config.authorization()
    config.key_file.unlink()
    os.mkfifo(config.key_file, 0o600)
    # Keep a second endpoint open so a regression cannot hang the entire suite.
    fd = os.open(config.key_file, os.O_RDWR | os.O_NONBLOCK)
    try:
        with pytest.raises(models.Unavailable, match="credential"):
            config.authorization()
    finally:
        os.close(fd)


def test_reuse_checked_bytes_without_reusing_permissions_or_corrupt_payloads(tmp_path, monkeypatch):
    a, b = (
        vectors.Anchor(str(i), "field", 1, name, titles.hash_label(name))
        for i, name in enumerate(["One", "Two"])
    )
    vector = (1.0,) + (0.0,) * (models.DIMENSIONS - 1)
    vectors.put(tmp_path, ((a.key, vector), (b.key, vector)))
    vectors._decode.cache_clear()
    both = vectors.lookup(tmp_path, [a, b])
    assert vectors.lookup(tmp_path, [a]) == {a.key: vector}
    assert vectors._decode.cache_info().hits == 1
    assert vectors.similarity(tmp_path, [a], vector) == {a.key: 1.0}
    data = vectors.PACK.pack(*vector)
    expected = vectors.checksum(a.key, data)
    assert vectors.read_vector((a.key, data, "0" * 64)) is None
    assert vectors.read_vector((a.key, b"\0" * len(data), expected)) is None
    assert vectors.read_vector((b.key, data, expected)) is None
    monkeypatch.setattr(vectors, "stored", lambda *_: pytest.fail("unexpected second read"))
    assert vectors.similarity(tmp_path, [a], vector, lookup=both) == {a.key: 1.0}
    assert not vectors.similarity(tmp_path, [a], vector, lookup={})
