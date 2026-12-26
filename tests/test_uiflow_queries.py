"""Hardware references, class identifiers and scope-safe natural language lookup."""

import sqlite3

import pytest

from kb import knowledge, uiflow


@pytest.mark.parametrize(
    "q",
    [
        "UIFlow2 ACMeasureUnit.get_active_power_byte",
        "UIFlow2 如何调用 IMU.getAccel()？",
        "UIFlow 2.0 M5.Display.drawString",
        "UIFlow2 I2C.is_ready(0x38)",
        "UIFlow2 AtomicStepmotorBase.step",
        "UIFlow2 DetectionResult.h",
        "UIFlow2 qrcode.h",
        "UIFlow2 Response.json",
        "UIFlow2 IMU 初始化",
        "UIFlow2按钮单击",
        "UIFlow2 如何设置扬声器音量",
        "UIFlow2 I2C 扫描地址",
        "UIFlow2 CoreS3 端口引脚",
        "CoreS3 在 UIFlow2 的 Port A 默认引脚是什么？",
        "UIFlow2 CoreS3 端口",
        "UIFlow 2.0 Tab5 SCL SDA",
        "UIFlow2 AtomS3 GPIO 映射",
        "Which pins are used by UIFlow2 Port A?",
        "UIFlow2 board capabilities",
        "UIFlow2 firmware packages",
        "UIFlow2 支持哪些开发板",
        "UIFlow2 Cardputer 支持 M5UI 吗？",
        "What UIFlow2 boards support LVGL?",
    ],
)
def test_explicit_uiflow_operation_can_precede_tutorial_routing(q):
    assert uiflow.explicit(q)


@pytest.mark.parametrize(
    "q",
    [
        "UIFlow2",
        "UIFlow1.0 IMU.getAccel",
        "IMU.getAccel",
        "Button.wasClicked()",
        "UIFlow2 config.json",
        "UIFlow2 sketch.py",
        "UIFlow2 sample.m5f2",
        "UIFlow2 driver.h",
        "UIFlow2 drawing.step",
        "UIFlow2 上手教程",
        "UIFlow2 烧录固件",
        "UIFlow2 IMU 初始化教程",
        "UIFlow2 外接 Unit IMU 读取加速度",
        "UIFlow2 使用说明书.pdf",
        "UIFlow2 文档中心访问地址",
        "UIFlow2 example.org",
        "UIFlow2.5 M5.begin()",
        "UIFlow2 IMU.getAccel 和服务说明",
        "CoreS3 端口引脚",
        "UIFlow1.0 CoreS3 Port A",
        "UIFlow2.5 board pinout",
        "superUIFlow2 GPIO",
        "UIFlow2 网络端口",
        "UIFlow2 服务端口",
        "UIFlow2 文档中心端口号",
        "UIFlow2 端口 885",
        "UIFlow2 port number",
        "UIFlow2 uses TCP port 8080",
        "UIFlow2 端口供电电压",
        "UIFlow2 CoreS3 引脚接线教程",
        "UIFlow2 CoreS3 原理图引脚",
        "UIFlow2 CoreS3 pinout.pdf",
        "UIFlow2 board GPIO sample.py",
        "UIFlow2 下载开发板固件包",
        "UIFlow2 Wi-Fi 6 支持",
        "UIFlow2 开发板支持 Wi-Fi 6 吗",
        "UIFlow2 开发板支持蓝牙吗",
        "UIFlow2 的 Display.drawString 第四个参数能填颜色吗？想改字色要查什么方法？",
        "UIFlow 2.0 的 M5.Display.drawString() 第 4 个入参如何设置？",
        "UIFlow2 how do I set the fourth argument of Display.drawString()?",
    ],
)
def test_generic_files_products_other_releases_and_tutorials_stay_distinct(q):
    assert not uiflow.explicit(q)


@pytest.fixture
def library():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    records = []

    def add(
        text,
        *,
        subject="Probe",
        role="api_reference",
        locale="en",
        family="hardware",
        product="UIFlow2",
        collection="uiflow2-docs",
    ):
        sid = str(len(records) + 1)
        asset = {
            "asset_id": sid,
            "doc_id": "d" + sid,
            "revision": 1,
            "product": product,
            "collection": collection,
            "role": role,
            "locale": locale,
            "family": family,
            "subject": subject,
            "path": sid + ".md",
        }
        knowledge.publish(db, asset, knowledge.parse(asset, text.encode()))
        records.append(asset)
        return asset

    def find(q, allowed=None, **extra):
        return knowledge.query(
            db, records if allowed is None else allowed, {"q": q, "limit": 1, **extra}, "search"
        )

    try:
        yield add, find
    finally:
        db.close()


@pytest.mark.parametrize(
    "method",
    [
        "DisplayUnit.get_brightness",
        "SensorChain.get_adc12",
        "ConsoleDriver.readRate",
        "TimerIO.Port.read",
        "CAN.is",
        "Response.json",
        "Point.h",
        "Device.step",
    ],
)
def test_dotted_names_survive_model_extraction_and_prose_stop_words(library, method):
    add, find = library
    doc = add("### `" + method + "`\n\nSee " + (method + " ") * 5)
    add("### " + method + "()\n\n" + method + "()", role="example")
    add("### " + method + "()\n\nOther source", collection="products-docs", product="SomeProduct")
    for q in [method, "UIFlow2 " + method, "UIFlow 2.0 " + method + "()？"]:
        result = find(q, allowed=[doc] if q == method else None)
        assert result["outcome"] == "found", q
        row = result["results"][0]
        assert row["citation"]["asset_id"] == doc["asset_id"] and row["citation"]["line_start"] == 1
        assert abs(sum(row["scores"].values()) - row["score"]) < 0.00001
    for q in [method + "X", method + ".missing", "WrongBoard98 " + method]:
        assert not find("UIFlow2 " + q)["results"]


def test_preserve_declared_case_language_and_explicit_permissions(library):
    add, find = library
    alias = add("### `DemoBus.config_OTAA`\n\nVariant\n\n### `DemoBus.config_otaa`\n\nVariant")
    localized = add("### `DemoBus.config_OTAA`\n\n译文", locale="zh_CN")
    for name, line in [("config_OTAA", 1), ("config_otaa", 5)]:
        found = find("UIFlow2 DemoBus." + name)["results"][0]
        assert found["citation"]["asset_id"] == alias["asset_id"]
        assert found["citation"]["line_start"] == line
    # Origin language only breaks ties among visible candidates.
    found = find("UIFlow2 DemoBus.config_OTAA", allowed=[localized])["results"][0]
    assert found["citation"]["asset_id"] == localized["asset_id"]
    assert not find("UIFlow2 DemoBus.config_OTAA", allowed=[])["results"]


def test_explicit_call_wrappers_still_prefer_the_declaration(library):
    add, find = library
    doc = add("### IMU.getAccel()\n\nPrimary declaration")
    add("### 读取加速度\n\n如何调用 IMU.getAccel() IMU.getAccel() IMU.getAccel()")
    for q in (
        "如何调用 IMU.getAccel()？",
        "IMU.getAccel 怎么用",
        "IMU.getAccel 的返回值",
        "IMU.getAccel 怎么使用？",
        "IMU.getAccel 如何调用",
        "IMU.getAccel 的参数有哪些？",
        "How do I use IMU.getAccel?",
    ):
        assert uiflow.explicit("UIFlow2 " + q)
        hit = find("UIFlow2 " + q)["results"][0]
        assert hit["citation"]["asset_id"] == doc["asset_id"]
        assert hit["citation"]["line_start"] == 1
    assert not find("UIFlow2 IMU.getAccel(OtherBoard999)")["results"]
    bus = add("### I2C.readfrom_mem(addr, register, n)\n\nRead a register.")
    for args in ("0x38,1,2", "0X38, 0x02, 1"):
        hit = find(f"UIFlow2 如何调用 I2C.readfrom_mem({args})？")["results"][0]
        assert hit["citation"]["asset_id"] == bus["asset_id"]
    assert not find("UIFlow2 I2C.readfrom_mem(OtherBoard999,0x38,2)")["results"]
    assert not find("UIFlow2 0x38 I2C.readfrom_mem")["results"]


def test_directed_operations_need_a_unique_current_declaration(library):
    add, find = library
    methods = (
        "TXTimestamp",
        "receive_timestamp",
        "setRxCallback",
        "set_tx_callback",
        "set_rx_timeout",
        "set_rx_after_tx_delay",
        "getFrequency",
        "set_frequency",
        "send",
        "set_output_power",
        "startRecv",
    )
    body = "\n\n".join(f"### StampBeacon.{name}()\n\nExplanation." for name in methods)
    page = add(body, family="stamp", subject="Stamp Beacon")
    add(body, family="stamp", subject="Stamp Beacon Pro")
    add(body, family="stamp", subject="Stamp Beacon", role="example")
    for ask, method in (
        ("怎么看发送时间戳", "TXTimestamp"),
        ("怎么获取最近的接收时间戳", "receive_timestamp"),
        ("怎么为收到的数据注册回调", "setRxCallback"),
        ("如何注册发送回调", "set_tx_callback"),
        ("怎样设置接收超时", "set_rx_timeout"),
        ("设置发送后自动接收的延迟", "set_rx_after_tx_delay"),
        ("如何读取频率", "getFrequency"),
        ("怎么调整频率", "set_frequency"),
        ("如何发送数据", "send"),
        ("怎么设置发射功率", "set_output_power"),
        ("如何开始接收", "startRecv"),
    ):
        q = "UIFlow2 Stamp Beacon " + ask
        assert uiflow.explicit(q)
        row = find(q)["results"][0]
        assert row["citation"]["asset_id"] == page["asset_id"]
        assert row["heading"] == f"StampBeacon.{method}()"
    for ask in (
        "Stamp Beacon 如何读取时间戳",
        "Stamp Beacon Plus 如何读取接收时间戳",
        "Stamp Beacon 如何设置接收后自动发送的延迟",
        "Stamp Beacon 如何注册发送和接收回调",
        "Stamp Beacon 如何设置接收超时和接收回调",
        "Stamp Beacon 如何获取之前发送的数据",
        "Stamp Beacon 如何读取发射功率",
        "Stamp Beacon 怎么判断发送是否成功",
        "Stamp Beacon 如何取消注册发送回调",
        "Stamp Beacon 如何获取并设置频率",
        "Stamp Beacon 如何设置带宽",
        "Stamp Beacon V9 如何开始接收",
    ):
        assert not find("UIFlow2 " + ask)["results"], ask
    query = "UIFlow2 StampBeacon 怎么获取收到的时间戳"
    assert find(query)["results"][0]["citation"]["asset_id"] == page["asset_id"]
    assert not find(query, allowed=[page | {"indexed_revision": 0}])["results"]
    add("### StampBeacon.rx_timestamp()", family="stamp", subject="Stamp Beacon")
    assert not find(query)["results"]
    assert find(query, allowed=[page])["outcome"] == "found"


def test_a_short_class_alias_needs_page_local_proof(library):
    add, find = library
    decl = "## class StampMX\n\n### StampMX.get_frequency()\n\nRead."
    add(decl, family="stamp", subject="Stamp Monitor Plus")
    add(
        "# Stamp Monitor X\n\nStampMX is the driver for Stamp Monitor X.\n\n" + decl,
        family="stamp",
        subject="Stamp Monitor X",
    )
    assert not find("UIFlow2 Stamp Monitor Plus 如何获取频率")["results"]
    assert (
        find("UIFlow2 Stamp Monitor X 如何获取频率")["results"][0]["heading"]
        == "StampMX.get_frequency()"
    )


