"""A conflict belongs to one table edition regardless of catalog access."""

from dataclasses import replace

import pytest

from kb.app import create_app
from kb.client import fetch_original
from kb.db import transaction
from kb.guide_review import GuideReview
from kb.originals import publish, stage
from kb.worker import run
from tests.test_lan import session
from tests.test_protocol_search import PROTOCOLS


@pytest.mark.parametrize("same", [False, True])
@pytest.mark.parametrize("topic", ["UART", "UART 协议", ""])
@pytest.mark.parametrize("scoped", [True, False])
def test_command_collision_with_limit_one(store, key, same, topic, scoped):
    name = "zh_CN/protocol/K991/UART.md"
    path = "static/" + name
    source = """# SamplePrinter UART 控制协议

## Setting

| 序号 | 功能 | 指令字节串 | 参数说明 |
| --- | --- | --- | --- |
| 1 | Set Print Position X mm | `0x1B,0x24,X` | 设置位置 |

## Print

| 序号 | 功能 | 指令字节串 | 参数说明 |
| --- | --- | --- | --- |
| 2 | Set Print Position X mm | `0x1D,0x28,X` | 设置纠错 |
"""
    if same:
        source = source.replace("0x1D,0x28", "0x1B,0x24")
    blob = stage(store, path, source.encode())
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (PROTOCOLS,))
        asset = publish(
            db,
            PROTOCOLS,
            "k991-uart",
            {
                "path": path,
                "source": "product-media",
                "title": "SamplePrinter UART 控制协议",
                "source_rev": "b" * 40,
                "role": "protocol",
                "sku": "K991",
                "product": "SamplePrinter",
            },
            blob,
            expected=0,
        )
    assert run(store, once=True) == {"ready": 1}
    auth = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[PROTOCOLS],
        text_collections=[PROTOCOLS],
        files_collections=[PROTOCOLS],
    )
    policy = GuideReview({name: {blob.sha256 if not same else "e" * 64: "check_printer_commands"}})
    with session(create_app(replace(store, guide_review=policy))) as c:
        params = {
            "q": f"K991 {topic} Set Print Position",
            **({"collections": [PROTOCOLS]} if scoped else {}),
            "retrieval": "local",
            "limit": 1,
        }
        d = c.post("/api/v1/search", headers=auth, json=params).raise_for_status().json()
        assert d["outcome"] == ("found" if same else "ambiguous"), (
            d["outcome"],
            d.get("resolved_filters"),
        )
        (first,) = d["results"]
        assert first["citation"]["line_start"] in (7, 13)
        assert first["citation"]["header_line"] in (5, 11)
        if not same:
            assert all(f"第 {n} 行" in d["clarification"] for n in (7, 13))
        row = c.get("/api/v1/files/" + asset["asset_id"], headers=auth).raise_for_status().json()
        for item in (row, first["citation"]):
            if same:
                assert "guide_notice" not in item
            else:
                assert fetch_original.guide_fields(item) == {
                    "guide_notice": "check_printer_commands",
                    "review_required": True,
                }
                assert first["review_required"]
                with pytest.raises(fetch_original.Failure):
                    fetch_original.guide_fields({**item, "review_required": False})


