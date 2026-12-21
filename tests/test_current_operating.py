"""Operating conditions must refer to the same printed measurement."""

import pytest

from kb import technical
from tests import test_technical
from tests.test_technical import SPEC, absent

sandbox = test_technical.sandbox


@pytest.mark.parametrize("mode", ["search", "facts"])
@pytest.mark.parametrize(
    "label, reading, question, supported",
    [
        (
            "工作功耗",
            "DC 5V@45mA（最大亮度全亮）",
            "关闭灯光时工作电流多少毫安",
            "灯光全亮时工作电流多少毫安",
        ),
        (
            "休眠电流",
            "USB 供电 5V@82uA（含 PD 电阻损耗）",
            "扣除 PD 电阻损耗后，USB 供电时休眠电流多少微安",
            "含 PD 电阻损耗时 USB 供电休眠电流多少微安",
        ),
        (
            "工作电流",
            "电池供电 DC 4.2V@98mA",
            "使用外接电源时工作电流是多少",
            "使用电池供电时工作电流是多少",
        ),
        ("待机电流", "外部电源供电 5V@3mA", "电池供电时待机电流是多少", "外接电源时待机电流是多少"),
        ("工作电流", "DC 5V@32mA", "外接电源时工作电流多少", "工作电流多少"),
        ("工作功耗", "灯光关闭 DC5V@27mA", "开灯时工作电流多少", "关灯时工作电流多少"),
        ("工作功耗", "灯光全亮 90mW", "关闭灯光时工作功耗有多大", "灯光全亮时工作功耗有多大"),
        ("休眠功耗", "含降压损耗 40µW", "不含降压损耗时休眠功耗多少", "包括降压损耗时休眠功耗多少"),
        ("工作功耗", "电池供电 5V@25mA", "外接电源时工作功耗多少", "电池供电时工作功耗多少"),
        ("工作电流", "电池供电 25mA", "不使用电池供电时工作电流多少", "电池供电时工作电流多少"),
        (
            "休眠电流",
            "5V@8uA（不含电阻损耗）",
            "含电阻损耗时休眠电流多少",
            "扣除电阻损耗后休眠电流多少",
        ),
    ],
)
def test_explicit_conditions_need_support_on_single_rows(
    sandbox, mode, label, reading, question, supported
):
    add, ask = sandbox
    add(SPEC + f"| {label} | {reading} |")
    absent(ask("Probe7 " + question, mode=mode))
    response = ask("Probe7 " + supported, mode=mode)
    assert response["outcome"] == "found", response
    (item,) = response["results"]
    assert item["type"] == "fact" and item["value"] == reading
    assert item["citation"]["line_start"] == 4


@pytest.mark.parametrize(
    "label, one, two, query",
    [
        ("工作功耗", "灯光熄灭 5V@7mA", "全亮 5V@32mA", "关掉灯光后工作电流多少"),
        ("工作功耗", "灯光熄灭 40mW", "全亮 130mW", "关掉灯光后工作功耗多少"),
        (
            "休眠电流",
            "USB：5V@13uA（不含电阻损耗）",
            "USB：5V@88uA（含电阻损耗）",
            "扣除电阻损耗后 USB 休眠电流多少",
        ),
        ("工作电流", "外接电源 5V@22mA", "电池供电 4.2V@18mA", "外部供电时工作电流多少"),
    ],
)
def test_measurement_and_condition_cannot_cross_operating_points(sandbox, label, one, two, query):
    add, ask = sandbox
    add(SPEC + f"| {label} | {one} / {two} |")
    answer = ask("Probe7 " + query)
    assert answer["outcome"] == "found", answer
    (row,) = answer["results"]
    assert row["matched_condition"] == one
    assert row["value"] == one + " / " + two
    absent(ask("Probe7 在 4.2V 下" + query))


def test_battery_as_condition_does_not_drop_an_explicit_capacity_request(sandbox):
    add, ask = sandbox
    add(SPEC + "| 电池容量 | 350mAh |\n| 工作电流 | 电池供电 4V@8mA |")
    answer = ask("Probe7 电池容量和电池供电时的工作电流分别是多少")
    assert answer["outcome"] == "found"
    assert {r["key"] for r in answer["results"]} == {"battery_capacity", "current"}


def test_aliases_are_bound_to_expressed_conditions():
    for query, positive, negative in (
        ("lights off", "灯光关闭", "灯光开启"),
        ("未开启灯光", "关灯", "亮灯全亮"),
        ("使用外接电源", "外部供电", "未接外部电源"),
        ("外部供电", "external power", "battery powered"),
        ("不计损耗", "excluding losses", "including losses"),
    ):
        assert technical.operating_matches(query, positive)
        assert not technical.operating_matches(query, negative)
        assert not technical.operating_matches(query, "5V @ 10mA")
        assert technical.operating_matches("工作电流", negative)
