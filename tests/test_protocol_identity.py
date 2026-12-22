"""Synthetic identity tests. No registry, text index, ranking or service needed."""

from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest

from kb.protocol_identity import resolve


def doc(key, name, sku, bus="I2C", **extra):
    return {
        "asset_id": key,
        "collection": "product-protocols",
        "product": name,
        "sku": sku,
        "title": f"M5Stack {name} {bus} 控制协议",
        "filename": bus + ".md",
        **extra,
    }


def shared(key, subject, *pairs, bus="I2C"):
    return {
        "asset_id": key,
        "collection": "product-protocols",
        "title": f"{subject} {bus} 控制协议",
        "filename": bus + ".md",
        "protocol_sources": [{"product": name, "sku": sku} for name, sku in pairs],
        "related_products": [name for name, _ in pairs],
    }


def expect(rows, q, *ids, clarify=False):
    target = resolve(rows, q)
    assert target is not None
    assert tuple(a["asset_id"] for a in target.assets) == tuple(sorted(ids))
    assert target.clarify is clarify
    return target


BASE = doc("a", "Unit BeamDeck", "Q456", aliases=["GlowRig"])
NEXT = doc("b", "Unit BeamDeck v1.2", "Q456-R")
WIRED = doc("c", "Unit 6Valves3-I2C", "Q556")
LINK = doc("d", "Unit 6Valves3-Chain", "Q557", "UART")
CHIP = shared("chip", "PH50E7", ("Sky Dock", "C801"), ("Wall Panel", "C802"))
POWER = shared("power", "Clock9", ("Sky Dock", "C801"), ("Clock9", "R881"))


def test_frozen_result_keeps_input_and_deduplicates_documents():
    rows = [NEXT, BASE, deepcopy(NEXT)]
    before = deepcopy(rows)
    target = expect(iter(rows), "Ｑ４５６‑Ｒ 的 I²C 寄存器 FAN_CFG 是 0xFA 吗？", "b")
    assert target.filters == {"product": "Unit BeamDeck v1.2", "sku": "Q456-R"}
    assert "FAN_CFG" in target.rest and "0xFA" in target.rest
    assert "I2C" not in target.rest and "Q456" not in target.rest
    with pytest.raises(FrozenInstanceError):
        target.rest = "other"
    assert rows == before


@pytest.mark.parametrize(
    ("q", "key"),
    [
        ("Unit BeamDeck（Q456）上，哪条指令写偏移 0x0A？", "a"),
        ("Q456 IIC 7 位地址", "a"),
        ("根据 glowrig 通信协议，固件会返回几个字节？", "a"),
        ("Unit Beam Deck V1.2 复位指令", "b"),
        ("Q456-R改I2C地址重启会丢吗？", "b"),
        ("Unit 6Valves3‑I2C 的 GPIO6", "c"),
        ("Unit 6Valves3-Chain 用 0x51 读取单路 ADC", "d"),
    ],
)
def test_exact_boundaries_and_printed_word_seams(q, key):
    expect([BASE, NEXT, WIRED, LINK], q, key)


@pytest.mark.parametrize(
    "q",
    [
        "Q456-X",
        "Q456-R2",
        "Q456-R.B",
        "Q456/R",
        "Q456_2",
        "AQ456",
        "Q456+",
        "Q456 - R",
        "Q456 Lite",
        "Q456 2.0",
        "Unit BeamDeck v2.2",
        "Unit BeamDeck v1.2 Mini",
        "Unit BeamDeck Q456-R",
        "Unit BeamDeck (Q999)",
        "Unit BeamDeck Q456-X",
        "Unit BeamDeck Q456-R2",
        "Q456 6Valves3-Chain",
        "Unit BeamDeck 硬件版本 v8",
        "GlowRig-V2",
        "GlowRigX",
        "XGlowRig",
        "Glow.Rig",
        "Hat BeamDeck",
        "Be amDeck",
        "Q556 UART",
        "Q557 I2C",
        "Q456 SPI",
        "Q456 I2C 和 SPI",
        "Q456 RS-485",
        "Q456 ESP-NOW",
        "Q456 的 CAN 总线",
        "Q456 AT 协议",
        "I2C 协议地址",
        "0x51",
    ],
)
def test_unknown_suffix_model_alias_bus_or_version_cannot_select_a_neighbour(q):
    assert resolve([BASE, NEXT, WIRED, LINK], q) is None


