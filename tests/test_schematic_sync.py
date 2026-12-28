"""Exercise the offline builder and the real manifest, parser and queue on synthetic originals."""

import json
from dataclasses import replace

import pytest
from fastapi import HTTPException

from kb import models, vectors, worker
from kb.db import digest, transaction
from kb.originals import ASSET, as_asset, blob_path, metadata, publish, serving_asset, stage
from kb.pdf_review import Review
from ops import schematic_sync as sync
from ops.product_sync import SOURCES
from ops.schematic_source import _check_native, load_bundle, prepare, render_page
from tests.test_media_sync import pdf, png

PATH = "static/zh_CN/unit/Test.md"
PROTOCOL = "static/zh_CN/protocol/X001/I2C.md"
URL = "https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com/100/T-X001-V1B.png"
BODY = f'# Test\n\n## 原理图\n<img src="{URL}">\n## 接口\n<MarkdownPreview src="/zh_CN/protocol/X001/I2C"/>\n'
PAGE = {"path": PATH, "product": "Test", "sku": "X001/X001-V1B", "series": "Unit"}


def install(store, tmp_path, *, role="schematic", foreign=False, drawing_pdf=False):
    url = URL.replace(".png", ".pdf") if drawing_pdf else URL
    body = BODY.replace(URL, url)
    sha = digest(body)
    filename = "test.pdf" if drawing_pdf else "test.png"
    art = stage(store, filename, pdf("board") if drawing_pdf else png())
    with store.connect() as db, transaction(db):
        db.execute("INSERT OR IGNORE INTO collections(id,channel) VALUES('product-images','sync')")
        publish(
            db,
            "products-docs",
            "owner",
            {**PAGE, "source": SOURCES[0], "source_rev": "1" * 40, "role": "guide", "locale": "zh_CN"},
            stage(store, PATH, body.encode()),
            expected=0,
        )
        publish(
            db,
            "schematics" if drawing_pdf else "product-images",
            "image",
            {
                "path": filename,
                "product": "Test",
                "sku": PAGE["sku"],
                "source": "product-media",
                "source_rev": "1" * 40,
                "role": "main" if drawing_pdf else role,
                "kind": "schematic_pdf" if drawing_pdf else "image",
                "evidence_collection": "products-docs",
                "evidence_sha256": sha,
                "evidence_source_rev": "1" * 40,
                "evidence_line": 4,
                "evidence_path": PATH if not foreign else "static/zh_CN/unit/Other.md",
                "media": {
                    "link_sha256": digest(url),
                    "role": role,
                    "filename": filename,
                    **(
                        {"method": "empty", "pages": 2}
                        if drawing_pdf
                        else {"width": 1, "height": 1, "method": "image"}
                    ),
                },
            },
            art,
            expected=0,
        )
    (tmp_path / "briefs").mkdir()
    ev = f"图 {art.sha256[:12]} / 第 1 页 / B2 U1"
    (tmp_path / "briefs/Test.md").write_text(f"""# Test 原理图描述

## 快速信息

| 产品 | Test |
| SKU | X001 |
| 产品 ID | `test-01234` |
| 源文档 | `zh_CN/old/Test.md` |

## 主要器件

| 位号 | 型号 | 作用 | 证据 |
| --- | --- | --- | --- |
| U1 | XYZ123 | 可选位置标注 NC | {ev} |

## 核心器件

### U1

U1 标注 NC。

- 参数与网络：`population=NC`
- 证据：{ev}

## 参数与信号索引

| 分类 | 对象 | 参数 |
| --- | --- | --- |
| 总线 | 编码 | `address=0x66` |

## 待确认事项

- `address`：引脚地址待核。（证据：{ev}）
- `check`：旧问题；原因：规格表过期

## 原理图来源

| 1 | {"1, 2" if drawing_pdf else "1"} | `{art.sha256}` | `{url}` |

源文档 SHA-256：`{sha}`
""")
    (tmp_path / PROTOCOL).parent.mkdir(parents=True)
    (tmp_path / PROTOCOL).write_text("## 总线\n待确认。")
    (tmp_path / PATH).parent.mkdir(parents=True)
    (tmp_path / "eol.json").write_text('{"EOL":["X001-V1B"]}')
    return art


def build(base, name, body=BODY):
    (base / PATH).write_text(body)
    (base / "products.json").write_text(
        json.dumps(
            {"format": "products-v1", "target": "2" * 40, "pages": [{**PAGE, "sha256": digest(body)}]}
        )
    )
    prepare(base / name, base / "static/zh_CN", base / "briefs", base, base / "eol.json")
    return base / name


