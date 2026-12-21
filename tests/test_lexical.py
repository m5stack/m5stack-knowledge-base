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


def test_shared_subject_and_suffix_require_two_printed_coordinates(page):
    add, ask = page
    add(SPEC + "|阀门开启时长|≤ 12 ms|\n|阀门关闭时长|≤ 7 ms|\n|气缸关闭时长|≤ 64 ms|")
    question = "Gauge9 阀门开启与关闭时长分别多少毫秒？"
    result = ask(question)
    assert result["outcome"] == "found" and result["total"] == 2
    assert [(x["attribute"], x["citation"]["line_start"]) for x in result["results"]] == [
        ("阀门开启时长", 4),
        ("阀门关闭时长", 5),
    ]
    assert ask(question, limit=1)["total"] == 2
    assert ask(question.replace("毫秒", "毫米"))["outcome"] != "found"
    assert not lexical._shared_pair(["阀门开启", "关闭时长"], {"阀门开启时长", "气缸关闭时长"})
    assert not lexical._shared_pair(
        ["阀门快速开启", "关闭时长"],
        {"阀门快速开启时长", "阀门关闭时长", "阀门快速关闭时长"},
    )


def test_end_to_end_displacement_requires_a_travel_label_and_distance(page):
    add, ask = page
    add(SPEC + "|滑块柄长|9 mm|\n|滑块行程|39 mm|\n|复位行程|1 ms|")
    found = ask("Gauge9 的滑块从头到尾可以移动多远？")
    assert found["outcome"] == "found"
    assert [x["attribute"] for x in found["results"]] == ["滑块行程"]
    assert [x["value"] for x in ask("Gauge9 滑块柄长")["results"]] == ["9 mm"]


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


def test_compound_quantity_keeps_the_subject_not_its_measurement_unit(page):
    add, ask = page
    add(SPEC + "|温度探头响应时间|28 ms|\n|电压采样误差|±1.2 %|\n|频率分辨率|21 bit|")
    for label, value in (
        ("温度探头的响应时间", "28 ms"),
        ("电压的采样误差", "±1.2 %"),
        ("频率的分辨率", "21 bit"),
    ):
        result = ask(f"Gauge9 {label}是多少")
        assert result["outcome"] == "found" and result["results"][0]["value"] == value
    assert not ask("Gauge9 温度探头的响应时间是多少秒")["results"]
    assert not ask("Gauge9 电压采样误差是多少 V")["results"]
    assert ask("Gauge9 温度探头响应时间和湿度范围各多少")["outcome"] != "found"
    other = add(SPEC + "|分辨率|0.04 °C|\n|采样误差|0.1%|")
    assert not ask("Gauge9 距离分辨率是多少", visible=[other])["results"]
    assert not ask("Gauge9 电压采样误差是多少", visible=[other])["results"]


def test_partial_suffix_needs_an_unambiguous_label_and_compatible_range(page):
    add, ask = page
    add(
        SPEC
        + "|电源隔离电压|DC500V|\n|天线接收频率|510 ~ 590 MHz|\n|线圈释放时间|4ms|\n"
        + "|通道发射频率|730 MHz|\n|内部接口阻抗|1 kΩ|\n|外部接口阻抗|2 kΩ|"
    )
    for q, expected in (
        ("隔离电压是多少", "DC500V"),
        ("接收频率的范围是多少", "510 ~ 590 MHz"),
        ("释放时间有多长", "4ms"),
    ):
        answer = ask("Gauge9 " + q, limit=1)
        assert answer["outcome"] == "found" and answer["total"] == 1
        assert answer["results"][0]["value"] == expected
    for q in ("隔离电压是多少 mV", "发射频率范围是多少", "接口阻抗是多少"):
        assert ask("Gauge9 " + q)["outcome"] != "found"
    choice = ask("Gauge9 接口阻抗是多少", limit=1)
    assert choice["outcome"] == "ambiguous" and choice["clarification"]
    assert choice["total"] == 2 and len(choice["results"]) == 1


