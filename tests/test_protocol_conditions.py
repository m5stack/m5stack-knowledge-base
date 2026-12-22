"""Explicit firmware, address and observed value must be bound to the same statement."""

import pytest

from kb.db import transaction
from kb.worker import run
from tests.test_protocol_context import put, searcher


@pytest.fixture
def source(store, client, key):
    ask = searcher(store, client, key)

    def check(text, question):
        title = "DriveMeter I2C 控制协议"
        with store.connect() as db, transaction(db):
            put(db, store, "U951", title, f"# {title}\n\n{text}")
        assert run(store, once=True) == {"ready": 1}
        return ask("U951 " + question, limit=1)

    return check


FIRMWARE = """工作点为 1.7 V。

V1 固件不支持背光设置。

V1 固件支持改变中断极性。

V2 固件触发后写入 0x55 立即启动。

V3 固件触发后写入 0x55 不启动，等待 10 秒。
"""


@pytest.mark.parametrize("release", ["V2 固件", "V3 固件", "固件 V3"])
def test_version_mapped_to_the_right_operation(source, release):
    packet = source(FIRMWARE, f"使用 {release} 触发后写入 0x55，会立即启动吗？")
    version = "V3" if "V3" in release else "V2"
    assert packet["outcome"] == "found"
    assert version in packet["results"][0]["snippet"]


@pytest.mark.parametrize("release", ["V1 固件", "1.7 固件", "固件版本 1.7"])
def test_unrelated_revision_or_voltage_cannot_prove_compatibility(source, release):
    packet = source(FIRMWARE, f"使用 {release}，写入 0x55 后能否立即启动？")
    assert packet["outcome"] != "found"


def test_unsupported_feature_is_not_a_blanket_version_exclusion(source):
    packet = source(FIRMWARE, "使用 V1 固件可以设置中断极性吗？")
    assert packet["outcome"] == "found"
    assert "中断极性" in packet["results"][0]["snippet"]


@pytest.mark.parametrize("name,requires_readback", [("LAMP_LEVEL", False), ("LAMP_READY", True)])
def test_distinct_flag_on_same_physical_line(source, name, requires_readback):
    packet = source(
        "LAMP_READY 只表示完成过初始化，不表示当前亮度仍为初始值。LAMP_LEVEL 表示当前亮度。",
        f"怎么从 {name} 读到当前亮度？",
    )
    assert (packet.get("protocol_review") == "readback") == requires_readback


@pytest.mark.parametrize(
    "q",
    [
        "我从 0x84 读到 0xA5，这样成功了吗？",
        "我读到 0xA5，是从 0x84 返回的，成功了吗？",
        "我读到 0xA5，是来自 0x84 这个寄存器，成功了吗？",
    ],
)
def test_payload_precedes_register_name_in_question(source, q):
    packet = source("0xA5 为保留地址。\n\n0x84 为帧标记，读回 0xA5 表示成功。", q)
    assert packet["outcome"] == "found"
    assert "0x84" in packet["results"][0]["snippet"]


@pytest.mark.parametrize("address, reserved", [("0x19", False), ("0x1A", True)])
def test_mode_number_is_not_a_reserved_address(source, address, reserved):
    packet = source("0x19 模式下寄存器地址 0x1A-0x1C 是保留区。", f"{address} 这个寄存器可以读写吗？")
    assert (packet.get("protocol_review") == "reserved_address") == reserved


def test_undefined_address_error_is_a_value(source):
    packet = source(
        "0x40 切换通道。\n\n上电标志位的数值为 0x00~0x40，0x40 表示未定义地址错误。",
        "0x40 这个寄存器可以切换通道吗？",
    )
    assert packet.get("protocol_review") != "reserved_address"
    assert "切换通道" in packet["results"][0]["snippet"]
