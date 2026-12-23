"""Synthetic, non-benchmark questions exercise the independent local retrieval layer."""

import io
import sqlite3

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kb import knowledge
from kb.parsers import MAX_SNIPPET


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    try:
        yield db
    finally:
        db.close()


def doc(sid="a", model="Scout7", **changes):
    return {
        "asset_id": sid,
        "doc_id": "doc-" + sid,
        "revision": 1,
        "product": model,
        "collection": "products-docs",
        "path": sid + ".md",
        **changes,
    }


def add(db, source, *args, **kwargs):
    asset = doc(*args, **kwargs)
    data = source if isinstance(source, bytes) else source.encode()
    knowledge.publish(db, asset, knowledge.parse(asset, data))
    return asset


def ask(db, assets, q="", *, mode="search", **kwargs):
    return knowledge.query(db, assets, {"q": q, **kwargs}, mode)


SPEC = "## 规格参数\n| 规格 | 参数 |\n| --- | --- |\n"


def test_soc_and_cpu_are_independent_fields_in_the_same_revision(db):
    a = add(db, SPEC + "| SoC | Vendor AX8000 |\n| CPU | 八核 Cortex-A55 1.7 GHz |\n")
    for q, labels in [
        ("Scout7 的SoC是什么？", ["SoC"]),
        ("Scout7 CPU", ["CPU"]),
        ("Scout7 的 CPU 和 SoC", ["CPU", "SoC"]),
    ]:
        response = ask(db, [a], q)
        assert response["outcome"] == "found"
        assert sorted(r["attribute"] for r in response["results"]) == labels
    assert ask(db, [a], "Scout7", attribute="CPU")["results"][0]["attribute"] == "CPU"
    b = add(db, SPEC + "| SoC | Vendor AX7000 |\n", "b")
    assert ask(db, [a, b], "Scout7 SoC")["outcome"] == "conflict"
    assert ask(db, [b], "Scout7 CPU")["outcome"] != "found"


def test_component_may_be_an_exact_product_field_but_not_an_implicit_constraint(db):
    board = add(db, SPEC + "| Sensor X345 | 3-axis device |\n| 工作温度 | 5~25°C |\n")
    sensor = add(db, SPEC + "| 工作温度 | 0~40°C |", "b", "X345", collection="datasheets")
    both = [board, sensor]
    row = ask(db, both, "Scout7 的 Sensor X345 是什么？")
    assert row["outcome"] == "found"
    assert row["resolved_filters"] == {"product": "Scout7"}
    assert row["results"][0]["value"] == "3-axis device"
    pair = ask(db, both, "Scout7 和 X345 工作温度")
    assert {r["product"] for r in pair["results"]} == {"Scout7", "X345"}
    extra = ask(db, both, "Scout7 的 Sensor X345 升级版在 40V 下的工作温度")
    assert "products" in extra["resolved_filters"]


def test_description_column_is_a_value_only_in_specifications(db):
    table = "| 参数 | 说明 |\n| --- | --- |\n"
    a = add(
        db,
        "## 规格参数\n"
        + table
        + "| 单品重量 | 8g |\n| 单品尺寸 | 6 x 5 mm |\n"
        + "## 操作说明\n"
        + table
        + "| 产品重量 | 80g |\n"
        + "## 版本记录\n"
        + table
        + "| 产品重量 | 30g |\n",
    )
    rows = ask(db, [a], "Scout7 单品重量、单品尺寸")["results"]
    assert [(r["attribute"], r["value"]) for r in rows] == [
        ("单品重量", "8g"),
        ("单品尺寸", "6 x 5 mm"),
    ]
    assert rows[0]["citation"]["line_start"] == 4


def test_exact_primary_repeat_uses_spec_and_different_evidence_is_preserved(db):
    comparison = "\n## 产品对比\n| 硬件外设 | Scout7 | Scout8 |\n| --- | --- | --- |\n"
    a = add(db, SPEC + "| 产品重量 | 50g |\n" + comparison + "| 重量 | 50g | 88g |")
    response = ask(db, [a], "Scout7 重量")
    assert response["total"] == 1 and response["results"][0]["origin"] == "spec"
    b = add(db, comparison + "| 重量 | 50g | 88g |", "b")
    assert ask(db, [a, b], "Scout7 重量")["total"] == 2
    c = add(db, SPEC + "| 产品重量 | 53g |\n" + comparison + "| 重量 | 50g | 88g |", "c")
    different = ask(db, [c], "Scout7 重量")
    assert different["total"] == 2 and different["outcome"] == "conflict"


def test_missing_attributes_keep_cited_values_and_do_not_depend_on_limit(db):
    first = add(db, SPEC + "| 闪存 | 12MB |\n| PSRAM | 2MB |\n| 锂电池 | 140mAh |")
    second = add(db, SPEC + "| Flash | 6MB |\n| 续航 | 4小时 |", "b", "Scout8")
    for limit in (1, 20):
        result = ask(db, [first, second], "Scout7 和 Scout8 的闪存、PSRAM 和续航", limit=limit)
        assert result["outcome"] == "insufficient_evidence"
        assert result["total"] == 4
        assert result["coverage"]["missing_products"] == []
        assert result["coverage"]["missing_attributes"] == {"Scout7": ["runtime"], "Scout8": ["psram"]}
        assert result["results"][0]["value"] == "12MB"
    scoped = ask(db, [first], "电池容量和续航", filters={"product": "Scout7"})
    assert scoped["outcome"] == "insufficient_evidence"
    assert scoped["coverage"]["missing_attributes"] == {"Scout7": ["runtime"]}
    assert [row["value"] for row in scoped["results"]] == ["140mAh"]
    assert not ask(db, [first], "Scout7 电池能用多久")["results"]
    complete = ask(db, [first], "M5Stack Scout7 的 Flash、PSRAM", limit=1)
    assert complete["outcome"] == "found" and complete["total"] == 2
    assert "missing_attributes" not in complete["coverage"]
    assert not ask(db, [first], "M5Stack Scout7 Pro 闪存")["results"]
    assert not ask(db, [first], "M5Stack-X2 Scout7 闪存")["results"]