def test_omissions_still_require_clarification_in_a_narrowed_view():
    for title, rows in (("BeamDeck", [BASE, NEXT]), ("6Valves3", [WIRED, LINK])):
        q = "有个 " + title + "，怎么读状态？"
        expect(rows, q, *(a["asset_id"] for a in rows), clarify=True)
        for only in rows:
            target = expect([only], q, only["asset_id"], clarify=True)
            assert target.filters == {}
        assert resolve([], q) is None
    assert resolve([NEXT], "Q456 的地址") is None
    assert resolve([BASE], "Q456-R 的地址") is None
    expect([NEXT], "Unit BeamDeck 的地址", "b", clarify=True)
    expect([WIRED, LINK], "6Valves3 串口命令", "d", clarify=True)
    expect([{**BASE, "aliases": ["BeamDeck"]}], "BeamDeck 的指令", "a", clarify=True)


def test_scanner_category_is_a_prompt_only_with_visible_title_evidence():
    reader = doc("reader", "VisionBox", "Q721", "UART", title="二维码识读器 UART 协议")
    other = doc("other", "OpticalPad", "Q722", "UART", title="QR Code 扫描板 串口通信协议")
    fingerprint = doc("finger", "OpticalID", "Q723", "UART", title="指纹识别模块 串口控制协议")
    q = "扫码模块能改串口波特率吗？"
    expect([reader, other, fingerprint], q, "reader", "other", clarify=True)
    expect([reader, fingerprint], q, "reader", clarify=True)
    assert resolve([fingerprint], q) is None
    assert resolve([reader], "模块能改串口波特率吗？") is None


def test_series_prompt_is_scoped_by_visible_identity_and_revision():
    a = doc("a", "Unit MeterLAN", "Q771")
    b = doc("b", "Unit Meter485", "Q772")
    other = doc("other", "Unit Thermometer", "Q773")
    q = "只知道 Meter 系列，怎么配置地址？"
    expect([a, b, other], q, "a", "b", clarify=True)
    expect([a], q, "a", clarify=True)
    assert resolve([a, b], "Meter 地址是多少？") is None
    assert resolve([other], q) is None
    assert resolve([a, b], "Meter789 系列，怎么配置地址？") is None
    assert resolve([a, b], "Meter 系列，SPI 地址是多少？") is None
    assert resolve([a, b], "Meter 系列，硬件 V9 地址是多少？") is None


def test_form_factor_comparison_and_printed_reordered_name():
    a = doc("a", "Module13.2 BeamDeck", "Q711")
    b = doc("b", "Hat BeamDeck", "Q712")
    c = doc("c", "Unit BeamDeck", "Q713")
    q = "没确认是 Unit 还是 Module13.2，BeamDeck 怎么回读？"
    t = expect([a, b, c], q, "a", "c", clarify=True)
    assert "Module" not in t.rest and "Unit" not in t.rest
    assert resolve([b], q) is None
    v = doc("v", "Module13.2 Rotor Driver v1.3", "Q714", title="Rotor Module v1.3 I2C 协议")
    expect([v], "Rotor Module v1.3 的使能寄存器", "v")
    assert resolve([v], "Rotor Module v1.2 的使能寄存器") is None
    assert resolve([v], "Rotor Module v1.3 UART 的使能寄存器") is None


def test_alias_collisions_and_explicit_pairs():
    alias = doc("second", "SignalCube", "Q558", aliases=["GlowRig"])
    real = doc("real", "GlowRig", "Q559")
    expect([alias, BASE], "GlowRig 的地址", "a", "second", clarify=True)
    expect([alias, BASE], "GlowRig (Q558) 的地址", "second")
    expect([alias, BASE, real], "GlowRig 的地址", "real")
    assert resolve([alias, BASE, real], "GlowRig Q558 的地址") is None
    # A later request never inherits a canonical name from an earlier view.
    expect([alias], "GlowRig 的地址", "second")


