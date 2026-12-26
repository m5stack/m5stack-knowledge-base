"""Synthetic counterexamples for unit, operating-point and evidence boundaries."""

import sqlite3

import pytest

from kb import knowledge

SPEC = "## 规格参数\n| 项目 | 参数 |\n| --- | --- |\n"
GROUP = "Unit Meter87"


@pytest.fixture
def sandbox():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    assets = []

    def add(text, name="Probe7", **extra):
        key = str(len(assets))
        asset = {
            "product": name,
            "collection": "products-docs",
            "asset_id": key,
            "doc_id": key,
            "revision": 1,
            "path": key + ".md",
            **extra,
        }
        knowledge.publish(db, asset, knowledge.parse(asset, text.encode()))
        assets.append(asset)
        return asset

    def ask(q, subset=None, mode="search", **params):
        return knowledge.query(db, assets if subset is None else subset, {"q": q, **params}, mode)

    try:
        yield add, ask
    finally:
        db.close()


def absent(response):
    assert response["outcome"] == "insufficient_evidence"
    assert response["results"] == [] and response["total"] == 0


def test_chip_manual_cannot_choose_a_board_variant_or_reveal_an_invisible_one(sandbox):
    add, ask = sandbox
    pages = [add(SPEC + f"| 量程 | {n}A |", name=f"{GROUP}-{n}A") for n in (2, 6)]
    chip = add("芯片说明", name=None, collection="datasheets", subject="Meter87")
    question = "Unit Meter87 的量程是多少"
    before = ask(question, pages)
    assert before["outcome"] == "ambiguous"
    assert ask(question) == before
    for response in (
        ask(question, [chip]),
        ask(question, [pages[0], chip]),
        ask("Unit Meter87 芯片数据手册里的量程"),
        ask("Meter87 的量程"),
    ):
        assert response["resolved_filters"] == {"product": "Meter87"}
        assert not response.get("candidate_products")
    actual = ask("Unit Meter87-6A 的量程是多少")
    assert actual["resolved_filters"] == {"product": "Unit Meter87-6A"}


def test_drawings_do_not_disable_operating_conditions_or_instructions(sandbox):
    add, ask = sandbox
    text = "安装排线时应将标记面朝向主控，按下锁扣后确认排线已固定。"
    board = add(
        "## 排线的标记面\n\n"
        + text
        + "\n\n"
        + SPEC
        + "|主控|QX110|\n|工作功耗|81mA|\n"
        + "|USB-A 接口|5x USB-A 端口 (2x 外部接口 + 3x 内部板载接口)|"
    )
    questions = [
        "Probe7 内部 USB-A 口有几个",
        "Probe7 工作电流是多少",
        "Probe7 把排线装到主控时，标记面应该朝向哪里？",
    ]
    before = [ask(q, limit=1) for q in questions]
    assert before[0]["results"][0]["matched_condition"] == "3x 内部板载接口"
    assert before[1]["results"][0]["value"] == "81mA"
    assert before[2]["results"][0]["snippet"] == text
    # Text is synthetic. Use the same passage index and attachment metadata as a drawing.
    drawing = add("扩展板排线标记面\n", collection="schematics", media={"pages": 1})
    drawing["path"] = "board.pdf"
    assert [ask(q, limit=1) for q in questions] == before
    assert ask(questions[0], [drawing])["outcome"] != "found"
    for options in ({"include_history": True}, {"filters": {"source": "drawing"}}):
        assert ask(questions[0], **options)["outcome"] != "found"
    assert ask(questions[0] + "，请根据原理图 PDF")["outcome"] != "found"
    add("第二版", indexed_revision=0)
    assert ask(questions[0])["outcome"] != "found"
    assert ask(questions[0], [board, drawing]) == before[0]


def test_drawing_does_not_hide_conflicting_observations(sandbox):
    add, ask = sandbox
    add(SPEC + "|Flash|16MB|")
    add(SPEC + "|Flash|8MB|", collection="schematic-desc")
    drawing = add("配件信息", collection="schematics", media={"pages": 1})
    drawing["path"] = "board.pdf"
    result = ask("Probe7 的 Flash 多大？")
    assert result["outcome"] == "conflict"
    assert {r["value"] for r in result["results"]} == {"8MB", "16MB"}


def test_operating_points_keep_row_and_exact_excerpt(sandbox):
    add, ask = sandbox
    light = "负载 40g，DC 9V / 48mA，转速 430rpm"
    heavy = "负载 400g，DC 18V / 211mA，转速 195rpm"
    row = light + " / " + heavy
    add(SPEC + f"| 负载 | {row} |\n| 产品重量 | 30g |")
    result = ask("Probe7 带着 0.4kg 转速多少，供电 18000mV")
    assert result["outcome"] == "found"
    (hit,) = result["results"]
    assert hit["value"] == row and hit["snippet"] == "负载 | " + row
    assert hit["matched_condition"] == heavy and hit["matched_condition"] in row
    assert hit["citation"]["column"] == 2 and hit["citation"]["line_start"] == 4
    assert hit["matched_key"] == "load_point"
    assert hit["key"] == hit["attribute"] == "负载"
    for test in ["400 克 9V", "40g 18V", "4g", "0.6 千克", "−9伏", "90V", "0.4g"]:
        absent(ask(f"Probe7 负载 {test} 转速多少"))
    whole = ask("Probe7 负载转速", limit=1)
    assert whole["outcome"] == "ambiguous" and whole["clarification"]
    assert "matched_condition" not in whole["results"][0]
    assert not any(k.startswith("_") for k in whole["results"][0])


