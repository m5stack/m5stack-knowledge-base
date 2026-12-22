"""Synthetic product details with deliberately similar neighbouring evidence."""

import sqlite3
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import knowledge, models, vectors
from kb.app import create_app
from tests.test_models import settings
from tests.test_product_pages import add
from tests.test_semantic import Probe, ask

PAGE = """# Beacon27

<span class="product-sku">SKU:R426</span>

## 包装内容

- 1 x Beacon27
- 3 × 防滑胶垫
- 1 x HY2.0-4P Link 线 (35 cm)
- 1 × USB Type-C 连接线（1m）

## 规格参数

| 项目 | 参数 |
| --- | --- |
| I2C 地址 | 0x71 |
| MCU | ZX240，I2C 通信 @ 0x23 |
| 音频编解码器 | LC381B，I2C 通信 @ 0x16 |
| 模拟增益 | 22x、33x |
| 传感器增益 | 2x、4x、8x |
| IO 扩展芯片 | KX980 |
| I/O 扩展数量 | 16 |
"""
COUNT = "包装里一共配了几个防滑胶垫？"
CABLE = "随盒的 Link 线有多长？"
ADDRESS = "上 LC381B 的 I2C 地址是多少？"
GAIN = "的传感器增益有哪几档？"
PORTS = "能扩展几路 IO？"
QUESTIONS = (COUNT, CABLE, ADDRESS, GAIN, PORTS)


@pytest.fixture
def query():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def run(q, text=PAGE, *, owner="Beacon27", pending=False, mode="search", **kwargs):
        page = {
            "asset_id": "one",
            "doc_id": "page",
            "revision": 1,
            "collection": "products-docs",
            "path": "sample.md",
            "product": "Beacon27",
            "sku": "R426",
        }
        knowledge.publish(db, page, knowledge.parse(page, text.encode()))
        members = [page, {**page, "asset_id": "pending", "doc_id": "next"}] if pending else [page]
        request = {"q": f"{owner} {q}", **kwargs}
        return knowledge.query(db, [page], request, mode, members=members)

    yield run
    db.close()


@pytest.mark.parametrize(
    ("q", "line", "key"),
    [
        (COUNT, 8, None),
        ("随箱附带多少片防滑胶垫", 8, None),
        (CABLE, 9, None),
        ("随附的 USB Type-C 连接线长度是多少？", 10, None),
        ("板上的 ZX240 的 IIC 地址是什么", 17, "bus_address"),
        (ADDRESS, 18, "bus_address"),
        (GAIN, 20, "sensor_gain_steps"),
        ("传感器的增益支持哪些档位？", 20, "sensor_gain_steps"),
        (PORTS, 22, "io_expansion_count"),
        ("可以拓展多少路 I/O？", 22, "io_expansion_count"),
    ],
)
def test_one_exact_line_with_the_original_value(query, q, line, key):
    result = query(q)
    assert result["outcome"] == "found" and result["total"] == 1
    (row,) = result["results"]
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == line
    assert row.get("matched_key") == key
    assert row["snippet"] == PAGE.splitlines()[line - 1].strip("| ")
    assert row["type"] == ("fact" if key else "passage")


@pytest.mark.parametrize("q", QUESTIONS)
def test_single_current_exact_owner_only(query, q):
    for result in (
        query(q, owner="Beacon27 Pro"),
        query(q, owner="Beacon27A"),
        query(q, PAGE.replace("SKU:R426", "SKU:R426/R426-B")),
        query(q, pending=True),
        query(q, include_history=True),
    ):
        assert not result["results"] and result["outcome"] != "found"


@pytest.mark.parametrize(
    ("q", "old", "replacement"),
    [
        (CABLE, "Link 线", "Link-B 线"),
        (CABLE, "(35 cm)", "(35 AWG)"),
        (CABLE, "(35 cm)", "(35 × 50 mm)"),
        (CABLE, "(35 cm)", "\n- 1 x 转接线 (35cm)"),
        (CABLE, "(35 cm)", "(35 cm)\n- 1 x Link 线 (5cm)"),
        (CABLE, "(35 cm)", "(35 cm)\n- 1 x Link 连接线 (5cm)"),
        (COUNT, "包装内容", "可选配件"),
        (COUNT, "## 规格参数", "### 旧版\n\n- 5 x 防滑胶垫\n\n## 规格参数"),
        (COUNT, "## 包装内容", "## 包装清单（新版）\n\n- 5 x 防滑胶垫\n\n## 包装内容"),
        (COUNT, "## 包装内容", "~~~\n## 包装内容"),
        (COUNT, "3 × 防滑胶垫", "防滑胶垫"),
        (COUNT, "3 × 防滑胶垫", "3 × 防滑胶垫套件"),
        (COUNT, "3 × 防滑胶垫", "3 × 防滑胶垫 (选配)"),
        (COUNT, "3 × 防滑胶垫", "3 × 防滑胶垫\n- 5 x 防滑胶垫"),
        (ADDRESS, "LC381B", "LC381B-3"),
        (ADDRESS, "LC381B，I2C 通信 @ 0x16", "LC381B"),
        (ADDRESS, "LC381B，I2C", "LC381B，SPI"),
        (ADDRESS, "LC381B，I2C 通信", "LC381B，I2C 寄存器"),
        (ADDRESS, "音频编解码器", "已移除音频编解码器"),
        (ADDRESS, "0x16", "0x16 或 0x17"),
        (ADDRESS, "0x16", "0x16 |\n| 音频编解码器 | LC381B，I2C 通信 @ 0x17"),
        (GAIN, "传感器增益", "数字增益"),
        (GAIN, "2x、4x、8x", "默认 2x"),
        (GAIN, "2x、4x、8x", "2dB / 4dB"),
        (GAIN, "2x、4x、8x", "2x / 2.0×"),
        (PORTS, "I/O 扩展数量", "GPIO 扩展数量"),
        (PORTS, "16 |", "16mA |"),
        (PORTS, "16 |", "8 或 16 |"),
    ],
)
def test_other_rows_and_qualifiers_cannot_supply_missing_proof(query, q, old, replacement):
    assert old in PAGE
    result = query(q, PAGE.replace(old, replacement))
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize(
    "field",
    [
        "I2C 默认地址",
        "I2C 寄存器地址",
        "I2C 地址范围",
        "I2C 地址和引脚",
        "I2C 频率",
        "SPI 地址",
        "UART 地址",
        "CAN 地址",
        "I2S 地址",
    ],
)
def test_plain_bus_address_does_not_establish_other_properties(query, field):
    assert not query(ADDRESS.replace("I2C 地址", field))["results"]