def test_m5ui_properties_and_scope_do_not_cross_components(library):
    add, find = library
    slider = add(
        "### M5Slider.set_range()\n\nBounds.\n\n### M5Slider.set_value()\n\nWrite."
        "\n\n### M5Slider.get_value()\n\nRead.\n\n### M5Slider.get_max_value()\n\nLimit.",
        family="m5ui",
        subject="M5Slider",
    )
    add("### M5Label.get_value()\n\n设置滑块范围。", family="m5ui", subject="M5Label")
    add("### M5Slider.get_value()\n\nCurrent value.", family="hardware", subject="M5Slider")
    add("### M5Slider.set_value()\n\n写入。", family="m5ui", subject="M5Slider", locale="zh_CN")
    add(
        "### M5Dropdown.add_option()\n\nAdd.\n\n### M5Dropdown.clear_options()\n\nRemove.",
        family="m5ui",
        subject="M5Dropdown",
    )
    for q, name in (
        ("设置滑块取值范围", "M5Slider.set_range"),
        ("设置滑块的值", "M5Slider.set_value"),
        ("读取滑块当前值", "M5Slider.get_value"),
        ("读取滑块最大值", "M5Slider.get_max_value"),
        ("下拉框如何插入选项", "M5Dropdown.add_option"),
        ("下拉菜单怎样清空选项", "M5Dropdown.clear_options"),
    ):
        assert find("UIFlow2 M5UI " + q)["results"][0]["heading"] == name + "()"
    assert not find("UIFlow2 M5UI 怎么设置标签的值")["results"]
    assert not find("UIFlow2 M5UI 怎么设置滑块文字大小")["results"]
    assert not find("UIFlow2 M5UI 怎么设置滑块和标签的值")["results"]
    assert not find("UIFlow2 M5UI 滑块怎么设置范围", allowed=[])["results"]
    assert not find("UIFlow2.1 M5UI 如何读取滑块当前值")["results"]
    assert (
        find("UIFlow2 M5Slider.get_value 怎么用")["results"][0]["citation"]["asset_id"]
        == slider["asset_id"]
    )


def test_selection_contrasts_require_the_declared_return_type(library):
    add, find = library
    add(
        "### M5Roller.get_selected()\n\nGet the selected index."
        "\n\n### M5Roller.get_selected_str()\n\nReturn the text of the selected item.",
        family="m5ui",
        subject="M5Roller",
    )
    add("### M5Dropdown.get_selected()\n\nGet the selection.", family="m5ui", subject="M5Dropdown")
    for ask, phrase in (
        ("编号而不是文字", "selected index"),
        ("文字而不是编号", "the text"),
        ("索引而非文本", "selected index"),
        ("字符串而非索引", "the text"),
    ):
        row = find(f"UIFlow2 M5UI 如何获取滚轮选中项的{ask}？")["results"][0]
        assert phrase in row["snippet"]
    assert not find("UIFlow2 M5UI 如何获取下拉框选中项的下标")["results"]
    assert not find("UIFlow2 M5UI 怎么获取滚轮选中项的编号和文字")["results"]


def test_board_scoped_functions_do_not_cross_sections_or_assume_options(library):
    add, find = library
    camera = add(
        "# camera\n\n## Bloom7 and Iris XL camera\n\n### snapshot(*, into=None)\n\n"
        "Reuses a buffer with into=frame.\n\n### capture() -> bytes\n\nRaw RGB565 bytes.\n\n"
        "## Bloom7 Pro camera\n\n### camera.snapshot()\n\nReturns a fresh image.\n\n"
        "### camera.capture()\n\nCompressed bytes.",
        family="advanced",
        subject="camera",
    )
    add("### camera.snapshot()\n\nBloom7", family="advanced", subject="image")
    for q, content in (
        ("Iris XL 摄像头怎样复用图像对象", "Reuses"),
        ("Bloom7 相机如何获取 RGB565 原始字节", "Raw"),
        ("Bloom7 Pro camera.snapshot()", "Returns"),
        ("Bloom7 camera.snapshot(into=target)", "Reuses"),
        ("Bloom7 camera.capture()", "Raw"),
        ("Bloom7 Pro camera.capture()", "Compressed"),
    ):
        answer = find("UIFlow2 " + q)["results"][0]
        assert answer["citation"]["asset_id"] == camera["asset_id"]
        assert answer["snippet"].startswith(content)
    for q in (
        "Bloom7 Pro 相机如何复用旧帧",
        "Bloom7 Pro 相机怎么读取 RGB565 原始字节",
        "Bloom7 Pro camera.snapshot(into=target)",
        "Bloom7 camera.snapshot(12)",
        "Bloom7 Lite camera.snapshot()",
        "Iris camera.capture()",
        "Bloom7 增强版 camera.capture()",
        "Bloom7 camera.capture 怎么复用帧",
        "相机怎样复用旧帧",
    ):
        assert not find("UIFlow2 " + q)["results"], q
    # A bare dotted identifier retains the published declaration exactly.
    assert find("UIFlow2 camera.snapshot 怎么用")["results"][0]["snippet"] == "### camera.snapshot()"


def test_power_and_display_prose_respect_qualifiers(library):
    add, find = library
    add(
        "### Power.setChargeCurrent(ma)\n\nSet current.\n\n"
        "On Orchid and Camellia Pro, there are fixed steps.\n\n"
        "On Iris, this operation is not supported.",
        family="system",
        subject="Power",
    )
    add(
        "### M5.Display.textWidth(text)\n\nPixels.\n\n### M5.Display.drawString(text)\n\nDraw."
        "\n\n### M5.Display.fontHeight(font)\n\nHeight.",
        subject="Display",
    )
    for model in ("Orchid", "Camellia Pro"):
        row = find(f"UIFlow2 {model} 如何设置电池充电电流")["results"][0]
        assert row["snippet"].startswith("On Orchid")
    for model in ("Camellia", "Iris", "Orchid XS", "Orchid 高级版"):
        assert not find(f"UIFlow2 {model} 如何设置电池充电电流")["results"]
    for prefix in ("M5.Display", "屏幕"):
        assert find(f"UIFlow2 {prefix} 如何测量字符串的像素宽度")["results"][0]["snippet"] == "Pixels."
        assert find(f"UIFlow2 {prefix} 如何测量字体高度")["results"][0]["snippet"] == "Height."
        assert not find(f"UIFlow2 {prefix} 怎么设置这段文字的宽度")["results"]
    assert not find("UIFlow2 如何读取电池充电电流")["results"]


def test_hardware_operation_disambiguation_survives_extension_terms(library):
    add, find = library
    add(button_manual(), subject="Button")
    add(
        "### Speaker.getVolume()\n\nRead.\n\n### Speaker.setVolume(v)\n\nChange.",
        subject="Speaker",
    )
    assert (
        find("UIFlow2 在 Unit Iris2 上如何给 BtnA 注册回调")["results"][0]["heading"]
        == "Button.setCallback()"
    )
    assert find("UIFlow2 怎么读喇叭音量")["results"][0]["snippet"] == "Read."
    assert find("UIFlow2 如何修改扬声器当前音量")["results"][0]["snippet"] == "Change."
    assert not find("UIFlow2 怎么获取并设置扬声器音量")["results"]


@pytest.mark.parametrize(
    "query",
    [
        "如何更换电池",
        "M5UI 下拉菜单教程",
        "相机预览示例",
        "M5UI 按钮文字示例文件.py",
        "M5UI 滑块如何设置数值的积木",
        "安装 M5UI 控件固件",
        "Stamp Beacon 的固件下载",
        "Unit Beacon 接线说明",
        "电池的充电电流是多少",
    ],
)
def test_unrelated_questions_do_not_take_the_method_route(query):
    assert not uiflow.explicit("UIFlow2 " + query)


def test_board_references_promote_the_exact_controller_cell_only(library):
    add, find = library
    fallback = add("# Intro\n\nAtomS3 GPIO 映射 AtomS3 GPIO 映射")
    pins = add(
        "# Board Port Pins\n\n- Board: AtomS3, AtomS3U | SCL: 1 | SDA: 2",
        family="quick-reference",
        role="reference",
    )
    packages = add(
        "## Firmware Packages\n\n- Board: Cardputer | m5ui/LVGL: No"
        "\n\n- Board: CardputerADV | m5ui/LVGL: No",
        family="quick-reference",
        role="reference",
        subject="Board Capabilities",
    )
    ask = "UIFlow2 AtomS3 GPIO 映射"
    hit = find(ask)["results"][0]
    assert hit["citation"]["asset_id"] == pins["asset_id"] and hit["citation"]["line_start"] == 3
    assert find(ask, allowed=[fallback])["results"][0]["citation"]["asset_id"] == fallback["asset_id"]
    for model, line in [("Cardputer", 3), ("Cardputer ADV", 5)]:
        hit = find(f"UIFlow2 {model} 支持 M5UI 吗？")["results"][0]
        assert (
            hit["citation"]["asset_id"] == packages["asset_id"]
            and hit["citation"]["line_start"] == line
        )
    assert not find("UIFlow2 AtomS7 GPIO 映射")["results"]
    add("## Unrelated\n\nAtomS3 I2C SCL SDA AtomS3 I2C SCL SDA", family="unit")
    for pins_query in ("UIFlow2 AtomS3 I2C SCL SDA", "UIFlow2 AtomS3 I2C 引脚"):
        hit = find(pins_query)["results"][0]
        assert hit["citation"]["asset_id"] == pins["asset_id"] and hit["citation"]["line_start"] == 3
    assert not find("UIFlow2 AtomS7 I2C 引脚")["results"]
    assert not find("UIFlow2 AtomS3 I2C SCL SDA", allowed=[fallback])["results"]
    hit = find("UIFlow2 固件包")["results"][0]
    assert hit["citation"]["asset_id"] == packages["asset_id"]
    pages = {pins["asset_id"]: pins}
    cell = {
        "asset_id": pins["asset_id"],
        "heading": "Board Port Pins",
        "snippet": "- Board: AtomS3 | SCL: 1",
    }
    for text in ("AtomS3 串口引脚", "AtomS3 SPI pins", "AtomS3 Port B"):
        guide = uiflow.focus(pages, text, [])
        assert not guide or guide.priority(cell)[0]


def test_full_controller_lists_take_precedence_over_partial_package_table(library):
    add, find = library
    add("## Firmware Packages\n\n- Board: Sample | m5ui/LVGL: No")
    index = add(
        "# Get Started\n\nCurrently UIFlow2 supports the following boards:\n\nModel list",
        family="get-started",
        role="tutorial",
        subject="Get Started",
    )
    ui = add(
        "## Supported Controllers\n\nThe controller list for LVGL and M5UI.",
        family="m5ui",
        subject="M5UI",
    )
    for q, doc in (("UIFlow2 支持哪些开发板", index), ("What UIFlow2 boards support LVGL?", ui)):
        hit = find(q)["results"][0]
        assert hit["citation"]["asset_id"] == doc["asset_id"] and hit["citation"]["line_start"] == 3


@pytest.mark.parametrize(
    "subject,question,method",
    [
        ("IMU", "IMU 初始化", "M5.begin"),
        ("IMU", "如何获取加速度", "IMU.getAccel"),
        ("Button", "按钮单击", "Button.wasSingleClicked"),
        ("Button", "按键双击", "Button.wasDoubleClicked"),
        ("Button", "按键回调", "Button.setCallback"),
        ("Mic", "麦克风录音", "Mic.record"),
        ("RTC", "RTC 获取时间", "RTC.datetime"),
        ("Speaker", "调节扬声器音量", "Speaker.setVolume"),
        ("Display", "显示屏显示文本", "M5.Display.drawString"),
    ],
)
def test_match_chinese_hardware_questions_to_the_documented_operation(
    library, subject, question, method
):
    add, find = library
    add("## " + question + "\n\n" + question * 5, subject="Other", family="unit", locale="zh_CN")
    add("### " + method + "()\n\nEnglish explanation.", subject=subject)
    correct = add("### 说明 · " + method + "()\n\n操作说明与参数。", subject=subject, locale="zh_CN")
    hit = find("UIFlow2 " + question)["results"][0]
    assert hit["citation"]["asset_id"] == correct["asset_id"]
    assert hit["citation"]["line_start"] == 3 and method in hit["heading"]


def test_no_implicit_hardware_scope_for_explicit_units_or_other_collections(library):
    add, find = library
    built_in = add("### IMU.getAccel()\n\n读取加速度。", subject="IMU")
    external = add(
        "### IMUUnit.get_accelerometer()\n\n外接 Unit IMU 读取加速度。",
        subject="IMU Unit",
        family="unit",
    )
    question = "UIFlow2 外接 Unit IMU 读取加速度"
    assert find(question)["results"][0]["citation"]["asset_id"] == external["asset_id"]
    assert (
        find("UIFlow2 读取加速度", allowed=[external])["results"][0]["citation"]["asset_id"]
        == external["asset_id"]
    )
    assert not find("UIFlow2 MissingSensor77 读取加速度")["results"]
    assert not find("ESP32-S3 支持 Wi-Fi 6 吗", allowed=[built_in, external])["results"]


