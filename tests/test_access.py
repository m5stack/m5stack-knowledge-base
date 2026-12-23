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


def test_retry_only_current_failed_job(client, admin, key, store):
    from unittest.mock import patch

    from kb.worker import run

    jobs = "/api/v1/admin/jobs"
    source = "/api/v1/collections/progress/docs/report"
    reader = key(scopes=["admin.read"])
    author = key(
        scopes=["write", "text.read"], write_collections=["progress"], text_collections=["progress"]
    )

    def listing():
        return client.get(jobs, headers=reader).json()["results"]

    first = client.put(source, json={"markdown": "draft"}, headers=author).json()
    retry = f"{jobs}/{first['job_id']}/retry"
    with patch("kb.knowledge.parse", side_effect=ValueError):
        assert run(store, once=True) == {"failed": 1}
        assert listing()[0]["retryable"] is True
        assert client.post(retry, headers=reader).status_code == 403
        accepted = client.post(retry, headers=admin)
        assert accepted.status_code == 202 and accepted.json() == {"queued": 1}
        assert client.post(retry, headers=admin).status_code == 409
        assert run(store, once=True) == {"failed": 1}

    # Both jobs refer to the same failed asset. Only the latest attempt is eligible.
    latest, old = listing()
    assert latest["retryable"] and not old["retryable"]
    assert client.post(retry, headers=admin).status_code == 409
    retry = f"{jobs}/{latest['job_id']}/retry"

    # A colleague publishes a new revision while the confirmation is open.
    headers = {**author, "If-Match": '"1"'}
    second = client.put(source, json={"markdown": "published"}, headers=headers).json()
    assert run(store, once=True) == {"ready": 1}
    assert client.post(retry, headers=admin).status_code == 409
    assert not any(job["retryable"] for job in listing())
    assert run(store, once=True) == {}
    text = f"/api/v1/docs/{second['doc_id']}/revisions/2/text"
    assert client.get(text, headers=author).json()["text"] == "published"
    with store.connect() as db:
        audit = db.execute(
            "SELECT result,revision FROM audit WHERE job_id=? ORDER BY id DESC", (latest["job_id"],)
        ).fetchone()
    assert tuple(audit) == (409, 1)


@pytest.mark.parametrize("failure", ["write", "short", "flush", "fsync", "close", "directory"])
def test_init_retries_after_credential_output_failure(store, tmp_path, monkeypatch, failure):
    import os
    from pathlib import Path

    from kb import cli, originals

    target = tmp_path / "first"
    open_path = Path.open

    def fail(*args):
        raise OSError("injected output failure")

    class Output:
        def __enter__(self):
            self.file = open_path(target, "x")
            return self

        def __exit__(self, *args):
            self.file.close()
            if failure == "close":
                fail()

        def fileno(self):
            return self.file.fileno()

        def write(self, value):
            if failure == "write":
                fail()
            return self.file.write(value[:1] if failure == "short" else value)

        def flush(self):
            if failure == "flush":
                fail()
            self.file.flush()

    with monkeypatch.context() as patch:
        patch.setattr(
            Path, "open", lambda p, *a, **kw: Output() if p == target else open_path(p, *a, **kw)
        )
        if failure == "fsync":
            patch.setattr(os, "fsync", fail)
        if failure == "directory":
            patch.setattr(originals, "sync_dir", fail)
        with pytest.raises(OSError):
            cli._initialize(store, target)
    assert not target.exists()
    with store.connect() as db:
        for table in ("api_keys", "audit"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
        assert not db.execute("SELECT 1 FROM settings WHERE k='initialized'").fetchone()
    cli._initialize(store, target)
    with store.connect() as db:
        assert "admin.write" in identify(db, token=target.read_text().strip()).policy.scopes


def test_init_refuses_existing_identities_without_marker(store):
    bootstrap(store)
    with store.connect() as db:
        db.execute("DELETE FROM settings WHERE k='initialized'")
        with pytest.raises(HTTPException, match="Already initialized"):
            bootstrap(store)
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 1
