"""A uniformly confident upstream response cannot manufacture measurements."""

from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import constraints, models, technical, vectors
from kb.app import create_app
from kb.parsers_facts import requested_keys
from tests.test_models import PRODUCTS, seed, settings
from tests.test_semantic import Probe, ask

SOURCE = """# Board Seven
## 参数
| 规格 | 实测数据 |
| --- | --- |
| 麦克风 | XAC2567 |
| 串行接口 | JX1.25-4P |
| 图像接口 | 16 位并口 |
| 键位数量 | 12 |
| 功耗 | 工作：5V @ 19mA<br>待机：12V @ 70µA |

## 耗电测试
| 档位 | DC 5 V 下工作电流（mA） | DC 12 V 下最大工作电流（μA） |
| --- | --- | --- |
| PX7 | 12.6 | 700 |
| PX8 | 20.1 | 820 |

## 结构说明
载板上有 3 个滑块，外壳上还有 8 个开孔。

## 部件实测
| 部件 | DC 5V 下工作电流 |
| --- | --- |
| 显示屏 | 22.8mA |
| 扬声器 | 15.2mA |
"""


@pytest.fixture
def confident(store, tmp_path, admin, key):
    # Even the wrong rows receive 0.98 and the packet receives 0.99.
    probe = Probe()
    probe.pick = ""
    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    seed(store, SOURCE)
    vectors.refresh(store, rt)
    headers = key(scopes=["search"], search_collections=[PRODUCTS])
    with TestClient(create_app(replace(store, models=rt)), headers=headers) as client:
        yield client


@pytest.mark.parametrize("mode", ["auto", "semantic"])
def test_hard_constraints_survive_unanimous_votes(confident, mode):
    for text in (
        "有几个麦克风",
        "串行接口数量是什么",
        "图像接口有几个",
        "每通道有几个按键",
        "how many keys per channel",
        "待机电流多少毫安",
        "最大工作电流是多少毫安",
        "经 USB-C 供电时的工作电流多少",
        "在 80% 负载下工作电流是多少",
        "仅屏幕工作电流多少微安",
        # The voltage, state, units and bound all exist, but never
        # together in one measurement in the power cell or mode table.
        "在 5 V 供电时待机电流多少微安",
        "在 12 V 下调到 PX7 档，工作电流是多少毫安",
        "在 5 V 下调到 PX7 档，最大工作电流是多少毫安",
    ):
        q = "Board Seven " + text + "?"
        local = ask(confident, q, retrieval="local")
        assert local["outcome"] == "insufficient_evidence" and not local["results"], text
        answer = ask(confident, q, retrieval=mode)
        assert answer["retrieval"].get("support") == 0.99, text
        assert answer["outcome"] == "insufficient_evidence" and not answer["results"], text
        assert answer["total"] == 0


def test_semantic_passages_must_still_allow_printed_measurements(confident):
    for text, printed in (
        ("滑块数量是什么", "3 个滑块"),
        ("仅屏幕工作电流多少", "显示屏 | 22.8mA"),
        ("在 12 V 供电时待机电流多少微安", "待机：12V @ 70µA"),
        ("在 5 V 下调到 PX7 档，工作电流是多少毫安", "PX7 | 12.6"),
        ("在 12 V 下调到 PX7 档，最大工作电流是多少微安", "PX7 | 12.6 | 700"),
    ):
        q = "Board Seven " + text + "?"
        assert ask(confident, q, retrieval="local")["outcome"] == "insufficient_evidence", text
        answer = ask(confident, q)
        assert answer["outcome"] == "found", text
        (row,) = answer["results"]
        assert printed in row["snippet"] and row["review_required"], text
        assert row["scores"]["jev"] == 0.98 and answer["retrieval"]["support"] == 0.99


def guard(text):
    keys = technical.properties(text, requested_keys(text, ""))
    return constraints.validator({"rest": text, "keys": keys, "scoped": True})


def test_bilingual_units_can_match_without_prefix_conversion_or_arithmetic():
    row = {"table_header": "| Mode | Current (µA) |", "snippet": "| Idle | 7 |"}
    assert guard("待机电流是多少微安")(row)
    assert not guard("待机电流是多少毫安")(row)
    assert not guard("待机电流是多少A")(row)
    assert guard("what is the standby current in uA?")(
        {"table_header": "| 模式 | 功耗 |", "snippet": "| 待机 | 7μA |"}
    )
    current = guard("工作电流是多少")
    for unit in ("mAh", "Wh", "mW", "W"):
        assert not current({"snippet": "工作功耗 5V / 8" + unit})
    assert current({"snippet": "工作功耗 5V / 8mA"})
    assert guard("工作功耗多少瓦")({"snippet": "工作功耗 8W"})


def test_a_number_must_count_the_requested_object_and_scope():
    count = guard("每通道有几个按键")
    assert not count({"snippet": "每通道支持独立输入，控制台一共带有 3 个按键。"})
    assert count({"snippet": "每通道带有 3 个按键。"})
    assert not guard("有几个麦克风")(
        {"table_header": "| 参数 | 数值 |", "snippet": "| 麦克风 | XAC2567 (4 个引脚) |"}
    )
    assert guard("有几个麦克风")({"snippet": "配备双麦克风。"})
    ports = guard("232 接口有几个")
    assert not ports({"snippet": "载板可使用 232 接口。"})
    assert ports({"snippet": "载板带有 2 个 232 接口。"})