# Exercise the same text layouts as the public API guide. Controller labels
# and capabilities are fixture data and must be taken from the current table.
MATRIX = """# Button

    | Controller | BtnA | BtnB | BtnC | BtnPWR |
    | Orchid7    | |S|  |      | |S|  | |S|    |
    | Orchid7 XS |      | |S|  |      |        |
    | Unit Iris2 | |S|  |      |      |        |

"""
BUTTONS = (
    "isPressed",
    "wasPressed",
    "isReleased",
    "wasReleased",
    "isHolding",
    "wasHold",
    "wasClicked",
    "wasSingleClicked",
    "wasDoubleClicked",
    "setCallback",
    "removeCallback",
)


def button_manual(zh=False):
    intro = "说明 · " if zh else ""
    return ("# Button\n\n" if zh else MATRIX) + "\n\n".join(
        f"### {intro}Button.{name}()\n\nExplanation {i}." for i, name in enumerate(BUTTONS)
    )


@pytest.mark.parametrize(
    "q,method,locale",
    [
        ("UIFlow2 怎么知道 BtnA 现在被按下了？", "isPressed", "zh_CN"),
        ("Which method tells me whether button C is pressed in UIFlow 2.0?", "isPressed", "en"),
        ("UIFlow2 检测按键 A 从松开变成按下的事件", "wasPressed", "zh_CN"),
        ("UIFlow2 how to check if BtnB was just pressed?", "wasPressed", "en"),
        ("UIFlow2 读取 B 键的当前松开状态", "isReleased", "zh_CN"),
        ("How do I detect when BtnA was released in UIFlow2?", "wasReleased", "en"),
        ("UIFlow2 如何检测 BtnA 正在长按？", "isHolding", "zh_CN"),
        ("UIFlow2 检测按键长按事件", "wasHold", "zh_CN"),
        ("UIFlow2 判断 BtnA 还在长按", "isHolding", "zh_CN"),
        ("How do I determine whether button A is pressed in UIFlow2?", "isPressed", "en"),
        ("How do I detach a callback from BtnB in UIFlow2?", "removeCallback", "en"),
        ("UIFlow2 detect each short click on button A", "wasClicked", "en"),
        ("UIFlow2 确认一次单击按钮的方法", "wasSingleClicked", "zh_CN"),
        ("UIFlow2 double click on BtnB", "wasDoubleClicked", "en"),
        ("UIFlow2 为 BtnC 注册长按回调", "setCallback", "zh_CN"),
        ("UIFlow2 how to remove the callback for button B?", "removeCallback", "en"),
    ],
)
def test_button_state_event_and_callback_are_distinct(library, q, method, locale):
    add, find = library
    add("### Button.isPressed()\n\nWrong class", subject="Button", family="unit")
    add("### Button.wasPressed()\n\nMisleading sample", subject="Button", role="example")
    guides = {
        lang: add(button_manual(lang == "zh_CN"), subject="Button", locale=lang)
        for lang in ("en", "zh_CN")
    }
    assert uiflow.explicit(q)
    hit = find(q)["results"][0]
    assert hit["citation"]["asset_id"] == guides[locale]["asset_id"]
    assert hit["heading"].endswith(f"Button.{method}()")
    assert hit["snippet"] == f"Explanation {BUTTONS.index(method)}."


def test_button_qualified_calls_and_supported_board_must_share_authorized_revision(library):
    add, find = library
    matrix = add(button_manual(), subject="Button")
    other = add(button_manual(True), subject="Button", locale="zh_CN")
    q = "UIFlow2 中用哪个方法判断 Orchid7 XS 的 BtnB 是否按下？"
    hit = find(q, limit=2)
    first, proof = hit["results"]
    assert first["citation"]["asset_id"] == other["asset_id"] and "Button.isPressed" in first["heading"]
    assert proof["citation"]["asset_id"] == matrix["asset_id"] and "Orchid7 XS" in proof["snippet"]
    assert find(q, limit=1)["results"] == [first]
    assert not find(q, allowed=[other])["results"]
    assert not find(q, allowed=[matrix | {"indexed_revision": 0}, other])["results"]
    other["source_rev"] = "a" * 40
    matrix["source_rev"] = "b" * 40
    assert find(q)["results"][0]["citation"]["asset_id"] == matrix["asset_id"]
    direct = find("UIFlow2 M5.BtnC.wasPressed() 的返回值")["results"][0]
    assert direct["snippet"] == "### Button.wasPressed()"
    for named in (
        "UIFlow2 在 Orchid7 上用 BtnA 的 isPressed() 怎么判断？",
        "How do I check Button.isPressed() on Unit Iris2 using UIFlow2?",
    ):
        call, table = find(named, limit=2)["results"]
        assert call["snippet"] == "### Button.isPressed()" and "Controller" in table["snippet"]
    assert (
        "Button.isPressed"
        in find("UIFlow2 在 Unit Iris2 上如何判断 BtnA 按下？")["results"][0]["heading"]
    )


@pytest.mark.parametrize(
    "q",
    [
        "UIFlow2 在 Orchid7 上怎么判断 BtnB 被按下？",
        "UIFlow2 在 Orchid7 XS 上怎么判断 BtnA 被按下？",
        "UIFlow2 在 Orchid7 X 上怎么判断 BtnB 被按下？",
        "UIFlow2 在 Orchid7 X 上怎么判断 BtnA 被按下？",
        "UIFlow2 在 Orchid7 Y 上怎么判断 BtnA 被按下？",
        "UIFlow2 在 Orchid7 A 上怎么判断 BtnA 被按下？",
        "UIFlow2 在 Orchid7 增强版上怎么判断 BtnA 被按下？",
        "UIFlow2 检测 BtnA 按下的时长要用什么？",
        "UIFlow2 按钮电压是几伏？",
        "UIFlow2 怎么检测 Orchid7 v99 的 BtnA 双击？",
        "UIFlow2 如何判断 BtnQ 被按下？",
        "UIFlow2 Orchid7 BtnA.isPressedExtended()",
        "UIFlow2 M5.BtnX.wasReleased()",
        "UIFlow2.1 如何判断 BtnA 按下？",
        "UIFlow 1.0 Button.wasPressed()",
        "UIFlow 2.0.1 Button.isPressed",
        "UIFlow2 的 Button.isPressed() 和 Button.wasPressedPlus() 有什么不同？",
    ],
)
def test_unknown_releases_models_slots_or_methods_are_not_other_apis(library, q):
    add, find = library
    add(button_manual() + "\n\nRead isPressed() and wasPressed() separately.", subject="Button")
    assert not find(q)["results"]


def test_comparison_requires_one_passage_explaining_both_methods(library):
    add, find = library
    add(button_manual(), subject="Button")
    q = "UIFlow2 Button.isPressed() 和 Button.wasPressed() 有什么区别？"
    assert not find(q)["results"]
    explanation = "isPressed() reports a state, wasPressed() detects a transition."
    add("## Button events\n\n" + explanation, subject="Button")
    assert find(q)["results"][0]["snippet"] == explanation
    same = find("UIFlow2 怎么区分 BtnA.wasPressed() 与 BtnA.isPressed()？")["results"]
    assert same[0]["snippet"] == explanation
    state = "How to distinguish a button press event from a pressed state in UIFlow2?"
    assert find(state)["results"][0]["snippet"] == explanation


def test_compare_method_description_with_the_declaration_it_belongs_to(library):
    add, find = library
    add(
        MATRIX + "* BtnPWR reports wasHold() but not isHolding().\n\n"
        "if BtnA.wasHold():\nprint(BtnA.isHolding())",
        subject="Button",
    )
    q = "UIFlow2 怎么区分 BtnA 长按事件和当前按住状态？"
    assert not find(q)["results"]
    detail = "This is an event. For the ongoing state, use isHolding()."
    add("### Button.wasHold()\n\n" + detail, subject="Button")
    assert find(q)["results"][0]["snippet"] == detail
    assert not find("UIFlow2 如何区分 BtnB 的 wasHoldPlus 和 isHolding？")["results"]


def test_no_sample_rate_accessor_is_not_a_setter(library):
    add, find = library
    add("### Mic.setSampleRate(rate)\n\nSet the rate.", subject="Mic")
    assert not find("UIFlow2 获取麦克风的当前采样率用哪个方法？")["results"]
    add("### Mic.getSampleRate()\n\nRead the rate.", subject="Mic")
    assert (
        find("UIFlow2 获取麦克风的当前采样率用哪个方法？")["results"][0]["snippet"] == "Read the rate."
    )


def test_key_specific_limits_precede_generic_state_description(library):
    add, find = library
    warning = "* BtnPWR 无法通过 isPressed() 判断是否按住。"
    add(MATRIX + warning + "\n\n### Button.isPressed()\n\nGeneric state.", subject="Button")
    assert find("UIFlow2 如何判断 BtnPWR 当前被按下？")["results"][0]["snippet"] == warning
    assert find("UIFlow2 如何判断 BtnA 当前被按下？")["results"][0]["snippet"] == "Generic state."


@pytest.mark.parametrize(
    "topic,methods,q,index",
    [
        (
            "Speaker",
            ["setVolume", "getVolume", "getVolumePercentage"],
            "How do I read the speaker volume percentage in UIFlow2?",
            2,
        ),
        ("Mic", ["record", "isRecording", "setSampleRate"], "UIFlow2 set microphone sample rate", 2),
        ("RTC", ["datetime", "local_datetime", "timezone"], "UIFlow2 读取 RTC 本地时间", 1),
        ("Display", ["width", "height", "textWidth"], "UIFlow2 读取屏幕垂直分辨率的方法", 1),
        ("Display", ["width", "height", "textWidth"], "Which UIFlow2 API gets screen width?", 0),
        ("Display", ["fillScreen", "clear"], "How can I clear the display in UIFlow2?", 1),
        ("Display", ["drawRect", "fillRect", "drawRoundRect"], "UIFlow2 在屏幕上绘制实心矩形", 1),
        ("Touch", ["getX", "getY", "getCount"], "UIFlow2 how to read the Y coordinate of a touch?", 1),
        ("I2C", ["scan", "readfrom_mem", "writeto_mem"], "UIFlow2 如何向 I2C 寄存器写数据？", 2),
    ],
)
def test_semantically_close_operations_do_not_share_an_answer(library, topic, methods, q, index):
    add, find = library
    add("\n\n".join(f"### {topic}.{m}()\n\nDetail {i}" for i, m in enumerate(methods)), subject=topic)
    assert uiflow.explicit(q)
    hit = find(q)["results"][0]
    assert hit["heading"] == f"{topic}.{methods[index]}()" and hit["snippet"] == f"Detail {index}"


def test_imu_sensor_column_can_vary_independently_by_board(library):
    add, find = library
    add(
        "# IMU\n\n| Controller | Accelerometer + Gyro | Magnetometer |\n"
        "| Orchid7 | Sensor | None |\n| Orchid7 XS | Other | Compass |\n\n"
        "### IMU.getMag()\n\nRead field\n\n### IMU.getAccel()\n\nRead acceleration",
        subject="IMU",
    )
    assert not find("UIFlow2 读取 Orchid7 的 IMU 磁场")["results"]
    assert find("UIFlow2 读取 Orchid7 XS 的 IMU 磁场")["results"][0]["snippet"] == "Read field"
    assert find("UIFlow2 读取 Orchid7 的 IMU 加速度")["results"][0]["snippet"] == "Read acceleration"


