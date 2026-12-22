"""Contextual protocol lookups must not infer the state of a different register, command or edition."""

import pytest

from kb.client import query
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from tests.test_protocol_search import PROTOCOLS

COLLISION = """# FlareBoard I2C 控制协议

## 窗口模式

0x50~0x5F 按 R/G/B 顺序存储，窗口模式只读。

## 连续模式

0x50~0x5F 按 G/R/B 顺序存储，连续模式支持多路自动刷新。

## 电量读取

0x22 的状态字节高四位 Reserved，低四位为剩余容量百分比编码，读取无需校验。

0x25 为保留地址，0x24 为电量低字节，复位后读取有效。

## 升级说明

V1.0 固件写入 0x30 后必须重启。

V1.9 固件不支持 0x31，采用 0x30 重启，无需修改 0x31。

## 外部状态

只在接入外部传感器时生效，以实际固件时序为准。

## 灯珠选择

选择单个灯珠模式后，读取 0x60，响应为 5 字节。

## 低电压限制

请勿将开机时读到的地址与掉电保存地址混淆。
"""
EXAMPLE = """# FlareLight UART 控制协议

## 设备指令

### Cmd 0x31 读取序列号

#### 错误示例

返回参数：Code

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x31 | Error | CRC | 55 AA

#### 正确写法

返回参数：Code

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x31 | Code | CRC | 55 AA

### Cmd 0x53 读取固件

#### 应答数据

返回参数：Revision

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x53 | Revision | CRC | 55 AA

### Cmd 0x58 查询固件

#### 错误帧

```
返回参数：Version

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x58 | Noise | CRC | 55 AA
```

#### 正确应答

该命令无数据字段。
"""
CHAIN = """# Chain Roller UART 控制协议

## 下发指令

### Cmd 0x71 配置摇杆
返回参数：编码器。

### Cmd 0x88 读开关
返回参数：开关闭合状态。

## 触摸模式

触摸阈值可以在 1 到 20 之间配置，出厂默认值 2。
"""
MODEM = """# LinkStation AT 控制协议

| 指令 | 说明 | 结果 |
| --- | --- | --- |
| AT+MODE= | 切换工作模式 | OK |
| AT+TIME= | 设置休眠时间 | 秒 |
| AT+RESET? | 清除巡检间隔并重启 | OK |
| AT+PWM? | 检查风扇最大功率 | OFF |
"""


def put(db, store, sku, title, text, expected=0, **extras):
    path = f"static/zh_CN/protocol/{sku}/{title.split()[-2]}.md"
    return publish(
        db,
        PROTOCOLS,
        sku + "-" + title.split()[-2],
        {
            "path": path,
            "role": "protocol",
            "title": title,
            "source": "product-media",
            "source_rev": "abcdef0123456789" * 2 + "dddddddd",
            "sku": sku,
            "product": " ".join(title.split()[:-2]),
            **extras,
        },
        stage(store, path, text.encode()),
        expected=expected,
    )