def test_shared_source_pairs_are_indivisible():
    radio = shared("rf", "Radio", ("Unit Radio-P", "K876-P"), ("Unit Radio-Q", "K876-Q"), bus="AT")
    radio["related_products"].append("Unbound Host")
    target = expect([radio], "K876-Q Unit Radio-Q 查询 AT+MODE?", "rf")
    assert target.filters == {"sku": "K876-Q", "product": "Unit Radio-Q"}
    assert "AT+MODE?" in target.rest
    for q in ("Unit Radio-Q K876-P", "Unbound Host", "K876", "K876-E", "K876-P K876-Q"):
        assert resolve([radio], q) is None
    expect([radio], "Unit Radio-P 或 Unit Radio-Q 的指令", "rf", clarify=True)


def test_two_model_question_cannot_silently_pick_the_only_visible_option():
    q = "手里是 Unit BeamDeck 或 Unit 6Valves3-I2C，寄存器是什么？"
    expect([BASE, WIRED], q, "a", "c", clarify=True)
    for row in (BASE, WIRED):
        target = expect([row], q, row["asset_id"], clarify=True)
        assert not target.filters


def test_chip_is_a_complete_title_subject_or_an_explicit_part_of_this_host():
    alt = doc("alt", "Display7", "D775", title="Display7 PH50E7 I2C 控制协议")
    rows = [CHIP, POWER, alt]
    target = expect(rows, "PH50E7上电时IO7和TIM_KEY是0x2C吗？", "chip")
    assert target.filters == {}
    assert all(s in target.rest for s in ("PH50E7", "IO7", "TIM_KEY", "0x2C"))
    assert resolve([alt], "PH50E7上电时IO7的值") is None
    host = expect(rows, "Sky Dock 用的 PH50E7 开启 PWM 后呢？", "chip")
    assert host.filters == {"product": "Sky Dock"} and "PH50E7" in host.rest
    expect(rows, "Display7 上的 PH50E7 I2C 控制协议", "alt")
    expect(rows, "Sky Dock I2C 芯片地址", "chip", "power", clarify=True)
    expect(rows, "Sky Dock Clock9 I2C 芯片地址", "power")
    assert resolve(rows, "Wall Panel R881 的地址") is None


@pytest.mark.parametrize("mistake", ["PH50E7A", "PH50E7-C", "PH50E7.P", "XPH50E7", "PH50E8"])
def test_chip_boundary_is_still_required_when_the_host_is_unambiguous(mistake):
    assert resolve([CHIP], mistake + " I2C 地址") is None
    assert resolve([CHIP], "Sky Dock 用的 " + mistake + " I2C 地址") is None
    assert resolve([CHIP], "Sky Dock " + mistake + " 启动顺序") is None


@pytest.mark.parametrize(
    "q",
    [
        "Unit Other Board PH50E7 的地址",
        "Other Board 用的 PH50E7 I2C",
        "PH50E7 的 v9 协议",
        "PH50E7 (v9) 读寄存器",
        "Sky Dock 用的 PH50E7 的地址",
    ],
)
def test_never_drop_an_unknown_host_or_fall_back_to_another_peripheral(q):
    # Only an unrelated product shares the exact chip title in this view.
    other = shared("unrelated", "PH50E7", ("Unit Zeta", "R567"))
    assert resolve([other, POWER], q) is None


def test_bus_specificity_is_applied_to_the_whole_authorized_candidate_set():
    uart = doc("uart", "FlowBoard", "K915", "UART")
    i2c = doc("wire", "FlowBoard", "K915", "I2C")
    rows = [uart, i2c]
    for q in ("K915 速度", "FlowBoard 选 I2C 还是串口", "K915 UART/I2C 协议"):
        expect(rows, q, "uart", "wire", clarify=True)
    expect(rows, "K915 串口状态命令", "uart")
    expect(rows, "K915 IIC 读寄存器", "wire")
    assert "UART0" in expect(rows, "K915 的 UART0 帧格式", "uart").rest
    cmd = expect(rows, "K915 UART Set I2C Address", "uart")
    assert cmd.rest == "Set I2C Address"
    assert resolve([i2c], "K915 UART 版本") is None