def test_port_voltage_and_current_have_to_agree(sandbox):
    add, ask = sandbox
    a = "USB-C 口 DC 5V @12mA"
    b = "RS-485 口 DC 9V @6mA"
    add(SPEC + f"| 待机电流 | {a} / {b} |\n| 工作电流 | DC 8V / 20mA |")
    ambiguous = ask("Probe7 待机多少毫安", mode="facts")
    assert ambiguous["outcome"] == "ambiguous" and "电压" in ambiguous["clarification"]
    assert "matched_condition" not in ambiguous["results"][0]
    assert ask("Probe7 工作电流 8V")["outcome"] == "found"
    for spec, expected in [("USB-C", a), ("5000 mV", a), ("RS485 9伏", b), ("DC9V", b)]:
        result = ask("Probe7 " + spec + " 待机电流")
        assert result["outcome"] == "found"
        assert result["results"][0]["matched_condition"] == expected
    for spec in ["RS-485 5V", "15V", "USB-C 9V", "CAN", "Grove", "RS232", "9mV"]:
        absent(ask("Probe7 " + spec + " 待机电流"))


def test_current_from_a_power_cell_needs_one_matching_operating_point(sandbox):
    add, ask = sandbox
    idle = "待机状态：DC 4.80V / 640uA"
    active = "工作模式：DC 9V@13mA"
    value = f"{idle} / {active}"
    a = add(SPEC + f"| 功耗 | {value} |", sku="R484")
    for q, point, unit, key in (
        ("工作时用多少毫安", active, "mA", "current"),
        ("在 9 V 供电时的工作电流是多少", active, "mA", "current"),
        ("4.8伏下的待机电流是多少μA", idle, "uA", "standby_current"),
        ("待机模式下电流有多大", idle, "uA", "standby_current"),
    ):
        result = ask("R484 " + q, limit=1)
        assert result["outcome"] == "found" and result["total"] == 1
        assert not result["coverage"].get("missing_attributes")
        (hit,) = result["results"]
        assert hit["attribute"] == hit["key"] == "功耗" and hit["value"] == value
        assert hit["matched_key"] == key and hit["unit"] == unit
        assert hit["matched_condition"] == point and point in hit["snippet"]
        assert hit["citation"]["asset_id"] == a["asset_id"]
        assert hit["citation"]["line_start"] == hit["citation"]["line_end"] == 4
    for q in (
        "9V待机电流",
        "4.8伏工作电流",
        "待机电流多少毫安",
        "工作电流多少微安",
        "工作电流多少安",
        "最大工作电流多少",
        "从USB-C供电时待机电流",
        "工作电流多少毫安时",
        "每路工作电流",
        "待机电流和工作电流",
        "5 9V下工作电流是多少",
    ):
        absent(ask("Probe7 " + q))


@pytest.mark.parametrize("column, value", [("单位", "V"), ("测试条件", "空载")])
def test_current_from_power_must_not_supersede_a_condition_or_unit_column(sandbox, column, value):
    add, ask = sandbox
    add(f"## 规格参数\n|项目|参数|{column}|\n|---|---|---|\n|工作功耗|6V@13mA|{value}|")
    assert ask("Probe7 工作功耗")["results"][0]["value"] == "6V@13mA"
    absent(ask("Probe7 工作电流"))


def test_current_from_power_does_not_widen_the_selected_product(sandbox):
    add, ask = sandbox
    a = add(SPEC + "| 工作功耗 | 81mA |", name="Unit Meter87", sku="R484")
    b = add(SPEC + "| 工作功耗 | 520uA |", name="Unit Meter87-Pro", sku="R485")
    for product in (a, b):
        selected = ask("工作电流是多少", [product], filters={"sku": product["sku"]})
        assert selected["results"][0]["citation"]["asset_id"] == product["asset_id"]
        assert selected["results"] == ask(product["product"] + " 工作电流")["results"]
    absent(ask("Unit Meter87 和 Unit Meter87-Pro 工作电流"))
    absent(ask("R484 工作电流是多少微安"))
    absent(ask("R485 工作电流是多少毫安"))


def test_current_from_power_requires_a_complete_product_specification_table(sandbox):
    add, ask = sandbox
    row = SPEC + "| 工作功耗 | 18mA |\n"
    for doc in (
        add(row, collection="schematics"),
        add("## 产品比较\n|项目|Probe7|Probe7-Pro|\n|---|---|---|\n|工作功耗|18mA|90mA|"),
        add(row + "".join(f"| 字段{i} | {i} |\n" for i in range(64))),
        add(row + "| 供电 | 工作时 21mA |"),
    ):
        absent(ask("Probe7 工作电流", [doc]))


def test_power_readings_are_search_only_and_cannot_replace_a_direct_field(sandbox):
    add, ask = sandbox
    a = add(SPEC + "| 工作功耗 | 3.7V@0.22A |\n| 待机功耗 | 88µA |")
    assert ask("Probe7 工作电流")["results"][0]["unit"] == "A"
    assert ask("Probe7 待机时耗多少微安")["results"][0]["unit"] == "µA"
    assert ask("Probe7 工作功耗是多少")["results"][0]["unit"] == "V"
    for options in ({"attribute": "current"}, {"mode": "facts"}, {"include_history": True}):
        absent(ask("Probe7 工作电流", **options))
    absent(ask("Probe7 3.7V待机电流"))
    absent(ask("Probe7 工作电流多少毫安"))
    direct = add(SPEC + "| 工作电流 | 8mA |\n| 工作功耗 | 9V@0.2A |")
    assert ask("Probe7 工作电流", [direct])["results"][0]["value"] == "8mA"
    absent(ask("Probe7 工作电流多少安", [direct]))
    pending = dict(direct, availability="pending")
    absent(ask("Probe7 工作电流", [a, pending]))
    absent(ask("Probe7 工作电流", [dict(a, sku="R484/R485")]))
    absent(ask("Probe7 工作电流", [dict(a, lifecycle="superseded")]))
    assert not ask("Probe7-Pro 工作电流", [a])["results"]


