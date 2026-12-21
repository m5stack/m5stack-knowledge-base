"""A reviewed attachment bundle must agree with both the live product pages and its bytes."""

import io
import struct
import zlib

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from pypdf.constants import UserAccessPermissions

from kb import pdf_text, worker
from kb.db import transaction
from kb.originals import ASSET, as_asset, blob_path, publish, stage
from ops import media_policy, media_sync, product_media, product_media_protocol
from ops.media_bundle import IMAGES, PDFS, PRODUCTS, PROTOCOLS
from ops.product_media import sha
from tests import test_product_sync as products

URL = "/api/v1"
PHOTO = "# Point\n<PictureViewer>\n![Face](board.jpg)\n</PictureViewer>\nBoard diagram.\n"
CHIP = "## 数据手册\n[Chip7](Chip7.PDF)\n"
EMBED = '<MarkdownPreview src="/zh_CN/protocol/T1/UART"/>\n'
PROTOCOL = b"# UART protocol\n[Registers](commands.pdf)\n"
PAGES = ["Cover", "Pin 7: ready"]


def png(pixel=1):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">2I5B", 1, 1, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes([0, pixel])))
        + chunk(b"IEND", b"")
    )


def pdf(name, *, restricted=False):
    writer = PdfWriter()
    writer.add_metadata({"/Title": name})
    for _ in PAGES:
        writer.add_blank_page(20, 20)
    if restricted:
        writer.encrypt("", owner_password="fixture", permissions_flag=UserAccessPermissions.PRINT)
    dest = io.BytesIO()
    writer.write(dest)
    return dest.getvalue()


def bundle(tmp_path, monkeypatch, first, second="# Tool\nTest unit.\n", *, sku="T1", rev="1"):
    """Freeze two synthetic Git products under the real product and protocol contracts."""
    folder = tmp_path / ("bundle-" + rev)
    rows = [products.item(sku=sku), products.BASE[1]]
    content = {products.path(r): text.encode() for r, text in zip(rows, (first, second), strict=True)}
    pages = products.make(
        folder, monkeypatch, rows, rev=rev, parents=[] if rev == "1" else ["1"], extra=content
    )
    pages.rename(folder / "products")
    if EMBED in first + second:
        with monkeypatch.context() as patch:
            patch.setattr(product_media_protocol, "read_git", lambda *args: PROTOCOL)
            product_media_protocol.prepare(folder / "products", tmp_path, folder / "protocols")
    return folder


def sync_products(store, folder):
    result = products.apply(store, folder / "products")
    assert worker.run(store, once=True) == {"ready": result["published"]}


def object_path(folder, h, *, text=False, part="media"):
    base = folder / ("text" if text else part) / "objects" / h[:2]
    return base / (h + ".json.gz" if text else h)


def seal(folder, manifest, receipts, part="media"):
    root = folder / part
    root.mkdir(exist_ok=True)
    h = product_media.dump(root, "manifest.json", manifest)
    if receipts:
        report = {"manifest_sha256": h, "results": list(receipts.values())}
        (folder / "text").mkdir(exist_ok=True)
        product_media.dump(folder / "text", h + ".json", report)


