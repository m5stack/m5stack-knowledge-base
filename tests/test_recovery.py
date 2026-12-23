import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb.access import bootstrap
from kb.app import create_app
from kb.db import Store
from kb.recovery import backup, restore, verify
from kb.worker import run

URL = "/api/v1"
DOC = URL + "/collections/progress/docs/"


def test_restore_preserves_history_and_respects_later_revocations(store, client, key, admin, tmp_path):
    editor = key(
        scopes=["write", "files.read", "text.read", "search"],
        write_collections=["progress"],
        search_collections=["progress"],
        files_collections=["progress"],
        text_collections=["progress"],
    )
    old = key(scopes=["files.read"], files_collections=["progress"])
    old_id = client.get(URL + "/me", headers=old).json()["id"]
    original = client.put(DOC + "first", headers=editor, json={"markdown": "before"}).json()
    withdrawn = client.put(DOC + "second", headers=editor, json={"markdown": "before"}).json()
    assert run(store, once=True) == {"ready": 2}
    latest = client.put(
        DOC + "first", headers=editor, json={"markdown": "after", "expected_revision": 1}
    ).json()
    assert run(store, once=True) == {"ready": 1}
    snapshot = tmp_path / "saved"
    saved = backup(store, snapshot)
    assert saved["unique_blobs"] == 2
    assert client.post(URL + f"/admin/keys/{old_id}/revoke", headers=admin).status_code == 200
    assert (
        client.delete(
            URL + "/admin/docs/" + withdrawn["doc_id"], headers={**admin, "If-Match": '"1"'}
        ).status_code
        == 200
    )
    target = tmp_path / "checked"
    authority = verify(store)
    assert authority["catalog_generation"] > saved["catalog_generation"]
    report = restore(store, snapshot, target, expected=saved["manifest_sha256"])
    assert report["history"] == 1
    checked = verify(Store(target))
    assert checked["indexed_revisions"] == 2
    assert checked["catalog_generation"] == report["catalog_generation"]
    assert report["catalog_generation"] == authority["catalog_generation"] + 1
    with TestClient(create_app(Store(target))) as recovered:
        assert recovered.get(URL + "/me", headers=old).status_code == 401
        for item in (latest, original, withdrawn):
            r = recovered.get(URL + f"/files/{item['asset_id']}/original", headers=editor)
            if item == withdrawn:
                assert r.status_code == 404
                continue
            assert r.content == (b"after" if item == latest else b"before")
            q = URL + f"/docs/{item['doc_id']}/revisions/{item['revision']}/text"
            assert recovered.get(q, headers=editor).json()["text"] == r.text
        assert (
            recovered.post(URL + "/search", headers=editor, json={"q": "before"}).json()["results"]
            == []
        )
        assert recovered.post(URL + "/search", headers=editor, json={"q": "after"}).json()["total"] == 1
    with pytest.raises(HTTPException):
        restore(store, snapshot, target)


def test_no_partial_or_silent_rollback(store, client, key, tmp_path):
    writer = key(scopes=["write"], write_collections=["progress"])
    client.put(DOC + "first", headers=writer, json={"markdown": "one"}).raise_for_status()
    old = tmp_path / "saved"
    backup(store, old)
    client.put(
        DOC + "first", headers=writer, json={"markdown": "two", "expected_revision": 1}
    ).raise_for_status()
    target = tmp_path / "target"
    with pytest.raises(HTTPException, match="Newer revisions"):
        restore(store, old, target)
    assert not target.exists()
    fresh = tmp_path / "fresh"
    backup(store, fresh)
    damaged = next((fresh / "sources").glob("*/*"))
    damaged.chmod(0o600)
    damaged.write_bytes(b"err")
    with pytest.raises(HTTPException, match="damaged"):
        restore(store, fresh, target)
    assert not target.exists()
    assert verify(store)["objects"] == 2


@pytest.mark.parametrize("state", ["missing", "migrated", "unrelated"])
def test_restore_requires_current_authority(store, admin, tmp_path, state):
    archive = tmp_path / "archive"
    backup(store, archive)
    unrelated = Store(tmp_path / "other")
    target = tmp_path / "restored"
    if state == "migrated":
        unrelated.migrate()
    elif state == "unrelated":
        bootstrap(unrelated)
    with pytest.raises(HTTPException) as blocked:
        restore(unrelated, archive, target)
    assert blocked.value.status_code == 409 and not target.exists()


@pytest.mark.parametrize("previous_revision", [0, 1])
def test_new_then_withdrawn_revision_still_requires_fresh_backup(
    store, client, admin, key, tmp_path, previous_revision
):
    writer = key(scopes=["write"], write_collections=["progress"])
    url = DOC + "withdrawn"
    if previous_revision:
        client.put(url, headers=writer, json={"markdown": "one"}).raise_for_status()
    archive = tmp_path / "archive"
    backup(store, archive)
    item = (
        client.put(
            url, headers=writer, json={"markdown": "two", "expected_revision": previous_revision}
        )
        .raise_for_status()
        .json()
    )
    client.delete(
        URL + "/admin/docs/" + item["doc_id"],
        headers={**admin, "If-Match": f'"{item["revision"]}"'},
    ).raise_for_status()
    assert client.put(url, headers=writer, json={"markdown": "retry"}).status_code == 409
    target = tmp_path / "restored"
    with pytest.raises(HTTPException, match="fresh backup"):
        restore(store, archive, target)
    assert not target.exists()
    fresh = tmp_path / "fresh"
    backup(store, fresh)
    assert restore(store, fresh, target)["revisions"] == previous_revision + 1
    with TestClient(create_app(Store(target))) as recovered:
        assert recovered.put(url, headers=writer, json={"markdown": "retry"}).status_code == 409


