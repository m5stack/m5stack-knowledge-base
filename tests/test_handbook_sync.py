"""Replay a synthetic handbook through acquisition, operator approval, publication and retrieval."""

import json
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb import handbook_source, pdf_text, worker
from kb.app import create_app
from kb.center import HANDBOOK
from kb.db import canonical, transaction
from kb.handbook_source import digest
from kb.originals import blob_path, publish, stage
from kb.pdf_review import Review
from ops import handbook_bundle, handbook_sync
from tests.test_handbook_source import Handbook
from tests.test_manual_identity import export
from tests.test_media_sync import current, png

URL = "/api/v1"
IMAGE = "/media/plots/ex.png"
PDF = "/manuals/chips/demo.pdf"


def _put(path, data):
    raw = canonical(data).encode()
    path.write_bytes(raw)
    return digest(raw)


def _stamp(store):
    with store.connect() as db:
        rows = tuple(db.iterdump())
    paths = tuple(
        sorted(
            str(f.relative_to(store.root))
            for n in ("sources", "staging")
            for f in (store.root / n).rglob("*")
        )
    )
    return rows, paths


def _one(store, role):
    (item,) = (r for r in current(store, HANDBOOK) if r["role"] == role)
    return item


def _ref(asset):
    return {key: asset[key] for key in ("doc_id", "asset_id", "revision")}


def _serve(client, headers, **kw):
    return client.post(URL + "/search", headers=headers, json=kw).raise_for_status().json()


def _reader(api, admin, *, files=(HANDBOOK,), text=(HANDBOOK,)):
    grant = {"name": "example", "scopes": ["search"], "search_collections": [HANDBOOK]}
    for scope, name, allowed in (
        ("files.read", "files_collections", files),
        ("text.read", "text_collections", text),
    ):
        if allowed:
            grant["scopes"].append(scope)
            grant[name] = list(allowed)
    response = api.post(URL + "/admin/keys", headers=admin, json=grant).raise_for_status().json()
    return {"Authorization": "Bearer " + response["token"]}


def _set_pdf(site, raw):
    site.files[PDF] = raw
    info = next(m for m in site.chips[0]["manuals"] if m.get("local") == PDF)
    info.update(bytes=len(raw), sha256=digest(raw))


@dataclass
class Candidate:
    source: Path
    folder: Path
    images: Path
    approvals: Path
    acquisition: str
    approval_sha256: str
    image_sha256: str

    def prepare(self, *, previous=None, existing=frozenset(), **options):
        return handbook_bundle.prepare(
            self.source,
            self.folder,
            acquisition=self.acquisition,
            approvals=self.approvals,
            approval_sha256=self.approval_sha256,
            images=self.images,
            image_sha256=self.image_sha256,
            existing=set(existing),
            previous=previous,
            **options,
        )

    def refresh(self, store, *, expect=None, withdraw=False):
        return handbook_sync.refresh(
            store,
            self.folder,
            approvals=self.approvals,
            approval_sha256=self.approval_sha256,
            expected=expect,
            allow_withdrawals=withdraw,
        )

    def apply(self, store, *, withdraw=False):
        plan = self.refresh(store)
        assert not plan["blocked"] and plan["preview_sha256"]
        return self.refresh(store, expect=plan["preview_sha256"], withdraw=withdraw)


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(
        handbook_source,
        "time",
        SimpleNamespace(sleep=lambda _: None, monotonic=handbook_source.time.monotonic),
    )
    source = Handbook()
    source.files[IMAGE] = png()
    _set_pdf(source, export())
    return source


@pytest.fixture
def candidate(tmp_path, site):
    def make(label="first", approve=True):
        root = tmp_path / label
        root.mkdir()
        source = root / "acquisition"
        snapshot = site.acquire(source)
        approvals = root / "manuals.json"
        images = root / "images.json"
        decisions = [
            {"key": m["key"], "sha256": m["sha256"], "action": "new"}
            for m in snapshot["manuals"]
            if approve and m["path"] == PDF
        ]
        image = site.files[IMAGE]
        h = digest(image)
        rules = {
            "decision": "lan_only",
            "images": {
                h: {
                    "sha256": h,
                    "status": "approved",
                    "scope": "lan_only",
                    "bytes": len(image),
                    "size": [1, 1],
                    "truncated": True,
                }
            },
        }
        return Candidate(
            source,
            root / "ready",
            images,
            approvals,
            digest((source / "handbook.json").read_bytes()),
            _put(approvals, decisions),
            _put(images, rules),
        )

    return make


@pytest.fixture
def reviewed(store, admin, site):
    return replace(store, pdf_review=Review({digest(site.files[PDF]): "intranet_only"}))


@pytest.fixture
def notes(site, candidate):
    sha = digest(b"Only the parent advertises this package")
    site.files["/skills/"] = site.files["/skills/"].replace(
        "<article>", f"<article><p>SHA-256 {sha}</p>"
    )
    item = candidate()
    snapshot = json.loads((item.source / "handbook.json").read_bytes())
    parent = next(p for p in snapshot["pages"] if p["path"] == "/skills/")
    review = {
        "format": "handbook-notes-v1",
        "decision": "lan_only",
        "source_key": parent["key"],
        "source_sha256": parent["sha256"],
        "archive_sha256": sha,
        "notes": [
            {
                "slug": "measurement",
                "revision": 1,
                "markdown": "# 专用工具信号校验\n\n## 稳态\n核对静止窗口和参考线。\n",
            }
        ],
    }
    return item, review, item.images.parent / "notes.json"