@pytest.mark.parametrize(
    "source",
    [
        "| 工作功耗 | 9V@40mW |",
        "| 工作功耗 | 40mAh |",
        "| 工作功耗 | 9V@40mA (瞬时) |",
        "| 工作功耗 | 9V@40mA / 5V@55mA |",
        "| 功耗 | 9V@40mA |",
        "| 功耗 | 非工作状态：9V@40mA |",
        "| 功耗 | 工作：9V@40mA / 低温：16mA |",
        "| 功耗 | 工作状态：9V@40mA / 5V：11mA |",
        "| 功耗 | 工作电流：9V@40mA / 5V@11mA |",
        "| 功耗 | 工作：9V@40mA / 工作：5V@11mA |",
        "| 工作功耗 | 40mA |\n| 工作功耗 | 25mA |",
        "| 工作功耗 | 40mA |\n| 工作时电流 | 25mA |",
    ],
)
def test_incomplete_or_competing_power_evidence_does_not_supply_a_current(sandbox, source):
    add, ask = sandbox
    add(SPEC + source)
    absent(ask("Probe7 工作电流是多少"))


def test_selecting_a_rated_variant_requires_a_visible_model(sandbox):
    add, ask = sandbox
    first = add(SPEC + "| 电流量程 | ±2A |", GROUP + "-2A", sku="P162")
    second = add(SPEC + "| 电流量程 | ±8A |", GROUP + "-8A", sku="P163")
    add(SPEC + "| 电流量程 | ±11A |", GROUP + "-11A", deleted=True)
    question = GROUP + " 的电流能测到几安？"
    ambiguous = ask(question, limit=1)
    assert ambiguous["total"] == 2 and len(ambiguous["results"]) == 1
    assert ambiguous["outcome"] == "ambiguous" and "型号" in ambiguous["clarification"]
    assert "11A" not in str(ambiguous)
    for doc in [first, second]:
        choice = ask(question, [doc], filters={"product": doc["product"]})
        assert choice["outcome"] == "found"
        assert choice["results"][0]["sku"] == doc["sku"]
        assert ask(doc["sku"] + " 的电流检测范围")["results"] == choice["results"]
    for variant in ["-6A", "-8A-Pro", ".3", "-X", " Pro", " 12A"]:
        assert not ask(GROUP + variant + " 的电流量程")["results"]


def test_localized_names_are_bounded_and_no_evidence_borrowed(sandbox):
    add, ask = sandbox
    first = add(SPEC + "| 产品重量 | 86g |", "Unit Beacon2")
    second = add(SPEC + "| 产品重量 | 17g |", "Hat Mini Beam")
    assert ask("Beacon 第二代有多沉")["results"][0]["value"] == "86g"
    assert ask("迷你版 Beam 重量")["results"][0]["value"] == "17g"
    for q, shown in [
        ("Beacon 二代", [second]),
        ("迷你版 Beam", [first]),
        ("Beacon 三代", [first, second]),
        ("Hat Beacon 第二代", [first]),
        ("迷你版 Beam-Plus", [first, second]),
    ]:
        absent(ask(q + " 有多沉", shown))


@pytest.mark.parametrize("value", ["300", "300ppm", "1189.5", "1200.00"])
def test_only_the_matching_document_range_supports_concentration(sandbox, value):
    add, ask = sandbox
    accuracy = "| 二氧化碳精度 | ±27 ppm |"
    add(SPEC + accuracy)
    add(SPEC + "| CO2 测量范围 | 0 ~ 4000 ppm |")
    add(SPEC + "| O2 测量范围 | 0 ~ 5000 ppm |\n" + accuracy)
    good = add(SPEC + "| CO₂ 测量范围 | 300 ppm ~ 1200 ppm |\n" + accuracy)
    question = value if "ppm" in value else value + " ppm"
    result = ask("Probe7 量到 " + question + " 的 CO2 误差")
    assert result["outcome"] == "found"
    assert [r["citation"]["asset_id"] for r in result["results"]] == [good["asset_id"]]
    assert ask(f"Probe7 浓度 {question} 时精度如何呢？")["outcome"] == "found"
    for test in ["-1", "299.99", "1200.1", "1,300", "1500", "2000-3000"]:
        absent(ask(f"Probe7 在 {test} ppm 时精度多少"))
        absent(ask(f"Probe7 在 {test} ppm 时精度如何？"))


def test_only_cited_values_supply_units_or_addresses(sandbox):
    add, ask = sandbox
    add(SPEC + "| 供电电压 | 3V |\n| 电池 | 750mAh |\n| 通信接口 | SPI，0x05 |\n| 电源 | 9V |")
    for q in ["电池多少瓦时", "电池能量是多少 Wh", "I²C 地址", "电源要几伏、几安"]:
        absent(ask("Probe7 " + q))
    add(SPEC + "| 电池电量 | 1.64Wh |\n| 通信接口 | I2C 地址 0x64 |\n| 电源 | DC 3V @ 100mA |")
    for q, expected in [
        ("电池多少瓦时", "1.64Wh"),
        ("I²C 地址", "I2C 地址 0x64"),
        ("供电几伏、几安", "DC 3V @ 100mA"),
    ]:
        assert [r["value"] for r in ask("Probe7 " + q)["results"]] == [expected]


