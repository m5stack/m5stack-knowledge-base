"""Incremental media updates must preserve the identity of files and their citations."""

import pytest
from fastapi import HTTPException

from kb import pdf_text, worker
from kb.db import transaction
from kb.originals import blob_path, publish
from ops import media_policy, media_sync, product_media
from ops.media_bundle import IMAGES, PRODUCTS, PROTOCOLS
from ops.product_media import sha
from tests import test_media_sync as media
from tests import test_product_sync as products


def image_release(store, tmp_path, monkeypatch):
    folder = media.bundle(tmp_path, monkeypatch, media.PHOTO)
    media.sync_products(store, folder)
    media.pack(folder, {"board.jpg": media.png()})
    media.apply(store, folder)
    return folder, media.current(store, IMAGES)[0]


def blocked(store, folder, reason):
    counts = products.counts(store)
    preview = media_sync.refresh(store, folder)
    assert preview["preview_sha256"] is None
    assert [item["reason"] for item in preview["blocked"]] == [reason]
    with pytest.raises(HTTPException, match="Review the current media preview"):
        media_sync.refresh(store, folder, expected="stale")
    assert products.counts(store) == counts
    return preview["blocked"][0]


def test_replaced_url_bytes_show_both_hashes_and_retain_history(store, admin, tmp_path, monkeypatch):
    folder, first = image_release(store, tmp_path, monkeypatch)
    old = media_sync.refresh(store, folder)
    media.pack(folder, {"board.jpg": media.png(2)})
    with pytest.raises(HTTPException, match="Review the current media preview"):
        media_sync.refresh(store, folder, expected=old["preview_sha256"])
    update = media.apply(store, folder)
    assert update["counts"] == {"content": 1}
    assert update["changes"] == [
        {
            "collection": IMAGES,
            "path": first["path"],
            "action": "content",
            "previous_revision": 1,
            "previous_sha256": sha(media.png()),
            "sha256": sha(media.png(2)),
            "fields": [],
            "evidence_path": products.path(products.BASE[0]),
            "evidence_line": 3,
        }
    ]
    current = media.current(store, IMAGES)[0]
    assert current["doc_id"] == first["doc_id"] and current["revision"] == 2
    for item, data in [(first, media.png()), (current, media.png(2))]:
        assert blob_path(store, item["sha256"]).read_bytes() == data
    assert media_sync.refresh(store, folder)["changes"] == []


def test_pdf_replacement_keeps_each_revisions_own_page_and_bytes(
    store, client, key, tmp_path, monkeypatch
):
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP)
    media.sync_products(store, folder)
    history = []
    for revision in (1, 2):
        raw = media.pdf(f"Chip7 v{revision}")
        manifest, receipts = media.pack(folder, {"Chip7.PDF": raw})
        page = f"Pin {revision + 4} ready"
        data, info = pdf_text.encode(sha(raw), ["Cover", page], [2])
        media.object_path(folder, sha(raw), text=True).write_bytes(data)
        receipts[sha(raw)].update(**info, text_sha256=sha(data), size_bytes=len(data))
        media.seal(folder, manifest, receipts)
        media.apply(store, folder)
        assert worker.run(store, once=True) == {"ready": 1}
        (item,) = media.current(store, "datasheets")
        assert item["revision"] == revision
        history.append((item, raw, page))
    auth = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=["datasheets"],
        text_collections=["datasheets", PRODUCTS],
        search_collections=["datasheets"],
    )
    for item, raw, page in history:
        ref = {k: item[k] for k in ("doc_id", "revision", "asset_id")}
        response = client.post(media.URL + "/search", headers=auth, json={"read": {**ref, "page": 2}})
        assert response.raise_for_status().json()["read"]["text"] == page
        path = media.URL + "/files/" + item["asset_id"] + "/original"
        assert client.get(path, headers=auth).raise_for_status().content == raw


def test_staging_must_not_strand_previous_revision(store, admin, tmp_path, monkeypatch):
    folder, first = image_release(store, tmp_path, monkeypatch)
    media.pack(folder, {"board.jpg": media.png(2)})
    stage = media_sync._stage

    def lose_original(*args):
        staged = stage(*args)
        blob_path(store, first["sha256"]).unlink()
        return staged

    before = products.counts(store)
    monkeypatch.setattr(media_sync, "_stage", lose_original)
    with pytest.raises(HTTPException, match="Previous original changed during staging"):
        media.apply(store, folder)
    assert products.counts(store) == before and media.current(store, IMAGES) == [first]