def test_reviewed_notes_bind_text_and_parent_without_archiving_members(notes, reviewed, admin):
    item, review, path = notes
    pin = _put(path, review)
    made = item.prepare(notes=path, notes_sha256=pin)
    assert made["pages"] == 9 and made["skipped"]["archive"] == 1
    assert not any(p.suffix == ".zip" for p in item.folder.rglob("*"))
    assert item.apply(reviewed)["published"] == 9
    assert worker.run(reviewed, once=True) == {"ready": 8}
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        data = _serve(
            api, reader, collections=[HANDBOOK], q="专用工具信号校验", filters={"role": "reference"}
        )
        hit = data["results"][0]
        c = hit["citation"]
        assert c["handbook"]["status"] == "review" and hit["review_required"]
        page = _serve(api, reader, read=_ref(c))["read"]
        assert "参考线" in page["text"] and review["archive_sha256"] in page["text"]
        assert "仅限内网" in page["text"]
    assert item.apply(reviewed)["published"] == 0


def test_relative_handbook_input_checks_pdf_and_notes_the_same_way(notes, monkeypatch):
    item, review, path = notes
    pin = _put(path, review)
    absolute = item.prepare(notes=path, notes_sha256=pin)
    monkeypatch.chdir(item.source.parent)
    relative = replace(item, source=Path(item.source.name), folder=Path("relative"))
    assert relative.prepare(notes=Path(path.name), notes_sha256=pin) == absolute


@pytest.mark.parametrize(
    "reason",
    [
        "missing_pin",
        "missing_file",
        "wrong_pin",
        "wrong_source",
        "wrong_archive",
        "wrong_page",
        "duplicate_slug",
        "duplicate_text",
        "unexpected_field",
        "unreviewed",
        "url",
        "mask",
        "header",
        "code",
        "image",
    ],
)
def test_notes_refuse_unbound_private_or_active_material(notes, reason):
    item, review, path = notes
    only = review["notes"][0]
    if reason == "wrong_source":
        review["source_sha256"] = "a" * 64
    elif reason == "wrong_archive":
        review["archive_sha256"] = "a" * 64
    elif reason == "wrong_page":
        review["source_key"] = "page-" + "0" * 24
    elif reason == "duplicate_slug":
        review["notes"].append({**only, "markdown": "# 新的说明\n\n另一种测试工具的复核情况。"})
    elif reason == "duplicate_text":
        review["notes"].append({**only, "slug": "copy"})
    elif reason == "unexpected_field":
        only["href"] = "demo.zip"
    elif reason == "unreviewed":
        review["decision"] = "draft"
    elif extra := {
        "url": "https://example.invalid/dl",
        "mask": "owner@example.invalid",
        "header": "# Other",
        "code": "~~~sh",
        "image": "![media](file)",
    }.get(reason):
        only["markdown"] += "\n" + extra
    pin = _put(path, review)
    if reason == "wrong_pin":
        pin = "a" * 64
    with pytest.raises(ValueError):
        item.prepare(
            notes=None if reason == "missing_file" else path,
            notes_sha256=None if reason == "missing_pin" else pin,
        )
    assert not item.folder.exists()


def test_handbook_preview_apply_read_and_repeat(reviewed, admin, site, candidate):
    item = candidate()
    made = item.prepare()
    assert made["pages"] == 8
    assert made["manuals"] == {"new": 1, "pending": 1, "mismatch": 1}
    assert made["skipped"] == {"archive": 1, "workbook": 1, "source_only_tests": 4}
    start = _stamp(reviewed)
    plan = item.refresh(reviewed)
    assert item.refresh(reviewed) == plan
    assert _stamp(reviewed) == start
    assert plan["counts"] == {"added": 8} and plan["target"] == made["target"]
    assert plan["preview_sha256"] and plan["dependency_sha256"]
    result = item.refresh(reviewed, expect=plan["preview_sha256"])
    assert result["published"] == 8 and result["withdrawn"] == 0
    assert worker.run(reviewed, once=True) == {"ready": 7}
    (proof,) = current(reviewed, pdf_text.COLLECTION)
    manual = _one(reviewed, "manual")
    assert manual["media"]["text_sha256"] == proof["sha256"]
    assert proof["parse_status"] == "skipped"
    assert manual["sha256"] == digest(site.files[PDF])
    image = _one(reviewed, "illustration")
    assert image["parse_status"] == "skipped" and image["handbook"]["truncated"]
    assert image["sha256"] == digest(site.files[IMAGE])
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="stale"):
        item.refresh(reviewed, expect=plan["preview_sha256"])
    assert _stamp(reviewed) == stamp
    repeat = item.apply(reviewed)
    assert repeat["published"] == 0 and repeat["unchanged"] == 8 and not repeat["snapshot_changed"]
    assert worker.run(reviewed, once=True) == {}
    assert _stamp(reviewed) == stamp
    chip = _one(reviewed, "chip")
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        page = _serve(api, reader, read={**_ref(manual), "page": 1})["read"]
        assert "Sensor 10A" in page["text"]
        assert page["citation"]["distribution_notice"] == "intranet_only"
        view = _serve(api, reader, read=_ref(chip))["read"]["citation"]["handbook"]
        assert sorted(m["status"] for m in view["manuals"]) == ["mismatch", "new", "pending"]
        (file,) = view["attachments"]
        assert _ref(file) == _ref(manual) and file["distribution_notice"] == "intranet_only"
        assert not file["alias"]
        result = _serve(api, reader, collections=[HANDBOOK], filters={"role": "test"}, criteria={})
        assert result["total"] == 2 and result["retrieval"]["route"] == "local"
        assert {r["citation"]["handbook"]["important"] for r in result["results"]} == {True, False}
        for row in result["results"]:
            c = row["citation"]
            got = _serve(api, reader, read={**_ref(c), "line": c["line_start"] + 1})["read"]
            assert got["text"].startswith("判定标准：")
            assert got["citation"]["handbook"]["test_id"] == c["handbook"]["test_id"]
            assert "obsolete" not in got["text"]


