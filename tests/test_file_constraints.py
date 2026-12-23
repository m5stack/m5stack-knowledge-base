"""An explicit file condition belongs to the same request, on both transports."""

import pytest

from kb import file_constraints as clauses
from kb import media, unified
from kb.app import create_app
from kb.db import transaction
from kb.files import FileQuery
from kb.originals import publish, stage
from tests import test_media_sync as fixtures
from tests.test_lan import HOST, session
from tests.test_unified import ask


@pytest.mark.parametrize(
    ("q", "required"),
    [
        ("请给我 Point 的原理图 PDF，只要 v1.2", {"version": "v1.2"}),
        ("版本 1.2；给我 Point 的原理图 PDF", {"version": "1.2"}),
        ("Point 的原理图 PDF。必须是 v1.2，没有就不发。", {"version": "v1.2"}),
        ("Point の回路図 PDF、v1.2 だけ", {"version": "v1.2"}),
        ("Send me the schematic PDF for Point, version v1.2.", {"version": "v1.2"}),
        ("Only version v1.2, send me the schematic PDF for Point.", {"version": "v1.2"}),
        ("Give me a schematic PDF for Point; require v1.2.", {"version": "v1.2"}),
        ("给我 Point 原理图，硬件版本 v1.2", {"hardware_version": "v1.2"}),
        ("Point 原理图，仅限 SKU T1 的，版本 v1.2", {"sku": "T1", "version": "v1.2"}),
        ("SKU T1 only, Send me schematic drawings of Point", {"sku": "T1"}),
        ("Point 的第1张产品图，WEBP 格式", {"ext": "webp"}),
        ("PNG only, send me the pictures of Point.", {"ext": "png"}),
    ],
)
def test_positive_limits_both_orders(q, required):
    assert unified._pair(q) is None
    clause = clauses.parse(q)
    assert clause.include == required
    new = clause.bind(FileQuery(q=q, filters={"product": "Point"}))
    assert new.filters == {"product": "Point", **required}
    assert "Point" in new.q


@pytest.mark.parametrize(
    "tail",
    [
        "不要 v1.2 版",
        "excluding version v1.2",
        "不要 T1 的",
        "except for SKU T1",
        "不要 PDF",
        "anything except PDF",
        "如果只有 PDF 就不用发。",
    ],
)
def test_exclusions_require_positive_evidence_of_alternative(tail):
    q = "Send me the schematic PDF for Point, " + tail
    rule = clauses.parse(q)
    assert rule and rule.exclude
    assert not rule.accepts({"version": "v1.2", "sku": "T1", "ext": "pdf"})
    assert not rule.accepts({})
    assert rule.accepts({"version": "v1.0", "sku": "T2", "ext": "png"})
    assert unified._pair(q) is None


@pytest.mark.parametrize(
    "q",
    [
        "给我 Point 的原理图 PDF，它支持哪些开发平台？",
        "Point 的电源电压是多少？给我原理图 PDF",
        "Point 的第几张图里有指示灯？",
        "我在找资料，Point 的固件怎么升级？",
        "Point の回路図 PDF はありますか？",
        "Point v2.1 用的 XYZ9876，能给我芯片资料 PDF 吗？",
        "Point 主板原理图，不要扩展板",
        "另外一个型号的重量，给我 Point 结构文件",
        "Give me the schematic PDF for Point, what is the display size?",
    ],
)
def test_do_not_consume_an_independent_question(q):
    assert not clauses.parse(q)


