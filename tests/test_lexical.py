"""Synthetic, scoped questions for evidence selection after initial retrieval."""

import sqlite3

import pytest

from kb import knowledge, lexical

SPEC = "## 规格参数\n|项目|参数|\n|---|---|\n"


@pytest.fixture
def page():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    assets = []

    def add(source, name="Gauge9", **extra):
        key = str(len(assets))
        asset = {
            "asset_id": key,
            "product": name,
            "sku": "T99",
            "collection": "products-docs",
            "doc_id": "doc" + key,
            "revision": 3,
            "path": key + ".md",
            **extra,
        }
        assets.append(asset)
        knowledge.publish(db, asset, knowledge.parse(asset, source.encode()))
        return asset

    def ask(q, *, visible=None, mode="search", **options):
        return knowledge.query(db, assets if visible is None else visible, {"q": q, **options}, mode)

    try:
        yield add, ask
    finally:
        db.close()


def test_original_cell_labels_and_complete_coverage_precede_pagination(page):
    add, ask = page
    add(SPEC + "|振荡器频率|16 MHz|\n|信道数量|11|\n|标记颜色|青色|")
    q = "Gauge9 振荡器的频率和信道数量分别是多少"
    for limit in (1, 2, 50):
        r = ask(q, limit=limit)
        assert r["outcome"] == "found" and r["total"] == 2
        assert [x["value"] for x in r["results"]] == ["16 MHz", "11"][:limit]
        first = r["results"][0]
        assert first["type"] == "fact" and first["attribute"] == "振荡器频率" and first["unit"] == "MHz"
        assert first["citation"] == {
            "asset_id": "0",
            "doc_id": "doc0",
            "collection": "products-docs",
            "revision": 3,
            "parser_version": knowledge.PARSER_VERSION,
            "header_line": 2,
            "line_start": 4,
            "line_end": 4,
            "column": 2,
        }
    partial = ask("Gauge9 振荡器的频率和信道上限分别是多少")
    assert partial["outcome"] == "insufficient_evidence"
    assert [x["value"] for x in partial["results"]] == ["16 MHz"]
    assert ask("标记的颜色", filters={"product": "Gauge9"})["results"][0]["value"] == "青色"


def test_shared_suffix_uses_only_visible_sibling_labels(page):
    add, ask = page
    page_a = add(SPEC + "|温度测量范围|-25 ~ 50°C|\n|湿度测量范围|10 ~ 70 %RH|")
    page_b = add(SPEC + "|湿度测量范围|1 ~ 95 %RH|", "Gauge9-Mini", sku="T99X")
    result = ask("Gauge9 的温度和湿度量程各多大")
    assert result["outcome"] == "found" and result["total"] == 2
    assert {r["citation"]["asset_id"] for r in result["results"]} == {page_a["asset_id"]}
    missing = ask("温度和湿度量程各多大", visible=[page_b], filters={"sku": "T99X"})
    assert missing["outcome"] == "insufficient_evidence"
    assert not any(r["citation"]["asset_id"] == page_a["asset_id"] for r in missing["results"])


def test_explicit_direction_does_not_use_a_different_operating_point(page):
    add, ask = page
    add(SPEC + "|发射电流|12 mA|\n|接收电流|1 mA|\n|峰值功率|4 W|")
    for q, value in (("发射时的电流", "12 mA"), ("接收时的电流", "1 mA")):
        rows = ask("Gauge9 " + q)["results"]
        assert [r["value"] for r in rows] == [value]
    both = ask("Gauge9 发射时的电流和接收时的电流分别是多少")
    assert both["outcome"] == "found" and both["total"] == 2
    assert ask("Gauge9 平均功率是多少")["outcome"] == "insufficient_evidence"