def test_paraphrased_measurement_returns_a_source_not_a_new_fact(page):
    add, ask = page
    add(
        SPEC
        + "|机械端子间距|2.8 mm|\n|感应线圈直径|8.8 mm|\n"
        + "\n## 版本记录\n|项目|参数|\n|---|---|\n|机械端子间距|9.9 mm|"
    )
    q = "Gauge9 接线端子之间的间距是多少毫米"
    for limit in [1, 10, 100]:
        body = ask(q, limit=limit)
        assert body["outcome"] == "found" and body["total"] == 1
        (row,) = body["results"]
        assert row["type"] == "passage" and row["review_required"] is True
        assert row["citation"]["line_start"] == 4 and "2.8 mm" in row["snippet"]
        assert all(k not in row for k in ("value", "matched_keys", "matched_condition"))
    for wrong in (
        "接线端子之间的间距是多少厘米",
        "线圈的工作频率多少",
        "端子电压有几伏",
        "线圈的间距是多少毫米",
        "端子直径是多少毫米",
    ):
        assert ask("Gauge9 " + wrong)["outcome"] == "insufficient_evidence"
    assert not ask(q, mode="facts")["results"]
    assert not ask(q, visible=[])["results"]


def test_related_rows_complete_only_the_requested_dimensions_before_pagination(page):
    add, ask = page
    add(SPEC + "|机械端子间距|2.8 mm|\n|感应线圈直径|8 mm|\n|封装高度|5 mm|")
    for q in (
        "接线端子之间的间距和感应线圈的直径分别是多少毫米",
        "线圈的直径还有端子之间的间距多少毫米",
        "端子间距多少毫米，线圈直径是多少毫米",
    ):
        answer = ask("Gauge9 " + q)
        assert answer["outcome"] == "found" and answer["total"] == 2
        assert [x["citation"]["line_start"] for x in answer["results"]] == [4, 5]
        first = ask("Gauge9 " + q, limit=1)
        assert first["total"] == 2 and first["results"] == answer["results"][:1]
    for q in ("端子间距和线圈厚度是多少毫米", "端子间距和线圈工作电压各是多少"):
        partial = ask("Gauge9 " + q)
        assert partial["outcome"] == "insufficient_evidence"
        assert [x["citation"]["line_start"] for x in partial["results"]] == [4]


def test_parts_and_conditions_are_not_additional_measurements(page):
    add, ask = page
    add(SPEC + "|测量范围|4 ~ 53 cm|\n|振荡频率|典型 35 Hz，最高 62 Hz|\n|外壳材质|ABS|")
    for q, label in [
        ("测量范围，用厘米标的数字是多少", "测量范围"),
        ("振荡频率，典型值是多少 Hz", "振荡频率"),
        ("配合支架、导轨和螺栓使用，想确认振荡频率是多少", "振荡频率"),
        ("估算计数要多久，振荡频率的最高值是多少", "振荡频率"),
    ]:
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "found"
        assert [r["attribute"] for r in result["results"]] == [label]
    assert ask("Gauge9 能运行多久？振荡频率的最高值是多少")["outcome"] == "insufficient_evidence"


@pytest.mark.parametrize("unit", ["uA", "µA", "μA"])
def test_micro_spellings_preserve_original_cell_and_si_prefix(page, unit):
    add, ask = page
    value = "3.8" + unit + "/460" + unit
    add(SPEC + "|传感器电流检测分辨率|" + value + "|\n|额定功率|400mW|")
    for spelling in ("uA", "µA", "μA"):
        answer = ask("Gauge9 传感器电流检测分辨率是多少 " + spelling)
        assert answer["outcome"] == "found" and answer["results"][0]["value"] == value
    for symbol in ("A", "mA"):
        assert not ask("Gauge9 传感器电流检测分辨率是多少 " + symbol)["results"]
    assert not ask("Gauge9 额定功率是多少 W")["results"]


def test_value_led_prose_continuation_can_have_a_number_in_the_subject(page):
    add, ask = page
    add("该 120° 执行器通过调整 PWM 信号脉宽控制动作，约 2.4 ms 对应停止，个体差异需微调。")
    answer = ask("Gauge9 执行器的信号脉宽先给多少？")
    assert answer["outcome"] == "found"
    assert "2.4 ms" in answer["results"][0]["snippet"]


