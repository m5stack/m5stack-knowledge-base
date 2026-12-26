"""Product facts can identify a circuit only inside a pinned, searchable drawing."""

import pytest

from kb import knowledge, media, worker
from kb import pdf_components as binding
from tests import test_media_sync as sync

pytest_plugins = ("tests.test_pdf_queries",)


@pytest.fixture
def linked(client, key, store, monkeypatch, tmp_path):
    page = """# Point
## 规格参数
| 规格 | 参数 |
| --- | --- |
| IMU | PX3409 |
| 音频功放 | AZ3412 |
| QW3520 | USB 3.1 主控制器 |
## 原理图
[Point 主板原理图 PDF](board.pdf)
"""
    monkeypatch.setattr(sync, "PAGES", ["Cover", "U1 PX3409", "U2 AZ3412\nU3 QW3520"])
    folder = sync.bundle(tmp_path, monkeypatch, page)
    sync.sync_products(store, folder)
    sync.pack(folder, {"board.pdf": sync.pdf("board")})
    sync.apply(store, folder)
    worker.run(store, once=True)
    both = [media.PRODUCTS, media.DRAWINGS]
    full = key(scopes=["search", "text.read"], search_collections=both, text_collections=both)
    limited = key(scopes=["search"], search_collections=[media.DRAWINGS])

    def ask(q, *, owner=True, **params):
        result = client.post(
            sync.URL + "/search",
            headers=full if owner else limited,
            json={"retrieval": "local", "q": q, **params},
        )
        return result.raise_for_status().json()

    def read(cite):
        fields = ["asset_id", "doc_id", "revision"]
        if "page" in cite:
            fields.append("page")
        return (
            client.post(sync.URL + "/search", headers=full, json={"read": {k: cite[k] for k in fields}})
            .raise_for_status()
            .json()["read"]
        )

    return ask, read


def test_component_sheet_and_spec_are_independently_readable(linked):
    ask, read = linked
    for q, part, n in [
        ("Point 原理图的惯性传感器电路在哪页？", "PX3409", 2),
        ("Which page of the Point schematic shows the IMU?", "PX3409", 2),
        ("Point 的音频功放电路在原理图第几页？", "AZ3412", 3),
        ("Point 原理图中 USB 3 控制器在哪一页？", "QW3520", 3),
    ]:
        answer = ask(q)
        assert answer["outcome"] == "found", q
        (sheet,) = answer["results"]
        (fact,) = answer["identification"]
        assert sheet["review_required"] is True
        sc, fc = sheet["citation"], fact["citation"]
        assert sc["collection"] == media.DRAWINGS and sc["page"] == n
        assert fc["collection"] == media.PRODUCTS and fc["line_start"] > 0
        assert sc["sha256"] != fc["sha256"]
        assert part in sheet["snippet"] and part in fact["snippet"]
        assert part in read(sc)["text"] and part in read(fc)["text"]
        assert "links" not in sc and "links" not in fc


def test_component_lookup_never_relaxes_the_caller_or_phrase(linked):
    ask, _ = linked
    q = "Point 原理图 IMU 在哪页？"
    for result in [
        ask(q, owner=False),
        ask(q, collections=[media.DRAWINGS]),
        ask(q, filters={"kind": "schematic_pdf"}),
        ask("Point 原理图“IMU”在哪页？"),
        ask("Point 原理图 IMU 和无线充电在哪页？"),
        ask("Point 原理图第 2 页提到 IMU 吗？"),
        ask("Point 原理图版本 V8 的 IMU 在哪页？"),
        ask("Point 原理图 USB 3.2 控制器在哪页？"),
        ask("Point 原理图 USB 2 控制器在哪页？"),
    ]:
        assert result["outcome"] == "insufficient_evidence"
        assert not result.get("identification") and not result["results"]
    assert ask("Point 原理图上 PX3409 在哪页？", owner=False)["results"][0]["citation"]["page"] == 2


def _pair():
    product = {
        "collection": media.PRODUCTS,
        "product": "Scout7",
        "sku": "K700/K700-A",
        "asset_id": "product",
        "path": "Scout7.md",
        "source_rev": "1" * 40,
        "sha256": "a" * 64,
        "revision": 2,
        "current_revision": 2,
    }
    drawing = {
        "collection": media.DRAWINGS,
        "product": "Scout7",
        "sku": "K700-A",
        "asset_id": "board",
        "role": "mainboard",
        "source": "product-media",
        "evidence_collection": media.PRODUCTS,
        "evidence_path": product["path"],
        "evidence_source_rev": product["source_rev"],
        "evidence_sha256": product["sha256"],
        "evidence_line": 7,
        "revision": 1,
        "current_revision": 1,
    }
    return drawing, product


def test_evidence_owner_requires_the_exact_current_page_and_drawing():

    drawing, product = _pair()
    assert binding._parent([drawing], [product]) is product
    assert not binding._parent([drawing], [product, dict(product, asset_id="copy")])
    assert not binding._parent([drawing, dict(drawing, asset_id="other")], [product])
    base = dict(drawing, role="base", version="v2")
    assert binding._parent([drawing, base], [product]) is product
    assert not binding._parent([drawing, base], [dict(product, version="v2")])
    for change in (
        {"sku": "K700"},
        {"product": "Scout7-Lite"},
        {"path": "other.md"},
        {"source_rev": "2" * 40},
        {"sha256": "b" * 64},
        {"hardware_version": "v2"},
        {"current_revision": 3},
        {"collection": "private"},
    ):
        assert not binding._parent([drawing], [{**product, **change}])
    for change in (
        {"source": "upload"},
        {"evidence_path": "old.md"},
        {"evidence_collection": "private"},
        {"current_revision": 2},
        {"sku": "K700-B"},
        {"sku": "K700/K700-A/K700-B"},
        {"source_review": "model_conflict"},
        {"product_sources": [product]},
    ):
        assert not binding._parent([{**drawing, **change}], [product])


