"""Independent register definitions cannot silently answer a board question."""

import pytest

from kb.client.fetch_original import metadata
from kb.client.query import content, parse
from kb.component_notes import COLLECTION
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run

SAMPLE = """# Sensor registers

## 普通模式

| 位置 | 地址 · 符号 | 默认值 |
| --- | --- | --- |
| 普通模式 Work mode A6 | 0x01 · PIN_MODE | 0x02 |
| 普通模式 Work mode A7 | 0x02 · TD_COUNT | 0x01 |
| 普通模式 Work mode A8 | 0x10～0x20 · Reserved | — |
| 普通模式 Work mode A9 | 0x15 · POS_XH | 0x00 |

## 工厂模式

| 位置 | 地址 · 符号 | 默认值 |
| --- | --- | --- |
| 工厂模式 Factory mode A5 | 0x02 · FACT_COUNT | 0x04 |
| 工厂模式 Factory mode A6 | 0x10 · POS_XH | 0x01 |
"""


@pytest.fixture
def notes(store, client, key):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (COLLECTION,))
        db.execute("INSERT INTO collections VALUES('product-protocols', 'sync', 1)")
        publish(
            db,
            "product-protocols",
            "demo",
            {
                "path": "static/zh_CN/protocol/Unknown9/I2C.md",
                "title": "Unknown9 I2C 控制协议",
                "role": "protocol",
                "source": "product-media",
                "product": "Unknown9",
                "source_rev": "a" * 40,
            },
            stage(store, "I2C.md", b"# Controller\n\nGPIO_M_L register.\n"),
            expected=0,
        )
        for subject, role, text in [
            ("Probe7", "register_table", SAMPLE),
            ("Probe8", "reference", "# Probe8\n\nWord 原件缺少诊断时长单位。出处见 M829-X。\n"),
        ]:
            path = subject + ".md"
            publish(
                db,
                COLLECTION,
                subject,
                {
                    "path": path,
                    "source": "reviewed",
                    "source_rev": "v1",
                    "role": role,
                    "subject": subject,
                },
                stage(store, path, text.encode()),
                expected=0,
            )
    assert run(store, once=True) == {"ready": 3}
    client.headers.update(
        key(
            scopes=["search", "text.read"],
            text_collections=[COLLECTION],
            search_collections=[COLLECTION, "products-docs", "product-protocols"],
        )
    )

    def ask(q, **options):
        args = dict(q=q, **options)
        r = client.post("/api/v1/search", json=args).raise_for_status().json()
        assert r == metadata(client, True, "search", args)
        for item in r["results"]:
            assert item["type"] == "passage" and item["review_required"] is True
            assert "value" not in item and "links" not in item["citation"]
        return r

    return ask


def test_same_address_needs_a_mode_and_never_uses_default_bytes(notes, client):
    r = notes("Probe7 寄存器 0x02", retrieval="semantic")
    assert r["outcome"] == "ambiguous"
    assert r["retrieval"]["route"] == "local" and not r["retrieval"]["embedding"]
    assert {row["citation"]["line_start"] for row in r["results"]} == {8, 16}
    assert notes("Probe7 register 0x02", limit=1)["outcome"] == "ambiguous"
    for mode, name, line in [("普通模式", "TD_COUNT", 8), ("Factory mode", "FACT_COUNT", 16)]:
        q = f"Probe7 {mode} 0x02"
        got = notes(q)
        assert got["outcome"] == "found" and got["total"] == 1
        item = got["results"][0]
        assert name in item["snippet"] and item["citation"]["line_start"] == line
        for via in ([], ["--mcp"]):
            typed = content(client, parse([q, *via]))
            assert typed["results"][0]["snippet"] == item["snippet"]
        read = metadata(
            client,
            True,
            "search",
            {"read": {k: item["citation"][k] for k in ("asset_id", "doc_id", "revision")}},
        )
        assert read["read"]["text"].splitlines()[line - 1] == item["snippet"]


def test_literal_names_and_overlapping_ranges(notes):
    assert notes("TD_COUNT 的读写属性", collections=[COLLECTION])["total"] == 1
    assert notes("TD_COUNT 的最大值是多少？")["total"] == 1
    assert notes("Unknown9 寄存器 TD_COUNT")["retrieval"]["reason"] == "product_protocol"
    assert notes("寄存器 GPIO_M_L")["retrieval"]["reason"] == "product_protocol"
    assert notes("普通模式 TD_COUNT 和工厂模式 FACT_COUNT")["total"] == 2
    assert notes("Probe7 工厂模式 TD_COUNT")["total"] == 0
    assert notes("Probe7 寄存器 TD_COUNT 和 TD_OTHER")["total"] == 0
    assert notes("Probe7 普通模式 0x01 TD_COUNT")["total"] == 0
    assert "Reserved" in notes("Probe7 普通模式 0x11")["results"][0]["snippet"]
    assert notes("Probe7 普通模式 0x15")["outcome"] == "ambiguous"
    assert notes("Probe7 POS_XH")["outcome"] == "ambiguous"
    assert notes("Probe7 普通模式 0xff")["total"] == 0


def test_provenance_stays_out_of_board_facts_and_grants(notes, client, key):
    assert "诊断" in notes("Probe8 Word 原件")["results"][0]["snippet"]
    assert notes("Probe7 寄存器 0x02", filters={"subject": "Probe8"})["total"] == 0
    assert notes("Probe7 0x02", collections=["products-docs"])["total"] == 0
    assert notes("Probe70 寄存器 TD_COUNT")["total"] == 0
    assert notes("Probe7 普通模式 0x02", mode="facts")["total"] == 0
    client.headers.update(key(scopes=["search"], search_collections=["products-docs"]))
    assert notes("Probe7 普通模式 0x02")["total"] == 0
    assert (
        client.post("/api/v1/search", json={"q": "TD_COUNT", "collections": [COLLECTION]}).status_code
        == 403
    )