def test_apply_filters_before_download_and_keep_order(store, admin, tmp_path, monkeypatch):
    text = fixtures.PHOTO.replace("![Face](board.jpg)", "![First](z.png)\n![Next](a.png)")
    text += "## 原理图\n[Board](main_v1.2.pdf)\n"
    directory = fixtures.bundle(tmp_path, monkeypatch, text)
    fixtures.sync_products(store, directory)
    circuit = fixtures.pdf("Point")
    fixtures.pack(
        directory, {"z.png": fixtures.png(), "a.png": fixtures.png(2), "main_v1.2.pdf": circuit}
    )
    fixtures.apply(store, directory)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{media.PRODUCTS},{media.DRAWINGS},{media.IMAGES}")
    with session(create_app(store)) as http:
        request = "给我 Point 的原理图 PDF"
        for q in [
            request + "，只要 v1.2",
            "只要 SKU T1 的，" + request,
            request + "，不要 v1.3",
            "Point の回路図 PDF、v1.2 だけ",
            "Only version 1.2, send me the schematic PDF for Point.",
        ]:
            data = ask(http, q=q)
            [doc] = data["files"]["results"]
            assert doc["version"] == "v1.2"
            assert http.get(doc["links"]["original"]).content == circuit
        for q in [
            request + "，只要 v1.3",
            request + "，只要 v1.3，它支持哪些开发平台？",
            request + "，只要 v1.3，明天要用",
            request + "，只接受 V1.3",
            request + "，我只需要 V1.3",
            request + "，不要 v1.2 这个版本",
            request + "，V1.3以上",
            request + "，硬件版本只能是 v8.9.7",
            request + "。不要旧版本。只要 v8.9.7",
            request + "，只要 v1.2，必须是 v2.1",
            request + "，不要 v1.2 版",
            request + "，不要 T1 的",
            request + "，不要 PDF",
            request + "，只要 PNG 格式",
            request + "，必须是 v1.3，没有就不发。",
            "只要 SKU Z9 的，" + request,
            "Only version v1.3, send me the schematic PDF for Point.",
            "给我 Point 产品相册，第三张",
            "给我 Point 的第1张产品图，只要第二张",
            "给我 Point 产品相册，只要第二张，只要第三张",
        ]:
            for args in ({}, {"mode": "files"}):
                assert not ask(http, q=q, **args)["files"]["results"]
        assert not ask(http, q=request + "，只要 v1.2", filters={"version": "v1.3"})["files"]["results"]
        [image] = ask(http, q="给我 Point 产品相册，只要第二张，不要其他图。")["files"]["results"]
        assert http.get(image["links"]["original"]).content == fixtures.png(2)
        assert ask(http, q=request + "，它支持哪些开发平台？")["files"]["results"]
        paired = ask(http, q=request + "，只要 v1.2，它支持哪些开发平台？")
        assert paired["files"]["results"][0]["version"] == "v1.2"
        assert "index_generation" in paired and paired["retrieval"]["reason"] != "files"


@pytest.fixture
def drawings(store, client, key):
    with store.connect() as db, transaction(db):
        for version in ("v1.1", "v1.2"):
            path = f"Point-{version}.pdf"
            meta = {
                "path": path,
                "version": version,
                "product": "Point",
                "sku": "T1",
                "kind": "schematic_pdf",
                "role": "mainboard",
            }
            publish(db, "schematics", path, meta, stage(store, path, fixtures.pdf(version)))
    client.headers.update(key(scopes=["files.read"], files_collections=["schematics"]))
    return client


def test_version_exclusion_precedes_file_ambiguity(drawings):
    for tail, outcome in (("", "ambiguous"), ("，不要 v1.2", "found"), ("，只要 v1.1", "found")):
        result = (
            drawings.post(
                "/api/v1/search",
                json={
                    "q": "给我 Point 的原理图 PDF" + tail,
                    "mode": "files",
                },
            )
            .raise_for_status()
            .json()["files"]
        )
        assert result["outcome"] == outcome
        if tail:
            (doc,) = result["results"]
            assert doc["version"] == "v1.1" and "clarification" not in result
            assert drawings.get(doc["links"]["original"]).is_success
        else:
            assert all("links" not in row for row in result["results"])


def test_file_cursor_rechecks_declared_content_branch(drawings, key):
    files = {"q": "Point 原理图", "collections": ["schematics"], "selection": "list", "limit": 1}

    def post(**args):
        return drawings.post("/api/v1/search", json=args)

    for authorized in (False, True):
        if authorized:
            drawings.headers.update(
                key(
                    scopes=["files.read", "search"],
                    files_collections=["schematics"],
                    search_collections=["products-docs"],
                )
            )
        cursor = post(mode="files", **files).json()["files"]["next_cursor"]
        assert cursor
        args = {"q": "Board Seven 重量", "collections": ["products-docs"]}
        for plan in (files, {**files, "cursor": cursor}):
            assert post(**args, files=plan).status_code == (200 if authorized else 403)
            if authorized:
                assert post(**args, files=plan, related=True, include_history=True).status_code == 400
                assert post(**args, files=plan, filters={"invalid": "x"}).status_code == 400
