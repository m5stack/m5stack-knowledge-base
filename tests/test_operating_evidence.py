"""Physical controls require evidence for the exact action and product edition."""

import pytest

from kb import center, center_search, knowledge, operating, worker
from kb.app import create_app
from kb.db import transaction
from tests import test_knowledge as local
from tests.test_center_api import item
from tests.test_lan import HOST, session
from tests.test_models import seed
from tests.test_unified import ask

db = local.db
POWER = (
    "# Magnolia7\n\n## 操作说明\n\n### 开关机说明\n\n"
    "- 单击顶部电源键：开机\n- 双击顶部电源键：关机\n- 按下侧面按钮：复位\n"
)


@pytest.mark.parametrize(
    "question",
    [
        "How do I turn off my Magnolia7?",
        "How do I turn Magnolia7 off?",
        "How to switch a Magnolia7 on and off?",
        "How can I power my Magnolia7 down?",
        "How can I shut down Magnolia7?",
        "How do I reset Magnolia7?",
        "What do I do to power on my Magnolia7?",
        "Which button should I press to turn off my Magnolia7?",
        "Magnolia7 怎样开机和关机",
        "请问 Magnolia7 怎么才能开机？",
        "Magnolia7 的开关机说明",
        "Magnolia7 关机按哪个键？",
        "我应该怎么把 Magnolia7 关机？",
        "Magnolia7 开关机分别按哪个键？",
        "Magnolia7 怎么复位？",
        "Magnolia7 の電源を切るには？",
        "Magnolia7 の電源の切り方は？",
        "Magnolia7 の電源を入れる方法は？",
    ],
)
def test_power_control_search_returns_the_instructions_not_a_title(db, question):
    page = local.add(db, POWER, model="Magnolia7")
    answer = local.ask(db, [page], question, limit=1)
    assert answer["total"] == 1 and answer["outcome"] == "found"
    row = answer["results"][0]
    assert row["type"] == "passage" and row["snippet"] == "\n".join(POWER.splitlines()[6:])
    assert (row["citation"]["line_start"], row["citation"]["line_end"]) == (7, 9)


@pytest.mark.parametrize(
    ("question", "body"),
    [
        ("怎样开机和关机", "- 单击电源键：开机"),
        ("How do I turn on", "- 关机：开机状态下双击电源键。"),
        ("How do I switch off", "- 开机：关机状态下单击电源键。"),
        ("如何复位", "- 关机：按下复位按键。"),
        ("如何开机", "关机后再接入 USB，然后按住按键进入下载模式。"),
        ("怎么关机", "长按电源键不能让设备关机。"),
        ("怎么关机", "关机：按下这个按钮无法关机。"),
        ("怎么关机", "切勿长按按键：关机。"),
        ("How do I turn off", "Do not press A to turn off."),
        ("怎么关机", "- 关机：暂无说明。\n- 开机：长按开关。"),
        ("怎么关机", "关机：暂无说明。长按开关进入下载模式。"),
        ("怎么关机", "开机：长按开关。备注：关机"),
        ("怎么关机", "- 关机：暂无说明。\n\n长按开关进入下载模式。"),
        ("How do I turn off", "Press A to turn off the speaker."),
        ("How do I turn off", "```cpp\n// Press A to turn off.\n```"),
        ("如何关机", "```cpp\n// 长按按键：关机\n```"),
        ("如何关机", "```text\n长按按键：关机\n```"),
        ("怎么关机", "关机\n\n## 进入下载模式\n\n长按电源键。"),
    ],
)
def test_no_partial_inverted_or_component_evidence(db, question, body):
    doc = local.add(db, "## 开关机说明\n\n" + body)
    answer = local.ask(db, [doc], question + " Scout7")
    assert answer["outcome"] == "insufficient_evidence" and not answer["results"]


@pytest.mark.parametrize("prefix", ["", "- "])
def test_operating_notes_bind_labels_across_adjacent_paragraphs_on_the_same_page(db, prefix):
    doc = local.add(
        db,
        f"## 开关机说明\n\n{prefix}**开机**\n\n单击蓝色按键。\n\n"
        f"{prefix}**关机**\n\n长按蓝色按键三秒。连接 USB 时不会断电。\n\n## 附件\n",
    )
    for q, lines in [("如何开机", (3, 5)), ("如何关机", (7, 9)), ("怎样开机和关机", (3, 9))]:
        row = local.ask(db, [doc], "Scout7 " + q, limit=1)["results"][0]
        assert (row["citation"]["line_start"], row["citation"]["line_end"]) == lines
        if "关机" in q:
            assert "连接 USB 时不会断电" in row["snippet"]


