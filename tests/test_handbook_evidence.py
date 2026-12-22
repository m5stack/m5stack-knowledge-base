"""Scope, units and unsupported requests on synthetic, non-production passages."""

import pytest

from kb.handbook_evidence import supported
from kb.handbook_terms import norm, quantities
from tests.handbook_fixture import H, ask, dataset, identity


@pytest.mark.parametrize(
    "query,source",
    [
        ("10ms", "10000 微秒"),
        ("10µs", "0.01 ms"),
        ("-20℃", "-20.0 °C"),
        ("0.2 毫米", "0.0002 米"),
        ("0.02A", "20 mA"),
        ("2.1V", "2100000 μV"),
        ("0.05 GHz", "50 MHz"),
        ("半小时", "1800 秒"),
        ("1 小时", "60分钟"),
        ("dvdd 的公差", "DVDD 的容差 ±10%"),
        ("报告保存多少年", "原件保留 3 年"),
        ("收包率最低百分比", "收包率 98 %"),
    ],
)
def test_equivalent_evidence(query, source):
    assert supported(norm(query), norm(source))


@pytest.mark.parametrize(
    "query,source",
    [
        ("5ms", "50ms"),
        ("-20℃", "20℃"),
        ("200mA", "200 mV"),
        ("5V", "4.9999999999999999999999999999999 V"),
        ("芯片 DVDD", "芯片 AVDD"),
        ("脉冲宽度是多少微秒", "上电时间 30ms"),
        ("发送频率公差", "发送频率 20 MHz"),
        ("报告能宽限几天", "报告每周提交一次"),
        ("报告存放多少年", "2020 年起需留存报告"),
        ("丢包率", "发送率"),
        ("收包率最低百分比", "收包率高"),
        ("USB 眼图", "USB 接口图"),
        ("2 秒 300 mV", "2 秒 300 mA"),
    ],
)
def test_partial_overlap_cannot_supply_requested_detail(query, source):
    assert not supported(norm(query), norm(source))


def test_numbers_in_model_names_are_not_thresholds():
    assert not quantities(norm("Device5V chip SPI27MHz 型号T5ms"))


@pytest.mark.parametrize(
    "q",
    [
        "NimbusA 的延迟多少微秒，给脉冲宽度",
        "NimbusA 5000mV",
        "Nebula93 输出 AVDD",
        "Nebula93 的 2300mV 版本",
        "NimbusA launch guide 报告保存多少年",
        "嵌软，Orbit991 型号的高亮支路",
        "嵌软，Orbit991 和 Orbit992 的高亮支路",
    ],
)
def test_generic_mentions_are_not_specifications(q):
    with dataset() as (store, db, _):
        result = ask(store, db, identity(db, [H]), collections=[H], q=q)
        assert result["outcome"] == "insufficient_evidence"
        assert not result["results"]
        assert not store.models.called


def test_ecosystem_unit_variants_keep_the_same_test():
    with dataset() as (store, db, _):
        user = identity(db, [H])

        def lookup(t):
            row = ask(store, db, user, q="NimbusA " + t, criteria={"important": True})
            assert row["outcome"] == "found" and len(row["results"]) == 1
            return row["results"][0]["citation"]["handbook"]["test_id"]

        assert lookup("5 ms") == lookup("0.005 秒") == lookup("5000μs")