def pack(folder, files, *, part="media", locked=()):
    """Only download and extraction receipts are synthetic. Use real inventory, objects and codecs."""
    source = folder / "products"
    manifest = (
        product_media.inventory(source)
        if part == "media"
        else product_media.inventory(folder / "protocols", source)
    )
    receipts = {}
    for row in manifest["entries"]:
        if row["status"] == "blocked":
            continue
        name = row["filename"]
        if name not in files:
            row.update(status="unavailable", reason="missing")
            continue
        raw = files[name]
        h = sha(raw)
        path = object_path(folder, h, part=part)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        row.update(status="ok", sha256=h, size_bytes=len(raw))
        if row["kind"] == "image":
            row.update(mime="image/png", width=1, height=1)
            continue
        flags = {"pages": len(PAGES), "encrypted": name in locked, "copyable": name not in locked}
        row.update(mime="application/pdf", **flags)
        receipt = receipts[h] = {"sha256": h, **flags}
        if name in locked:
            receipt.update(method="restricted")
            continue
        data, info = pdf_text.encode(h, PAGES, [2])
        path = object_path(folder, h, text=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        receipt.update(**info, text_sha256=sha(data), size_bytes=len(data))
    seal(folder, manifest, receipts, part)
    return manifest, receipts


def apply(store, folder):
    preview = media_sync.refresh(store, folder)
    assert not preview["blocked"] and preview["preview_sha256"]
    result = media_sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert result == {**preview, "published": result["published"]}
    return result


def current(store, collection):
    with store.connect() as db:
        rows = db.execute(
            ASSET + " AND d.collection=? AND a.revision=d.current_revision ORDER BY d.path",
            (collection,),
        )
        return [as_asset(row) for row in rows]


def test_image_preview_publish_repeat_and_joint_sku(store, client, key, tmp_path, monkeypatch):
    text = PHOTO + "## 引脚图\n![Pins](T2-pin.jpg)\n![Unknown](missing.png)\n![SVG](unsafe.svg)"
    folder = bundle(tmp_path, monkeypatch, text, sku="T1/T2")
    raw = png()
    pack(folder, {"board.jpg": raw, "T2-pin.jpg": raw})
    with pytest.raises(HTTPException, match="Synchronize the product snapshot first"):
        media_sync.refresh(store, folder)
    sync_products(store, folder)
    initial = products.counts(store)
    preview = media_sync.refresh(store, folder)
    assert products.counts(store) == initial and not blob_path(store, sha(raw)).exists()
    assert preview["summary"]["links"] == 4
    assert preview["summary"]["excluded"] == {"missing": 1, "unsupported_format": 1}
    assert preview["summary"]["distinct_originals"] == 1
    assert preview["summary"]["original_bytes"] == len(raw)
    assert preview["collections"] == {IMAGES: 2}
    assert preview["counts"] == {"added": 2}
    assert apply(store, folder)["published"] == 2
    assert worker.run(store, once=True) == {}
    items = {row["role"]: row for row in current(store, IMAGES)}
    joint, exact = items["gallery"], items["pinout"]
    assert joint["sku"] == "T1/T2" and joint["media"]["grouped"]
    assert exact["sku"] == "T2" and not exact["media"]["grouped"]
    assert joint["filename"] == "board.png" and joint["media"]["filename"] == "board.jpg"
    assert exact["mime"] == "image/png" and exact["parse_status"] == "skipped"
    assert joint["sha256"] == exact["sha256"] == sha(raw)
    after = products.counts(store)
    with pytest.raises(HTTPException, match="Review the current media preview"):
        media_sync.refresh(store, folder, expected=preview["preview_sha256"])
    repeat = apply(store, folder)
    assert repeat["published"] == 0 and repeat["counts"] == {"unchanged": 2}
    assert repeat["coverage"] == preview["coverage"] and products.counts(store) == after

    auth = key(
        scopes=["files.read", "text.read"], files_collections=[IMAGES], text_collections=[PRODUCTS]
    )
    for row, line in [(joint, 3), (exact, 7)]:
        detail = client.get(URL + "/files/" + row["asset_id"], headers=auth).raise_for_status().json()
        assert detail["source_citation"]["line_start"] == line
        assert detail["source_citation"]["sha256"] == sha(text.encode())
        assert client.get(detail["links"]["original"], headers=auth).content == raw
    # A shared page is not a statement of compatibility with each individual SKU.
    for sku, expected in [("T1", []), ("T2", [exact["asset_id"]]), ("T1/T2", [joint["asset_id"]])]:
        query = {"mode": "files", "collections": [IMAGES], "filters": {"sku": sku}}
        files = (
            client.post(URL + "/search", headers=auth, json=query).raise_for_status().json()["files"]
        )
        assert [f["asset_id"] for f in files["results"]] == expected


def test_protocol_shared_manual_and_restricted_drawing(store, client, key, tmp_path, monkeypatch):
    drawing = "## 原理图\n[Board](circuit_v1.2.pdf)\n"
    folder = bundle(tmp_path, monkeypatch, CHIP + drawing + EMBED, CHIP + EMBED)
    sync_products(store, folder)
    shared, locked = pdf("Chip7"), pdf("Circuit", restricted=True)
    pack(folder, {"Chip7.PDF": shared, "circuit_v1.2.pdf": locked}, locked={"circuit_v1.2.pdf"})
    pack(folder, {"commands.pdf": shared}, part="protocol-media")
    report = apply(store, folder)
    assert report["collections"] == {
        PROTOCOLS: 1,
        PDFS: 1,
        "datasheets": 1,
        "schematics": 1,
        pdf_text.COLLECTION: 1,
    }
    assert report["published"] == 5 and report["summary"]["accepted"] == 4
    assert report["summary"]["methods"] == {"mixed": 1, "restricted": 1}
    assert worker.run(store, once=True) == {"ready": 3}
    (manual,) = current(store, "datasheets")
    (drawing,) = current(store, "schematics")
    (protocol,) = current(store, PROTOCOLS)
    (attached,) = current(store, PDFS)
    (private,) = current(store, pdf_text.COLLECTION)
    assert manual["sha256"] == attached["sha256"] == sha(shared)
    assert private["doc_key"] == "pdf-" + sha(shared)
    assert manual["media"]["text_sha256"] == attached["media"]["text_sha256"] == private["sha256"]
    assert manual["media"]["ocr_pages"] == [2] and manual["subject"] == "Chip7"
    assert "product" not in manual and "sku" not in manual
    expected = {("Point", "T1"), ("Tool", "U1")}
    for item, field in [(manual, "product_sources"), (protocol, "protocol_sources")]:
        assert {(p["product"], p["sku"]) for p in item[field]} == expected
        assert all(p["evidence_source_rev"] == "1" * 40 for p in item[field])
    assert attached["role"] == "protocol" and attached["evidence_collection"] == PROTOCOLS
    assert attached["evidence_sha256"] == protocol["sha256"] == sha(PROTOCOL)
    assert drawing["role"] == "mainboard" and drawing["version"] == "v1.2"
    assert drawing["media"]["method"] == "restricted" and "text_sha256" not in drawing["media"]
    assert drawing["parse_status"] == "skipped"
    grants = ["datasheets", "schematics", PDFS, PROTOCOLS]
    auth = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=grants,
        text_collections=[*grants, PRODUCTS],
        search_collections=grants,
    )

    def read(item):
        ref = {k: item[k] for k in ("doc_id", "revision", "asset_id")}
        return client.post(URL + "/search", headers=auth, json={"read": {**ref, "page": 2}})

    for row in [manual, attached]:
        page = read(row).raise_for_status().json()["read"]
        assert page["text"] == PAGES[1] and page["citation"]["extraction"] == "ocr"
    assert read(drawing).status_code == 409
    base = URL + "/files/"
    assert client.get(base + drawing["asset_id"] + "/original", headers=auth).content == locked
    assert client.get(base + private["asset_id"], headers=auth).status_code == 404
    details = client.get(base + attached["asset_id"], headers=auth).raise_for_status().json()
    assert details["source_citation"]["asset_id"] == protocol["asset_id"]
    assert details["source_citation"]["line_start"] == 2
    assert apply(store, folder)["published"] == 0


