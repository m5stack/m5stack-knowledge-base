import hashlib
import json
import os
import subprocess
import sys

import pytest
from fastapi import HTTPException

from benchmarks.replay_files import service
from kb.db import setting
from kb.originals import blob_path, unavailable
from kb.recovery import incidents, repair_original, verify
from kb.worker import run

DOC = "/api/v1/collections/progress/docs/"
DATA = b"sample text"
SHA = hashlib.sha256(DATA).hexdigest()


def url(row):
    return "/api/v1/files/" + row["asset_id"] + "/original"


def create(client, user, name):
    return (
        client.put(DOC + name, headers=user, json={"markdown": DATA.decode()}).raise_for_status().json()
    )


def test_repair_shared_original_with_tombstone_and_old_revision(store, client, admin, key, tmp_path):
    user = key(
        scopes=["write", "files.read", "search"],
        files_collections=["progress"],
        search_collections=["progress"],
        write_collections=["progress"],
    )
    versions = [create(client, user, name) for name in ("current", "old", "deleted")]
    assert run(store, once=True) == {"ready": 3}
    current, old, deleted = versions
    next_version = client.put(
        DOC + "old", headers=user, json={"markdown": "updated", "expected_revision": 1}
    ).json()
    client.delete(
        "/api/v1/admin/docs/" + deleted["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    assert run(store, once=True) == {"ready": 1}
    obj = blob_path(store, SHA)
    obj.chmod(0o600)
    obj.write_bytes(b"X" * len(DATA))  # the size alone cannot distinguish this object
    assert client.get(url(current), headers=user).status_code == 503
    assert client.get(url(old), headers=user).status_code == 410
    assert client.get(url(deleted), headers=user).status_code == 404
    assert client.get(url(next_version), headers=user).content == b"updated"
    assert not client.post("/api/v1/search", headers=user, json={"q": "sample"}).json()["results"]
    opened = incidents(store)
    assert len(opened) == 1 and opened[0]["sha256"] == SHA and opened[0]["revisions"] == 3
    assert client.get("/api/v1/admin/status", headers=admin).json()["incidents"] == 1
    with pytest.raises(HTTPException, match="need repair"):
        verify(store)
    assert opened == incidents(store)
    source = tmp_path / "replacement"
    source.write_bytes(b"Y" * len(DATA))
    with pytest.raises(HTTPException, match="Wrong repair"):
        repair_original(store, SHA, source)
    assert obj.read_bytes() == b"X" * len(DATA)
    source.write_bytes(DATA)
    linked = tmp_path / "linked"
    linked.symlink_to(source)
    with pytest.raises(OSError):
        repair_original(store, SHA, linked)
    assert opened == incidents(store)
    with store.connect() as db:
        before = int(setting(db, "catalog_generation"))
        report = repair_original(store, SHA, source)
        assert report == {"sha256": SHA, "size_bytes": len(DATA), "revisions": 3, "queued": 0}
        assert int(setting(db, "catalog_generation")) == before + 1
        # A late failure from an old read cannot re-open the repaired object.
        unavailable(store, db, SHA, len(DATA))
        assert not incidents(store)
        assert (
            db.execute("SELECT count(*) FROM audit WHERE action='original.repair'").fetchone()[0] == 1
        )
    with pytest.raises(HTTPException, match="No open incident"):
        repair_original(store, SHA, source)
    for item in (old, current):
        assert client.get(url(item), headers=user).content == DATA
    assert client.get(url(deleted), headers=user).status_code == 404
    assert client.get(url(next_version), headers=user).content == b"updated"
    result = client.post("/api/v1/search", headers=user, json={"q": "sample"}).json()["results"]
    assert {r["citation"]["asset_id"] for r in result} == {current["asset_id"]}
    assert verify(store)["objects"] == 2


def test_missing_file_repaired_from_cli_with_requeued_text(store, client, key, tmp_path):
    user = key(
        scopes=["write", "files.read", "text.read"],
        files_collections=["progress"],
        text_collections=["progress"],
        write_collections=["progress"],
    )
    receipt = create(client, user, "current")
    obj = blob_path(store, SHA)
    obj.unlink()
    obj.parent.rmdir()

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "kb.cli", *args],
            env={**os.environ, "KB_HOME": str(store.root)},
            text=True,
            capture_output=True,
            check=False,
        )

    with service(store, live=True) as live:
        assert cli("verify").returncode != 0
        assert json.loads(cli("incidents").stdout)[0]["sha256"] == SHA
        assert live.get(url(receipt), headers=user).status_code == 410
        assert run(store, once=True) == {"failed": 1}
        source = tmp_path / "original"
        source.write_bytes(DATA)
        result = cli("repair", SHA, str(source))
        assert result.returncode == 0 and json.loads(result.stdout)["queued"] == 1
        assert obj.stat().st_mode & 0o777 == 0o400
        assert live.get(url(receipt), headers=user).content == DATA
        assert run(store, once=True) == {"ready": 1}
        text = "/api/v1/docs/" + receipt["doc_id"] + "/revisions/1/text"
        assert live.get(text, headers=user).json()["text"] == DATA.decode()
    assert json.loads(cli("incidents").stdout) == []
    assert json.loads(cli("verify").stdout)["indexed_revisions"] == 1