def test_handbook_manual_search_uses_physical_page_and_preserves_source(
    reviewed, admin, site, candidate
):
    _set_pdf(site, export(("First sentence", "Operating envelope")))
    site.chips[0]["manuals"][0]["pages"] = 2
    reviewed = replace(reviewed, pdf_review=Review({digest(site.files[PDF]): "approved"}))
    item = candidate()
    item.prepare()
    item.apply(reviewed)
    assert worker.run(reviewed, once=True) == {"ready": 7}
    manual = _one(reviewed, "manual")
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        for q in ("MUX-9 手册第 2 页", "demo.pdf page 2", "MUX-9 Operating 在哪一页", "Operating"):
            hit = _serve(
                api, reader, collections=[HANDBOOK], q=q, filters={"role": "manual"}, context_chars=320
            )
            assert hit["outcome"] == "found" and hit["total"] == 1
            result = hit["results"][0]
            assert result["citation"]["page"] == result["context"]["citation"]["page"] == 2
            assert _ref(result["citation"]) == _ref(manual)
            assert "Operating envelope" in result["context"]["text"]
        for q in ("MUX-90 手册第 2 页", "MUX-9 手册第 3 页", "MUX-9 手册第 1 页包含 Operating 吗"):
            hit = _serve(api, reader, collections=[HANDBOOK], q=q)
            assert not hit["results"] and hit["outcome"] == "insufficient_evidence"


def test_combined_preview_library_uses_only_pinned_approved_sources(tmp_path, site, candidate):
    from kb import pdf_previews as lib
    from ops import pdf_previews as offline

    base = (tmp_path / "products").resolve()
    source = export(("Public product",))
    product = digest(source)
    doc = offline._render_pdf(base, product, source)
    raw = lib.serialize(
        {"format": lib.FORMAT, "renderer": lib.RENDERER, "documents": {product: doc.model_dump()}}
    )
    manifest = base / "previews.json"
    manifest.write_bytes(raw)
    prior = lib.Library.load(manifest, digest(raw))
    item = candidate()
    target = item.prepare()["target"]
    manual = digest(site.files[PDF])
    policy = Review({product: "approved", manual: "approved"})
    dest = base.parent / "combined"
    with pytest.raises(ValueError, match="snapshot changed"):
        offline.extend_handbook(item.folder, "a" * 64, dest, policy, prior)
    assert not dest.exists()
    result = offline.extend_handbook(item.folder, target, dest, policy, prior)
    assert result["reused"] == 1 and result["pages"] == 2
    combined = lib.Library.load(dest / "previews.json", result["manifest_sha256"])
    assert combined.frame(product, 1) == prior.frame(product, 1)
    assert combined.frame(manual, 1)[1].startswith(b"RIFF")
    limited = Review({product: "approved", manual: "intranet_only"})
    report = offline.extend_handbook(item.folder, target, base.parent / "limited", limited, prior)
    assert report["documents"] == 1 and report["omitted"] == {"not_approved": 1}
    assert digest(manifest.read_bytes()) == digest(raw)


def _external(store, raw, *, collection="datasheets", role="component", revision=0):
    meta = {
        "path": "device/catalog.pdf",
        "kind": "datasheet",
        "role": role,
        "source": "catalog",
        "source_rev": str(revision + 1),
        "title": "External manual",
    }
    if collection == "schematics":
        meta["kind"] = "schematic_pdf"
    blob = stage(store, meta["path"], raw)
    with store.connect() as db, transaction(db):
        return publish(db, collection, "device-reference", meta, blob, expected=revision)


def _inventory(store):
    with store.connect() as db:
        return handbook_sync.inventory(store, db)


def _chip_details(api, reader, chip):
    return _serve(api, reader, read=_ref(chip))["read"]["citation"]["handbook"]


def test_external_manual_reuse_does_not_widen_file_or_text_access(reviewed, admin, candidate, site):
    raw = site.files[PDF]
    external = _external(reviewed, raw)
    existing = _inventory(reviewed)
    assert existing == {digest(raw)}
    item = candidate(approve=False)
    built = item.prepare(existing=existing)
    assert built["manuals"] == {"reference": 1, "pending": 1, "mismatch": 1}
    assert not (item.folder / "objects" / digest(raw)).exists()
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    assert not any(r["role"] == "manual" for r in current(reviewed, HANDBOOK))
    assert not current(reviewed, pdf_text.COLLECTION)
    chip = _one(reviewed, "chip")
    path = URL + "/files/" + external["asset_id"]
    with TestClient(create_app(reviewed)) as api:
        local = _reader(api, admin)
        own = _reader(api, admin, files=("datasheets",))
        hidden = _chip_details(api, local, chip)
        assert "attachments" not in hidden and "review" in {m["status"] for m in hidden["manuals"]}
        assert all(v not in canonical(hidden) for v in (external["asset_id"], digest(raw)))
        assert api.get(path, headers=local).status_code in (403, 404)
        (target,) = _chip_details(api, own, chip)["attachments"]
        assert _ref(target) == _ref(external) and target["sha256"] == digest(raw)
        assert target["distribution_notice"] == "intranet_only" and not target["alias"]
        detail = api.get(path, headers=own).raise_for_status().json()
        assert api.get(detail["links"]["original"], headers=own).content == raw
        assert api.post(URL + "/search", headers=own, json={"read": _ref(target)}).status_code == 404
        assert api.get(detail["links"]["original"], headers=local).status_code in (403, 404)


def test_reusable_inventory_must_be_resolvable_by_a_reader_of_the_original(
    reviewed, admin, candidate, site
):
    raw = site.files[PDF]
    external = _external(reviewed, raw, collection="schematics", role="mainboard")
    existing = _inventory(reviewed)
    item = candidate(approve=False)
    if digest(raw) not in existing:
        with pytest.raises(ValueError, match="manual_needs_review"):
            item.prepare(existing=existing)
        return
    assert item.prepare(existing=existing)["manuals"]["reference"] == 1
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    chip = _one(reviewed, "chip")
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin, files=("schematics",))
        view = _chip_details(api, reader, chip)
        assert [t["asset_id"] for t in view.get("attachments", [])] == [external["asset_id"]]