def pilot(store, original=None):
    """An independently curated pilot entry with a stable key, name, and narrower labels."""
    values = {
        "source": "pilot-manuals",
        "source_rev": "1" * 40,
        "path": "curated/Chip7.PDF",
        "kind": "datasheet",
        "role": "component",
        "subject": "Chip7",
        "sku": "T1",
        "product": "Point",
        "evidence_path": products.path(products.BASE[0]),
        "evidence_line": 2,
        "version": "v1.3",
        "aliases": ["part-7"],
    }
    blob = stage(store, values["path"], original) if original else None
    with store.connect() as db, transaction(db):
        return publish(db, "datasheets", "src-part-7", values, blob, expected=0)


def test_promotion_preserves_pilot_identity_and_rejects_missing_link(
    store, admin, tmp_path, monkeypatch
):
    folder = bundle(tmp_path, monkeypatch, CHIP)
    sync_products(store, folder)
    prior = pilot(store)
    original = pdf("Chip7")
    pack(folder, {"Chip7.PDF": original})
    assert apply(store, folder)["counts"] == {"promoted": 1, "added": 1}
    (item,) = current(store, "datasheets")
    assert item["doc_id"] == prior["doc_id"] and item["revision"] == 2
    assert item["path"] == "curated/Chip7.PDF" and item["aliases"] == ["part-7"]
    assert item["version"] == "v1.3" and item["sha256"] == sha(original)
    assert apply(store, folder)["published"] == 0
    before = products.counts(store)
    pack(folder, {})
    with pytest.raises(HTTPException, match="Review changed pilot PDF reference"):
        media_sync.refresh(store, folder)
    assert products.counts(store) == before


