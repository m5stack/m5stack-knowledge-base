"""Product facts can identify a circuit only inside a pinned, searchable drawing."""

import pytest

from kb import knowledge, media, worker
from kb import pdf_components as binding
from tests import test_media_sync as sync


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
