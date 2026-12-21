"""Ground general power-input questions in a complete, authorized table entry."""

import sqlite3

import pytest

from kb import knowledge, literal
from kb.parsers import parse


@pytest.fixture
def indexed():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def publish(rows, sku="Q121"):
        page = {
            "asset_id": "one",
            "doc_id": "one",
            "product": "Cedar Box",
            "sku": sku,
            "revision": 1,
            "collection": "products-docs",
            "path": "static/zh_CN/unit/Cedar.md",
        }
        source = "# Cedar Box\n\n## 规格参数\n\n| 规格 | 参数 |\n| --- | --- |\n" + rows + "\n"
        knowledge.publish(db, page, parse(page, source.encode()))
        return db, page

    yield publish
    db.close()


@pytest.mark.parametrize(
    "q",
    [
        "How is Cedar Box powered?",
        "What power sources does Cedar Box support?",
        "Which ports supply power to Cedar Box?",
        "How do I power the Cedar Box?",
        "Cedar Box 有哪些供电接口？",
        "Cedar Box 通过什么口取电？",
        "Cedar Box 的供电方式有哪些？",
        "给 Cedar Box 供电要用什么接口？",
    ],
)
def test_original_row_keeps_every_method_and_rating(indexed, q):
    db, page = indexed("| 输入电源 | 电池 3.7V<br/> USB Type-C DC 5V |\n| 输出电源 | DC 9V |")
    result = knowledge.query(db, [page], {"q": q}, "search")
    assert result["outcome"] == "found"
    row = result["results"][0]
    assert row["type"] == "fact" and row["origin"] == "spec"
    assert row["attribute"] == "输入电源" and row["value"] == "电池 3.7V / USB Type-C DC 5V"
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == 7
    assert "matched_condition" not in row


@pytest.mark.parametrize(
    "q",
    [
        "Which ports can Cedar Box supply power to?",
        "Which ports are listed for Cedar Box?",
        "What is the output voltage of Cedar Box?",
        "What power sources does Cedar Box Pro support?",
        "How can I power Cedar Box with a battery?",
        "How can I power Cedar Box and Beech Box?",
        "Cedar Box 可以给哪些接口供电？",
        "Cedar Box 通过什么口给外设供电？",
        "Cedar Box 的接口有哪些？",
        "Cedar Box 用 USB 供电时的最大电流是多少？",
        "Cedar Box 在待机时可以用哪种方式供电？",
    ],
)
def test_preserve_direction_and_qualifiers(indexed, q):
    db, page = indexed("| 供电方式 | USB Type-C DC 5V |")
    rest = q.replace(page["product"], " ")
    assert literal.key(db, {"one": page}, rest, [], question=q) is None


@pytest.mark.parametrize(
    "rows",
    [
        "| 输入电源 | DC 5V |",
        "| 输入电源 | 5V @ 500mA |",
        "| 输出电源 | USB 5V |",
        "| 充电接口 | USB Type-C |",
        "| 输入电源 | 电池 |",
        "| 输入电源 | 无电池 |",
        "| 输入电源 | 参见 USB 章节 |",
        "| 供电方式 | 不支持 USB 供电 |",
        "| 供电方式 | USB |\n| 输入电源 | DC 12V |",
        "| 输入电源 | USB |\n| 输入电源 | Grove |",
    ],
)
def test_bare_rating_or_competing_entries_do_not_prove_a_port(indexed, rows):
    db, page = indexed(rows)
    q = "Which ports supply power to Cedar Box?"
    assert literal.key(db, {"one": page}, q.replace("Cedar Box", " "), [], question=q) is None


def test_no_sibling_or_stale_evidence(indexed):
    q = "How can I power Cedar Box?"
    for sku in ("Q121/Q122", "Q121"):
        db, page = indexed("| 供电接口 | USB Type-C |", sku)
        if sku == "Q121":
            db.execute("UPDATE extracted SET parser='obsolete'")
        assert literal.key(db, {"one": page}, "How can I power ?", [], question=q) is None


def test_battery_is_a_source_without_a_connector_claim(indexed):
    db, page = indexed("| 输入电源 | 3.7V 电池 |")
    query = "What power sources does Cedar Box support?"
    row = knowledge.query(db, [page], {"q": query}, "search")["results"][0]
    assert row["type"] == "fact" and row["value"] == "3.7V 电池"