@pytest.mark.parametrize(
    "q",
    [
        "屏幕刷新率多少",
        "屏幕多少伏",
        "麦克风的采样率是多少",
        "麦克风功率多大",
        "扬声器的阻抗是多少",
        "发射频率是多少",
        "待机功率是多少",
        "额定功率是多少",
        "FIFO 缓存容量是多少",
        "SPI 帧错误率是多少",
    ],
)
def test_subject_or_unrelated_quantity_is_not_a_measurement(page, q):
    add, ask = page
    add(
        SPEC + "|屏幕|2.4 英寸|\n|麦克风|XY123|\n|扬声器|4W|\n|发射频率|40 mA|\n"
        "|额定功率|1 mAh|\n\n屏幕支持触摸。另一电路工作在 80 Hz，电压为 5V。\n\n"
        "支持 FIFO 缓存模式。产品有 3 个接口。\n\nSPI 数据接口可以切换 4 种模式。"
    )
    result = ask("Gauge9 " + q)
    assert result["outcome"] == "insufficient_evidence"
    assert result["total"] == 0 and result["results"] == []


def test_verified_body_can_replace_a_generic_topic_but_keeps_its_type(page):
    add, ask = page
    add(SPEC + "|屏幕|彩色触摸|\n\n屏幕的刷新率为 75 Hz。")
    response = ask("Gauge9 屏幕刷新率是多少")
    assert response["outcome"] == "found" and response["total"] == 1
    proof = response["results"][0]
    assert proof["type"] == "passage" and proof["citation"]["line_start"] == 6
    assert proof["matched_keys"] == ["display"] and "75 Hz" in proof["snippet"]
    assert "missing_attributes" not in response["coverage"]
    explicit = ask("Gauge9", attribute="屏幕", mode="facts")
    assert [r["value"] for r in explicit["results"]] == ["彩色触摸"]


def test_subject_clock_is_not_a_refresh_rate_or_a_count(page):
    add, ask = page
    add(SPEC + "|屏幕|时钟 400 MHz|\n|SPI|8 MHz|\n\nSPI 总线上可以连接 4 个从机。")
    for q in ("屏幕刷新率是多少", "SPI 缓存容量是多少", "SPI 支持多少个主机"):
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "insufficient_evidence" and result["total"] == 0
    assert ask("Gauge9 SPI 校验失败后会自动重传吗")["outcome"] == "not_found"
    result = ask("Gauge9 SPI 支持多少个从机")
    assert result["outcome"] == "found"
    assert [i["citation"]["line_start"] for i in result["results"]] == [7]


def test_literal_acronyms_and_distinct_cues_rerank_before_truncation(page):
    add, ask = page
    text = "SPI 帧校验失败。\n\n" * 8
    text += "CRC 校验失败时的重传。\n\nSPI CRC 校验失败后，控制器自动重传同一个数据帧。"
    add(text)
    for limit in (1, 2, 10, 100):
        answer = ask("Gauge9 SPI CRC 校验失败后会自动重传吗", limit=limit)
        assert answer["outcome"] == "found"
        assert len(answer["results"]) <= min(limit, answer["total"])
        assert answer["results"][0]["citation"]["line_start"] == 19
    missing = ask("Gauge9 UART CRC 校验失败后会自动重传吗")
    assert missing["outcome"] != "found"


def test_bus_qualifier_must_be_in_the_same_sentence_as_the_requested_value(page):
    add, ask = page
    add("SPI 时钟为 40 MHz。\n\nUSB 的帧率为 60 fps。")
    for q in ("SPI 的帧率能有多少", "SPI 帧率能有多少", "I2C 的帧率是多少"):
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    found = ask("Gauge9 USB 的帧率是多少")
    assert found["outcome"] == "found"
    assert "60 fps" in found["results"][0]["snippet"]
    assert ask("Gauge9 和 Unseen88 的帧率")["results"] == []