def test_mixed_http_mcp_operation_preserves_scope_and_exact_readback(store, admin, monkeypatch):
    from kb.app import create_app
    from kb.center import CENTER
    from kb.db import transaction
    from kb.worker import run
    from tests.test_center_api import item, tool
    from tests.test_lan import HOST, session
    from tests.test_models import seed

    api = "uiflow2-docs"
    seed(
        store,
        button_manual(),
        collection=api,
        product="UIFlow2",
        family="hardware",
        role="api_reference",
        locale="en",
        subject="Button",
    )
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (CENTER,))
    item(store, "zh_CN/uiflow2/overview.md", "# UIFlow2 设备配置\n\n按钮教程和按下示例。")
    assert run(store, once=True) == {"ready": 1}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{CENTER},{api}")
    question = "UIFlow2 中通过什么方法判断 BtnA 被按下？"
    with session(create_app(store)) as h:
        args = {"q": question, "limit": 1}
        result = h.post("/api/v1/search", json=args).raise_for_status().json()
        assert result == tool(h, "search", **args)
        row = result["results"][0]
        assert row["heading"] == "Button.isPressed()" and row["snippet"] == "Explanation 0."
        assert {"title", "content"} <= row["scores"].keys()
        cite = row["citation"]
        assert cite["collection"] == api
        pin = {k: cite[k] for k in ("asset_id", "doc_id", "revision")}
        read = tool(
            h, "search", read={**pin, "line": cite["line_start"], "limit": len(row["snippet"])}
        )["read"]
        assert read["text"] == row["snippet"]
        assert not tool(h, "search", q=question, filters={"locale": "zh_CN"})["results"]
        for it in tool(h, "search", q=question, collections=[CENTER])["results"]:
            assert it["citation"]["collection"] == CENTER
    monkeypatch.setenv("KB_LAN_COLLECTIONS", CENTER)
    with session(create_app(store)) as h:
        assert h.post("/api/v1/search", json={"q": question, "collections": [api]}).status_code == 403
        assert all(
            r["citation"]["collection"] == CENTER for r in tool(h, "search", q=question)["results"]
        )


def test_press_and_release_and_the_main_loop_are_distinct(library):
    add, find = library
    sequence = "Call M5.update() at the start of each iteration."
    pair = "Then read wasPressed() and wasReleased() before the next update."
    add(MATRIX + sequence + "\n\n" + pair, subject="Button")
    assert find("UIFlow2 主循环如何更新按键状态？")["results"][0]["snippet"] == sequence
    assert find("UIFlow2 如何检测 BtnB 按下和松开事件？")["results"][0]["snippet"] == pair


def test_files_product_specs_and_tutorials_keep_their_own_routes():
    for q in (
        "UIFlow2 I2C end device connection tutorial",
        "UIFlow2 按钮电压及主板原理图",
        "UIFlow2 读取 IMU 加速度的积木示例",
        "How do I download a button example for UIFlow2?",
        "UIFlow2 扬声器功率是多少？",
        "UIFlow2 相册中的麦克风照片",
        "UIFlow2 屏幕的物理宽度是多少？",
        "UIFlow2 麦克风录音示例源码下载",
        "UIFlow2 document center installation tutorial",
        "UIFlow2 how to read an external IMU module?",
    ):
        assert not uiflow.explicit(q)


def test_another_api_release_cannot_fall_back_to_an_unrelated_product_page(library):
    add, find = library
    add(button_manual(), subject="Button")
    add(
        "# Button peripheral\n\nSupports UiFlow and a long press on BtnB.",
        product="Peripheral",
        collection="products-docs",
        family="product",
    )
    for q in ("UIFlow 2.5 Button.isPressed()", "Which UIFlow 1.0 API detects a long press on BtnB?"):
        assert uiflow.unsupported_api(q) and not uiflow.explicit(q)
        assert find(q)["outcome"] == "insufficient_evidence"
    assert not uiflow.unsupported_api("UIFlow 1.0 固件烧录教程")


def test_directed_class_lookup_keeps_accessory_family_variant_and_visibility(library):
    add, find = library
    pulse = add(
        "### `PulseUnit.readCurrent()`\n\nRead the current in A.\n\n"
        "### `PulseUnit.set_current(ma)`\n\nSet the current limit.\n\n"
        "### `PulseUnit.get_voltage()`\n\nRead the voltage.",
        subject="Pulse Unit",
        family="unit",
    )
    add(
        "### PulseProUnit.get_current()\n\nRead the current.",
        subject="Pulse Pro Unit",
        family="unit",
    )
    add("### PulseModule.getCurrent()", subject="Pulse Module", family="module")
    add("### PulseHat.getCurrent()", subject="Pulse Hat", family="hat")
    add("### PulseUnit.readCurrent()", subject="Pulse Unit", family="unit", role="example")
    for query, expected in (
        ("PulseUnit 如何读取电流", "PulseUnit.readCurrent"),
        ("Unit Pulse 怎么设置电流", "PulseUnit.set_current"),
        ("Pulse Unit 怎么查看电压", "PulseUnit.get_voltage"),
        ("Pulse Pro Unit 怎么查电流", "PulseProUnit.get_current"),
        ("Module Pulse 怎么读取电流", "PulseModule.getCurrent"),
        ("Pulse Hat 如何获得电流", "PulseHat.getCurrent"),
    ):
        row = find("UIFlow2 " + query)["results"][0]
        assert row["heading"].startswith(expected)
    ask = "Pulse Unit 怎么读电流"
    assert not uiflow.explicit(ask)
    assert find(ask, allowed=[pulse])["results"][0]["citation"]["line_start"] == 3
    for query in (
        "Pulse Mini Unit 怎么读取电流",
        "Pulse Unit Lite 如何查电压",
        "Pulse V9 Unit 如何读取电流",
        "PulseUnit 如何获取并写入电流",
        "PulseUnit 怎么设置电压",
        "PulseUnit 怎样读温度",
        "PulseUnit 如何查电压和电流",
        "PulseUnit 怎么读取另外一个型号的电流",
    ):
        assert not find("UIFlow2 " + query)["results"], query
    for allowed in ([], [pulse | {"indexed_revision": 0}], [pulse | {"availability": "restricted"}]):
        assert not find("UIFlow2 " + ask, allowed=allowed)["results"]


def test_class_in_declaration_not_in_title_or_an_unrelated_code_block(library):
    add, find = library
    match = add(
        "### `RelayBus_V2.get_output()`\n\nRead output status.\n\n"
        "### `RelayBus_V2.set_output()`\n\nChange the output.",
        family="software",
        subject="Bus controller",
    )
    add(
        "### Other.get_output()\n\nRelayBus_V2.get_output() uses this interface.",
        family="software",
        subject="Other",
    )
    add("### RelayBus_V2.get_output()", subject="Walkthrough", role="tutorial")
    query = "UIFlow2 RelayBus_V2 如何读取输出状态"
    assert find(query)["results"][0]["citation"]["asset_id"] == match["asset_id"]
    assert not find("UIFlow2 RelayBus_V3 如何读取输出状态")["results"]
    assert not find(query, allowed=[match | {"indexed_revision": 3}])["results"]
    second = add("### RelayBus_V2.get_frequency()", family="software", subject="Second adapter")
    assert (
        find(query, allowed=[match, second])["results"][0]["citation"]["asset_id"] == match["asset_id"]
    )
    conflict = add(
        "### RelayBus_V2.get_output()\n\nRead output voltage.",
        family="software",
        subject="Other adapter",
    )
    assert not find(query, allowed=[match, conflict])["results"]
    duplicate = add(
        "### RelayBus_V2.get_output()\n\nRead output status.",
        family="software",
        subject="Secondary driver",
    )
    assert not find(query, allowed=[match, duplicate])["results"]
    assert not find(query)["results"]
    assert find(query, allowed=[match])["outcome"] == "found"


def test_property_conflicts_do_not_force_a_locale_or_change_direct_lookup(library):
    add, find = library
    refs = {"subject": "Gauge", "family": "software"}
    en = add(
        "### Gauge.get_latitude()\n\nGet the latitude.\n\n"
        "### Gauge.set_pressure()\n\nSet the pressure.",
        **refs,
    )
    zh = add(
        "### Gauge.get_latitude()\n\n获取经度。\n\n### Gauge.set_pressure()\n\n读取压力。",
        **refs,
        locale="zh_CN",
    )
    for query in ("如何获取纬度", "如何设置压力"):
        ask = "UIFlow2 Gauge " + query
        assert find(ask)["results"][0]["citation"]["asset_id"] == en["asset_id"]
        assert not find(ask, allowed=[zh])["results"]
    assert not find("UIFlow2 Gauge 如何获取经度")["results"]
    assert not find("UIFlow2 Gauge 如何读取压力")["results"]
    original = find("UIFlow2 Gauge.get_latitude", allowed=[zh])["results"][0]
    assert original["citation"]["asset_id"] == zh["asset_id"]
    assert original["citation"]["line_start"] == 1


def test_specific_description_must_match_the_widget_and_the_same_revision(library):
    add, find = library
    refs = {"subject": "M5Chart", "family": "m5ui"}
    en = add("### M5Chart.set_border_width()\n\nSet the border width.", **refs)
    zh = add("### M5Chart.set_border_width()\n\n设置宽度。", **refs, locale="zh_CN")
    for page in (en, zh):
        page.update(source_rev="r1", path_in_repo="docs/chart.rst")
    ask = "UIFlow2 M5UI 如何设置图表边框宽度"
    row = find(ask)["results"][0]
    assert row["snippet"] == "Set the border width."
    assert not find(ask, allowed=[en, zh | {"source_rev": "r2"}])["results"]
    assert not find(ask, allowed=[en, zh | {"path_in_repo": "docs/other.rst"}])["results"]
    assert find(ask, allowed=[zh])["results"][0]["citation"]["asset_id"] == zh["asset_id"]
    assert not find("UIFlow2 M5UI 如何调整表格边框宽度")["results"]
    assert not find("UIFlow2 M5UI 怎样设置图表的边框高度")["results"]


def test_pin_numbers_modes_and_independent_fields_are_not_interchangeable(library):
    add, find = library
    add(
        "### LinkHat.read_digital_input()\n\nRead digital input at GPIO 3 every 9 ms.\n\n"
        "### LinkHat.read_analog_input()\n\nRead analog input at GPIO 9.\n\n"
        "### LinkHat.write_digital_output()\n\nSet digital output at GPIO 8.",
        family="hat",
        subject="Link Hat",
    )
    for query, method in (
        ("怎么获取 GPIO 3 数字输入", "read_digital_input"),
        ("怎么读取模拟输入", "read_analog_input"),
        ("怎样设置 GPIO 8 数字输出", "write_digital_output"),
    ):
        assert find("UIFlow2 Link Hat " + query)["results"][0]["heading"] == f"LinkHat.{method}()"
    for ask in (
        "怎么读取 GPIO 9 数字输入",
        "怎么读取 GPIO 8 数字输出",
        "怎么设置 GPIO 3 数字输出",
        "怎样读取 GPIO 30 数字输入",
        "怎么读取输入",
        "如何设置模拟输出",
    ):
        assert not find("UIFlow2 Link Hat " + ask)["results"], ask


def test_non_api_instructions_are_not_class_operations():
    for ask in (
        "UIFlow2 Delta 什么时候开机",
        "UIFlow2 Delta 如何关机",
        "UIFlow2 Delta 如何下载示例文件",
        "UIFlow2 Delta 安装教程是什么",
        "UIFlow2 Delta 的规格如何",
        "UIFlow2 里 Delta 的服务器地址是什么",
    ):
        assert not uiflow.explicit(ask), ask


def test_status_is_distinct_from_the_command_and_requires_its_own_evidence(library):
    add, find = library
    controls = add(
        "### SenseHat.enable()\n\nEnable.\n\n### SenseHat.disable()\n\nDisable.\n\n"
        "### SenseHat.read()\n\nRead the current temperature.",
        family="hat",
        subject="Sense Hat",
    )
    for text in ("现在是不是已经开启", "怎么确认是否启用", "打开了吗"):
        assert not find("UIFlow2 SenseHat " + text)["results"]
    for text in ("如何读取盐度", "怎样开启液压泵", "怎么查电流"):
        assert not find("UIFlow2 SenseHat " + text)["results"]
    clearer = add(
        "### SenseHat.enable()\n\nEnable.\n\n### SenseHat.disable()\n\nDisable.\n\n"
        "### SenseHat.is_enabled()\n\nReturns whether it is enabled.",
        family="hat",
        subject="Sense Hat",
    )
    for text, leaf in (
        ("怎么开启", "enable"),
        ("如何关掉", "disable"),
        ("怎么判断是否开启", "is_enabled"),
        ("打开了吗", "is_enabled"),
    ):
        row = find("UIFlow2 SenseHat " + text, allowed=[clearer])["results"][0]
        assert row["heading"] == "SenseHat." + leaf + "()"
    assert not find("UIFlow2 SenseHat 关闭了吗", allowed=[clearer])["results"]
    assert not find("UIFlow2 SenseHat 如何修改是否启用", allowed=[clearer])["results"]
    assert not find("UIFlow2 SenseHat 怎么设置启用状态", allowed=[clearer])["results"]
    assert not find("UIFlow2 SenseHat 如何查电流", allowed=[controls])["results"]