@pytest.fixture
def commands(store, client, key):
    uart = """# ProbePad UART 控制协议

## Mode

| 功能 | 指令字节串 | 参数 |
| --- | --- | --- |
| Set Speed X mm | 0x61 | X |
| Set I2C Address | 0x30 | Y |
| 上传图像缓冲区数据 | 0x31 | Z |

### 2.1 峰值读（0x32）与回复（0x33）

示例：读出后插入 ; 分隔。

### 2.2 单次读（0x38）

## Frame

- 末尾不带 ;：执行指令，不返回数据。
- 末尾带 ;：执行指令并返回数据。

### 2.3 图像读（0x45）与回复（0x49）

### 2.4 连续读（0x46）与回复（0x4A）

### 2.5 连续读（0x47）与回复（0x4B）

~~~md
### 2.6 镜像读（0x55）与回复（0x56）
~~~

## Resolution

| 功能 | 指令字节串 |
| --- | --- |
| Set Resolution X | 0x80 |
| Set Resolution Y | 0x81 |
| Set Voltage | |
| Init | 0x90 |
| 载入缓存 | 0x91 |
| 参数名 | 示例 |
| --- | --- |
| Set Current | 0x82 |
"""
    other = """# ProbePad AT 指令协议

| 指令 | 功能 | 说明 |
| --- | --- | --- |
| AT+STEP=时长 | 设置计时间隔 | 单位秒，范围 1-3 |
| AT+WAIT? | 查询等待时间 | 单位毫秒 |
| AT+HOST=名称 | 设置服务器地址 | 主机名 |
"""
    registers = """# ProbePad I2C 协议

| 地址 | 名称 | 长度 |
| --- | --- | --- |
| 0x50 | CHANNEL_INFO | 8 |
| 0x51 | SETTING_FLAG | 1 |
| 0x52 | Download Mode | 1 |

| 地址 | 字段 | 地址 | 字段 | 地址 | 字段 |
| --- | --- | --- | --- | --- | --- |
| 0x40 | LED1_R | 0x42 | LED3_R | 0x41 | LED2_R |
| 0x48 | LED1_B | 0x49 | LED1_B | 0x50 | LED2_B |
| 0x56 | LED2_G | 错误 | LED4_G | 0x58 | LED6_G |

## Primary

| 地址 | 字段 | 地址 | 字段 |
| --- | --- | --- | --- |
| 0x12 | MODE_R | 0x13 | PIN_R |

## Secondary

| 地址 | 字段 | 地址 | 字段 |
| --- | --- | --- | --- |
| 0x16 | MODE_R | 0x17 | WIDTH_R |

| 地址 | 名称 | 权限 |
| --- | --- | --- |
| 0x20 | CONFIG_READ | R |
Example | Value
--- | ---
| 0x21 | CONFIG_BAD | W |
"""
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (PROTOCOLS,))
        for bus, text in (("UART", uart), ("AT", other), ("I2C", registers)):
            path = f"static/zh_CN/protocol/M992/{bus}.md"
            publish(
                db,
                PROTOCOLS,
                f"m992-{bus.lower()}",
                {
                    "path": path,
                    "source": "product-media",
                    "source_rev": "a" * 40,
                    "sku": "M992",
                    "title": text.splitlines()[0][2:],
                    "product": "ProbePad",
                    "role": "protocol",
                },
                stage(store, path, text.encode()),
                expected=0,
            )
        path = "static/zh_CN/protocol/U997/I2C.md"
        publish(
            db,
            PROTOCOLS,
            "u997-i2c",
            {
                "path": path,
                "source": "product-media",
                "source_rev": "a" * 40,
                "sku": "U997",
                "title": "ProbeMeter I2C 协议",
                "product": "ProbeMeter",
                "role": "protocol",
            },
            stage(store, path, "# ProbeMeter I2C 协议\n\n地址 0x34。\n".encode()),
            expected=0,
        )
    assert run(store, once=True) == {"ready": 4}
    auth = key(
        scopes=["search", "files.read"],
        search_collections=[PROTOCOLS, "products-docs"],
        files_collections=[PROTOCOLS],
    )
    limited = key(
        scopes=["search", "files.read"],
        search_collections=["products-docs"],
        files_collections=[PROTOCOLS],
    )

    def ask(q, *, restricted=False, **params):
        return (
            client.post(
                "/api/v1/search", headers=limited if restricted else auth, json=dict(q=q, **params)
            )
            .raise_for_status()
            .json()
        )

    return ask


