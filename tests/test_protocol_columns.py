"""Column witnesses are limited to one authorized, unambiguous source."""

import pytest

from kb import worker
from kb.client.fetch_original import Failure, metadata
from kb.client.query import evidence
from kb.db import transaction
from kb.originals import publish, stage

COL = "product-protocols"
DRIVE = "Module7.4 RotorDrive7"
DOC = """# M5Stack Module7.4 RotorDrive7 I2C 控制协议

## 1. 基本信息

| 项目 | 说明 |
| ---- | ---- |
| 默认 I2C 地址（7 位） | 0x33 |

## 2. 信号

| 功能 | P2 地址 | 权限 | P1 地址 | 默认值 |
| :--- | :--- | :--- | :--- | :--- |
| `Wire_A` 触发输入 | 0x20 | R | 0x21 | — |
| `Wire_B` 触发输入 | 0x22 | R | 0x23 | 1 |
| `Wire_B` 极性配置 | 0x24 | W | 0x25 | 0（低） |

| 地址 | 名称 | 默认值 | 权限 |
| ---- | ---- | ---- | ---- |
| 0x42 | MOTOR_CFG | 0x89 | R/W |
| 0x89 | ADC_INPUT | 运行时 | R |
| 0xA0 | PWM_DIV | 2 | W |
| 0xA0 | PWM_RATE | 4 | W |

~~~md
| 地址 | 名称 | 默认值 |
| ---- | ---- | ---- |
| 0x7F | DEMO_CFG | 0xCD |
~~~
"""


@pytest.fixture
def ask(store, client, key):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 0)", (COL,))

        def add(sku, name, body=DOC, title=None, bus="I2C"):
            path = f"static/zh_CN/protocol/{sku}/{bus}.md"
            publish(
                db,
                COL,
                sku,
                {
                    "path": path,
                    "role": "protocol",
                    "title": title or f"M5Stack {name} {bus} 控制协议",
                    "sku": sku,
                    "product": name,
                    "source": "product-media",
                    "source_rev": "b" * 40,
                },
                stage(store, path, body.replace(DRIVE, name).encode()),
                expected=0,
            )

        # The last cell is split across chunks and cannot be cited as complete.
        long_table = "\n| 名称 | 默认值 |\n| ---- | ---- |\n| LONG_CFG | " + "9" * 460 + " |\n"
        add("M994-R", DRIVE, DOC + long_table)
        add(
            "M991",
            "Unit RadioSet7",
            "# M5Stack Unit RadioSet7 AT 控制协议\n\n## 1. 模块接口\n\n另有其他接口。",
            bus="AT",
        )
        add("U982", "Unit PulseGate2")
        add("H982", "Hat PulseGate2")
        add("M979", "Module Audio v1.1")
        add("M978", "Module SomeDrive7", title="Peripheral I2C 控制协议")
        add("M977", "Unit SparkBoard4", body=DOC.replace("P1 地址", "P2 地址"))
    assert worker.run(store, once=True) == {"ready": 7}
    client.headers.update(key(scopes=["search"], search_collections=[COL, "products-docs"]))

    def query(q, **params):
        request = {"q": q, **params}
        reply = client.post("/api/v1/search", json=request).raise_for_status().json()
        assert reply == metadata(client, True, "search", request)
        return reply

    return query


@pytest.mark.parametrize(
    "question, line, column, value, selector, header",
    [
        ("ROTOR DRIVE 7 的 P2 极性默认值是什么？", 15, 5, "0（低）", 2, 11),
        ("M994-R P1 Wire_B 极性配置寄存器地址", 15, 4, "0x25", 4, 11),
        ("RotorDrive7 的 P2 Wire_A 触发输入权限", 13, 3, "R", 2, 11),
        ("Module7.4 Rotor Drive 7 P2 Wire_B 触发输入默认值", 14, 5, "1", 2, 11),
        ("M994-R P2 0x24 极性默认值", 15, 5, "0（低）", 2, 11),
        ("M994-R 的 MOTOR_CFG 默认值", 19, 3, "0x89", 2, 17),
        ("Which is the default value of register 0x42 in M994-R?", 19, 3, "0x89", 1, 17),
        ("M994-R 的 0xA0 PWM_RATE 默认值", 22, 3, "4", 1, 17),
        ("M994-R I2C 协议 MOTOR_CFG 寄存器地址", 19, 1, "0x42", 2, 17),
    ],
)
def test_exact_header_and_selector_on_one_authorized_row(
    ask, question, line, column, value, selector, header
):
    result = ask(question)
    assert result["outcome"] == "found" and result["total"] == 1
    assert result["retrieval"]["reason"] == "product_protocol"
    hit = result["results"][0]
    cite = hit["citation"]
    assert cite["line_start"] == cite["line_end"] == line and cite["header_line"] == header
    assert cite["column"] == column and "path" not in cite and "links" not in cite
    assert hit["table_cell"]["selector"]["column"] == selector
    assert hit["table_cell"]["value"] == value
    assert (
        DOC.splitlines()[header - 1].strip("|").split("|")[column - 1].strip()
        == hit["table_cell"]["header"]
    )
    assert evidence(hit)["citation"]["column"] == column
    assert evidence(hit)["table_cell"] == hit["table_cell"]
    assert evidence(hit)["table_header"] == hit["table_header"]