def test_accessory_power_operations_do_not_become_host_controls(library):
    add, find = library
    panel = add(
        "### PanelPWMUnit.is_charging()\n\nCheck whether the battery is charging.",
        family="unit",
        subject="Panel PWM Unit",
    )
    add("### Power.is_charging()\n\nThe battery charging status.", family="system", subject="Power")
    row = find("UIFlow2 PanelPWMUnit 如何判断电池是否正在充电")["results"][0]
    assert row["citation"]["asset_id"] == panel["asset_id"]
    assert not find("UIFlow2 PanelPWMUnit 如何关闭充电")["results"]


def test_driver_titles_can_reorder_parts_only_when_the_page_proves_the_class(library):
    add, find = library
    content = (
        "# 6Pulse Driver Unit\n\n## Pulse6DriverUnit\n\n"
        "### Pulse6DriverUnit.get_position()\n\nGet the position."
    )
    refs = {"family": "unit", "subject": "6Pulse Driver Unit"}
    doc = add(content, **refs)
    for name in ("6Pulse Driver Unit", "Pulse6DriverUnit", "Unit 6Pulse Driver"):
        row = find("UIFlow2 " + name + " 怎么获取位置")["results"][0]
        assert row["citation"]["asset_id"] == doc["asset_id"]
    for name in ("5Pulse Driver Unit", "6Pulse Driver Pro Unit", "6Pulse Driver Unit V9"):
        assert not find("UIFlow2 " + name + " 如何查看位置")["results"], name
    for changed in (
        content.replace("# 6Pulse", "# 5Pulse"),
        content.replace("## Pulse6DriverUnit", "## unrelated"),
        content.replace("Pulse6DriverUnit", "Pulse9DriverUnit"),
        content + "\n\n### AnotherUnit.get_position()\n\nRead it.",
        content + "\n\n## class AnotherUnit",
    ):
        bad = add(changed, **refs)
        assert not find("UIFlow2 6Pulse Driver Unit 怎么读取位置", allowed=[bad])["results"]


def test_driver_suffix_needs_a_constructor_and_matching_product(library):
    add, find = library
    content = (
        "# Relay-X Unit\n\n## class RelayUnit_M43\n\n## Constructors\n\n"
        "### class RelayUnit_M43(i2c)\n\n## Methods\n\n### RelayUnit_M43.get_frequency()\n\nRead frequency."
    )
    args = {"subject": "Relay-X Unit", "family": "unit"}
    doc = add(content, **args)
    translated = add(
        "# Relay-X Unit · 中文译文摘录\n\n## Constructors\n\n"
        "### 说明 · class RelayUnit_M43(i2c)\n\n## Methods\n\n"
        "### 说明 · RelayUnit_M43.get_frequency()\n\n获取频率。",
        locale="zh_CN",
        **args,
    )
    ask = "UIFlow2 Relay-X Unit 怎么查询频率"
    for visible in (doc, translated):
        row = find(ask, allowed=[visible])["results"][0]
        assert row["citation"]["asset_id"] == visible["asset_id"]
    for changed in (
        content.replace("### class RelayUnit_M43(i2c)", "### initialisation"),
        content.replace("RelayUnit_M43", "RelayV9Unit"),
        content.replace("RelayUnit_M43", "OtherUnit_M43"),
        content.replace("RelayUnit_M43", "RelayProUnit_M43"),
        content + "\n\n### class RelayUnit_M53(i2c)",
    ):
        bad = add(changed, **args)
        assert not find(ask, allowed=[bad])["results"]
    for stage in ("Pro", "Lite"):
        title = f"Relay {stage} Unit"
        other = add(
            content.replace("Relay-X Unit", title).replace("RelayUnit_M43", "RelayUnit"),
            family="unit",
            subject=title,
        )
        assert not find(f"UIFlow2 {title} 怎么查频率", allowed=[other])["results"]
        assert not find("UIFlow2 Relay Unit 怎么查频率", allowed=[other])["results"]


def test_a_published_driver_does_not_imply_another_hardware_revision(library):
    add, find = library
    title = "Sensor V9.0 Unit"
    content = (
        "# Sensor V9.0 Unit\n\n## class SensorV9Unit\n\n### class SensorV9Unit(bus)\n\n"
        "### SensorV9Unit.get_temperature()\n\nRead temperature."
    )
    doc = add(content, subject=title, family="unit")
    assert (
        find("UIFlow2 Sensor V9.0 Unit 如何查温度")["results"][0]["citation"]["asset_id"]
        == doc["asset_id"]
    )
    for name in ("Sensor V9.1 Unit", "Sensor V8 Unit", "Sensor Unit", "Sensor V9.0 Pro Unit"):
        assert not find(f"UIFlow2 {name} 怎么查温度")["results"]
    wrong = add(content.replace("SensorV9Unit", "SensorV8Unit"), subject=title, family="unit")
    assert not find("UIFlow2 Sensor V9.0 Unit 怎么查温度", allowed=[wrong])["results"]


def test_setting_a_value_is_different_from_switching_the_pin_mode(library):
    add, find = library
    add(
        "### PortUnit.set_gpio_output()\n\nSet pin as output.\n\n"
        "### PortUnit.set_gpio_output_value()\n\nSet GPIO output value.",
        subject="Port Unit",
        family="unit",
    )
    assert (
        find("UIFlow2 Port Unit 怎么修改 GPIO 输出值")["results"][0]["heading"]
        == "PortUnit.set_gpio_output_value()"
    )


def test_widget_language_aliases_require_the_ui_namespace(library):
    add, find = library
    page = add(
        "### M5Canvas.begin_draw()\n\nStart batch drawing.\n\n"
        "### M5Canvas.end_draw()\n\nFinish batch drawing.",
        subject="M5Canvas",
        family="m5ui",
    )
    for noun in ("M5Canvas", "M5UI 画布", "M5UI Canvas", "LVGL Canvas"):
        row = find(f"UIFlow2 {noun} 如何开始批量绘制")["results"][0]
        assert row["citation"]["asset_id"] == page["asset_id"]
        assert row["heading"] == "M5Canvas.begin_draw()"
    assert not find("UIFlow2 Canvas 如何开始批量绘制")["results"]


def test_a_pin_constraint_on_a_system_api_cannot_force_generic_board_search(library):
    add, find = library
    add(
        "### Stream.get_level()\n\nRead level.\n\n### Stream.set_level(n)\n\nSet the level.",
        subject="class Stream",
        family="system",
    )
    for direction, expected in (("读取", "get_level"), ("设置", "set_level")):
        q = f"UIFlow2 class Stream 如何{direction} level"
        assert find(q)["results"][0]["heading"].startswith("Stream." + expected)
        for pin in ("GPIO 91", "GPIO91", "管脚 91"):
            assert not find(q + "（" + pin + "）")["results"]


def test_head_action_is_distinct_from_a_setting_or_switch_as_a_noun(library):
    add, find = library
    doc = add(
        "### MetricUnit.get_config()\n\nRead current configuration.\n\n"
        "### MetricUnit.set_config()\n\nSet configuration.\n\n"
        "### MetricUnit.get_alarm_enabled()\n\nGet alarm enabled flag.\n\n"
        "### MetricUnit.set_alarm_enabled()\n\nSet whether the alarm is enabled.\n\n"
        "### MetricUnit.enable_alarm()\n\nEnable alarm.\n\n"
        "### MetricUnit.clear_flag()\n\nClear alarm flag.",
        subject="Metric Unit",
        family="unit",
    )
    for ask, method in (
        ("我想查一下当前配置，调哪个方法？", "get_config"),
        ("怎么修改配置？", "set_config"),
        ("希望检查报警是否开启？", "get_alarm_enabled"),
        ("想修改是否开启报警，怎么做？", "set_alarm_enabled"),
        ("怎样启用报警？", "enable_alarm"),
    ):
        q = f"UIFlow2 MetricUnit {ask}"
        assert find(q, [doc])["results"][0]["heading"] == f"MetricUnit.{method}()"
        for scoped in ("第四代", "旧款", "增强型", "高配版", "在离线的条件下，", "只针对第二排，"):
            assert not find(f"UIFlow2 MetricUnit {scoped}{ask}")["results"]
    for ask in (
        "先停用报警并清除报警标志，怎么做？",
        "如何在关闭之后再读取配置？",
        "如何判断报警是否尚未启用？",
    ):
        assert not find(f"UIFlow2 MetricUnit {ask}")["results"]


def test_scope_of_an_amount_and_count_must_match_the_right_noun(library):
    add, find = library
    multi = add(
        "### TileUnit.set_all()\n\nSet one color for all pixels.",
        subject="Tile Unit",
        family="unit",
    )
    one = add(
        "### TileUnit.set_pixel()\n\nSet the color of one pixel.",
        subject="Tile Unit",
        family="unit",
    )
    for query in ("怎么设置一个像素的颜色？", "Which method changes one pixel's color?"):
        q = f"UIFlow2 TileUnit {query}"
        assert find(q)["results"][0]["citation"]["asset_id"] == one["asset_id"]
        assert not find(q, [multi])["results"]
    assert (
        find("UIFlow2 TileUnit How can I set one color for all pixels?")["results"][0]["citation"][
            "asset_id"
        ]
        == multi["asset_id"]
    )
    add(
        "### GridUnit.get_row_count()\n\nGet the number of visible rows.\n\n"
        "### GridUnit.set_row_count()\n\nSet the number of visible rows.\n\n"
        "### GridUnit.get_rows()\n\nGet the visible rows.",
        subject="Grid Unit",
        family="unit",
    )
    for query, expected in (
        ("怎么查有几行？", "get_row_count"),
        ("如何设置显示几行？", "set_row_count"),
        ("How can I change how many rows are visible?", "set_row_count"),
        ("Which function sets the number of visible rows?", "set_row_count"),
    ):
        row = find(f"UIFlow2 GridUnit {query}")["results"][0]
        assert row["heading"] == f"GridUnit.{expected}()"


def test_logic_levels_require_explicit_direction_in_the_same_declaration(library):
    add, find = library
    text = (
        "### SignalUnit.on()\n\nSet the output to a low level.\n\n"
        "### SignalUnit.off()\n\nSet the output to a high level."
    )
    active_low = add(text, subject="Signal Unit", family="unit")
    unknown = add(
        text.replace("a low level", "on").replace("a high level", "off"),
        subject="Signal Unit",
        family="unit",
    )
    for question, expected in (
        ("如何拉高输出？", "off"),
        ("怎么拉低输出？", "on"),
        ("How can I drive the output low?", "on"),
        ("How do I bring the output high?", "off"),
    ):
        q = f"UIFlow2 SignalUnit {question}"
        assert find(q, [active_low])["results"][0]["heading"] == f"SignalUnit.{expected}()"
        assert not find(q, [unknown])["results"]
        assert not find(q, [active_low | {"indexed_revision": 0}])["results"]


def test_open_and_close_do_not_define_electrical_polarity(library):
    add, find = library
    add(
        "### RelayUnit.open()\n\nOpen the relay contacts.\n\n"
        "### RelayUnit.close()\n\nClose the relay contacts.\n\n"
        "### RelayUnit.on()\n\nSet the output high or low according to the level setting.",
        subject="Relay Unit",
        family="unit",
    )
    for query in ("想启用继电器，要用什么方法？", "如何拉高输出？", "怎么拉低输出？"):
        assert not find("UIFlow2 RelayUnit " + query)["results"]
    assert (
        find("UIFlow2 How do I open the relay contacts on RelayUnit?")["results"][0]["heading"]
        == "RelayUnit.open()"
    )


def test_requested_action_also_applies_to_the_builtin_hardware_route(library):
    add, find = library
    add(
        "### M5.Display.getRotation()\n\nGet display rotation.\n\n"
        "### M5.Display.setRotation()\n\nSet display rotation.",
        subject="Display",
    )
    assert (
        find("UIFlow2 M5.Display 要查一下显示屏旋转方向，调哪个方法？")["results"][0]["heading"]
        == "M5.Display.getRotation()"
    )
    assert (
        find("UIFlow2 M5.Display 如何设置旋转方向？")["results"][0]["heading"]
        == "M5.Display.setRotation()"
    )


