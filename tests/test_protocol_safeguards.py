"""Context probes on local synthetic data via the unified HTTP search endpoint."""

import pytest

from kb.db import transaction
from kb.worker import run
from tests.test_protocol_context import put, searcher
from tests.test_protocol_readback import ACCESS, INTERVALS, SETUP, TIMING


@pytest.fixture
def lookup(store, client, key):
    ask = searcher(store, client, key)

    def request(documents, q, *, limit=4):
        with store.connect() as db, transaction(db):
            for index, (title, text, meta) in enumerate(documents):
                put(db, store, f"U{901 + index}", title, f"# {title}\n\n{text}", **meta)
        assert run(store, once=True) == {"ready": len(documents)}
        return ask(q, limit=limit)

    return request


@pytest.fixture
def check(lookup):
    def request(text, q, bus="I2C"):
        return lookup([(f"FastMeter {bus} 控制协议", text, {})], "U901 " + q)

    return request


@pytest.mark.parametrize("prefix", ["不是", "不再是", "并非"])
def test_address_explicitly_not_reserved(check, prefix):
    reply = check(f"0xE0 {prefix}保留地址，可以读写。", "0xE0 寄存器可以读写吗？")
    assert reply["outcome"] == "found"
    assert reply.get("protocol_review") != "reserved_address"


@pytest.mark.parametrize("version, held", [(1, True), (2, False)])
def test_reserved_slot_depends_on_firmware(check, version, held):
    reply = check(
        "V1 固件中地址 0xE2 为保留地址。\n\nV2 固件中地址 0xE2 支持读写。",
        f"V{version} 固件 0xE2 寄存器能读写吗？",
    )
    assert (reply.get("protocol_review") == "reserved_address") == held
    assert f"V{version}" in reply["results"][0]["snippet"]


RETURN = """地址 0xE3 ~ 0xEF 为保留区。

| 返回值 | 标志 |
| --- | --- |
| 0xE5 | 蓝键按下 |

从 0x60 进行电量采样，读回值是剩余容量。
"""


@pytest.mark.parametrize("verb", ["收到", "返回", "读到的值是", "读到值"])
def test_observed_code_is_a_value_not_a_register(check, verb):
    reply = check(RETURN, f"{verb} 0xE5，哪个按键按下了？")
    assert reply["outcome"] == "found"
    assert "蓝键按下" in reply["results"][0]["snippet"]


@pytest.mark.parametrize("verb", ["读到", "读到的值是", "读到值", "返回"])
def test_observed_byte_has_explicit_selector(check, verb):
    reply = check(RETURN, f"从 0x60 {verb} 0xE5，电量怎么换算？")
    assert reply["outcome"] == "found"
    assert "0x60" in reply["results"][0]["snippet"]
    assert all("蓝键" not in r["snippet"] for r in reply["results"])


def test_payload_before_destination(check):
    reply = check(
        "0xE3 ~ 0xEF 为保留地址。\n\n0x60 接收帧数据，写入 0xE5 后自动发送。",
        "写入 0xE5 到寄存器 0x60 后会自动发送帧吗？",
    )
    assert reply.get("protocol_review") != "reserved_address"


@pytest.mark.parametrize("button", ["BTN-B", "BTN B", "B 键"])
def test_distinct_button_polarity(check, button):
    reply = check(
        "BTN-A 的按键极性要先读取确认。\n\nBTN-B 的按键极性固定，1 表示按下，0 表示松开。",
        f"{button} 读到 1 是按下吗？",
    )
    assert reply["outcome"] == "found"
    assert "BTN-B" in reply["results"][0]["snippet"]


@pytest.mark.parametrize("address, uncertain", [("0x20", True), ("0x22", False)])
def test_inline_readback_note_stays_in_its_own_sentence(check, address, uncertain):
    reply = check(
        "0x20 的读回值不代表成功。0x22 可验证写入操作，收到 7 表示成功。",
        f"给 {address} 写入后收到 7 是成功了吗？",
    )
    assert (reply.get("protocol_review") == "readback") == uncertain


@pytest.mark.parametrize("left,right", [("左键", "右键"), ("通道1", "通道2")])
def test_interval_is_per_device_or_channel(check, left, right):
    text = INTERVALS.split("\n", 1)[1].replace("### 3.1", f"## {left}\n\n### 3.1")
    text = text.replace("### 3.2", f"## {right}\n\n### 3.2")
    assert check(text, left + " 的 " + TIMING, "UART")["outcome"] != "conflict"


@pytest.mark.parametrize("left,right", [("主设备", "从设备"), ("通道1", "通道2")])
def test_register_access_is_per_device_or_channel(check, left, right):
    text = SETUP.split("\n", 1)[1].split("## 数据输入")[0]
    text = text.replace("## 寄存器总览", f"## {left}\n\n### 寄存器总览")
    text = text.replace("## 使能", f"## {right}\n\n### 使能")
    assert check(text, left + " 的 " + ACCESS)["outcome"] != "conflict"


EVIDENCE = "0x40 设置采样间隔，按下后写入 0x40 会保存设置。"
QUESTION = "，0x40 的设置写入后能保存吗？"


@pytest.mark.parametrize("suffix", ["系列", "不知道版本"])
def test_uncertain_base_name_needs_its_variants(lookup, suffix):
    reply = lookup(
        [(f"Unit SpinMeter{variant} I2C 控制协议", EVIDENCE, {}) for variant in ("", " v2", " Pro")],
        "Unit SpinMeter " + suffix + QUESTION,
    )
    assert reply["outcome"] == "ambiguous"
    assert {r["sku"] for r in reply["results"]} == {"U901", "U902", "U903"}


@pytest.mark.parametrize(
    "suffix,expected",
    [
        ("硬件 2.0", {"U902"}),
        ("硬件版本 v2.0", {"U902"}),
        ("硬件 v1.0 还是 v2.0", {"U901", "U902"}),
    ],
)
def test_explicit_metadata_revision_need_not_appear_in_prose(lookup, suffix, expected):
    reply = lookup(
        [
            ("Unit RotaryThing I2C 控制协议", EVIDENCE, {"hardware_version": version})
            for version in ("V1.0", "V2.0")
        ],
        "Unit RotaryThing " + suffix + QUESTION,
    )
    assert reply["outcome"] == ("ambiguous" if len(expected) == 2 else "found")
    assert {r["sku"] for r in reply["results"]} == expected