def test_passage_total_is_independent_of_the_initial_fact_and_capped_pool(page):
    add, ask = page
    add(SPEC + "|SPI|8 MHz|\n\nSPI CRC 校验失败后支持自动重传。\n\n" + "SPI 帧格式。\n\n" * 40)
    q = "Gauge9 SPI CRC 校验失败后会自动重传吗"
    full = ask(q, limit=100)
    assert full["total"] == len(full["results"]) > 32
    assert full["results"][0]["citation"]["line_start"] == 6
    for limit in (1, 5, 33):
        result = ask(q, limit=limit)
        assert result["total"] == full["total"]
        assert result["results"] == full["results"][:limit]


def test_resolution_is_one_exact_ordered_pair_in_one_operating_point(page):
    add, ask = page
    cell = "960 × 768 @ 80fps / 800×640 @ 100fps"
    add(SPEC + "|最大帧率|" + cell + "|")
    for resolution in ("800x640", "800 × 640"):
        result = ask(f"Gauge9 在 {resolution} 最高帧率多少")
        assert result["outcome"] == "found" and result["total"] == 1
        row = result["results"][0]
        assert row["type"] == "fact" and row["value"] == cell
        assert row["matched_condition"] == "800×640 @ 100fps"
        assert row["citation"]["line_start"] == 4
    for resolution in ("640x800", "800x768", "960×640"):
        result = ask(f"Gauge9 在 {resolution} 最高帧率多少")
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert not ask("Gauge9 800x640 型号的振荡器频率是多少")["results"]


def test_requested_symbol_and_state_must_match_the_same_number(page):
    add, ask = page
    add(SPEC + "|振荡频率|典型 82Hz，最高 98 Hz|")
    for state, segment in (("典型", "典型 82Hz"), ("最大", "最高 98 Hz")):
        result = ask("Gauge9 " + state + "振荡频率是多少 Hz")
        assert result["outcome"] == "found"
        assert result["results"][0]["matched_condition"] == segment
    assert ask("Gauge9 振荡频率最大多少 kHz")["outcome"] == "insufficient_evidence"
    both = ask("Gauge9 振荡频率最高和典型值是多少")
    assert both["outcome"] == "found" and both["total"] == 1
    assert "matched_condition" not in both["results"][0]


def test_interface_bound_frequency_does_not_inherit_neighboring_units(page):
    add, ask = page
    add(SPEC + "|NFC 工作频率|11MHz|\n|接收频率|120kHz ~ 180kHz|")
    exact = ask("Gauge9 上 NFC 的工作频率是多少 MHz")
    assert exact["outcome"] == "found" and exact["results"][0]["value"] == "11MHz"
    assert ask("Gauge9 上 NFC 的工作频率是多少 kHz")["outcome"] == "insufficient_evidence"
    bounds = ask("Gauge9 的接收频率上下限是多少 kHz")
    assert bounds["outcome"] == "found" and bounds["results"][0]["value"] == "120kHz ~ 180kHz"


def test_abbreviated_count_requires_an_attested_noun_and_an_operating_state(page):
    add, ask = page
    add(SPEC + "|通道数|4 通道 (带滤波) / 24 通道 (无滤波)|")
    for state, value in (("开启", "4 通道 (带滤波)"), ("关闭", "24 通道 (无滤波)")):
        answer = ask("Gauge9 " + state + "滤波后最多多少通道")
        assert answer["outcome"] == "found"
        assert answer["results"][0]["matched_condition"] == value
    missing = ask("Gauge9 通道数是多少")
    assert missing["outcome"] == "ambiguous" and missing["clarification"]
    assert "matched_condition" not in missing["results"][0]
    assert not any(k.startswith("_") for row in missing["results"] for k in row)
    assert ask("Gauge9 关闭滤波后最多多少缓存")["outcome"] == "insufficient_evidence"