def test_a_widget_button_does_not_belong_to_the_host(library):
    add, find = library
    button = add("### Button.isPressed()\n\nReturn the button state.", subject="Button")
    widget = add(
        "### M5List.get_text()\n\nGet the text of the list's button.\n\n"
        "### M5List.set_text()\n\nSet the text of the list's button.",
        subject="M5List",
        family="m5ui",
    )
    for query, method in (
        ("How can I read the text of the list's button?", "get_text"),
        ("How do I set the button text?", "set_text"),
        ("怎么查列表里按钮的文字？", "get_text"),
    ):
        q = f"UIFlow2 M5List {query}"
        row = find(q)["results"][0]
        assert row["citation"]["asset_id"] == widget["asset_id"]
        assert row["heading"] == f"M5List.{method}()"
        assert not find(q, [button])["results"]


def test_connection_direction_and_transfer_status_are_not_interchangeable(library):
    add, find = library
    add(
        "### LinkUnit.on_connected()\n\nSet a callback on connection.\n\n"
        "### LinkUnit.on_disconnected()\n\nSet a callback on disconnection.\n\n"
        "### LinkUnit.rx_irq_triggered()\n\nCheck whether RX IRQ has triggered.\n\n"
        "### LinkUnit.set_rx_irq_callback()\n\nSet the receive interrupt callback.\n\n"
        "### LinkUnit.get_output_status()\n\nReturn true if the output is disabled.",
        subject="Link Unit",
        family="unit",
    )
    for question, expected in (
        ("如何设置连接回调？", "on_connected"),
        ("如何设置断开连接回调？", "on_disconnected"),
        ("How do I change the receive interrupt callback?", "set_rx_irq_callback"),
        ("如何查看 RX 中断是否触发？", "rx_irq_triggered"),
        ("输出是否禁用？", "get_output_status"),
        ("输出是否开启？", None),
        ("How can I check whether TX IRQ has triggered?", None),
    ):
        rows = find(f"UIFlow2 LinkUnit {question}")["results"]
        assert [r["heading"] for r in rows] == ([f"LinkUnit.{expected}()"] if expected else [])


def test_transfer_object_uses_the_declaration_and_not_a_protocol_or_return_mention(library):
    add, find = library
    setup = add("### LinkUnit.set_i2c()\n\nSet I2C mode.", subject="Link Unit", family="unit")
    add(
        "### LinkUnit.readfrom()\n\nRead data from an I2C device.\n\n"
        "### LinkUnit.readfrom_mem()\n\nRead data from an I2C device register.\n\n"
        "### LinkUnit.writeto()\n\nWrite data to an I2C device.\n\n"
        "### LinkUnit.get_color_rgb_bytes()\n\nReturn RGB bytes.\n\n"
        "- Returns: red, green and blue component values.\n\n"
        "### LinkUnit.get_color_r()\n\nGet the red component of the RGB color.",
        subject="Link Unit",
        family="unit",
    )
    for query, method in (
        ("How can I read data from an I2C device?", "readfrom"),
        ("How can I read data from an I2C device register?", "readfrom_mem"),
        ("Which method writes data to an I2C device?", "writeto"),
        ("如何向 I2C 设备写入数据？", "writeto"),
        ("怎么设置 I2C 模式？", "set_i2c"),
        ("Which function retrieves the red component of the RGB color?", "get_color_r"),
    ):
        q = f"UIFlow2 LinkUnit {query}"
        assert find(q)["results"][0]["heading"] == f"LinkUnit.{method}()"
        if method != "set_i2c":
            assert not find(q, [setup])["results"]


def test_english_only_declarations_preserve_units_bounds_and_scope_in_chinese(library):
    add, find = library
    add(
        "### RangeUnit.get_range()\n\nGet distance in millimeters.\n\n"
        "### RangeUnit.get_distance()\n\nGet distance in centimeters.\n\n"
        "### RangeUnit.get_safety_current()\n\nGet maximum allowed current.\n\n"
        "### RangeUnit.set_channel_volume()\n\nSet the volume of the specified channel.\n\n"
        "### RangeUnit.set_coil()\n\nSet one coil.\n\n"
        "### RangeUnit.set_multi_coils()\n\nSet multiple coils.\n\n"
        "### RangeUnit.set_voltage_both()\n\nSet voltage on both channels.",
        subject="Range Unit",
        family="unit",
    )
    for question, expected in (
        ("哪个方法拿到以毫米为单位的距离？", "get_range"),
        ("如何读取厘米单位的距离？", "get_distance"),
        ("怎么查允许的最大电流？", "get_safety_current"),
        ("怎么查电流？", None),
        ("怎么设置指定通道上的特殊效果？", None),
        ("如何设置一个线圈？", "set_coil"),
        ("如何修改多线圈值？", "set_multi_coils"),
        ("如何设置两个通道的电压？", "set_voltage_both"),
        ("怎么设置单路电压？", None),
    ):
        rows = find(f"UIFlow2 RangeUnit {question}")["results"]
        assert [r["heading"] for r in rows] == ([f"RangeUnit.{expected}()"] if expected else [])


def test_conversational_and_grammatical_variants_still_require_local_evidence(library):
    add, find = library
    add(
        "### TraceUnit.set_visible()\n\nSet visible state.\n\n"
        "### TraceUnit.tare()\n\nTare the sensor.\n\n"
        "### TraceUnit.get_calibration()\n\nRead calibration value.\n\n"
        "### TraceUnit.load_page()\n\nLoad an image as the current page.\n\n"
        "### TraceUnit.toggle_page()\n\nToggle image page.",
        subject="Trace Unit",
        family="unit",
    )
    for question, expected in (
        ("Which function controls visibility?", "set_visible"),
        ("东西放好了，接下来怎么去皮？", "tare"),
        ("只有离线时才可以，接下来怎么去皮？", None),
        ("How do I read the calibrated value?", None),
        ("怎么切换到当前图片页面？", "load_page"),
        ("如何切换图片页面？", "toggle_page"),
    ):
        rows = find(f"UIFlow2 TraceUnit {question}")["results"]
        assert [r["heading"] for r in rows] == ([f"TraceUnit.{expected}()"] if expected else [])


def test_ordinary_words_can_match_new_verbs_only_when_name_and_statement_agree(library):
    add, find = library
    host = add("### Button.isPressed()\n\nDetect pressed state.", subject="Button")
    body = (
        "### Cursor.remap_button()\n\nRemap the left button.\n\n"
        "### Cursor.project_signal()\n\nProject a reading from a signal.\n\n"
        "### Cursor.truncate_frame()\n\nRemove the tail of the frame.\n\n"
        "### Cursor.framing()\n\nTruncate the frame."
    )
    doc = add(body, subject="Cursor", family="advanced")
    sample = add(body, subject="Cursor", family="advanced", role="example")
    for question, method in (
        ("What method remaps the left button on Cursor?", "remap_button"),
        ("Which function lets me remap the left button on Cursor?", "remap_button"),
        ("What method projects a reading from a signal on Cursor?", "project_signal"),
    ):
        q = "UIFlow2 " + question
        assert uiflow.explicit(q)
        row = find(q)["results"][0]
        assert row["heading"] == f"Cursor.{method}()"
        assert row["citation"]["asset_id"] == doc["asset_id"]
        assert not find(q, [host, sample])["results"]
        assert not find(q, [host, doc | {"indexed_revision": 0}])["results"]
    for ask in (
        "remaps the right button on Cursor",
        "remaps the left button on Cursor Pro",
        "remaps the left button on CursorV8",
        "projects a signal from a reading on Cursor",
        "projects a reading to a signal on Cursor",
        "projects a reading from a signal on Unknown",
        "truncates the frame on Cursor",
    ):
        assert not find(f"UIFlow2 What method {ask}?")["results"]


def test_nested_questions_distinguish_procedures_from_reading_back_a_setting(library):
    add, find = library
    add(
        "### TaskUnit.get_level()\n\nRead the target level.\n\n"
        "### TaskUnit.set_level(x)\n\nSet the target level.\n\n"
        "### TaskUnit.get_config()\n\nRead current configuration.\n\n"
        "### TaskUnit.set_config(x)\n\nSet the configuration.",
        subject="Task Unit",
        family="unit",
    )
    for question, method in (
        ("想知道设置目标电平用哪个方法？", "set_level"),
        ("帮我看看要怎么设置目标电平", "set_level"),
        ("不知道目标电平在哪儿调，用哪个方法？", "set_level"),
        ("我想知道设置的目标电平", "get_level"),
        ("目前配置是什么，想用代码确认。", "get_config"),
        ("想知道怎么修改配置", "set_config"),
        ("Which getter gives me the target level?", "get_level"),
        ("How do I find out how to set the target level?", "set_level"),
        ("How can I tell which method sets the target level?", "set_level"),
        ("How can I inspect the target level via an API?", "get_level"),
        ("How do I give the target level a new value?", "set_level"),
    ):
        rows = find("UIFlow2 TaskUnit " + question)["results"]
        assert [r["heading"].split("(")[0] for r in rows] == ["TaskUnit." + method], question
    for clause in (
        "我不打算这样做，怎么设置目标电平？",
        "怎么设置目标电平然后看返回码？",
        "怎么改目标电平再读回来？",
        "如何设置目标电平？我需要不用这个调用的替代方案。",
        "仅限冷启动后，怎么读目标电平？",
        "在日志被停用的前提下，怎么修改配置？",
        "How do I tell which method sets the target level after a reboot?",
        "Which getter sets the target level?",
    ):
        assert not find("UIFlow2 TaskUnit " + clause)["results"], clause


def test_cancelling_a_task_is_not_removing_its_previous_result(library):
    add, find = library
    removal = add(
        "### TaskUnit.remove_calibration()\n\nRemove calibration.", subject="Task Unit", family="unit"
    )
    query = "UIFlow2 TaskUnit 如何取消校准？"
    assert not find(query)["results"]
    cancel = add(
        "### TaskUnit.cancel_calibration()\n\nCancel calibration, preserving the previous value.",
        subject="Task Unit",
        family="unit",
    )
    assert find(query)["results"][0]["citation"]["asset_id"] == cancel["asset_id"]
    for question, source in (
        ("如何取消校准并保留上次的值？", cancel),
        ("哪个方法删除校准？", removal),
    ):
        row = find("UIFlow2 TaskUnit " + question)["results"][0]
        assert row["citation"]["asset_id"] == source["asset_id"]
    assert not find("UIFlow2 TaskUnit 如何取消校准顺便删除上次的值？")["results"]
    loss = add(
        "### TaskUnit.cancel_calibration()\n\nCancel calibration without preserving the previous value.",
        subject="Task Unit",
        family="unit",
    )
    assert not find("UIFlow2 TaskUnit 如何取消校准并保留上次的值？", [loss])["results"]


def test_observed_action_needs_an_opening_sentence_with_the_same_scope(library):
    add, find = library
    doc = add(
        "### EventModule.tick()\n\nPoll the event queue and trigger the callback if an event is available.\n\n"
        "### EventModule.set_event_callback()\n\nSet the event callback.\n\n"
        "### EventModule.receive()\n\nStarts non-blocking data reception on selected channels with callbacks.\n\n"
        "### EventModule.deinit()\n\nStop the receiver and release the driver.\n\n"
        "### EventModule.blink()\n\nBlink the indicator.\n\n"
        "### EventModule.sweep()\n\nSend an event.",
        subject="Event Module",
        family="module",
    )
    for query, leaf in (
        (
            "Which call polls the event queue and runs the callback when an event is available on EventModule?",
            "tick",
        ),
        ("Which method registers the event callback on EventModule?", "set_event_callback"),
        ("EventModule 怎么开始非阻塞接收并给通道挂上回调？", "receive"),
        ("How do I shut down the receiver and release its driver on EventModule?", "deinit"),
        ("How do I make EventModule blink?", "blink"),
    ):
        q = "UIFlow2 " + query
        assert uiflow.explicit(q)
        row = find(q)["results"][0]
        assert row["heading"] == f"EventModule.{leaf}()"
        assert row["citation"]["asset_id"] == doc["asset_id"]
    for clause in (
        "Which call polls the event queue before the callback is available on EventModule?",
        "EventModule 怎么开始阻塞接收并给通道挂回调？",
        "How do I stop the receiver on EventModule?",
        "How do I make EventModule sweep?",
        "How do I make EventModule Pro blink?",
    ):
        assert not find("UIFlow2 " + clause)["results"], clause