def test_periodic_photo_duration_cannot_cross_sentences(sandbox):
    add, ask = sandbox
    page = add("开启定时拍照，每两小时一张，待机时功耗下降。充电后可用八天。\n")
    add("定时拍摄每小时一张。另一个实验中电池能用三天。\n" + SPEC + "| 续航 | 4小时 |")
    valid = add("定时拍照（每小时一张）后可连续工作三天。还可支持无线上传。")
    q = "Probe7 每小时拍1张的续航时间"
    only = ask(q)
    assert only["outcome"] == "found"
    assert [r["citation"]["asset_id"] for r in only["results"]] == [valid["asset_id"]]
    assert only["results"][0]["type"] == "passage"
    absent(ask(q, mode="facts"))
    absent(ask(q, [page]))
    for unsupported in [
        "每小时拍一张并上传",
        "每分钟拍一张",
        "每小时拍3张",
        "每小时拍一张并补光",
        "每半小时拍一张",
    ]:
        absent(ask("Probe7 " + unsupported + "，能用几天？"))


def test_quantity_count_and_audio_condition_are_independent(sandbox):
    add, ask = sandbox
    add(SPEC + "| 麦克风 | 双麦克风 |\n| 音频信噪比 | 800Hz 下为 53 dB |")
    q = "Probe7 麦克风的信号比底噪高多少分贝"
    assert [r["value"] for r in ask(q)["results"]] == ["800Hz 下为 53 dB"]
    both = ask("Probe7 有几个麦克风，各自信噪比多少")
    assert both["outcome"] == "found" and both["total"] == 2


def test_tare_is_a_function_not_the_product_weight(sandbox):
    add, ask = sandbox
    add("顶盖含一颗清零去皮按钮。\n\n" + SPEC + "| 重量 | 87g |\n| 按键 | P07 |")
    for q in ["扣掉容器重量的按键", "盒子重量扣除", "去皮按钮"]:
        result = ask("Probe7 " + q, limit=1)
        assert result["results"][0]["type"] == "passage"
        assert "去皮" in result["results"][0]["snippet"]
    assert ask("Probe7 产品重量")["results"][0]["value"] == "87g"


def test_unreadable_code_requires_visible_numbered_siblings(sandbox):
    add, ask = sandbox
    first = add(SPEC + "|产品尺寸|10x23mm|", "Unit VX18")
    second = add(SPEC + "|产品尺寸|19x30mm|", "Unit VX36")
    add(SPEC + "|产品尺寸|16x15mm|", "Unit VY36")
    add(SPEC + "|产品尺寸|22x44mm|", "Unit VX11", deleted=True)
    question = "只记得 Unit VX，后缀忘了，本体尺寸是多少"
    result = ask(question)
    assert result["outcome"] == "ambiguous" and result["total"] == 2
    assert {r["product"] for r in result["results"]} == {first["product"], second["product"]}
    missing = ask(question, [second])
    absent(missing)
    absent(ask("只记得 Unit WX 产品尺寸"))
    specific = ask(question, [first], filters={"product": first["product"]})
    assert specific["outcome"] == "found" and specific["results"][0]["value"] == "10x23mm"
    assert not ask("Unit VX88 产品尺寸")["results"]


def test_several_cold_start_attributes_require_independent_support(sandbox):
    add, ask = sandbox
    add(SPEC + "| 启动时间 | 热启动：3s；冷启动：13s |\n| 灵敏度 | 热启动：-111 dBm；冷启动：-99 dBm |")
    one = ask("Probe7 冷启动时间和对应灵敏度")
    assert one["outcome"] == "found"
    assert [r["matched_condition"] for r in one["results"]] == ["冷启动：13s", "冷启动：-99 dBm"]
    absent(ask("Probe7 温启动时间和灵敏度"))
    both = ask("Probe7 热启动和冷启动时间")
    assert both["outcome"] == "found" and "matched_condition" not in both["results"][0]


@pytest.mark.parametrize("separator", [" / ", "，", "；"])
def test_gps_startup_time_preserves_the_requested_mode(sandbox, separator):
    add, ask = sandbox
    add(SPEC + f"| GPS 启动时间 | 冷启动 16s{separator}热启动 2s |\n| 启动时间 | 8s |")
    cold = ask("Probe7 GPS 冷启动时间")
    assert cold["outcome"] == "found"
    assert cold["results"][0]["matched_condition"] == "冷启动 16s"
    for q in ["GPS 温启动时间", "GNSS 冷启动时间", "北斗启动时间"]:
        absent(ask("Probe7 " + q))
    generic = ask("Probe7 GPS 启动时间")
    assert generic["outcome"] == "ambiguous"
    assert "启动" in generic["clarification"] and "电流" not in generic["clarification"]


def test_fields_with_multiple_units_and_attachment_qualifiers(sandbox):
    add, ask = sandbox
    add(
        SPEC + "| 通信距离 (FSK 调制，48kbps) | 433MHz: 350m / 868MHz: 550m |\n"
        "| 休眠电流 (电池供电的休眠电流) | DC 4.2V@1.9uA |\n"
        "| IO 扩展芯片 I2C 地址 | 0x30 ~ 0x34，拨码开关控制 |\n"
        "| I2C 地址 | 0x20 |\n| ADC110 分辨率 | 14-bit |\n"
    )
    distance = ask("Probe7 FSK 433MHz 通信距离")
    assert distance["results"][0]["matched_condition"] == "433MHz: 350m"
    absent(ask("Probe7 FSK 833MHz 通信距离"))
    assert ask("Probe7 IO 扩展芯片 I2C 地址")["results"][0]["value"].startswith("0x30")
    assert ask("Probe7 I2C 地址")["results"][0]["value"] == "0x20"
    assert ask("Probe7 休眠电流 (电池供电的休眠电流)")["results"][0]["value"].endswith("1.9uA")
    assert ask("Probe7 的 ADC110 分辨率是什么")["results"][0]["value"] == "14-bit"