@pytest.mark.parametrize(
    "query",
    [
        "产品重量和毛重",
        "机身重量、含包装的重量",
        "净重及毛重",
        "net weight and gross weight",
        "毛重/净重",
    ],
)
def test_nested_terms_are_separate_in_coordinated_questions(db, query):
    a = add(db, SPEC + "| 产品重量 | 18g |\n| 毛重 | 25g |")
    r = ask(db, [a], "Scout7 " + query)
    assert r["outcome"] == "found"
    assert [item["key"] for item in r["results"]] == ["product_weight", "gross_weight"]
    for simple in ("连包装多重", "gross weight", "package weight"):
        assert [item["value"] for item in ask(db, [a], "Scout7 " + simple)["results"]] == ["25g"]


def test_explicit_and_alternative_requirements_and_conflicts(db):
    a = add(db, SPEC + "| Wi-Fi | 2.4 GHz Wi-Fi |\n| Flash | 3MB |\n| 键盘 | 40 按键 |")
    b = add(db, SPEC + "| Flash | 2MB |", "b")
    assert ask(db, [a], "Scout7 的无线连接")["outcome"] == "found"
    one = ask(db, [a], "Scout7 的 Wi-Fi 和蓝牙")
    assert one["coverage"]["missing_attributes"] == {"Scout7": ["bluetooth"]}
    two = ask(db, [a], "Scout7 的 WiFi6、键盘有多少个键和 Flash")
    assert two["coverage"]["missing_attributes"] == {"Scout7": ["wifi"]}
    assert [(r["key"], r.get("matched_key")) for r in two["results"]] == [
        ("flash", None),
        ("keyboard", "key_count"),
    ]
    conflict = ask(db, [a, b], "Scout7 的 Flash 和续航")
    assert conflict["outcome"] == "conflict" and len(conflict["results"]) == 2
    assert conflict["coverage"]["missing_attributes"] == {"Scout7": ["runtime"]}


def test_only_unbound_words_determine_the_requested_property(db):
    info = SPEC + "| 摄像头 | OV123 |\n| 锂电池 | 200mAh |\n| 产品重量 | 9g |"
    a = add(db, info, model="MicroCamera-Battery Lite", sku="X012/X012-Plus")
    b = add(db, SPEC + "| 产品重量 | 7g |", "b", "Unit Air-Ⅳ")
    for name in ("MicroCamera-Battery Lite", "X012", "X012-Plus", "X012/X012-Plus"):
        r = ask(db, [a, b], name + " 有多重")
        assert [(x["product"], x["value"]) for x in r["results"]] == [(a["product"], "9g")]
    assert ask(db, [a, b], "Unit Air-IV 的重量")["results"][0]["value"] == "7g"
    for q in ("X012 和 GhostBoard 净重", "X012 Ultra 多重", "Unit ENV-XI 重量"):
        assert not ask(db, [a, b], q)["results"]


def test_units_keep_comparators_and_conditions(db):
    a = add(
        db,
        SPEC + "| 气压相对精度 | ±0.18hPa |\n| 定位精度 | <2.3m (CEP90) |\n"
        "| 气压绝对精度 | ≤8Pa |\n| 电池容量大小 | 130mAh |",
    )
    for key, value, unit in [
        ("气压相对精度", "±0.18hPa", "hPa"),
        ("定位精度", "<2.3m (CEP90)", "m"),
        ("气压绝对精度", "≤8Pa", "Pa"),
        ("电池有多少毫安时", "130mAh", "mAh"),
    ]:
        row = ask(db, [a], "Scout7 的" + key)["results"][0]
        assert (row["value"], row["unit"]) == (value, unit)


def test_distinguish_current_and_keyboard_roles(db):
    a = add(
        db,
        SPEC + "| 按键 | 1 x 复位按键 |\n| 键盘 | 35 按键 (5 x 7) |\n"
        "| 工作电流 | 100mA |\n| 待机工作电流 | 10mA |",
    )
    for question, attr, value in [
        ("工作时吃多少电流", "工作电流", "100mA"),
        ("待机工作电流多大", "待机工作电流", "10mA"),
        ("键盘有多少个按键", "键盘", "35 按键 (5 x 7)"),
    ]:
        results = ask(db, [a], "Scout7 " + question)["results"]
        assert [(x["attribute"], x["value"]) for x in results] == [(attr, value)]
    b = add(db, SPEC + "| 按键 | GPIO23, 1 个按键 |\n| 工作电流 | 100mA |", "b", "Scout8")
    for q in ("键盘有几个键", "待机电流"):
        assert not ask(db, [a, b], "Scout8 " + q)["results"]
    c = add(
        db,
        "## 规格参数\n|项目|参数|条件|\n|---|---|---|\n|工作电流|22mA|待机|\n|工作电流|60mA|正常|",
        "c",
        "Scout9",
    )
    assert [r["value"] for r in ask(db, [c], "Scout9 待机电流")["results"]] == ["22mA"]


@pytest.mark.parametrize("question", ["板载的 PSRAM", "工作时吃多少电流", "充满电后能连续工作几个小时"])
def test_no_pin_or_temperature_fallback_for_missing_attributes(db, question):
    a = add(db, SPEC + "| SRAM | 512KB |\n| 工作温度 | -10°C |\n\n板载的排针可以充电后使用。")
    result = ask(db, [a], "Scout7 " + question)
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_literal_quantities_do_not_match_decimal_suffixes(db):
    a = add(
        db,
        SPEC + "| 产品重量 | 78.2g |\n| 毛重 | 100.7g |\n| Flash | 16 MB |\n| 电池 | 500mAh |\n",
    )
    for value in ("72.7g", "7g", "00.7 g", "78.2kg", "500mA", "16GB", "50 mAh"):
        assert not ask(db, [a], "Scout7 " + value)["results"]
    for value, text in (
        ("78.2 g", "78.2g"),
        ("100.7g", "100.7g"),
        ("16MB", "16 MB"),
        ("16 mb", "16 MB"),
        ("500 mAh", "500mAh"),
    ):
        result = ask(db, [a], "Scout7 " + value)
        assert result["total"] == 1 and text in result["results"][0]["snippet"]


