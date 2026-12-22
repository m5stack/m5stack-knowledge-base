"""A matching method alone is not proof of units, bounds or a time window."""

import sqlite3

import pytest

from kb import knowledge, uiflow, uiflow_lookup
from tests.test_uiflow_transfer import add, search


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    knowledge.init_index(connection)
    yield connection
    connection.close()


def _methods(db, page, question):
    return {r["heading"].split("(", 1)[0] for r in search(db, [page], question)}


@pytest.mark.parametrize(
    "question",
    [
        "Which Button method checks if a long press is still in progress?",
        "Which I2C function reads a specified number of bytes from a register?",
    ],
)
def test_operation_phrase_cannot_erase_an_unknown_controller(question):
    assert not uiflow._operation(question).board
    assert uiflow._operation(question.rstrip("?") + " on Atlas Z?").board == "atlasz"


@pytest.mark.parametrize(
    "question,want",
    [
        ("IMU 怎么确认启动时有没有探测到惯性传感器？", "IMU.isEnabled"),
        ("IMU 开机时是否被识别到了？", "IMU.isEnabled"),
        ("How do I check if the IMU was detected during initialization?", "IMU.isEnabled"),
        ("IMU 怎样知道上次开机时有没有探测到惯性传感器？", None),
        ("IMU 如何查询上个月初始化时是否检测到传感器？", None),
        ("IMU 如何获得上次测量的磁场？", None),
        ("IMU 如何初始化？", "M5.begin"),
        ("Which IMU method returns all magnetometer axes as a tuple?", "IMU.getMag"),
        ("Which IMU method returns a magnetometer tuple on Atlas Z?", None),
    ],
)
def test_initialization_action_and_detection_result_remain_separate(db, question, want):
    doc = add(
        db,
        "motion",
        """### M5.begin()

Initialize the IMU during startup.

### IMU.isEnabled()

Return true if an IMU was detected during M5.begin().

### IMU.getMag()

Get the tuple of x, y and z magnetometer readings.

### IMU.log()

开机时检查惯性传感器。
""",
        subject="IMU",
        family="hardware",
    )
    rows = search(db, [doc], question)
    if not want:
        assert not rows
    else:
        assert rows and rows[0]["heading"].startswith(want + "(")


@pytest.mark.parametrize(
    "question, expected",
    [
        ("FieldProbe 如何读取摄氏温度？", "get_temperature"),
        ("FieldProbe 如何读取华氏温度？", None),
        ("FieldProbe 如何读取绝对湿度？", None),
        ("FieldProbe 如何读取相对湿度？", "get_humidity"),
        ("FieldProbe 如何获取上个月的平均温度？", None),
        ("FieldProbe 如何获取过去三小时的湿度？", None),
        ("How may I read the pressure directly in hPa on FieldProbe?", "get_pressure"),
        ("How can I get pressure directly in psi on FieldProbe?", None),
        ("FieldProbe 如何读取以英寸为单位的距离？", None),
        ("How may I read the distance directly in centimeters on FieldProbe?", "get_distance"),
        ("FieldProbe 如何读取单个像素的温度？", "get_pixel_temperature"),
    ],
)
def test_fields_require_the_same_units_and_scope(db, question, expected):
    page = add(
        db,
        "probe",
        "### FieldProbe.get_temperature()\n\nRead the temperature in °C.\n\n"
        "### FieldProbe.get_pressure()\n\nRead the pressure in hPa.\n\n"
        "### FieldProbe.get_humidity()\n\nGet relative humidity.\n\n"
        "### FieldProbe.get_distance()\n\nRead the distance in cm.\n\n"
        "### FieldProbe.get_pixel_temperature(x, y)\n\n"
        "Read the temperature of the pixel at the specified coordinates.",
    )
    assert _methods(db, page, question) == ({"FieldProbe." + expected} if expected else set())