def test_current_needs_current_units_and_all_display_settings(sandbox):
    add, ask = sandbox
    add(
        SPEC
        + "| 工作功耗 | 显示 70%：9V@5mA / 显示 80%：9V@6mA / 显示 RGB 全开：9V@13mA |\n| 休眠功耗 | 实测 73mW |\n| 连续读取功耗 | 36μA |"
    )
    for q in [
        "Probe7 显示 90% 电流",
        "Probe7 显示七成电流 5V",
        "Probe7 显示七成和九成的电流",
        "Probe7 休眠电流",
        "Probe7 连续读取实测电流",
    ]:
        absent(ask(q))
    one = ask("Probe7 显示七成的电流")
    assert one["results"][0]["matched_condition"] == "显示 70%：9V@5mA"
    both = ask("Probe7 显示七成和 RGB 全开时分别需要多少电流")
    assert both["outcome"] == "found" and "matched_condition" not in both["results"][0]


def test_protocol_support_does_not_establish_accuracy(sandbox):
    add, ask = sandbox
    add(SPEC + "| 测距功能 | DS-TWR / SS-TWR |\n| 测量误差 | SS-TWR：未测；DS-TWR：0.25 m |")
    for method in ["SS-TWR", "单边"]:
        absent(ask("Probe7 的 " + method + " 测距误差"))
    direct = ask("Probe7 的 DS-TWR 测距误差")
    assert direct["outcome"] == "found"
    assert direct["results"][0]["matched_condition"] == "DS-TWR：0.25 m"


def test_pack_counts_are_per_product_and_do_not_count_accessories(sandbox):
    add, ask = sandbox
    add("## 包装清单\n- 8 x Probe7\n- 1 x Cable\n", sku="AB17")
    add("## 包装内容\n- 16 x Probe9-Plus\n", "Probe9", sku="AB19")
    add("## 适配清单\n- 7 x Probe9\n", "Probe9", sku="AB19")
    missing = ask("AB17 和 AB19 每盒有几个")
    assert missing["outcome"] == "insufficient_evidence"
    assert missing["coverage"]["missing_products"] == ["Probe9"]
    add("## 包装内容\n- 3 × Probe9\n", "Probe9", sku="AB19")
    result = ask("AB17 和 AB19 每盒有几个", limit=1)
    assert result["total"] == 2 and result["outcome"] == "found"
    assert result["results"][0]["product"] == "Probe7"
    assert result["results"][0]["matched_keys"] == ["package_contents"]


def test_bus_and_controller_must_be_in_the_same_paragraph(sandbox):
    add, ask = sandbox
    add("主控采用 WQ847。另见连接说明。\n\n通过 UART 总线通信。")
    q = "Probe7 用什么处理器、什么总线"
    absent(ask(q))
    add("内置 WS712 处理器，使用 UART 总线通信。")
    result = ask(q)
    assert result["outcome"] == "found" and result["results"][0]["type"] == "passage"
    assert set(result["results"][0]["matched_keys"]) == {"soc", "bus_type"}
    absent(ask(q, mode="facts"))


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_environment_and_load_temperatures_are_separate_experiments(sandbox, mode):
    add, ask = sandbox
    add(
        SPEC + "| 工作环境温度 | -25 ~ 55 ℃ |\n| 室温下满载工作温度 | 68 °C |\n"
        "| 空载工作温度 | 33 °C |\n| 工作温度 | 41°C |"
    )
    both = ask("Probe7 工作环境温度范围？室温下满载时本体的工作温度是多少？", mode=mode)
    assert both["outcome"] == "found"
    assert [x["citation"]["line_start"] for x in both["results"]] == [4, 5]
    assert {x["matched_key"] for x in both["results"]} == {"ambient_temperature", "load_temperature"}
    assert ask("Probe7 空载工作温度", mode=mode)["results"][0]["value"] == "33 °C"
    absent(ask("Probe7 室温下的空载工作温度是多少", mode=mode))
    assert ask("Probe7 工作温度", mode=mode)["results"][0]["value"] == "41°C"


@pytest.mark.parametrize("q", ["夹起多少克", "机械臂能抓取多重的东西", "最大承重"])
def test_mass_torque_and_supported_payload_are_not_interchangeable(sandbox, q):
    add, ask = sandbox
    page = add(SPEC + "| 产品重量 | 19g |\n| 负载能力 | 9kg·cm |\n| 输出扭矩 | 2.5 kg·cm |")
    absent(ask("Probe7 " + q))
    alt = add(SPEC + "| 产品重量 | 73g |\n| 最大负载 | 2 kg |")
    for mode in ("facts", "search"):
        found = ask("Probe7 " + q, [alt], mode)
        assert found["outcome"] == "found" and found["total"] == 1
        assert found["results"][0]["value"] == "2 kg"
    assert ask("Probe7 自身产品重量", [page])["results"][0]["value"] == "19g"


def test_force_requires_an_actual_force_and_the_same_kind_of_test(sandbox):
    add, ask = sandbox
    add(SPEC + "| 产品重量 | 21g |\n| 夹持力 | 23 N·m |\n| 最大拉脱力 | 16 N |")
    for cue in ["夹持力多少牛顿", "吸力多少牛顿", "推力多大"]:
        absent(ask("Probe7 " + cue))
    result = ask("Probe7 拉脱试验要多少牛顿")
    assert [r["value"] for r in result["results"]] == ["16 N"]


def test_disallow_peak_power_without_matching_duration(sandbox):
    add, ask = sandbox
    bad = add(SPEC + "| 输出功率 | 峰值 152W |\n| 保护时间 | 4 秒 |")
    good = add(SPEC + "| 输出功率 | 峰值 152W 持续 4 秒 / 峰值 19W 持续 30 秒 |")
    q = "Probe7 峰值功率为 152 W 时可以维持多少秒"
    absent(ask(q, [bad]))
    r = ask(q, [good])
    assert r["outcome"] == "found" and r["results"][0]["matched_condition"] == "峰值 152W 持续 4 秒"
    assert ask(q.replace("152 W", "152瓦"), [good])["results"] == r["results"]
    for other in ["52W", "2瓦", "1152W", "19V"]:
        absent(ask(q.replace("152 W", other), [good]))


