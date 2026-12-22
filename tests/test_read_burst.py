"""Deterministic interleavings of short background publications with readers."""

import pytest
from fastapi import HTTPException

from kb import db, knowledge
from kb.access import revoke
from kb.db import advance, consistent_read, generation, transaction


def change(store, field="index_generation", *, who=None):
    with store.connect() as writer, transaction(writer):
        advance(writer, field, collection="internal-docs")
        if who is not None:
            revoke(writer, "local", who)


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_five_index_publications_during_read(store, client, key, monkeypatch, mode):
    reader = key(scopes=["search"], search_collections=["products-docs"])
    original = knowledge.query
    with store.connect() as manifest:
        start = generation(manifest)
    events = []

    def read(*args, **kwargs):
        result = original(*args, **kwargs)
        events.append("read")
        if events.count("read") <= 2:
            change(store)
        return result

    def wait(seconds):
        assert seconds == 0.025
        events.append("pause")
        if events.count("pause") <= 3:
            change(store)

    monkeypatch.setattr(knowledge, "query", read)
    monkeypatch.setattr(db, "sleep", wait)
    body = {"q": "Scout7 Flash", "retrieval": "local"}
    res = client.post("/api/v1/" + mode, headers=reader, json=body).raise_for_status().json()
    assert (
        events[:2] == ["read"] * 2
        and events[2:6] == ["pause"] * 4
        and events[6:] == ["read"] * (2 if mode == "search" else 1)
    )
    assert res["index_generation"] == start.index + 5 and not res["results"]
    events.clear()
    monkeypatch.setattr(knowledge, "query", original)
    assert client.post("/api/v1/" + mode, headers=reader, json=body).raise_for_status().json() == res
    assert events == []


def test_revoked_while_waiting_never_runs_a_third_search(store, client, key, monkeypatch):
    reader = key(scopes=["search"], search_collections=["products-docs"])
    who = client.get("/api/v1/me", headers=reader).json()["id"]
    original = knowledge.query
    attempts = []

    def read(*args, **kwargs):
        attempts.append(True)
        change(store)
        return original(*args, **kwargs)

    def wait(_):
        with store.connect() as other, transaction(other):
            revoke(other, "local", who)

    monkeypatch.setattr(knowledge, "query", read)
    monkeypatch.setattr(db, "sleep", wait)
    r = client.post("/api/v1/search", headers=reader, json={"q": "Scout7 Flash", "retrieval": "local"})
    assert r.status_code == 401 and "results" not in r.json() and len(attempts) == 2


class Reader:
    def recheck(self, manifest):
        assert not manifest.in_transaction


def test_continuous_publications_are_bounded_without_a_stale_response(store, admin, monkeypatch):
    pauses = []
    attempts = []

    def wait(seconds):
        pauses.append(seconds)
        change(store)

    monkeypatch.setattr(db, "sleep", wait)

    @consistent_read
    def observe(store, manifest, user, *, snapshot):
        attempts.append(snapshot.index)
        change(store)
        return {"index_generation": snapshot.index}

    with store.connect() as manifest, pytest.raises(HTTPException) as info:
        observe(store, manifest, Reader())
    assert info.value.status_code == 409 and len(attempts) == 3
    assert pauses == [0.025] * 4


def test_catalog_only_watch_ignores_background_index_but_rechecks_the_catalog(
    store, admin, monkeypatch
):
    pauses = []
    attempts = []

    def wait(seconds):
        pauses.append(seconds)
        change(store)

    monkeypatch.setattr(db, "sleep", wait)

    @consistent_read
    def observe(store, manifest, user, *, snapshot):
        attempts.append(snapshot.catalog)
        if len(attempts) < 3:
            change(store, "catalog_generation")
        return {"catalog_generation": snapshot.catalog}

    with store.connect() as manifest:
        assert observe(store, manifest, Reader()) == {
            "catalog_generation": generation(manifest).catalog
        }
    assert len(attempts) == 3 and len(pauses) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 409, 503])
def test_direct_errors_are_never_retried(store, admin, monkeypatch, status):
    attempts = []
    monkeypatch.setattr(db, "sleep", lambda _: pytest.fail("should not pause"))

    @consistent_read
    def observe(store, manifest, user, *, snapshot):
        attempts.append(True)
        change(store)
        raise HTTPException(status, "not available")

    with store.connect() as manifest, pytest.raises(HTTPException) as info:
        observe(store, manifest, Reader())
    assert info.value.status_code == status and len(attempts) == 1