@pytest.mark.parametrize("reason", ["mislabeled_report", "marked_nonpublic", "model_conflict"])
def test_policy_withholds_pilot_and_drops_alias_and_text(store, admin, tmp_path, monkeypatch, reason):
    folder = bundle(tmp_path, monkeypatch, CHIP + "[Alias](copy.pdf)\n")
    sync_products(store, folder)
    prior = pilot(store)
    bad = pdf("Mislabelled")
    h = sha(bad)
    monkeypatch.setitem(media_policy.REJECTED, h, reason)
    _, receipts = pack(folder, {"Chip7.PDF": bad, "copy.pdf": bad})
    text = receipts[h]["text_sha256"]
    report = apply(store, folder)
    assert report["counts"] == {"withheld": 1} and report["published"] == 1
    assert report["summary"]["excluded"] == {reason: 2}
    assert report["summary"]["accepted"] == report["summary"]["original_bytes"] == 0
    (lead,) = current(store, "datasheets")
    assert lead["doc_id"] == prior["doc_id"] and lead["source_review"] == reason
    assert lead["availability"] == "reference_only" and lead["sha256"] is None
    assert lead["evidence_line"] == 2 and "media" not in lead
    assert not current(store, pdf_text.COLLECTION) and worker.run(store, once=True) == {}
    assert apply(store, folder)["published"] == 0
    for digest in [h, text]:
        assert not blob_path(store, digest).exists()
    # A reviewed replacement at the same URL can be accepted on its own merits.
    good = pdf("Corrected")
    pack(folder, {"Chip7.PDF": good, "copy.pdf": bad})
    assert apply(store, folder)["counts"] == {"promoted": 1, "added": 1}
    (promoted,) = current(store, "datasheets")
    assert promoted["doc_id"] == prior["doc_id"] and promoted["sha256"] == sha(good)
    assert "source_review" not in promoted and not blob_path(store, h).exists()


@pytest.mark.parametrize("change", ["object", "reference", "valid_repackage", "after_check"])
def test_approval_pins_position_and_bytes(store, admin, tmp_path, monkeypatch, change):
    folder = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, folder)
    raw, other = png(), png(2)
    manifest, _ = pack(folder, {"board.jpg": raw})
    approved = media_sync.refresh(store, folder)["preview_sha256"]
    before = products.counts(store)
    original = object_path(folder, sha(raw))
    if change == "object":
        original.write_bytes(other)
    elif change == "reference":
        manifest["entries"][0]["line"] += 1
        seal(folder, manifest, {})
        # An invented source position must fail even without an earlier approval.
        with pytest.raises(HTTPException, match="Changed media reference"):
            media_sync.refresh(store, folder)
    elif change == "valid_repackage":
        pack(folder, {"board.jpg": other})
        new = media_sync.refresh(store, folder)
        assert not new["blocked"] and new["preview_sha256"] != approved
    else:
        real_stage = media_sync._stage

        def mutate_then_stage(*args, **kwargs):
            original.write_bytes(other)
            return real_stage(*args, **kwargs)

        monkeypatch.setattr(media_sync, "_stage", mutate_then_stage)
    with pytest.raises(HTTPException) as denied:
        media_sync.refresh(store, folder, expected=approved)
    assert denied.value.status_code == 409
    assert products.counts(store) == before
    assert all(not blob_path(store, sha(data)).exists() for data in (raw, other))


@pytest.mark.parametrize("change", ["another_publication", "snapshot_only"])
def test_approval_expires_during_staging(store, admin, tmp_path, monkeypatch, change):
    folder = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, folder)
    pack(folder, {"board.jpg": png()})
    approved = media_sync.refresh(store, folder)["preview_sha256"]
    snapshots = products.counts(store)[3]
    real_stage = media_sync._stage
    if change == "snapshot_only":
        next_edition = bundle(tmp_path, monkeypatch, PHOTO, rev="2")

    def publish_elsewhere(*args, **kwargs):
        result = real_stage(*args, **kwargs)
        if change == "snapshot_only":
            # The product snapshot has moved even though all page bytes are unchanged.
            moved = products.apply(store, next_edition / "products")
            assert moved["published"] == 0 and moved["target"] == "2" * 40
        else:
            with store.connect() as db, transaction(db):
                publish(db, "datasheets", "separate", {"path": "x.pdf", "kind": "datasheet"}, None)
        return result

    monkeypatch.setattr(media_sync, "_stage", publish_elsewhere)
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder, expected=approved)
    if change == "snapshot_only":
        assert products.counts(store)[3] == snapshots + 2
    else:
        assert current(store, "datasheets")[0]["doc_key"] == "separate"
        assert products.counts(store)[3] == snapshots
    assert not current(store, IMAGES)


