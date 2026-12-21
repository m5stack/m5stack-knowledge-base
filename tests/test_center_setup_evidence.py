"""Public guide discovery and quote boundaries, using synthetic source documents."""

import sqlite3
from contextlib import closing

import pytest

from kb import center_search, knowledge


def lookup(query, title, body, *, family="guide", owners=(), visible=True):
    doc = {
        "collection": "docs-center",
        "doc_id": "guide",
        "asset_id": "edition",
        "revision": 1,
        "path": f"en/{family}/sample.md",
        "title": title,
        "family": family,
        "locale": "en",
        "related_products": owners,
    }
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        text = f"# {title}\n\n{body}"
        knowledge.publish(db, doc, knowledge.parse(doc, text.encode()))
        result = center_search.search(db, [doc] if visible else [], query, 5)
    return result["results"]


def test_tool_and_ide_can_meet_in_an_installation_step():
    q = "How do I install M5GFX from the Arduino library manager?"
    title = "Arduino library manager"
    step = "Open the Arduino library manager and install M5GFX."
    rows = lookup(q, title, step, family="arduino")
    assert rows[0]["snippet"] == step and rows[0]["review_required"]
    assert not lookup(q, title, step, family="arduino", visible=False)
    assert not lookup(q, title, step, family="arduino", owners=["Board9"])
    assert not lookup(q + " On Board8?", title, step, family="arduino")
    assert not lookup(q + " Without Internet?", title, step, family="arduino")


@pytest.mark.parametrize(
    "body",
    [
        "Do not install M5GFX in the Arduino library manager.",
        "Install the library manager.\n\nSee also M5GFX.",
        "## M5GFX\n\nInstall a different library.",
    ],
)
def test_a_dependency_link_or_denial_is_not_an_installation_step(body):
    q = "How do I install M5GFX from the Arduino library manager?"
    assert not lookup(q, "Arduino library manager", body, family="arduino")


def test_an_explicit_pair_must_be_proven_in_one_neutral_passage():
    q = "How can I use SilverFlash on Board7 or Board8?"
    title = "SilverFlash"
    proof = "SilverFlash can program Board8 or Board7 with this cable."
    rows = lookup(q, title, proof)
    assert rows[0]["review_required"] and rows[0]["snippet"] == proof
    assert not lookup(q, title, proof, owners=["Board9"])
    assert not lookup(q, title, proof, visible=False)
    assert not lookup(q + " With Bluetooth?", title, proof)
    assert not lookup("Board7 或 Board8 如何用 SilverFlash 蓝牙烧录？", title, proof)
    assert not lookup("Board7 または Board8 で SilverFlash を無線利用できますか？", title, proof)
    assert not lookup(q.replace("or", "and"), title, proof)
    assert not lookup(q, title, "SilverFlash cannot program Board8 or Board7.")
    assert not lookup(q, title, "SilverFlash uses Board7.\n\nBoard8 is supported by another tool.")
    assert not lookup(q, title, "SilverFlash reads Board7 while Board8 is off.")
    assert not lookup(q, title, "SilverFlash setup.\n\nConnect Board7 or Board8.")


def test_model_number_is_mandatory_even_if_family_and_task_match():
    title = "Beacon-3621 Card configuration"
    text = "Use the Beacon-3621 Card configuration wizard."
    q = "How do I configure the Beacon-3621 Card?"
    assert lookup(q, title, text)
    assert lookup(q, title, text, owners=["Beacon-3621 Card"])
    assert not lookup(q.replace("3621", "6321"), title, text)
    assert not lookup(q.replace("3621", "6321"), title, text, owners=["Beacon-3621 Card"])


def test_a_roman_edition_does_not_fall_back_to_a_different_sibling():
    title = "Unit Beacon-IV setup"
    step = "Set up Unit Beacon-IV following the wizard in appendix IX."
    owners = ["Unit Beacon", "Unit Beacon-Ⅳ"]
    assert lookup("Unit Beacon-IV setup", title, step, owners=owners)
    assert not lookup("Unit Beacon-IX setup", title, step, owners=owners)
    assert not lookup("Unit Beacon-Ⅸ setup", title, step, owners=owners)


def test_requested_package_must_be_the_whole_package():
    q = "How do I install sample-tool-bundle-lite?"
    title = "Sample tool bundle"
    cmd = "apt install sample-tool-bundle-lite"
    rows = lookup(q, title, cmd)
    assert rows[0]["snippet"] == cmd
    assert not lookup(q, title, cmd + "-extended")
    assert not lookup(q, title, cmd.replace("lite", "large"))
    assert not lookup(q, title, cmd.replace("tool-bundle", "bundle-tool"))


def test_command_before_follow_up_and_defaults_before_changes():
    cmd = "sudo apt install atlas-tools"
    setup = "atlas tools install"
    body = f"## Install Atlas Tools\n\n{cmd}\n\n## Initialize Atlas Tools\n\n{setup}"
    rows = lookup("How do I install Atlas Tools?", "Atlas Tools", body)
    assert rows[0]["snippet"] == cmd
    followup = "What command do I use to initialize Atlas Tools after I install it?"
    assert lookup(followup, "Atlas Tools", body)[0]["snippet"] == setup
    q = "What are the default UART pins for Board8?"
    pins = "Board8 factory settings use UART pins P1 and P2."
    changed = "Board8 uses UART pins P3 and P4 after switching the UART pins."
    rows = lookup(q, "Serial settings", f"{pins}\n\n{changed}")
    assert rows[0]["snippet"] == pins
