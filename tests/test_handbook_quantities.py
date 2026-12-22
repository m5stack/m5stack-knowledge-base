"""Synthetic requirement checks, including adversarial same-value passages."""

from types import SimpleNamespace

import pytest

from kb.handbook_evidence import supported
from kb.handbook_terms import norm, quantities
from tests.test_handbook_scope import case, feature, find


@pytest.mark.parametrize(
    "query,evidence",
    [
        ("输出功率不高于 37.5 mW", "输出功率 ≤ 37,500 μW"),
        ("容量 2.75 Ah", "2750 毫安时"),
        ("4.25 Wh", "4250 mWh"),
        ("1.25 MiB", "1,310,720 bytes"),
        ("12.5 MB", "100 Mbit"),
        ("最低温度 −17.25 ℃", "温度 ≥ -17.25 摄氏度"),
        ("四十五分钟", "0.75 h"),
        ("半小时", "30min"),
        ("0.75 小时", "45 minutes"),
        ("测试多久", "0.75 hours"),
        ("56 kbit/s", "7 kB/s"),
        ("12.5 MB/s", "１００ Ｍｂｐｓ"),
        ("0.125 Gbps", "125000 kbps"),
        ("27 公里/小时", "7.5 m/s"),
        ("成功率至少百分之九十七点五", "成功率 >= 97.5%"),
        ("三点五公里", "3500 m"),
        ("360 万像素", "3.6 MP"),
        ("421×681 像素", "421 x 681 px"),
        ("波特率为 38,400", "38.4 kBaud"),
        ("等待时间不超过 41 秒", "等待时间 41000 ms 以内"),
        ("功率上限是多少", "最大功率 37.5 mW"),
        ("如何测试功率", "检查仪器连接"),
        ("电池供电测试流程", "核对操作次序"),
        ("时长示例 37 秒", "例如 37 秒"),
        ("充电温度上限", "充电温度 < 31°C"),
        ("脉冲宽度 27μs", "脉冲宽度 0.027ms"),
        ("温度 -17~23°C", "温度 -17℃ 至 23℃"),
        ("温度低于 7 度", "温度 < 7℃"),
        ("功率上限 17 W", "功率上限=17W"),
        ("1 MW", "1000 kW"),
        ("通道 A 输出电流 19mA", "channel A 输出电流 19000 μA"),
        ("not less than 27 min", "至少 1620秒"),
        ("0,37 W", "370mW"),
        ("分辨率 421×681", "421 x 681 px"),
        ("输入电流 7mA，输出电流 13mA", "输入电流 0.007A；输出电流 0.013A"),
    ],
)
def test_quantity_evidence(query, evidence):
    assert supported(norm(query), norm(evidence))


@pytest.mark.parametrize(
    "query,evidence",
    [
        ("2.75 Ah", "2.75A"),
        ("4.25 Wh", "4250 mW"),
        ("2.3 W", "每个型号另行确定"),
        ("1.25 MB", "1.25 MiB"),
        ("1.25 MB", "1.25 Mb"),
        ("-17.25 ℃", "+17.25 °C"),
        ("时长 45min", "时长 45 minimum"),
        ("12.5 MB/s", "12.5 Mbit/s"),
        ("12.5 MBps", "12.5 Mbps"),
        ("125 Kbps", "125 kBaud"),
        ("速率 27 m/s", "距离 27 m"),
        ("成功率 96.3 %", "丢包率 96.3 %"),
        ("测距误差 8 cm", "测距 80 mm，误差待定"),
        ("361 万像素", "361 像素"),
        ("421×681 像素", "681×421 像素"),
        ("421×681 像素", "422×681 px"),
        ("波特率 38400", "另查端口设置"),
        ("输入功率 14 W", "输入功率 16 W，输出功率 14 W"),
        ("充电温度上限 31°C", "充电温度；放电温度上限 31°C"),
        ("充电温度上限 31°C", "充电温度下限 31°C"),
        ("恒流充电温度上限 31°C", "恒压充电温度上限 31°C"),
        ("关机功耗 3 mW", "关机功耗另定，待机功耗 3mW"),
        ("平均功率 12 W", "峰值功率 12 W"),
        ("DVDD 1.8V", "DVDD 1.6V，AVDD 1.8V"),
        ("延迟小于 27 ms", "延迟 ≤ 27 ms"),
        ("延迟不大于 27 ms", "延迟 ≥ 27 ms"),
        ("延迟 27 ms 以内", "延迟 27 ms 以上"),
        ("输出必须为 13 W", "示例：输出 13 W"),
        ("输出必须为 13 W", "输出 13 W（仅举例）"),
        ("输出要求 13 W", "例如，输出 13 W。按项目另定。"),
        ("输出必须为 13 W", "输出建议 13 W"),
        ("所有型号功率 13 W", "某类产品功率 13 W"),
        ("电流必须小于 13 mA", "e.g. 电流 < 13 mA"),
        ("输出功率是多少", "输出电流 7mA，输入功率 13 W"),
        ("温度上限", "测试时长不得超过 41 秒"),
        ("上传速度多少", "下载速度 27 Mbit/s"),
        ("波特率是多少", "双向测试 7 次"),
        ("文件大小是多少", "文件速度 387 KiB/s"),
        ("温度上限 31℃", "温度 31℃ 仅供参考"),
        ("重连时长必须 41 秒", "重连 39 秒，传输 41 秒"),
        ("必须持续 41 秒", "举例：先计时 37 秒，再计时 41 秒。"),
        ("功率为 13 W，时长是多少", "功率为 13 W"),
        ("温度不少于 7 度", "温度低于 7 度"),
        ("压降阈值多少", "电流 11mA"),
        ("下限 123 zzz", "按项目约定"),
        ("温度范围 12~21℃", "温度范围 14~21℃"),
        ("1 MW", "1 mW"),
        ("通道 A 输出电流 19mA", "通道 A 输出电流 17mA，通道 B 输出电流 19mA"),
        ("输入功率 13 W", "输入功率并非 13 W"),
        ("not less than 27 min", "小于 27 min"),
        ("输入必须为 13 W", "输入 ≥13 W"),
        ("功率为 13 W，至少 17 分钟", "功率为 13 W，不超过 17 分钟"),
    ],
)
def test_missing_field_value_or_qualifier(query, evidence):
    assert not supported(norm(query), norm(evidence))


