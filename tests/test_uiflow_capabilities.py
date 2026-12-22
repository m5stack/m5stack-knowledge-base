"""A class mention alone cannot establish whether an operation is available."""

import sqlite3

import pytest

from kb import knowledge, uiflow
from tests.test_uiflow_transfer import add, search

REFERENCE = """### CompassUnit.get_voltage()

Read the voltage.

### CompassUnit.set_voltage(v)

Set the voltage.

### CompassUnit.get_temperature_limit()

Read the temperature limit."""


@pytest.fixture
def references():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    primary = add(db, "probe", REFERENCE, subject="CompassUnit", family="unit")
    sibling = add(db, "sibling", REFERENCE.replace("CompassUnit", "CompassProUnit"))
    sample = add(db, "sample", REFERENCE.replace("CompassUnit", "HiddenUnit"), role="example")
    hidden = add(db, "private", REFERENCE.replace("CompassUnit", "HiddenUnit"))
    try:
        yield db, [primary, sibling, sample], hidden
    finally:
        db.close()


@pytest.mark.parametrize(
    "question",
    [
        "CompassUnit 能自行预测潮汐吗？",
        "这个 CompassUnit 不能预测潮汐吗？",
        "CompassUnit 2.0 能预测潮汐吗？",
        "CompassUnit 可以 自动定位吗？",
        "CompassUnit能不能自动辨认植物？",
        "CompassUnit 具备路径规划能力吗？",
        "CompassUnit 可以绕开路障吗？",
        "Can CompassUnit predict the tide?",
        "Could CompassUnit distinguish different materials?",
        "Does CompassUnit recognize a collision?",
    ],
)
def test_unproved_capability_cannot_use_an_incidental_declaration(references, question):
    db, pages, _ = references
    assert not search(db, pages, question)
    assert not knowledge.query(db, pages, {"q": question}, "search")["results"]


@pytest.mark.parametrize(
    "phrase,leaf",
    [
        ("How may I read the voltage on CompassUnit?", "get_voltage"),
        ("May I set the voltage on CompassUnit?", "set_voltage"),
        ("Can CompassUnit read the voltage?", "get_voltage"),
        ("CompassUnit 可以设置电压吗？", "set_voltage"),
        ("CompassUnit 能不能读取电压？", "get_voltage"),
        ("CompassUnit 可不可以设置电压？", "set_voltage"),
    ],
)
def test_capability_still_requires_the_action_and_field(references, phrase, leaf):
    db, pages, _ = references
    assert uiflow.explicit("UIFlow2 " + phrase)
    rows = search(db, pages, phrase)
    assert rows and {r["heading"].partition("(")[0] for r in rows} == {"CompassUnit." + leaf}
    assert all(r["citation"]["asset_id"] == "probe" for r in rows)


@pytest.mark.parametrize(
    "phrase",
    [
        "How may I read the temperature on CompassUnit?",
        "May I read the current on CompassUnit?",
        "How may I set the temperature limit on CompassUnit?",
        "May I read the voltage on CompassUnit V2?",
        "CompassUnit 能不能读取温度？",
        "CompassUnit 可不可以设置温度阈值？",
        "CompassUnit 能不能不设置电压？",
    ],
)
def test_capability_must_not_guess_a_version_property_or_direction(references, phrase):
    db, pages, _ = references
    assert not search(db, pages, phrase)


def test_only_the_visible_class_declaration_establishes_an_api_owner(references):
    db, pages, hidden = references
    q = "UIFlow2 Can HiddenUnit predict the tide?"
    scope = {row["asset_id"]: row for row in pages}
    assert uiflow.operation_focus(db, scope, q) is None
    focus = uiflow.operation_focus(db, scope | {"private": hidden}, q)
    assert focus and not focus.pages
    assert uiflow.operation_focus(db, scope, q) is None


@pytest.mark.parametrize(
    "q",
    [
        "CompassUnit 能不能下载示例？",
        "CompassUnit 可以查到入门教程吗？",
        "CompassUnit 具有哪些规格？",
        "CompassUnit 能做哪些产品应用？",
        "CompassUnit 可以查到功能指南吗？",
        "CompassUnit 可以连接 12V 电源吗？",
        "Can CompassUnit run this example?",
        "May I download a manual for CompassUnit?",
        "How may I get a wiring diagram for CompassUnit?",
        "Can CoreS3 run a sample program?",
        "Can CoreS3 predict the tide?",
    ],
)
def test_other_topics_do_not_require_a_method(references, q):
    db, pages, _ = references
    query = "UIFlow2 " + q
    assert not uiflow.explicit(query)
    assert uiflow.operation_focus(db, {row["asset_id"]: row for row in pages}, query) is None


def test_capability_route_through_both_transports(store, admin, monkeypatch):
    from kb.app import create_app
    from kb.center import CENTER
    from kb.db import transaction
    from kb.worker import run
    from tests.test_center_api import item, tool
    from tests.test_lan import HOST, session
    from tests.test_models import seed

    api = "uiflow2-docs"
    seed(
        store,
        "# CompassUnit\n\n" + REFERENCE,
        collection=api,
        product="UIFlow2",
        family="unit",
        role="api_reference",
        locale="en",
        subject="CompassUnit",
    )
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (CENTER,))
    item(store, "zh_CN/uiflow2/first.md", "# CompassUnit 入门教程\n\nUIFlow2 示例程序。")
    assert run(store, once=True) == {"ready": 1}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{CENTER},{api}")
    with session(create_app(store)) as h:

        def ask(question, **opts):
            payload = dict(q="UIFlow2 " + question, limit=1, retrieval="local", **opts)
            http = h.post("/api/v1/search", json=payload).raise_for_status().json()
            assert http == tool(h, "search", **payload)
            return http

        for scope in ({}, {"collections": [api]}):
            for q in ("CompassUnit 能预测潮汐吗？", "Can CompassUnit predict tides?"):
                result = ask(q, **scope)
                assert result["outcome"] == "insufficient_evidence" and not result["results"]
            row = ask("How may I read the voltage on CompassUnit?", **scope)["results"][0]
            assert row["heading"] == "CompassUnit.get_voltage()"
            assert row["citation"]["collection"] == api
        guide = ask("CompassUnit 入门教程")["results"][0]
        assert guide["citation"]["collection"] == CENTER