def test_broken_link_never_removes_or_resurrects_a_record(store, client, admin, tmp_path, monkeypatch):
    folder, first = image_release(store, tmp_path, monkeypatch)
    media.pack(folder, {})
    assert blocked(store, folder, "review_removed_link")["path"] == first["path"]
    assert media.current(store, IMAGES) == [first]
    client.delete(
        "/api/v1/admin/docs/" + first["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    media.pack(folder, {"board.jpg": media.png()})
    assert blocked(store, folder, "withdrawn")["path"] == first["path"]


def test_exclusions_locate_each_source_without_returning_urls(store, admin, tmp_path, monkeypatch):
    folder = media.bundle(tmp_path, monkeypatch, media.PHOTO + media.CHIP)
    media.sync_products(store, folder)
    rejected = media.pdf("Unrelated manual")
    monkeypatch.setitem(media_policy.REJECTED, sha(rejected), "model_conflict")
    manifest, _ = media.pack(folder, {"Chip7.PDF": rejected})
    summary = media_sync.refresh(store, folder)["summary"]
    assert summary["accepted"] == 0
    assert summary["excluded"] == {"missing": 1, "model_conflict": 1}
    assert summary["excluded_references"] == [
        {k: row[k] for k in ("source_rev", "path", "line", "column")} | {"reason": reason}
        for row, reason in zip(manifest["entries"], ("missing", "model_conflict"), strict=True)
    ]


@pytest.mark.parametrize("alias", [True, False])
def test_reordering_duplicate_bytes_or_basenames_preserves_ids(
    store, admin, tmp_path, monkeypatch, alias
):
    # The original extension is corrected using the actual MIME, so a second,
    # distinct board.png must retain its collision-safe name across editions.
    second = "second.jpg" if alias else "board.png"
    links = ["![A](board.jpg)", f"![B]({second})"]
    files = {"board.jpg": media.png(), second: media.png(1 if alias else 2)}
    identities = []
    for rev in ("1", "2"):
        page = media.PHOTO.replace("![Face](board.jpg)", "\n".join(links))
        folder = media.bundle(tmp_path, monkeypatch, page, rev=rev)
        media.sync_products(store, folder)
        media.pack(folder, files)
        result = media.apply(store, folder)
        current = media.current(store, IMAGES)
        assert len(current) == (1 if alias else 2)
        assert result["counts"] == {"added" if rev == "1" else "metadata": len(current)}
        identities.append({a["sha256"]: (a["doc_id"], a["path"]) for a in current})
        links.reverse()
    assert identities[0] == identities[1]


@pytest.mark.parametrize("outcome", ["unavailable", "different_commit"])
def test_duplicate_url_requires_consistent_outcome(store, admin, tmp_path, monkeypatch, outcome):
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP, media.CHIP)
    media.sync_products(store, folder)
    manifest, receipts = media.pack(folder, {"Chip7.PDF": media.pdf("Chip7")})
    if outcome == "unavailable":
        entry = product_media.inventory(folder / "products")["entries"][1]
        manifest["entries"][1] = entry | {"status": "unavailable", "reason": "transport"}
    else:
        for index, entry in enumerate(manifest["entries"], start=1):
            entry["resolved_rev"] = str(index) * 40
    media.seal(folder, manifest, receipts)
    with pytest.raises(HTTPException, match="Conflicting link identity"):
        media_sync.refresh(store, folder)


@pytest.mark.parametrize("status", ["ok", "unavailable"])
def test_failed_and_successful_receipts_cannot_be_mixed(store, admin, tmp_path, monkeypatch, status):
    folder = media.bundle(tmp_path, monkeypatch, media.PHOTO)
    media.sync_products(store, folder)
    manifest, receipts = media.pack(folder, {"board.jpg": media.png()})
    manifest["entries"][0].update(status=status, reason="missing")
    media.seal(folder, manifest, receipts)
    with pytest.raises(HTTPException) as exc:
        media_sync.refresh(store, folder)
    assert exc.value.status_code == 400


def test_pilot_shared_manual_upgrades_and_keeps_both_hosts(store, admin, tmp_path, monkeypatch):
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP, media.CHIP)
    media.sync_products(store, folder)
    rows = products.rows(store)
    original = {
        "source": "pilot-manuals",
        "source_rev": "1" * 40,
        "path": "curated/Chip7.PDF",
        "kind": "datasheet",
        "role": "component",
        "subject": "Chip7",
        "related_products": [r["name"] for r in products.BASE],
        "product_sources": [
            {
                "product": row["name"],
                "sku": row["sku"],
                "evidence_path": products.path(row),
                "evidence_line": 2,
                "evidence_sha256": rows[products.path(row)]["sha256"],
            }
            for row in products.BASE
        ],
    }
    with store.connect() as db, transaction(db):
        prior = publish(db, "datasheets", "src-shared", original, None, expected=0)
    raw = media.pdf("Chip7")
    media.pack(folder, {"Chip7.PDF": raw})
    assert media.apply(store, folder)["counts"] == {"added": 1, "promoted": 1}
    worker.run(store, once=True)
    new = media.bundle(tmp_path, monkeypatch, "\n" + media.CHIP, media.CHIP, rev="2")
    media.sync_products(store, new)
    media.pack(new, {"Chip7.PDF": raw})
    assert media.apply(store, new)["counts"] == {"metadata": 1, "unchanged": 1}
    (item,) = media.current(store, "datasheets")
    assert item["doc_id"] == prior["doc_id"] and item["path"] == original["path"]
    assert [r["evidence_line"] for r in item["product_sources"]] == [3, 2]
    assert [r["evidence_source_rev"] for r in item["product_sources"]] == ["2" * 40, "1" * 40]


