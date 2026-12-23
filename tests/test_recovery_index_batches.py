"""Exercise the private restore index through real snapshots and local readers."""

import sqlite3
from contextlib import contextmanager

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb import knowledge, recovery, worker
from kb.app import create_app
from kb.db import Store, transaction
from kb.originals import blob_path, publish, stage
from tests.test_knowledge import _pdf

DOCS = "products-docs"


def add(store, path, data, *, revision=0, collection=DOCS):
    blob = stage(store, path, data) if data is not None else None
    with store.connect() as db, transaction(db):
        return publish(db, collection, path, {"path": path}, blob, expected=revision)


def copies(store):
    # Many independent publication tickets for one original, with an uneven tail.
    blob = stage(store, "note.md", b"Batch notes")
    with store.connect() as db, transaction(db):
        return {
            publish(db, DOCS, f"note{i}", {"path": f"note{i}.md"}, blob)["asset_id"] for i in range(521)
        }


def test_restore_rebuilds_individual_revisions_and_finishes_active_tickets(
    store, client, admin, key, tmp_path
):
    old = add(store, "guide.md", b"Formertext")
    gone = add(store, "gone.md", b"Formertext")
    assert worker.run(store, once=True) == {"ready": 2}
    client.delete(
        "/api/v1/admin/docs/" + gone["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    stale = add(store, "guide.md", b"Unpublished", revision=1)
    current = add(store, "guide.md", b"Currenttext", revision=2)
    assert worker.run(store, once=True) == {"superseded": 1, "ready": 1}

    blank = _pdf([""])
    failed = add(store, "blank.pdf", blank)
    restricted = add(store, "private.md", b"Currenttext", collection="uiflow2-docs")
    with store.connect() as db:
        assert {worker.claim(db)["asset_id"] for _ in range(2)} == {
            failed["asset_id"],
            restricted["asset_id"],
        }
    pending = copies(store)
    offline = add(store, "reference.md", None)
    opaque = add(store, "settings.json", b"{}")
    archive = tmp_path / "backup"
    receipt = recovery.backup(store, archive)
    # This grant did not exist at backup time. Both collections share the same original.
    reader = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[DOCS],
        text_collections=[DOCS],
        files_collections=[DOCS],
    )
    restored = Store(tmp_path / "restored")
    report = recovery.restore(store, archive, restored.root, expected=receipt["manifest_sha256"])
    ready = pending | {current["asset_id"], restricted["asset_id"]}
    indexed = ready | {old["asset_id"]}
    assert report["ready"] == len(ready)
    assert report["history"] == report["failed"] == 1
    assert report["revisions"] == len(pending) + 8
    assert report["unique_blobs"] == 6
    assert recovery.verify(restored)["indexed_revisions"] == len(indexed)
    with restored.connect(index=True) as idx:
        assert {r[0] for r in idx.execute("SELECT asset_id FROM extracted")} == indexed
    with restored.connect() as db:
        statuses = {
            asset: (state, version, job, claim)
            for asset, state, version, job, claim in db.execute(
                """SELECT asset_id, parse_status, indexed_version, status, claim
                   FROM assets JOIN jobs USING(asset_id)"""
            )
        }
    for asset in indexed:
        assert statuses[asset] == ("ready", knowledge.PARSER_VERSION, "ready", None)
    assert statuses[failed["asset_id"]] == ("failed", None, "failed", None)
    assert statuses[stale["asset_id"]] == ("superseded", None, "superseded", None)
    for item in (offline, opaque):
        assert statuses[item["asset_id"]] == ("skipped", None, "skipped", None)
    assert worker.run(restored, once=True) == {}

    with TestClient(create_app(restored), headers=reader) as api:

        def text(item):
            return api.get(f"/api/v1/docs/{item['doc_id']}/revisions/{item['revision']}/text")

        def search(q):
            return (
                api.post("/api/v1/search", json={"q": q, "retrieval": "local"})
                .raise_for_status()
                .json()
            )

        assert text(old).raise_for_status().json()["text"] == "Formertext"
        assert text(current).raise_for_status().json()["text"] == "Currenttext"
        assert text(stale).status_code == text(failed).status_code == 409
        assert text(gone).status_code == text(restricted).status_code == 404
        assert (
            api.get(f"/api/v1/files/{failed['asset_id']}/original").raise_for_status().content == blank
        )
        assert search("Formertext")["results"] == []
        (match,) = search("Currenttext")["results"]
        assert match["citation"]["asset_id"] == current["asset_id"]


def test_late_index_write_failure_discards_private_restore_and_allows_retry(
    store, admin, tmp_path, monkeypatch
):
    pending = copies(store)
    archive = tmp_path / "backup"
    pin = recovery.backup(store, archive)["manifest_sha256"]
    target = tmp_path / "output" / "restored"
    publish_index = knowledge.publish
    written = set()

    def fail_last(db, item, parsed):
        publish_index(db, item, parsed)
        written.add(item["asset_id"])
        if written == pending:
            raise sqlite3.OperationalError("injected index failure")

    with monkeypatch.context() as patch:
        patch.setattr(knowledge, "publish", fail_last)
        with pytest.raises(sqlite3.OperationalError, match="injected index failure"):
            recovery.restore(store, archive, target, expected=pin)
    assert not list(target.parent.iterdir())
    with store.connect() as db:
        assert {r[0] for r in db.execute("SELECT asset_id FROM jobs WHERE status='pending'")} == pending
    assert recovery.restore(store, archive, target, expected=pin)["ready"] == len(pending)
    assert recovery.verify(Store(target))["indexed_revisions"] == len(pending)


@pytest.mark.parametrize("fail_index", [False, True])
def test_rejected_commit_of_later_batch_discards_both_databases(
    store, admin, tmp_path, monkeypatch, fail_index
):
    pending = copies(store)
    archive = tmp_path / "backup"
    pin = recovery.backup(store, archive)["manifest_sha256"]
    target = tmp_path / "output" / "restored"
    published = []
    publish_index = knowledge.publish

    def record(db, item, parsed):
        publish_index(db, item, parsed)
        published.append(item["asset_id"])

    def deny_commit(op, action, *_):
        if op == sqlite3.SQLITE_TRANSACTION and action == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def reject_second_batch(db):
        with transaction(db):
            yield
            if len(published) == 128:
                is_index = db.execute("PRAGMA database_list").fetchone()[2].endswith("index.sqlite")
                if is_index == fail_index:
                    db.set_authorizer(deny_commit)

    with monkeypatch.context() as patch:
        patch.setattr(knowledge, "publish", record)
        patch.setattr(recovery, "transaction", reject_second_batch)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            recovery.restore(store, archive, target, expected=pin)
    assert len(published) == len(set(published)) == 128
    assert not list(target.parent.iterdir())
    assert recovery.verify_backup(archive, expected=pin)["pinned"]
    assert recovery.restore(store, archive, target, expected=pin)["ready"] == len(pending)
    assert recovery.verify(Store(target))["indexed_revisions"] == len(pending)


def test_restore_cannot_downgrade_previously_ready_history(store, admin, tmp_path, monkeypatch):
    old = add(store, "guide.md", b"Original")
    assert worker.run(store, once=True) == {"ready": 1}
    add(store, "guide.md", b"Replacement", revision=1)
    archive = tmp_path / "backup"
    pin = recovery.backup(store, archive)["manifest_sha256"]
    target = tmp_path / "output" / "restored"
    parse = knowledge.parse

    def reject_history(item, data):
        if item["asset_id"] == old["asset_id"]:
            raise ValueError("injected parser regression")
        return parse(item, data)

    monkeypatch.setattr(knowledge, "parse", reject_history)
    with pytest.raises(HTTPException, match="Previously indexed text") as blocked:
        recovery.restore(store, archive, target, expected=pin)
    assert blocked.value.status_code == 409
    assert not list(target.parent.iterdir())


def test_shared_original_is_reverified_before_each_parse(store, admin, tmp_path, monkeypatch):
    add(store, "one.md", b"Shared")
    add(store, "two.md", b"Shared")
    archive = tmp_path / "backup"
    pin = recovery.backup(store, archive)["manifest_sha256"]
    target = tmp_path / "output" / "restored"
    parse = recovery.parse_source
    parsed = []

    def damage_after_parse(dest, db, item, data):
        result = parse(dest, db, item, data)
        parsed.append(item["asset_id"])
        assert dest.root.parent == target.parent
        path = blob_path(dest, item["sha256"])
        path.unlink()
        path.write_bytes(b"!" * len(data))
        path.chmod(0o400)
        return result

    monkeypatch.setattr(recovery, "parse_source", damage_after_parse)
    with pytest.raises(HTTPException, match="Original verification failed") as blocked:
        recovery.restore(store, archive, target, expected=pin)
    assert blocked.value.status_code == 503
    assert len(parsed) == 1
    assert not list(target.parent.iterdir())
    assert recovery.verify_backup(archive, expected=pin)["unique_blobs"] == 1
    assert recovery.verify(store)["objects"] == 1


@pytest.mark.parametrize("field", ["title", "category"])
def test_invalid_directory_unicode_isolated_during_indexing_and_restore(store, admin, tmp_path, field):
    import json

    path = "json/start_page_en.json"
    entry = {"category": "Start", "detail": [{"title": "Guide"}]}
    (entry if field == "category" else entry["detail"][0])[field] = "\ud800"
    blob = stage(store, path, json.dumps({"Contents": [entry]}).encode())
    metadata = {
        "path": path,
        "path_in_repo": "static/" + path,
        "locale": "en",
        "family": "start",
        "kind": "document",
        "source": "docs-center",
        "source_rev": "1",
        "role": "guide",
        "title": "Start",
    }
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES ('docs-center','sync')")
        bad = publish(db, "docs-center", "bad", metadata, blob)
    add(store, "good.md", b"Good document")
    archive = tmp_path / "pending"
    recovery.backup(store, archive)
    assert worker.run(store, once=True) == {"failed": 1, "ready": 1}
    restored = Store(tmp_path / "restored")
    report = recovery.restore(store, archive, restored.root)
    assert report["failed"] == report["ready"] == 1
    for library in (store, restored):
        assert worker.run(library, once=True) == {}
        assert recovery.verify(library)["indexed_revisions"] == 1
        with library.connect() as db:
            row = db.execute(
                """SELECT status,claim,error,parse_status FROM jobs JOIN assets USING(asset_id)
                   WHERE job_id=?""",
                (bad["job_id"],),
            ).fetchone()
            assert tuple(row) == ("failed", None, "parse_failed", "failed")