def test_component_names_and_other_topics_do_not_require_a_reading():
    for query in (
        "电流传感器芯片型号",
        "低功耗模式的设置方法",
        "What is the current firmware version?",
    ):
        assert guard(query) is None


def test_table_headings_and_standalone_condition_columns():
    pair = {
        "heading": "工作和待机功耗",
        "table_header": "| 工作电流 (mA) | 待机电流 (μA) |",
        "snippet": "| 12.6 | 725 |",
    }
    assert guard("工作电流是多少毫安")(pair)
    assert not guard("工作电流是多少微安")(pair)
    assert not guard("待机电流是多少毫安")(pair)
    row = {
        "heading": "工作和待机功耗",
        "table_header": "| 状态 | 供电电压 (V) | 电流 (mA) |",
        "snippet": "| 工作 | 5 | 12.6 |",
    }
    assert guard("5V 供电时工作电流是多少毫安")(row)
    assert not guard("5V 供电时待机电流是多少毫安")(row)
    assert not guard("12V 供电时工作电流是多少毫安")(row)
    row = {"table_header": "| 项目 | 读数 |", "snippet": "| 功耗 | 工作：5V@19mA、待机：12V@70µA |"}
    assert not guard("5V 待机电流是多少微安")(row)
    assert guard("12V 待机电流是多少微安")(row)


@pytest.mark.parametrize(
    "question",
    [
        "工作电流是多少（微安）？",
        "工作电流有多大？请用微安表示。",
        "What is the operating current in microamps?",
        "工作时要多少毫瓦？",
        "在 65℃ 下工作电流是多少？",
        "最大工作电流是多少毫安？",
    ],
)
def test_unrelated_maximum_and_explicit_unit_or_temperature(question):
    row = {"snippet": "工作功耗 5V@32mA（最大亮度）"}
    assert not guard(question)(row)
    assert guard("How many milliamps does it draw while operating?")(row)


def test_component_and_switch_polarity():
    row = {"snippet": "待机电流 5V@29mA（整机，不包括 DSI 接口屏幕）"}
    assert not guard("仅屏幕待机电流多少毫安")(row)
    assert not guard("算上屏幕整机待机电流多少毫安")(row)
    assert guard("不含屏幕的整机待机电流是多少毫安")(row)
    row = {"snippet": "待机电流 USB 5V 供电（不带电池）5V@41.7mA"}
    assert not guard("USB 供电并且装了电池时待机电流多少毫安")(row)
    row = {"snippet": "待机电流（开关打开）4.2V@30微安"}
    assert guard("开关打开时待机电流多少微安")(row)
    assert not guard("开关关闭时待机电流多少微安")(row)


def test_partial_counts_need_their_own_explicit_subtotal():
    sides = guard("想做跑马灯，每边能用几颗灯珠？")
    row = {"table_header": "| 参数 | 读数 |", "snippet": "| RGB LED | 8 x A123 |"}
    assert not sides(row)
    row["snippet"] = "| RGB LED | 8 x A123（两侧各 4 颗） |"
    assert sides(row)
    pair = guard("GPIO 输入和输出各有几路？")
    assert pair({"snippet": "预留 GPIO 扩展能力（2 路输入、4 路输出）"})
    assert not pair({"snippet": "预留 GPIO 扩展能力（2 路输入、输出可配置）"})
    assert not pair({"snippet": "音频有 2 路输入和 4 路输出。"})
    buttons = guard("How many buttons are there?")
    assert buttons({"snippet": "There are 4 buttons on the top panel."})
    assert not buttons({"snippet": "There are 4 pins behind the buttons."})


def test_each_measurement_needs_its_own_support_at_the_same_level():
    ctx = {"keys": ["current"], "scoped": True, "rest": "PWM 40% 下噪声和工作电流各是多少"}
    current, noise = constraints.requirements(ctx)
    reading = {"table_header": "| 指标 | 测量 |", "snippet": "| 工作功耗 | PWM40%:5V@28mA |"}
    assert current(reading) and not noise(reading)
    decibels = {**reading, "snippet": "| 噪音测试 | PWM40%:54dB |"}
    assert not current(decibels) and noise(decibels)
    assert not noise({**reading, "snippet": "| 噪音测试 | PWM80%:74dB |"})
    checks = constraints.requirements({**ctx, "rest": "工作和待机电流分别是多少"})
    assert len(checks) == 2
    assert sum(bool(test(reading)) for test in checks) == 1


@pytest.mark.parametrize(
    ("title", "value"),
    [
        ("硬件 Socket 数量", "8 路独立硬件 Socket"),
        ("灯珠数量", "64 颗 (8x8 矩阵)"),
        ("按键数量", "8 路独立按键输入"),
        ("通道数", "72 搜索通道"),
        ("驱动通道数", "4"),
        ("继电器通道数", "4x (COM, NO 接口)"),
    ],
)
def test_labeled_counts_allow_a_breakdown_but_not_an_unrelated_dimension(title, value):
    row = {"table_header": "| 规格 | 参数 |", "snippet": f"| {title} | {value} |"}
    check = guard(title + "是多少？")
    assert check(row)
    assert not check({**row, "snippet": f"| {title} | 16 位并口 |"})