def searcher(store, client, key):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?,'sync',1)", (PROTOCOLS,))
        for code, text in (("U982", COLLISION), ("U983", EXAMPLE), ("U984", CHAIN), ("U985", MODEM)):
            put(db, store, code, text.splitlines()[0][2:], text, hardware_version="V1.0")
    assert run(store, once=True) == {"ready": 4}
    auth = key(scopes=["search"], search_collections=[PROTOCOLS])

    def go(q, *, headers=None, **kw):
        body = {"q": q, "retrieval": "local", "limit": 4, **kw}
        r = client.post("/api/v1/search", headers=headers or auth, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    return go


TEXTS = {
    "U961": """# BlueSquare I2C 控制协议

## 帧结构

字节 0 为寄存器地址。
字节 1 的范围为 0x00-0xFF，表示左右两个开关的组合值。

## 保存

0x21 控制开关，写入 0x00 清空刀闸状态，写 0x01 后灯光模式掉电保存。
""",
    "U962": """# RedSquare I2C 控制协议

## 保存

地址 0x21 只控制开关，写入 0x01 后灯光模式掉电保存。

## 通信

仅 I2C 模式可用。切勿插到串口设备的 RX/TX 上。
""",
    "U963": """# WideBand UART 控制协议

## Cmd 0x39 读取手势

### 应答

返回参数：Gesture

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x39 | Battery | CRC | 55 AA
""",
    "U964": """# PulseSlider UART 控制协议

## 读取

### Cmd 0x39 读取手势

#### 应答

返回参数：Gesture

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x39 | Battery | CRC | 55 AA
""",
    "U965": """# PulseMatrix UART 控制协议

## 兼容设备

### 读取

#### Cmd 0x39 读取手势

##### 应答

返回参数：Gesture

Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x39 | Battery | CRC | 55 AA
""",
    "U966": """# SoftLight UART 控制协议

## 端口

UART0 只传输触摸数据。

UART1 响应查询模式，波特率为 57600。

## 总线

内置 I2C 从机接受来自 UART0 的命令。一次返回 2 个字节。
""",
    "U967": """# GraySquare UART 控制协议

## 保存

V1 固件升级功能的命令码是 0x50。仅 V1 固件不支持 0x52。

## 引脚

应用固件写入 0x50，随后请轮询状态字节。

## 性能

DMA 模式下默认最大吞吐速率达到 1500 B/s。
""",
    "U968": """# GreenSquare UART 控制协议

## 设备限制

V1 固件升级功能的命令码是 0x50。
仅 V1 固件不支持 0x52。

## 使能

V3 固件完成唤醒后，清除休眠标志。
""",
    "U969": """# WaveGrid UART 控制协议

## 主动上报

主动上报的间隔固定为 100 毫秒。

被动上报的轮询时序以实际固件为准。

## 频率

老款固件只允许每秒 100 次采样。

新款固件允许每秒 400 次采样。
""",
    "U970": """# WaveDot UART 控制协议

## 从站注册

寄存器 0x35 调制间隔实际以查询返回为准。

寄存器 0x36 唤醒码开启后释放。

## 上电

唤醒条件是自动接受中断。

## 转存编码

0x20~0x2F 颜色按 B/R/G 存储，掉电前保存。

0x30~0x3F 颜色按 B/G/R 存储。

## 旧版用法

0x20~0x2F 顺序原为 B/G/R，已废止。
""",
}


def test_protocol_read_separation(store, client, key):
    ask = searcher(store, client, key)
    q = "U983 使用 Cmd 0x53 应答数据返回哪个参数？"
    all_access = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[PROTOCOLS],
        text_collections=[PROTOCOLS],
        files_collections=[PROTOCOLS],
    )
    search_only = key(scopes=["search"], search_collections=[PROTOCOLS])
    mixed = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[PROTOCOLS],
        text_collections=["products-docs"],
        files_collections=["products-docs"],
    )
    no_protocol = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=["products-docs"],
        text_collections=["products-docs"],
        files_collections=["products-docs"],
    )
    for _ in range(3):
        full = ask(q, headers=all_access, context_chars=120, limit=1)
        assert full["protocol_review"] == "context"
        first = full["results"][0]
        c = first["citation"]
        assert first["context"]["citation"]["asset_id"] == c["asset_id"] and c["links"]
        a = ask(q, headers=search_only)
        b = ask(q, headers=mixed, context_chars=120)
        for bundle in a, b:
            assert all(
                "context" not in row and "links" not in row["citation"] for row in bundle["results"]
            )
            assert bundle["results"][0]["citation"]["asset_id"] == c["asset_id"]
        d = ask(q, headers=no_protocol)
        assert not d["results"] and "protocol_review" not in d
        assert (
            client.post(
                "/api/v1/search", json={"q": q, "collections": [PROTOCOLS]}, headers=no_protocol
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/search", json={"q": q, "context_chars": 100}, headers=search_only
            ).status_code
            == 403
        )
        pin = {k: c[k] for k in ("doc_id", "asset_id", "revision")}
        for restricted in search_only, mixed, no_protocol:
            assert client.post(
                "/api/v1/search", json={"read": pin}, headers=restricted
            ).status_code == (403 if restricted is search_only else 404)
            assert client.get("/api/v1/files/" + c["asset_id"], headers=restricted).status_code == (
                403 if restricted is search_only else 404
            )
            assert (
                client.post(
                    "/api/v1/search",
                    json={"q": q, "mode": "files", "collections": [PROTOCOLS]},
                    headers=restricted,
                ).status_code
                == 403
            )
        assert (
            ask(q, headers=all_access, mode="files", collections=[PROTOCOLS])["retrieval"]["reason"]
            == "files"
        )
        assert "protocol_review" not in ask(q, headers=all_access, mode="facts")
        assert "protocol_review" not in ask(q, headers=all_access, include_history=True)
        for k, v in [
            ("sku", "U982"),
            ("product", "FlareBoard"),
            ("hardware_version", "V2"),
            ("asset_id", "z"),
        ]:
            assert not ask(q, headers=all_access, filters={k: v})["results"]
        b = client.post(
            "/mcp",
            headers=search_only,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search", "arguments": {"q": q, "retrieval": "local", "limit": 4}},
            },
        ).json()
        assert b["result"]["structuredContent"] == a