def test_explicit_api_method_is_a_literal_passage_request(db):
    methods = ["IMU.getAccel", "Speaker.setVolume", "RTC.datetime", "I2C.readfrom"]
    api = add(
        db,
        "\n\n".join(f"### {method}()\nCall the indicated function." for method in methods),
        model="UIFlow2",
        collection="uiflow2-docs",
    )
    other = add(db, "# Button.nonexistent()\nOnly an unrelated page.", "b", "Other")
    for method in methods:
        answer = ask(db, [api, other], "UIFlow2 " + method)
        assert answer["outcome"] == "found"
        assert answer["results"][0]["type"] == "passage"
        assert method in answer["results"][0]["heading"]
    for q in ("UIFlow2 Button.nonexistent", "UIFlow2 IMU.get", "UIFlow2 RTC.datetime_now()"):
        assert ask(db, [api, other], q)["outcome"] == "not_found"
    assert ask(db, [api], "Speaker.unknown")["results"] == []
    assert ask(db, [api], "Speaker.setVolume")["outcome"] == "found"
    gpio = add(
        db,
        "On ESP32-S3 the GPIO pins may be used for I2C.",
        "gpio",
        "UIFlow2",
        collection="uiflow2-docs",
    )
    missing = ask(db, [api, gpio], "ESP32-S3 支持 Wi-Fi 6 吗")
    assert missing["outcome"] == "insufficient_evidence" and missing["results"] == []
    display = add(
        db, "### fillRect(x, y, w, h)\nDraw a rectangle.", "c", "UIFlow2", collection="uiflow2-docs"
    )
    result = ask(db, [api, display, other], "UIFlow2 display fillRect")
    assert result["outcome"] == "found" and result["results"][0]["citation"]["asset_id"] == "c"


def test_exact_owner_qualifiers_and_citation(db):
    a = add(
        db,
        SPEC + "| 产品重量 | 31.5g |\n| 毛重 | 99.8g |\n| Flash | 48MB |\n| PSRAM | 12MB |\n",
        sku="F771",
        aliases=["BlueBoard"],
    )
    b = add(db, SPEC + "| 产品重量 | 12.1g |", "b", "Scout7-SE", sku="F771-SE")
    for q in ("Scout7 多重", "F771 产品重量", "BlueBoard 有多沉", "How heavy is Scout7?"):
        response = ask(db, [a, b], q)
        assert response["outcome"] == "found"
        assert response["total"] == 1
        item = response["results"][0]
        assert item["product"] == "Scout7"
        assert item["unit"] == "g"
        assert item["value"] == "31.5g"
        assert item["citation"] == {
            "asset_id": "a",
            "doc_id": "doc-a",
            "revision": 1,
            "collection": "products-docs",
            "line_start": 4,
            "line_end": 4,
            "header_line": 2,
            "column": 2,
            "parser_version": knowledge.PARSER_VERSION,
        }
    for q in ("Scout7 连包装多重", "Scout7 gross weight"):
        assert ask(db, [a, b], q)["results"][0]["value"] == "99.8g"
    assert ask(db, [a, b], "Scout7-SE 多重")["results"][0]["value"] == "12.1g"
    assert ask(db, [a, b], "F771 闪存")["results"][0]["value"] == "48MB"
    assert ask(db, [a, b], "F771 PSRAM")["results"][0]["value"] == "12MB"


@pytest.mark.parametrize(
    "q",
    [
        "Scout7 的机身重量",
        "Scout7 电池可以用多久",
        "Scout7 一次充电能工作多久",
        "Scout7 的续航",
        "Scout7 多少小时续航",
        "Scout7 的麦克风有多少个",
        "Scout7Pro 的毛重",
        "Scout7 Pro 的毛重",
        "F771X 毛重",
        "UnknownBoard 的毛重",
        "Scout7 v99.3 的毛重",
        "Scout7-SL 毛重",
    ],
)
def test_not_substituted(db, q):
    a = add(db, SPEC + "| 毛重 | 300g |\n| 锂电池 | 50mAh |\n| 麦克风 | X810 |", sku="F771")
    result = ask(db, [a], q)
    assert result["outcome"] == "insufficient_evidence"
    assert result["results"] == []


def test_tables_and_pins(db):
    a = add(
        db,
        """# Scout7
## 引脚分配
| 规格 | 参数 |
| --- | --- |
| Flash | GPIO13 |

## 版本历史
| 规格 | 参数 |
| --- | --- |
| Flash | 101MB |

~~~
## 规格参数
| 规格 | 参数 |
| --- | --- |
| Flash | 202MB |
~~~

## 产品对比
| 功能 | 小型 | 大型 |
| --- | --- | --- |
| 补光 | 红 | 紫 |

| 硬件外设 | [Scout7-Lite](/preview) | [Scout7](/original) ![img](/pic) |
| :----- | ---: | --- |
| Flash | 8MB | 64MB |
| 电池容量 | 160mAh | 710mAh |
""",
    )
    page = ask(db, [a], "Scout7 闪存")
    assert page["total"] == 1
    item = page["results"][0]
    assert item["origin"] == "comparison"
    assert item["value"] == "64MB"
    assert item["citation"]["column"] == 3
    battery = ask(db, [a], "Scout7 电池容量")["results"][0]
    assert battery["value"] == "710mAh"
    assert "/pic" not in str(page)
    assert ask(db, [a], "补光")["results"][0]["type"] == "passage"
    assert ask(db, [a], mode="facts", attribute="补光")["results"] == []
    assert ask(db, [a], "GPIO13")["results"][0]["type"] == "passage"


def test_multiple_products_per_row_and_nonmetric_corpus(db):
    a = add(
        db,
        """# Products
## Comparison
| Model | Flash | PSRAM |
| --- | --- | --- |
| Scout7 | 46MB | 3MB |
| Scout8 | 8MB | 64MB |
""",
    )
    assert ask(db, [a], "Scout7 Flash")["results"][0]["value"] == "46MB"
    assert ask(db, [a], "Scout7 PSRAM")["results"][0]["value"] == "3MB"
    assert ask(db, [a], "Scout8 PSRAM")["outcome"] == "insufficient_evidence"