def test_edition_proof_cannot_be_borrowed_from_a_sibling_or_an_unrelated_alias(db):
    base = local.add(db, POWER, model="Magnolia7")
    pro = local.add(db, POWER.replace("双击", "长按"), "pro", "Magnolia7 Pro")
    for q, action in [("Magnolia7 怎么关机", "双击"), ("Magnolia7 Pro 怎么关机", "长按")]:
        result = local.ask(db, [base, pro], q)
        assert result["total"] == 1 and action in result["results"][0]["snippet"]
    assert not local.ask(db, [base], "Magnolia7 Pro 如何关机")["results"]
    assert not local.ask(db, [base], "Magnolia7 v88 如何关机")["results"]
    assert not local.ask(db, [pro], "Magnolia7 如何关机")["results"]
    unrelated = local.add(
        db,
        "## Power\n\nPress A to turn off.",
        "note",
        "Magnolia7",
        collection="notes",
        aliases=["Magnolia7 Beta"],
    )
    assert not local.ask(db, [base, unrelated], "How do I turn off Magnolia7 Beta?")["results"]


def test_unnumbered_model_must_not_resolve_to_the_only_visible_pro_variant(db):
    pro = local.add(db, POWER.replace("Magnolia7", "Magnolia Pro"), model="Magnolia Pro")
    assert not local.ask(db, [pro], "Magnolia 怎样关机")["results"]
    assert not local.ask(db, [pro], "How do I turn off my Magnolia?")["results"]


def test_pending_or_stale_does_not_authorize_a_unique_operating_page(db):
    page = local.add(db, POWER, model="Magnolia7", sku="X999")
    pending = local.doc("pending", "Magnolia7", sku="X998", availability="unavailable")
    q = "How do I turn off Magnolia7?"
    for pages in [[page, pending], [page | {"indexed_revision": 0}], [page | {"deleted": True}]]:
        assert not local.ask(db, pages, q)["results"]
    assert not knowledge.query(db, [page], {"q": q}, "search", members=[page, pending])["results"]
    assert local.ask(db, [page], "如何开机", filters={"sku": "X999"})["results"]
    assert not local.ask(db, [page], q, filters={"sku": "X998"})["results"]


def test_questions_without_a_target_cannot_choose_a_visible_product_by_default(db):
    pages = [local.add(db, POWER, model="Magnolia7")]
    for q in ["怎么关机", "How do I turn off?", "如何开机和关机？"]:
        assert not local.ask(db, pages, q)["results"]
        assert local.ask(db, pages, q, filters={"product": "Magnolia7"})["results"]


@pytest.mark.parametrize(
    "query",
    [
        "How do I turn off a Magnolia board?",
        "Can I power down my Redbud device?",
        "SunBoard 怎么开机？",
    ],
)
def test_unknown_devices_cannot_use_chips_or_other_products_as_operating_evidence(db, query):
    pages = [
        local.add(db, POWER, model="Olive"),
        local.add(
            db,
            "## Power\n\nTurn off a Magnolia board. Power down my Redbud device.",
            "m",
            "SV223",
            collection="datasheets",
        ),
    ]
    assert not local.ask(db, pages, query)["results"]


@pytest.mark.parametrize("source", ["notes", "uiflow2-docs"])
def test_non_product_search_keeps_its_own_evidence_when_no_product_catalog_is_visible(db, source):
    page = local.add(db, "## Reset\n\nReset controller.\n", collection=source)
    for q in ["reset", "Scout7 reset"]:
        rows = local.ask(db, [page], q)["results"]
        assert rows and all(row["citation"]["collection"] == source for row in rows)


def test_power_supply_qualifier_is_preserved_alongside_the_action(db):
    caveat = "（使用 USB 供电时无法关机）"
    page = local.add(db, "## 开关机说明\n\n关机：双击电源键" + caveat)
    row = local.ask(db, [page], "Scout7 怎么关机？")["results"][0]
    assert row["snippet"] == "关机：双击电源键" + caveat


@pytest.mark.parametrize("fence", ["", "```", "~~~"])
def test_documentation_only_can_cite_printed_instructions_but_not_code(db, fence):
    instruction = "Press A to turn off."
    text = f"{fence}text\n{instruction}\n{fence}" if fence else instruction
    page = local.add(
        db,
        f"# Magnolia7 power\n\n## Power\n\n{text}\n",
        model=None,
        collection="docs-center",
        family="guide",
        title="Magnolia7 power",
        locale="en",
        path="static/en/guide/magnolia7/power.md",
        related_products=["Magnolia7"],
    )
    result = center_search.search(db, [page], "How do I turn off Magnolia7?", 1)
    assert [row["snippet"] for row in result["results"]] == ([] if fence else [instruction])


