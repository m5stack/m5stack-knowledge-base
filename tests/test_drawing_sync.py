"""Exercise page-bounded file updates and proof pins on a temporary real store."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kb import pdf_text, worker
from kb.db import canonical, transaction
from kb.drawing_pdf import original_pair
from kb.originals import ASSET, as_asset
from ops import drawing_sync, media_extract, product_media, product_media_io
from tests import test_product_sync as products
from tests.test_media_sync import png
from tests.test_product_pdf import DIGEST, pair

PATH = products.path(products.BASE[0])


def bundle(root, monkeypatch, revision, *, sku="T1", data=None):
    text = f"# Point\nBoard layout.\n## 原理图\n![layout](https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com/100/board{revision}.png)\n"
    folder = products.make(
        root,
        monkeypatch,
        [products.item(sku=sku)],
        rev=str(revision),
        parents=["1"] if revision > 1 else [],
        extra={PATH: text.encode()},
    )
    out = root / f"images{revision}"
    batch = drawing_sync.inventory(folder, [PATH])
    row = batch["entries"][0]
    raw = data or png(revision)
    sha = product_media.sha(raw)
    obj = out / "objects" / sha[:2] / sha
    obj.parent.mkdir(parents=True)
    obj.write_bytes(raw)
    row.update(
        product_media_io._metadata(
            row["url"],
            batch["source_rev"],
            product_media_io.inspect_bytes(raw, "image"),
            sha,
            len(raw),
            "2026-01-01T00:00:00+00:00",
            "",
        )
    )
    blob = product_media.encoded(batch)
    (out / "drawing-manifest.json").write_bytes(blob)
    h = product_media.sha(blob)
    (out / "text").mkdir()
    (out / "text" / (h + ".json")).write_text(
        canonical({"version": media_extract.VERSION, "manifest_sha256": h, "results": []})
    )
    return folder, out, [PATH]


def test_incremental_archive_retains_exact_sources_and_can_resume(store, admin, tmp_path, monkeypatch):
    one = bundle(tmp_path, monkeypatch, 1)
    products.apply(store, one[0])
    first = drawing_sync.refresh(store, *one)
    assert drawing_sync.refresh(store, *one, expected=first["preview_sha256"])["published"] == 1
    assert not drawing_sync.refresh(store, *one)["changes"]
    two = bundle(tmp_path, monkeypatch, 2)
    with pytest.raises(HTTPException, match="product pages"):
        drawing_sync.refresh(store, *two)
    products.apply(store, two[0])
    with pytest.raises(HTTPException, match="preview"):
        drawing_sync.refresh(store, *two, expected=first["preview_sha256"])
    pre = drawing_sync.refresh(store, *two)
    assert [i["action"] for i in pre["changes"]] == ["current", "historical"]
    assert drawing_sync.refresh(store, *two, expected=pre["preview_sha256"])["published"] == 2
    assert drawing_sync.refresh(store, *two)["changes"] == []
    with store.connect() as db:
        versions = [
            as_asset(v)
            for v in db.execute(ASSET + " AND d.collection='product-images' ORDER BY d.path,a.revision")
        ]
    assert [v["media"]["legacy"] for v in versions] == [False, True, False]
    assert versions[0]["sha256"] == versions[1]["sha256"] != versions[2]["sha256"]
    assert versions[0]["evidence_source_rev"] == versions[1]["evidence_source_rev"] == "1" * 40


def test_missing_original_and_unreviewed_multi_sku_cannot_be_published(
    store, admin, tmp_path, monkeypatch
):
    with pytest.raises(HTTPException, match="multi-SKU"):
        bundle(tmp_path, monkeypatch, 1, sku="T1/T1-A")
    two = bundle(tmp_path, monkeypatch, 2)
    products.apply(store, two[0])
    proof = drawing_sync.refresh(store, *two)["preview_sha256"]
    next((two[1] / "objects").glob("*/*")).write_bytes(png(9))
    with pytest.raises(ValueError, match="digest"):
        drawing_sync.refresh(store, *two, expected=proof)
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM documents WHERE collection='product-images'").fetchone()


@pytest.mark.parametrize(
    "body,match",
    [
        ("a\nU3\nSENSOR-1234\nU4", True),
        ("U3\nU4\nSENSOR-1234", False),
        ("U3\nSENSOR-1234\nU3", False),
        ("U3\nSENSOR-1234B", False),
    ],
)
def test_literal_pair_pinned_to_one_physical_page(store, admin, body, match):
    with store.connect() as db, transaction(db):
        item, _, _ = pair(store, db, *pdf_text.encode(DIGEST, ["title", body], []))
        item = as_asset(db.execute(ASSET + " AND d.collection='datasheets'").fetchone())
    worker.run(store, once=True)
    desc = {"product": "Board", "schematic_skus": ["A2"], "evidence_path": "Board.md"}
    row = SimpleNamespace(
        ref="U3", value="SENSOR-1234", references=[{"role": "pdf", "page": 2, "sha256": DIGEST}]
    )
    art = {
        **item,
        "kind": "schematic_pdf",
        "product": "Board",
        "sku": "A2",
        "collection": "schematics",
        "evidence_path": "Board.md",
    }
    with store.connect(index=True) as db:
        proof = original_pair(db, {"file": art}, None, desc, row)
        assert bool(proof) == match
        if proof:
            assert proof["snippet"] == "U3\nSENSOR-1234"
            assert proof["citation"]["page"] == 2
        assert original_pair(db, {}, None, desc, row) is None
        assert original_pair(db, {"file": {**art, "sku": "A2-V2"}}, None, desc, row) is None
