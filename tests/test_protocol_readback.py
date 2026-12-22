"""Synthetic protocol readbacks, independently scoped command pairs and input bytes."""

import pytest

from kb.client import query
from kb.db import transaction
from kb.worker import run
from tests.test_protocol_context import PROTOCOLS, put, searcher

SETUP = """# DeltaSwitch I2C 控制协议

## 寄存器总览

| 地址 | 名称 | 长度 | 权限 |
| --- | --- | --- | --- |
| 0x12 | Enable | 1 | W |

## 使能

0x12 建议按读-改-写操作：先读取 0x12，再置位标志。

## 数据输入

0x14 为按键状态，按键极性建议上电后先读取确认。

0x17 发起采样会自动归零，读回值不作为成功标志。

0x18 采样结果，读取后清零。

0xD1–0xEF 为未定义地址，请勿访问。

### 2.1 示例

| 返回值 | 状态 |
| --- | --- |
| 0xE0 | 启动键按下 |

## 固件说明

| 属性 | 数据 |
| --- | --- |
| 固件版本 | —（0xFD 可读） |

V5 固件版本（0xFD 返回 5），新固件支持设置传感方向，默认正向。

CHARGE_ON 只表示完成过初始化，不表示此后没有修改充电参数。

控制器的 I2C 寄存器不提供倍频设置，须用跳线。
"""

INTERVALS = """# ToggleDevice UART 控制协议

## 操作间隔

### 3.1 设置触发间隔 - Cmd 0x92

#### 说明

1. Trigger: 触发时间间隔（S+1）
0～5（150ms～900ms）
2. Wait: 等待时长
0～9（10ms～100ms）

### 3.2 获取触发间隔 - Cmd 0x93

#### 说明

1. Trigger 触发时间间隔
0～5（150ms～750ms）
2. Wait 等待时长
0～9（10ms～100ms）
"""


@pytest.fixture
def probe(store, client, key):
    ask = searcher(store, client, key)

    def put_and_ask(doc, q, limit=5, *, cli=False):
        with store.connect() as db, transaction(db):
            put(db, store, "U979", doc.splitlines()[0][2:], doc)
        assert run(store, once=True) == {"ready": 1}
        prompt = "U979 " + q
        if cli:
            client.headers.update(key(scopes=["search"], search_collections=[PROTOCOLS]))
            return query.content(client, query.parse([prompt, "--mcp", "--limit", str(limit)]))
        return ask(prompt, limit=limit)

    return put_and_ask


ACCESS = "0x12 可以先读再改吗？使能说明和权限表是否一致？"
TIMING = "Trigger 的触发间隔设置和读回一致吗？"


@pytest.mark.parametrize("limit", [1, 2, 5])
@pytest.mark.parametrize("cli", [True, False])
@pytest.mark.parametrize(
    "doc,q,reason,loc",
    [
        (SETUP, ACCESS, "access_sequence", (7, 11)),
        (INTERVALS, TIMING, "parameter_interval", (9, 18)),
    ],
)
def test_inconsistent_quoted_evidence_is_prioritized(probe, doc, q, reason, loc, limit, cli):
    result = probe(doc, q, limit, cli=cli)
    assert result["outcome"] == "conflict"
    assert result["protocol_review"] == reason
    positions = [r["citation"]["line_start"] for r in result["results"]]
    assert tuple(positions[:2]) == loc[:limit]
    assert all(r["review_required"] and not r.get("table_cell") for r in result["results"])


@pytest.mark.parametrize(
    "old,new",
    [
        ("| 权限 |", "| 默认 |"),
        ("| 地址 |", "| 数据 |"),
        ("| W |", "| R/W |"),
        ("| W |", "| W | W |"),
        ("| 0x12 |", "| 0x13 |"),
        ("建议按", "不建议按"),
        ("建议按", "旧版固件建议按"),
        ("先读取 0x12", "先读取 0x13"),
        ("## 使能", "## 使能示例"),
    ],
)
def test_other_access_claims_do_not_imply_a_dispute(probe, old, new):
    assert probe(SETUP.replace(old, new), ACCESS)["outcome"] != "conflict"


