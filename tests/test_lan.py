"""A direct peer may read the selected sync sources. All other grants are explicit."""

import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb.app import create_app
from tests.test_models import DOC, PRODUCTS, seed

HOST = "library.example.test:8443"
BASE = "https://" + HOST
ME = "/api/v1/me"
SESSION = "/api/v1/session"
WEB = {"X-KB-Request": "web"}


def session(app, peer="127.0.0.1", *, base=BASE):
    return TestClient(app, base_url=base, client=(peer, 12345))


def rpc(client, method, **params):
    return client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).json()["result"]


@pytest.fixture
def config(admin, monkeypatch):
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32,fd00:ab:cd::/64")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", PRODUCTS)


@pytest.fixture
def guest(config, store):
    seed(store)
    seed(store, "# Independent\nunlisted", key="hidden", collection="uiflow2-docs")
    with session(create_app(store)) as client:
        yield client


def test_default_requires_identity(client):
    assert client.get(ME).status_code == 401
    assert client.post("/mcp", json={}).status_code == 401


@pytest.mark.parametrize(
    "variable,bad",
    [
        ("KB_LAN_NETWORKS", ""),
        ("KB_LAN_HOSTS", ""),
        ("KB_LAN_COLLECTIONS", ""),
        ("KB_LAN_HOSTS", "*"),
        ("KB_LAN_HOSTS", "name@library.example.test"),
        ("KB_LAN_HOSTS", "https://library.example.test"),
        ("KB_LAN_NETWORKS", "0.0.0.0/0"),
        ("KB_LAN_NETWORKS", "::/0"),
        ("KB_LAN_NETWORKS", "127.0.0.0/8"),
        ("KB_LAN_NETWORKS", "192.0.2.0/24"),
        ("KB_LAN_NETWORKS", "127.0.0.1/24"),
        ("KB_LAN_COLLECTIONS", "products-docs,daily-reports"),
        ("KB_LAN_COLLECTIONS", "progress"),
        ("KB_LAN_COLLECTIONS", "rules"),
        ("KB_LAN_COLLECTIONS", "missing"),
    ],
)
def test_configuration_fails_closed(store, config, monkeypatch, variable, bad):
    monkeypatch.setenv(variable, bad)
    with pytest.raises((ValueError, HTTPException)):
        create_app(store)


def test_peer_and_authority_are_both_required(store, config):
    app = create_app(store)
    for other in ("192.0.2.3", "127.0.0.2", "::1", "example.test", "fd00:ab:cc::5"):
        with session(app, other) as client:
            assert client.get(ME).status_code == 401
            assert client.get(ME, headers={"Forwarded": "for=127.0.0.1"}).status_code == 401
    for allowed in ("::ffff:127.0.0.1", "fd00:ab:cd::4"):
        with session(app, allowed) as client:
            assert client.get(ME).json()["guest"]
    with session(app, base="https://library.example.test") as client:
        assert client.get(ME).status_code == 401


def test_no_credential_downgrade_and_no_proxy_trust(guest):
    for header in (
        {"Authorization": "Bearer invalid"},
        {"Authorization": ""},
        {"cookie": "kb_session=invalid"},
        {"cookie": "kb_session="},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Real-IP": "127.0.0.1"},
        {"X-Forwarded-Proto": "https"},
        {"Forwarded": "for=127.0.0.1"},
    ):
        assert guest.get(ME, headers=header).status_code == 401
    assert guest.get(ME, headers={"Origin": "https://wrong.example.test"}).status_code == 403
    assert guest.get(ME).json()["guest"]


def test_published_docs_across_web_mcp_and_originals(guest, store):
    response = guest.get(ME)
    assert response.status_code == 200 and "set-cookie" not in response.headers
    actor = response.json()
    assert actor["guest"] and actor["id"] == "lan-reader"
    assert set(actor["scopes"]) == {"files.read", "text.read", "search"}
    assert [r["id"] for r in actor["collections"]] == [PRODUCTS]
    assert not actor["write_collections"]
    tools = rpc(guest, "tools/list")["tools"]
    assert {t["name"] for t in tools} == {
        "list_files",
        "find_files",
        "get_original_file",
        "facts",
        "search",
        "read",
    }
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert guest.get("/api/v1/integrations/skill.zip").content.startswith(b"PK")
    assert guest.get("/api/v1/files", params={"collection": PRODUCTS}).status_code == 200
    for op in ("facts", "search", "files/search"):
        args = {"q": "Board Seven 产品重量"} if op != "files/search" else {"q": "Board Seven"}
        result = guest.post("/api/v1/" + op, json=args).raise_for_status().json()
        assert result["results"]
        tool = op if op != "files/search" else "find_files"
        assert rpc(guest, "tools/call", name=tool, arguments=args)["structuredContent"] == result
    ref = result["results"][0]
    assert guest.get("/api/v1/files/" + ref["asset_id"]).status_code == 200
    assert guest.get("/api/v1/files/" + ref["asset_id"] + "/original").content == DOC.encode()
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    assert "7.1g" in guest.get(path).raise_for_status().text
    assert not guest.cookies
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 1
        assert (
            db.execute("SELECT DISTINCT actor FROM audit WHERE actor LIKE 'lan-%'").fetchone()[0]
            == "lan-reader"
        )