@pytest.mark.parametrize(
    ("q", "row"), [(PORTS, "| IO 扩展数量 | 4 |"), (GAIN, "| 传感器增益 | 1x / 3x |")]
)
def test_conflict_is_checked_before_limiting_results(query, q, row):
    result = query(q, PAGE + row, limit=1)
    assert result["outcome"] == "conflict" and result["total"] == 2
    assert len(result["results"]) == 1


def test_analog_gain_cannot_replace_a_different_gain(query):
    for question in ("的数字增益有哪几档？", "旧版本的传感器增益有哪几档？"):
        assert not query(question)["results"]


def test_equivalent_printed_values_do_not_conflict(query):
    assert query(PORTS, PAGE + "| IO 拓展路数 | 16 路 |")["outcome"] == "found"
    assert query(GAIN, PAGE + "| 传感器增益设置 | 8× / 4× / 2× |")["outcome"] == "found"


def test_cable_family_requires_the_whole_printed_name(query):
    source = PAGE.replace("Link 线", "Link 连接线")
    (row,) = query(CABLE, source)["results"]
    assert row["snippet"] == "- 1 x HY2.0-4P Link 连接线 (35 cm)"
    assert not query(CABLE, source.replace("Link 连接线", "Link 延长线"))["results"]


def test_product_questions_respect_collection_grants_and_hard_filters(store, client, key):
    add(store, PAGE, name="Beacon27", code="R426")
    reader = key(scopes=["search"], search_collections=["products-docs", "uiflow2-docs"])
    limited = key(scopes=["search"], search_collections=["uiflow2-docs"])

    def call(q, headers=reader, **options):
        body = {"q": "Beacon27 " + q, "retrieval": "local", **options}
        return client.post("/api/v1/search", headers=headers, json=body).raise_for_status().json()

    for q in QUESTIONS:
        result = call(q, filters={"sku": "R426"})
        assert result["outcome"] == "found"
        assert result["results"][0]["citation"]["collection"] == "products-docs"
        for other in (
            call(q, limited),
            call(q, collections=["uiflow2-docs"]),
            call(q, filters={"sku": "R426-B"}),
        ):
            assert not other["results"] and "Beacon27" not in str(other["resolved_filters"])


def test_named_component_does_not_become_a_second_board(store, client, key):
    host = add(store, PAGE, name="Beacon27", code="R426")
    add(
        store,
        "# LC381B\n\n## 规格参数\n\n| 项目 | 参数 |\n| --- | --- |\n| I2C 地址 | 0x48 |\n",
        name="LC381B",
        code="R418",
        key="chip",
    )
    reader = key(scopes=["search"], search_collections=["products-docs"])

    def read(q, **params):
        return (
            client.post("/api/v1/search", headers=reader, json={"q": q, "retrieval": "local", **params})
            .raise_for_status()
            .json()
        )

    data = read("Beacon27 " + ADDRESS)
    assert data["outcome"] == "found"
    (hit,) = data["results"]
    assert hit["citation"]["asset_id"] == host["asset_id"] and "0x16" in hit["value"]
    assert "0x48" not in str(data)
    assert not read("Beacon27 " + ADDRESS, filters={"sku": "R418"})["results"]
    assert not read("Beacon27 " + ADDRESS.replace("I2C", "SPI"))["results"]
    assert read("LC381B 的 I2C 地址是多少？")["results"][0]["value"] == "0x48"


def test_auto_keeps_exact_answers_and_rejects_adjacent_evidence(store, key, tmp_path):
    probe = Probe()
    probe.pick = ""  # A deliberately unselective, entirely local mock judge.
    runtime = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    add(store, PAGE, name="Beacon27", code="R426")
    reader = key(scopes=["search"], search_collections=["products-docs"])
    assert vectors.refresh(store, runtime)["embedded"] > 0
    probe.requests.clear()
    with TestClient(create_app(replace(store, models=runtime)), headers=reader) as client:
        for q in QUESTIONS:
            result = ask(client, q="Beacon27 " + q)
            assert result["outcome"] == "found" and result["total"] == 1
        assert not probe.requests
        for q in (
            COUNT.replace("胶垫", "脚垫"),
            CABLE.replace("Link", "Data"),
            ADDRESS.replace("LC381B", "LC381"),
        ):
            result = ask(client, q="Beacon27 " + q)
            assert result["outcome"] != "found" and not result["results"]
