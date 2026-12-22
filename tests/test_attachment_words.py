"""Portions of natural file requests must not relax identity or version checks."""

import pytest

from kb import attachment_words, catalog, media
from kb.app import create_app
from tests import test_media_sync as fixtures
from tests import test_unified as mixed
from tests.test_lan import HOST, session
from tests.test_unified import ask

site = mixed.site


def item(code, model, kind="datasheet", **kwargs):
    return {
        "collection": "datasheets" if kind == "datasheet" else "schematics",
        "source": "product-media",
        "asset_id": code,
        "product": model,
        "kind": kind,
        "role": "component",
        "sku": code,
        "path": f"{code}/part.pdf",
        "filename": "part.pdf",
        "availability": "available",
        **kwargs,
    }


def matches(rows, q, filters=None, *, indexed=True):
    names, raw = media.files(["datasheets", "schematics"], {"q": q, "filters": filters or {}}, False)
    visible = [r for r in rows if r["collection"] in names]
    return catalog.select_files(catalog.CatalogView(visible) if indexed else visible, raw)["results"]


def test_download_real_cited_files(store, admin, tmp_path, monkeypatch):
    source = (
        "# Point\n" + fixtures.CHIP + "[DC 插头规格](part.pdf)\n## 原理图\n[Point 主板](board.pdf)\n"
    )
    folder = fixtures.bundle(tmp_path, monkeypatch, source)
    fixtures.sync_products(store, folder)
    blobs = {name: fixtures.pdf(name) for name in ("Chip7.PDF", "part.pdf", "board.pdf")}
    fixtures.pack(folder, blobs)
    fixtures.apply(store, folder)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,datasheets,schematics")
    with session(create_app(store)) as http:
        for q, name, line in [
            ("求 Point 原理图 PDF。", "board.pdf", 6),
            ("Point 的 DC 插头规格书有下载地址吗？", "part.pdf", 4),
            ("Point の Chip7 データシートへのリンクはありますか？", "Chip7.PDF", 3),
        ]:
            files = ask(http, q=q)["files"]
            assert files["outcome"] == "found"
            [row] = files["results"]
            assert row["filename"] == name
            assert row["source_citation"]["line_start"] == line
            assert row["source_citation"]["sha256"] == fixtures.sha(source.encode())
            assert http.get(row["links"]["original"]).content == blobs[name]
            for opt in [
                {"collections": ["products-docs"]},
                {"filters": {"sku": "U1"}},
                {"filters": {"version": "v9.6"}},
            ]:
                assert not ask(http, q=q, **opt)["files"]["results"]


@pytest.mark.parametrize("indexed", [False, True])
def test_chip_binds_spelling_within_its_own_visible_owner(indexed):
    rows = [
        item("A4", "Unit Storm-Ⅳ", subject="XR76"),
        item("A3", "Unit Storm-Ⅲ", subject="XR76"),
        item("P1", "Unit Storm-Pro", subject="XR76"),
        item("A2", "Unit Storm", subject="XR76"),
    ]
    for q, code in [
        ("Storm-IV 上 XR76 的 datasheet", "A4"),
        ("Unit Storm Pro の XR76 データシートを探しています。", "P1"),
        ("Unit Storm の XR76 データシート", "A2"),
    ]:
        [r] = matches(rows, q, indexed=indexed)
        assert r["sku"] == code
        assert not matches([a for a in rows if a["sku"] != code], q, indexed=indexed)
        assert not matches(rows, q, {"sku": "X6"}, indexed=indexed)
        assert not matches(rows, q.replace("XR76", "XR7"), indexed=indexed)
        assert not matches(rows, q.replace("XR76", "XR76B"), indexed=indexed)
    for q in [
        "Hat Storm-IV 上 XR76 的 datasheet",
        "Storm-V 上 XR76 的 datasheet",
        "Storm-IV Pro 上 XR76 的 datasheet",
    ]:
        assert not matches(rows, q, indexed=indexed)


@pytest.mark.parametrize("indexed", [False, True])
def test_two_distinct_models_need_their_own_published_label(indexed):
    rows = [
        item("T1", "Sky", "schematic_pdf", role="mainboard", media={"label": "Sky"}),
        item("T2", "Sky", "schematic_pdf", role="base", media={"label": "Base Wing drawing"}),
        item("T3", "Base Wing", "schematic_pdf", role="base", media={"label": "Base Wing drawing"}),
    ]
    q = "Where can I download the Sky Base Wing schematic?"
    assert matches(rows, q, indexed=indexed) == [rows[1]]
    # A deduplicated drawing can have explicit page proofs instead of a
    # second copy in the catalog. Related names alone are not proof.
    shared = dict(rows[2], related_products=["Sky"])
    assert not matches([rows[0], shared], q, indexed=indexed)
    shared["drawing_sources"] = [{"product": "Sky", "sku": "T1"}, {"product": "Base Wing", "sku": "T3"}]
    assert matches([rows[0], shared], q, indexed=indexed) == [shared]
    for value in ["Base Wings", "Base Wing-Plus", None]:
        rows[1]["media"]["label"] = value
        assert not matches(rows, q, indexed=indexed)


