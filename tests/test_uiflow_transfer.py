"""Unfamiliar classes with intentionally unrelated document titles."""

import sqlite3

import pytest

from kb import knowledge


@pytest.fixture
def index():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    yield db
    db.close()


def add(db, sid, text, **meta):
    asset = {
        "asset_id": sid,
        "doc_id": "d" + sid,
        "revision": 1,
        "collection": "uiflow2-docs",
        "role": "api_reference",
        "product": "UIFlow2",
        "subject": "Signal Suite",
        "family": "software",
        "locale": "en",
        "source_rev": "trial",
        "path_in_repo": sid + ".md",
        "path": sid + ".md",
        **meta,
    }
    source = f"# {asset['subject']}\n\n{text}\n"
    knowledge.publish(db, asset, knowledge.parse(asset, source.encode()))
    return asset


def search(db, docs, question):
    return knowledge.query(db, docs, {"q": f"UIFlow2 {question}", "limit": 3}, "search")["results"]


READ = "### `SignalProbe.get_voltage()`\n\nRead the voltage."


def test_owner_with_spaces_is_bound_to_the_whole_authorized_declaration(index):
    page = add(
        index,
        "sense",
        READ + "\n\n### `BackupProbe.get_voltage()`\n\nRead the voltage.",
    )
    other = add(index, "archive", READ.replace("voltage", "current"))
    for name in ("SignalProbe", "Signal Probe"):
        result = search(index, [page], f"{name} 怎么读取电压？")
        assert result and {r["heading"] for r in result} == {"SignalProbe.get_voltage()"}
        assert result[0]["citation"]["line_start"] == 5
        assert not search(index, [page], f"{name} 怎么写入电压？")
    assert not search(index, [other], "Signal Probe 怎么读取电压？")
    assert not search(index, [page, other], "Signal Probe 怎么读取电压？")


@pytest.mark.parametrize(
    "name",
    ["Signal probe", "Sign Al Probe", "Signal Probe V3", "Signal Probe Plus", "Signal Probe X47"],
)
def test_spelling_does_not_drop_case_or_versions(index, name):
    page = add(index, "sense", READ)
    assert not search(index, [page], f"{name} 怎么读取电压？")


def test_spelling_keeps_title_and_class_constraints(index):
    page = add(index, "sense", READ)
    manual = add(index, "manual", READ, role="example")
    separate = add(index, "board", READ, subject="Signal", family="unit")
    edition = add(
        index,
        "edition",
        READ.replace("SignalProbe", "SignalUnit"),
        subject="Signal Pro Unit",
        family="unit",
    )
    assert not search(index, [manual], "Signal Probe 怎么读取电压？")
    assert not search(index, [page, separate], "Signal Probe 怎么读取电压？")
    assert not search(index, [edition], "Signal Unit 怎么读取电压？")


def test_spelling_does_not_turn_body_mentions_into_owner_matches(index):
    prose = add(index, "prose", "### Alternative.get_voltage()\n\nCall SignalProbe.get_voltage().")
    assert not search(index, [prose], "Signal Probe 怎么读取电压？")


def test_acronym_and_hardware_subterm_in_a_spaced_owner(index):
    page = add(index, "sensor", READ.replace("SignalProbe", "ADCProbe"))
    bus = add(index, "bus", "## ADC", family="hardware", subject="ADC")
    result = search(index, [bus, page], "How do I read the voltage on ADC Probe?")
    assert result and {r["heading"] for r in result} == {"ADCProbe.get_voltage()"}
    assert not search(index, [page, bus], "Adc Probe 怎么读取电压？")