def test_units_cannot_be_inside_identifiers():
    assert not quantities(norm("ZK7MB VE7mW Q41ms L23px 21minimum 21hrs2"))


def test_unrelated_roles_or_other_criteria_cannot_supply_missing_values():
    pages = [
        feature("SylvanX", "输出功率", "规定输出 37 mW。示例输出 29 mW。"),
        feature("SylvanX", "输入功率", "规定输入 29 mW"),
        case("reference", "Bench notes", "规定输出 29 mW"),
    ]
    only_test = SimpleNamespace(status=None, important=None)
    rows, state, _ = find("SylvanX 输出功率 37000μW", pages, criteria=only_test)
    assert state == "found" and len(rows) == 1 and rows[0][1].asset["role"] == "test"
    rows, state, _ = find("SylvanX 输出功率必须为 29mW", pages, criteria=only_test)
    assert state == "insufficient_evidence" and rows == []


@pytest.mark.parametrize(
    "source",
    ["RA-17V", "pack X-81mA", "NL-271MB", "NX-8mW", "3S 锂电池", "4S LiPo", "2S电芯"],
)
def test_identifier_suffixes_and_series_cell_counts_are_not_quantities(source):
    assert not quantities(norm(source))


@pytest.mark.parametrize(
    "query,source",
    [
        ("8 mAh", "8 mA·h"),
        ("0.005 A", "0,005 A"),
        ("7 Mbit/s", "7 Mbit / s"),
        ("17.5 MHz", "17,500 kHz"),
        ("7 mHz", "0.007 Hz"),
        ("1,234,567 bytes", "9,876,536 bits"),
        ("功率测试 12 min", "功率测试持续 720 秒"),
        ("温度测试至少 17 秒", "至少 17s"),
        ("成功率是多少", "成功率 91%"),
        ("输出电压±2.7%", "输出电压允差 ±2.7%"),
        ("温升 4℃", "temperature rise 4 °C"),
        ("8 kiB/s", "64 Kibit/s"),
        ("0.125 kB", "1 kb"),
        ("温度 ≤ -17 °C", "温度不超过 − 17 ℃"),
        ("输出电压是不是 18 V", "输出 18V"),
        ("输入电压 18V", "输入电压 18 V，比如下一项输出为 7 V。"),
        ("延迟上限 27ms", "latency up to 27 ms"),
    ],
)
def test_measurement_variants(query, source):
    assert supported(norm(query), norm(source))


@pytest.mark.parametrize(
    "query,source",
    [
        ("电压限值 17V", "选用型号 RA-17V"),
        ("持续 2s", "使用 2S 电池"),
        ("8 mA", "8 mA·h"),
        ("9 W", "9 W h"),
        ("5 A", "0,005 A"),
        ("7 Mbit", "7 Mbit / s"),
        ("7 mHz", "7 MHz"),
        ("温度上限 7mA", "电流上限 7mA"),
        ("温度上限 4℃", "温升上限 4℃"),
        ("温升 4℃", "温度 4℃"),
        ("信号衰减15dB", "增益15dB"),
        ("输出电压±2.7 A", "输出电流允差 ±2.7 A"),
        ("最低功率 7V", "最低电压7V"),
        ("上传速度 7 MB", "上传容量 7 MB"),
        ("小于 1 ms", "小于 1ms，示例而已"),
        ("1 kb", "1 kB"),
        ("温度 17°C", "温度 − 17 ℃"),
        ("输出电压是不是 18 V", "输入电压为 18V，输出另定"),
        ("不是 18 V", "确认为 18V"),
        ("输出必须 18 V", "输出 18 V，仅作示例。"),
        ("输出必须 18 V", "输出 18 V，仅供参考。"),
        ("required output 18 V", "output 18 V, example only."),
        ("功率 7 W", "功率 != 7 W"),
    ],
)
def test_unrelated_numeric_fragments_are_not_evidence(query, source):
    assert not supported(norm(query), norm(source))