@pytest.mark.parametrize(
    "q,bus,line",
    [
        ("M992 Set Speed", "UART", 7),
        ("M992 UART 协议 Set Speed 0x61", "UART", 7),
        ("M992 指令 Set Speed X mm 0x61", "UART", 7),
        ("M992 UART 协议的 Mode 表里 Set I2C Address 0x30", "UART", 8),
        ("ProbePad 的 Mode 表里，Set Speed X mm 要怎么写？", "UART", 7),
        ("M992 UART Set I2C Address", "UART", 8),
        ("M992 UART 协议的 Mode 表里 Set I2C Address", "UART", 8),
        ("M992 UART 协议的 Mode 表里 Set Speed 要怎么写？", "UART", 7),
        ("M992 AT 协议 AT+STEP 计时间隔能设多少秒？", "AT", 5),
        ("M992 AT 指令 AT+WAIT", "AT", 6),
        ("ProbePad 的 AT+STEP 计时间隔能设多少秒？", "AT", 5),
        ("M992 AT+WAIT", "AT", 6),
        ("M992 指令 设置服务器地址", "AT", 7),
        ("ProbePad 的 CHANNEL_INFO 占几个字节？", "I2C", 5),
        ("ProbePad UART 的峰值读请求码和回复码是什么？", "UART", 11),
        ("ProbePad 的 UART 命令末尾带分号和不带有什么区别？", "UART", 19),
        ("M992 寄存器 Download Mode", "I2C", 7),
        ("M992 指令 上传图像缓冲区数据", "UART", 9),
        ("M992 UART 的图像读请求码和回复码分别是什么？", "UART", 22),
    ],
)
def test_only_a_printed_command_with_its_own_parameters(commands, q, bus, line):
    d = commands(q, limit=1)
    assert d["outcome"] == "found"
    assert d["retrieval"]["reason"] == "product_protocol"
    assert "files" not in d
    (hit,) = d["results"]
    cite = hit["citation"]
    assert cite["line_start"] == line
    assert cite["path"].endswith(f"/{bus}.md")
    if line < 10:
        assert hit["table_header"] and cite["header_line"] < line


@pytest.mark.parametrize(
    "q",
    [
        "M992 AT+STEP 等待时间能设多少秒？",
        "M992 UART 协议 Set Speed 0x6",
        "M992 UART 协议 Set Speed 0x61 0x30",
        "M992 I2C 协议 Set Speed 0x61",
        "M992 UART 协议 寄存器 Set Speed 0x61",
        "M992 UART 协议 指令 设置 RGB 值 77V",
        "M992 UART 协议 寄存器 上传图像缓冲区数据",
        "M992 AT+STEPXYZ",
        "M992 CAN Set Speed",
        "M992 I2C Set I2C Address",
        "M992 寄存器 Set Speed",
        "M992 指令 CHANNEL_INFO",
        "M992 LED1_R 地址 0x42",
        "M992 LED4_G 寄存器地址",
        "M992 SPI CHANNEL_INFO",
        "M992 CHANNEL_INF",
        "ProbePad 的 Print 组里 Set Speed",
        "M992 UART 的单次读请求码和回复码是什么？",
        "M992 I2C 命令末尾带分号和不带有什么区别？",
        "M992 AT+STEP 和 AT+WAIT",
        "M992 Set Speed 5V",
        "M992 Set Speed 硬件版本 v9",
        "M992 Set Speed 可以在 SuperPad 使用吗？",
        "M992 Set Speed 可以和 Set Voltage 一起使用吗？",
        "M992 CHANNEL_INFO 占几个字节，和 SETTING_FLAG 有何区别？",
        "M992 UART 协议指令 Set Unknown",
        "M992 UART 协议 Set Speed 0x30",
        "M992 UART 协议的 Print 组里 Set Speed",
        "M992 I2C 协议的 Mode 表里 Set I2C Address",
        "M992 I2C 寄存器 CHANNEL_INF",
        "M992 I2C 协议 Secondary 表里 PIN_R",
        "M992 AT 协议 AT+STEP 等待时间能设多少秒？",
        "M992 AT 协议 AT+STEP 和 AT+WAIT",
        "M992 AT+STEP 能设多少毫秒？",
        "M992 AT+STEP 可以设置等待时间吗？",
        "M992 AT+WAIT 能设多少毫秒？",
        "M992 指令CHANNEL_INFO",
        "M992 CHANNEL_INFO 指令",
        "M992 寄存器Set Speed",
        "M992 Set Speed 寄存器",
        "M992 UART 协议 寄存器 Init",
        "M992 UART 协议 寄存器 载入缓存",
        "M992 指令 Set Voltage",
        "M992 指令 Set Current",
        "M992 UART 的镜像读请求码和回复码是什么？",
    ],
)
def test_no_nearest_command_or_mixing_two_tables(commands, q):
    d = commands(q)
    assert not d["results"] and d["outcome"] in {"not_found", "insufficient_evidence"}


