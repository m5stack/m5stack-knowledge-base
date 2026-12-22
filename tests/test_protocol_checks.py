"""Cross-checks for reviewed, single-document protocol lookups."""

import pytest

from kb.db import transaction
from kb.worker import run
from tests.test_protocol_context import put, searcher

DEV = "Unit BeaconPad"

LENGTH = """## 寄存器总览

| 地址 | 名称 | 长度 | 权限 | 说明 |
| --- | --- | --- | --- | --- |
| 0x40-0x4F | RGB | 16 | R/W | 7 路 RGB 的前 17 字节；G/R/B |
"""

PARAM = """## 配置

### 识别

| 描述 | PID/FID | 值 |
| --- | --- | --- |
| 开启连续读取 | 7C 9A | 0 或 1 |

### 通知

| 描述 | PID/FID | 值 |
| --- | --- | --- |
| 音量 | 7C 9A | 0-20 |
"""

SIGNAL = """## 中断

向 LIGHT_IRQ 写 0 会清空队列并释放中断信号；向 IRQ_STAT 写 0 可清除触发状态并释放中断信号。

## 注意事项

INT 引脚保持低电平，必须向 IRQ_STAT 写 0 才会释放。
"""

ERRORS = """## 状态码

| 返回 | 含义 |
| --- | --- |
| ERROR:Error Frame | 长度错误 |
| ERROR:Error Frame Tag | 标签错误 |
| ERROR:Error Frame | 数据错误 |
"""

SENSORS = """## 指令

| Cmd | 指令名称 | 应答 |
| --- | --- | --- |
| 0x71 | 获取 RH01 测量温湿度 | Temp_low、Temp_high、Humidity |
| 0x72 | 获取 AP02 测量温度、大气压 | Temp_low、Temp_high、Pressure |
"""

SWITCH = """## 亮度配置

| 地址 | 名称 | 操作 |
| --- | --- | --- |
| 0xEF | Save | 写 1 保存 LED 配置，写 2 保存 RGB 配置 |
"""

MOTOR = """## 转向

| 地址 | 名称 | 长度 | 权限 | 说明 |
| --- | --- | --- | --- | --- |
| 0x21 | Direction | 1 | R/W | 转向，0/1 |
"""

VALID = """## 数据帧

| 字节 | 名称 | 说明 |
| --- | --- | --- |
| frame[5] | data_valid | 数据有效标志 |
| frame[6] | temp | 温度 |

frame[5] 是数据有效标志，仅在有效时使用温度值。
"""


@pytest.fixture
def check(store, client, key):
    ask = searcher(store, client, key)

    def resolve(text, prompt, *, name=DEV, query_name="U991", limit=5):
        title = name + " I2C 控制协议"
        with store.connect() as db, transaction(db):
            put(db, store, "U991", title, "# " + title + "\n\n" + text)
        assert run(store, once=True) == {"ready": 1}
        return ask(query_name + " " + prompt, limit=limit)

    return resolve


Q_LEN = "从 0x40 到 0x4F 到底是 16 还是 17 字节？"
Q_PID = "7C 9A 是调音量还是连续读取，这两处各填什么值？"
Q_INT = "LIGHT_IRQ 写 0 能释放中断吗，还是必须写 IRQ_STAT？"
Q_ERR = "只报 Error Frame，能确定是参数写太长了吗？"
Q_SENSOR = "读温度应该发哪条命令？"
Q_LIGHT = "灯的亮度要保存，0xEF 要写什么？"
Q_TURN = "方向写 1 是顺时针吗？"
Q_VALID = "数据帧怎么判断温度有效，标志必须等于 1 吗？"