def test_second_protocol_cannot_supply_the_only_value_in_the_sentence(page):
    add, ask = page
    add("UART 仅用于调试，SPI 工作功率约为 24mW。")
    assert ask("Gauge9 UART 工作功率多少")["outcome"] == "insufficient_evidence"
    assert ask("Gauge9 SPI 工作功率多少")["outcome"] == "found"


def test_named_mode_and_prose_measurement_cannot_be_borrowed(page):
    add, ask = page
    add(
        SPEC + "|信号时延|35ms (普通模式) / 18ms (快速模式)|\n\n"
        "UART 待机电流 12mA，SPI 供电功率 32mW，详见接线说明。\n\n"
        "外部接口功率为 2W，内部接口电压为 3V。\n\n温度探头响应时间为 120ms。"
    )
    fast = ask("Gauge9 快速模式下信号时延是多少")
    assert fast["results"][0]["matched_condition"] == "18ms (快速模式)"
    for q in (
        "慢速模式下信号时延是多少",
        "UART 供电功率是多少",
        "内部接口功率多大",
        "外部接口电压多少",
    ):
        assert ask("Gauge9 " + q)["outcome"] == "insufficient_evidence"
    for q, value in (("SPI 供电功率是多少", "32mW"), ("温度探头的响应时间是多少", "120ms")):
        proof = ask("Gauge9 " + q)["results"][0]
        assert proof["type"] == "passage" and value in proof["snippet"]


@pytest.mark.parametrize(
    ("label", "unit", "name", "mismatch"),
    [
        ("峰值功率", "W", "瓦", "毫瓦"),
        ("额定功率", "mW", "毫瓦", "千瓦"),
        ("额定功率", "kW", "千瓦", "瓦"),
        ("隔离电压", "mV", "毫伏", "伏"),
        ("发射电流", "mA", "毫安", "微安"),
        ("接收电流", "µA", "微安", "毫安"),
        ("工作频率", "Hz", "赫兹", "千赫兹"),
        ("工作频率", "kHz", "千赫兹", "赫兹"),
    ],
)
def test_spoken_prefix_is_literal_only_when_asked(page, label, unit, name, mismatch):
    add, ask = page
    add(SPEC + f"|{label}|24{unit}|")
    for suffix in ("", name, " " + unit):
        answer = ask(f"Gauge9 {label}是多少{suffix}")
        assert answer["outcome"] == "found" and answer["results"][0]["value"] == "24" + unit
    missing = ask(f"Gauge9 {label}多少{mismatch}")
    assert missing["outcome"] == "insufficient_evidence" and not missing["results"]


def test_counting_noun_and_measurement_must_appear_together(page):
    add, ask = page
    add(SPEC + "|转轴脉冲数|18 脉冲 / 转|\n|传动比|30:1|")
    result = ask("Gauge9 转轴每转会有几个脉冲")
    assert result["outcome"] == "found"
    row = result["results"][0]
    assert row["citation"]["line_start"] == 4 and "18 脉冲" in row["snippet"]
    assert ask("Gauge9 转轴每转能送几个字节")["outcome"] == "insufficient_evidence"


def test_compound_bus_question_and_versions_do_not_inherit_another_protocol(page):
    add, ask = page
    add(SPEC + "|MAC-PHY 接口类型|RMII|\n|网络接口|Thread 1.2，Zigbee 3.0，Matter|")
    for q, value in [("MAC 和 PHY 之间的接口", "RMII"), ("支持哪个版本的 Thread？", "Thread 1.2")]:
        reply = ask("Gauge9 " + q)
        assert reply["outcome"] == "found"
        row = reply["results"][0]
        assert row["type"] == "passage" and row["review_required"]
        assert value in row["snippet"] and "value" not in row
    for q in ("MAC 和 UART 之间的接口", "支持哪个版本的 Matter？", "PHY 地址有几个"):
        assert not ask("Gauge9 " + q)["results"]


def test_explicit_ceiling_can_use_a_cited_warning_but_not_a_neighboring_measurement(page):
    add, ask = page
    add(r"\#> 注意 | 请使用平衡底板，底板边长不应超过 43cm。" + "\n\n固定件厚度 4mm。")
    response = ask("Gauge9 我自己做平衡底板，边长最多能做多大？")
    assert response["outcome"] == "found"
    row = response["results"][0]
    assert row["type"] == "passage" and "不应超过 43cm" in row["snippet"]
    assert not ask("Gauge9 平衡底板的边长下限为多少")["results"]


