"""Drawing requests through the public search surface and original-byte endpoint."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from kb import catalog, media, unified, worker
from kb.app import create_app
from kb.client import fetch_original, query
from kb.db import transaction
from kb.originals import metadata, publish, stage
from kb.pdf_review import Review
from ops.product_media import sha
from tests import test_media_sync as sync
from tests.test_catalog import record
from tests.test_center_api import tool
from tests.test_drawing_search import publish as drawings
from tests.test_drawing_search import search

DESC = "schematic-desc"


def ask(client, auth, q, **kwargs):
    response = client.post(
        "/api/v1/search", headers=auth, json={"q": q, "retrieval": "local", **kwargs}
    )
    return response.raise_for_status().json()


def describe(store, art, role, *, sku="K961", notice=None):
    page = next(a for a in sync.current(store, media.PRODUCTS) if a["product"] == "Point")
    digest = sha(art)
    path = "static/zh_CN/schematic/Point.md"
    attrs = {
        "path": path,
        "product": page["product"],
        "sku": page["sku"],
        "source": "M5Stack schematic-desc",
        "source_rev": "d" * 64,
        "role": "schematic-description",
        "schematic_skus": [sku],
        "schematic_notice": notice,
        "schematic_sources": [{"role": role, "pages": [1], "sha256": digest}],
        "evidence_collection": media.PRODUCTS,
        "evidence_path": page["path"],
        "evidence_sha256": page["sha256"],
        "evidence_line": 3,
        "evidence_source_rev": page["source_rev"],
    }
    body = f"""# Point 原理图描述

## 主要器件
| 位号 | 型号 | 作用 | 证据 |
| --- | --- | --- | --- |
| U2 | XYZ123 | 模数转换 ADC | 图 {digest[:12]} / 第 1 页 / U2 |
"""
    with store.connect() as db, transaction(db):
        publish(db, DESC, "sheet", metadata(DESC, "sheet", attrs), stage(store, path, body.encode()))
    assert worker.run(store, once=True)["ready"] == 1


def test_image_originals_and_formats(store, client, key, tmp_path, monkeypatch):
    page = """# Point
## 原理图
![Point](z.png)
![Point](a.png)
![Block Diagram](block.png)
Board diagram.
"""
    originals = {"z.png": sync.png(), "a.png": sync.png(2), "block.png": sync.png(3)}
    auth = drawings(store, key, tmp_path, monkeypatch, page, originals, sku="K961")
    for q in ("K961 原理图", "Point schematic", "请给我 Point 的电路图原件"):
        result = search(client, auth, q)
        assert result["outcome"] == "found", (q, result)
        assert [r["filename"] for r in result["results"]] == ["z.png", "a.png"]
        for item in result["results"]:
            assert (
                client.get(item["links"]["original"], headers=auth).content
                == originals[item["filename"]]
            )
    for q in ("K961 原理图 PDF", "Point 原理图 v9.9", "K961-V2 原理图", "Point 原理图源文件"):
        assert search(client, auth, q)["outcome"] == "not_found", q
    assert search(client, auth, "K961 原理图", filters={"ext": "pdf"})["outcome"] == "not_found"
    assert search(client, auth, "K961 原理图", selection="one")["outcome"] == "ambiguous"
    describe(store, originals["a.png"], "image")
    grant = key(
        scopes=["search", "files.read"],
        search_collections=[DESC, media.PRODUCTS],
        files_collections=[media.IMAGES],
    )
    q = "Point 原理图中 U2 是什么型号？"
    cite = ask(client, grant, q)["results"][0]["citation"]
    (ref,) = cite["drawing_references"]
    assert ref["role"] == "image" and ref["filename"] == "a.png"
    assert client.get(ref["links"]["original"], headers=grant).content == originals["a.png"]
    for other in [
        ask(client, grant, q, collections=[DESC]),
        ask(client, key(scopes=["search"], search_collections=[DESC]), q),
    ]:
        [ref] = other["results"][0]["citation"]["drawing_references"]
        assert set(ref) == {"role", "sha256", "page"}


def test_mixed_question_links_the_cited_original_only(store, client, key, tmp_path, monkeypatch):
    page = """# Point
