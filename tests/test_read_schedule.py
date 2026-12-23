"""Exercise actual requests interleaved at the local lookup queue."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest

from kb import read_schedule, unified
from kb.db import advance, generation, transaction

BASE = "/api/v1"
SEARCH = {"q": "Scout7 Flash", "retrieval": "local"}


class Held(asyncio.BoundedSemaphore):
    def __init__(self):
        super().__init__(1)
        self.waiting = threading.Event()

    async def acquire(self):
        if self.locked():
            self.waiting.set()
        return await super().acquire()


def call(client, reader, method, mcp):
    args = {"collection": "products-docs"} if method == "list_files" else {"q": "Scout7 Flash"}
    if mcp:
        return client.post(
            "/mcp",
            headers=reader,
            json={
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": method, "arguments": args},
            },
        )
    if method == "list_files":
        return client.get(BASE + "/files", headers=reader, params=args)
    route = "files/search" if method == "find_files" else method
    return client.post(BASE + "/" + route, headers=reader, json=args)


@pytest.mark.parametrize("method", ["search", "facts", "find_files", "list_files"])
@pytest.mark.parametrize("mcp", [False, True])
def test_revoke_queued_identity_before_lookup(client, key, admin, store, method, mcp, monkeypatch):
    reader = key(
        scopes=["files.read", "search"],
        files_collections=["products-docs"],
        search_collections=["products-docs"],
    )
    who = client.get(BASE + "/me", headers=reader).json()["id"]
    gate = client.app.state.read_gate = Held()
    monkeypatch.setattr(unified, "lookup", lambda *args: pytest.fail("stale identity reached lookup"))
    with ThreadPoolExecutor(1) as pool:
        client.portal.call(gate.acquire)
        try:
            future = pool.submit(call, client, reader, method, mcp)
            assert gate.waiting.wait(5)
            assert client.get("/healthz").status_code == 200
            ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            assert client.post("/mcp", headers=reader, json=ping).json()["result"] == {}
            action = BASE + "/admin/keys/" + who + "/revoke"
            assert client.post(action, headers=admin).status_code == 200
        finally:
            client.portal.call(gate.release)
        response = future.result(timeout=5)
    if mcp:
        result = response.raise_for_status().json()["result"]
        assert result["isError"] and result["structuredContent"]["status"] == 401
    else:
        assert response.status_code == 401
    assert not gate.locked() and "Scout7" not in response.text
    with store.connect() as db:
        rows = db.execute(
            "SELECT action,query_hash FROM audit WHERE actor=? AND result=401", (who,)
        ).fetchall()
        assert len(rows) == 1 and len(rows[0]["query_hash"]) == 64
        if mcp:
            assert rows[0]["action"] == "mcp." + method


def test_snapshot_is_taken_after_admission(client, key, store):
    reader = key(scopes=["search"], search_collections=["products-docs"])
    gate = client.app.state.read_gate = Held()
    with ThreadPoolExecutor(1) as pool:
        client.portal.call(gate.acquire)
        try:
            future = pool.submit(call, client, reader, "search", False)
            assert gate.waiting.wait(5)
            with store.connect() as db, transaction(db):
                advance(db, "index_generation", collection="products-docs")
                expected = generation(db)
        finally:
            client.portal.call(gate.release)
        assert future.result(timeout=5).json()["index_generation"] == expected.index


def test_provider_and_single_flight_waiters_yield_the_same_slot(client, key, monkeypatch):
    reader = key(scopes=["search"], search_collections=["products-docs"])
    gate = client.app.state.read_gate = Held()
    runtime = client.app.state.store.models
    lookup = unified.lookup
    entered, finish, shared = (threading.Event() for _ in range(3))

    def provider():
        entered.set()
        assert finish.wait(8)
        return 9

    def invoke(store, db, user, body):
        if body.q == "provider":
            return {"value": runtime.cached({"q": "same"}, monotonic() + 8, provider)}
        return lookup(store, db, user, body)

    monkeypatch.setattr(unified, "lookup", invoke)
    with ThreadPoolExecutor(3) as pool:

        def ask(q):
            return pool.submit(client.post, BASE + "/search", headers=reader, json={"q": q})

        try:
            first = ask("provider")
            assert entered.wait(3)
            (pending,) = runtime.pending.values()
            wait = pending.wait

            def observing(timeout):
                shared.set()
                return wait(timeout)

            monkeypatch.setattr(pending, "wait", observing)
            second = ask("provider")
            assert shared.wait(3)
            assert ask(SEARCH["q"]).result(timeout=3).status_code == 200
        finally:
            finish.set()
        for result in (first, second):
            assert result.result(timeout=3).json() == {"value": 9}
    assert not gate.locked()
    assert not runtime.pending and len(runtime.cache) == 1


@pytest.mark.parametrize("value", ["-1", "33", "", "two"])
def test_invalid_gate(monkeypatch, value):
    monkeypatch.setenv("KB_LOCAL_READ_SLOTS", value)
    with pytest.raises(ValueError):
        read_schedule.make_gate()


def test_explicit_unbounded_and_independent_app_gates(monkeypatch):
    monkeypatch.setenv("KB_LOCAL_READ_SLOTS", "0")
    assert read_schedule.make_gate() is None
    monkeypatch.delenv("KB_LOCAL_READ_SLOTS")
    a, b = read_schedule.make_gate(), read_schedule.make_gate()
    assert a is not b

    async def exercise():
        async with a, a:
            assert a.locked() and not b.locked()
        assert not a.locked()

    asyncio.run(exercise())


def test_cancelled_dispatch_holds_slot_until_worker_exits(store, admin):
    from types import SimpleNamespace

    from kb.access import identify

    gate = Held()
    entered, release, second = (threading.Event() for _ in range(3))
    with store.connect() as db:
        user = identify(db, token=admin["Authorization"].split()[1])
    request = SimpleNamespace(
        state=SimpleNamespace(identity=user), app=SimpleNamespace(state=SimpleNamespace(read_gate=gate))
    )

    def hold(*args):
        entered.set()
        assert release.wait(8)
        raise ValueError("cancelled read failed")

    async def exercise():
        first = asyncio.create_task(read_schedule.dispatch(request, store, hold))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            later = asyncio.create_task(read_schedule.dispatch(request, store, lambda *_: second.set()))
            assert await asyncio.to_thread(gate.waiting.wait, 3)
            assert gate.locked() and not second.is_set()
        finally:
            release.set()
        await asyncio.wait_for(later, 3)
        assert second.is_set() and not gate.locked()

    asyncio.run(exercise())


@pytest.mark.parametrize("transport", ["asgi", "https"])
def test_cancelled_request_or_client_disconnect_holds_read_slot(
    store, key, monkeypatch, tmp_path, transport
):
    import ssl

    import httpx
    from uvicorn.protocols.http.h11_impl import H11Protocol

    from kb.app import create_app
    from tests.test_agent_setup import https_service

    headers = key(scopes=["search"], search_collections=["products-docs"])
    app = create_app(store)
    gate = app.state.read_gate = Held()
    entered, release, second, disconnected = (threading.Event() for _ in range(4))
    lost = H11Protocol.connection_lost

    def observe(self, exc):
        lost(self, exc)
        if self.cycle and self.cycle.disconnected:
            disconnected.set()

    def hold(store, db, user, body):
        if body.q == "first":
            entered.set()
            assert release.wait(10)
        else:
            second.set()
        return {"results": []}

    monkeypatch.setattr(H11Protocol, "connection_lost", observe)
    monkeypatch.setattr(unified, "lookup", hold)

    async def exercise(url, **options):
        async with httpx.AsyncClient(base_url=url, headers=headers, trust_env=False, **options) as http:
            first = asyncio.create_task(http.post(BASE + "/search", json={"q": "first"}))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                first.cancel()
                if transport == "https":
                    assert await asyncio.to_thread(disconnected.wait, 3)
                later = asyncio.create_task(http.post(BASE + "/search", json={"q": "second"}))
                assert await asyncio.to_thread(gate.waiting.wait, 3)
                assert gate.locked() and not second.is_set()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert (await later).status_code == 200 and second.is_set()
            assert not gate.locked()

    try:
        if transport == "https":
            with https_service(app, tmp_path) as (url, crt):
                asyncio.run(exercise(url, verify=ssl.create_default_context(cafile=crt)))
        else:
            asyncio.run(exercise("http://testserver", transport=httpx.ASGITransport(app=app)))
    finally:
        app.state.store.models.close()