def apply(store, bundle):
    before = sync.refresh(store, bundle)
    assert not before["blocked"]
    return sync.refresh(store, bundle, expected=before["preview_sha256"])


def test_restricted_pdf_binding_and_egress(store, admin, tmp_path):
    art = install(store, tmp_path, drawing_pdf=True)
    folder = build(tmp_path, "a", BODY.replace(".png", ".pdf"))
    internal = replace(store, pdf_review=Review({art.sha256: "intranet_only"}))
    approved = replace(store, pdf_review=Review({art.sha256: "approved"}))
    rejected = replace(store, pdf_review=Review({art.sha256: "source_only"}))
    unreviewed = replace(store, pdf_review=Review({}))
    preview = sync.refresh(approved, folder)
    assert not preview["blocked"]
    assert sync.refresh(rejected, folder)["blocked"]
    assert sync.refresh(unreviewed, folder)["blocked"]
    with pytest.raises(HTTPException):
        sync.refresh(internal, folder, expected=preview["preview_sha256"])
    assert apply(internal, folder)["published"] == 1
    assert apply(approved, folder)["published"] == 0
    assert worker.run(internal, once=True)["ready"] == 2
    with store.connect() as db:
        row = as_asset(db.execute(ASSET + "AND d.collection='schematic-desc'").fetchone())
        assert row["schematic_notice"] == "intranet_only" and "distribution_notice" not in row
        for policy in (internal, approved, store):
            projected = serving_asset(policy, db, row)
            assert projected["distribution_notice"] == "intranet_only"
            assert projected["availability"] == "available"
            assert not vectors.eligible(projected, {"schematic-desc"})
            settings = models.Settings(collections=frozenset({"schematic-desc"}))
            assert not vectors.scan(policy, db, settings)[1]
        assert not vectors.eligible(row, {"schematic-desc"})
        assert not vectors.eligible({**row, "schematic_notice": None}, {"schematic-desc"})
        for policy in (rejected, unreviewed):
            denied = serving_asset(policy, db, row)
            assert denied["availability"] == "reference_only" and denied["parse_status"] == "skipped"
            assert denied["distribution_notice"] == "source_only"
            assert "links" not in denied
    assert sync.refresh(rejected, folder)["blocked"]


def test_strictest_sheet_decision_and_issuance_guard():
    decisions = {digest("a"): "approved", digest("b"): "intranet_only", digest("c"): "source_only"}
    review = Review(decisions)
    asset = {"sha256": digest("derived"), "schematic_sources": [{"role": "pdf", "sha256": digest("a")}]}
    assert review.project(asset) == asset
    asset["schematic_sources"].append({"role": "pdf", "sha256": digest("b")})
    assert review.project(asset)["distribution_notice"] == "intranet_only"
    asset["schematic_sources"].append({"role": "pdf", "sha256": digest("c")})
    assert review.project(asset)["distribution_notice"] == "source_only"
    with pytest.raises(HTTPException):
        metadata("products-docs", "test", {"path": "a.md", "schematic_notice": "intranet_only"})


def test_repeat_increment_and_projection(store, admin, tmp_path):
    install(store, tmp_path)
    a = build(tmp_path, "a")
    b = build(tmp_path, "b")
    assert load_bundle(a) == load_bundle(b)
    _, proofs, _ = load_bundle(a)
    proof = proofs[PATH][1]
    assert proof["derived"]["components"][0]["nc_marker"]
    assert proof["derived"]["facts"][1]["confidence"] == "uncertain"
    assert proof["protocols"] == {PROTOCOL: digest("## 总线\n待确认。")}
    md = render_page(proof).decode()
    assert "address=0x66" not in md and "旧问题" not in md and "https://" not in md
    assert "待核" in md and "XYZ123" in md and "population=NC" in md and "已停产" in md
    preview = sync.refresh(store, a)
    assert preview["records"][0]["skus"] == ["X001-V1B"]
    assert preview["review"] == [["Test.md", "protocol_missing", PROTOCOL]]
    assert apply(store, a)["published"] == 1
    assert apply(store, b)["published"] == 0
    with pytest.raises(HTTPException):
        sync.refresh(store, b, expected=preview["preview_sha256"])
    assert worker.run(store, once=True)["ready"] == 2
    with store.connect() as db:
        row = as_asset(db.execute(ASSET + "AND d.collection='schematic-desc'").fetchone())
        assert row["sku"] == PAGE["sku"] and row["evidence_sha256"] == digest(BODY)
        assert row["evidence_line"] == 4 and row["is_current"] is False
    (tmp_path / PROTOCOL).write_text("New register")
    assert apply(store, build(tmp_path, "c"))["published"] == 1
    (tmp_path / "eol.json").write_text('{"EOL":[]}')
    assert apply(store, build(tmp_path, "d"))["published"] == 1