def test_cli_does_not_forward_an_unbound_value(ask):
    hit = ask("M994-R P2 0x24 极性默认值")["results"][0]
    cell = hit["table_cell"]
    selector = cell["selector"]
    for raw in [
        {**cell, "value": "1"},
        {**cell, "header": "权限"},
        {**cell, "selector": {**selector, "column": True}},
        {**cell, "selector": {**selector, "value": "0x25"}},
        {**cell, "selector": {**selector, "column": 999}},
        None,
    ]:
        with pytest.raises(Failure):
            evidence({**hit, "table_cell": raw})
    for override in ({"column": 6}, {"collection": "products-docs"}, {"header_line": None}):
        with pytest.raises(Failure):
            evidence({**hit, "citation": {**hit["citation"], **override}})
    with pytest.raises(Failure):
        evidence({**hit, "table_header": ""})


@pytest.mark.parametrize(
    "q",
    [
        "M994-R P1 触发输入默认值",  # One missing value must not disambiguate the wire.
        "M994-R 0xA0 默认值",
        "PulseGate2 I2C 协议",
        "M977 P2 极性默认值",  # Repeated channel in a malformed header.
    ],
)
def test_ambiguity_before_blank_filtering(ask, q):
    r = ask(q, limit=1)
    assert r["outcome"] == "ambiguous" and r["clarification"] and not r["results"]


@pytest.mark.parametrize(
    "q",
    [
        "M994-R P2 Wire_A 极性默认值",
        "M994-R P2 Wire_A 触发输入默认值",
        "M994-R P2 0x25 极性默认值",
        "M994-R P3 极性默认值",
        "M994-R P1 极性默认值和权限",
        "M994-R P1 Wire_B 极性默认值 0x24",
        "M994-R UART 协议 P2 极性默认值",
        "M994-R I2C 协议 0x89 默认值",
        "M994-R I2C 协议 DEMO_CFG 默认值",
        "M994-R I2C 协议 LONG_CFG 默认值",
        "M994-R MOTOR_CFG 0x89 默认值",
        "M994-R 0x42 ADC_INPUT 默认值",
        "RotorDrive7 Pro I2C 协议",
        "RotorDrive7 2.0 I2C 协议",
        "Unit RotorDrive7 I2C 协议",
        "Ro tor Drive 7 I2C 协议",
        "RotorDrive8 I2C 协议",
        "SomeDrive7 I2C 协议",
        "Audio v1.1 I2C 协议",
    ],
)
def test_no_spill_across_pin_version_or_value(ask, q):
    reply = ask(q)
    assert reply["outcome"] != "found" and not reply["results"]


def test_implicit_route_requires_authorized_identity_and_stays_inside_filters(ask, client, key):
    q = "RotorDrive7 P1 极性默认值"
    intro = ask("RotorDrive7 I2C 协议")["results"][0]
    assert intro["citation"]["line_start"] == 3 and intro["citation"]["line_end"] == 7
    assert "0x33" in intro["snippet"] and "Wire_A" not in intro["snippet"]
    assert ask("RotorDrive7 I2C 协议默认地址")["results"][0]["citation"]["line_start"] == 7
    reply = ask("What is the default I2C address in the M994-R protocol?")
    assert reply["results"][0]["citation"]["line_start"] == 7
    assert not ask(q, filters={"sku": "M978"})["results"]
    for prompt in ("RotorDrive9 P1 极性默认值", "M994-R P2 IP 地址", "M994-R P2 配置教程"):
        assert ask(prompt)["retrieval"]["reason"] != "product_protocol"
    client.headers.update(key(scopes=["search"], search_collections=["products-docs"]))
    assert not ask(q)["results"]
    assert client.post("/api/v1/search", json={"q": q, "collections": [COL]}).status_code == 403


def test_at_control_protocol_and_exact_heading(ask):
    reply = ask("M991 的 AT 控制协议 模块接口")
    assert reply["results"][0]["citation"]["line_start"] == 3
    assert not ask("M991 的 UART 协议 模块接口")["results"]


@pytest.mark.parametrize("suffix", ["上电", "开机后", "重启后"])
@pytest.mark.parametrize(
    "selector",
    [
        "P2 0x25 极性",  # Address is from the adjacent P1 column.
        "P2 Wire_B 触发输入 0x23",  # Address from P1 instead of P2.
        "I2C 协议 DEMO_CFG",  # Printed only within a code fence.
        "I2C 协议 0x7F",  # Same code fence, asked by address.
        "I2C 协议 LONG_CFG",  # Truncated table entry, not a complete cell.
        "MOTOR_CFG 0x89",  # 0x89 is the first row's value, not its address.
        "0x42 ADC_INPUT",  # ADC_INPUT is at 0x89, not 0x42.
    ],
)
def test_table_selector_keeps_address_role(ask, suffix, selector):
    result = ask(f"M994-R {selector} {suffix}默认值是多少？", limit=1)
    assert result["outcome"] != "found"


@pytest.mark.parametrize("suffix", ["上电", "开机后", "重启后"])
def test_duplicate_key_ambiguity_before_limit(ask, suffix):
    result = ask(f"M994-R I2C 协议 0xA0 {suffix}默认值是多少？", limit=1)
    assert result["outcome"] != "found"


def test_valid_column_unchanged(ask):
    result = ask("M994-R P2 0x24 极性默认值", limit=1)
    assert result["outcome"] == "found"
    (row,) = result["results"]
    assert row["table_cell"]["value"] == "0（低）" and row["citation"]["column"] == 5
