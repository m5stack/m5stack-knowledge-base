"""Only public tutorial actions should displace the default lookup."""

import sqlite3
from contextlib import closing

import pytest

from kb import center_search, knowledge
from tests.test_center_search import page


@pytest.fixture()
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


@pytest.mark.parametrize(
    "question",
    [
        "Which submenu unlocks the debug console?",
        "Which directory contains my recordings?",
        "What port do I enter in the browser?",
        "Where are my logs saved?",
        "What is the byte alignment for a UART transfer?",
        "What is the valid range of a field over Modbus?",
        "给小车重刷程序要用哪条线？",
        "切换到节能选项后会发生什么？",
        "照片存在哪个文件夹？",
        "端末の画面を開くにはどこをタップしますか？",
        "ブラウザから接続するポートは？",
        "エクスポートした画像の保存先は？",
        "Arduino でタグからデータを読むボタンは？",
        "どのボタンを押すと bin が追加されますか？",
    ],
)
def test_action_with_context(question):
    assert center_search.intent(question)


@pytest.mark.parametrize(
    "question",
    [
        "Which board options are available?",
        "Which firmware ships with this terminal?",
        "Which screen control pins are supported?",
        "What is the packing size of U997?",
        "What is the valid range of the U997 sensor?",
        "Where is my battery stored?",
        "Which folder has the mechanical file for this sensor?",
        "Where is the firmware saved?",
        "照片打印机的结构文件在哪个目录？",
        "摄像头结构文件在哪个文件夹？",
        "固件保存在哪个目录？",
        "Does this server support USB?",
        "终端兼容哪一种固件？",
        "串口电平取值范围是多少？",
        "这个板子有几个网络端口？",
        "本体の画面サイズと仕様は？",
        "M5.Sensor.read()",
        "UIFlow2 Board.screen.open()",
    ],
)
def test_no_action_or_hardware_specification(question):
    assert not center_search.intent(question)


def lookup(db, asset, question):
    return center_search.search(db, [asset], question, 3)["results"]


def test_network_context_is_distinct_from_a_named_interface(db):
    source = page(
        db,
        "en/guide/board9/web.md",
        "Camera web interface",
        "# Web\n\nUse a browser to reach the camera.\n\nThe camera uses port: 8123.",
    )
    q = "Which port opens the camera in a browser on the same LAN on Board9?"
    (row,) = lookup(db, source, q)
    assert row["citation"] == knowledge._citation(source, 5, 5)
    assert row["snippet"] == "The camera uses port: 8123."
    assert not lookup(db, source, q.replace("the same LAN", "the LAN adapter"))
    assert not lookup(db, source, q.replace("same LAN", "same VPN"))
    assert not lookup(db, source, q.replace("Board9", "Board9-A"))


@pytest.mark.parametrize(
    "question,expected,tag",
    [
        ("Board9 反馈模式要打开什么选项？", "启用反馈时设置 `ENABLE_LOW_POWER`。", "反馈"),
        ("Which fields in Board9 hold the updated pressure?", "int psi = gauge.pressure;", "pressure"),
        ("Board9 の湿度フィールドは？", "value = sensor->humidity; // 湿度", "湿度"),
    ],
)
def test_named_configuration_with_body_evidence(db, question, expected, tag):
    asset = page(
        db,
        "en/guide/board9/datalogger.md",
        "Board9",
        f"# Datalogger\n\nAbout {tag} and related {tag} examples."
        f"\n\n{expected}\n\nEnable `AN_UNRELATED_FEATURE`.",
    )
    (row,) = lookup(db, asset, question)
    assert row["citation"] == knowledge._citation(asset, 5, 5)
    assert row["snippet"] == expected.replace("`", "")
    assert not lookup(db, asset, question + " XYZ")
    assert not lookup(db, asset, question.replace("Board9", "Board9-B"))


def test_unrelated_menu_selection_does_not_override_the_requested_option(db):
    source = page(
        db,
        "en/guide/board9/logger.md",
        "Board9 logger",
        "# Board9 logger\n\n## Setup\n\nSelect the telemetry setting."
        "\n\n## Failed uploads\n\nArchive keeps failed uploads for later retries.",
    )
    q = "Which setting in the telemetry menu keeps failed uploads for later retries on Board9?"
    (row,) = lookup(db, source, q)
    assert row["citation"] == knowledge._citation(source, 9, 9)
    assert row["heading"] == "Failed uploads"
    assert row["snippet"] == "Archive keeps failed uploads for later retries."


@pytest.mark.parametrize(
    "suffix, spelling",
    [
        ("Plus SE", "+ SE"),
        ("Plus SE", "-Plus SE"),
        ("Plus SE", " Plus-SE"),
        ("Pro Lite", " Pro Lite"),
        ("Mini Adv", "_Mini‑Adv"),
    ],
)
def test_composite_model_suffix_survives_catalog_and_query_normalization(db, suffix, spelling):
    def edition(tag, name):
        return page(
            db,
            f"en/arduino/{tag}/monitor.md",
            name,
            "# Monitor\n\nConfigure the temperature monitor.",
            related_products=[name],
        )

    expected = edition("orchid_" + suffix.replace(" ", "_"), "Orchid-" + suffix)
    base = edition("orchid", "Orchid")
    first = suffix.split()[0]
    one = edition("orchid_" + first, "Orchid " + first)
    q = "Orchid" + spelling + " Arduino temperature monitor"
    others = [base, one]
    assert not center_search.search(db, others, q, 3)["results"]
    assert not center_search.rank_files(others, q)
    rows = center_search.search(db, [*others, expected], q, 3)["results"]
    assert [r["citation"] for r in rows] == [knowledge._citation(expected, 3, 3)]
    assert center_search.rank_files([expected, *others], q) == [expected]
    assert not lookup(db, expected, q + " orchid_mini")
    assert not lookup(db, expected, q + " read_status")