@pytest.mark.parametrize("mode", ["facts", "search"])
@pytest.mark.parametrize(
    "question,unrelated,label,correct,wrong",
    [
        ("图像传感器暗电流是多少", "图像传感器 | XZ123", "暗电流", "3 nA", "600 mAh"),
        (
            "What is the dark current of the image sensor",
            "摄像头 | XZ19",
            "Dark current",
            "2 pA",
            "n/a",
        ),
        ("称重最小能区分多少毫克", "产品重量 | 120g", "分度值", "15 mg", "15 mg/s"),
        ("质量分辨率多少", "产品重量 | 150g", "称重分辨率", "0.02 g", "120 x 120"),
        ("相机的视场角有多少度", "图像传感器 | Q023", "视角", "92°", "92 °C"),
        (
            "输出 4A 峰值能持续多少毫秒",
            "输出电流 | 峰值 4A",
            "输出电流",
            "峰值 4A 80ms",
            "峰值 14A 80ms",
        ),
    ],
)
def test_measurement_needs_its_own_cell_and_units(
    sandbox, mode, question, unrelated, label, correct, wrong
):
    add, ask = sandbox
    distractor = add(SPEC + f"| {unrelated} |\n| 时间 | 80ms |\n| 输入电流 | 2mA |")
    valid = add(SPEC + f"| {label} | {correct} |")
    invalid = add(SPEC + f"| {label} | {wrong} |")
    q = f"Probe7 {question}?"
    absent(ask(q, [distractor], mode=mode))
    absent(ask(q, [invalid], mode=mode))
    result = ask(q, [distractor, valid], mode=mode)
    assert result["outcome"] == "found"
    assert [s["value"] for s in result["results"]] == [correct]


def test_adjustable_bus_address_requires_an_explicit_range(sandbox):
    add, ask = sandbox
    fixed = add(SPEC + "| 通信方式 | I2C @ 0x40 |\n| 地址配置 | SPI 0x40 ~ 0x4F |")
    q = "Probe7 拨码开关配置的 I2C 地址范围是多少"
    absent(ask(q))
    other = add(SPEC + "| 地址配置 | 拨码开关选择 I2C 0x30 ~ 0x3F |\n| 通信接口 | I2C 默认 0x30 |")
    assert [r["value"] for r in ask(q)["results"]] == ["拨码开关选择 I2C 0x30 ~ 0x3F"]
    assert [r["value"] for r in ask("Probe7 默认 IIC 地址", [other])["results"]] == ["I2C 默认 0x30"]
    absent(ask("Probe7 默认 I2C 地址", [fixed]))


def test_look_up_two_revisions_with_distinct_battery_spec_labels(sandbox):
    add, ask = sandbox
    a = add(SPEC + "| 电池 | 131mAh |", "Mini Jet", sku="R100")
    b = add(SPEC + "| 电池规格 | 205 mAh 内置 |", "Mini Jet v1", sku="R100-V1")
    c = add(SPEC + "| 电池规格 | 3.7 V 可拆卸 |", "Mini Jet Plus", sku="R100-Plus")
    d = add(SPEC + "| 电池 | AA 电池架 |", "Board9", sku="M112")
    q = "R100 和 R100-V1 的电池容量各是多少毫安时"
    both = ask(q, [a, b, c])
    assert both["outcome"] == "found"
    assert [r["value"] for r in both["results"]] == ["131mAh", "205 mAh 内置"]
    assert both["results"][1]["attribute"] == "电池规格"
    assert both["results"][1]["matched_key"] == "battery_capacity"
    absent(ask("R100-Plus 电池容量是多少毫安时", [c]))
    absent(ask("M112 电池容量多少毫安时", [d]))


def test_connector_gender_disambiguation_requires_the_requested_interface(sandbox):
    add, ask = sandbox
    q = "Unit Link22 的 DB25 是公头还是母头"
    a = add(SPEC + "| 通信方式 | DB25 母头 |", "Unit Link22F")
    b = add(SPEC + "| 通信方式 | DB25 公头 |", "Unit Link22M")
    add(SPEC + "| 通信方式 | DB25 公头 |", "Unit Link23F")
    both = ask(q, limit=1)
    assert both["outcome"] == "ambiguous" and both["total"] == 2
    assert both["candidate_products"] == ["Unit Link22F", "Unit Link22M"]
    for asset, expected in ((a, "DB25 母头"), (b, "DB25 公头")):
        r = ask(q, [asset], filters={"product": asset["product"]})
        assert r["outcome"] == "found" and r["results"][0]["value"] == expected
        absent(ask(q.replace("DB25", "DB15"), [asset], filters={"product": asset["product"]}))


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_different_types_of_range_are_not_interchangeable(sandbox, mode):
    add, ask = sandbox
    stable = add(SPEC + "| 稳定通信距离 | 18M |")
    farthest = add(SPEC + "| 最远通讯距离 | 41m（正对） |")
    for doc, result in ((stable, "18M"), (farthest, "41m（正对）")):
        assert ask("Probe7 通讯距离", [doc], mode)["results"][0]["value"] == result
    for q, expected in (("稳定通信距离", "18M"), ("最大传输距离", "41m（正对）")):
        rows = ask("Probe7 " + q, mode=mode)["results"]
        assert [r["value"] for r in rows] == [expected]
    absent(ask("Probe7 室内通信距离", mode=mode))
    power = add(SPEC + "| 通信距离 | 120mW |")
    absent(ask("Probe7 通信距离", [power], mode))