def test_named_part_is_not_a_guess_from_a_filename():
    a = item(
        "T1",
        "Sky",
        "schematic_pdf",
        role="accessory",
        subject="Sky IMU",
        media={"label": "Sky IMU 原理图"},
    )
    b = item("T2", "Sky", "schematic_pdf", role="mainboard", subject="Sky")
    q = "Sky 的 IMU 单独有张原理图，能给我下载链接吗？"
    assert matches([a, b], q) == [a]
    chapter = item("H2", "Programming", subject="IMU", collection="uiflow2-docs")
    for indexed in (True, False):
        assert matches([a, b, chapter], q, indexed=indexed) == [a]
    assert matches([a, b], "求 Sky 主板原理图") == [b]
    assert not matches([a, b], q.replace("IMU", "IMU-R"))
    a["media"]["label"] = "Sky daughterboard"
    a["filename"] = "IMU.pdf"
    assert not matches([a, b], q)
    assert matches([dict(b, product="Unit IMU")], "求 Unit IMU 原理图")


def test_chip_protocol_spec_has_a_title_and_owner():
    row = item("T1", "Unit Star v2.1", subject="ZNN 卫星接收机协议规范")
    q = "Unit Star v2.1 页里的 ZNN 协议规范 PDF 在哪？"
    assert matches([row], q) == [row]
    for bad in ("v2.0", "v2.10", "v4.3"):
        assert not matches([row], q.replace("v2.1", bad))
    assert not matches([row], q.replace("ZNN", "ZNN2"))
    assert not attachment_words.component_sheet("Unit Star v2.1 UART 协议 PDF")


def test_interface_sheet_cannot_turn_into_the_wrong_document():
    row = item("T1", "Sky6", subject="AC923 触控 IC 的接口协议")
    q = "Sky6 のタッチ IC AC923 のインターフェース仕様書を探しています。"
    assert matches([row], q) == [row]
    assert not matches([dict(row, subject="AC923 触控 IC")], q)
    assert not matches([row], q.replace("AC923", "AC9231"))


@pytest.mark.parametrize(
    "text",
    [
        "Sky6 の AC923 仕様書に書かれた電圧は何ですか？",
        "Sky6 の AC923 のセンサー仕様書をください",
        "Sky6 の AC923 データシートの 2 ページ",
        "路由器第 2 页协议规范 PDF 的波特率是多少？",
        "Sky6 手册下载地址怎么改",
    ],
)
def test_not_a_datasheet(text):
    assert attachment_words.component_sheet(text) is None


def test_language_preserves_uninterpreted_constraints():
    assert "地址" in attachment_words.delivery("第 5 页 I2C 地址")
    assert "v3.2" in attachment_words.delivery("我在画外壳，Sky6 v3.2 尺寸图在哪下？")
    assert "型号不明" in attachment_words.delivery("型号不明，Sky6 尺寸图在哪下？")
    assert "旧版" in attachment_words.delivery("求旧版 Sky6 原理图")


@pytest.mark.parametrize(
    "q,selection,history,expected",
    [
        ("Sky 尺寸图", None, False, 1),
        ("Sky 尺寸图", "one", False, 1),
        ("Sky 尺寸图", "list", False, 2),
        ("Sky 尺寸图", None, True, 2),
        ("Sky 所有尺寸图", None, False, 2),
    ],
)
def test_prefer_one_pdf_for_a_specific_drawing(q, selection, history, expected):
    from types import SimpleNamespace

    common = {
        "source": "product-media",
        "role": "dimension",
        "sku": "Z5",
        "product": "Sky",
        "evidence_path": "unit/Sky.md",
        "evidence_sha256": "4" * 64,
        "evidence_source_rev": "5" * 40,
        "availability": "available",
    }
    doc = dict(common, collection=media.PDFS, filename="d.pdf", media={"pages": 1}, evidence_line=8)
    picture = dict(common, collection=media.IMAGES, filename="d_page_01.png", evidence_line=10)
    query = SimpleNamespace(q=q, selection=selection, include_history=history)

    def check(change):
        result = {"results": [picture | change, doc]}
        media.prefer_dimension_pdf(result, query)
        return result["results"]

    assert check({}) == ([doc] if expected == 1 else [picture, doc])
    for change in (
        {"filename": "d_page_02.png"},
        {"evidence_line": 19},
        {"sku": "Z5B"},
        {"version": "v2"},
        {"distribution_notice": "intranet_only"},
        {"evidence_sha256": "6" * 64},
        {"availability": "reference_only"},
    ):
        assert len(check(change)) == 2


@pytest.mark.parametrize("q", ["Sky 的电池报告有附件吗？", "Sky 资料有附件可下载？"])
def test_attachment_query_without_a_file_is_not_an_answer(site, q):
    answer = ask(site, q=q)
    assert answer["files"]["outcome"] == "not_found" and not answer["files"]["results"]


@pytest.mark.parametrize("term", ["T058", "U211", "K014", "Mini", "Pro", "V3", "Lite", "XL"])
def test_unknown_skus_and_editions_are_not_named_subcircuits(term):
    label = "Sky " + term + " board"
    a = item("T057", "Sky", "schematic_pdf", role="accessory", subject=label, media={"label": label})
    assert not matches([a], "求 Sky " + term + " 原理图")
