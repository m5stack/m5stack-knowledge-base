import pytest
from fastapi import HTTPException

from kb.access import Policy, bootstrap, identify, issue, relative
from kb.db import transaction


def test_bootstrap_and_grants(store):
    first = bootstrap(store)
    store.migrate()
    with pytest.raises(HTTPException) as exc:
        bootstrap(store)
    assert exc.value.status_code == 409
    with store.connect() as db, transaction(db):
        who = identify(db, token=first["token"])
        assert not who.allowed("search") and not who.allowed("files.read")
        policy = Policy(
            name="writer",
            scopes=["write"],
            write_docs=[{"collection": "progress", "doc_key": "x"}],
            write_prefixes=[{"collection": "progress", "prefix": "report/team"}],
        )
        raw = issue(db, policy, actor=who.id)["token"]
        writer = identify(db, token=raw)
        assert writer.can_write("progress", "x", "example.md")
        assert writer.can_write("progress", "y", "report/team/a")
        assert not writer.can_write("progress", "y", "report/team-old/a")
        assert not writer.can_write("other", "x", "report/team/a")
        assert not writer.allowed("files.read")
        assert raw not in "\n".join(db.iterdump())


@pytest.mark.parametrize(
    "path", ["/a", "..", "./x", "p//q", "p/../z", "x\\file", "C:/file", "a\0b", "a/ "]
)
def test_relative(path):
    with pytest.raises(ValueError):
        relative(path)


def test_api_login_and_revoke(client, admin, key, store):
    assert client.get("/healthz").json() == {"status": "ok"}
    url = "/api/v1/"
    assert client.get(url + "me").status_code == 401
    assert client.post(url + "admin/keys", json={}).status_code == 401
    assert client.get(url + "admin/status", headers=admin).status_code == 200
    policy = {"scopes": ["search"], "search_collections": ["products-docs"]}
    user = key(**policy)
    raw = user["Authorization"].split()[1]
    web = {"X-KB-Request": "web"}
    body = {"token": raw}
    assert client.post(url + "session", json=body).status_code == 403
    assert (
        client.post(
            url + "session", headers={**web, "Origin": "https://other.invalid"}, json=body
        ).status_code
        == 403
    )
    session = client.post(url + "session", headers=web, json=body)
    assert session.status_code == 200 and "HttpOnly" in session.headers["set-cookie"]
    assert client.get(url + "me").json()["scopes"] == ["search"]
    assert client.get(url + "admin/keys").status_code == 403
    assert client.delete(url + "session").status_code == 403
    key_id = session.json()["id"]
    response = client.post(url + "admin/keys/" + key_id + "/rotate", headers=admin)
    assert response.status_code == 200
    assert client.get(url + "me").status_code == 401
    assert client.get(url + "me", headers=user).status_code == 401
    new = response.json()
    assert client.post(url + "session", headers=web, json={"token": new["token"]}).status_code == 200
    assert client.post(url + "admin/keys/" + new["id"] + "/revoke", headers=admin).status_code == 200
    assert client.get(url + "me").status_code == 401
    with store.connect() as db:
        data = "\n".join(db.iterdump())
        assert raw not in data and new["token"] not in data
        assert db.execute("SELECT count(*) FROM audit WHERE result=403").fetchone()[0] >= 4


def test_admin_and_collection(client, admin, key):
    reader = key(scopes=["admin.read"])
    u = "/api/v1/admin/collections"
    assert client.post(u, json={"id": "demo"}, headers=reader).status_code == 403
    assert client.post(u, json={"id": "demo"}, headers=admin).status_code == 201
    assert client.post(u, json={"id": "demo"}, headers=admin).status_code == 409
    assert client.patch(u + "/demo", json={"show_path": True}, headers=admin).status_code == 200
    assert any(
        r["id"] == "demo" and r["show_path"] for r in client.get(u, headers=reader).json()["results"]
    )
    assert (
        client.post(
            "/api/v1/admin/keys",
            headers=admin,
            json={"name": "bad", "scopes": ["admin.write"], "expires_at": "2020-01-01T00:00:00Z"},
        ).status_code
        == 400
    )