def test_conflict_across_tools_and_early_limit(db):
    page = add(db, SPEC + "| MIC | PDM 数字麦克风 @PX3701 |")
    sketch = add(
        db,
        """## 主要器件
| 位号 | 型号 | 作用 | 证据 |
| --- | --- | --- | --- |
| U8 | PY1101 | PDM 麦克风 | 图 8 |
| U9 | DX81 | 麦克风编码器 | 图 9 |
| U5 | J20 | 主控模组，连接麦克风 | 图 5 |
""",
        "b",
        collection="schematic-desc",
    )
    q = "Scout7 麦克风料号"
    for mode in ("facts", "search"):
        result = ask(db, [page, sketch], q, mode=mode)
        assert result["outcome"] == "conflict"
        assert result["total"] == 2
        assert result["results"][1]["citation"]["refdes"] == "U8"
        assert {row["citation"]["asset_id"] for row in result["results"]} == {"a", "b"}
        assert ask(db, [page, sketch], q, mode=mode, limit=1)["outcome"] == "conflict"
        assert ask(db, [page], q, mode=mode)["outcome"] == "found"
        assert ask(db, [sketch], q, mode=mode)["outcome"] == "found"


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_companion_measurement_still_participates_when_binding_product_labels(db, mode):
    page = add(db, SPEC + "| 产品重量 | 12g |\n| 电池接口 | JST-X |\n| 电池容量 | 300mAh |")
    api = add(db, SPEC + "| 产品重量 | 16g |", "b", collection="uiflow2-docs")
    question = "Scout7 产品重量是什么？电池接口是什么？"
    result = ask(db, [page, api], question, mode=mode)
    assert result["outcome"] == "conflict"
    assert {r["value"] for r in result["results"]} == {"JST-X", "12g", "16g"}
    assert ask(db, [page, api], question, mode=mode, limit=1)["outcome"] == "conflict"
    assert ask(db, [page], question, mode=mode)["outcome"] == "found"


def test_same_value_different_units_and_conditions(db):
    a = add(db, SPEC + "| 产品重量 | 25g |")
    b = add(db, SPEC + "| 产品重量 | 0.025kg |", "b")
    assert ask(db, [a, b], "Scout7 产品重量")["outcome"] == "found"
    c = add(db, SPEC + "| 产品重量 | 26g |", "c")
    assert ask(db, [a, b, c], "Scout7 产品重量")["outcome"] == "conflict"
    assert ask(db, [a, {**c, "hardware_version": "v3"}], "Scout7 产品重量")["outcome"] == "found"
    c = add(
        db,
        """## 规格参数
规格 | 参数 | 工作条件
--- | --- | ---
工作电流 | 7.8mA | 待机
工作电流 | 23mA | 发射
""",
        "c",
    )
    result = ask(db, [c], "Scout7 工作电流")
    assert result["outcome"] == "found"
    assert [x["condition"] for x in result["results"]] == ["待机", "发射"]
    assert [x["unit"] for x in result["results"]] == ["mA", "mA"]


def test_series_coverage_and_comparison(db):
    first = add(db, SPEC + "| SoC | AL22 |\n| MCU | NZ500 |\n| 无线模块 SoC | LV1 |", series="Scout")
    second = add(db, SPEC + "| MCU | B100 |\n| Flash | 7MB |", "b", "Scout7B", series="Scout")
    third = add(db, SPEC + "| MCU | C900 |", "c", "Scout7X", series="Others")
    docs = [first, second, third]
    series = ask(db, docs, "Scout 系列的主控")
    assert series["outcome"] == "found"
    assert {x["value"] for x in series["results"]} == {"AL22", "B100"}
    comparison = ask(db, docs, "Scout7B 与 Scout7 的主控有什么差异")
    assert [x["product"] for x in comparison["results"]] == ["Scout7B", "Scout7"]
    assert ask(db, docs, "Scout7 的 MCU")["results"][0]["value"] == "NZ500"
    missing = ask(db, docs, "Scout 系列的闪存")
    assert missing["outcome"] == "insufficient_evidence"
    assert missing["coverage"]["missing_products"] == ["Scout7"]


def test_historical_editions_and_rebuild(db):
    first = add(db, SPEC + "| 闪存 | 1MB |\n\n.oldtok")
    last = add(db, SPEC + "| 闪存 | 8MB |\n\n.newtok", "b", revision=4, doc_id=first["doc_id"])
    parsed = knowledge.parse(first, (SPEC + "| 闪存 | 1MB |\n\n.oldtok").encode())
    knowledge.publish(db, first, parsed)
    knowledge.init_index(db)
    stale = {**first, "indexed_revision": 4}
    assert ask(db, [stale, last], "oldtok")["results"] == []
    assert ask(db, [last], "newtok")["results"][0]["citation"]["revision"] == 4
    assert ask(db, [last], "Scout7 闪存")["results"][0]["value"] == "8MB"
    assert "1MB" in knowledge.read_text(db, first, 0, 1024)["text"]
    assert ask(db, [first], "oldtok")["total"] == 1
    for asset in ({**last, "availability": "unavailable"}, {**last, "deleted": True}):
        assert ask(db, [asset], "Scout7 Flash")["results"] == []
    db.execute("UPDATE extracted SET parser='stale' WHERE asset_id=?", (last["asset_id"],))
    assert knowledge.read_text(db, last, 0, 40) is None
    assert ask(db, [last], "newtok")["results"] == []


def test_publish_rollback_and_fts_visibility(db):
    a = add(db, "## Cover\n\n断电后重启观察状态\n\nstate_machine.start()\n\n第二次重启")
    db.commit()
    expected = ask(db, [a], "重启")
    assert expected["total"] == 2
    assert expected["results"][0]["heading"] == "Cover"
    assert "state_machine" in ask(db, [a], "state_machine.start")["results"][0]["snippet"]
    add(db, "## Hidden\n\n重启\n\n" + "重启 " * 100, "hidden")
    assert ask(db, [a], "重启") == expected
    db.rollback()
    assert ask(db, [a], "重启") == expected
    assert ask(db, [], "重启")["results"] == []
    assert ask(db, [a], '"missing" NEAR(foo bar) *')["results"] == []


