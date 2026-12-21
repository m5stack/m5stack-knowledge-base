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