def test_inaccessible_sources_and_all_mutations_stay_denied(guest, store):
    with store.connect() as db:
        row = db.execute(
            "SELECT a.asset_id,a.doc_id FROM assets a JOIN documents d USING(doc_id) WHERE d.collection='uiflow2-docs'"
        ).fetchone()
        count = db.execute("SELECT count(*) FROM assets").fetchone()[0]
    for path in (f"/files/{row[0]}", f"/files/{row[0]}/original", f"/docs/{row[1]}/revisions/1/text"):
        assert guest.get("/api/v1" + path).status_code == 404
    assert (
        guest.post("/api/v1/search", json={"q": "Board", "collections": ["uiflow2-docs"]}).status_code
        == 403
    )
    for method, path in (
        ("GET", "/admin/keys"),
        ("GET", "/admin/retrieval"),
        ("POST", "/admin/reindex"),
        ("POST", "/admin/keys"),
        ("POST", "/collections/progress/files"),
        ("PUT", "/collections/progress/docs/test"),
        ("DELETE", "/admin/docs/test"),
        ("POST", "/admin/docs/test/rollback"),
        ("POST", "/admin/rules"),
        ("GET", "/rules"),
        ("GET", "/jobs/test"),
        ("DELETE", "/session"),
        ("POST", "/new-tool"),
    ):
        assert guest.request(method, "/api/v1" + path).status_code == 403
    for tool in ("write_document", "get_write_job", "applicable_rules"):
        response = rpc(guest, "tools/call", name=tool, arguments={})
        assert response["isError"] and response["structuredContent"]["status"] == 403
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == count
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 1


def test_explicit_policy_and_logout_return_to_guest(guest, admin, key):
    only = key(scopes=["files.read"], files_collections=["uiflow2-docs"])
    assert guest.get(ME, headers=only).json()["scopes"] == ["files.read"]
    assert guest.post("/api/v1/search", headers=only, json={"q": "Board"}).status_code == 403
    assert guest.post(SESSION, headers=WEB, json={"token": "invalid"}).status_code == 401
    token = admin["Authorization"].split()[1]
    assert guest.post(SESSION, headers=WEB, json={"token": token}).status_code == 200
    who = guest.get(ME).json()
    assert "guest" not in who and "admin.write" in who["scopes"]
    assert guest.get("/api/v1/admin/keys").status_code == 200
    assert guest.delete(SESSION, headers=WEB).status_code == 200
    assert guest.get(ME).json()["guest"]
    assert guest.get("/api/v1/admin/keys").status_code == 403


def test_separate_peer_budgets_without_persisting_addresses(config, store, monkeypatch):
    monkeypatch.setenv("KB_REQUESTS_PER_MINUTE", "1")
    app = create_app(store)
    with session(app) as a, session(app, "fd00:ab:cd::2") as b:
        assert a.get(ME).status_code == 200
        limited = a.get(ME)
        assert limited.status_code == 429
        assert 1 <= int(limited.headers["Retry-After"]) <= 60
        assert b.get(ME).status_code == 200
    with store.connect() as db:
        assert all("fd00" not in str(tuple(r)) for r in db.execute("SELECT * FROM audit"))


def test_rate_window_rounds_up_and_denials_do_not_extend_it(config, store, monkeypatch):
    tick = 300.0
    monkeypatch.setenv("KB_REQUESTS_PER_MINUTE", "2")
    monkeypatch.setattr(
        "kb.app.time", SimpleNamespace(monotonic=lambda: tick, perf_counter=time.perf_counter)
    )
    with session(create_app(store)) as client:
        assert client.get(ME).status_code == 200
        tick = 307.5
        assert client.get(ME).status_code == 200
        for tick, seconds in ((308.25, 52), (359.875, 1)):
            limited = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert limited.status_code == 429 and limited.headers["Retry-After"] == str(seconds)
            assert limited.json() == {"detail": "Request budget exhausted"}
            assert "no-store" in limited.headers["Cache-Control"]
        tick = 360.0
        response = client.get(ME)
        assert response.status_code == 200 and "Retry-After" not in response.headers
        assert client.get(ME).headers["Retry-After"] == "8"


def test_no_false_wait_time_for_zero_quota(config, store, monkeypatch):
    monkeypatch.setenv("KB_REQUESTS_PER_MINUTE", "0")
    with session(create_app(store)) as client:
        r = client.get(ME)
        assert r.status_code == 429 and "Retry-After" not in r.headers