def test_external_revision_change_invalidates_a_reviewed_preview(reviewed, site, candidate):
    raw = site.files[PDF]
    _external(reviewed, raw)
    item = candidate(approve=False)
    item.prepare(existing=_inventory(reviewed))
    before = item.refresh(reviewed)
    _external(reviewed, raw, revision=1)
    after = item.refresh(reviewed)
    assert before["changes"] == after["changes"]
    assert before["dependency_sha256"] != after["dependency_sha256"]
    with pytest.raises(HTTPException, match="stale"):
        item.refresh(reviewed, expect=before["preview_sha256"])
    assert not current(reviewed, HANDBOOK)
    assert item.apply(reviewed)["published"] == 7


def test_newly_available_product_original_requires_rebuilding_the_pending_import(
    reviewed, site, candidate
):
    item = candidate()
    item.prepare()
    before = item.refresh(reviewed)
    _external(reviewed, site.files[PDF])
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="Rebuild|Duplicate"):
        item.refresh(reviewed, expect=before["preview_sha256"])
    assert _stamp(reviewed) == stamp
    rebuilt = candidate("rebuilt")
    assert rebuilt.prepare(existing=_inventory(reviewed))["manuals"]["reference"] == 1
    rebuilt.apply(reviewed)
    assert not any(r["role"] == "manual" for r in current(reviewed, HANDBOOK))


def test_later_product_manual_requires_an_explicit_handoff(reviewed, admin, site, candidate):
    item = candidate()
    current_edition = item.prepare()
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    raw = site.files[PDF]
    original = _one(reviewed, "manual")
    old_blob = blob_path(reviewed, digest(raw)).stat()
    with pytest.raises(HTTPException, match="handbook PDF ownership"):
        _external(reviewed, raw)
    transfer = candidate("transfer")
    (decision,) = json.loads(transfer.approvals.read_bytes())
    transfer.approval_sha256 = _put(transfer.approvals, [dict(decision, action="handoff")])
    staged = transfer.prepare(previous=current_edition["target"])
    assert staged["manuals"] == {"pending": 2, "mismatch": 1}
    with pytest.raises(HTTPException, match="withdrawals"):
        transfer.apply(reviewed)
    assert _one(reviewed, "manual") == original
    assert transfer.apply(reviewed, withdraw=True)["withdrawn"] == 1
    worker.run(reviewed, once=True)
    replacement = candidate("replacement")
    replacement.approvals = transfer.approvals
    replacement.approval_sha256 = transfer.approval_sha256
    external = _external(reviewed, raw)
    assert blob_path(reviewed, digest(raw)).stat().st_ino == old_blob.st_ino
    attached = replacement.prepare(previous=staged["target"], existing=_inventory(reviewed))
    assert attached["manuals"]["reference"] == 1
    assert replacement.apply(reviewed)["published"] == 1
    assert replacement.apply(reviewed)["published"] == 0
    worker.run(reviewed, once=True)
    assert not any(r["role"] == "manual" for r in current(reviewed, HANDBOOK))
    with TestClient(create_app(reviewed)) as api:
        chip = _one(reviewed, "chip")
        local = _reader(api, admin)
        assert "attachments" not in _chip_details(api, local, chip)
        reader = _reader(api, admin, files=("datasheets", HANDBOOK))
        (target,) = _chip_details(api, reader, chip)["attachments"]
        assert _ref(target) == _ref(external) and target["sha256"] == original["sha256"]


def test_media_preview_blocks_later_product_reference_to_a_handbook_original(
    reviewed, site, candidate, tmp_path, monkeypatch
):
    from pypdf.constants import UserAccessPermissions

    from tests import test_media_sync as media

    raw = export(media.PAGES, permissions=UserAccessPermissions.PRINT)
    _set_pdf(site, raw)
    site.chips[0]["manuals"][0]["pages"] = 2
    store = replace(reviewed, pdf_review=Review({digest(raw): "approved"}))
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP)
    media.sync_products(store, folder)
    media.pack(folder, {"Chip7.PDF": raw}, locked={"Chip7.PDF"})
    before = media.media_sync.refresh(store, folder)
    assert before["preview_sha256"] and not before["blocked"]
    item = candidate()
    item.prepare()
    item.apply(store)
    after = media.media_sync.refresh(store, folder)
    assert not after["preview_sha256"]
    assert [r["reason"] for r in after["blocked"]] == ["handbook_original"]
    with pytest.raises(HTTPException, match="current media preview"):
        media.media_sync.refresh(store, folder, expected=before["preview_sha256"])
    assert _one(store, "manual")["sha256"] == digest(raw)


def test_duplicate_file_labels_share_one_original_and_one_download(reviewed, admin, site, candidate):
    chip = site.chips[0]
    duplicate = dict(
        chip["manuals"][0], name="Also listed", filename="second.pdf", local="/manuals/chips/second.pdf"
    )
    chip["manuals"].append(duplicate)
    site.files[duplicate["local"]] = site.files[PDF]
    item = candidate()
    assert item.prepare()["manuals"] == {"new": 1, "reference": 1, "mismatch": 1, "pending": 1}
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    manual = _one(reviewed, "manual")
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        view = _chip_details(api, reader, _one(reviewed, "chip"))
        assert len(view["manuals"]) == 4
        assert [a["asset_id"] for a in view["attachments"]] == [manual["asset_id"]]