@pytest.mark.parametrize("divergent_revision", [False, True])
def test_restore_rejects_divergent_withdrawal(store, client, admin, key, tmp_path, divergent_revision):
    writer = key(scopes=["write"], write_collections=["progress"])
    first = (
        client.put(DOC + "same", headers=writer, json={"markdown": "base"}).raise_for_status().json()
    )
    initial = tmp_path / "initial"
    backup(store, initial)
    branch = Store(tmp_path / "branch")
    restore(store, initial, branch.root)
    with TestClient(create_app(branch)) as other:
        for api, content in [(client, "A"), (other, "B")]:
            if divergent_revision:
                api.put(
                    DOC + "same", headers=writer, json={"markdown": content, "expected_revision": 1}
                ).raise_for_status()
            if divergent_revision or api is other:
                api.delete(
                    URL + "/admin/docs/" + first["doc_id"],
                    headers={**admin, "If-Match": '"2"' if divergent_revision else '"1"'},
                ).raise_for_status()
    backup(branch, tmp_path / "alternate")
    with pytest.raises(HTTPException, match="Mismatched current assets"):
        restore(store, tmp_path / "alternate", tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_older_authority_does_not_withdraw_a_document_it_never_knew(
    store, client, admin, key, tmp_path
):
    writer = key(scopes=["write"], write_collections=["progress"])
    original = tmp_path / "original"
    backup(store, original)
    older = Store(tmp_path / "older")
    restore(store, original, older.root)
    client.put(DOC + "later", headers=writer, json={"markdown": "later"}).raise_for_status()
    latest = tmp_path / "latest"
    backup(store, latest)
    target = tmp_path / "rejected"
    with pytest.raises(HTTPException, match="diverged"):
        restore(older, latest, target)
    assert not target.exists()


def test_restore_early_backup_keeps_current_initialization(store, tmp_path):
    from kb.access import identify
    from kb.db import setting

    store.migrate()
    archive = tmp_path / "before-init"
    backup(store, archive)
    first = bootstrap(store)
    restored = Store(tmp_path / "restored")
    restore(store, archive, restored.root)
    with pytest.raises(HTTPException, match="Already initialized"):
        bootstrap(restored)
    with restored.connect() as db:
        assert setting(db, "initialized") == "1"
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 1
        assert identify(db, token=first["token"]).id == first["id"]


@pytest.mark.parametrize("operation", ["backup", "restore", "index"])
@pytest.mark.parametrize("link", ["dangling", "parent"])
def test_destinations_reject_links(store, admin, tmp_path, operation, link):
    from kb.indexes import build_index

    archive = tmp_path / "backup"
    backup(store, archive)
    actual = tmp_path / "outside"
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    target = alias if link == "dangling" else alias / "output"
    with pytest.raises(HTTPException) as blocked:
        if operation == "restore":
            restore(store, archive, target)
        elif operation == "backup":
            backup(store, target)
        else:
            build_index(store, target)
    assert blocked.value.status_code == 409
    assert alias.is_symlink() and not actual.exists()


@pytest.mark.parametrize("substitute", ["parent", "target"])
def test_destination_rechecked_at_publication(tmp_path, substitute):
    from kb.recovery import new_directory

    parent = tmp_path / "parent"
    target = parent / "published"
    moved = tmp_path / "moved"
    with pytest.raises(HTTPException, match="Destination changed"), new_directory(target) as out:
        (out.root / "sample").write_bytes(b"data")
        if substitute == "parent":
            parent.rename(moved)
            parent.symlink_to(moved, target_is_directory=True)
        else:
            target.symlink_to(moved, target_is_directory=True)
    assert not target.exists()
    assert not list(parent.glob(".kb-partial-*"))
    if substitute == "target":
        assert target.is_symlink() and not moved.exists()


def test_restore_before_initialization_keeps_current_key_receipts(store, tmp_path):
    from kb.db import setting
    from tests.conftest import bearer

    store.migrate()
    archive = tmp_path / "early"
    saved = backup(store, archive)
    headers = {**bearer(bootstrap(store)["token"]), "Idempotency-Key": "test-early"}
    policy = {"name": "example", "scopes": []}
    url = URL + "/admin/keys"
    with TestClient(create_app(store)) as live:
        issued = live.post(url, headers=headers, json=policy).raise_for_status().json()["id"]

    restored = Store(tmp_path / "restored")
    restore(store, archive, restored.root, expected=saved["manifest_sha256"])
    with pytest.raises(HTTPException, match="Already initialized"):
        bootstrap(restored)
    with TestClient(create_app(restored)) as client:
        replay = client.post(url, headers=headers, json=policy)
        assert replay.status_code == 200 and replay.json() == {"id": issued, "status": "committed"}
        assert client.post(url, headers=headers, json=dict(policy, name="other")).status_code == 409
    with restored.connect() as db:
        assert setting(db, "initialized") == "1"
        assert db.execute("SELECT count(*) FROM api_keys").fetchone()[0] == 2
