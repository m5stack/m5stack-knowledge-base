"""A pilot-generated collection must not return through a backup or old policy."""

import pytest
from fastapi import HTTPException

from kb.access import Identity, Policy
from kb.app import create_app
from kb.db import transaction
from kb.importer import Entry, Source, sync
from tests.test_lan import HOST, ME, session
from tests.test_models import PRODUCTS, seed

OLD = "support-guides"


def test_retired_collection_cannot_be_reimported(store, admin, tmp_path):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (OLD,))
    source = Source(
        source=OLD, collection=OLD, source_rev="v1", root=".", entries=[Entry(path="note.md")]
    )
    (tmp_path / "note.md").write_text("# Note\n\nLegacy source")
    with pytest.raises(HTTPException, match="Retired collection"):
        sync(store, source, tmp_path)


def test_restored_policy_never_grants_retired_source(store, admin, client, monkeypatch):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (OLD,))
    current = seed(store)
    old = seed(store, "# Withdrawn\n\nLegacyDocument", collection=OLD)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{PRODUCTS},{OLD}")
    with session(create_app(store)) as http:
        assert http.get(ME).json()["search_collections"] == [PRODUCTS]
        ask = {"q": "LegacyDocument", "collections": [OLD], "include_history": True}
        assert http.post("/api/v1/search", json=ask).status_code == 403
        assert not http.post("/api/v1/search", json={"q": "LegacyDocument"}).json()["results"]
        for src, ok in [(old, False), (current, True)]:
            path = f"/api/v1/docs/{src['doc_id']}/revisions/1/text"
            response = http.get(path, params={"asset_id": src["asset_id"]})
            assert response.status_code == 200 if ok else response.status_code in (403, 404)
    policy = Policy(
        name="old",
        scopes=["search", "text.read", "files.read", "write"],
        search_collections=[PRODUCTS, OLD],
        files_collections=[OLD],
        text_collections=[OLD],
        write_collections=[OLD],
    )
    reader = Identity("previous", 1, policy)
    assert reader.allowed("search") == {PRODUCTS}
    assert not reader.allowed("files.read") and not reader.allowed("text.read")
    assert not reader.can_write(OLD, "k", "note.md")
    assert client.post("/api/v1/admin/keys", headers=admin, json=policy.model_dump()).status_code == 400
    groups = client.get("/api/v1/admin/collections", headers=admin).json()
    assert OLD not in str(groups)