def test_revision_change_no_reuse(store, client, key):
    ask = searcher(store, client, key)
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=0 WHERE id=?", (PROTOCOLS,))
    q = "U983 使用 Cmd 0x53 应答数据返回哪个参数？"
    original = ask(q)
    first = original["results"][0]
    assert "path" not in first["citation"]
    assert first["citation"]["revision"] == 1
    asset = first["citation"]["asset_id"]
    second = EXAMPLE.replace("Revision", "Signature")
    with store.connect() as db, transaction(db):
        after = put(
            db, store, "U983", second.splitlines()[0][2:], second, expected=1, hardware_version="V1.0"
        )
    assert not ask(q)["results"]
    assert run(store, once=True) == {"ready": 1}
    full = ask(q)
    assert full["results"]
    for r in full["results"]:
        c = r["citation"]
        assert c["asset_id"] == after["asset_id"] and c["revision"] == 2
        assert "Revision" not in r["snippet"] and "path" not in c
    assert "Signature" in full["results"][0]["snippet"]
    assert not ask(q, filters={"asset_id": asset})["results"]
    assert "protocol_review" not in ask(q, include_history=True)
    assert ask(q, filters={"asset_id": after["asset_id"]})["results"]


@pytest.fixture
def ask(store, client, key):
    query = searcher(store, client, key)
    with store.connect() as db, transaction(db):
        for sku, text in TEXTS.items():
            put(db, store, sku, text.splitlines()[0][2:], text, hardware_version="V1.0")
    assert run(store, once=True) == {"ready": len(TEXTS)}
    return query


@pytest.mark.parametrize(
    "question,first",
    [
        ("U982 进入窗口模式后，0x50 至 0x5F 的颜色顺序是什么？", 5),
        ("U982 进入连续模式后，0x50~0x5F 的颜色顺序是什么？", 9),
        ("U982 的 0x22 状态字节低四位如何读取？", 13),
        ("U982 的 0x24 为电量低字节吗，重启后能读吗？", 15),
        ("U982 在 V1.0 固件上写入 0x30 后是否必须重启？", 19),
        ("U982 单个灯珠模式下 0x60 返回的字节数固定吗？", 29),
        ("U983 使用 Cmd 0x53 应答数据返回哪个参数？", 27),
        ("U984 的 Cmd 0x71 会返回编码器吗？", 5),
        ("U985 AT+MODE 要怎样切换工作模式？", 5),
        ("U962 的寄存器 0x21 写入 0x01 后会掉电保存吗？", 5),
        ("U968 的 V3 固件完成唤醒后如何清除休眠标志？", 10),
        ("U969 的主动上报间隔固定为多少毫秒？", 5),
        ("U970 新版的 0x20~0x2F 颜色顺序是什么？", 15),
        ("U970 的 0x30~0x3F 颜色顺序是什么？", 17),
    ],
)
def test_direct_evidence_is_still_usable(ask, question, first):
    packet = ask(question)
    assert packet["outcome"] == "found"
    assert packet["results"][0]["citation"]["line_start"] == first


@pytest.mark.parametrize(
    "question",
    [
        "U982 在 V1.3 固件上写入 0x30 后是否必须重启？",
        "U982 固件 1.7 怎么读状态字节？",
        "U982 查询当前的水泵状态字节该用几位？",
        "U982 鸣笛后水泵如何读取？",
        "U982 鸣笛后水泵如何读取中断数据？",
        "U984 通过 Cmd 0x71 如何读取陀螺仪的旋转速度？",
        "U961 的寄存器地址 0xB3 可以配置为写入后自动保存吗？",
        "U961 的 0xB3 寄存器什么条件下掉电保存？",
        "U961 的 0xB3 控制开关写入后能否掉电保存？",
        "U962 的 0xB3 控制开关写入后能否掉电保存？",
        "U968 的 V2 固件完成唤醒后如何清除休眠标志？",
    ],
)
def test_absent_conditions_do_not_become_confirmed(ask, question):
    assert ask(question)["outcome"] not in {"found", "conflict"}


@pytest.mark.parametrize(
    "question",
    [
        "U983 使用 Cmd 0x31 应答数据返回哪个参数？",
        "U983 使用 Cmd 0x58 应答数据返回哪个参数？",
        "U967 的 V1 固件升级命令 0x50 会返回多少字节？",
        "U982 在 V1.9 固件上写入 0x30 后是否必须重启？",
    ],
)
def test_scope_guard_never_uses_fenced_or_irrelevant_clause(ask, question):
    packet = ask(question)
    assert packet["outcome"] != "conflict"
    assert packet.get("protocol_review") not in {"firmware_scope", "response_field"}
    if packet["outcome"] == "found" and question.startswith("U983 "):
        assert packet["results"][0]["citation"]["line_start"] not in {9, 11, 35, 37}