def test_reference_can_be_located_by_a_printed_sku_but_not_a_prefix(notes):
    for q in ("M829-X 的 I2C 说明是从哪个原件整理的？", "M829-X Word 来源"):
        r = notes(q)
        assert r["retrieval"]["reason"] == "component_notes"
        assert r["total"] == 1 and "M829-X" in r["results"][0]["snippet"]
    for q in ("M829 Word 来源", "M829-X2 Word 来源", "M829-X 默认工作电压"):
        assert notes(q)["retrieval"]["reason"] != "component_notes"


def test_unidentified_table_is_only_a_request_for_clarification(notes):
    for q in ("工厂模式下 0x02 的值？", "手势表里 0x02 的 bit3 怎么标注？"):
        result = notes(q)
        assert result["outcome"] == "ambiguous" and "芯片" in result["clarification"]
        assert result["results"] and all(r["review_required"] for r in result["results"])
    assert notes("工厂模式下 0x02", collections=[COLLECTION])["outcome"] == "found"
    for q in (
        "Unknown9 工厂模式下 0x02",
        "工厂模式下 0x02 数据手册",
        "0x02",
        "read 0x02",
        "How to enter factory mode?",
        "普通模式 WLAN",
        "Probe7 寄存器数据手册",
        "工厂模式是什么",
        "打开工厂模式教程",
    ):
        assert notes(q)["retrieval"]["reason"] != "component_notes"
    assert notes("工厂模式 0x02", collections=["products-docs"])["total"] == 0


def test_conflicting_names_cannot_become_generic_mode_results(notes):
    assert not notes("Probe7 工厂模式 Unknown9 0x02")["results"]
    assert not notes("Probe7 与 Probe8 普通模式 TD_COUNT")["results"]
    assert not notes("Probe7 普通模式 0x02 和 0x99")["results"]


def test_register_constraints_bind_to_one_definition_per_clause(notes):
    for q in (
        "工厂模式 TD_COUNT 和普通模式 FACT_COUNT",
        "普通模式 TD_COUNT 0x01 和 PIN_MODE 0x02",
        "普通模式 TD_COUNT 地址 0x01",
        "普通模式 TD_COUNT，地址 0x01",
        "普通模式 TD_COUNT 地址=0x01",
        "普通模式 TD_COUNT 地址 0x01 值为 0x02",
        "普通模式 TD_COUNT 地址 0x02 值为 0x02",
        "普通模式 TD_COUNT 地址 0x02 和工厂模式 FACT_COUNT 地址 0x02 值为 0x01",
    ):
        assert notes("Probe7 " + q)["outcome"] == "not_found", q
    for q, lines in [
        ("普通模式 TD_COUNT 地址 0x02 值为 0x01", {8}),
        ("普通模式 PIN_MODE 地址 0x01 值为 0x02", {7}),
        ("普通模式 PIN_MODE，地址=0x01，默认值为 0x02", {7}),
        ("普通模式 TD_COUNT 0x02 和 PIN_MODE 0x01", {7, 8}),
        ("普通模式 TD_COUNT 和工厂模式 FACT_COUNT 值为 0x04", {8, 16}),
    ]:
        answer = notes("Probe7 " + q)
        assert {r["citation"]["line_start"] for r in answer["results"]} == lines, q


def test_implicit_register_lookup_reports_index_unavailable(notes, store):
    assert notes("TD_COUNT", retrieval="local")["outcome"] == "found"
    (store.root / "index.sqlite").rename(store.root / "missing.sqlite")
    for args in ({}, {"collections": [COLLECTION]}):
        answer = notes("TD_COUNT", retrieval="local", **args)
        assert answer["outcome"] == "insufficient_evidence" and not answer["results"]
        assert answer["degraded"] == "index_unavailable"


def test_register_default_cues_never_fall_back_to_address(notes):
    for cue in (
        "默认值应为",
        "默认",
        "值",
        "值为",
        "初始值是",
        "缺省值：",
        "default",
        "default value should be",
        "reset",
        "reset value =",
    ):
        q = f"Probe7 普通模式 TD_COUNT {cue} {{}} 和 PIN_MODE {cue} {{}}"
        assert notes(q.format("0x02", "0x01"))["outcome"] == "not_found", cue
        assert notes(q.format("0x01", "0x01"))["outcome"] == "not_found", cue
        rows = notes(q.format("0x01", "0x02"))["results"]
        assert {row["citation"]["line_start"] for row in rows} == {7, 8}, cue
    for q in (
        "默认值大约为 0x02",
        "default unclear 0x02",
        "默认值应为 0xZZ",
        "默认值应为 +0x02",
        "默认值 0x01/0x02",
        "default 0x01 0x02",
    ):
        assert notes("Probe7 普通模式 TD_COUNT " + q)["outcome"] == "not_found", q


@pytest.mark.parametrize("separator", ["/", "+", "和", "and"])
def test_register_list_separators_keep_clause_bindings(notes, separator):
    implicit = notes(f"普通模式 TD_COUNT {separator} PIN_MODE")
    assert {row["citation"]["line_start"] for row in implicit["results"]} == {7, 8}
    q = f"Probe7 普通模式 TD_COUNT {{}} {separator} PIN_MODE {{}}"
    for first, second in [("", ""), ("地址 0x02", "默认值 0x02")]:
        rows = notes(q.format(first, second))["results"]
        assert {row["citation"]["line_start"] for row in rows} == {7, 8}
    assert notes(q.format("地址 0x01", "默认值 0x01"))["outcome"] == "not_found"