def test_private_label_cannot_reappear_as_a_manual_alias(reviewed, site, candidate):
    address = "contact@sample.invalid"
    site.chips[0]["model"] = address
    item = candidate()
    assert item.prepare()["redacted"] >= 1
    assert address not in (item.folder / "bundle.json").read_text()
    item.apply(reviewed)
    assert address not in canonical(current(reviewed, HANDBOOK))


def test_approved_replacement_revises_the_manual_and_its_parent_only(reviewed, admin, candidate, site):
    first = candidate()
    v1 = first.prepare()
    first.apply(reviewed)
    assert worker.run(reviewed, once=True) == {"ready": 7}
    before = {r["path"]: r for r in current(reviewed, HANDBOOK)}
    old = _one(reviewed, "manual")
    newer = export(["Sensor 10A version 1.1"])
    _set_pdf(site, newer)
    second = candidate("replacement")
    v2 = second.prepare(previous=v1["target"])
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="Approve"):
        second.refresh(reviewed)
    assert _stamp(reviewed) == stamp
    allowed = replace(
        reviewed, pdf_review=Review({**reviewed.pdf_review.decisions, digest(newer): "approved"})
    )
    assert second.refresh(allowed)["counts"] == {"metadata": 1, "content": 1}
    assert second.apply(allowed)["published"] == 2
    assert worker.run(allowed, once=True) == {"ready": 2}
    after = {r["path"]: r for r in current(allowed, HANDBOOK)}
    assert set(before) == set(after)
    for path, initial in before.items():
        row = after[path]
        if row["role"] in ("chip", "manual"):
            assert row["doc_id"] == initial["doc_id"] and row["revision"] == 2
            assert row["asset_id"] != initial["asset_id"] and row["source_rev"] == v2["target"]
        else:
            assert row == initial
    assert len(current(allowed, pdf_text.COLLECTION)) == 2
    assert second.apply(allowed)["published"] == 0
    assert worker.run(allowed, once=True) == {}
    manual = _one(allowed, "manual")
    assert manual["sha256"] == digest(newer)
    assert first.refresh(allowed)["blocked"]
    with TestClient(create_app(allowed)) as api:
        reader = _reader(api, admin)
        (attached,) = _chip_details(api, reader, _one(allowed, "chip"))["attachments"]
        assert _ref(attached) == _ref(manual)
        for ref, version in ((old, "1.0"), (manual, "1.1")):
            assert version in _serve(api, reader, read={**_ref(ref), "page": 1})["read"]["text"]


def test_explicit_upstream_withdrawal_retires_manual_and_detaches_parent(
    reviewed, admin, site, candidate
):
    first = candidate()
    v1 = first.prepare()
    first.apply(reviewed)
    worker.run(reviewed, once=True)
    before = _one(reviewed, "manual")
    site.chips[0]["manuals"].pop(0)
    second = candidate("removed")
    assert second.prepare(previous=v1["target"])["pages"] == 7
    plan = second.refresh(reviewed)
    assert plan["counts"]["withdrawn"] == 1 and plan["preview_sha256"]
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="withdrawals"):
        second.refresh(reviewed, expect=plan["preview_sha256"])
    assert _stamp(reviewed) == stamp
    applied = second.refresh(reviewed, expect=plan["preview_sha256"], withdraw=True)
    assert applied["withdrawn"] == 1 and applied["published"] == 1
    worker.run(reviewed, once=True)
    assert not any(r["role"] == "manual" for r in current(reviewed, HANDBOOK))
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        info = _chip_details(api, reader, _one(reviewed, "chip"))
        assert "attachments" not in info
        assert sorted(m["status"] for m in info["manuals"]) == ["mismatch", "pending"]
        assert api.get(URL + "/files/" + before["asset_id"], headers=reader).status_code == 404
        assert api.post(URL + "/search", headers=reader, json={"read": _ref(before)}).status_code == 404


def test_admin_hold_blocks_restore_by_import(reviewed, admin, candidate):
    first = candidate()
    first.prepare()
    first.apply(reviewed)
    worker.run(reviewed, once=True)
    doc = _one(reviewed, "manual")
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        res = api.delete(URL + "/admin/docs/" + doc["doc_id"], headers={**admin, "If-Match": '"1"'})
        assert res.status_code == 200
        assert "attachments" not in _chip_details(api, reader, _one(reviewed, "chip"))
    plan = first.refresh(reviewed)
    assert not plan["preview_sha256"]
    assert {"reason": "withdrawn_by_admin", "path": doc["path"]} in plan["blocked"]
    with pytest.raises(HTTPException, match="stale"):
        first.refresh(reviewed, expect="0" * 64, withdraw=True)


@pytest.mark.parametrize("visibility", [None, {}, "source_only"])
def test_held_pdf_privileges_do_not_survive_a_policy_change(
    reviewed, admin, site, candidate, visibility
):
    item = candidate()
    item.prepare()
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    manual = _one(reviewed, "manual")
    chip = _one(reviewed, "chip")
    policy = Review({digest(site.files[PDF]): visibility} if visibility else visibility)
    hidden = replace(reviewed, pdf_review=policy)
    with pytest.raises(HTTPException, match="Approve"):
        item.refresh(hidden)
    with TestClient(create_app(hidden)) as api:
        reader = _reader(api, admin)
        assert "attachments" not in _chip_details(api, reader, chip)
        denied = api.post(URL + "/search", headers=reader, json={"read": {**_ref(manual), "page": 1}})
        assert denied.status_code in (403, 404, 409)
        file = api.get(URL + "/files/" + manual["asset_id"], headers=reader).raise_for_status().json()
        assert file["availability"] == "reference_only" and "links" not in file
        result = _serve(
            api,
            reader,
            mode="search",
            q="Sensor 10A",
            collections=[HANDBOOK],
            filters={"role": "manual"},
            retrieval="local",
        )
        assert not result["results"]


