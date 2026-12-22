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
        ("需要几台", "三台样机"),
        ("测试要多久", "每台 30 分钟"),
        ("重复几次", "至少 7 次"),
        ("电流多少", "电流 0.01 mA"),
        ("电压等级", "3.3 V"),
        ("允许附件大小", "每份附件 50 MiB"),
        ("抽查数量", "按抽检要求"),
        ("固件回滚", "回刷旧版本"),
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
        ("传输多久", "版本 v3.1"),
        ("传输速度是多少", "版本 v3.1"),
        ("测试几次", "用 10 台"),
        ("测试几台", "重复 10 次"),
        ("电流多少", "充电电流稳定，电池 200 mAh"),
        ("电压等级", "电流 200 mA"),
        ("需要多久", "采样 500 次"),
        ("最低百分比", "5 次"),
        ("允许附件大小", "文件类型与压缩格式"),
        ("有效包率", "信号等级"),
        ("固件回滚", "固件安装"),
        ("抽检流程", "检查每台"),
        ("网络漫游", "网络连接"),
        ("示波器读数", "检测仪表"),
        ("寄存器值", "接口名称"),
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
