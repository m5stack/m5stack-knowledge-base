"""Conversational questions on synthetic, permission-scoped manuals."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from kb import catalog, center, center_search, knowledge, media, worker
from kb.db import advance, transaction
from tests import test_unified as mixed
from tests.test_center_api import item
from tests.test_center_search import page

site = mixed.site


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


@pytest.mark.parametrize(
    "question",
    [
        "How do I reboot Azalea?",
        "I turned on Azalea. Which button should I hold?",
        "My Azalea keeps rebooting after I press the button",
        "Azalea 按住按键没反应",
        "Azalea 搜到基站了，接下来按哪里？",
        "Azalea の電源を入れ直します。どのボタンを押したままにしますか？",
        "Azalea のキーを押しても応答しません",
    ],
)
def test_action_or_problem_still_needs_a_subject(question):
    assert center_search.task_request(question)
    assert not center_search.task_subject(question, [])


@pytest.mark.parametrize(
    "question",
    [
        "What type of switch does Azalea use?",
        "I have Azalea. Which display controller does it have?",
        "Which side has the power switch on Azalea?",
        "I have Azalea. How many buttons can I press together?",
        "Does Azalea hold a charge?",
        "What OS is running on Azalea?",
        "Is the output of Azalea open collector?",
        "Can I connect a screen to Azalea?",
        "How do I open the PCB drawing for Azalea?",
        "I cannot open the Azalea manual. Where is the PDF?",
        "How do I use M5.Display.clear() on Azalea?",
        "我在试 Azalea，开机时电流是多少？",
        "Azalea 已经开机，怎么在 UIFlow2 里判断按下事件？",
        "Azalea 已经连接，怎么打开原理图？",
        "Azalea 开机没反应，支持哪种电压？",
        "Azalea の電源ボタンの位置はどこですか？",
        "Azalea のボタンを押すとき、どのピンを使いますか？",
        "Azalea のボタンを押すとき、電圧はどうなりますか？",
        "Azalea 按下后，怎么确认管脚电平？",
        "I pressed the switch on Azalea. Which GPIO changes state?",
    ],
)
def test_hardware_api_and_artifact_questions_do_not_expand(question):
    assert not center_search.task_request(question)


@pytest.mark.parametrize("indexed", [False, True])
def test_title_must_confirm_owner_in_order_or_a_named_tool(indexed):
    q = "I have a Buttercup Sensor. Which button do I hold?"
    rows = []

    def add(title, family="guide", related=None):
        rows.append(
            {
                "collection": center.CENTER,
                "path": f"en/{family}/entry.md",
                "family": family,
                "related_products": related if related is not None else ["Buttercup Sensor"],
                "title": title,
            }
        )

    def matched(text):
        visible = catalog.CatalogView(rows) if indexed else rows
        return center_search.task_subject(text, visible)

    add("Buttercup Sensor", "protocol")
    add("Buttercup Sensor", "start")
    add("Buttercup Sensor", "download")
    add("Using a sensor on Buttercup")
    add("Buttercup Sensor Pro")
    add("Other hardware")
    assert not matched(q)
    add("Pairing the Buttercup Sensor")
    assert matched(q)
    assert not matched("I have DataStudio. Where do I add another profile?")
    add("DataStudio Client", related=[])
    assert matched("I use DataStudio Client. Where do I add another profile?")
    assert not matched("I use DataStudio Client7. Where do I add another profile?")


def test_only_a_visible_ready_tutorial_can_change_the_mixed_route(site, store):
    path = "en/guide/azalea/restart.md"
    text = "# Azalea\n\n## Power\n\nAfter connecting USB, hold the green button to restart.\n"
    q = "I connected Azalea to USB. Which button do I hold to restart?"
    assert not center_search.intent(q)
    item(store, path, text, related_products=["Azalea"])

    def ask(**kwargs):
        return mixed.ask(site, q=q, retrieval="local", **kwargs)

    assert ask()["retrieval"]["reason"] != "docs_center"
    assert worker.run(store, once=True)["ready"] == 1
    answer = ask()
    assert answer["retrieval"]["reason"] == "docs_center"
    row = answer["results"][0]
    cite = row["citation"]
    assert cite["path"] == "static/" + path
    assert cite["line_start"] == cite["line_end"] == 5
    assert row["snippet"] in text
    pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
    assert mixed.ask(site, read={**pin, "limit": 500})["read"]["text"] == text
    assert ask(collections=["products-docs"])["retrieval"]["reason"] != "docs_center"
    assert ask(filters={"locale": "zh_CN"})["retrieval"]["reason"] != "docs_center"
    with store.connect() as db, transaction(db):
        body = SimpleNamespace(q=q, filters={}, include_history=False)
        assert center.manual(store, db, [center.CENTER, "products-docs"], body) is None
        db.execute("UPDATE documents SET deleted_at=1 WHERE doc_id=?", (cite["doc_id"],))
        advance(db, collection=center.CENTER)
    assert ask()["retrieval"]["reason"] != "docs_center"


def test_api_release_question_does_not_borrow_a_legacy_tutorial(site, store):
    item(
        store,
        "zh_CN/guide/buttons.md",
        "# UIFlow1.0 按键教程\n\n使用 BtnA 连接按键，判断是否按下。\n",
    )
    assert worker.run(store, once=True)["ready"] == 1
    for q in ["UIFlow1.0 怎么判断 BtnA 是否按下", "UIFlow 2.5 Button.isPressed()"]:
        result = mixed.ask(site, q=q)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert mixed.ask(site, q="UIFlow1.0 按键教程")["results"]


def test_bus_in_an_unrelated_product_name_cannot_hide_a_warning(db):
    target = page(
        db,
        "en/guide/petal.md",
        "Unit Petal",
        "# Unit Petal\n\nNote: I2C fails when you attach the motor without external power.",
        related_products=["Unit Petal"],
    )
    other = page(
        db,
        "en/protocol/other.md",
        "Unit Bud I2C",
        "# Unit Bud I2C\n\nPower the other unit.",
        related_products=["Unit Bud I2C"],
    )
    missing = page(
        db,
        "en/guide/petal_motor.md",
        "Unit Petal motor",
        "# Unit Petal motor\n\nPower the motor externally.",
        related_products=["Unit Petal"],
    )
    q = "I2C on Unit Petal fails. Do I need motor power?"
    first = center_search.search(db, [target], q, 5)
    assert first["results"][0]["citation"] == knowledge._citation(target, 3, 3)
    assert center_search.search(db, [other, target], q, 5) == first
    assert not center_search.search(db, [missing, other], q, 5)["results"]
    assert not center_search.search(db, [target, other], "Unit Petal I2S fails", 5)["results"]


def test_confirm_accessory_and_host_inside_the_same_authorized_page(db):
    q = "My Unit Peony won't restart on Board8. Which reset button should I hold?"

    def manual(name, paragraph, **overrides):
        options = {"aliases": ["U970"], "related_products": ["Unit Peony"]}
        return page(
            db,
            f"en/arduino/{name}.md",
            "Unit Peony",
            "# Unit Peony\n\n" + paragraph,
            **(options | overrides),
        )

    right = manual("peony", "When using Board8, restart by holding the blue reset button.")
    other = [
        manual("board7", "Board8 has a reset button."),
        manual("unsupported", "Unit Peony is incompatible with Board8. Press the reset button."),
        manual("split", "Supported: Board8.\n\nHold the reset button."),
        manual("second", "Use the Board8 reset button.", aliases=["U970", "U971"]),
        manual("third", "Use the Board8 reset button.", related_products=["Unit Bud"]),
    ]
    assert not center_search.search(db, other, q, 5)["results"]
    result = center_search.search(db, [right, *other], q, 5)
    assert result["total"] == 1
    row = result["results"][0]
    assert row["citation"] == knowledge._citation(right, 3, 3)
    assert row["review_required"]
    assert not center_search.rank_files([right], q)
    assert not center_search.search(db, [right], q.replace("Board8", "Board8 Pro"), 5)["results"]


def test_fault_focus_prefers_a_documented_remedy_over_a_matching_code_comment(db):
    target = page(
        db,
        "en/arduino/azalea.md",
        "Azalea",
        "# Azalea\n\n## Operation\n\n"
        "```cpp\nwhile (true) { // if restart fails press reset\n}\n```\n\n"
        "Note: If restart fails, hold reset until the light flashes.",
        related_products=["Azalea"],
    )
    q = "I’m using Azalea. If restart fails, do I press reset while it is running?"
    result = center_search.search(db, [target], q, 1)
    assert result["results"][0]["snippet"].startswith("Note: If restart fails")
    words = center_search._query(q, [target]).words
    assert not words & {"if", "while", "m"}
    assert "while" in center_search._query("Azalea Arduino while loop example code", [target]).words


def test_equal_caption_cannot_displace_the_instruction(db):
    target = page(
        db,
        "en/guide/azalea.md",
        "Azalea",
        "# Azalea\n\nScanner preview as it appears on the screen after pairing:\n\n"
        "Open the scanner preview via the station dashboard in the administration console.",
        related_products=["Azalea"],
    )
    q = "I have an Azalea. How do I reach the scanner preview?"
    row = center_search.search(db, [target], q, 1)["results"][0]
    assert row["citation"] == knowledge._citation(target, 5, 5)


@pytest.mark.parametrize(
    "q",
    [
        "拍完照片怎么释放内存？",
        "放了一个图片控件，多久换一次图？",
        "I'm drawing pictures on the display. How do I refresh them?",
    ],
)
def test_image_processing_is_an_operation(q):
    assert media.image_task(q)
    assert not media.media_terms(q)
    assert not media.image_task("Azalea 的产品照片在哪？")