def test_section_is_retained_when_selecting_a_paired_address(commands):
    for section, address in (("Primary", "0x12"), ("Secondary", "0x16")):
        answer = commands(f"M992 I2C 协议 {section} 表里 MODE_R", limit=1)
        assert answer["outcome"] == "found"
        (row,) = answer["results"]
        assert row["heading"] == section and row["table_cell"]["value"] == address
    assert commands("M992 MODE_R", limit=1)["outcome"] == "ambiguous"


def test_a_new_divider_ends_the_previous_register_table(commands):
    data = commands("M992 CONFIG_READ 寄存器地址")
    assert data["results"][0]["table_cell"]["value"] == "0x20"
    assert not commands("M992 CONFIG_BAD 寄存器地址")["results"]


def test_incomplete_or_conflicting_commands_are_never_guessed(commands):
    for question in ("M992 Set Resolution", "M992 UART 的连续读请求码和回复码是什么？"):
        assert commands(question, limit=1)["outcome"] == "ambiguous"
    assert "0x81" in commands("M992 Set Resolution Y")["results"][0]["snippet"]
    for q in ("M992 UART 协议 Set Unknown", "M992 UART 协议 Set Speed 0x30"):
        assert not commands(q, include_history=True)["results"]


def test_command_count_remains_a_product_question(commands, store):
    from tests.test_product_pages import add

    page = """# ProbePad

## 规格参数

| 项目 | 参数 |
| --- | --- |
| 语音命令数量 | 57 条 |
"""
    add(store, page, name="ProbePad", code="M992")
    data = commands("M992 内置命令有多少条？")
    (row,) = data["results"]
    assert row["citation"]["collection"] == "products-docs" and row["value"] == "57 条"


def test_command_observes_the_searched_collection_and_filters(commands):
    for options in (
        {"restricted": True},
        {"collections": ["products-docs"]},
        {"filters": {"sku": "U992"}},
        {"filters": {"path": "static/zh_CN/protocol/M992/I2C.md"}},
    ):
        d = commands("M992 Set Speed", **options)
        assert not d["results"]
        assert "0x61" not in str(d)


def test_file_access_alone_cannot_confirm_a_register_name(commands):
    data = commands("M992 寄存器 Download Mode", restricted=True)
    assert data["retrieval"]["reason"] == "files" and not data["results"]
    requested = commands("M992 寄存器 Download Mode", mode="files")
    assert requested["retrieval"]["reason"] == "files"


@pytest.mark.parametrize(
    "label,column,value", [("LED1_R", 1, "0x40"), ("LED2_R", 5, "0x41"), ("LED3_R", 3, "0x42")]
)
def test_repeated_pairs_choose_the_address_next_to_the_key(commands, label, column, value):
    from kb.client.query import evidence

    for q in (f"M992 寄存器 {label}", f"M992 {label} 的寄存器地址是多少？"):
        data = commands(q)
        assert data["outcome"] == "found"
        (row,) = data["results"]
        assert row["citation"]["column"] == column
        assert row["table_cell"]["value"] == value
        assert row["table_cell"]["selector"] == {"column": column + 1, "value": label, "header": "字段"}
        assert evidence(row)["table_cell"] == row["table_cell"]


def test_repeated_field_in_two_pairs_is_ambiguous(commands):
    data = commands("M992 LED1_B 寄存器地址是多少？", limit=1)
    assert data["outcome"] == "ambiguous" and not data["results"]


def test_no_inferred_command_compatibility(commands):
    data = commands("M992 Set Speed 可以在 U997 使用吗？")
    assert data["outcome"] == "ambiguous" and not data["results"]


def test_image_read_command_is_one_question():
    from kb.unified import _pair

    q = "M992 的图像读请求码和回复码分别是什么"
    assert _pair(q) is None
    assert _pair(q + "，再给我 M992 的原理图") == (q, "M992 的原理图")