@pytest.mark.parametrize("limit", [1, 5])
@pytest.mark.parametrize(
    "text,prompt,expected,review,lines",
    [
        (LENGTH, Q_LEN, "conflict", "column_length", [7]),
        (PARAM, Q_PID, "conflict", "parameter_code", [9, 15]),
        (SIGNAL, Q_INT, "conflict", "release_condition", [5, 9]),
        (ERRORS, Q_ERR, "insufficient_evidence", "return_code", [7, 9]),
        (SENSORS, Q_SENSOR, "ambiguous", "context", [7, 8]),
        (SWITCH, Q_LIGHT, "ambiguous", "context", [7]),
        (MOTOR, Q_TURN, "insufficient_evidence", "value_mapping", [7]),
        (VALID, Q_VALID, "insufficient_evidence", "value_mapping", [7, 10]),
    ],
)
def test_protocol_warning_precedes_limit(check, limit, text, prompt, expected, review, lines):
    packet = check(text, prompt, limit=limit)
    assert packet["outcome"] == expected
    assert packet.get("protocol_review") == review
    assert packet["clarification"]
    results = packet["results"]
    assert [r["citation"]["line_start"] for r in results[: len(lines)]] == lines[:limit]
    assert all(r["review_required"] for r in results)


@pytest.mark.parametrize(
    "text,q,old,new",
    [
        (LENGTH, Q_LEN, "17 字节", "16 字节"),
        (LENGTH, Q_LEN, "长度", "标志"),
        (LENGTH, Q_LEN, "前 17", "前 17 个报文，每帧 2"),
        (LENGTH, Q_LEN, "寄存器总览", "旧版寄存器总览"),
        (PARAM, Q_PID, "音量 | 7C", "音量 | 7D"),
        (PARAM, Q_PID, "PID/FID", "命令字节串"),
        (PARAM, Q_PID, "### 通知", "## 设备二\n\n### 通知"),
        (PARAM, Q_PID, "0-20", "0 或 1"),
        (SIGNAL, Q_INT, "必须向", "可向"),
        (SIGNAL, Q_INT, "必须向 IRQ_STAT", "必须向 UNRELATED"),
        (SIGNAL, Q_INT, "必须向", "仅当低功耗模式时必须向"),
        (ERRORS, Q_ERR, "Frame | 数据", "Frame Data | 数据"),
        (ERRORS, Q_ERR, "数据错误", "长度错误"),
        (ERRORS, Q_ERR, "| 返回 |", "| 示例 |"),
        (SENSORS, Q_SENSOR, "AP02", "RH01"),
        (SENSORS, Q_SENSOR, "获取 AP02 测量温度", "设置 AP02 温度阈值"),
        (SWITCH, Q_LIGHT, "保存 LED", "保存 RGB"),
        (MOTOR, Q_TURN, "转向，0/1", "转向，0/1，1 顺时针"),
        (VALID, Q_VALID, "仅在有效时", "必须等于 1，满足时"),
    ],
)
def test_no_alert_on_unrelated_or_resolved_conditions(check, text, q, old, new):
    assert old in text
    result = check(text.replace(old, new), q)
    assert result.get("protocol_review") in {None, "context"}
    assert result["outcome"] not in {"ambiguous", "conflict"}


@pytest.mark.parametrize("q", ["RH01 的温度要发哪条命令？", "AP02 获取温度应该发哪条命令？"])
def test_named_sensor_preserved(check, q):
    result = check(SENSORS, q)
    assert result["outcome"] == "found"
    assert q[:4] in result["results"][0]["snippet"]


@pytest.mark.parametrize(
    "name,ambiguous",
    [
        ("Unit BeaconPad", False),
        ("Unit BeaconPad v1.1", True),
        ("Unit BeaconPad-Lite", True),
    ],
)
def test_context_shows_complete_candidate_when_title_agrees(check, name, ambiguous):
    packet = check(
        "0x47 写入后需要重启才生效。", "0x47 写入后要重启吗？", name=name, query_name="BeaconPad"
    )
    assert packet["outcome"] == ("ambiguous" if ambiguous else "found")
    if not ambiguous:
        assert packet["resolved_filters"]["product"] == name


def test_specs_are_not_control_protocols(check):
    packet = check("音频解码芯片型号不能由这个命令确定。", "用的音频解码芯片是什么型号？")
    assert "protocol_review" not in packet


def test_a_serial_packet_is_not_evidence_of_an_i2c_transfer(check):
    packet = check(VALID, "串口帧怎么判断温度有效，标志必须等于 1 吗？")
    assert "protocol_review" not in packet
    assert not packet["results"]