def test_missing_published_product_bytes_invalidate_approval(store, admin, tmp_path, monkeypatch):
    folder = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, folder)
    pack(folder, {"board.jpg": png()})
    approved = media_sync.refresh(store, folder)["preview_sha256"]
    blob_path(store, sha(PHOTO.encode())).unlink()
    # The input copy is still intact, but its live source revision is no longer retrievable.
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder)
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder, expected=approved)
    assert not current(store, IMAGES) and not blob_path(store, sha(png())).exists()


def test_link_removal_blocks_all_changes_in_next_product_revision(store, admin, tmp_path, monkeypatch):
    old = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, old)
    pack(old, {"board.jpg": png()})
    apply(store, old)
    (prior,) = current(store, IMAGES)
    new = bundle(tmp_path, monkeypatch, PHOTO.replace("board.jpg", "next.jpg"), rev="2")
    pack(new, {"next.jpg": png(2)})
    with pytest.raises(HTTPException, match="Synchronize the product snapshot first"):
        media_sync.refresh(store, new)
    sync_products(store, new)
    before = products.counts(store)
    view = media_sync.refresh(store, new)
    assert view["blocked"] == [{"path": prior["path"], "reason": "review_removed_link"}]
    assert view["preview_sha256"] is None and view["counts"] == {"added": 1}
    with pytest.raises(HTTPException):
        media_sync.refresh(store, new, expected="0" * 64)
    assert products.counts(store) == before and current(store, IMAGES) == [prior]
    assert not blob_path(store, sha(png(2))).exists()


@pytest.mark.parametrize("change", ["different_bytes", "reject_existing"])
def test_curated_original_cannot_be_replaced_or_downgraded(store, admin, tmp_path, monkeypatch, change):
    folder = bundle(tmp_path, monkeypatch, CHIP)
    sync_products(store, folder)
    raw = pdf("Curated")
    pilot(store, raw)
    before = products.counts(store)
    replacement = pdf("Different")
    if change == "reject_existing":
        monkeypatch.setitem(media_policy.REJECTED, sha(raw), "model_conflict")
        replacement = raw
    pack(folder, {"Chip7.PDF": replacement})
    with pytest.raises(HTTPException) as denied:
        media_sync.refresh(store, folder)
    assert denied.value.status_code == 409
    assert products.counts(store) == before
    (item,) = current(store, "datasheets")
    assert item["sha256"] == sha(raw) and item["availability"] == "available"


@pytest.mark.parametrize(
    "problem",
    [
        "copy_mismatch",
        "encrypted_mismatch",
        "pages_mismatch",
        "denied",
        "restricted_text",
        "extraction",
        "method",
        "stale",
        "empty_text",
        "restricted_ocr",
        "duplicate",
        "non_boolean",
        "missing",
    ],
)
def test_invalid_pdf_receipts_fail_before_staging(store, admin, tmp_path, monkeypatch, problem):
    folder = bundle(tmp_path, monkeypatch, CHIP)
    sync_products(store, folder)
    raw = pdf("Receipt")
    h = sha(raw)
    manifest, receipts = pack(folder, {"Chip7.PDF": raw})
    (row,) = manifest["entries"]
    receipt = receipts[h]
    text = receipt["text_sha256"]
    if problem == "copy_mismatch":
        receipt["copyable"] = False
    elif problem == "encrypted_mismatch":
        receipt["encrypted"] = True
    elif problem == "pages_mismatch":
        receipt["pages"] += 1
    elif problem == "denied":
        row["copyable"] = receipt["copyable"] = False
    elif problem == "restricted_text":
        receipt["method"] = "restricted"
    elif problem == "restricted_ocr":
        receipt.update(method="restricted", text_sha256=None)
    elif problem == "empty_text":
        receipt["method"] = "empty"
    elif problem == "extraction":
        object_path(folder, h, text=True).write_bytes(b"changed")
    elif problem == "method":
        receipt.update(method="text", ocr_pages=[])
    elif problem == "non_boolean":
        receipt["copyable"] = 1
    elif problem == "duplicate":
        receipts = {"contradictory": {**receipt, "method": "restricted"}, **receipts}
    elif problem == "missing":
        receipt["sha256"] = "d" * 64
    else:
        path = folder / "media" / "manifest.json"
        product_media.dump(
            folder / "text",
            sha(path.read_bytes()) + ".json",
            {
                "manifest_sha256": "d" * 64,
                "results": [receipt],
            },
        )
    if problem != "stale":
        seal(folder, manifest, receipts)
    before = products.counts(store)
    with pytest.raises((HTTPException, ValueError)):
        media_sync.refresh(store, folder)
    assert products.counts(store) == before
    assert not blob_path(store, h).exists() and not blob_path(store, text).exists()