def test_shared_manual_cannot_silently_drop_one_product(store, admin, tmp_path, monkeypatch):
    rows = products.BASE + [products.item("Third", "U2", "Unit")]
    raw = media.pdf("Chip7")
    for rev in ("1", "2"):
        folder = tmp_path / ("bundle-" + rev)
        pages = {products.path(r): media.CHIP.encode() for r in rows}
        if rev == "2":
            pages[products.path(rows[-1])] = b"# Third\nNo manual.\n"
        products.make(
            folder, monkeypatch, rows, rev=rev, parents=[] if rev == "1" else ["1"], extra=pages
        ).rename(folder / "products")
        media.sync_products(store, folder)
        media.pack(folder, {"Chip7.PDF": raw})
        if rev == "1":
            media.apply(store, folder)
            worker.run(store, once=True)
    notice = blocked(store, folder, "review_removed_source")
    assert (notice["source_collection"], notice["source_path"]) == (PRODUCTS, products.path(rows[-1]))
    assert len(media.current(store, "datasheets")[0]["product_sources"]) == 3


def test_shared_protocol_losing_a_host_page_needs_review(store, admin, tmp_path, monkeypatch):
    raw = media.pdf("UART")
    for rev, second in [("1", media.EMBED), ("2", "No protocol.\n")]:
        folder = media.bundle(tmp_path, monkeypatch, media.EMBED, second, rev=rev)
        media.sync_products(store, folder)
        media.pack(folder, {})
        media.pack(folder, {"commands.pdf": raw}, part="protocol-media")
        if rev == "1":
            media.apply(store, folder)
            worker.run(store, once=True)
    notice = blocked(store, folder, "review_removed_source")
    assert notice["source_path"] == products.path(products.BASE[1])
    assert len(media.current(store, PROTOCOLS)[0]["protocol_sources"]) == 2


def test_receipt_cannot_borrow_another_manuals_text(store, admin, tmp_path, monkeypatch):
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP + "[Chip8](Chip8.PDF)\n")
    media.sync_products(store, folder)
    first, second = media.pdf("Chip7"), media.pdf("Chip8")
    manifest, receipts = media.pack(folder, {"Chip7.PDF": first, "Chip8.PDF": second})
    for field in ("text_sha256", "size_bytes"):
        receipts[sha(second)][field] = receipts[sha(first)][field]
    media.seal(folder, manifest, receipts)
    with pytest.raises(HTTPException, match="Conflicting PDF extraction binding"):
        media_sync.refresh(store, folder)
    assert not media.current(store, "datasheets")


def test_same_pdf_losing_searchable_text_needs_review(store, admin, tmp_path, monkeypatch):
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP)
    media.sync_products(store, folder)
    raw = media.pdf("Chip7")
    manifest, receipts = media.pack(folder, {"Chip7.PDF": raw})
    media.apply(store, folder)
    receipt = receipts[sha(raw)]
    empty = {k: receipt[k] for k in ("sha256", "pages", "copyable", "encrypted")}
    media.seal(folder, manifest, {sha(raw): {**empty, "method": "empty"}})
    blocked(store, folder, "review_removed_text")