def test_numbered_field_in_a_method_never_falls_back_to_a_pin_table(library):
    add, find = library
    text = "### SignalMeter.read_raw_signal_data()\n\nRead raw signal data at GPIO 5."
    doc = add(text, subject="SignalMeter", family="advanced")
    sample = add(
        text + "\n\nSignalMeter GPIO 9", subject="SignalMeter", family="advanced", role="example"
    )
    question = "UIFlow2 Which API retrieves raw signal samples from SignalMeter (GPIO 5)?"
    assert uiflow.explicit(question)
    hit = find(question)["results"][0]
    assert hit["citation"]["asset_id"] == doc["asset_id"] and hit["citation"]["line_start"] == 3
    assert hit["snippet"] == "Read raw signal data at GPIO 5."
    for substitute in ("GPIO 9", "GPIO 50", "GPIO91", "pin 5"):
        assert not find(question.replace("GPIO 5", substitute))["results"]
    for subset in ([], [sample], [doc | {"indexed_revision": 0}]):
        assert not find(question, subset)["results"]
    assert not uiflow.explicit("UIFlow2 How can I get a raw signal sample program for SignalMeter?")


def test_requested_batch_is_not_a_returned_count(library):
    add, find = library
    transfer = add(
        "### BufferUnit.read_data()\n\nRead a specified number of bytes from a register.",
        family="unit",
        subject="Buffer Unit",
    )
    count = add(
        "### BufferUnit.get_byte_count()\n\nReturn the number of bytes in the register.",
        family="unit",
        subject="Buffer Unit",
    )
    for question, source, other in (
        ("How do I fetch a few bytes from a register with BufferUnit?", transfer, count),
        ("How can I retrieve the byte count in the register on BufferUnit?", count, transfer),
    ):
        query = "UIFlow2 " + question
        assert find(query)["results"][0]["citation"]["asset_id"] == source["asset_id"]
        assert not find(query, [other])["results"]


def test_full_prose_beats_an_unexplained_alias_in_spoken_questions(library):
    add, find = library
    add(
        "### TwinUnit.get_device_id()\n\n### TwinUnit.get_id()\n\nGet device ID.",
        subject="Twin Unit",
        family="unit",
    )
    assert find("UIFlow2 TwinUnit.get_device_id")["results"][0]["heading"] == "TwinUnit.get_device_id()"
    assert (
        find("UIFlow2 How do I get device ID from TwinUnit?")["results"][0]["heading"]
        == "TwinUnit.get_id()"
    )


def test_explicit_field_is_not_its_event_specific_variant(library):
    add, find = library
    doc = add(
        "### ToneUnit.set_tone_freq()\n\nSet the tone frequeny.\n\n"
        "### ToneUnit.set_temperature_tone_freq()\n\nSet the tone frequency for temperature alarms.",
        family="unit",
        subject="Tone Unit",
    )
    for ask, method in (
        ("How do I tune the tone frequency?", "set_tone_freq"),
        ("How do I tune the tone frequency for temperature alarms?", "set_temperature_tone_freq"),
    ):
        row = find("UIFlow2 ToneUnit " + ask)["results"][0]
        assert row["heading"] == f"ToneUnit.{method}()"
        assert row["citation"]["asset_id"] == doc["asset_id"]


def test_name_and_sentence_must_agree_on_order_and_direction(library):
    add, find = library
    add(
        "### RotorHat.clockwise()\n\nRotate the motor clockwise.\n\n"
        "### RotorHat.counterclockwise()\n\nRotate the motor counterclockwise.\n\n"
        "### RotorHat.set_speed()\n\nSet motor speed.\n\n"
        "### RotorHat.convert_input()\n\nConvert relative position to absolute position.",
        family="hat",
        subject="Rotor Hat",
    )
    for ask, method in (
        ("我想让电机往顺时针方向转，怎么做？", "clockwise"),
        ("怎么让电机逆时针转？", "counterclockwise"),
        ("电机转速在哪儿调？", "set_speed"),
        ("What API converts relative position into absolute position?", "convert_input"),
        ("What API converts absolute position into relative position?", None),
        ("电机转速每分钟 30 转怎么设置？", None),
    ):
        rows = find("UIFlow2 RotorHat " + ask)["results"]
        assert [r["heading"] for r in rows] == ([f"RotorHat.{method}()"] if method else []), ask


def test_a_combined_reset_needs_both_effects_in_the_declaration(library):
    add, find = library
    plain = add("### LinkUnit.clear_buffer()\n\nClear the buffer.", subject="Link Unit", family="unit")
    question = "UIFlow2 LinkUnit 如何清除缓冲区并重置数据？"
    assert not find(question)["results"]
    both = add(
        "### LinkUnit.clear_buffer()\n\nClear the buffer and reset its data.",
        subject="Link Unit",
        family="unit",
    )
    assert find(question, [both])["results"][0]["heading"] == "LinkUnit.clear_buffer()"
    assert not find(question, [plain])["results"]
    negated = add(
        "### LinkUnit.clear_buffer()\n\nClear the buffer without resetting data.",
        subject="Link Unit",
        family="unit",
    )
    assert not find(question, [negated])["results"]
    assert not find("UIFlow2 LinkUnit 怎么清除缓冲区但不重置？", [both])["results"]


def test_a_noun_with_a_matching_field_is_not_a_complete_method_name(library):
    add, find = library
    add(
        "### TagCode.type_name()\n\nReturn the type of the tag code.",
        subject="Code Reader",
        family="advanced",
    )
    add(
        "### TagCode.data_type()\n\nReturn the payload format.",
        subject="Payload Reader",
        family="advanced",
    )
    row = find("UIFlow2 Which method gives me the type on TagCode?")["results"][0]
    assert row["heading"] == "TagCode.type_name()"


def test_english_current_switches_and_state_are_not_commands_to_change_them(library):
    add, find = library
    doc = add(
        "### SignalUnit.get_output_current()\n\nRead the output current.\n\n"
        "### SignalUnit.set_output_current()\n\nSet the output current.\n\n"
        "### SignalUnit.get_output_voltage()\n\nRead the current output voltage.\n\n"
        "### SignalUnit.get_switch_position()\n\nCheck switch position.\n\n"
        "### SignalUnit.get_output_enable()\n\nReturn the output enable flag.\n\n"
        "### SignalUnit.enable_output()\n\nEnable the output.\n\n"
        "### SignalUnit.disable_output()\n\nDisable the output.",
        subject="Signal Unit",
        family="unit",
    )
    add("### CAN.get_output_current()\n\nRead output current.", subject="CAN")
    for ask, leaf in (
        ("How can I read the output current from SignalUnit?", "get_output_current"),
        ("Which method changes the output current on a Signal Unit?", "set_output_current"),
        ("How do I read the current output voltage of SignalUnit?", "get_output_voltage"),
        ("Which function reads the switch position on SignalUnit?", "get_switch_position"),
        ("Is the output enabled on SignalUnit?", "get_output_enable"),
        ("How do I know if output is enabled on SignalUnit?", "get_output_enable"),
        ("how do i get the switch position on signalunit?", "get_switch_position"),
        ("SignalUnit 输出开了没，哪个方法能查？", "get_output_enable"),
        ("SignalUnit 输出是开着的吗？", "get_output_enable"),
        ("How do I switch on the output on SignalUnit?", "enable_output"),
        ("How do I turn the output off on the Signal Unit?", "disable_output"),
    ):
        q = "UIFlow2 " + ask
        assert uiflow.explicit(q)
        row = find(q)["results"][0]
        assert row["citation"]["asset_id"] == doc["asset_id"]
        assert row["heading"] == "SignalUnit." + leaf + "()"
    for ask in (
        "How do I turn the output on and off on SignalUnit?",
        "How do I read and write the output current on SignalUnit?",
        "How can I enable SignalUnit?",
        "How do I check output current on SignalUnit Pro?",
        "How do I read output current on SignalUnit V7.1?",
        "How do I check output current on SignalUnit for GPIO 77?",
        "How do I check output current on SignalUnit for the third channel?",
        "How do I not enable the output on SignalUnit?",
        "SignalUnit 如何让输出保持不关闭？",
        "SignalUnit 先关掉输出再打开？",
        "SignalUnit 既能开启又能关闭输出？",
        "SignalUnit 别启用输出",
        "SignalUnit 先设置输出电流然后读回来",
    ):
        assert not find("UIFlow2 " + ask)["results"]


def test_english_read_requires_live_authorized_declaration(library):
    add, find = library
    api = "### MeterModule.get_max_speed()\n\nRead the maximum speed."
    doc = add(api, subject="Meter Module", family="module")
    sample = add(api, subject="Meter Module", family="module", role="example")
    q = "How do I read the max speed on Meter Module?"
    assert not uiflow.explicit(q)
    assert uiflow.explicit("UIFlow2 " + q)
    for scoped in (q, "UIFlow2 " + q):
        assert find(scoped, [doc])["results"][0]["citation"]["asset_id"] == doc["asset_id"]
        for subset in ([], [sample], [doc | {"indexed_revision": 0}]):
            assert not find(scoped, subset)["results"]
    assert not find("UIFlow2 How do I get the speed on Meter Module Max?")["results"]


def test_a_state_or_callback_in_a_getter_is_never_an_event_registration(library):
    add, find = library
    add(
        "### EventUnit.read_callback_status()\n\nRead callback state.\n\n"
        "### EventUnit.set_callback()\n\nSet event callback.\n\n"
        "### EventUnit.get_alarm_on()\n\nReturn whether the alarm is on.\n\n"
        "### EventUnit.turn_on()\n\nSwitch on.",
        subject="Event Unit",
        family="unit",
    )
    for ask, expected in (
        ("How can I check the callback status?", "read_callback_status"),
        ("How do I register an event handler?", "set_callback"),
        ("How do I get the alarm state?", None),
        ("How do I get the alarm?", "get_alarm_on"),
        ("怎么查看回调状态？", "read_callback_status"),
        ("如何设置事件回调？", "set_callback"),
        ("How do I remove the callback?", None),
    ):
        rows = find(f"UIFlow2 EventUnit {ask}")["results"]
        assert [row["heading"] for row in rows] == ([f"EventUnit.{expected}()"] if expected else [])


def test_declared_returns_can_be_cited_for_a_getter_but_examples_cannot(library):
    add, find = library
    intro = "### SignalUnit.get_trigger_button_status()\n\nCheck trigger button status.\n\n"
    ret = "- Returns: 1 for pressed and 0 for released."
    doc = add(intro + ret, subject="Signal Unit", family="unit")
    q = "UIFlow2 How do I check whether the trigger button is pressed on SignalUnit?"
    row = find(q, [doc])["results"][0]
    assert row["heading"] == "SignalUnit.get_trigger_button_status()"
    assert row["citation"]["line_start"] == 5
    for text in (
        intro + "- Example: " + ret,
        intro.replace("Check", "Set") + ret,
        intro + "### SignalUnit.next()\n\n" + ret,
        intro.replace("get_trigger", "set_trigger") + ret,
    ):
        other = add(text, subject="Signal Unit", family="unit")
        assert not find(q, [other])["results"]


def test_method_aliases_with_equal_tokens_remain_ambiguous(library):
    add, find = library
    add(
        "### AppUnit.get_app_id()\n\nReturn the application ID.\n\n"
        "### AppUnit.getAppId()\n\nReturn app ID.",
        subject="App Unit",
        family="unit",
    )
    assert not find("UIFlow2 Which method gets the app ID on AppUnit?")["results"]
    for leaf in ("get_app_id", "getAppId"):
        assert find("UIFlow2 AppUnit." + leaf)["results"][0]["heading"] == f"AppUnit.{leaf}()"


def test_inherited_api_requires_a_direct_published_parent_on_the_same_product_page(library):
    add, find = library
    text = (
        "# Probe Unit\n\n## class ProbeBase\n\n### ProbeBase.get_speed()\n\nRead speed.\n\n"
        "## class Probe(ProbeBase)\n\n### Probe.get_position()\n\nRead position."
    )
    q = "UIFlow2 Probe Unit 怎么查询速度？"

    def results(body):
        doc = add(body, subject="Probe Unit", family="unit")
        return [r["heading"] for r in find(q, [doc])["results"]]

    assert results(text) == ["ProbeBase.get_speed()"]
    assert results(text + "\n\n### Probe.get_speed()\n\nRead speed.") == ["Probe.get_speed()"]
    for changed in (
        text.replace("# Probe Unit", "# Probe Pro Unit"),
        text.replace("Probe(ProbeBase)", "ProbePro(ProbeBase)"),
        text.replace("Probe(ProbeBase)", "Probe(ProbeBase,Other)"),
        text.replace("## class ProbeBase", "## class OtherBase"),
        text.replace("Probe(ProbeBase)", "Probe(Intermediate)"),
    ):
        assert not results(changed)