@pytest.mark.parametrize("option", ["foreign", "wrong_role", "bad_bytes", "bad_bundle", "new_url"])
def test_stops_before_writes(store, admin, tmp_path, option):
    art = install(
        store,
        tmp_path,
        role="gallery" if option == "wrong_role" else "schematic",
        foreign=option == "foreign",
    )
    a = build(tmp_path, "a")
    if option == "bad_bytes":
        blob_path(store, art.sha256).chmod(0o600)
        blob_path(store, art.sha256).write_bytes(b"changed")
    if option == "bad_bundle":
        next((a / "proofs").glob("*.json")).write_bytes(b"{}")
    with pytest.raises(HTTPException):
        if option == "new_url":
            build(tmp_path, "new", BODY.replace("V1B.png", "V2.png"))
        else:
            preview = sync.refresh(store, a)
            assert preview["blocked"] and not preview["preview_sha256"]
            sync.refresh(store, a, expected="incorrect")
    with store.connect() as db:
        assert not db.execute(ASSET + " AND d.collection='schematic-desc'").fetchone()


def test_same_url_and_bytes_required_across_revisions(store, admin, tmp_path):
    install(store, tmp_path)
    first = build(tmp_path, "a")
    apply(store, first)
    body = "Description refresh\n" + BODY
    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "owner",
            {**PAGE, "source": SOURCES[0], "source_rev": "2" * 40, "role": "guide", "locale": "zh_CN"},
            stage(store, PATH, body.encode()),
            expected=1,
        )
    assert sync.refresh(store, first)["blocked"]
    report = apply(store, build(tmp_path, "new", body))
    assert report["counts"]["reused_artwork"] == 1
    assert report["published"] == 1


def test_current_conflict_and_stale_review_are_different(store, admin, tmp_path):
    """A printed discrepancy stays uncertain. Superseded questions have no searchable row."""
    install(store, tmp_path)
    source = tmp_path / "briefs/Test.md"
    source.write_text(
        source.read_text()
        .replace("引脚地址待核。", "U7 图示 MIC123，正文 MIC124，装配待确认。")
        .replace("规格表过期", "产品说明写两个地址 0x24 和 0x2F")
    )
    bundle = build(tmp_path, "verified")
    record = load_bundle(bundle)[1][PATH][1]
    text = render_page(record).decode()
    assert "0x2F" in record["input"] and "0x2F" not in text
    main, review = text.split("## 待确认事项")
    assert "MIC123" not in main and "MIC123" in review and "MIC124" in review
    assert apply(store, bundle)["published"] == 1


def test_missing_native_supplement_invalidates_overlay(store, admin, tmp_path):
    install(store, tmp_path)
    build(tmp_path, "baseline")
    folder = tmp_path / "new"
    (folder / "generated_docs").mkdir(parents=True)
    (folder / "generated_docs/Test.md").write_text((tmp_path / "briefs/Test.md").read_text())
    with pytest.raises(HTTPException, match="paired native"):
        prepare(
            tmp_path / "out",
            tmp_path / "static/zh_CN",
            tmp_path / "briefs",
            tmp_path,
            tmp_path / "eol.json",
            supplement=folder,
        )


def test_quarantines_unknown_sources_and_unverified_origin(store, admin, tmp_path):
    install(store, tmp_path)
    source = (tmp_path / "briefs/Test.md").read_text()
    for name, text in {
        "Other": source.replace("X001", "X002"),
        "Implicit": source.replace("Test 原理图", "Test (coming soon) 原理图"),
        "Bare": "# Legacy metadata only",
        "Duplicate": source,
    }.items():
        (tmp_path / "briefs" / (name + ".md")).write_text(text)
    bundle = build(tmp_path, "four")
    manifest, proofs, _ = load_bundle(bundle)
    assert set(proofs) == {PATH}
    assert {r["reason"] for r in manifest["review"]} == {
        "no_authorized_product",
        "preview_or_obsolete_status",
        "legacy_no_provenance",
        "duplicate_owner",
    }
    assert apply(store, bundle)["published"] == 1