@pytest.mark.parametrize(
    "subject, leaf, explanation, question, supported",
    [
        ("RTC", "timezone", "Adjust the time zone.", "如何根据城市自动设置时区？", False),
        ("RTC", "timezone", "Adjust the time zone.", "如何设置时区？", True),
        (
            "I2C",
            "scan",
            "Scan addresses from 0x10 to 0x65.",
            "怎么扫描 0x10 到 0x65 的设备地址？",
            True,
        ),
        (
            "I2C",
            "scan",
            "Scan addresses from 0x10 to 0x65.",
            "怎么扫描 0x11 到 0x64 的设备地址？",
            False,
        ),
        ("I2C", "readfrom_mem", "Read one register.", "如何一次读取多个设备的寄存器并求和？", False),
        ("I2C", "readfrom_mem", "Read one register.", "如何读取寄存器？", True),
        ("Button", "wasHold", "The button has been held.", "如何判断长按了三分钟？", False),
        ("Button", "wasHold", "The button has been held.", "如何判断长按？", True),
        (
            "Button",
            "wasDoubleClicked",
            "Detect exactly two clicks.",
            "which function detects exactly two clicks?",
            True,
        ),
        (
            "Button",
            "wasDoubleClicked",
            "Detect exactly two clicks.",
            "which function detects exactly four clicks?",
            False,
        ),
        ("Speaker", "isPlaying", "Audio is playing.", "怎么获取上月的播放时长总和？", False),
        (
            "Speaker",
            "getVolumePercentage",
            "Get a ratio from 0.0 to 1.0.",
            "如何读取 0.0 到 1.0 的音量比值？",
            True,
        ),
        (
            "Speaker",
            "getVolumePercentage",
            "Get a ratio from 0.0 to 1.0.",
            "如何读取 0.0 到 2.0 的音量比值？",
            False,
        ),
    ],
)
def test_hardware_requires_an_explanation_of_the_constraint(
    db, subject, leaf, explanation, question, supported
):
    page = add(
        db, "hardware", f"### {subject}.{leaf}()\n\n{explanation}", subject=subject, family="hardware"
    )
    assert _methods(db, page, subject + " " + question) == (
        {subject + "." + leaf} if supported else set()
    )


def test_typed_sample_is_not_an_example_or_a_neighboring_device(db):
    page = add(
        db, "one", "### MeterProbe.fetch()\n\nRead an unsigned 10-bit sample.", subject="MeterProbe"
    )
    other = add(db, "two", "### OtherProbe.get_sample()\n\nRead a signed 12-bit sample.")
    question = "How do I get a signed 12 bit sample from MeterProbe?"
    assert uiflow.explicit("UIFlow2 " + question)
    assert not search(db, [page, other], question)
    assert not uiflow.explicit("UIFlow2 How do I download a 12-bit sample program for MeterProbe?")


@pytest.mark.parametrize(
    "question, example",
    [
        ("如何读出华氏温度?", "The reading is in °C, not °F."),
        ("How do I read Fahrenheit?", "Read Celsius. For example, convert to Fahrenheit."),
        ("哪种操作能读取绝对湿度？", "Returns relative humidity."),
        ("按住四秒钟再执行", "按住五秒钟再执行"),
        ("Return a signed 24-bit sample.", "Read unsigned 24-bit samples."),
        ("Return a signed 24-bit sample.", "Read signed 12-bit samples."),
        ("Scan 0x20 to 0x2F", "Scan 0x20 and 0x2F."),
        ("Check for exactly three clicks.", "Detect exactly two clicks."),
        ("六小时内的最大值", "Return the maximum."),
        ("如何在右下角绘制？", "在左下角绘制。"),
    ],
)
def test_one_declaration_must_support_every_constraint(question, example):
    assert not uiflow_lookup.qualifiers_supported(question, example)


@pytest.mark.parametrize(
    "question, evidence",
    [
        ("读取摄氏温度", "Get a reading in °C."),
        ("Scan 0x30 到 0x57", "Scan addresses between 0x30 and 0x57."),
        ("Read a signed 12 bit sample.", "Read a signed 12-bit sample."),
        ("获取上周的平均温度", "获取上周的平均温度。"),
        ("如何直接读取距离", "Read distance."),
    ],
)
def test_constraints_accept_the_matching_declaration(question, evidence):
    assert uiflow_lookup.qualifiers_supported(question, evidence)


@pytest.mark.parametrize(
    "action",
    [
        "怎样读取上周的主音量？",
        "如何获取最大音量并重新设置？",
        "怎么每隔三分钟读取一次音量？",
        "如何读取第二台设备的音量？",
        "如何读取音量并重启？",
    ],
)
def test_hardware_action_alone_does_not_answer_a_conditional_question(db, action):
    page = add(
        db,
        "audio",
        "### Speaker.getVolume()\n\nRead the volume.\n\n### Speaker.save()\n\nStore the maximum level.",
        subject="Speaker",
        family="hardware",
    )
    assert not search(db, [page], "Speaker " + action)
    assert _methods(db, page, "Speaker 如何读取音量？") == {"Speaker.getVolume"}


def test_return_type_route_cannot_drop_an_explicit_history_window(db):
    page = add(
        db,
        "ui",
        "### M5Roller.get_selected()\n\nGet the selected index.",
        subject="M5Roller",
        family="m5ui",
    )
    assert search(db, [page], "M5UI 如何获取滚轮选中项的编号？")
    assert not search(db, [page], "M5UI 如何获取上周滚轮选中项的编号？")