def test_sanitized_text_and_test_coordinates_survive_publication(reviewed, admin, site, candidate):
    address = "private.test@sample.invalid"
    site.doc["html"] += "<p>" + address + "</p>"
    site.group["product_status"] = "review"
    step = site.feature["tests"][1]
    step.update(criterion="Keep 5 V ± 0.1 V. " + address, seq=8)
    item = candidate()
    assert item.prepare()["redacted"] >= 2
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    test = _one(reviewed, "test")
    doc = _one(reviewed, "procedure")
    for asset in (test, doc):
        assert asset["original_sha256"] != asset["sha256"]
        assert address.encode() not in blob_path(reviewed, asset["sha256"]).read_bytes()
        assert not blob_path(reviewed, asset["original_sha256"]).exists()
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        result = _serve(
            api, reader, collections=[HANDBOOK], criteria={"status": "review", "important": False}
        )
        (match,) = result["results"]
        hit = match["citation"]
        assert (hit["handbook"]["seq"], hit["handbook"]["status"]) == (8, "review")
        assert hit["review_required"] and hit["redacted"] and "source_url" not in hit
        assert _ref(hit) == _ref(test)
        text = _serve(api, reader, read={**_ref(hit), "line": hit["line_start"] + 1})["read"]["text"]
        assert text.startswith("判定标准：Keep 5 V ± 0.1 V.") and "[REDACTED]" in text
        assert address not in text and address not in canonical(result)
        info = api.get(URL + "/files/" + doc["asset_id"], headers=reader).raise_for_status().json()
        assert info["redacted"] and "source_url" not in info
        assert not any(k in canonical(info) for k in (address, doc["original_sha256"], "bindings"))
        (image,) = info["handbook"]["attachments"]
        assert image["truncated"] and image["role"] == "illustration"
        limited = _reader(api, admin, files=())
        restricted = _serve(api, limited, read=_ref(doc))["read"]
        assert "attachments" not in restricted["citation"]["handbook"]
        assert image["sha256"] not in canonical(restricted)
        no_text = _reader(api, admin, text=())
        assert api.post(URL + "/search", headers=no_text, json={"read": _ref(doc)}).status_code == 403


def test_copy_restricted_pdf_is_archived_without_extraction(reviewed, admin, site, candidate):
    from pypdf.constants import UserAccessPermissions

    raw = export(permissions=UserAccessPermissions.PRINT)
    _set_pdf(site, raw)
    store = replace(reviewed, pdf_review=Review({digest(raw): "approved"}))
    item = candidate()
    item.prepare()
    item.apply(store)
    assert worker.run(store, once=True) == {"ready": 6}
    row = _one(store, "manual")
    assert row["media"]["method"] == "restricted" and row["parse_status"] == "skipped"
    assert not current(store, pdf_text.COLLECTION)
    with TestClient(create_app(store)) as api:
        reader = _reader(api, admin)
        info = api.get(URL + "/files/" + row["asset_id"], headers=reader).raise_for_status().json()
        assert api.get(info["links"]["original"], headers=reader).content == raw
        assert api.post(URL + "/search", headers=reader, json={"read": _ref(row)}).status_code == 409


def test_exact_previous_edition_can_return_without_reopening_a_retired_id(reviewed, site, candidate):
    initial = candidate()
    v1 = initial.prepare()
    initial.apply(reviewed)
    worker.run(reviewed, once=True)
    old = _one(reviewed, "manual")
    first = site.chips[0]["manuals"].pop(0)
    missing = candidate("without-original")
    v2 = missing.prepare(previous=v1["target"])
    missing.apply(reviewed, withdraw=True)
    worker.run(reviewed, once=True)
    site.chips[0]["manuals"].insert(0, first)
    restored = candidate("restored")
    third = restored.prepare(previous=v2["target"])
    assert third["target"] == v1["target"]
    assert restored.apply(reviewed)["published"] == 2
    worker.run(reviewed, once=True)
    new = _one(reviewed, "manual")
    assert new["doc_id"] != old["doc_id"] and new["sha256"] == old["sha256"]
    assert restored.apply(reviewed)["published"] == 0


@pytest.mark.parametrize("pin", ["approval_sha256", "acquisition", "image_sha256"])
def test_nonmatching_independent_pins_leave_no_ready_folder(candidate, pin):
    item = candidate()
    setattr(item, pin, "a" * 64)
    with pytest.raises(ValueError):
        item.prepare()
    assert not item.folder.exists()


@pytest.mark.parametrize("kind", ["manual", "image", "source"])
def test_unapproved_input_rejected_before_any_writes(reviewed, candidate, site, kind):
    item = candidate(approve=kind != "manual")
    if kind == "image":
        data = json.loads(item.images.read_bytes())
        data["images"][digest(site.files[IMAGE])]["status"] = "pending"
        item.image_sha256 = _put(item.images, data)
    if kind == "source":
        path = item.source / "blobs" / digest(site.files[PDF])
        path.write_bytes(b"changed")
    stamp = _stamp(reviewed)
    with pytest.raises(ValueError):
        item.prepare()
    assert not item.folder.exists()
    assert not list(item.folder.parent.glob(".handbook-ready-*"))
    assert _stamp(reviewed) == stamp


@pytest.mark.parametrize(
    "part", ["image", "manual", "extraction", "approval", "image_review", "page", "link"]
)
def test_changed_input_between_preview_and_apply_never_publishes(reviewed, candidate, part):
    item = candidate()
    item.prepare()
    pin = item.refresh(reviewed)["preview_sha256"]
    before = _stamp(reviewed)
    pages = handbook_bundle.load_bundle(item.folder).pages
    manual = next(p for p in pages if p.role == "manual")
    paths = {
        "image": item.folder / "objects" / next(p.sha256 for p in pages if p.role == "illustration"),
        "manual": item.folder / "objects" / manual.sha256,
        "extraction": item.folder / "objects" / manual.media.text_sha256,
        "approval": item.approvals,
        "image_review": item.folder / "images.json",
        "page": item.folder / "objects" / next(p.sha256 for p in pages if p.role == "test"),
    }
    if part == "link":
        original = paths["page"]
        external = item.source / "retained"
        original.rename(external)
        original.symlink_to(external)
    else:
        path = paths[part]
        raw = path.read_bytes()
        path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    with pytest.raises(ValueError):
        item.refresh(reviewed, expect=pin)
    assert _stamp(reviewed) == before


