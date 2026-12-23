"""仅用临时库验证授权、分页、上传与工具契约。"""

import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from PIL import Image

from kb import recovery, request_audit
from kb.app import create_app
from kb.client import fetch_original
from kb.db import Store
from tests.test_mcp_write import DOC, rpc

KEYS = "/api/v1/admin/keys"
STATUS = "/api/v1/admin/key-operation"
POLICY = {"name": "fixture", "scopes": []}


@pytest.mark.parametrize("rotate", [False, True])
def test_issued_once_when_request_audit_fails(store, client, admin, key, monkeypatch, rotate):
    other = key(scopes=["admin.write"])
    url = KEYS
    if rotate:
        previous = client.post(KEYS, headers=admin, json=POLICY).json()["id"]
        url += f"/{previous}/rotate"
    headers = {**admin, "Idempotency-Key": "fixture-1"}
    assert client.get(STATUS, headers=headers).status_code == 404

    async def fail(*args):
        return False

    with store.connect() as db:
        count = "SELECT count(*) FROM api_keys"
        initial = db.execute(count).fetchone()[0]
        with monkeypatch.context() as patch:
            patch.setattr(request_audit, "dispatch", fail)
            result = client.post(url, headers=headers, json={} if rotate else POLICY)
            assert result.status_code == 503 and "token" not in result.text
            assert result.json()["code"] == "write_outcome_unknown"
            assert result.json()["reason"] == "post_commit_audit_failed"
            with pytest.raises(fetch_original.Failure) as error:
                fetch_original.checked(result)
            assert error.value.report["error"] == "write_outcome_unknown"
            assert "Do not resubmit" in error.value.report["hint"]
            denied = client.post(KEYS, headers=admin, json={"bad": True})
            assert denied.json()["code"] == "audit_unavailable"
        assert db.execute(count).fetchone()[0] == initial + 1
        issued = db.execute("SELECT id FROM api_keys ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        receipt = {"status": "committed", "id": issued}
        assert client.get(STATUS, headers=headers).json() == receipt
        assert client.get(STATUS, headers={**headers, **other}).status_code == 404
        assert client.post(url, headers=headers, json={} if rotate else POLICY).json() == receipt
        assert client.post(KEYS, headers=headers, json=dict(POLICY, name="other")).status_code == 409
        assert db.execute(count).fetchone()[0] == initial + 1


def test_restore_carries_key_operation_with_current_grants(store, client, admin, tmp_path):
    saved = recovery.backup(store, tmp_path / "backup")
    headers = {**admin, "Idempotency-Key": "fixture-2"}
    issued = client.post(KEYS, headers=headers, json=POLICY).json()["id"]
    target = tmp_path / "restored"
    recovery.restore(store, tmp_path / "backup", target, expected=saved["manifest_sha256"])
    with TestClient(create_app(Store(target))) as restored:
        replay = restored.post(KEYS, headers=headers, json=POLICY)
        assert replay.json() == {"id": issued, "status": "committed"}


def test_audit_before_id_is_stable_under_self_observation(client, admin):
    url = "/api/v1/admin/audit"
    for _ in range(65):
        client.get("/api/v1/me", headers=admin).raise_for_status()

    def ids(**params):
        data = client.get(url, headers=admin, params={"limit": 30, **params}).json()
        return [row["id"] for row in data["results"]]

    first = ids()
    second = ids(before_id=first[-1])
    assert len(first + second) == len(set(first + second)) == 60
    assert first[-1] == second[0] + 1
    assert ids(before_id=first[0] + 1) == first
    assert ids(offset=1)
    assert client.get(url + "?before_id=2&offset=1", headers=admin).status_code == 400


def test_plain_png_upload_requires_document_kind(client, key):
    writer = key(scopes=["write"], write_collections=["progress"])
    data = BytesIO()
    Image.new("RGB", (2, 2)).save(data, "PNG")

    def upload(kind):
        return client.post(
            "/api/v1/collections/progress/files",
            headers=writer,
            data={"metadata": json.dumps({"kind": kind})},
            files={"file": ("sample.png", data.getvalue(), "image/png")},
        )

    rejected = upload("image")
    assert rejected.status_code == 400 and "document" in rejected.json()["detail"]
    assert upload("document").status_code == 202


@pytest.mark.parametrize("limit", ["0", "101"])
@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_find_rejects_invalid_limit_before_connection(monkeypatch, flags, limit):
    monkeypatch.setattr(fetch_original, "client", lambda: pytest.fail("不应发起连接"))
    with pytest.raises(SystemExit) as caught:
        fetch_original.main(["find", "--q", "sample", "--limit", limit, *flags])
    assert caught.value.code == 2


def test_search_schema_scopes_collections_by_operation(client, key):
    reader = key(
        scopes=["text.read", "files.read", "search"],
        search_collections=["products-docs"],
        text_collections=["progress"],
        files_collections=["schematics"],
    )
    schema = rpc(client, reader)["search"]["inputSchema"]
    validate = Draft202012Validator(schema).is_valid
    assert validate({"mode": "files", "collections": ["schematics"]})
    assert not validate({"mode": "search", "collections": ["schematics"]})
    assert not validate({"mode": "files", "collections": ["products-docs"]})
    assert not validate({"collections": ["progress"]})
    assert not validate({"files": {"collections": ["progress"]}})
    read = {"read": {"doc_id": "example", "revision": 1}}
    assert validate(read) and not validate({**read, "collections": ["products-docs"]})
    only = key(scopes=["text.read"], text_collections=["progress"])
    schema = rpc(client, only)["search"]["inputSchema"]
    assert set(schema["properties"]) == {"read", "mode"}
    assert Draft202012Validator(schema).is_valid(read)


def test_missing_update_condition_http_and_mcp(client, key):
    writer = key(scopes=["write"], write_collections=["progress"])
    rpc(client, writer, "write_document", DOC)
    args = {k: v for k, v in DOC.items() if k != "expected_revision"}
    assert "expected_revision" in rpc(client, writer, "write_document", args, 400)["detail"]
    response = client.put(
        "/api/v1/collections/progress/docs/report", headers=writer, json={"markdown": "new"}
    )
    assert response.status_code == 428


def test_web_interface_contracts(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("网页隔离测试需 Node.js 18+")
    root = Path(__file__).resolve().parents[1]
    script = Path("tests/web/interface_contracts.mjs")
    (tmp_path / script.parent).mkdir(parents=True)
    shutil.copy(root / script, tmp_path / script)
    shutil.copytree(root / "kb/static", tmp_path / "kb/static")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    subprocess.run([node, script], cwd=tmp_path, check=True, timeout=15)
