"""Bilingual product and embedded-component purpose questions, without a live catalog."""

import sqlite3
from types import SimpleNamespace

import pytest

from kb import knowledge, product_pages
from kb.parsers import parse


@pytest.fixture
def lookup():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def run(q, description, *, sku="R529", printed=None, siblings=(), stale=False):
        pages = {}
        for owner, code, printed_codes, text in [
            ("Acorn Board", sku, printed or sku, description),
            *siblings,
        ]:
            page = {
                "asset_id": code,
                "doc_id": code,
                "revision": 1,
                "collection": "products-docs",
                "path": f"static/zh_CN/unit/{code}.md",
                "product": owner,
                "sku": code,
            }
            pages[code] = page
            source = (
                f'# {owner}\n\n<span class="product-sku">SKU:{printed_codes}</span>\n\n'
                f"## 描述\n\n{text}\n"
            )
            knowledge.publish(db, page, parse(page, source.encode()))
        if stale:
            db.execute("UPDATE extracted SET parser='obsolete'")
        target = product_pages.request(q)
        if target:
            body = SimpleNamespace(q=q, filters={}, limit=4)
            return product_pages.lookup(db, pages, target, body)

    yield run
    db.close()


@pytest.mark.parametrize(
    "q",
    [
        "请问 Acorn Board 是做什么用的？",
        "Acorn Board 能拿来做什么？",
        "What is the purpose of the Acorn Board?",
        "What is R529 designed for?",
        "What does Acorn Board do?",
        "What can I use Acorn Board for?",
    ],
)
def test_whole_product_purpose_returns_its_description(lookup, q):
    answer = "Acorn Board 是一款光照采集模块。"
    row = lookup(q, answer)["results"][0]
    assert row["snippet"] == answer and row["citation"]["line_start"] == 7


@pytest.mark.parametrize(
    ("q", "source"),
    [
        ("Acorn Board 上的 KA728 有什么用？", "内置 **KA728** 电平转换芯片。"),
        ("What role does KA728 play in Acorn Board?", "板载信号放大芯片 KA728。"),
        ("What does the KA728 do on R529?", "The KA728 is a motor driver."),
        ("Acorn Board 中 KA728 的作用是什么？", "RTC 采用 KA728，能设定定时唤醒。"),
        (
            "What does the KA728 sensor in Acorn Board measure?",
            "内置 KA728 温湿度传感器和 BA929 气压传感器。",
        ),
        ("Acorn Board 上的 KA728 是测什么的？", "集成 KA728，提供完整的血氧和心率传感器解决方案。"),
    ],
)
def test_exact_component_and_role_in_one_attested_passage(lookup, q, source):
    result = lookup(q, "Acorn Board 是通用采集板。\n\n" + source)
    assert result["outcome"] == "found" and result["total"] == 1
    row = result["results"][0]
    assert row["type"] == "passage" and row["review_required"]
    assert row["snippet"] == source.replace("**", "")
    assert row["citation"]["asset_id"] == "R529"
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == 9


@pytest.mark.parametrize(
    "source",
    [
        "使用 KA728A 电平转换芯片。",
        "使用 KA728-B 电平转换芯片。",
        "内置 KA728.2 电平转换芯片。",
        "采用 KA728。另有气压传感器。",
        "采用 KA728 和 BA929 气压传感器。",
        "传感器旁预留 KA728 焊盘。",
        "KA728 连接外部温度传感器。",
        "不搭载 KA728 温湿度传感器。",
        "上一代搭载 KA728 温湿度传感器。",
        "可外接 KA728 光照传感器。",
        "The external KA728 sensor is optional.",
        "KA728\n\n## 版本记录\n\n以前采用 KA728 光照传感器。",
        "KA728 -> GPIO12",
        "KA728 升级为新版本。",
        "支持兼容 KA728，提供完整的压力传感器方案。",
        "板上另有温度传感器，[资料](https://example.invalid/KA728)。",
    ],
)
def test_reject_unproven_association(lookup, source):
    assert not lookup("Acorn Board 中的 KA728 有什么用途？", source)