def test_post_preview_approval_change_even_under_a_new_operator_digest_is_blocked(reviewed, candidate):
    item = candidate()
    item.prepare()
    plan = item.refresh(reviewed)
    pin = plan["preview_sha256"]
    stamp = _stamp(reviewed)
    item.approval_sha256 = _put(item.approvals, [])
    with pytest.raises(HTTPException, match="receipt"):
        item.refresh(reviewed, expect=pin)
    assert _stamp(reviewed) == stamp


def test_staging_rechecks_the_external_dependency_under_the_write_lock(
    reviewed, candidate, site, monkeypatch
):
    raw = site.files[PDF]
    _external(reviewed, raw)
    item = candidate(approve=False)
    item.prepare(existing=_inventory(reviewed))
    preview = item.refresh(reviewed)
    real = handbook_sync.center_sync.stage
    changed = False

    def staged(*args, **kwargs):
        nonlocal changed
        blob = real(*args, **kwargs)
        if not changed:
            changed = True
            _external(reviewed, raw, revision=1)
        return blob

    monkeypatch.setattr(handbook_sync.center_sync, "stage", staged)
    with pytest.raises(HTTPException, match="dependency changed"):
        item.refresh(reviewed, expect=preview["preview_sha256"])
    assert changed and not current(reviewed, HANDBOOK)
    assert not current(reviewed, pdf_text.COLLECTION)


def test_document_failure_rolls_back_proof_snapshot_and_jobs_together(reviewed, candidate, monkeypatch):
    item = candidate()
    item.prepare()
    preview = item.refresh(reviewed)
    before = _stamp(reviewed)[0]
    actual = handbook_sync.center_sync.publish
    written = []

    def write(db, *args, **kwargs):
        out = actual(db, *args, **kwargs)
        written.append(out["asset_id"])
        if len(written) == 2:
            assert (
                db.execute(
                    "SELECT count(*) FROM documents WHERE collection=?", (pdf_text.COLLECTION,)
                ).fetchone()[0]
                == 1
            )
            raise HTTPException(409, "simulated publication failure")
        return out

    with monkeypatch.context() as patch:
        patch.setattr(handbook_sync.center_sync, "publish", write)
        with pytest.raises(HTTPException, match="simulated"):
            item.refresh(reviewed, expect=preview["preview_sha256"])
    assert len(written) == 2 and _stamp(reviewed)[0] == before
    assert not list((reviewed.root / "staging").iterdir())
    assert item.refresh(reviewed) == preview
    assert item.apply(reviewed)["published"] == 8
    assert worker.run(reviewed, once=True) == {"ready": 7}


def test_corrupt_extraction_proof_blocks_replay_even_when_all_pages_are_unchanged(reviewed, candidate):
    item = candidate()
    item.prepare()
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    (proof,) = current(reviewed, pdf_text.COLLECTION)
    path = blob_path(reviewed, proof["sha256"])
    path.chmod(0o600)
    path.write_bytes(b"x" * proof["size_bytes"])
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="extraction proof"):
        item.refresh(reviewed)
    assert _stamp(reviewed) == stamp


def test_separately_reviewed_reexport_resolves_to_the_authorized_original(
    reviewed, site, admin, candidate, tmp_path
):
    from tests.test_manual_identity import inspect

    old = export(producer="alternate")
    target_sha = digest(old)
    source_sha = digest(site.files[PDF])
    assert source_sha != target_sha
    external = _external(reviewed, old)
    allowed = replace(reviewed, pdf_review=Review({target_sha: "intranet_only"}))
    item = candidate()
    (decision,) = json.loads(item.approvals.read_bytes())
    decision.update(
        action="reference",
        target_sha256=target_sha,
        evidence={
            "new": inspect(tmp_path / "new.pdf", site.files[PDF]),
            "old": inspect(tmp_path / "old.pdf", old),
        },
    )
    item.approval_sha256 = _put(item.approvals, [decision])
    assert item.prepare(existing=_inventory(allowed))["manuals"]["reference"] == 1
    item.apply(allowed)
    worker.run(allowed, once=True)
    assert not blob_path(allowed, source_sha).exists()
    assert not current(allowed, pdf_text.COLLECTION)
    with pytest.raises(HTTPException, match="handbook PDF ownership"):
        _external(allowed, site.files[PDF], revision=1)
    external = _external(allowed, old, revision=1)
    chip = _one(allowed, "chip")
    with TestClient(create_app(allowed)) as api:
        reader = _reader(api, admin, files=("datasheets", HANDBOOK))
        view = _chip_details(api, reader, chip)
        (target,) = view["attachments"]
        assert _ref(target) == _ref(external)
        assert target["alias"] and target["sha256"] == target_sha
        assert target["distribution_notice"] == "intranet_only"
        assert source_sha not in canonical(view)
        assert external["revision"] == 2
        stale = api.delete(
            URL + "/admin/docs/" + external["doc_id"], headers={**admin, "If-Match": '"1"'}
        )
        assert stale.status_code == 409
        api.delete(
            URL + "/admin/docs/" + external["doc_id"], headers={**admin, "If-Match": '"2"'}
        ).raise_for_status()
        assert "attachments" not in _chip_details(api, reader, chip)
    assert not _inventory(allowed)
    with pytest.raises(HTTPException, match="review"):
        item.refresh(allowed)