def test_range_conditions_stay_on_the_same_link(sandbox):
    add, ask = sandbox
    add(SPEC + "|通讯距离 (P2P)|230m (100Kbps)，90m (800Kbps)|")
    for q, match in (("100Kbps", "230m (100Kbps)"), ("800 Kbps", "90m (800Kbps)")):
        result = ask(f"Probe7 P2P {q} 通信距离")
        assert result["outcome"] == "found"
        assert result["results"][0]["matched_condition"] == match
    for other in ("700 Kbps", "800 MHz", "FSK", "红外"):
        absent(ask("Probe7 " + other + " 通信距离"))


@pytest.mark.parametrize("symbol", ["uA", "μA", "µA"])
def test_sleep_current_in_microamps_preserves_port_and_voltage(sandbox, symbol):
    add, ask = sandbox
    one = "GPIO 供电 DC 5V@11.8" + symbol
    two = "Grove 供电 DC 3.3V@9.4" + symbol
    add(SPEC + f"| 休眠电流 | {one} / {two} |")
    for mode in ("facts", "search"):
        assert ask("Probe7 休眠电流", mode=mode)["outcome"] == "ambiguous"
        for condition, expected in (("GPIO 5V", one), ("Grove 3.3V", two)):
            answer = ask(f"Probe7 {condition} 供电的休眠电流", mode=mode)
            assert answer["outcome"] == "found"
            assert answer["results"][0]["matched_condition"] == expected
        for context in ["USB 5V", "Grove 5V", "GPIO 3.3V", "3.4V"]:
            absent(ask(f"Probe7 {context} 休眠电流", mode=mode))


def test_relative_and_absolute_accuracy_require_both_before_pagination(sandbox):
    add, ask = sandbox
    valid = add(SPEC + "|气压相对精度|典型 ±0.15 hPa|\n|气压绝对精度|典型 ±0.9 hPa|")
    question = "Probe7 气压计的相对和绝对精度典型值是多少"
    answer = ask(question, [valid], limit=1)
    assert answer["outcome"] == "found" and answer["total"] == 2
    assert len(answer["results"]) == 1
    partial = add(SPEC + "|气压相对精度|典型 ±0.15 hPa|\n|湿度绝对精度|典型 ±1%|")
    answer = ask(question, [partial])
    assert answer["outcome"] == "insufficient_evidence"
    assert [r["attribute"] for r in answer["results"]] == ["气压相对精度"]
    assert answer["coverage"]["missing_attributes"]["Probe7"] == ["accuracy"]


def test_sensitivity_preserves_exact_signal_state_and_power_unit(sandbox):
    add, ask = sandbox
    add(
        SPEC + "|LoRa 接收灵敏度|-117dBm（低速率模式）|\n"
        "|GPS 灵敏度|跟踪：-140dBm，重捕捉：-136dBm，冷启动：-128dBm|\n"
        "|红外灵敏度|1800 LSB/°C|"
    )
    selected = ask("Probe7 LoRa 低速率模式接收灵敏度是多少 dBm")
    assert selected["outcome"] == "found" and selected["total"] == 1
    assert selected["results"][0]["value"] == "-117dBm（低速率模式）"
    cold = ask("Probe7 GPS 冷启动灵敏度")
    assert cold["results"][0]["matched_condition"] == "冷启动：-128dBm"
    assert ask("Probe7 GPS 灵敏度")["outcome"] == "ambiguous"
    for missing in (
        "LoRa 高速率模式接收灵敏度",
        "LoRa 低速率模式接收灵敏度是多少 dB",
        "GPS 捕捉灵敏度",
        "GPS 温启动灵敏度",
        "麦克风灵敏度",
        "LoRa 冷启动灵敏度",
    ):
        absent(ask("Probe7 " + missing))


def test_wiring_and_address_coexistence_are_searchable_without_claiming_a_value(sandbox):
    add, ask = sandbox
    add(
        "这里的 I2C 端口直接相连，可使用不同地址的传感器。\n\n"
        "使用板载充电接口给电池充电。\n\n" + SPEC + "|电池容量|210mAh|"
    )
    for request in ("两个 I2C 传感器地址一样，接入后能区分吗", "电池充电用什么接口"):
        result = ask("Probe7 " + request)
        assert result["outcome"] == "found"
        assert result["results"][0]["type"] == "passage"
    absent(ask("Probe7 默认 I2C 地址是多少"))
    assert ask("Probe7 电池容量是多少")["results"][0]["value"] == "210mAh"


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize("extra_doc", [False, True])
@pytest.mark.parametrize(
    "ask",
    [
        "屏幕刷新率是多少",
        "摄像头帧率是多少",
        "摄像头夜视距离多远",
        "Flash 读取速度是多少",
        "麦克风采样率",
    ],
)
def test_component_identity_cannot_prove_its_other_measurements(sandbox, ask, mode, extra_doc):
    add, query = sandbox
    add(
        SPEC
        + "|触摸 IPS LCD 屏幕|2.0 英寸，320 x 240|\n|摄像头|GC0308@0.3 MP|\n|Flash|16MB|\n|麦克风|MIC2020|"
    )
    if extra_doc:
        add("配件原理图。", collection="schematics")
    result = query("Probe7 " + ask, mode=mode)
    absent(result)


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_distinctive_measurement_still_available_with_a_second_source(sandbox, mode):
    add, query = sandbox
    add(SPEC + "|屏幕|刷新率 60 Hz，分辨率 320 x 240|\n|Flash|16MB，读取速度 8MB/s|")
    add("配件原理图。", collection="schematics")
    for q, want in (
        ("屏幕刷新率是多少", "60 Hz"),
        ("屏幕分辨率", "320 x 240"),
        ("Flash 读取速度是多少", "8MB/s"),
        ("Flash 多大", "16MB"),
    ):
        answer = query("Probe7 " + q, mode=mode)
        assert answer["outcome"] == "found" and want in answer["results"][0]["value"]


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize(
    "question, supported",
    [
        ("摄像头帧率和屏幕刷新率分别是多少", []),
        ("Flash 容量和摄像头夜视距离分别是多少", ["Flash"]),
        ("屏幕刷新率和 Flash 容量是多少", ["Flash"]),
        ("屏幕和摄像头刷新率分别是多少", []),
        ("摄像头帧率和屏幕分辨率分别是什么", ["屏幕"]),
        ("屏幕分辨率和 Flash 读取速度", ["屏幕"]),
        ("屏幕分辨率和 Flash 容量分别是多少", ["Flash", "屏幕"]),
    ],
)
def test_multi_component_measurements_never_borrow_a_value_from_another_clause(
    sandbox, mode, question, supported
):
    add, query = sandbox
    add(SPEC + "|屏幕|2 英寸，320 x 240|\n|摄像头|GC0308@0.3 MP|\n|Flash|16MB|")
    add("配件原理图。", collection="schematics")
    result = query("Probe7 " + question, mode=mode)
    assert result["outcome"] == ("found" if len(supported) == 2 else "insufficient_evidence")
    assert sorted(r["attribute"] for r in result["results"]) == supported