@pytest.mark.parametrize(
    "q",
    [
        "What does the KA728 sensor on Acorn Board measure?",
        "What does KA728 do on Acorn Board Pro?",
        "What does KA728 do in Acorn Board and Ash Box?",
        "Acorn Board 的 KA728 工作电压是多少？",
        "Acorn Board 上的 KA728 在睡眠时有什么作用？",
        "Acorn Board 的 KA728 兼容哪些型号？",
        "What does Acorn Board do at 48 V?",
        "Acorn Board 的 GPIO12 有什么用？",
        "Acorn Board 上的 RS485 有什么用？",
    ],
)
def test_qualifiers_and_technical_questions_are_not_purpose(lookup, q):
    assert not lookup(
        q, "板载 KA728 电平转换芯片和 BA929 湿度传感器。另有 GPIO12 控制器、RS485 收发器。"
    )


def test_other_page_or_unconfirmed_edition_is_no_proof(lookup):
    q = "What does KA728 do in Acorn Board?"
    text = "板载 KA728 电平转换芯片。"
    assert not lookup(q, "支持串行通信。", siblings=[("Ash Box", "R530", "R530", text)])
    assert not lookup(q, text, printed="R529 / R530")
    assert not lookup(q, text, sku="R529/R530")
    assert not lookup(q, text, siblings=[("KA728", "R540", "R540", "另一款独立产品。")])
    assert not lookup(q, text, stale=True)


@pytest.mark.parametrize(
    "source",
    [
        "将上一代使用的 KA728 替换为 BA929 温湿度传感器。",
        "BA929 是 KA728 光照传感器的升级版。",
        "BA929 是 KA728 温湿度传感器的升级版本。",
        "The KA728 was replaced by the BA929 sensor.",
    ],
)
def test_replacement_keeps_the_comparison_without_asserting_its_premise(lookup, source):
    result = lookup("What does KA728 do on Acorn Board?", source)
    assert result["outcome"] == "insufficient_evidence" and not result["results"]
    row = result["identification"][0]
    assert row["review_required"] and row["snippet"] == source
    assert row["citation"]["line_start"] == 7
    current = lookup("What does BA929 do on Acorn Board?", source)
    assert not current or current["outcome"] != "insufficient_evidence"


@pytest.mark.parametrize("separator", ["", "\n\n"])
@pytest.mark.parametrize(
    ("initial", "notice"),
    [
        ("KA728 是温湿度传感器。", "本版将 KA728 替换为 BA929。"),
        ("板上集成 KA728 电平转换芯片。", "KA728 已被 BA929 取代。"),
        ("The KA728 is a sensor. ", "The KA728 was replaced by the BA929."),
        ("The KA728 is a motor driver. ", "This revision replaces KA728 with BA929."),
    ],
)
def test_later_replacement_takes_precedence_over_a_generic_role(lookup, separator, initial, notice):
    a = lookup("What does KA728 do on Acorn Board?", initial + separator + notice)
    assert a["outcome"] == "insufficient_evidence" and not a["results"]
    row = a["identification"][0]
    assert row["review_required"] and notice in row["snippet"]
    assert row["citation"]["line_start"] == (9 if separator else 7)


@pytest.mark.parametrize(
    "notice",
    [
        "本版将 KA728-L 替换为 BA929。",
        "KA728 was not replaced by BA929.",
        "This revision replaces BA929 with KA728.",
        "可将 KA728 替换为 BA929。",
        "仅在其他系列使用 BA929。",
    ],
)
def test_other_editions_or_optional_changes_do_not_cancel_a_supported_role(lookup, notice):
    a = lookup("What does KA728 do on Acorn Board?", "KA728 是电平转换芯片。\n\n" + notice)
    assert a["outcome"] == "found"
    assert a["results"][0]["citation"]["line_start"] == 7