def test_at_commands_do_not_identify_a_transport_or_hide_a_condition():
    uart = doc("u", "Range Finder", "K980", "UART")
    radio = doc("r", "Range Relay", "K981", "AT")
    q = "K980 当基站用 AT+INTERVAL=1，DMA2 是哪个端口？"
    assert "AT+INTERVAL=1" in expect([uart, radio], q, "u").rest
    q = "K981 暂时没连串口，能确认 AT+BAND 的值吗？"
    assert "没连串口" in expect([radio], q, "r").rest
    assert resolve([radio], "K981 的 UART 协议") is None


def test_typed_versions_do_not_consume_firmware_or_register_conditions():
    v1 = doc("old", "RampMotor", "Q718", hardware_version="v1.0", version="3")
    v2 = doc("new", "RampMotor", "Q718", hardware_version="v2.0", version="5")
    rows = [v1, v2]
    expect(rows, "RampMotor I2C 控制协议", "old", "new", clarify=True)
    old = expect(rows, "RampMotor 硬件版本 1.0 的地址", "old")
    assert "hardware_version" in old.filters
    expect(rows, "Q718 文档 v5 的指令", "new")
    for q in ("Q718 v9.0", "Q718 的硬件 v1.1", "Q718 硬件 1.0 文档 v5", "Q718 文档 v9"):
        assert resolve(rows, q) is None
    for body in ("用 1.0.4 固件，AT+JOIN?", "还在用 V1 固件时", "固件版本 v3", "旧版固件 TIM_KEY"):
        target = expect([v2], "Q718 " + body, "new")
        assert "hardware_version" not in target.filters and "version" not in target.filters
        assert body.replace("，", ",") in target.rest


@pytest.mark.parametrize(
    "body",
    [
        "I2C_ADDR 的地址",
        "P6_CFG 地址",
        "AT+MODE2 的地址",
        "0x35 的 WS2812 数据",
        "读取寄存器 Q999 的值",
        "读取寄存器 Q557 的值",
        "3.3 V 供电时的 ADC0 值",
    ],
)
def test_numbered_body_fields_and_parameters_are_never_model_or_bus_selectors(body):
    assert expect([BASE, LINK], "Q456 " + body, "a").rest == body


@pytest.mark.parametrize(
    "q",
    [
        "Q456 的 v9 协议",
        "Q456 (v9.1) 的指令",
        "Q456 v5.0a",
        "v9 的 Q456",
        "Q456 硬件版本为 v7",
        "Q456 版本 8",
        "Q456 Rev. 8",
        "Q456 Plus2",
        "Q456 I3C 协议",
        "Q456 RS232 通信",
        "Unit BeamDeck X812",
        "Unit BeamDeck Q456-A2",
    ],
)
def test_no_unconsumed_device_qualifier(q):
    assert resolve([BASE], q) is None


def test_version_choices_use_all_and_only_matching_document_bindings():
    one = doc("a", "DriftMeter", "R552", hardware_version="1.0")
    two = doc("b", "DriftMeter", "R552", hardware_version="2.0")
    three = doc("c", "DriftMeter", "R552", hardware_version="3.0")
    for q in ("R552 硬件 v1.0 或 v2.0", "R552 v1.0 还是 v2.0"):
        expect([one, two, three], q, "a", "b", clarify=True)
        expect([one], q, "a", clarify=True)
        assert resolve([three], q) is None


def test_authoritative_filename_and_title_have_to_agree():
    plain = {**BASE, "title": "BeamDeck 控制协议"}
    expect([plain], "Q456 IIC 协议", "a")
    mismatch = {**plain, "title": "BeamDeck UART 控制协议"}
    assert resolve([mismatch], "Q456 I2C 协议") is None
    assert resolve([mismatch], "Q456 UART 协议") is None


def test_declared_filenames_and_title_revisions_are_exact():
    board = doc(
        "ok", "Epoch Station", "X931", title="Epoch Station 串口协议（文档 V1.2）", filename="UART.md"
    )
    target = expect([board], "X931 文档版本 1.2 串口协议", "ok")
    assert "version" not in target.filters
    assert resolve([board], "X931 文档版本 1.1 串口协议") is None