def test_unknown_manual_version_cannot_reuse_the_previous_file_decision(reviewed, candidate, site):
    first = candidate()
    old = first.prepare()
    first.apply(reviewed)
    before = _stamp(reviewed)
    _set_pdf(site, export(["Sensor 10A version 2.0"]))
    update = candidate("newer")
    update.approvals = first.approvals
    update.approval_sha256 = first.approval_sha256
    with pytest.raises(ValueError, match="manual_needs_review"):
        update.prepare(previous=old["target"])
    assert _stamp(reviewed) == before and not update.folder.exists()


def test_fully_verified_external_original_disappears_before_apply(reviewed, candidate, site):
    raw = site.files[PDF]
    _external(reviewed, raw)
    item = candidate(approve=False)
    item.prepare(existing=_inventory(reviewed))
    plan = item.refresh(reviewed)
    path = blob_path(reviewed, digest(raw))
    path.chmod(0o600)
    path.write_bytes(raw[:10] + b"\0" * (len(raw) - 10))
    stamp = _stamp(reviewed)
    with pytest.raises(HTTPException, match="unavailable|review|Rebuild"):
        item.refresh(reviewed, expect=plan["preview_sha256"])
    assert _stamp(reviewed) == stamp


def test_identical_digest_in_two_chip_entries_publishes_one_pdf_and_one_text(
    reviewed, candidate, site, admin
):
    chip = site.chips[0]
    additional = dict(chip["manuals"][0], filename="sibling.pdf", local="/manuals/chips/sibling.pdf")
    site.chips.append(dict(chip, id="driver", model="DRV-2", sourceRow=5, manuals=[additional]))
    site.files[additional["local"]] = site.files[PDF]
    item = candidate()
    assert item.prepare()["manuals"] == {"new": 1, "reference": 1, "pending": 1, "mismatch": 1}
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    manual = _one(reviewed, "manual")
    assert len(current(reviewed, pdf_text.COLLECTION)) == 1
    chips = [r for r in current(reviewed, HANDBOOK) if r["role"] == "chip"]
    assert len(chips) == 2
    with TestClient(create_app(reviewed)) as api:
        reader = _reader(api, admin)
        for chip in chips:
            (target,) = _chip_details(api, reader, chip)["attachments"]
            assert _ref(target) == _ref(manual) and not target["alias"]


def test_document_only_change_isolated_from_manual_and_private_extraction(reviewed, candidate, site):
    first = candidate()
    v1 = first.prepare()
    first.apply(reviewed)
    worker.run(reviewed, once=True)
    before = (_one(reviewed, "manual"), current(reviewed, pdf_text.COLLECTION), _one(reviewed, "chip"))
    site.feature["tests"][0].update(criterion="After calibration: 2 V", revision=3)
    update = candidate("adjusted")
    update.prepare(previous=v1["target"])
    assert update.refresh(reviewed)["counts"] == {"content": 1}
    assert update.apply(reviewed)["published"] == 1
    assert worker.run(reviewed, once=True) == {"ready": 1}
    assert (
        _one(reviewed, "manual"),
        current(reviewed, pdf_text.COLLECTION),
        _one(reviewed, "chip"),
    ) == before
    assert _one(reviewed, "test")["handbook"]["tests"][0]["revision"] == 3


def test_operator_commands_with_separate_pins_and_no_private_error_text(
    reviewed, candidate, tmp_path, capsys, monkeypatch
):
    item = candidate()
    rule = tmp_path / "rules.json"
    _put(rule, reviewed.pdf_review.decisions)
    monkeypatch.setenv("KB_HOME", str(reviewed.root))
    monkeypatch.setenv("KB_PDF_REVIEW_FILE", str(rule))
    common = ["--approvals", str(item.approvals), "--approval-sha256", item.approval_sha256]
    handbook_sync.main(["inventory"])
    inventory = tmp_path / "inventory.json"
    _put(inventory, json.loads(capsys.readouterr().out))
    handbook_sync.main(
        [
            "prepare",
            str(item.source),
            str(item.folder),
            *common,
            "--acquisition",
            item.acquisition,
            "--images",
            str(item.images),
            "--image-sha256",
            item.image_sha256,
            "--inventory",
            str(inventory),
        ]
    )
    made = json.loads(capsys.readouterr().out)
    before = _stamp(reviewed)
    handbook_sync.main(["preview", str(item.folder), *common])
    report = json.loads(capsys.readouterr().out)
    assert report["target"] == made["target"] and _stamp(reviewed) == before
    command = ["apply", str(item.folder), *common, "--expect"]
    with pytest.raises(SystemExit) as exc:
        handbook_sync.main([*command, "f" * 64])
    captured = capsys.readouterr()
    assert exc.value.code == 1 and not captured.out
    assert json.loads(captured.err) == {"error": "HTTPException", "stage": "apply"}
    assert _stamp(reviewed) == before
    handbook_sync.main([*command, report["preview_sha256"]])
    assert json.loads(capsys.readouterr().out)["published"] == 8


@pytest.mark.parametrize("late", [False, True])
def test_existing_pdf_of_an_incompatible_role_must_not_create_a_duplicate_owner(
    reviewed, site, candidate, late
):
    raw = site.files[PDF]
    if not late:
        _external(reviewed, raw, collection="schematics", role="mainboard")
    item = candidate()
    item.prepare(existing=_inventory(reviewed))
    if late:
        pin = item.refresh(reviewed)["preview_sha256"]
        _external(reviewed, raw, collection="schematics", role="mainboard")
    else:
        pin = None
    before = _stamp(reviewed)
    with pytest.raises(HTTPException) as error:
        item.refresh(reviewed, expect=pin) if late else item.apply(reviewed)
    assert error.value.status_code == 409 and _stamp(reviewed) == before
    assert not current(reviewed, HANDBOOK)