@pytest.mark.parametrize(
    "old,new",
    [
        ("750ms", "900ms"),
        ("750ms", "750s"),
        ("0～5（150ms～750ms", "0～4（150ms～750ms"),
        ("获取触发间隔", "获取计数间隔"),
        ("Trigger 触发时间", "Trigger 缓冲时间"),
        ("获取触发间隔", "设置触发间隔"),
        ("获取触发间隔", "旧版固件获取触发间隔"),
        ("Trigger 触发时间", "Pulse 触发时间"),
    ],
)
def test_parameter_comparison_needs_same_key_domain_unit_and_operation(probe, old, new):
    assert probe(INTERVALS.replace(old, new), TIMING)["outcome"] != "conflict"


def test_do_not_project_another_parameters_limit(probe):
    assert probe(INTERVALS, TIMING.replace("Trigger", "Wait"))["outcome"] != "conflict"


@pytest.mark.parametrize(
    "q,expected,marker",
    [
        ("固件版本有固定值吗，没接设备怎么读到？", "readback", "0xFD"),
        ("0x14 读到 1 就是按下吗？", "readback", "极性"),
        ("0x17 读到 0 是没写进去吗？", "readback", "不作为"),
        ("能从 CHARGE_ON 反推当前配置的占空比吗？", "readback", "初始化"),
        ("我想改倍频设置，寄存器怎么写？", "device_behavior", "不提供"),
    ],
)
def test_device_claims_require_explicit_support(probe, q, expected, marker):
    result = probe(SETUP, q)
    assert result["outcome"] == "insufficient_evidence"
    assert result["protocol_review"] == expected
    assert marker in result["results"][0]["snippet"]


def test_a_return_example_is_not_a_reserved_register(probe):
    result = probe(SETUP, "只读到 0xE0，哪个按键按下了？")
    assert result["outcome"] == "found"
    row = result["results"][0]
    assert "启动键按下" in row["snippet"] and row["review_required"]


def test_a_return_example_cannot_define_a_register(probe):
    result = probe(SETUP, "0xE0 寄存器上电以后能读写吗？")
    assert result["outcome"] == "insufficient_evidence"
    assert result["protocol_review"] == "reserved_address"
    assert not any("启动键按下" in r["snippet"] for r in result["results"])


@pytest.mark.parametrize(
    "q",
    [
        "从 0x18 读到 0xE0，这是哪个采样结果？",
        "从 0x18 连读两个字节 A4 6F，返回的采样结果怎么换算？",
    ],
)
def test_captured_bytes_do_not_select_unrelated_address(probe, q):
    result = probe(SETUP, q)
    assert result["outcome"] == "found"
    assert "采样结果" in result["results"][0]["snippet"]


@pytest.mark.parametrize("version,allowed", [(5, True), (4, False), (50, False)])
def test_quoted_version_value_must_agree(probe, version, allowed):
    result = probe(SETUP, f"0xFD 读到 {version}，这版固件设置的传感方向默认值是多少？")
    if allowed:
        assert result["protocol_review"] == "context"
        assert len(result["results"]) == 1 and "正向" in result["results"][0]["snippet"]
    else:
        assert not result["results"]


@pytest.mark.parametrize("sample", ["4", "0x04", "5", "0x05"])
@pytest.mark.parametrize("verb", ["读到", "读回", "返回"])
@pytest.mark.parametrize("suffix", ["默认是多少", "默认方向是什么", "默认设置是多少"])
def test_firmware_context_never_supplies_the_next_revision(probe, sample, verb, suffix):
    packet = probe(SETUP, f"0xFD {verb} {sample}，这版固件设置的传感方向{suffix}？", limit=1)
    if sample in {"5", "0x05"}:
        assert "默认正向" in packet["results"][0]["snippet"]
    else:
        assert packet["outcome"] != "found"