def test_read_text_uses_characters_and_lines(db):
    a = add(db, "\ufeff温度\r\n范围\r\n\r\n配置", path="readme.txt")
    first = knowledge.read_text(db, a, 0, 7)
    assert first["text"] == "温度\n范围\n\n"
    assert first["citation"]["line_start"] == 1
    assert first["citation"]["line_end"] == 3
    second = knowledge.read_text(db, a, first["next_offset"], 20)
    assert second["text"] == "配置"
    assert second["citation"]["line_start"] == 4
    assert second["next_offset"] is None
    assert "offset" not in ask(db, [a], "温度")["results"][0]


def test_long_lines_are_bounded_and_utf8_is_strict(db):
    a = add(db, "左" * MAX_SNIPPET + "硬件校准" + "右" * MAX_SNIPPET)
    matches = ask(db, [a], "校准")["results"]
    assert matches and all(len(x["snippet"]) <= MAX_SNIPPET for x in matches)
    assert all(x["citation"]["line_start"] == x["citation"]["line_end"] == 1 for x in matches)
    for source in (b"\xff", b"invalid\x00text"):
        with pytest.raises(ValueError):
            knowledge.parse(a, source)


def _pdf(pages):
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=300)
        if not text:
            continue
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 20 250 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = stream
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_page_requires_a_page_number_and_the_correct_document_kind(db):
    product = add(db, SPEC)
    manual = add(db, _pdf(["Flash"]), "man", path="data.pdf", kind="datasheet", collection="datasheets")
    drawing = add(
        db,
        _pdf(["SPI RAM", "", "SPI FLASH"]),
        "sch",
        path="map.pdf",
        kind="schematic_pdf",
        collection="drawings",
    )
    assets = [product, manual, drawing]
    for question in [
        "Scout7 的 Flash 在原理图第几页",
        "Which page of the schematic shows Scout7 Flash?",
        "Scout7 的 Flash 在 map.pdf 哪一页",
    ]:
        answer = ask(db, assets, question)
        assert answer["outcome"] == "found"
        assert [(r["citation"]["asset_id"], r["citation"]["page"]) for r in answer["results"]] == [
            ("sch", 3)
        ]
    for q in (
        "Scout7 的 Flash 在 fake.pdf 哪一页",
        "Scout7 原理图上 Flash GPIO0 在哪一页",
        "Scout7 手册里 RAM 在哪一页",
    ):
        assert ask(db, assets, q)["outcome"] == "insufficient_evidence"
    assert not ask(db, [product, manual], "Scout7 的 Flash 在原理图第几页")["results"]


def test_pdf_pages_do_not_shift_on_blank_pages(db):
    a = add(
        db, _pdf(["First", "", "calibration procedure"]), path="manual.pdf", collection="datasheets"
    )
    result = ask(db, [a], "calibration")
    assert result["results"][0]["citation"]["page"] == 3
    read = knowledge.read_text(db, a, 0, 100)
    assert read["citation"]["page"] == 1 and read["citation"]["page_end"] == 3
    with pytest.raises(ValueError, match="OCR"):
        knowledge.parse(a, _pdf(["", ""]))
    with pytest.raises(ValueError):
        knowledge.parse(a, b"not a PDF")


@pytest.mark.parametrize(
    "options", [{"limit": 0}, {"limit": 101}, {"q": "a" * 2049}, {"attribute": 42}]
)
def test_invalid_arguments(db, options):
    with pytest.raises(ValueError):
        knowledge.query(db, [], options, "search")


def test_frequency_does_not_establish_wifi_standard(db):
    plain = add(db, SPEC + "| Wi-Fi | 2.4 GHz Wi-Fi |")
    generation = add(db, SPEC + "| Wi-Fi | 2.4 GHz Wi-Fi 6 |", "b", "Scout8")
    assert ask(db, [plain, generation], "Scout7 支持 Wi-Fi 6 吗")["outcome"] == "insufficient_evidence"
    assert ask(db, [plain, generation], "Scout8 支持 Wi-Fi 6 吗")["outcome"] == "found"
    assert ask(db, [plain, generation], "X330 支持 Wi-Fi 6 吗")["results"] == []


def test_explicit_units_and_operating_conditions(db):
    a = add(
        db,
        """## Specifications
| Item | Value | Unit | Conditions |
| ---- | ----- | ---- | ---------- |
| Operating Current | 12 | mA | idle |
| Operating Current | 500 | mA | load |
""",
    )
    values = ask(db, [a], mode="facts", attribute="current")
    assert values["outcome"] == "found"
    assert [(r["value"], r["unit"], r["condition"]) for r in values["results"]] == [
        ("12", "mA", "idle"),
        ("500", "mA", "load"),
    ]


def test_no_all_doc_fallback_when_title_alone_matches(db):
    a = add(db, "## Update\n\nstate machine\n\n换版操作\n\n重启后更新\n\n再次重启")
    assert ask(db, [a], "Scout7 如何校准")["total"] == 0
    response = ask(db, [a], "Scout7 如何重启", limit=1)
    assert "重启" in response["results"][0]["snippet"]
    assert len(response["results"]) == 1
    assert response["total"] == 2
    assert ask(db, [a], "Scout7")["total"] == 1


def test_runtime_requires_duration_and_prompts_keep_conditions(db):
    a = add(db, SPEC + "| 续航 | 1200mAh |\n| 电池 | 1200mAh |")
    b = add(db, SPEC + "| 续航 | 约 3 小时（低亮度模式） |\n| 电池 | 1200mAh |", "b", "Scout8")
    assert ask(db, [a, b], "How long does the Scout7 battery last?")["results"] == []
    assert ask(db, [a, b], "Scout7 充电能用多少小时")["results"] == []
    answer = ask(db, [a, b], "Scout8 续航")["results"][0]
    assert answer["value"] == "约 3 小时（低亮度模式）"


@pytest.mark.parametrize("value", ["WPN3012H2R2MT", "仅充电需 2 小时", "CLK_35m", "时长（小时）"])
def test_runtime_field_does_not_convert_other_readings_into_durations(db, value):
    a = add(db, SPEC + f"| 续航 | {value} |")
    assert ask(db, [a], "Scout7 续航")["results"] == []


