"""Call-order evidence must be in the same accessible Arduino snippet."""

import sqlite3
from contextlib import closing

import pytest

from kb import center_evidence, center_search, knowledge
from tests.test_center_search import page


@pytest.fixture()
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


def article(db, code, *, board="Orchid Plus SE", slug="demo", locale="en", **meta):
    return page(
        db,
        f"{locale}/arduino/{board.replace(' ', '_')}/{slug}.md",
        board,
        f"# {board}\n\n{code}",
        related_products=[board],
        **meta,
    )


def lookup(db, docs, q):
    return center_search.search(db, docs, q, 5)["results"]


@pytest.mark.parametrize(
    "locale, question, code",
    [
        ("en", "Which calls use buttons A and B?", "panel.BtnA.down();\npanel.BtnB.up();"),
        ("ja", "電源とディスプレイの呼び出す順番は？", "X.Power.on();\nX.Display.clear();"),
        ("zh_CN", "摄像头和触摸屏的调用顺序是什么？", "X.Touch.start();\nX.Camera.open();"),
        ("en", "Which method calls use the real-time clock and SD card?", "X.Rtc.set();\nSD.open();"),
        ("zh_CN", "惯性传感器和喇叭先调用哪个？", "X.Imu.update();\nX.Speaker.tone();"),
    ],
)
def test_pick_calls_over_links_and_mentions(db, locale, question, code):
    q = "Orchid Plus SE Arduino " + question
    source = article(db, code, locale=locale)
    other = article(db, code, board="Orchid Plus", locale=locale)
    hidden = article(db, code, slug="staff", collection="internal-docs", locale=locale)
    menu = article(db, question + "\n\n// " + code.replace("\n", " "), slug="menu", locale=locale)
    translated = article(db, code, locale="en" if locale != "en" else "zh_CN")
    assert center_search.intent(q)
    rows = lookup(db, [menu, other, hidden, translated, source], q)
    assert [r["citation"] for r in rows] == [knowledge._citation(a, 3, 4) for a in (source, translated)]
    assert all(r["review_required"] and r["snippet"] == code for r in rows)
    assert not lookup(db, [other, hidden], q)
    assert not lookup(db, [source], q + " version 8.3.4")
    assert not lookup(db, [source], q + " via /v3/stats")
    assert not lookup(db, [source], q + " uses ZZZ")
    assert not lookup(db, [source], q + " set_invalid_mode")


@pytest.mark.parametrize(
    "text",
    [
        "[Power](power) and [Speaker](speaker)",
        "X.Power.on(); // X.Speaker.start();",
        'X.Power.on(); log("X.Speaker.start();");',
        "/* X.Power.on();\nX.Speaker.start(); */",
        "X.LowPower.on(); X.Speaker.start();",
        "X.Power.on(); X.Speaker.active = true;",
    ],
)
def test_comments_strings_and_fields_cannot_establish_a_pair(text):
    assert not center_evidence.has_calls(text, {"power", "speaker"})


@pytest.mark.parametrize(
    "question",
    [
        "Compare speaker and microphone",
        "Which calls start the display?",
        "Which calls start the camera, speaker and microphone?",
        "Which calls start the speaker and PowerBank?",
    ],
)
def test_require_two_distinct_named_components_and_a_call_question(question):
    assert not center_evidence.call_pair(question)


def test_specific_method_takes_precedence_over_inferred_pair(db):
    source = article(db, "sensor.Power.start(); sensor.Display.begin();")
    q = "Orchid Plus SE Arduino call order for power and display"
    assert lookup(db, [source], q)
    assert not lookup(db, [source], q + " using sensor.Display.turnOff()")
    assert not center_search.intent("UIFlow2 sensor.Display.turnOff()")


def test_pair_request_cannot_fall_back_to_an_accessory_or_separate_articles(db):
    calls = "X.Power.start(); X.Display.begin();"
    device = article(db, calls, board="Board9", aliases=["K965"])
    keyboard = article(db, calls, board="Board9 Keyboard", aliases=["K966"])
    incomplete = [
        keyboard,
        article(db, "// " + calls, board="Board9", slug="menu"),
        article(db, "X.Power.start();", board="Board9", slug="power"),
        article(db, "X.Display.begin();", board="Board9", slug="display"),
    ]
    q = "Board9 Arduino call order for power and display"
    assert not lookup(db, incomplete, q)
    assert not lookup(db, [keyboard], q)
    for model, source in (("Board9", device), ("K965", device), ("K966", keyboard)):
        (row,) = lookup(db, [device, *incomplete], q.replace("Board9", model))
        assert row["citation"] == knowledge._citation(source, 3, 3)


def test_code_in_separate_sections_cannot_satisfy_call_order(db):
    source = article(db, "X.Touch.start();\n\n## Separate firmware\n\nX.Camera.enable();")
    assert not lookup(db, [source], "Orchid Plus SE Arduino touch and camera call sequence")
    assert lookup(db, [source], "Orchid Plus SE Arduino camera")


def test_hardware_revision_is_attached_to_its_own_name(db):
    calls = "X.Touch.start(); X.Power.begin();"
    source = article(db, calls, board="Module Lamp v2.3")
    other = [
        article(db, calls, board="Module Pump v2.3"),
        article(db, calls, board="Module Lamp v2.4"),
    ]
    task = "Arduino 触摸屏和电源的调用顺序"
    for q in ("Module Lamp v2.3 " + task, task + " Module Lamp v2.3"):
        assert not lookup(db, other, q)
        (row,) = lookup(db, [*other, source], q)
        assert row["citation"] == knowledge._citation(source, 3, 3)
