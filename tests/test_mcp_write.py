import json

import pytest

from benchmarks.check_handoff import replay


def rpc(client, headers, name=None, args=None, status=200):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    if name:
        body.update(method="tools/call", params={"name": name, "arguments": args or {}})
    response = client.post("/mcp", headers=headers, json=body)
    assert response.status_code == 200
    result = response.json()["result"]
    if not name:
        return {tool["name"]: tool for tool in result["tools"]}
    assert result["isError"] is (status != 200)
    data = result["structuredContent"]
    assert data == json.loads(result["content"][0]["text"])
    if status != 200:
        assert data["status"] == status
    return data


DOC = {"collection": "progress", "doc_key": "report", "markdown": "first", "expected_revision": 0}


def test_handoff_over_real_transport():
    assert replay()["passed"]


def test_only_effective_write_scopes_visible(client, key, admin):
    no_grant = key(scopes=["write"])
    sync = key(scopes=["write"], write_collections=["products-docs", "rules"])
    no_scope = key(scopes=[], write_collections=["progress"])
    for headers in (admin, no_grant, no_scope, sync):
        assert rpc(client, headers) == {}
        rpc(client, headers, "write_document", DOC, 403)
    for collection in ("products-docs", "rules"):
        rpc(client, sync, "write_document", {**DOC, "collection": collection}, 403)
    mixed = key(
        scopes=["write"],
        write_collections=["rules", "products-docs"],
        write_docs=[{"collection": "progress", "doc_key": "report"}],
        write_prefixes=[{"collection": "daily-reports", "prefix": "team"}],
    )
    tools = rpc(client, mixed)
    assert set(tools) == {"write_document", "get_write_job"}
    schema = tools["write_document"]["inputSchema"]
    assert schema["properties"]["collection"]["enum"] == ["daily-reports", "progress"]
    assert "expected_revision" in schema["required"]


@pytest.mark.parametrize("revision", [None, False, True, "0", 0.5, -1])
def test_missing_or_invalid_revision_rejected_before_staging(client, key, store, revision):
    writer = key(scopes=["write"], write_collections=["progress"])
    args = dict(DOC, expected_revision=revision)
    rpc(client, writer, "write_document", args, 400)
    del args["expected_revision"]
    rpc(client, writer, "write_document", args, 400)
    assert not list((store.root / "sources").glob("*/*"))


def test_stale_or_moved_document_and_revocation(client, key, store, admin):
    writer = key(scopes=["write"], write_prefixes=[{"collection": "progress", "prefix": "a/"}])
    manager = key(scopes=["admin.read", "write"], write_collections=["progress"])
    args = dict(DOC, metadata={"path": "a/doc.md"})
    created = rpc(client, writer, "write_document", args)
    assert created["revision"] == 1
    job = {"job_id": created["job_id"]}
    rpc(client, writer, "write_document", {**args, "markdown": "stale"}, 409)
    assert len(list((store.root / "sources").glob("*/*"))) == 1
    rpc(client, manager, "get_write_job", job, 404)
    rpc(client, admin, "get_write_job", job, 403)
    assert client.get("/api/v1/jobs/" + job["job_id"], headers=manager).status_code == 200
    receipt = rpc(client, writer, "get_write_job", job)
    assert not {"doc_key", "actor", "path", "markdown"} & receipt.keys()
    moved = dict(args, metadata={"path": "ab/doc.md"}, expected_revision=1)
    rpc(client, writer, "write_document", moved, 403)
    assert rpc(client, manager, "write_document", moved)["revision"] == 2
    rpc(client, writer, "write_document", dict(args, expected_revision=2), 403)
    rpc(client, writer, "get_write_job", job, 404)
    who = client.get("/api/v1/me", headers=writer).json()["id"]
    assert client.post("/api/v1/admin/keys/" + who + "/revoke", headers=admin).status_code == 200
    for method in ("tools/list", "tools/call"):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {"name": "get_write_job", "arguments": job},
        }
        assert client.post("/mcp", headers=writer, json=body).status_code == 401


def test_daily_report_synchronized_metadata_and_grants(client, key, store):
    target = {"collection": "daily-reports", "doc_key": "report:alice:2026-12-18"}
    writer = key(scopes=["write"], write_docs=[target])
    meta = {"author_id": "alice", "report_date": "2026-12-18"}
    args = {**DOC, **target, "metadata": meta}
    for invalid in (
        {},
        {**meta, "author_id": "bob"},
        {**meta, "report_date": "today"},
        {**meta, "report_date": "2026-12-18T00:00:00"},
        {**meta, "report_date": "2026-12-19"},
    ):
        rpc(client, writer, "write_document", dict(args, metadata=invalid), 400)
    rpc(client, writer, "write_document", dict(args, doc_key="report:bob:2026-12-18"), 403)
    assert not list((store.root / "sources").glob("*/*"))
    assert rpc(client, writer, "write_document", args)["revision"] == 1
    response = client.put(
        "/api/v1/collections/daily-reports/docs/" + target["doc_key"],
        headers=writer,
        json={"markdown": "second", "expected_revision": 1},
    )
    assert response.json()["revision"] == 2
    rpc(client, writer, "write_document", dict(args, expected_revision=1), 409)