def test_enumeration_does_not_hide_unindexed_members(db):
    a = add(db, SPEC + "| SoC | QX120 |", series="Atlas")
    pending = doc("b", "Scout8", series="Atlas", parse_status="pending")
    failed = doc("c", "Scout9", series="Atlas", parse_status="failed")
    missing = add(db, SPEC + "| Flash | 8MB |", "d", "Scout10", series="Atlas")
    hidden = add(db, SPEC + "| SoC | SA333 |", "e", "Scout11", series="Atlas", deleted_at="past")
    references = [a, pending, failed, missing, hidden]
    answer = knowledge.query(
        db, [a, missing], {"q": "Atlas 系列有哪些主控"}, "search", members=references
    )
    assert answer["outcome"] == "insufficient_evidence"
    coverage = answer["coverage"]
    assert set(coverage["members"]) == {"Scout7", "Scout8", "Scout9", "Scout10"}
    assert set(coverage["missing_products"]) == {"Scout8", "Scout9", "Scout10"}
    assert set(coverage["unindexed_products"]) == {"Scout8", "Scout9"}
    assert [r["value"] for r in answer["results"]] == ["QX120"]
    comparison = knowledge.query(
        db, [a], {"q": "Scout7 和 Scout8 的主控对比"}, "facts", members=[a, pending]
    )
    assert comparison["coverage"]["missing_products"] == ["Scout8"]
    assert [r["value"] for r in comparison["results"]] == ["QX120"]
    empty = knowledge.query(None, [], {"q": "Atlas 系列主控"}, "facts", members=[pending])
    assert empty["coverage"]["unindexed_products"] == ["Scout8"]
    assert empty["outcome"] == "insufficient_evidence"


def test_non_latin_series_and_no_authorized_members(db):
    a = add(db, SPEC + "| SoC | Z002 |", series="传感器")
    b = add(db, SPEC + "| SoC | Z008 |", "b", "Scout9", series="音频")
    found = knowledge.query(db, [a, b], {"q": "传感器系列的主控"}, "facts", members=[a, b])
    assert found["coverage"]["members"] == ["Scout7"]
    assert [x["value"] for x in found["results"]] == ["Z002"]
    assert knowledge.query(db, [a, b], {"q": "主控"}, "facts", members=[])["results"] == []


def test_qualified_series_never_uses_a_shorter_name_or_an_unrelated_fact(db):
    first = add(db, SPEC + "| SoC | A21 |", "a", "Scout", series="Scout")
    second = add(db, SPEC + "| SoC | B12 |", "b", "Scout Mini", series="Scout")
    third = add(db, SPEC + "| SoC | C33 |", "c", "Other", series="Nano Scout")
    fourth = add(db, SPEC + "| SoC | D44 |\n| 摄像头 | Z902 |", "d", "Vision", series="摄像头")
    docs = [first, second, third, fourth]
    assert knowledge.series_in_query(docs, "看看 nano   scout 系列主控") == "Nano Scout"
    assert knowledge.series_in_query(docs, "Scout 主控") is None
    for q, values in (
        ("Scout 系列主控", ["A21", "B12"]),
        ("看看 nano   scout 系列主控", ["C33"]),
        ("摄像头系列的主控", ["D44"]),
        ("请问摄像头 系列的主控", ["D44"]),
    ):
        assert [x["value"] for x in ask(db, docs, q)["results"]] == values
    for q in ["Nano Scout 系列主控", "不存在系列主控", "Unknown 系列主控"]:
        result = ask(db, [first, second], q)
        assert result["results"] == []
        assert result["outcome"] == "insufficient_evidence"


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize(
    "q",
    [
        "ALPHA987 的灵敏度",
        "ALPHA987 闪存大小",
        "Scout7 和 ALPHA987 的处理器",
        "ALPHA987-Lite 主控",
        "GhostBoard Flash",
        "ALPHA987 供电芯片是什么",
    ],
)
def test_unknown_part_never_expands_to_other_boards_or_sources(db, mode, q):
    known = add(db, SPEC + "| SoC | B600 |\n| Flash | 12MB |\n| 灵敏度 | -12 dBV |")
    adjacent = add(
        db,
        SPEC + "| SoC | B601 |\n| Flash | 24MB |\n| 灵敏度 | -16 dBV |",
        "b",
        "Unit ALPHA987",
        collection="products-docs",
    )
    other = add(
        db,
        SPEC + "| SoC | B602 |\n| Flash | 32MB |\n| 灵敏度 | -20 dBV |",
        "c",
        "ALPHA987-Pro",
        collection="datasheets",
        subject="ALPHA987-Pro",
    )
    restricted = add(db, SPEC + "| Flash | 20MB |", "d", "ALPHA987", collection="progress")
    for same_scope in ([known], [adjacent], [other], [known, adjacent, other]):
        response = ask(db, same_scope, q, mode=mode)
        assert response["results"] == []
        assert restricted["doc_id"] not in str(response)
    visible = ask(db, [known, adjacent, other, restricted], "ALPHA987 闪存大小", mode=mode)
    assert [x["value"] for x in visible["results"]] == ["20MB"]