@pytest.mark.parametrize(
    "text",
    [
        "九轴 IMU 电路",
        "digital microphone",
        "数字麦克风",
        "USB 3.2 Gen 2 控制器",
        "扬声器功放和接口",
        "IMU PX3409",
        "IMU-V1B",
    ],
)
def test_narrow_component_labels_never_erase_qualifiers(text):

    assert not binding._target(text)


@pytest.mark.parametrize(
    "changes",
    [
        [{"origin": "comparison"}],
        [{"condition": "V1B"}],
        [{"value": "PX3409 / PX3419"}],
        [{"value": "可选 PX3409"}],
        [{"value": "不支持 PX3409"}],
        [{"value": "PX3409 DNP"}],
        [{"value": "PX3409"}, {"value": "PX3419"}],
        [{"value": "—", "attribute": "IMU (PX3409)"}],
    ],
)
def test_conditional_unpopulated_or_conflicting_products_do_not_supply_a_pin(monkeypatch, changes):

    drawing, product = _pair()
    facts = []
    for change in changes:
        fact = dict({"key": "imu", "attribute": "IMU", "value": "PX3409", "origin": "spec"}, **change)
        fact["snippet"] = fact["attribute"] + " | " + fact["value"]
        facts.append(fact)
    monkeypatch.setattr(knowledge, "_fact_results", lambda *a: (facts, False))
    assert binding.locate(None, [drawing], [product], "惯性传感器", 4) == ([], 0, [])


_MATRIX_REQUEST = "我想看 Scout7 的键盘矩阵和译码器，原理图应当翻到哪一页？"
_SYMBOL = (
    "A0 1 A1 2 A2 3 E1 4 E2 5 E3 6 Y7 7 GND 8\n"
    "Y6 9 Y5 10 Y4 11 Y3 12 Y2 13 Y1 14 Y0 15 VCC 16 U12 74HC138"
)
_KEYS = "\n".join(f"S{n} SW-PB" for n in range(1, 33))
_SCHEMATIC = {
    "source": "product-media",
    "collection": media.DRAWINGS,
    "kind": "schematic_pdf",
    "role": "mainboard",
}


@pytest.mark.parametrize(
    "q",
    [
        _MATRIX_REQUEST,
        _MATRIX_REQUEST.replace("译码器", "74HC138 译码器"),
        "Scout7 原理图的解码器和按键矩阵在哪一页？",
        "Which page of the Scout7 schematic shows the keyboard matrix and decoder?",
    ],
)
def test_matrix_requires_the_complete_decoder_and_switch_array_before_limiting(pages, q):
    add, ask = pages
    sheet = _SYMBOL + "\n\n" + ("C1 100nF GND\n" * 48) + "\n\n" + _KEYS
    board = add(
        "Main.pdf",
        [
            "键盘矩阵 译码器 解码器 按键矩阵 keyboard matrix decoder",
            _SYMBOL,
            _KEYS,
            _SYMBOL.replace("Y7", "XY7") + "\n" + _KEYS,
            _SYMBOL.replace("A1", "A10") + "\n" + _KEYS,
            _SYMBOL.replace("74HC138", "74HC1380") + "\n" + _KEYS,
            _SYMBOL + "\n" + "S5 SW-PB\n" * 64,
            sheet,
        ],
        **_SCHEMATIC,
    )
    other = add("Related.pdf", [sheet], product="Scout7 Plus", **_SCHEMATIC)
    result = ask(q, board, other)
    assert result["total"] == 1
    (hit,) = result["results"]
    assert hit["review_required"] and hit["snippet"] in sheet
    assert "74HC138" in hit["snippet"]
    assert hit["citation"]["page"] == 8 and hit["citation"]["asset_id"] == board["asset_id"]
    assert not result.get("identification")


def test_matrix_never_joins_boards_or_drops_a_model_or_condition(pages):
    add, ask = pages
    board = add("Decoder.pdf", [_SYMBOL], **_SCHEMATIC)
    base = add("Keys.pdf", [_KEYS], **{**_SCHEMATIC, "role": "base"})
    assert not ask(_MATRIX_REQUEST, board, base)["results"]
    guide = add("Full.pdf", [_SYMBOL + "\n" + _KEYS], aliases=["Pocket"], **_SCHEMATIC)
    for owner in (None, "", "  "):
        assert binding.matrix_pages(
            None,
            [{**guide, "product": owner}],
            "键盘矩阵和译码器",
            1,
            query=_MATRIX_REQUEST,
        ) == ([], 0)
    for label in ("Scout", "Scout7-Plus", "Scout7 v99", "Pocket", "K700", ""):
        assert not ask(_MATRIX_REQUEST.replace("Scout7", label), guide)["results"], label
    for target in (
        "键盘矩阵和译码器和天线",
        "键盘矩阵和未知译码器",
        "键盘矩阵和74HCT138译码器",
        "“键盘矩阵”和译码器",
    ):
        assert not ask(_MATRIX_REQUEST.replace("键盘矩阵和译码器", target), guide)["results"], target
    for changes in (
        {"source_review": "model_conflict"},
        {"current_revision": 2},
        {"source": "upload"},
        {"role": "block_diagram"},
    ):
        assert not ask(_MATRIX_REQUEST, {**guide, **changes})["results"]