@pytest.mark.parametrize("problem", ["mime", "dimensions", "validation"])
def test_image_identity_cannot_change_across_aliases(store, admin, tmp_path, monkeypatch, problem):
    folder = bundle(tmp_path, monkeypatch, PHOTO + "## 引脚图\n![Pins](T1.png)")
    sync_products(store, folder)
    data = png()
    manifest, _ = pack(folder, {"board.jpg": data, "T1.png": data})
    first, second = manifest["entries"]
    assert first["sha256"] == second["sha256"] == sha(data)
    if problem == "mime":
        second["mime"] = "image/jpeg"
    elif problem == "dimensions":
        # Even mutually consistent dimensions must agree with the actual PNG header.
        for row in (first, second):
            row.update(width=4182, height=1693)
    else:
        second.update(validation="streamed_png", auto_preview=False)
    seal(folder, manifest, {})
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder)
    assert not current(store, IMAGES) and not blob_path(store, sha(data)).exists()


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_no_op_cannot_certify_a_broken_blob(store, admin, tmp_path, monkeypatch, damage):
    folder = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, folder)
    raw = png()
    pack(folder, {"board.jpg": raw})
    apply(store, folder)
    (original,) = current(store, IMAGES)
    valid = media_sync.refresh(store, folder)
    assert valid["counts"] == {"unchanged": 1}
    before = products.counts(store)
    path = blob_path(store, sha(raw))
    path.unlink()
    if damage == "corrupt":
        path.write_bytes(raw[:-1] + b"\0")
    result = media_sync.refresh(store, folder)
    assert result["preview_sha256"] is None
    assert result["blocked"] == [{"path": original["path"], "reason": "repair_original"}]
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder, expected=valid["preview_sha256"])
    assert products.counts(store) == before
    assert not path.exists() or path.read_bytes() != raw


def test_lost_staged_object_blocks_publication(store, admin, tmp_path, monkeypatch):
    folder = bundle(tmp_path, monkeypatch, PHOTO + CHIP)
    sync_products(store, folder)
    raw = png()
    pack(folder, {"board.jpg": raw, "Chip7.PDF": pdf("Companion")})
    preview = media_sync.refresh(store, folder)
    before = products.counts(store)
    real_stage = media_sync._stage

    def stage_then_lose_image(*args, **kwargs):
        staged = real_stage(*args, **kwargs)
        blob_path(store, sha(raw)).unlink()
        return staged

    monkeypatch.setattr(media_sync, "_stage", stage_then_lose_image)
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert products.counts(store) == before
    assert all(not current(store, name) for name in (IMAGES, "datasheets", pdf_text.COLLECTION))