@pytest.mark.parametrize("limit", [1, 20])
def test_extra_words_must_distinguish_a_single_original_row_before_limiting(page, limit):
    add, ask = page
    add(SPEC + "|机械端子间距|2.8 mm (精密接头)|\n|备用端子间距|4 mm (普通)|")
    first = ask("Gauge9 精密接头端子之间的间距是多少", limit=limit)
    assert first["outcome"] == "found" and first["total"] == 1
    (row,) = first["results"]
    assert row["type"] == "passage" and row["review_required"] and "value" not in row
    assert row["citation"]["line_start"] == 4 and "2.8 mm" in row["snippet"]
    both = ask("Gauge9 端子之间的间距是多少", limit=limit)
    assert both["outcome"] == "ambiguous" and both["total"] == 2
    assert all(r["review_required"] for r in both["results"])


def test_only_a_printed_count_can_supply_an_implicit_classifier(page):
    add, ask = page
    first = add(SPEC + "|信道数量|11|\n|频带个数|6|\n|故障码|140|")
    other = add(SPEC + "|信道数量|25|", "Gauge9-Mini", sku="T99M")
    for q, line in [("有几个信道", 4), ("信道能支持多少个", 4), ("一共有几个频带", 5)]:
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "found" and result["total"] == 1
        (row,) = result["results"]
        assert row["type"] == "passage" and row["review_required"] is True
        assert not {"value", "attribute", "matched_keys", "matched_condition"} & row.keys()
        assert row["citation"]["asset_id"] == first["asset_id"]
        assert row["citation"]["line_start"] == row["citation"]["line_end"] == line
    assert ask("Gauge9 信道数量", mode="facts")["results"][0]["value"] == "11"
    assert not ask("Gauge9 有几个信道", mode="facts")["results"]
    assert not ask("Gauge9 有几个信道", visible=[other])["results"]
    for q in ("信道有几路", "有几个故障码", "每路有几个信道", "待机模式下有几个信道"):
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize("value", ["11 mA", "8.5", "未知", "4 (低温) / 8 (常温)"])
def test_a_measurement_or_a_test_point_is_not_a_plain_count(page, value):
    add, ask = page
    add(SPEC + f"|信道数量|{value}|")
    assert not ask("Gauge9 有几个信道")["results"]


def test_distinct_qualified_counts_require_the_direction_before_pagination(page, monkeypatch):
    add, ask = page
    add(SPEC + "|发射信道数|11|\n|接收信道数|5|")
    for limit in (1, 10):
        result = ask("Gauge9 信道有几个", limit=limit)
        assert result["outcome"] == "ambiguous" and result["clarification"]
        assert result["total"] == 2 and len(result["results"]) == min(2, limit)
        assert all(row["review_required"] for row in result["results"])
    for q, line in (("一共有几个发射信道", 4), ("接收信道有多少个", 5)):
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "found" and result["total"] == 1
        assert result["results"][0]["citation"]["line_start"] == line
    monkeypatch.setattr(lexical, "_POOL", 1)
    assert ask("Gauge9 信道有几个", limit=1)["outcome"] == "insufficient_evidence"


def test_type_question_prefers_the_named_subject_over_the_setup(page):
    add, ask = page
    add(SPEC + "|天线供电电压|5V|\n|天线供电电流|3mA|\n|天线类型|螺旋式|\n|外设额定电压|2V|")
    for limit in (1, 10):
        result = ask("Gauge9 供电板使用哪种天线", limit=limit)
        assert result["outcome"] == "found" and result["total"] == 1
        (row,) = result["results"]
        assert row["review_required"] and row["citation"]["line_start"] == 6
        assert "螺旋式" in row["snippet"] and "value" not in row
    for q in ("低温模式下用哪种天线", "外部用哪种天线", "外设用哪种天线"):
        assert ask("Gauge9 " + q)["outcome"] == "insufficient_evidence"


