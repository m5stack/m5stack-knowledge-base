"""A second product page can explicitly cite the same already published manual."""

import pytest

from kb import files, worker
from kb.access import Identity, Policy
from kb.db import Store
from kb.originals import lookup, verified_bytes
from ops import media_sync
from tests import test_media_sync as media
from tests import test_product_sync as products

NO_MANUAL = "# Device\nRead the setup guide.\n"


def candidate(tmp_path, monkeypatch, store, revision, links, raw, sku="T1"):
    folder = tmp_path / str(revision)
    rows = [products.item(sku=sku), products.BASE[1]]
    payload = {products.path(p): body.encode() for p, body in zip(rows, links, strict=True)}
    products.make(
        folder,
        monkeypatch,
        rows,
        rev=str(revision),
        parents=[str(revision - 1)] if revision > 1 else [],
        extra=payload,
    ).rename(folder / "products")
    media.sync_products(store, folder)
    media.pack(folder, {"Chip7.PDF": raw})
    return folder


def projected(store, asset, sku=None, *, show_sources=True):
    policy = Policy(
        name="reader",
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=["products-docs"] if show_sources else [],
    )
    with store.connect() as db:
        return files.project(
            store, db, Identity("reader", 1, policy), asset, filters={"sku": sku} if sku else {}
        )


@pytest.mark.parametrize("second_first", [True, False])
def test_add_source_keep_lineage_and_check_each_grant(tmp_path, monkeypatch, second_first):
    store = Store(tmp_path / "db")
    store.migrate()
    raw = media.pdf("Chip7 rev 1")
    base = [NO_MANUAL, media.CHIP] if second_first else [media.CHIP, NO_MANUAL]
    folder = candidate(tmp_path, monkeypatch, store, 1, base, raw)
    media.apply(store, folder)
    worker.run(store, once=True)
    (before,) = media.current(store, "datasheets")
    other = products.BASE[0 if second_first else 1]
    new = candidate(tmp_path, monkeypatch, store, 2, [media.CHIP, media.CHIP], raw)
    change = media.apply(store, new)
    assert change["counts"] == {"metadata": 1, "unchanged": 1}
    (diff,) = change["changes"]
    assert diff["previous_path"] == before["path"] and diff["path"].startswith("shared/")
    assert [r["evidence_path"] for r in diff["new_product_sources"]] == [products.path(other)]
    assert worker.run(store, once=True) == {"ready": 1}
    (manual,) = media.current(store, "datasheets")
    assert manual["doc_id"] == before["doc_id"] and manual["revision"] == 2
    assert "sku" not in manual and "product" not in manual
    direct = projected(store, before)
    assert "source_citation" in direct and "source_citations" not in direct
    neutral = projected(store, manual)
    assert "source_citation" not in neutral and len(neutral["source_citations"]) == 2
    for post in products.BASE:
        chosen = projected(store, manual, post["sku"])
        (source,) = chosen["source_citations"]
        assert source["sku"] == post["sku"] and source["citation"] == chosen["source_citation"]
        assert source["citation"]["source_rev"] == ("2" if post == other else "1") * 40
    assert projected(store, manual, "T9")["source_unavailable"]
    hidden = projected(store, manual, "T1", show_sources=False)
    assert not (
        {"product_sources", "source_citation", "source_citations", "evidence_path"} & hidden.keys()
    )
    assert media.apply(store, new)["published"] == 0

    # Replacing a PDF under the same URL is still a separate, reviewed change.
    replacement = media.pdf("Chip7 rev 2")
    media.pack(new, {"Chip7.PDF": replacement})
    assert media.apply(store, new)["counts"]["content"] == 1
    worker.run(store, once=True)
    (latest,) = media.current(store, "datasheets")
    assert latest["doc_id"] == before["doc_id"] and latest["revision"] == 3
    with store.connect() as db:
        for item, data in [(before, raw), (manual, raw), (latest, replacement)]:
            assert verified_bytes(store, db, lookup(db, item["asset_id"])) == data
    shrunk = candidate(tmp_path, monkeypatch, store, 3, base, replacement)
    blocked = media_sync.refresh(store, shrunk)
    assert blocked["preview_sha256"] is None
    assert blocked["blocked"][0]["reason"] == "review_removed_source"
    assert media.current(store, "datasheets") == [latest]


@pytest.mark.parametrize("change", ["component", "sku", "bytes", "two_owners"])
def test_new_host_does_not_merge_other_manuals_or_hide_an_edition_change(tmp_path, monkeypatch, change):
    store = Store(tmp_path / "db")
    store.migrate()
    raw = media.pdf("Chip7")
    alternative = media.CHIP.replace("[Chip7]", "[Chip8]")
    original = [media.CHIP, alternative if change == "two_owners" else NO_MANUAL]
    old = candidate(tmp_path, monkeypatch, store, 1, original, raw)
    media.apply(store, old)
    worker.run(store, once=True)
    before = media.current(store, "datasheets")
    links = [alternative if change == "component" else media.CHIP] * 2
    new = candidate(
        tmp_path,
        monkeypatch,
        store,
        2,
        links,
        media.pdf("Changed") if change == "bytes" else raw,
        sku="T9" if change == "sku" else "T1",
    )
    preview = media_sync.refresh(store, new)
    assert not preview["preview_sha256"]
    assert [b["reason"] for b in preview["blocked"]] == ["review_removed_link"] * len(before)
    assert media.current(store, "datasheets") == before