def test_legacy_link_is_bound_to_the_old_product_revision(store, client, key, tmp_path, monkeypatch):
    old = bundle(tmp_path, monkeypatch, CHIP)
    sync_products(store, old)
    page = products.rows(store)[products.path(products.BASE[0])]
    manifest, _ = pack(old, {"Chip7.PDF": pdf("Earlier edition")})
    new = bundle(tmp_path, monkeypatch, "# Point\nThe newer board uses another sensor.\n", rev="2")
    sync_products(store, new)
    pack(new, {})
    (old / "media").rename(new / "legacy-media")
    (old / "text").rename(new / "text")

    assert apply(store, new)["published"] == 2
    (manual,) = current(store, "datasheets")
    assert manual["media"]["legacy"] and manual["evidence_source_rev"] == "1" * 40
    assert manual["evidence_sha256"] == page["sha256"]
    auth = key(
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=[PRODUCTS],
    )
    result = client.get(URL + "/files/" + manual["asset_id"], headers=auth).raise_for_status().json()
    assert result["source_citation"]["asset_id"] == page["asset_id"]
    assert result["source_citation"]["revision"] == 1
    manifest["entries"][0]["line"] += 1
    seal(new, manifest, {}, "legacy-media")
    with pytest.raises(HTTPException, match="Missing historical link"):
        media_sync.refresh(store, new)


@pytest.mark.parametrize("lie", ["copyable", "page_count"])
def test_consistent_but_false_pdf_report_cannot_override_original(
    store, admin, tmp_path, monkeypatch, lie
):
    folder = bundle(tmp_path, monkeypatch, CHIP)
    sync_products(store, folder)
    raw = pdf("Inspect", restricted=lie == "copyable")
    h = sha(raw)
    manifest, receipts = pack(folder, {"Chip7.PDF": raw})
    (row,) = manifest["entries"]
    if lie == "copyable":
        row["encrypted"] = receipts[h]["encrypted"] = True
        # Both records claim that copying is allowed. The actual file grants only printing.
        assert row["copyable"] is receipts[h]["copyable"] is True
    else:
        row["pages"] = 1
        data, summary = pdf_text.encode(h, ["One page"], [])
        object_path(folder, h, text=True).write_bytes(data)
        receipts[h].update(**summary, size_bytes=len(data), text_sha256=sha(data))
    seal(folder, manifest, receipts)
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder)
    assert not current(store, "datasheets") and not blob_path(store, h).exists()


def test_unchanged_product_keeps_its_actual_source_revision(store, admin, tmp_path, monkeypatch):
    old = bundle(tmp_path, monkeypatch, PHOTO)
    sync_products(store, old)
    pack(old, {"board.jpg": png()})
    apply(store, old)
    (original,) = current(store, IMAGES)
    # Only the other product changed. This page still lives at the first source revision.
    new = bundle(tmp_path, monkeypatch, PHOTO, "# Tool\nUpdated unit.\n", rev="2")
    sync_products(store, new)
    pack(new, {"board.jpg": png()})
    assert apply(store, new)["counts"] == {"metadata": 1}
    (updated,) = current(store, IMAGES)
    assert updated["source_rev"] == "2" * 40 and updated["evidence_source_rev"] == "1" * 40
    assert updated["doc_id"] == original["doc_id"] and updated["revision"] == 2
    assert updated["sha256"] == original["sha256"]
    # New image bytes require a separate approval and leave both originals available.
    pack(new, {"board.jpg": png(2)})
    assert apply(store, new)["counts"] == {"content": 1}
    (changed,) = current(store, IMAGES)
    assert changed["doc_id"] == original["doc_id"] and changed["revision"] == 3
    for row, payload in [(original, png()), (changed, png(2))]:
        assert blob_path(store, row["sha256"]).read_bytes() == payload


def test_interrupted_publish_leaves_no_partial_catalog(store, admin, tmp_path, monkeypatch):
    folder = bundle(tmp_path, monkeypatch, PHOTO + CHIP)
    sync_products(store, folder)
    pack(folder, {"board.jpg": png(), "Chip7.PDF": pdf("Companion")})
    approved = media_sync.refresh(store, folder)["preview_sha256"]
    before = products.counts(store)
    real_publish = media_sync.publish

    def interrupted(db, collection, *args, **kwargs):
        result = real_publish(db, collection, *args, **kwargs)
        if collection == "datasheets":
            raise RuntimeError("interrupted publication")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(media_sync, "publish", interrupted)
        with pytest.raises(RuntimeError, match="interrupted publication"):
            media_sync.refresh(store, folder, expected=approved)
    assert products.counts(store) == before
    assert not any(current(store, c) for c in (IMAGES, "datasheets", pdf_text.COLLECTION))
    assert media_sync.refresh(store, folder, expected=approved)["published"] == 3
