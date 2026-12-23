"""Local source plans exercise per-source checkpoints and collection-wide code releases."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from kb import importer
from kb.db import setting, transaction
from kb.importer import Source, sync
from kb.recovery import backup, restore

COLLECTION = "code:Demo"
A, B, C = ("a" * 40, "b" * 40, "c" * 40)


@pytest.fixture
def repo(store, admin, tmp_path):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES (?, 'sync')", (COLLECTION,))
    for commit in (A, B, C):
        folder = tmp_path / commit
        folder.mkdir()
        (folder / "demo.cpp").write_text(f"// revision {commit}")
        (folder / "LICENSE").write_text("Synthetic notice")
    return tmp_path


def plan(commit, **kwargs):
    return Source(
        **{
            "source": "release-" + commit[:8],
            "collection": COLLECTION,
            "source_rev": commit,
            "root": commit,
            "entries": [{"path": "demo.cpp"}, {"path": "LICENSE"}],
            **kwargs,
        }
    )


def state(store):
    with store.connect() as db:
        head = db.execute("SELECT v FROM settings WHERE k=?", ("head:" + COLLECTION,)).fetchone()
        return (
            head[0] if head else None,
            setting(db, "catalog_generation"),
            *(
                db.execute("SELECT count(*) FROM " + t).fetchone()[0]
                for t in ("assets", "snapshots", "jobs", "audit")
            ),
        )


def test_replaying_a_completed_release_never_switches_back(repo, store):
    sync(store, plan(A), repo)
    sync(store, plan(B), repo)
    published = state(store)
    assert published[0] == B
    with pytest.raises(HTTPException, match="expected_head") as blocked:
        sync(store, plan(A), repo)
    assert blocked.value.status_code == 409 and state(store) == published


def test_no_interleaved_activation_across_distinct_sources(repo, store, monkeypatch):
    sync(store, plan(A), repo)
    stage = importer.stage
    after = []

    def competing(*args):
        blob = stage(*args)
        if not after:
            monkeypatch.setattr(importer, "stage", stage)
            sync(store, plan(C), repo)
            after.append(state(store))
        return blob

    monkeypatch.setattr(importer, "stage", competing)
    with pytest.raises(HTTPException, match="Concurrent code"):
        sync(store, plan(B), repo)
    assert state(store) == after[0] and state(store)[0] == C


def test_search_and_detail_agree_on_current_release(repo, store, client, key):
    headers = key(scopes=["files.read"], files_collections=[COLLECTION])
    sync(store, plan(A), repo)
    sync(store, plan(B), repo)
    request = {"collections": [COLLECTION], "filters": {"filename": "demo.cpp", "commit": A}}
    (row,) = client.post("/api/v1/files/search", headers=headers, json=request).json()["results"]
    detail = client.get("/api/v1/files/" + row["asset_id"], headers=headers).json()
    assert row["is_current"] is detail["is_current"] is False


def test_explicit_reactivation_audited_retry_and_restore_watermark(repo, store):
    published = sync(store, plan(A), repo)
    sync(store, plan(B), repo)
    archive = repo / "before"
    backup(store, archive)
    before = state(store)
    for options in ({"expected_head": C}, {"expected_head": B, "expected_snapshot": "old"}):
        with pytest.raises(HTTPException) as failure:
            sync(store, plan(A, **options), repo)
        assert failure.value.status_code == 409 and state(store) == before
    rollback = plan(A, expected_head=B)
    result = sync(store, rollback, repo)
    assert result["snapshot"] == published["snapshot"]
    assert result["changed"] == 0 and result["head_changed"] and result["active_commit"] == A
    after = state(store)
    assert after[0] == A and after[2:5] == before[2:5] and after[-1] == before[-1] + 1
    with store.connect() as db:
        audit = db.execute("""SELECT u.collection, json_extract(a.metadata,'$.commit') AS ref
            FROM audit u JOIN assets a USING(asset_id)
            WHERE action='code.release' ORDER BY u.id DESC""").fetchall()
    assert [tuple(row) for row in audit] == [(COLLECTION, A), (COLLECTION, B), (COLLECTION, A)]
    again = sync(store, rollback, repo)
    assert not again["head_changed"] and state(store) == after
    with pytest.raises(HTTPException, match="Code snapshots changed"):
        restore(store, archive, repo / "out")
    assert not (repo / "out").exists()


def test_archived_only_needs_source_approval_when_no_release(repo, store):
    initial = sync(store, plan(A, current_release=False), repo)
    before = state(store)
    assert before[0] is None
    with pytest.raises(HTTPException, match="expected_snapshot"):
        sync(store, plan(A), repo)
    assert state(store) == before
    published = sync(store, plan(A, expected_snapshot=initial["snapshot"]), repo)
    assert published["head_changed"] and published["changed"] == 0
    assert state(store)[0] == A and state(store)[2:5] == before[2:5]


@pytest.mark.parametrize("withdraw", [False, True])
def test_partial_or_withdrawn_archived_release_cannot_become_current(
    repo, store, client, admin, withdraw
):
    sync(store, plan(A, current_release=False), repo)
    sync(store, plan(B), repo)
    if withdraw:
        with store.connect() as db:
            doc = db.execute("SELECT doc_id FROM documents WHERE path=?", (A + "/LICENSE",)).fetchone()[
                0
            ]
        client.delete(f"/api/v1/admin/docs/{doc}?expected_revision=1", headers=admin).raise_for_status()
    before = state(store)
    partial = plan(A, expected_head=B, entries=[{"path": "demo.cpp"}])
    with pytest.raises(HTTPException, match="Incomplete code release"):
        sync(store, partial, repo)
    assert state(store) == before


def test_reference_only_and_custom_key_cannot_replace_release(repo, store):
    one = sync(store, plan(A, source="stable", entries=[{"path": "demo.cpp", "doc_key": "same"}]), repo)
    before = state(store)
    with pytest.raises(HTTPException, match="another path"):
        sync(
            store,
            plan(
                B,
                source="stable",
                expected_snapshot=one["snapshot"],
                entries=[{"path": "demo.cpp", "doc_key": "same"}],
            ),
            repo,
        )
    with pytest.raises(HTTPException, match="Incomplete code release"):
        sync(store, plan(B, connector="references"), repo)
    assert state(store) == before


def test_stale_precondition_cannot_rewrite_current_commit(repo, store):
    sync(store, plan(A), repo)
    sync(store, plan(B, expected_head=A), repo)
    before = state(store)
    with pytest.raises(HTTPException, match="Stale expected_head"):
        sync(
            store,
            plan(B, expected_head=A, entries=[{"path": "demo.cpp", "metadata": {"role": "guide"}}]),
            repo,
        )
    assert state(store) == before


def test_release_and_audit_fail_together(repo, store, monkeypatch):
    sync(store, plan(A), repo)
    before = state(store)

    def fail(*args, **kwargs):
        raise OSError("write interrupted")

    monkeypatch.setattr(importer, "audit", fail)
    with pytest.raises(OSError, match="interrupted"):
        sync(store, plan(B, expected_head=A), repo)
    assert state(store) == before


def test_head_conditions_require_full_commits_and_code_publication(repo, store):
    with pytest.raises(ValidationError):
        plan(A, expected_head="HEAD")
    with pytest.raises(HTTPException, match="requires a code release"):
        sync(store, plan(A, expected_head=B, current_release=False), repo)
    with pytest.raises(HTTPException, match="requires a code release"):
        sync(store, plan(A, expected_head=B, collection="products-docs"), repo)


def test_one_source_requires_both_preconditions_to_reactivate(repo, store):
    first = sync(store, plan(A, source="stable"), repo)
    second = sync(store, plan(B, source="stable", expected_snapshot=first["snapshot"]), repo)
    before = state(store)
    with pytest.raises(HTTPException, match="expected_snapshot"):
        sync(store, plan(A, source="stable", expected_head=B), repo)
    with pytest.raises(HTTPException, match="expected_head"):
        sync(store, plan(A, source="stable", expected_snapshot=second["snapshot"]), repo)
    assert state(store) == before
    result = sync(
        store, plan(A, source="stable", expected_snapshot=second["snapshot"], expected_head=B), repo
    )
    assert result["head_changed"] and result["changed"] == 0 and state(store)[0] == A


def test_reactivation_keeps_unresolved_originals_out_of_service(repo, store):
    from kb.originals import blob_path
    from kb.recovery import checksum, repair_original, verify

    sync(store, plan(A), repo)
    sync(store, plan(B), repo)
    file = repo / A / "demo.cpp"
    sha = checksum(file)
    blob_path(store, sha).unlink()
    with pytest.raises(HTTPException, match="need repair"):
        verify(store)
    before = state(store)
    with pytest.raises(HTTPException, match="Incomplete code release"):
        sync(store, plan(A, expected_head=B), repo)
    assert state(store) == before
    repair_original(store, sha, file)
    assert sync(store, plan(A, expected_head=B), repo)["head_changed"]


def test_legacy_moved_key_does_not_reduce_approved_scope(repo, store):
    import json

    from kb.originals import publish, stage

    first = sync(store, plan(A, source="stable"), repo)
    one = [{"path": "demo.cpp"}]
    second = sync(
        store, plan(B, source="stable", expected_snapshot=first["snapshot"], entries=one), repo
    )
    # Earlier importers let the same key move between commits. Only demo.cpp
    # remains current within A, but A was originally approved with LICENSE.
    with store.connect() as db, transaction(db):
        old = db.execute(
            """SELECT d.doc_key,a.metadata,a.revision FROM documents d JOIN assets a USING(doc_id)
               WHERE d.path=? AND a.revision=d.current_revision""",
            (A + "/LICENSE",),
        ).fetchone()
        info = dict(json.loads(old["metadata"]), commit=B, source_rev=B, path=B + "/LICENSE")
        blob = stage(store, info["path"], (repo / B / "LICENSE").read_bytes())
        publish(db, COLLECTION, old["doc_key"], info, blob, expected=old["revision"])
    before = state(store)
    with pytest.raises(HTTPException, match="Incomplete code release"):
        sync(
            store,
            plan(
                A, source="stable", entries=one, expected_head=B, expected_snapshot=second["snapshot"]
            ),
            repo,
        )
    assert state(store) == before


def test_history_cannot_edit_active_commit(repo, store, client, key):
    headers = key(scopes=["files.read"], files_collections=[COLLECTION])

    def listing():
        return (
            client.get("/api/v1/files", params={"collection": COLLECTION}, headers=headers)
            .raise_for_status()
            .json()["results"]
        )

    initial = sync(store, plan(A), repo)
    visible = listing()
    before = state(store)
    assert len(visible) == 2 and all(r["is_current"] and r["revision"] == 1 for r in visible)
    historical = plan(A, current_release=False)
    replay = sync(store, historical, repo)
    assert replay["snapshot"] == initial["snapshot"] and replay["changed"] == 0
    (repo / A / "extra.cpp").write_text("// added")
    for entries in (
        [{"path": "demo.cpp"}],
        [{"path": "demo.cpp", "metadata": {"role": "guide"}}, {"path": "LICENSE"}],
        [{"path": "demo.cpp"}, {"path": "LICENSE"}, {"path": "extra.cpp"}],
    ):
        with pytest.raises(HTTPException) as blocked:
            sync(store, plan(A, current_release=False, entries=entries), repo)
        assert blocked.value.status_code == 409
    (repo / A / "demo.cpp").write_text("// rewritten")
    with pytest.raises(HTTPException, match="explicit code release"):
        sync(store, historical, repo)
    assert state(store) == before and listing() == visible
    assert sync(store, plan(A), repo)["changed"] == 1


def test_history_rechecks_head_after_staging(repo, store, monkeypatch):
    initial = sync(store, plan(A, current_release=False), repo)
    sync(store, plan(B), repo)
    stage = importer.stage

    def activate(*args):
        blob = stage(*args)
        monkeypatch.setattr(importer, "stage", stage)
        sync(store, plan(A, expected_head=B, expected_snapshot=initial["snapshot"]), repo)
        return blob

    monkeypatch.setattr(importer, "stage", activate)
    with pytest.raises(HTTPException, match="Concurrent code"):
        sync(store, plan(A, current_release=False), repo)
    assert state(store)[0] == A


def test_release_checks_previous_head_originals(repo, store):
    from kb.originals import blob_path
    from kb.recovery import checksum

    sync(store, plan(A), repo)
    before = state(store)
    blob_path(store, checksum(repo / A / "demo.cpp")).unlink()
    with pytest.raises(HTTPException, match="Originals changed"):
        sync(store, plan(B), repo)
    assert state(store) == before