def test_named_fields_can_have_text_values_and_incidental_component_names(db):
    a = add(
        db,
        SPEC
        + "| 外壳材质 | PC+ABS |\n| 功率检测芯片 | AX719 |\n| 电池接口 | P2.0 |\n| 电池 | 120mAh |",
    )
    for q, expected in [
        ("请问 Scout7 的外壳材质是多少？", "PC+ABS"),
        ("Scout7 外壳的材质是什么", "PC+ABS"),
        ("Scout7 的功率检测芯片的参数值是多少", "AX719"),
        ("Scout7 的电池接口是多少", "P2.0"),
    ]:
        result = ask(db, [a], q)
        assert result["outcome"] == "found" and result["total"] == 1
        assert result["results"][0]["value"] == expected
        assert result["results"][0]["citation"]["column"] == 2
    assert ask(db, [a], "Scout7 电池容量")["results"][0]["value"] == "120mAh"


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize(
    ("text", "labels"),
    [
        ("的外壳材质和输入电源分别是什么？", {"外壳材质", "输入电源"}),
        ("请问电池接口、视频解码器与主控分别是什么", {"电池接口", "视频解码器", "主控"}),
        ("的 MCU 和输入电源是多少？", {"MCU", "输入电源"}),
        ("what are the enclosure and input supply?", {"Enclosure", "Input supply"}),
        ("USB 集线器接口和高清视频接口芯片", {"USB 集线器接口", "高清视频接口芯片"}),
    ],
)
def test_independent_printed_fields(db, mode, text, labels):
    a = add(
        db,
        SPEC
        + "| 外壳材质 | ABS |\n| 输入电源 | USB 5 V |\n| 主控 | ZX900 |\n"
        + "| MCU | ZX800 |\n| 电池接口 | P2.0 |\n| 电池 | 120mAh |\n"
        + "| 视频解码器 | JT300 |\n| USB 集线器接口 | 2xUSB-A |\n"
        + "| 高清视频接口芯片 | YT900 |\n| Enclosure | acrylic |\n| Input supply | 9V |\n",
    )
    b = add(db, SPEC + "| 输入电源 | 240 V |\n| 外壳材质 | PVC |", "b", "Scout8")
    for limit in (10, 1):
        response = ask(db, [a, b], "Scout7 " + text, mode=mode, limit=limit)
        assert response["outcome"] == "found"
        assert response["total"] == len(labels)
        rows = response["results"]
        assert len(rows) == min(limit, len(labels))
        assert {r["attribute"] for r in rows} <= labels
        assert all(r["citation"]["asset_id"] == "a" for r in rows)
        if limit == 10:
            assert {r["attribute"] for r in rows} == labels


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_printed_fields_cannot_hide_a_missing_sibling(db, mode):
    a = add(db, SPEC + "| 外壳材质 | ABS |\n| 输入电源 | USB 5V |\n| 发射频率 | 44mA |\n")
    b = add(db, SPEC + "| 保护材料 | PC |\n| 发射频率 | 1 MHz |", "b", "Scout8")
    for field in ("保护材料", "发射频率"):
        result = ask(db, [a, b], f"Scout7 外壳材质和{field}分别是什么？", mode=mode)
        assert result["outcome"] == "insufficient_evidence"
        assert [r["value"] for r in result["results"]] == ["ABS"]
        assert result["coverage"]["missing_attributes"] == {"Scout7": [field]}


def test_compound_and_qualified_printed_fields(db):
    a = add(
        db,
        SPEC
        + "| 发射功率 | +21 dBm |\n| 接收灵敏度 | -112 dBm |\n"
        + "| 电源及通信总线隔离芯片 | CP91 |\n| 电流放大器芯片 | CT200 |\n"
        + "| 电源 | USB |\n| 通信接口 | RS485 |\n| 工作电流 | 500 mA |",
    )
    for q, expected in [
        ("发射功率和接收灵敏度", ["+21 dBm", "-112 dBm"]),
        ("电源及通信总线隔离芯片和电流放大器芯片", ["CP91", "CT200"]),
    ]:
        answer = ask(db, [a], "Scout7 " + q + "分别是什么？")
        assert answer["outcome"] == "found"
        assert [row["value"] for row in answer["results"]] == expected


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_coordinated_baud_rate_and_chinese_distance_keep_printed_values(db, mode):
    a = add(
        db,
        SPEC
        + "| UART 波特率 | 38400 |\n| 串口波特率 | 9600 mV |\n"
        + "| 通信距离 | 正对 3 公里 |\n| 输入电源 | 5V |",
    )
    for label, value in [("UART 波特率", "38400"), ("通信距离", "正对 3 公里")]:
        answer = ask(db, [a], f"Scout7 的{label}与输入电源分别是什么？", mode=mode)
        assert answer["outcome"] == "found"
        assert [r["value"] for r in answer["results"]] == [value, "5V"]
    bad = ask(db, [a], "Scout7 串口波特率与输入电源分别是什么？", mode=mode)
    assert bad["outcome"] == "insufficient_evidence"
    assert [r["value"] for r in bad["results"]] == ["5V"]


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize(
    ("label", "rating"),
    [
        ("负载能力", "4 通道最大负载能力 24W (DC 24V@1A)"),
        ("驱动器最大负载能力", "8 通道最大负载能力: DC 5V@3A"),
        ("转接板负载能力", "输出 5V@4A，输出 3.3V@6A"),
        ("负载能力", "100 W"),
    ],
)
def test_electrical_load_is_retrievable_by_name_but_cannot_supply_a_mass(db, mode, label, rating):
    a = add(db, SPEC + f"| {label} | {rating} |\n| 外壳材质 | PC |\n| 机身重量 | 32 g |")
    for suffix in ("", "是什么？", "和外壳材质分别是什么？"):
        r = ask(db, [a], f"Scout7 的{label}" + suffix, mode=mode)
        assert r["outcome"] == "found"
        assert [x["value"] for x in r["results"]] == [rating] + (["PC"] if "和" in suffix else [])
        assert r["results"][0].get("matched_key") != "payload"
    for q in ["承重上限", "最大承重", label + "多少克", label + "有多少公斤"]:
        r = ask(db, [a], f"Scout7 {q}", mode=mode)
        assert r["outcome"] != "found" and not r["results"]


@pytest.mark.parametrize("value", ["9kg·cm", "待确认", "测试环境 5V", "5 kg，电源 2 A", "型号 AX95A"])
def test_do_not_reinterpret_unclear_or_mechanical_load_as_a_current(db, value):
    a = add(db, SPEC + f"| 负载能力 | {value} |")
    r = ask(db, [a], "Scout7 的负载能力是什么", mode="facts")
    assert not r["results"] or all(x.get("matched_key") == "payload" for x in r["results"])


def test_literal_field_does_not_relax_extra_constraints_or_use_neighbors(db):
    a = add(db, SPEC + "| 最大功率 | 5W |\n| 发射频率 | 44mA |\n| SPI 通信速率 | 22Mbps |")
    b = add(db, SPEC + "| 发射频率 | 9MHz |\n| USB 模式 | 连接设备 |", "b", "Scout8")
    for q in (
        "额定功率是多少",
        "Scout7 发射频率是多少",
        "Scout7 最大功率多少毫瓦",
        "Scout7 接收频率是多少",
    ):
        r = ask(db, [a, b], q if "Scout7" in q else "Scout7 " + q)
        assert r["outcome"] == "insufficient_evidence" and not r["results"]
    assert not ask(db, [a, b], "Scout7 和 ZP9901 最大功率")["results"]
    assert not ask(db, [a], "Scout7 的 USB 模式是什么")["results"]