## 原理图
[Point 主板原理图 PDF](main.pdf)
[Point 底座原理图 PDF](base.pdf)
![Point](main_page_01.png)
"""
    originals = {
        "base.pdf": sync.pdf("base"),
        "main.pdf": sync.pdf("main"),
        "main_page_01.png": sync.png(),
    }
    drawings(store, key, tmp_path, monkeypatch, page, originals, sku="K961")
    describe(store, originals["main.pdf"], "pdf")
    grant = key(
        scopes=["search", "files.read", "text.read"],
        search_collections=[DESC, media.PRODUCTS],
        text_collections=[DESC, media.PRODUCTS],
        files_collections=[media.DRAWINGS, media.IMAGES, DESC],
    )
    client.headers.update(grant)
    plain = search(client, grant, "Point 原理图")
    assert plain["outcome"] == "ambiguous" and len(plain["results"]) == 2
    assert all("links" not in row for row in plain["results"])
    for q in (
        "Point U2 的 ADC 型号是什么？请同时给我原理图 PDF。",
        "Point K961 原理图上的 U2 是什么？给我对应的原理图 PDF 和页码。",
        "给我 K961 的原理图 PDF，U2 的 ADC 型号是什么？",
        "给我 Point 的原理图 PDF，仅限 SKU K961，U2 的 ADC 型号是什么？",
        "Point U2 型号是什么，给我原理图，只要 PDF",
    ):
        result = ask(client, grant, q)
        assert result == tool(client, "search", q=q, retrieval="local")
        assert result["outcome"] == result["files"]["outcome"] == "found", result
        (sheet,) = result["files"]["results"]
        assert sheet["filename"] == "main.pdf"
        (ref,) = result["results"][0]["citation"]["drawing_references"]
        assert ref["page"] == 1
        assert ref["asset_id"] == sheet["asset_id"]
        assert client.get(ref["links"]["original"]).content == originals["main.pdf"]
        report = query.content(client, query.parse([q, "--retrieval", "local"]))
        assert report["files"]["results"][0]["asset_id"] == ref["asset_id"]
        assert report["results"][0]["citation"]["drawing_references"][0]["sha256"] == ref["sha256"]
    for q in (
        "Point v9.9 U2 型号是什么？请给我 Point 原理图",
        "Point K961-V9 U2 型号是什么？请给我 Point 原理图",
        "Point U2 型号是什么？请给我 Point 硬件版本 v9.9 原理图",
        "请给我 Point 原理图，仅限 SKU K961-V9，U2 型号是什么？",
        "Point U2 型号是什么，请给我原理图，只要 v9.9",
    ):
        result = ask(client, grant, q)
        assert not result["files"]["results"], (q, result)
        assert not any(i["citation"].get("drawing_references") for i in result["results"]), q
    fixed = ask(client, grant, "Point U2 型号是什么？", files={"q": "Point 底座原理图"})
    assert fixed["files"]["results"][0]["filename"] == "base.pdf"
    item = search(client, grant, "Point.md", mode="files", collections=[DESC])["results"][0]
    assert "schematic_sources" not in item and item["schematic_skus"] == ["K961"]


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("main_sch_02.png", "found"),
        ("main_sch_03.png", "ambiguous"),
        ("other_page_01.png", "ambiguous"),
    ],
)
def test_numbered_image_selects_only_its_own_pdf(
    store, client, key, tmp_path, monkeypatch, image, expected
):
    page = f"""# Point