@pytest.mark.parametrize(
    "question,required",
    [
        ("U966 的 UART0 查询模式的波特率能否设置？", "UART0"),
        ("U966 的 UART1 是否支持传输触摸数据？", "UART1"),
        ("U970 的 0x36 返回字段顺序是什么？", "0x36"),
        ("U984 通过 Cmd 0x71 修改触摸阈值后如何判断开关闭合状态？", "0x71"),
        ("U985 发送 AT+MODE 后可以清除巡检间隔并重启吗？", "AT+MODE"),
        ("U985 发送 AT+MODE 可以设置休眠时间吗？", "AT+MODE"),
        ("U985 AT+MODE 风扇最大功率如何查询？", "AT+MODE"),
    ],
)
def test_explicit_channel_or_command_keeps_first_evidence(ask, question, required):
    packet = ask(question, limit=1)
    assert packet["outcome"] != "found" or required in packet["results"][0]["snippet"]


@pytest.mark.parametrize(
    "question",
    [
        "U963 的 Cmd 0x39 应答数据会返回哪个字段？",
        "U964 的 Cmd 0x39 应答数据会返回哪个字段？",
        "U965 的 Cmd 0x39 应答数据会返回哪个字段？",
    ],
)
@pytest.mark.parametrize("limit", [1, 4])
def test_conflicting_response_at_any_heading_depth(ask, question, limit):
    packet = ask(question, limit=limit)
    assert packet["outcome"] == "conflict"
    if limit > 1:
        assert all(
            any(name in row["snippet"] for row in packet["results"]) for name in ("Gesture", "Battery")
        )


@pytest.mark.parametrize(
    "question,first",
    [
        ("U982 的 0x25 为保留地址吗，重启后能读吗？", 15),
        ("U967 的 V1 固件升级命令 0x52 会返回多少字节？", 5),
        ("U969 的被动上报间隔固定为多少毫秒？", 7),
    ],
)
def test_restrictions_still_enforced(ask, question, first):
    packet = ask(question)
    assert packet["outcome"] == "insufficient_evidence"
    assert packet["results"][0]["citation"]["line_start"] == first


@pytest.mark.parametrize("use_mcp", [True, False])
def test_client_retains_review_and_original_locations(ask, client, key, use_mcp):
    client.headers.update(key(scopes=["search"], search_collections=[PROTOCOLS]))
    for prompt, expected, review in (
        ("U963 的 Cmd 0x39 应答数据会返回哪个字段？", "conflict", "response_field"),
        ("U982 的 0x25 为保留地址吗，重启后能读吗？", "insufficient_evidence", "reserved_address"),
        ("U968 的 V3 固件完成唤醒后如何清除休眠标志？", "found", "context"),
    ):
        args = query.parse([prompt, "--limit", "2"] + (["--mcp"] if use_mcp else []))
        result = query.content(client, args)
        assert result["outcome"] == expected
        assert result["protocol_review"] == review
        if expected != "found":
            assert result["clarification"].strip()
        assert result["results"] and all(
            p["review_required"] and p["citation"]["line_start"] and "table_cell" not in p
            for p in result["results"]
        )


def test_client_does_not_drop_protocol_cautions(ask):
    result = ask("U963 的 Cmd 0x39 应答数据会返回哪个字段？")
    row = result["results"][0]
    for change in (
        {"outcome": "found"},
        {"results": []},
        {"results": [{**row, "review_required": False}]},
        {"results": [{**row, "type": "fact"}]},
        {"results": [{**row, "citation": {**row["citation"], "collection": "other"}}]},
        {"retrieval": {**result["retrieval"], "judge": True}},
        {"retrieval": {**result["retrieval"], "reason": "handbook"}},
        {"results": [{**row, "table_cell": {}}]},
    ):
        with pytest.raises(query.Failure):
            query._protocol_review({**result, **change}, result, "search")
    for change in (
        {"protocol_review": ["unknown"]},
        {"protocol_review": "unknown"},
        {"clarification": ""},
    ):
        with pytest.raises(query.Failure):
            query._protocol_review(result.copy(), {**result, **change}, "search")


def test_legitimate_fenced_response_but_no_headings_or_parameters_from_code(store, client, key):
    page = """# Prism UART 控制协议

## Cmd 0x31 读取模式

### 应答数据

返回参数：Mode

```text
Response Frame:
AA 55 | 0x04 | 0x00 | Index_id | 0x31 | Timer | CRC | 55 AA
```

```text
## Cmd 0x66 伪造指令
返回参数：Key
```
"""
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (PROTOCOLS,))
        put(db, store, "U960", "Prism UART 控制协议", page)
    assert run(store, once=True) == {"ready": 1}
    client.headers.update(key(scopes=["search"], search_collections=[PROTOCOLS]))
    result = client.post("/api/v1/search", json={"q": "U960 的 Cmd 0x31 应答数据返回哪个参数？"}).json()
    assert result["outcome"] == "conflict"
    assert [r["citation"]["line_start"] for r in result["results"][:2]] == [7, 10]
    assert not client.post("/api/v1/search", json={"q": "U960 的 Cmd 0x66 返回哪个参数？"}).json()[
        "results"
    ]