@pytest.mark.parametrize("symbol", ["uA", "µA", "μA"])
def test_current_resolution_is_not_operating_current(db, symbol):
    value = f"1.4{symbol}/340{symbol}"
    a = add(db, SPEC + f"| 工作电流 | 53mA |\n| 电流检测分辨率 | {value} |\n| 电流测量误差 | 3% |")
    for q, expected in (
        ("电流检测分辨率是多少", value),
        ("电流测量误差是什么", "3%"),
        ("工作电流是多少", "53mA"),
    ):
        result = ask(db, [a], f"Scout7 的{q}")
        assert result["outcome"] == "found"
        assert [x["value"] for x in result["results"]] == [expected]
    for mode in ("search", "facts"):
        answer = ask(db, [a], "Scout7 电流检测分辨率是多少 μA", mode=mode)
        assert [x["value"] for x in answer["results"]] == [value]
        for q in ("电流检测分辨率是多少 mA", "工作电流多少微安", "电流最大多少"):
            reject = ask(db, [a], f"Scout7 {q}", mode=mode)
            assert reject["outcome"] == "insufficient_evidence"
            assert reject["results"] == []


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_alphabetic_spec_subjects_are_case_insensitive(db, mode):
    rows = [
        add(db, SPEC + "| Flash | 12MB |\n| 产品重量 | 11g |", "a", "Unit Pond"),
        add(db, SPEC + "| Flash | 16MB |\n| 产品重量 | 31g |", "b", "Lime"),
    ]
    for q in (
        "ghostboard flash",
        "GHOSTBOARD FLASH",
        "Unit Pond and ghostboard weight",
        "ghostboard product weight",
        "what is the weight of ghostboard?",
        "Unit Pond 和 ghostboard 重量",
        "ghostboard 和 Lime 重量",
        "mystery 的重量",
    ):
        result = ask(db, rows, q, mode=mode)
        assert result["outcome"] == "insufficient_evidence" and not result["results"], q
    assert not ask(db, rows, "ghostboard", mode=mode, attribute="Flash")["results"]
    for q in ("Flash", "product weight", "SPI Flash"):
        assert len(ask(db, rows, q, mode=mode)["results"]) == 2, q


@pytest.mark.parametrize(
    "suffix,title",
    [
        ("MAX", "Unit Pond-Max"),
        ("ADV", "Unit Pond-ADV"),
        ("Ⅲ", "Unit Pond3"),
        ("ミニ", "Unit Pond Mini"),
        ("プロ", "Unit Pond-Pro"),
    ],
)
def test_spec_requires_attested_edition(db, suffix, title):
    base = add(db, SPEC + "| 产品重量 | 11g |", "a", "Unit Pond")
    variant = add(db, SPEC + "| 产品重量 | 31g |", "b", title)
    for mode in ("search", "facts"):
        question = f"Unit Pond {suffix} 重量"
        assert not ask(db, [base], question, mode=mode)["results"]
        result = ask(db, [base, variant], question, mode=mode)
        assert [r["value"] for r in result["results"]] == ["31g"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_hardware_and_document_versions_constrain_specs_separately(db, mode):
    rows = [
        add(db, SPEC + "| 产品重量 | 11g |", model="Unit Pond", version="2.0", hardware_version="v1.0")
    ]
    for label in ("硬件版本 1.0", "硬件版本 v1.0", "HW 1.0", "资料版次 v2.0", "硬件 1.0 资料 2.0"):
        reply = ask(db, rows, f"Unit Pond {label} 重量", mode=mode)
        assert [r["value"] for r in reply["results"]] == ["11g"], label
    rows.append(add(db, SPEC + "| 产品重量 | 31g |", "b", "Lime", hardware_version="v2.0"))
    for label in ("硬件版本 2.0", "硬件版本 v2.0", "资料版本 1.0", "硬件 1.0 硬件 2.0"):
        assert not ask(db, rows, f"Unit Pond {label} 重量", mode=mode)["results"], label
    assert not ask(
        db, rows, "Unit Pond 硬件 1.0 重量", mode=mode, filters={"hardware_version": "v2.0"}
    )["results"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_excluded_models_are_removed_before_coverage(db, mode):
    rows = [
        add(db, SPEC + "| 产品重量 | 11g |", "a", "Unit Pond"),
        add(db, SPEC + "| 产品重量 | 31g |", "b", "Lime"),
    ]
    for q in (
        "不要 Unit Pond，只要 Lime 的重量",
        "Lime 的重量，不要 Unit Pond",
        "不是 Unit Pond 而是 Lime 重量",
        "Unit Pond 和 Lime，只看 Lime 的重量",
    ):
        reply = ask(db, rows, q, mode=mode, limit=1)
        assert reply["total"] == 1 and reply["results"][0]["product"] == "Lime", q
        assert reply["resolved_filters"]["product"] == "Lime"
    for q in ("不要 Lime 重量", "不要 Lime，只要 Lime 的重量"):
        assert ask(db, rows, q, mode=mode)["outcome"] == "ambiguous"


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_field_only_questions_preserve_compound_labels_and_units(db, mode):
    page = add(
        db,
        SPEC
        + "| 产品重量 | 13g |\n| 产品尺寸 | 10 x 20 x 30 mm |\n| 工作电流 | 5mA |\n"
        + "| 键盘 | 40 按键 |\n| 麦克风 | 2 个麦克风 |\n",
    )
    for q, expected in (
        ("How many keys and microphones?", {"40 按键", "2 个麦克风"}),
        ("How much do they weigh?", {"13g"}),
        ("What is the rated operating current?", {"5mA"}),
        ("weight and size in grams and millimeters", {"13g", "10 x 20 x 30 mm"}),
    ):
        result = ask(db, [page], q, mode=mode)
        assert {row["value"] for row in result["results"]} == expected, q