@pytest.mark.parametrize(
    "question",
    [
        "How do I turn off the LED?",
        "How do I switch the speaker off?",
        "How do I turn off the speaker on my board?",
        "How do I turn on a web server?",
        "How do I reset to factory defaults?",
        "How do I reset it using Arduino?",
        "How do I reset the IMU?",
        "Which power button does it have?",
        "What is the power-on current?",
        "How do I power it off without pressing a key?",
        "Which button do I hold for five seconds to turn it off?",
        "如何在 UIFlow2 里调用 M5.Power.powerOff()？",
        "开机后如何进入下载模式？",
        "如何关机并重刷固件？",
        "怎样打开开机画面？",
        "开机电流是多少？",
        "关机后怎么唤醒？",
        "哪个键长按 6 秒能关机？",
        "按住电源键无法开机怎么办？",
        "復元のためにリセットするには？",
        "電源を切る前にデータを保存するには？",
    ],
)
def test_other_requests_are_not_reduced_to_a_power_action(question):
    assert operating.request(question) is None


def test_product_and_tutorial_routes_are_separate_with_real_http_mcp_and_readback(
    store, admin, monkeypatch
):
    seed(store, POWER, product="Magnolia7", source_rev="d" * 40)
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (center.CENTER,))
    item(
        store,
        "en/arduino/magnolia7/mic.md",
        "# Magnolia7 microphone\n\n## Power\n\nPress A to turn off the speaker.\n",
        related_products=["Magnolia7"],
    )
    item(
        store,
        "zh_CN/guide/magnolia7/program.md",
        "# Magnolia7 烧录教程\n\n## 进入下载模式\n\n长按旁边按钮进入下载模式。\n",
        related_products=["Magnolia7"],
    )
    item(
        store,
        "en/guide/magnolia7/power.md",
        "# Magnolia7 power\n\n## Power\n\n```text\nPress A to turn off.\n```\n",
        related_products=["Magnolia7"],
    )
    assert worker.run(store, once=True)["ready"] == 3
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{center.CENTER}")
    with session(create_app(store)) as client:
        q = "How do I turn off my Magnolia7?"
        for text in [q, "Magnolia7 怎样开机和关机"]:
            answer = ask(client, q=text, retrieval="local", context_chars=500)
            row = answer["results"][0]
            cite = row["citation"]
            assert cite["collection"] == "products-docs" and cite["source_rev"] == "d" * 40
            assert row["snippet"] in row["context"]["text"] == POWER
            pin = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
            assert ask(client, read={**pin, "limit": 500})["read"]["text"] == POWER
        restricted = ask(client, q=q, collections=[center.CENTER])
        assert not restricted["results"] and restricted["retrieval"]["reason"] == "docs_center"
        for text, filters in [
            (q, {"kind": "document"}),
            ("How do I turn off?", {"product": "Magnolia7"}),
        ]:
            product = ask(client, q=text, filters=filters)
            assert product["results"][0]["citation"]["collection"] == "products-docs"
        assert not ask(client, q=q, filters={"hardware_version": "v9"})["results"]
        for text in ["Magnolia7 如何进入下载模式？", "How do I turn off the speaker on Magnolia7?"]:
            assert ask(client, q=text)["retrieval"]["reason"] == "docs_center"
    monkeypatch.setenv("KB_LAN_COLLECTIONS", center.CENTER)
    with session(create_app(store)) as client:
        assert not ask(client, q="How do I turn off my Magnolia7?")["results"]


def test_employee_guide_cannot_answer_an_unrelated_device_action_or_lose_explicit_scope(
    store, admin, monkeypatch
):
    from kb import portal
    from tests.test_unified import publish_docs

    seed(store, "# Unit Delta\n\n## 规格参数\n\n绿色外壳", product="Unit Delta")
    publish_docs(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{center.INTERNAL},{center.CENTER}")
    monkeypatch.setattr(portal, "preferred", lambda *args, **kwargs: True)
    with session(create_app(store)) as client:
        q = "Unit Delta 怎样开机和关机？"
        result = ask(client, q=q)
        assert not result["results"]
        assert result["retrieval"]["reason"] != "internal_docs"
        assert (
            ask(client, q=q, filters={"source": center.INTERNAL})["retrieval"]["reason"]
            == "internal_docs"
        )
        assert ask(client, q="Orbit 如何安装？")["retrieval"]["reason"] == "internal_docs"
