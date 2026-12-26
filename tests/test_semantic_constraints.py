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


@pytest.mark.parametrize(
    "query,source,ok",
    [
        ("30cm 处声压是多少", "声压级 | 66 dB (0.3 m)", True),
        ("一米处声压是多少", "声压级 | 66 dB (10 cm)", False),
        ("十五厘米处声压是多少", "声压级 | 66 dB (5 cm)", False),
        ("四十厘米处声压是多少", "声压级 | 66 dB (0.4 m)", True),
        ("5 V 半米声压", "声压 | 66dB 500mm 5V", True),
        ("3 V 半米声压", "声压 | 66dB 500mm 5V", False),
        ("一米外声压值", "声压 | 89dB 50cm\n测距 | 1m", False),
        ("声压在 100cm 外呢", "测试距离| 1 m\n声压 | 65dB", False),
        ("-5 ℃下的探测距离", "最大探测距离 | 4 m @ -5°C", True),
        ("零下 5 ℃探测距离", "最大探测距离 | 7 m @ 5°C", False),
        ("10°C 下感应距离", "工作温度 | -10 ~ 50°C\n感应距离 | 3m", False),
        ("85°C的测温误差", "温度测量范围 | -50°C ~ 100°C", False),
        ("0.5°C 的测温误差", "测量精度 | ±0.5 °C", False),
        ("测温误差 28°C", "测量精度 | ±0.5 ℃ (0 ~ 45°C)", True),
        ("测温误差 28°C", "测量精度 | ±0.5 ℃ (0°C ~ 45°C)", True),
        ("周围20℃，工件75℃ 测温精度", "精度 | ±2°C（环境0~80℃，目标0～40℃）", False),
        ("周围20℃，工件75℃ 测温精度", "精度 | ±2°C（环境和目标均为0～40℃）", False),
        ("周围20℃，工件40℃ 测温精度", "精度 | ±2°C（环境和目标均为0～40℃）", True),
        ("如何设置温度报警", "高温报警", True),
    ],
)
def test_explicit_test_point_must_be_in_the_same_measurement(query, source, ok):
    assert constraints.supports_test_conditions(query, {"snippet": source}) is ok


@pytest.mark.parametrize(
    "query,observation",
    [
        ("1 m 处声压有多少分贝", "声压 | 66 dB (30cm)"),
        ("零下10℃的探测距离", "最大探测距离 | 8 m"),
        ("90℃时的测温误差", "测量精度 | ±2 ℃ (0 ~ 50°C)"),
    ],
)
def test_wrong_test_points_are_review_leads_but_unrelated_dimensions_are_not(query, observation):
    row = {"snippet": observation}
    assert not constraints.supports_test_conditions(query, row)
    assert constraints.supports_test_conditions(query, row, related_only=True)
    for noise in ("## 产品特性", "产品重量 | 26 g", "尺寸 | 13 x 55 mm", "工作电流 | 12mA"):
        assert not constraints.supports_test_conditions(query, {"snippet": noise}, related_only=True)


@pytest.mark.parametrize("mode", ["local", "auto", "semantic"])
def test_no_upgrade_of_unqualified_specs_even_with_a_relevant_passage(store, tmp_path, key, mode):
    probe = Probe()
    probe.pick = ""
    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    seed(
        store,
        """# Board Seven
## 规格参数
| 参数 | 数值 |
| --- | --- |
| 图像传感器 | AC003 |
| 工作电流 | 54mA |
| 产品重量 | 46g |
| 输出电流 | 额定 2A，峰值 4A |
| 保护时间 | 65ms |
| 声压级 | 59 dB (3 V, 40 cm) |
| 物体测温范围 | 0 ~ 300°C |

## 技术参数
| 项目 | 参数 |
| --- | --- |
| 测量精度 | ±1°C（目标与环境 0 ~ 40°C） |
""",
    )
    vectors.refresh(store, rt)
    headers = key(scopes=["search"], search_collections=[PRODUCTS])
    with TestClient(create_app(replace(store, models=rt)), headers=headers) as client:
        for phrase in (
            "图像传感器的暗电流",
            "What is the specified dark current of the image sensor",
            "称重最小能分辨多少克",
            "4A 峰值能维持多少毫秒",
            "3V 下两米处的声压级是多少分贝",
            "环境 10℃，物体 90℃ 时的测温误差",
        ):
            result = ask(client, "Board Seven " + phrase + "?", retrieval=mode)
            assert result["outcome"] == "insufficient_evidence", (phrase, result)
            assert all(hit["review_required"] for hit in result["results"])
            if mode == "local" and "声压" in phrase:
                assert result["total"] == 1
                assert "59 dB" in result["results"][0]["snippet"]
        direct = ask(client, "Board Seven 3V 下40cm处的声压级是多少分贝?", retrieval=mode)
        assert direct["outcome"] == "found" and "59 dB" in direct["results"][0]["snippet"]
        in_range = ask(client, "Board Seven 环境 10℃，物体 30℃ 时的测温误差?", retrieval=mode)
        assert in_range["outcome"] == "found" and "±1°C" in in_range["results"][0]["snippet"]


@pytest.mark.parametrize(
    "question,label,good,bad",
    [
        ("图像传感器暗电流", "暗电流", "30 nA", "48 mW"),
        ("最小能分辨多少克重量", "分度值", "0.02 g", "70 g/s"),
        ("4A 峰值能保持多少秒", "输出电流", "4A 峰值 2s", "峰值 3A 5s"),
        ("摄像头视角", "视角", "85°", "83 ℃"),
        ("测温精度", "测量精度", "±1°C", "±1% (25℃)"),
    ],
)
def test_semantic_measurement_requires_same_value_and_label(question, label, good, bad):
    keys = technical.properties(question, requested_keys(question, ""))
    check = constraints.validator({"keys": keys, "rest": question})
    assert check({"snippet": f"| {label} | {good} |"})
    assert check({"snippet": f"{label}：{good}"})
    assert not check({"snippet": f"| {label} | {bad} |\n| 其他 | {good} |"})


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