## 原理图
[Point 主板原理图 PDF](main.pdf)
[Point 底座原理图 PDF](base.pdf)
![Point]({image})
"""
    originals = {"base.pdf": sync.pdf("base"), "main.pdf": sync.pdf("main"), image: sync.png()}
    drawings(store, key, tmp_path, monkeypatch, page, originals, sku="K961")
    describe(store, originals[image], "image")
    for allowed in [[media.DRAWINGS, media.IMAGES], [media.DRAWINGS]]:
        grant = key(
            scopes=["search", "files.read"],
            search_collections=[DESC, media.PRODUCTS],
            files_collections=allowed,
        )
        result = ask(client, grant, "Point U2 型号是什么？请同时给我原理图 PDF。")
        (ref,) = result["results"][0]["citation"]["drawing_references"]
        assert ref["role"] == "image"
        files = result["files"]
        assert files["outcome"] == (expected if media.IMAGES in allowed else "ambiguous")
        if files["outcome"] == "found":
            (pdf,) = files["results"]
            assert ref["filename"] == image and pdf["filename"] == "main.pdf"
            assert client.get(pdf["links"]["original"], headers=grant).content == originals["main.pdf"]


def test_restricted_drawings_keep_their_notices(store, key, tmp_path, monkeypatch):
    data = sync.pdf("restricted")
    drawings(
        store,
        key,
        tmp_path,
        monkeypatch,
        "# Point\n## 原理图\n[Point 原理图 PDF](main.pdf)\n",
        {"main.pdf": data},
        sku="K961",
    )
    describe(store, data, "pdf", notice="intranet_only")
    grant = key(
        scopes=["search", "files.read"],
        search_collections=[DESC, media.PRODUCTS],
        files_collections=[media.DRAWINGS, DESC],
    )
    q = "Point 原理图中 U2 是什么型号？"
    reviewed = replace(store, pdf_review=Review({sha(data): "intranet_only"}))
    with TestClient(create_app(reviewed), headers=grant) as client:
        row = tool(client, "search", q=q, retrieval="local", detail="compact")["results"][0]
        cite = query.evidence(row)["citation"]
        (ref,) = cite["drawing_references"]
        assert ref["distribution_notice"] == cite["distribution_notice"] == "intranet_only"
        assert "links" not in ref
        detail = tool(client, "get_original_file", asset_id=cite["asset_id"])
        assert "schematic_notice" not in detail and "schematic_sources" not in detail
        assert detail["distribution_notice"] == "intranet_only"
        assert detail["schematic_skus"] == ["K961"]
        for pin in [ref, cite]:
            reply = client.get(f"/api/v1/files/{pin['asset_id']}/original").raise_for_status()
            assert reply.headers["X-KB-Distribution-Notice"] == "intranet_only"
        row["citation"]["drawing_references"][0]["links"] = {"original": "other"}
        with pytest.raises(fetch_original.Failure):
            query.evidence(row)
    blocked = replace(store, pdf_review=Review({sha(data): "source_only"}))
    with TestClient(create_app(blocked), headers=grant) as client:
        assert not ask(client, grant, q)["results"]
        for pin in [ref, cite]:
            reply = client.get(f"/api/v1/files/{pin['asset_id']}/original")
            assert reply.status_code == 410


def test_client_retains_sheet_scope_and_discontinuation(store, client, key):
    from tests.test_schematic_evidence import add_bundle

    add_bundle(store, sku="K961/K961-V1", scoped="K961", eol=True)
    client.headers.update(key(scopes=["search"], search_collections=[DESC, media.PRODUCTS]))
    q = "K961 原理图中 U12 和产品页麦克风型号一致吗？"
    row = tool(client, "search", q=q, retrieval="local", detail="compact")["results"][0]
    citation = query.evidence(row)["citation"]
    assert citation["sha256"] == row["citation"]["sha256"]
    assert citation["schematic_skus"] == ["K961"]
    assert "K961-V1" in citation["edition_notice"]
    assert citation["lifecycle_notice"] == "EOL" and citation["is_current"] is False
    row["citation"]["is_current"] = True
    with pytest.raises(fetch_original.Failure):
        query.evidence(row)


def test_version_scope_survives_a_description_only_grant(store, client, key):
    from tests.test_schematic_evidence import add_bundle

    add_bundle(store, sku="K961/K961-V1", scoped="K961")
    grant = key(
        scopes=["search", "files.read"], search_collections=[DESC], files_collections=[media.DRAWINGS]
    )
    q = "Lab Board 的 U12 型号是什么？请给我 K961-V1 的原理图 PDF。"
    result = ask(client, grant, q)
    assert result["files"]["resolved_filters"]["sku"] == "K961-V1"
    assert not result["results"]


def test_current_and_joint_drawings_are_bound_to_named_owners():
    assert unified._file_request("Arduino Demo N1 原理图")
    board = record(
        "new",
        product="Demo Unit",
        sku="K771-V1",
        media={"legacy": False},
        source="product-media",
        hardware_version="v1.0",
    )
    legacy = dict(
        board,
        asset_id="old",
        sku="K771",
        path="old.pdf",
        hardware_version=None,
        media={"legacy": True},
        version="v0.6",
    )
    expansion = dict(board, asset_id="extra", role="expansion", path="chip.pdf", subject="CHIP")
    dock = record("dock", role="base", product="Base Dock", subject="Base Dock", sku="M812")
    rows = catalog.CatalogView([board, legacy, expansion, dock])

    def get(q, **extra):
        return catalog.select_files(rows, {"q": q, **extra})

    assert get("Demo_Unit 原理图")["results"] == [board]
    assert get("K771 原理图")["results"] == [legacy]
    assert get("Demo Unit v0.6 原理图")["results"] == [legacy]
    assert not get("K771-V1 v0.6 原理图")["results"]
    assert not get("Demo 原理图")["results"]
    assert {r["asset_id"] for r in get("K771-V1 全部原理图")["results"]} == {"new", "extra"}
    q = "K771-V1 原理图和 Base Dock 原理图"
    assert get(q)["results"] == [board, dock]
    assert get(q)["outcome"] == "found"
    assert get(q, selection="one")["outcome"] == "ambiguous"
    assert get(q, filters={"sku": "M812"})["outcome"] == "ambiguous"


def test_unsolved_question_can_cite_one_drawing_without_claiming_an_answer(
    store, client, key, tmp_path, monkeypatch
):
    page = "# Point\n## 原理图\n[Point 主板原理图 PDF](point.pdf)\n"
    drawings(store, key, tmp_path, monkeypatch, page, {"point.pdf": sync.pdf("main")}, sku="K961")
    grant = key(
        scopes=["search", "files.read"],
        search_collections=[media.PRODUCTS],
        files_collections=[media.DRAWINGS],
    )
    q = "According to the Point schematic, which GPIO is WIRE_SENSE connected to and what does that signal control?"
    r = ask(client, grant, q)
    assert r["outcome"] == "insufficient_evidence" and not r["results"], r
    assert r["evidence_scope"] == "schematic_reference"
    assert r["files"]["results"][0]["filename"] == "point.pdf"
    for suffix in (
        " v9.9",
        " K961-V9",
        " for U992",
        " excluding the PDF",
        " on the base",
        " revision 2",
    ):
        assert ask(client, grant, q + suffix).get("evidence_scope") != "schematic_reference"
    assert "files" not in ask(client, key(scopes=["search"], search_collections=[media.PRODUCTS]), q)
