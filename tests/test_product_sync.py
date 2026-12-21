"""Publication is checked as a whole, including when the public list shrinks."""

import json
import subprocess

import pytest
from fastapi import HTTPException

from kb import worker
from kb.db import Store, transaction
from kb.importer import Source, sync
from kb.originals import publish, stage
from ops import product_sync as ps


def item(name="Point", sku="T1", series="Core", *, public=True):
    return {"link": "/zh_CN/core/" + name, "name": name, "sku": sku, "series": series, "public": public}


def path(row):
    return "static" + row["link"] + ".md"


BASE = [item(), item("Tool", "U1", "Unit")]


def make(tmp_path, monkeypatch, rows=BASE, *, rev="1", parents=(), extra=None):
    data = {ps.CATALOG: json.dumps({"Products": rows}).encode()}
    for r in rows:
        if r.get("public") is True:
            data[path(r)] = ("# " + r["name"] + "\nThis is a bench document.").encode()
    data.update(extra or {})
    with monkeypatch.context() as m:

        def read(root, revision, file, _limit):
            assert revision == rev * 40
            return data[file]

        m.setattr(ps, "read_git", read)
        m.setattr(ps.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0))
        out = tmp_path / rev
        ps.prepare(out, tmp_path, rev * 40, [r * 40 for r in parents])
    return out


def apply(store, folder):
    change = ps.refresh(store, folder)
    assert not change["blocked"]
    return ps.refresh(store, folder, expected=change["preview_sha256"])


def rows(store):
    with store.connect() as db:
        return {
            p["path"]: dict(p)
            for p in db.execute("""SELECT d.path,d.doc_id,d.current_revision,a.asset_id,a.metadata,a.sha256
                FROM documents d JOIN assets a USING(doc_id)
                WHERE a.revision=d.current_revision AND d.deleted_at IS NULL AND d.collection='products-docs'""")
        }


def counts(store):
    with store.connect() as db:
        return tuple(
            db.execute("select count(*) from " + t).fetchone()[0]
            for t in ("documents", "assets", "jobs", "snapshots", "audit")
        )