def test_a_shared_length_unit_does_not_determine_the_axis(page):
    add, ask = page
    add(
        SPEC
        + "|导轨长度|18 cm|\n|导轨移动速度|50 mm/s|\n|导轨宽度|5 mm|\n|导轨直径|2 mm|\n|原装线缆|40 mm|"
    )
    for q, line in (("导轨有多长", 4), ("导轨有多宽", 6), ("线缆多长", 8)):
        result = ask("Gauge9 " + q)
        assert result["outcome"] == "found" and result["total"] == 1
        assert result["results"][0]["citation"]["line_start"] == line
    for q in ("导轨半径多少毫米", "导轨有多长多少毫米"):
        assert not ask("Gauge9 " + q)["results"]


@pytest.mark.parametrize("rate", ["50 mm/s", "500 毫米/秒", "3 mm/min", "4 米每秒"])
def test_travel_speed_is_not_a_length_or_height(page, rate):
    add, ask = page
    add(SPEC + f"|导轨移动速度|{rate}|")
    for axis in "长宽高厚深":
        result = ask("Gauge9 导轨有多" + axis)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert ask("Gauge9 导轨速度多高")["results"][0]["citation"]["line_start"] == 4


def test_height_and_depth_do_not_get_mixed_with_travel_speeds(page):
    add, ask = page
    add(SPEC + "|导轨移动速度|50 mm/s|\n|导轨高度|20 mm|\n|导轨深度|15 mm|\n|导轨厚度|3 mm|")
    for axis, line in (("高", 5), ("深", 6), ("厚", 7)):
        result = ask("Gauge9 导轨有多" + axis)
        assert result["outcome"] == "found" and result["total"] == 1
        assert result["results"][0]["citation"]["line_start"] == line


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_total_counts_do_not_answer_operating_point_or_per_group_questions(page, mode):
    add, ask = page
    add(SPEC + "|按键数量|24|\n|音频芯片|AB11，双麦克风输入|\n|待机电流|3mA|")
    for question in (
        "每行有几个键位",
        "每个通道有几个按键",
        "低功耗模式下有几个按键",
        "4V 时有几个按键",
        "输出有几个麦克风",
        "每组有几个麦克风",
    ):
        result = ask("Gauge9 " + question, mode=mode)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    for question in ("有几个按键", "输入有几个麦克风", "待机电流和键位数量是多少"):
        assert ask("Gauge9 " + question, mode=mode)["outcome"] == "found"
    partial = ask("Gauge9 每路有几个麦克风，待机电流是多少", mode=mode)
    assert partial["outcome"] == "insufficient_evidence"
    assert [r["attribute"] for r in partial["results"]] == ["待机电流"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_count_and_condition_have_to_be_in_the_same_observation(page, mode):
    add, ask = page
    add(
        SPEC
        + "|键位数量|3.3V 12 键 / 5V 16 键 / 待机 3mA|\n"
        + "|麦克风|未开启背光时单麦克风 / 连续模式双麦克风|"
    )
    for question, part in (
        ("3.3 V 时有几个键位", "3.3V 12 键"),
        ("5V 下有几个键位", "5V 16 键"),
        ("连续模式下有几个麦克风", "连续模式双麦克风"),
    ):
        result = ask("Gauge9 " + question, mode=mode)
        (row,) = result["results"]
        assert result["outcome"] == "found" and row["unit"] is None
        assert row["matched_condition"] == part and part in row["value"]
    for wrong in ("待机时有几个键位", "3300 mV 时有几个键位", "开启背光时有几个麦克风"):
        assert not ask("Gauge9 " + wrong, mode=mode)["results"]


@pytest.mark.parametrize("mic", ["VX420 麦克风", "AB-901 Microphone", "2.5 Microphone"])
def test_trailing_part_digits_are_not_component_counts(page, mic):
    add, ask = page
    add(SPEC + f"|麦克风|{mic}|\n|按键|P24 按键|")
    for mode in ("facts", "search"):
        for question in ("有几个麦克风", "有几个按键"):
            result = ask("Gauge9 " + question, mode=mode)
            assert result["outcome"] == "insufficient_evidence" and not result["results"]
        assert ask("Gauge9 麦克风", mode=mode)["results"][0]["value"] == mic


def test_count_conflicts_use_the_selected_condition_not_the_first_number(page):
    add, ask = page
    add(SPEC + "|麦克风|待机 单麦克风 / 连续 双麦克风|")
    add(SPEC + "|麦克风|待机 单麦克风 / 连续 3 个麦克风|")
    result = ask("Gauge9 连续模式下有几个麦克风")
    assert result["outcome"] == "conflict" and result["total"] == 2
    assert {r["matched_condition"] for r in result["results"]} == {"连续 双麦克风", "连续 3 个麦克风"}
    assert ask("Gauge9 待机模式下有几个麦克风")["outcome"] == "found"


def test_count_in_an_adjacent_clause_does_not_supply_the_requested_denominator(page):
    add, ask = page
    add(
        SPEC + "|信道数量|每路供电 5V，整机 12 个信道|\n\n"
        "每路有独立保险丝，整个系统有 20 个节点。\n\n每组支持 4 个节点。"
    )
    for question in ("每路有几个节点", "每路有几个信道", "每路信道数量是多少"):
        result = ask("Gauge9 " + question)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert not ask("Gauge9 每路信道数量是多少", mode="facts")["results"]
    (row,) = ask("Gauge9 每组有几个节点")["results"]
    assert row["type"] == "passage" and row["citation"]["line_start"] == 8


def test_a_field_naming_the_denominator_is_not_the_counted_object(page):
    add, ask = page
    add(SPEC + "|插槽|4 个插槽|")
    for mode in ("facts", "search"):
        result = ask("Gauge9 每个插槽有几个端子", mode=mode)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert ask("Gauge9 插槽", mode="facts")["results"][0]["value"] == "4 个插槽"


@pytest.mark.parametrize(
    "second, found", [("待机输出 3 路", True), ("工作输出 3 路", False), ("待机输出关闭", False)]
)
def test_coordinated_counts_require_a_quantity_for_each_direction(page, second, found):
    add, ask = page
    add(f"扩展端口，待机输入 4 路、{second}。")
    result = ask("Gauge9 扩展端口待机时输入和输出各有几路")
    assert result["outcome"] == ("found" if found else "insufficient_evidence")


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_counts_keep_implicit_channel_and_state_constraints(page, mode):
    add, ask = page
    add(SPEC + "|按键数量|24|\n|麦克风|双麦克风|\n|连接数量|10|")
    for group in ("每通道", "每一个通道", "单路", "每秒", "每个模块", "低功耗时", "低温环境下"):
        for q in ("有几个按键", "有几个麦克风", "连接数量是多少"):
            result = ask("Gauge9 " + group + q, mode=mode)
            assert result["outcome"] == "insufficient_evidence" and not result["results"], (group, q)
    assert not ask("Gauge9 how many keys per channel", mode=mode)["results"]
    assert ask("Gauge9 how many keys", mode=mode)["results"][0]["value"] == "24"


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_multiple_supported_counts_clarify_the_scope_before_picking_an_observation(page, mode):
    add, ask = page
    add(
        SPEC + "|按键数量|每通道 8 键 / 每路 12 键|\n|麦克风|低温时双麦克风，高温时单麦克风|\n"
        "|连接数量|待机 2 个 / 开启背光时 4 个|"
    )
    for q in ("按键数量", "有几个麦克风", "连接数量是多少"):
        result = ask("Gauge9 " + q, mode=mode, limit=1)
        assert result["outcome"] == "ambiguous" and "分组" in result["clarification"]
        (row,) = result["results"]
        assert "matched_condition" not in row and "_ask_condition" not in row
    for q, target in (
        ("每通道有几个按键", "每通道 8 键"),
        ("每路有几个按键", "每路 12 键"),
        ("低温时有几个麦克风", "低温时双麦克风"),
        ("开启背光的情况下连接数量是多少", "开启背光时 4 个"),
    ):
        result = ask("Gauge9 " + q, mode=mode)
        assert result["outcome"] == "found" and result["total"] == 1
        (row,) = result["results"]
        assert row["matched_condition"] == target and target in row["value"]


@pytest.mark.parametrize(
    ("label", "value"),
    [
        ("外接引脚", "G0、G12、G32"),
        ("引脚间距", "2.54mm"),
        ("加速度计", "16 位三轴加速度计"),
        ("外接接口", "HY2.0-4P"),
        ("扩展接口", "UART@115200"),
        ("主接口", "UART，旁边有 3 个按钮"),
        ("内置接口", "兼容 3 个模块"),
        ("USB 接口", "USB 2.0 Type-C"),
        ("视频接口", "1920 x 1080"),
        ("显示接口", "8 位 DVP 并行接口"),
        ("音频接口", "3.5mm TRRS，支持 35Ω 阻抗"),
        ("串行接口", "2 × 3"),
    ],
)
def test_printed_field_is_not_an_implicit_count(page, label, value):
    add, ask = page
    add(SPEC + f"|{label}|{value}|")
    for mode in ("search", "facts"):
        answer = ask(f"Gauge9 的{label}是什么？", mode=mode)
        assert answer["outcome"] == "found"
        (row,) = answer["results"]
        assert (row["type"], row["attribute"], row["value"]) == ("fact", label, value)
        for suffix in ("数量是什么？", "个数是多少？", "有几个", "每路有几个"):
            result = ask(f"Gauge9 的{label}{suffix}", mode=mode)
            assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize("value", ["2 x USB-C", "USB-C × 2", "2 个外部接口", "2 路"])
def test_affirmative_port_counts_stay_on_the_same_row(page, value):
    add, ask = page
    add(SPEC + f"|扩展接口|{value}|\n|音频接口|3.5mm TRRS|")
    for mode in ("search", "facts"):
        for suffix in ("数量是什么", "有几个", "个数是多少"):
            answer = ask("Gauge9 的扩展接口" + suffix, mode=mode)
            assert answer["outcome"] == "found"
            (row,) = answer["results"]
            assert row["citation"]["line_start"] == 4 and row["value"] == value
        assert not ask("Gauge9 的扩展接口每路有几个", mode=mode)["results"]
        assert not ask("Gauge9 的音频接口个数", mode=mode)["results"]


def test_count_and_function_of_a_connector_come_from_different_evidence(page):
    add, ask = page
    add(
        "# Gauge9\n屏幕分辨率为 320x240，1 个高分辨率多媒体信号接口。\n\n"
        "2 路千兆网接口。\n\n" + SPEC + "|高分辨率多媒体信号接口|用于传输高清视频和音频的接口|\n"
        "|高清视频接口芯片|MCU123，支持最高 24 位的色深|"
    )
    answer = ask("Gauge9 的高分辨率多媒体信号接口是什么？")
    assert (
        answer["results"][0]["type"] == "fact" and answer["results"][0]["citation"]["line_start"] == 9
    )
    amount = ask("Gauge9 的高分辨率多媒体信号接口数量是多少？")
    assert amount["outcome"] == "found"
    assert amount["results"][0]["type"] == "passage"
    cite = amount["results"][0]["citation"]
    assert cite["line_start"] <= 2 <= cite["line_end"]
    assert "1 个高分辨率多媒体信号接口" in amount["results"][0]["snippet"]
    for mode in ("facts", "search"):
        assert not ask("Gauge9 的高清视频接口芯片数量是什么？", mode=mode)["results"]
    assert not ask("Gauge9 的高分辨率多媒体信号接口数量是多少？", mode="facts")["results"]


def test_named_pin_does_not_override_an_instruction_or_api_lookup(page):
    add, ask = page
    add("# 使用说明\n操作之前先连接电源引脚。\n\n" + SPEC + "|电源引脚|G12|")
    for query in ("如何连接电源引脚", "电源引脚的用法", "电源引脚 API"):
        assert not any(row["type"] == "fact" for row in ask("Gauge9 " + query)["results"])


def test_update_frequency_is_not_a_component_count(page):
    add, ask = page
    add("# 默认配置\n\n加速度和角速度输出数据率均为 125 Hz。")
    answer = ask("Gauge9 默认的加速度和角速度每秒更新多少次？")
    assert answer["outcome"] == "found"
    assert "125 Hz" in answer["results"][0]["snippet"]