def test_unknown_page_cannot_be_promoted(store, admin, tmp_path):
    install(store, tmp_path)
    f = tmp_path / "briefs/Test.md"
    f.write_text(f.read_text().replace("第 1 页", "第 9 页"))
    with pytest.raises(HTTPException, match="Unbound schematic evidence"):
        build(tmp_path, "bad")


@pytest.mark.parametrize("mismatch", ["part", "parameter", "sku", "sheet", "confidence", "review"])
def test_paired_native_requires_matching_content(store, admin, tmp_path, mismatch):
    install(store, tmp_path)
    doc = load_bundle(build(tmp_path, "a"))[1][PATH][1]["derived"]
    fields = ("product_id", "product_name", "sku", "source_path", "source_sha256")
    native = {
        "schema_version": 1,
        "generator": "schematic_describer",
        "product": {f: doc[f] for f in fields},
        "schematic_assets": doc["schematic_assets"],
        "components": [dict(doc["components"][0])],
        "facts": [{**doc["facts"][0], "attributes": {"population": "NC"}}, doc["facts"][1]],
        "needs_review": [{"id": "check", "question": "旧问题", "reason": "规格表过期"}],
    }
    _check_native(doc, native)
    if mismatch == "part":
        native["components"][0]["part_number"] = "OTHER"
    elif mismatch == "parameter":
        native["facts"][0]["attributes"]["population"] = "present"
    elif mismatch == "sku":
        native["product"]["sku"] = "X002"
    elif mismatch == "confidence":
        native["facts"][0]["confidence"] = "unknown"
    elif mismatch == "review":
        native["needs_review"][0]["reason"] = "wrong edition"
    else:
        native["components"][0]["evidence"] = []
    with pytest.raises(HTTPException, match="Facts disagree"):
        _check_native(doc, native)


@pytest.mark.parametrize("lost", ["document", "fts"])
def test_reconcile_only_requeues_missing_index_rows(store, admin, tmp_path, lost):
    from kb import knowledge

    install(store, tmp_path)
    folder = build(tmp_path, "verify")
    apply(store, folder)
    worker.run(store, once=True)
    healthy = sync.verify(store, folder)
    assert healthy["verified"] == healthy["candidates"] == 1 and not healthy["missing"]
    assert healthy["skipped"] == 0
    assert healthy["records"][0]["drawings"][0]["revision"] == 1
    with store.connect(index=True) as db, transaction(db):
        sid = healthy["records"][0]["asset_id"]
        if lost == "document":
            knowledge.discard(db, sid)
        else:
            db.execute(
                "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)",
                (sid,),
            )
    failed = sync.verify(store, folder)
    assert failed["verified"] == 0 and failed["missing"] == [healthy["records"][0]["doc_id"]]
    with pytest.raises(HTTPException, match="inventory"):
        sync.verify(store, folder, repair=healthy["inventory_sha256"])
    assert sync.verify(store, folder, repair=failed["inventory_sha256"])["requeued"] == 1
    assert worker.run(store, once=True) == {"ready": 1}
    assert sync.verify(store, folder) == healthy


def test_do_not_requeue_when_search_rows_are_orphaned(store, admin, tmp_path):
    install(store, tmp_path)
    folder = build(tmp_path, "orphan")
    apply(store, folder)
    worker.run(store, once=True)
    sid = sync.verify(store, folder)["records"][0]["asset_id"]
    with store.connect(index=True) as db, transaction(db):
        db.execute("DELETE FROM chunks WHERE asset_id=?", (sid,))
    inventory = sync.verify(store, folder)
    with pytest.raises(HTTPException, match="Orphan search"):
        sync.verify(store, folder, repair=inventory["inventory_sha256"])


def test_processor_change_invalidates_only_bound_revisions(store, admin, tmp_path, monkeypatch):
    install(store, tmp_path)
    folder = build(tmp_path, "upgrade")
    assert apply(store, folder)["published"] == 1
    original = sync.refresh(store, folder)
    assert not original["changes"]
    monkeypatch.setattr(sync, "PROCESSOR", "next-renderer")
    with pytest.raises(HTTPException, match="stale"):
        sync.refresh(store, folder, expected=original["preview_sha256"])
    assert apply(store, folder)["published"] == 1
    assert not sync.refresh(store, folder)["changes"]
