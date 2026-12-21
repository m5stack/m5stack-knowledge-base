"""A source-specific power question cannot be answered with a generic voltage."""

import sqlite3
from types import SimpleNamespace

import pytest

from kb import knowledge, product_pages
from kb.parsers import parse


@pytest.fixture
def check_source():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def query(q, fields="| 输入电源 | DC 5V |", *, sku="Q121", stale=False):
        page = {
            "asset_id": "one",
            "doc_id": "one",
            "product": "Cedar Box",
            "sku": sku,
            "collection": "products-docs",
            "path": "static/zh_CN/unit/Cedar.md",
            "revision": 1,
        }
        text = "# Cedar Box\n\n## 规格参数\n\n| 规格 | 参数 |\n| --- | --- |\n" + fields + "\n"
        knowledge.publish(db, page, parse(page, text.encode()))
        if stale:
            db.execute("UPDATE extracted SET parser='old'")
        target = product_pages.request(q)
        if target:
            if target.power_source:
                # The safety check alone must not turn a guide request into a product overview.
                assert not product_pages.named([page], target.subject)
            return product_pages.lookup(
                db, {"one": page}, target, SimpleNamespace(q=q, filters={}, limit=5)
            )

    yield query
    db.close()


@pytest.mark.parametrize(
    "q",
    [
        "能否用电池给 Cedar Box 供电？",
        "如何给 Cedar Box 使用太阳能板供电？",
        "Can I power the Cedar Box from Grove?",
        "How can I power Cedar Box via USB?",
        "How do I power Cedar Box over PoE?",
    ],
)
def test_missing_source_only_quotes_the_existing_specification(check_source, q):
    result = check_source(q)
    assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert result["total"] == 0 and result["clarification"]
    quote = result["identification"][0]
    assert quote["review_required"] and "DC 5V" in quote["snippet"]
    assert quote["citation"]["asset_id"] == "one"
    assert quote["citation"]["line_start"] == quote["citation"]["line_end"] == 7


@pytest.mark.parametrize(
    ("medium", "hint"),
    [
        ("USB", "Type‑C"),
        ("PoE", "802.3af"),
        ("a battery", "Li-ion"),
        ("a solar panel", "光伏板"),
        ("Grove", "HY2.0-4P"),
    ],
)
def test_hint_prevents_denial_but_cannot_prove_an_input(check_source, medium, hint):
    q = f"Can I power Cedar Box from {medium}?"
    assert check_source(q, f"| 输入电源 | {hint} |") is None
    assert check_source(q, f"| 输入电源 | DC 5V |\n| 附件 | {hint} |") is None


@pytest.mark.parametrize(
    "q",
    [
        "Can I power Cedar Box at the rear port from USB?",
        "Can I power Cedar Box from USB at 20 V?",
        "Can I power Cedar Box and Beech Box from PoE?",
        "Can I power Cedar Box v9.9 from USB?",
        "How can I power Cedar Box via a polarity converter?",
        "How can I power Cedar Box with a battery in sleep mode?",
        "How can I power Cedar Box with a battery? Show the schematic PDF.",
        "如何给 Cedar Box 的左侧扩展模块使用电池供电？",
        "能否用电池给 Cedar Box 供电并下载原理图 PDF？",
        "Cedar Box 能通过 USB 给电池充电吗？",
    ],
)
def test_do_not_drop_a_qualifier_or_second_request(check_source, q):
    assert check_source(q) is None


def test_missing_ambiguous_or_stale_page_is_not_authoritative(check_source):
    q = "Can I power Cedar Box from USB?"
    assert check_source(q, "| 电池容量 | 700mAh |") is None
    assert check_source(q, "| 输入电源 | DC 5V |\n| 供电接口 | DC 插座 |") is None
    assert check_source(q, sku="Q121/Q122") is None
    assert check_source(q, stale=True) is None


@pytest.mark.parametrize(
    ("medium", "value"),
    [
        ("a battery", "DC 3.7V 电池输入、USB Type-C DC 5V"),
        ("Grove", "USB Type-C、Grove"),
        ("USB", "USB Type‑C（DC 5V）、DC 3.3V 焊盘供电"),
        ("PoE", "PoE / DC 12V / DC 5V"),
    ],
)
def test_declared_option_returns_only_the_intact_printed_row(check_source, medium, value):
    result = check_source(f"Can I power Cedar Box from {medium}?", f"| 输入电源 | {value} |")
    assert result["outcome"] == "found"
    [row] = result["results"]
    assert row["review_required"] and row["type"] == "passage"
    assert row["snippet"] == f"| 输入电源 | {value} |"
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == 7
    assert not {"unit", "value", "matched_condition", "matched_keys"}.intersection(row)


def test_other_battery_field_never_supplies_an_input_rating(check_source):
    q = "能否用电池给 Cedar Box 供电？"
    assert check_source(q, "| 输入电源 | USB 5V |\n| 电池容量 | 1200mAh |") is None
    result = check_source(q, "| 输入电源 | 电池 / USB |\n| 电池容量 | 1200mAh |")
    [row] = result["results"]
    assert row["snippet"] == "| 输入电源 | 电池 / USB |"
    assert row["review_required"]


@pytest.mark.parametrize(
    ("q", "value"),
    [
        ("Can I power Cedar Box from PoE?", "由 Aux PoE-Controller 扩展接口供电"),
        ("Can I power Cedar Box from USB?", "Type-C"),
        ("Can I power Cedar Box from USB-C?", "USB 5V"),
        ("Can I power Cedar Box from USB?", "不支持 USB"),
        ("Can I power Cedar Box from USB?", "USB / DC 5V，需另购特定底座"),
        ("Can I power Cedar Box from USB?", "USB / 仅作数据接口"),
        ("Can I power Cedar Box from a battery?", "3.7V RTC 备用电池"),
        ("能否用电池组给 Cedar Box 供电？", "3.7V 电池供电"),
        ("How can I power Cedar Box via Grove?", "Grove 5V"),
        ("如何给 Cedar Box 使用电池供电？", "3.7V 电池供电"),
    ],
)
def test_no_connection_or_compatibility_inference(check_source, q, value):
    assert check_source(q, f"| 输入电源 | {value} |") is None