def test_named_state_ends_before_a_sibling_group_with_subheadings(sandbox):
    add, ask = sandbox
    header = "待机状态：DC 5V@13.2uA"
    other = "工作状态：<br>低音量：5V@28mA<br>高音量：5V@94mA"
    add(SPEC + f"| 功耗 | {header}<br>{other} |")
    answer = ask("Probe7 在 5 V 供电时的待机电流是多少微安？")
    assert answer["outcome"] == "found"
    (row,) = answer["results"]
    assert row["matched_condition"] == header and row["unit"] == "uA"
    absent(ask("Probe7 工作电流是多少？"))
    absent(ask("Probe7 最大待机电流是多少？"))
    absent(ask("Probe7 在 3.3 V 供电时的待机电流是多少微安？"))


def test_nested_conditions_before_an_independent_state(sandbox):
    add, ask = sandbox
    header = "工作模式：DC 9.3V@0.12A"
    other = "待机模式：蓝灯亮：DC 5V@17uA；蓝灯灭 DC 5V@9uA"
    add(SPEC + f"| 功耗 | {other}<br>{header}<br>外设发射：3.3V@32mA |")
    answer = ask("Probe7 用 9.30 伏供电时的工作电流是多少安？")
    assert answer["outcome"] == "found" and answer["results"][0]["matched_condition"] == header
    absent(ask("Probe7 待机电流是多少？"))
    absent(ask("Probe7 工作电流多少毫安？"))


@pytest.mark.parametrize("mode", ["facts", "search"])
def test_current_in_ampere_hours_cannot_take_a_nearby_battery_value(sandbox, mode):
    add, ask = sandbox
    add(SPEC + "| 电池容量 | 800mAh |\n| 工作电流 | 32mA |\n| 功耗 | 待机状态：34uA |")
    for question in ("待机电流有多少毫安时？", "工作电流是多少 mAh?", "工作电流多少安时？"):
        absent(ask("Probe7 " + question, mode=mode))
    both = ask("Probe7 的工作电流和电池容量分别是多少", mode=mode)
    assert both["outcome"] == "found"
    assert {v["value"] for v in both["results"]} == {"32mA", "800mAh"}


@pytest.mark.parametrize(
    "header,value,unrelated",
    [
        ("最大灵敏度波长", "840 nm", "接收灵敏度"),
        ("峰值灵敏度波长典型值", "595 nm", "典型灵敏度"),
        ("麦克风灵敏度 / 信噪比", "-31 dB / 65 dB", "红外灵敏度"),
        ("TVOC 与 eCO2 测量精度", "TVOC: 3 ppb，eCO2: 30 ppm", "CO2 测量精度"),
    ],
)
def test_compound_field_is_not_a_single_qualified_measurement(sandbox, header, value, unrelated):
    add, ask = sandbox
    add(SPEC + f"| {header} | {value} |")
    exact = ask(f"Probe7 的{header}是什么？")
    assert exact["outcome"] == "found"
    (item,) = exact["results"]
    assert item["type"] == "fact" and item["attribute"] == header and item["value"] == value
    absent(ask("Probe7 " + unrelated))
    absent(ask(f"Probe7 {header}是多少 mA？"))


def test_compound_heading_never_stands_in_for_a_conditional_value(sandbox):
    add, ask = sandbox
    add(SPEC + "| GPS 跟踪和捕捉灵敏度 | 跟踪：-128 dBm，捕捉：-123 dBm |")
    assert ask("Probe7 GPS 跟踪和捕捉灵敏度")["outcome"] != "found"


def test_model_also_in_label(sandbox):
    add, ask = sandbox
    add(SPEC + "| Probe7 默认图像传输速率 | 24 fps |")
    for q in ("Probe7 默认图像传输速率", "Probe7 的 Probe7 默认图像传输速率是什么"):
        first = ask(q)["results"][0]
        assert first["type"] == "fact" and first["value"] == "24 fps"
    unknown = ask("Probe7 的 Probe8 默认图像传输速率是什么")
    assert unknown["outcome"] == "not_found" and not unknown["results"]


def test_frame_rate_must_not_fill_a_data_rate_or_broken_format_label(sandbox):
    add, ask = sandbox
    add(SPEC + "| 默认总线传输速率 | 18 fps |\n| 支持最大图像传输速率 | RGB565，YCbCr |")
    for field in ("默认总线传输速率", "支持最大图像传输速率"):
        result = ask("Probe7 的" + field + "是什么")
        assert not any(row["type"] == "fact" for row in result["results"])