def test_count_per_connector_does_not_inherit_the_total_or_adjacent_port(page):
    add, ask = page
    add(
        SPEC
        + "|USB-A 接口|5x USB-A 端口 (2x 外部接口 + 3x 内部板载接口)|\n"
        + "|USB-C 接口|2x USB-C 外部接口|"
    )
    for query, segment in (("内部", "3x 内部板载接口"), ("外侧", "2x 外部接口")):
        result = ask("Gauge9 " + query + " USB-A 口有几个")
        assert result["outcome"] == "found" and result["total"] == 1
        row = result["results"][0]
        assert row["matched_condition"] == segment and row["citation"]["line_start"] == 4
    both = ask("Gauge9 内部和外部 USB-A 接口各有几个")
    assert both["outcome"] == "found" and "matched_condition" not in both["results"][0]
    assert ask("Gauge9 内部 USB-C 口有几个")["outcome"] == "insufficient_evidence"
    assert not ask("Gauge9 内部 USB-B 口有几个")["results"]


def test_compound_term_in_value_needs_a_compatible_label_and_protocol(page):
    add, ask = page
    add(SPEC + "|通信方式|M12 圆形连接器|\n|电源|圆形连接器|\n|通信方式|插针|")
    result = ask("Gauge9 通讯连接器用什么规格")
    assert result["outcome"] == "found" and result["total"] == 1
    assert [r["value"] for r in result["results"]] == ["M12 圆形连接器"]
    assert not ask("Gauge9 USB 连接器用什么规格")["results"]


def test_shared_direction_label_does_not_give_both_rates_the_same_direction(page):
    add, ask = page
    add(SPEC + "|上下行速度|最大上行速率 38Mbps / 最大下行速率 82Mbps|")
    for direction, number in (("上行", "38Mbps"), ("下行", "82Mbps")):
        answer = ask(f"Gauge9 核对链路，最高{direction}速度是多少")
        row = answer["results"][0]
        assert row["type"] == "fact" and row["matched_condition"] == f"最大{direction}速率 {number}"
    both = ask("Gauge9 上行和下行的最大速率分别是多少")
    assert both["outcome"] == "found" and "matched_condition" not in both["results"][0]
    assert ask("Gauge9 上行速率能到多少 Gbps")["outcome"] == "insufficient_evidence"


def test_conflicting_values_and_unknown_conditions_preserved(page):
    add, ask = page
    first = add(SPEC + "|输出功率|2 W|\n|输出功率|6 W|")
    result = ask("Gauge9 输出时的功率", visible=[first], limit=1)
    assert result["outcome"] == "conflict" and result["total"] == 2
    second = add("## 规格参数\n|项目|参数|条件|\n|--|--|--|\n|输出功率|2 W|待机|\n|输出功率|6 W|发射|")
    both = ask("Gauge9 输出时的功率", visible=[second], limit=1)
    assert both["outcome"] == "ambiguous" and both["total"] == 2
    assert both.get("clarification")
    one = ask("Gauge9 发射模式下输出时的功率", visible=[second])
    assert [r["value"] for r in one["results"]] == ["6 W"]


def test_strict_guards_never_reopen_a_restricted_search(page, monkeypatch):
    add, ask = page
    first = add(SPEC + "|振荡器频率|21 MHz|")
    add(SPEC + "|振荡器频率|51 MHz|", "Gauge9-Plus")
    api = add("## Sensor.readRate()\nRead the sampling rate.", "UIFlow2", collection="uiflow2-docs")
    monkeypatch.setattr(lexical, "_labels", lambda *_: pytest.fail("additional lookup"))
    assert ask("Gauge9", visible=[first])["total"] == 1
    assert ask("Gauge9", attribute="振荡器频率")["results"][0]["value"] == "21 MHz"
    assert ask("Gauge9 振荡器频率", mode="facts")["results"][0]["value"] == "21 MHz"
    assert not ask("Gauge9 的 UNSEEN987 振荡器频率")["results"]
    assert ask("UIFlow2 Sensor.readRate", visible=[api])["results"]
    assert not ask("UIFlow2 Sensor.readRateX", visible=[api])["results"]
    assert ask("Gauge9 和 Gauge9-Plus 振荡器频率")["total"] == 2
    assert not ask("Gauge9 振荡器的频率", visible=[])["results"]