def test_python_comments_do_not_override_the_published_product_heading(library):
    add, find = library
    title = "Echo-7.5 Base"
    text = (
        "# Echo-7.5 Base\n\n## Echo75Base\n\n```python\n# Example for one host\n"
        "print(1)\n```\n\n### Echo75Base.resume()\n\nResume playback."
    )
    doc = add(text, subject=title, family="base")
    q = "UIFlow2 Echo-7.5 Base 暂停之后如何继续播放？"
    assert find(q)["results"][0]["citation"]["asset_id"] == doc["asset_id"]
    for changed in ("Echo-75 Base", "Echo-7.6 Base", "Echo-7.5 Pro Base"):
        assert not find(q.replace(title, changed))["results"]
    other = add(text + "\n\n# Another Base", subject=title, family="base")
    assert not find(q, [other])["results"]


@pytest.mark.parametrize(
    "q",
    [
        "How can I get a wiring diagram for SignalUnit?",
        "Where do I get product photos for SignalUnit?",
        "How can I get a SignalUnit API key?",
        "How can I get SignalUnit on the portal?",
        "Where can I read the SignalUnit manual?",
        "How do I get a SignalUnit demo.py file?",
        "How do I turn off my ProbeS7?",
        "How do I turn on the ProbeS7?",
        "How can I restart a ProbeS7?",
        "How do I get started with ProbeS7?",
        "Where can I get docs for SignalUnit?",
        "How do I get a 3D model of SignalUnit?",
        "Where do I get a PCB for SignalUnit?",
        "How can I get the service address for ProbeS7?",
    ],
)
def test_english_product_and_service_requests_do_not_claim_method_routing(q):
    assert not uiflow.explicit("UIFlow2 " + q)


def test_direction_and_quantity_must_be_supported_by_the_requested_field(library):
    add, find = library
    add(
        "### RelayHat.read_input_pin()\n\nRead the input pin when the output pin is off.\n\n"
        "### RelayHat.get_voltage_limit()\n\nRead the voltage limit.\n\n"
        "### RelayHat.mode(m)\n\nSet the operating mode.",
        subject="Relay Hat",
        family="hat",
    )
    for ask, answer in (
        ("怎么读取输入引脚？", "read_input_pin"),
        ("怎么读取输出引脚？", None),
        ("How can I read the current voltage limit?", "get_voltage_limit"),
        ("How can I read the current limit?", None),
        ("如何设置模式？", "mode"),
        ("如何读取模式？", None),
    ):
        rows = find(f"UIFlow2 Relay Hat {ask}")["results"]
        assert [r["heading"].split("(", 1)[0] for r in rows] == (
            [f"RelayHat.{answer}"] if answer else []
        )


def test_status_does_not_imply_a_switch_without_binary_return_evidence(library):
    add, find = library
    intro = "### ProbeUnit.get_alarm_state()\n\nGet the alarm state.\n\n"
    questions = [
        "UIFlow2 ProbeUnit 报警功能开了没，怎么查看？",
        "UIFlow2 ProbeUnit 现在报警是开的还是关的？",
        "UIFlow2 Is the alarm on for ProbeUnit?",
        "UIFlow2 How can I tell whether the alarm is off on ProbeUnit?",
    ]
    for description in ("", "- Returns: serial number", "- Return type: int"):
        doc = add(intro + description, subject="Probe Unit", family="unit")
        for q in questions:
            assert not find(q, [doc])["results"]
    doc = add(intro + "- Return type: bool", subject="Probe Unit", family="unit")
    for q in questions:
        assert find(q, [doc])["results"][0]["citation"]["line_start"] == 5


def test_a_product_mention_in_a_preface_cannot_establish_a_different_driver(library):
    add, find = library
    title = "Kit Echo Unit"

    def result(owner, intro):
        doc = add(
            f"# {title}\n\n{intro}\n\n### {owner}.get_voltage()\n\nRead voltage.",
            subject=title,
            family="unit",
        )
        q = "UIFlow2 How do I check voltage on Kit Echo Unit?"
        return [r["heading"] for r in find(q, [doc])["results"]]

    assert result("EchoUnit", "The EchoUnit class controls the Echo device.") == [
        "EchoUnit.get_voltage()"
    ]
    for owner, intro in (
        ("OtherUnit", "See OtherUnit for a related product."),
        ("EchoUnit", "The EchoUnit class is not supported."),
        ("EchoProUnit", "This is the driver library of EchoProUnit."),
        ("EchoV7Unit", "This is the driver library of EchoV7Unit."),
        ("EchoTestUnit", "The EchoTestUnit class controls the Echo Test Unit."),
    ):
        assert not result(owner, intro)


def test_decimal_revision_is_an_internal_constructor_spelling_only(library):
    add, find = library
    text = (
        "# Relay V1.3 Unit\n\n## class RelayV13Unit\n\n### class RelayV13Unit(bus)\n\n"
        "### RelayV13Unit.get_voltage()\n\nRead voltage."
    )

    def ask(body, rev):
        d = add(body, subject="Relay V1.3 Unit", family="unit")
        return find(f"UIFlow2 Relay {rev} Unit 怎么读电压？", [d])["results"]

    assert ask(text, "V1.3")[0]["heading"] == "RelayV13Unit.get_voltage()"
    assert not ask(text, "V13")
    assert not ask(text, "V1.4")
    assert not ask(text.replace("### class RelayV13Unit(bus)", ""), "V1.3")


def test_explicit_binary_choices_allow_a_single_declared_state_operation(library):
    add, find = library
    add(
        "### ProbeHat.get_output_status()\n\n读取输出启用/禁用状态。\n\n"
        "### ProbeHat.set_output_state()\n\n设置输出启用/禁用。",
        subject="Probe Hat",
        family="hat",
        locale="zh_CN",
    )
    for ask, name in (
        ("怎么查输出是启用还是禁用？", "get_output_status"),
        ("如何修改启用/禁用输出？", "set_output_state"),
    ):
        assert find("UIFlow2 ProbeHat " + ask)["results"][0]["heading"] == f"ProbeHat.{name}()"


def test_power_readings_are_distinct_from_configuration_and_unrelated_current_states(library):
    add, find = library
    intro = (
        "### MeterUnit.get_button_state()\n\nRead button state.\n\n"
        "- Returns: The current state of the button.\n\n"
        "### MeterUnit.get_current_direction()\n\nRead the current direction.\n\n"
        "### MeterUnit.get_current_coeff()\n\nRead the current coefficient.\n\n"
        "### MeterUnit.get_low_power_mode()\n\nReturn whether low power mode is enabled."
    )
    a = add(intro, subject="Meter Unit", family="unit")
    b = add(
        intro + "\n\n### MeterUnit.get_battery_current()\n\n获取电池电流。\n\n"
        "### MeterUnit.get_usb_current()\n\n获取 USB 电流。",
        subject="Meter Unit",
        family="unit",
    )
    for visible in ([a], [b]):
        for ask in ("怎么读取电流？", "How do I get current?", "怎么查电源是否打开？"):
            assert not find("UIFlow2 MeterUnit " + ask, visible)["results"]
    for ask, leaf in (
        ("怎么读取电池电流？", "get_battery_current"),
        ("怎么读取USB电流", "get_usb_current"),
        ("怎么读取电流系数", "get_current_coeff"),
    ):
        assert find("UIFlow2 MeterUnit " + ask, [b])["results"][0]["heading"] == f"MeterUnit.{leaf}()"


def test_an_alarm_window_is_not_the_current_measurement(library):
    add, find = library
    add(
        "### SensorChain.read_temperature()\n\nRead temperature.\n\n"
        "### SensorChain.get_temperature_alarm_thresh()\n\nGet the temperature alarm window.\n\n"
        "### SensorChain.get_max_temperature()\n\nRead the maximum temperature.",
        subject="Sensor Chain",
        family="chain",
    )
    for ask, leaf in (
        ("怎么读温度告警窗口？", "get_temperature_alarm_thresh"),
        ("How can I get the temperature alarm window?", "get_temperature_alarm_thresh"),
        ("怎么读温度？", "read_temperature"),
        ("如何获取最高温度？", "get_max_temperature"),
    ):
        assert find("UIFlow2 SensorChain " + ask)["results"][0]["heading"] == f"SensorChain.{leaf}()"


def test_an_english_switch_can_itself_be_the_subject_of_a_state_question(library):
    add, find = library
    add(
        "### ProbeUnit.get_switch_state()\n\nReturn the switch state.\n\n- Return type: bool\n\n"
        "### ProbeUnit.disable_switch()\n\nDisable the switch.",
        subject="Probe Unit",
        family="unit",
    )
    for ask, leaf in (
        ("Is the switch off on ProbeUnit?", "get_switch_state"),
        ("Has the switch on ProbeUnit been turned off?", "get_switch_state"),
        ("How do I turn the switch off on ProbeUnit?", "disable_switch"),
    ):
        assert find("UIFlow2 " + ask)["results"][0]["heading"] == f"ProbeUnit.{leaf}()"


@pytest.mark.parametrize(
    "bad",
    [
        "snapshot",
        "rst",
        "sha256",
        "commit",
        "corrupt",
        "missing",
        "incomplete",
        "revoked",
        "same-locale",
        "newest",
    ],
)
def test_shared_rst_requires_a_current_pair_not_just_a_common_title(library, bad):
    import json

    from kb.uiflow_navigation import PREFIX, mark_common_inputs

    add, find = library
    doc = "docs/source/unit/range.rst"
    en = add(
        "### RangeUnit.get_distance() -> float\n\nGet distance in centimeters.",
        family="unit",
        subject="Range Unit",
    )
    zh = add(
        "### 说明 · RangeUnit.get_distance() -> float\n\n获取以厘米为单位的距离。",
        family="unit",
        subject="Range Unit",
        locale="zh_CN",
    )
    pages = [en, zh]
    for n, page in enumerate(pages):
        page.update(
            source_rev=str(n) * 40, current_revision=1, availability="available", path_in_repo=doc
        )
    prompt = "UIFlow2 RangeUnit 怎么获取距离？"
    assert not find(prompt)["results"]
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE settings (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE snapshots (collection TEXT,id TEXT,source_rev TEXT,complete INTEGER);
        """)
        record = {"snapshot": "current", "commit": zh["source_rev"], "rst": doc, "sha256": "a" * 64}
        db.execute(
            "INSERT INTO snapshots VALUES('uiflow2-docs',?,?,1)", (record["snapshot"], record["commit"])
        )
        for page in pages:
            db.execute(
                "INSERT INTO settings VALUES(?,?)", (PREFIX + page["asset_id"], json.dumps(record))
            )
        mark_common_inputs(db, pages)
        match = find(prompt)["results"][0]
        assert match["heading"].endswith("RangeUnit.get_distance() -> float")
        assert "厘米" in match["snippet"] and match["citation"]["asset_id"] == zh["asset_id"]
        assert not find("UIFlow2 RangeUnit 如何以毫米为单位获取距离？")["results"]
        if bad == "missing":
            db.execute("DELETE FROM settings WHERE k=?", (PREFIX + en["asset_id"],))
        elif bad == "incomplete":
            db.execute("UPDATE snapshots SET complete=0")
        elif bad == "newest":
            db.execute("INSERT INTO snapshots VALUES('uiflow2-docs','new','later',1)")
        elif bad == "revoked":
            en["current_revision"] = 2
        elif bad == "same-locale":
            en["locale"] = "zh_CN"
        else:
            record[bad] = "b" * 64
            db.execute(
                "UPDATE settings SET v=? WHERE k=?",
                ("{" if bad == "corrupt" else json.dumps(record), PREFIX + en["asset_id"]),
            )
        mark_common_inputs(db, pages)
        assert all("_shared_rst" not in p for p in pages)
        if bad == "revoked":
            # Only the still-current standalone document remains in scope.
            assert [x["citation"]["asset_id"] for x in find(prompt)["results"]] == [zh["asset_id"]]
        else:
            assert not find(prompt)["results"]