def test_dry_run_two_sources_repeat_and_content_update(store, admin, tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    before = counts(store)
    planned = ps.refresh(store, a)
    assert planned["counts"] == {"added": 2}
    assert before == counts(store)
    assert not list((store.root / "sources").glob("*/*"))
    assert apply(store, a)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    first = rows(store)
    after = counts(store)
    assert apply(store, a)["published"] == 0
    assert after == counts(store)
    with pytest.raises(HTTPException) as stale:
        ps.refresh(store, a, expected=planned["preview_sha256"])
    assert stale.value.status_code == 409
    b = make(tmp_path, monkeypatch, rev="2", parents=["1"])
    assert apply(store, b)["published"] == 0
    assert rows(store) == first
    assert counts(store)[3] == after[3] + 2
    assert worker.run(store, once=True) == {}
    c = make(
        tmp_path,
        monkeypatch,
        BASE + [item("New", "N1")],
        rev="3",
        parents=["2"],
        extra={path(BASE[1]): b"Another edition\n"},
    )
    updated = apply(store, c)
    assert updated["counts"] == {"added": 1, "content": 1} and updated["unchanged"] == 1
    new = rows(store)
    assert new[path(BASE[0])] == first[path(BASE[0])]
    change = new[path(BASE[1])]
    assert change["doc_id"] == first[path(BASE[1])]["doc_id"] and change["current_revision"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    assert ps.refresh(store, a)["blocked"][0]["reason"] == "unexpected_snapshot"


def test_metadata_only_preserves_original_owner_and_warns_dependent_lines(
    store, admin, tmp_path, monkeypatch
):
    a = make(tmp_path, monkeypatch)
    apply(store, a)
    prior = rows(store)[path(BASE[0])]
    with store.connect() as db, transaction(db):
        publish(
            db,
            "datasheets",
            "chip",
            {
                "path": "chip.pdf",
                "kind": "datasheet",
                "evidence_path": prior["path"],
                "evidence_line": 5,
                "source_rev": "1" * 40,
            },
            None,
        )
    b = make(tmp_path, monkeypatch, [item(series="Module"), BASE[1]], rev="2", parents=["1"])
    report = apply(store, b)
    assert report["counts"] == {"metadata": 1}
    assert report["changes"][0]["citations_to_review"] == 1
    assert report["changes"][0]["fields"] == {"series": ["Core", "Module"]}
    new = rows(store)[prior["path"]]
    assert json.loads(new["metadata"])["source"] == ps.PRODUCT_SOURCE
    assert prior["sha256"] == new["sha256"] and prior["doc_id"] == new["doc_id"]
    assert prior["asset_id"] != new["asset_id"]


@pytest.mark.parametrize("reason", ["missing", "hidden", "placeholder", "renamed"])
def test_source_shrink_and_placeholder_never_publish_the_other_group(
    store, admin, tmp_path, monkeypatch, reason
):
    apply(store, make(tmp_path, monkeypatch))
    contents = {path(BASE[1]): b"an updated text\n"}
    first = []
    if reason == "hidden":
        first = [item(public=False)]
    if reason == "placeholder":
        first = [item()]
        contents[path(BASE[0])] = b"# Point\nComing Soon!\n"
    if reason == "renamed":
        first = [item(name="Moved")]
    b = make(tmp_path, monkeypatch, first + [BASE[1]], rev="2", parents=["1"], extra=contents)
    before = counts(store)
    report = ps.refresh(store, b)
    assert report["blocked"] == [{"path": path(BASE[0]), "reason": "absent_from_public_snapshot"}]
    assert report["preview_sha256"] is None and report["counts"]["content"] == 1
    with pytest.raises(HTTPException):
        ps.refresh(store, b, expected="1" * 64)
    assert counts(store) == before


def test_withdrawn_or_other_source_cannot_be_overwritten(store, admin, client, tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    sync(
        store,
        Source(
            source="separate",
            collection="products-docs",
            source_rev="test",
            root="pages",
            entries=[{"path": path(BASE[1])}],
        ),
        a,
    )
    assert ps.refresh(store, a)["blocked"][0]["reason"] == "other_owner"
    row = rows(store)[path(BASE[1])]
    client.delete(
        "/api/v1/admin/docs/" + row["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    assert ps.refresh(store, a)["blocked"][0]["reason"] == "withdrawn"


def test_failure_after_first_publication_rolls_back_both_groups(store, admin, tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    initial = counts(store)
    real = ps.publish

    def failing(db, collection, key, values, *args, **kwargs):
        if values["product"] == "Tool":
            raise RuntimeError("second source interrupted")
        return real(db, collection, key, values, *args, **kwargs)

    monkeypatch.setattr(ps, "publish", failing)
    with pytest.raises(RuntimeError):
        apply(store, a)
    assert counts(store) == initial and not rows(store)


def test_recheck_after_staging_rejects_concurrent_change(store, admin, tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    apply(store, a)
    b = make(tmp_path, monkeypatch, rev="2", parents=["1"], extra={path(BASE[0]): b"change"})
    real = ps.stage

    def stage_then_withdraw(*args):
        obj = real(*args)
        with store.connect() as db, transaction(db):
            db.execute("UPDATE documents SET deleted_at='withdrawn' WHERE path=?", (path(BASE[1]),))
        return obj

    monkeypatch.setattr(ps, "stage", stage_then_withdraw)
    with pytest.raises(HTTPException) as denied:
        apply(store, b)
    assert denied.value.status_code == 409
    assert rows(store)[path(BASE[0])]["current_revision"] == 1


@pytest.mark.parametrize(
    "issue", ["digest", "symlink", "duplicate", "outside", "missing", "changed_title"]
)
def test_changed_inputs_require_new_preview(store, admin, tmp_path, monkeypatch, issue):
    a = make(tmp_path, monkeypatch)
    approved = ps.refresh(store, a)["preview_sha256"]
    manifest = a / "products.json"
    target = a / "pages" / path(BASE[0])
    bundle = json.loads(manifest.read_text())
    if issue == "digest":
        target.write_text("Oops")
    elif issue == "missing":
        target.unlink()
    elif issue == "symlink":
        target.unlink()
        target.symlink_to(a / "pages" / path(BASE[1]))
    elif issue == "duplicate":
        bundle["pages"].append(bundle["pages"][0])
    elif issue == "outside":
        bundle["pages"][0]["path"] = "static/zh_CN/github/Point.md"
    else:
        bundle["pages"][0]["product"] = "Changed"
    manifest.write_text(json.dumps(bundle))
    with pytest.raises((OSError, ValueError, HTTPException)):
        ps.refresh(store, a, expected=approved)
    assert not rows(store)


def test_conflicting_flags_bad_public_metadata_and_empty_inputs(tmp_path, monkeypatch):
    for n, pairs in enumerate(
        ([item(), item(public=False)], [item(), item(sku="different")], [item(public=False)])
    ):
        with pytest.raises((ValueError, HTTPException)):
            make(tmp_path, monkeypatch, pairs, rev=str(n))
        assert not (tmp_path / str(n) / "products.json").exists()


def test_checkout_dirty_data_and_git_replacements_not_used(tmp_path, store, admin):
    repo = tmp_path / "git"
    repo.mkdir()

    def git(*cmd):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Tester",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *cmd,
            ],
            text=True,
        ).strip()

    git("init", "-q")
    file = repo / path(BASE[0])
    catalog = repo / ps.CATALOG
    for p in (file, catalog):
        p.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({"Products": [BASE[0]]}))

    def commit(version):
        file.write_text(version)
        git("add", "static")
        git("commit", "-qm", version)
        return git("rev-parse", "HEAD")

    first, second = commit("one"), commit("two")
    file.write_text("dirty")
    git("replace", first, second)
    folder = tmp_path / "first"
    ps.prepare(folder, repo, first)
    assert (folder / "pages" / path(BASE[0])).read_text() == "one"
    assert apply(store, folder)["published"] == 1
    follow = tmp_path / "follow"
    ps.prepare(follow, repo, second, [first])
    assert apply(store, follow)["published"] == 1
    assert (follow / "pages" / path(BASE[0])).read_text() == "two"
    with pytest.raises(HTTPException):
        ps.prepare(tmp_path / "reverse", repo, first, [second])
    with pytest.raises(HTTPException):
        ps.prepare(tmp_path / "branch", repo, "HEAD")


def test_restore_cannot_rollback_no_change_product_snapshot(store, admin, tmp_path, monkeypatch):
    from kb.recovery import backup, restore

    apply(store, make(tmp_path, monkeypatch))
    archive = tmp_path / "archive"
    backup(store, archive)
    assert apply(store, make(tmp_path, monkeypatch, rev="2", parents=["1"]))["published"] == 0
    followup = make(tmp_path, monkeypatch, rev="3", parents=["2"])
    assert not ps.refresh(store, followup)["blocked"]
    target = tmp_path / "restored"
    with pytest.raises(HTTPException, match="snapshots changed"):
        restore(store, archive, target)
    assert not target.exists()
    fresh = tmp_path / "fresh"
    backup(store, fresh)
    restore(store, fresh, target)
    assert not ps.refresh(Store(target), followup)["blocked"]


def test_shared_sources_recheck_the_changed_products_separately(store, admin, tmp_path, monkeypatch):
    apply(store, make(tmp_path, monkeypatch))
    current = rows(store)
    b = make(
        tmp_path,
        monkeypatch,
        rev="2",
        parents=["1"],
        extra={path(r): b"# New page\nDifferent link." for r in BASE},
    )
    before = ps.refresh(store, b)
    assert [r["citations_to_review"] for r in before["changes"]] == [0, 0]
    with store.connect() as db, transaction(db):
        publish(
            db,
            "datasheets",
            "shared",
            {
                "path": "part.pdf",
                "source_rev": "1" * 40,
                "kind": "datasheet",
                "role": "component",
                "subject": "PP333",
                "related_products": [r["name"] for r in BASE],
                "product_sources": [
                    {
                        "product": r["name"],
                        "sku": r["sku"],
                        "evidence_path": path(r),
                        "evidence_line": 2,
                        "evidence_sha256": current[path(r)]["sha256"],
                    }
                    for r in BASE
                ],
            },
            None,
        )
    after = ps.refresh(store, b)
    assert [r["citations_to_review"] for r in after["changes"]] == [1, 1]
    assert before["preview_sha256"] != after["preview_sha256"]
    with pytest.raises(HTTPException) as conflict:
        ps.refresh(store, b, expected=before["preview_sha256"])
    assert conflict.value.status_code == 409
    assert rows(store) == current


def _shared_attachment(store, collection, key, pages, *, expected=0):
    first, second = [
        {
            "product": product["name"],
            "sku": product["sku"],
            "evidence_path": path(product),
            "evidence_line": 2,
            "evidence_sha256": pages[path(product)]["sha256"],
            "evidence_source_rev": json.loads(pages[path(product)]["metadata"])["source_rev"],
        }
        for product in BASE
    ]
    meta = {
        "source": "product-media",
        "source_rev": "2" * 40,
        "related_products": ["Point", "Tool"],
    }
    if collection == "product-protocols":
        # Multiple embeds of one protocol still require a single document review.
        meta.update(
            path=f"static/zh_CN/protocol/{key}.md",
            role="protocol",
            protocol_sources=[first, first, second],
        )
        data = b"# Protocol\n"
    else:
        meta.update(
            path=f"{key}.pdf",
            media={
                "role": "schematic" if collection == "schematics" else "datasheet",
                "filename": f"{key}.pdf",
                "link_sha256": "4" * 64,
                "method": "empty",
                "pages": 1,
            },
        )
        data = b"%PDF-1.7\n%fixture\n%%EOF\n"
        if collection == "schematics":
            # The primary page is present both directly and in drawing_sources.
            meta.update(
                first,
                kind="schematic_pdf",
                role="base",
                related_products=["Tool"],
                evidence_collection="products-docs",
                drawing_sources=[first, second],
            )
        else:
            meta.update(
                kind="datasheet", role="component", subject="Part", product_sources=[first, second]
            )
    blob = stage(store, meta["path"], data)
    with store.connect() as db, transaction(db):
        db.execute("INSERT OR IGNORE INTO collections VALUES(?, 'sync', 1)", (collection,))
        publish(db, collection, key, meta, blob, expected=expected)


@pytest.mark.parametrize("collection", ["datasheets", "schematics", "product-protocols"])
def test_shared_assets_count_once_per_product_revision(store, tmp_path, monkeypatch, collection):
    store.migrate()
    apply(store, make(tmp_path, monkeypatch))
    original = rows(store)
    point, tool = map(path, BASE)
    apply(
        store,
        make(tmp_path, monkeypatch, rev="2", parents=["1"], extra={tool: b"# Tool\nRevised link."}),
    )
    current = rows(store)
    candidate = make(
        tmp_path,
        monkeypatch,
        rev="3",
        parents=["2"],
        extra={point: b"# Point\nNew link.", tool: b"# Tool\nNew link."},
    )

    def preview(expected):
        result = ps.refresh(store, candidate)
        assert not result["blocked"]
        assert {x["path"]: x["citations_to_review"] for x in result["changes"]} == expected
        return result["preview_sha256"]

    approval = preview({point: 0, tool: 0})
    _shared_attachment(store, collection, "one", current)
    preview({point: 1, tool: 1})
    with pytest.raises(HTTPException) as conflict:
        ps.refresh(store, candidate, expected=approval)
    assert conflict.value.status_code == 409
    assert rows(store) == current
    _shared_attachment(store, collection, "two", current)
    previous = preview({point: 2, tool: 2})
    # The new edition cites an older Tool page. Neither the superseded asset
    # nor its replacement should count against the current Tool revision.
    _shared_attachment(store, collection, "two", {**current, tool: original[tool]}, expected=1)
    assert preview({point: 2, tool: 1}) != previous
    with store.connect() as db, transaction(db):
        db.execute(
            "UPDATE documents SET deleted_at='withdrawn' WHERE collection=? AND doc_key='one'",
            (collection,),
        )
    preview({point: 1, tool: 0})


def test_other_evidence_collections_do_not_affect_product_approval(store, tmp_path, monkeypatch):
    store.migrate()
    apply(store, make(tmp_path, monkeypatch))
    location = path(BASE[0])
    candidate = make(
        tmp_path, monkeypatch, rev="2", parents=["1"], extra={location: b"# Point\nNew link."}
    )
    before = ps.refresh(store, candidate)
    with store.connect() as db, transaction(db):
        publish(
            db,
            "schematic-desc",
            "elsewhere",
            {
                "path": "Reference.md",
                "source_rev": "1" * 40,
                "evidence_collection": "product-protocols",
                "evidence_path": location,
                "evidence_line": 2,
            },
            None,
        )
    assert ps.refresh(store, candidate) == before


def test_previews_use_the_document_commit_for_external_structures(store, admin, tmp_path, monkeypatch):
    apply(store, make(tmp_path, monkeypatch))
    current = rows(store)
    product = BASE[0]
    location = path(product)
    candidate = make(
        tmp_path,
        monkeypatch,
        rev="2",
        parents=["1"],
        extra={location: b"# Point\nRevised structure.\n"},
    )
    preview = ps.refresh(store, candidate)
    assert preview["changes"][0]["citations_to_review"] == 0
    with store.connect() as db, transaction(db):
        publish(
            db,
            "design-sources",
            "shape",
            {
                "path": "Point.stl",
                "source_rev": "e" * 40,
                "kind": "design_source",
                "role": "mechanical",
                "product": product["name"],
                "sku": product["sku"],
                "evidence_path": location,
                "evidence_collection": "products-docs",
                "evidence_line": 2,
                "evidence_source_rev": "1" * 40,
                "evidence_sha256": current[location]["sha256"],
            },
            None,
        )
    updated = ps.refresh(store, candidate)
    assert (
        updated["changes"][0]["citations_to_review"] == 1
        and updated["preview_sha256"] != preview["preview_sha256"]
    )


@pytest.mark.parametrize("damage", ["missing", "short", "same_size", "link"])
@pytest.mark.parametrize("change", ["unchanged", "other_group", "same_page"])
def test_missing_current_original_blocks_preview_and_both_sources(
    store, admin, tmp_path, monkeypatch, damage, change
):
    from kb import recovery

    a = make(tmp_path, monkeypatch)
    apply(store, a)
    worker.run(store, once=True)
    name = path(BASE[0])
    before = rows(store)
    sha = before[name]["sha256"]
    current = ps.blob_path(store, sha)
    source = a / "pages" / name
    extra = {}
    if change != "unchanged":
        other = BASE[1] if change == "other_group" else BASE[0]
        extra[path(other)] = b"# New\nAn updated product.\n"
    b = make(tmp_path, monkeypatch, rev="2", parents=["1"], extra=extra)
    original_preview = ps.refresh(store, b)["preview_sha256"]
    assert original_preview
    current.unlink()
    if damage == "short":
        current.write_bytes(b"?")
    elif damage == "same_size":
        current.write_bytes(b"?" * source.stat().st_size)
    elif damage == "link":
        current.symlink_to(source)

    prior = counts(store)
    report = ps.refresh(store, b)
    assert report["blocked"] == [{"path": name, "reason": "original_needs_repair"}]
    assert report["preview_sha256"] is None
    with pytest.raises(HTTPException) as failure:
        ps.refresh(store, b, expected=original_preview)
    assert failure.value.status_code == 409
    assert counts(store) == prior and rows(store) == before
    assert not recovery.incidents(store)
    with pytest.raises(HTTPException, match="Originals need repair"):
        recovery.verify(store)
    assert ps.refresh(store, b)["blocked"] == [{"path": name, "reason": "unavailable"}]
    recovery.repair_original(store, sha, source)
    assert apply(store, b)["published"] == len(extra)
    recovery.verify(store)


@pytest.mark.parametrize("victim", ["unchanged", "history", "staged"])
def test_storage_failure_during_staging_cannot_advance_snapshots(
    store, admin, tmp_path, monkeypatch, victim
):
    apply(store, make(tmp_path, monkeypatch))
    before, prior = rows(store), counts(store)
    b = make(tmp_path, monkeypatch, rev="2", parents=["1"], extra={path(BASE[1]): b"Changed product"})
    approval = ps.refresh(store, b)["preview_sha256"]
    stage = ps.stage

    def lose_original(*args):
        blob = stage(*args)
        previous = BASE[1] if victim == "history" else BASE[0]
        sha = blob.sha256 if victim == "staged" else before[path(previous)]["sha256"]
        ps.blob_path(store, sha).unlink()
        return blob

    monkeypatch.setattr(ps, "stage", lose_original)
    with pytest.raises(HTTPException, match="Originals changed during publication"):
        ps.refresh(store, b, expected=approval)
    assert counts(store) == prior and rows(store) == before
