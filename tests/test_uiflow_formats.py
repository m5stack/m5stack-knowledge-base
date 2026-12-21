"""UIFlow example files are untrusted data. Only Python source needs a text index."""

import json

import pytest
from fastapi import HTTPException

from kb.db import transaction
from kb.originals import indexable, publish, stage, validate_file
from kb.worker import run

COLLECTION = "uiflow2-docs"
BLOCKS = json.dumps({"version": "2.5", "type": "example", "components": []}).encode()


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"[]",
        b"{}",
        b"\0",
        b"\xff",
        b'{"type":true}',
        b'{"version":"2", "type":"x","components":[NaN]}',
    ],
)
def test_m5f2_rejects_malformed_projects(data):
    with pytest.raises(HTTPException) as exc:
        validate_file("example.m5f2", data, 4096)
    assert exc.value.status_code == 415


def test_source_index_is_scoped_to_the_documentation_collection():
    assert indexable(COLLECTION, "helpers/demo.PY")
    assert not indexable("code:other", "demo.py")
    assert not indexable("products-docs", "example.py")
    assert not indexable(COLLECTION, "helpers/demo.m5f2")
    validate_file("example.m5f2", BLOCKS, 4096)


def test_uiflow_projects_are_downloadable_and_code_is_read_not_executed(store, client, key, tmp_path):
    marker = tmp_path / "unwanted"
    original = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n\nprint('UniqueBoardProbe')\n".encode()
    items = {}
    with store.connect() as db, transaction(db):
        for path, data in [("demo.m5f2", BLOCKS), ("main.py", original)]:
            items[path] = publish(
                db,
                COLLECTION,
                path,
                {"path": path, "product": "UIFlow2", "subject": "Demo", "role": "example"},
                stage(store, path, data),
            )["asset_id"]
    assert run(store, once=True) == {"ready": 1}
    headers = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[COLLECTION],
        text_collections=[COLLECTION],
        files_collections=[COLLECTION],
    )
    for path, data in [("demo.m5f2", BLOCKS), ("main.py", original)]:
        response = client.get(f"/api/v1/files/{items[path]}/original", headers=headers)
        assert response.status_code == 200 and response.content == data
    with store.connect(index=True) as idx:
        assert (
            idx.execute("SELECT text FROM extracted WHERE asset_id=?", (items["main.py"],))
            .fetchone()[0]
            .encode()
            == original
        )
        assert (
            idx.execute("SELECT 1 FROM extracted WHERE asset_id=?", (items["demo.m5f2"],)).fetchone()
            is None
        )
    assert not marker.exists()
