"""Use separate synthetic manuals, including a plausible but wrong cross-reference."""

import sqlite3
from dataclasses import replace

import httpx
import pytest

from kb import knowledge, models, portal, vectors, worker
from kb.app import create_app
from kb.center import INTERNAL
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_lan import HOST, session
from tests.test_models import seed, settings
from tests.test_portal_search import add
from tests.test_semantic import Probe
from tests.test_unified import SPEC, ask

GUIDES = [
    ("材料测试中心", ["材料测试中心"], "在 Agent 排产中心查看排产中心的说明和使用教程。"),
    ("在 Agent 排产中心管理工期", ["Agent 排产中心"], "登录后打开工作日历，添加排产计划。"),
    ("工具分享教程", ["Skill", "Hub", "Box", "Skill Box"], "登录后选择共享工具。"),
    ("进度跟踪", ["WorkDeck"], "在工作区打开任务。"),
    ("用星辰协作处理日程", ["星辰协作", "星协", "WeDesk"], "登录后在日历中安排会议。"),
    ("资源库", ["OpenDeskUI"], "在资源列表中选择记录。"),
    ("工艺预览", ["工艺模拟器"], "打开预览工作区。"),
]
NAMES = [
    ("Agent 排产中心", 1),
    ("Agent排产中心", 1),
    ("排产中心", 1),
    ("Skill Box", 2),
    ("skillbox", 2),
    ("Work Deck", 3),
    ("We Desk", 4),
    ("星协", 4),
    ("星辰协作", 4),
    ("Open Desk UI", 5),
    ("工艺模拟器", 6),
]


@pytest.fixture
def manuals():
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        docs = [
            add(db, f"manual-{i}.md", name, content, aliases=aliases)
            for i, (name, aliases, content) in enumerate(GUIDES)
        ]
        yield db, docs
    db.close()


@pytest.mark.parametrize(("name", "owner"), NAMES)
def test_complete_label_beats_incidental_mention_for_navigation(manuals, name, owner):
    db, docs = manuals
    for question in (name, f"如何使用 {name}？", f"{name} 的接入说明", f"How do I use {name}?"):
        assert portal.preferred(docs, question)
        assert portal.rank_files(docs, question)[0] == docs[owner]
        first = portal.search(db, docs, question, 1)["results"][0]
        assert first["citation"]["asset_id"] == docs[owner]["asset_id"]


def test_alias_requires_one_visible_declaration_in_the_current_revision(manuals):
    db, docs = manuals
    index = portal.DocumentIndex()
    for name, owner in NAMES:
        q = f"Magnolia 在 {name} 中显示的重量是多少"
        assert portal.mentions_service(docs, q)
        assert portal.preferred(docs, name, index=index)
        limited = [doc for doc in docs if doc != docs[owner]]
        assert not portal.mentions_service(limited, q)
    separate = [dict(docs[2], aliases=["Skill", "Box"])]
    assert not portal.preferred(separate, "Skill Box", index=index)
    assert not portal.mentions_service(separate, "Skill Box")
    assert not portal.mentions_service([dict(docs[4], aliases=["星辰协作"])], "星协")
    assert not portal.mentions_service([dict(docs[2], collection="products-docs")], "Skill Box")
    assert not portal.search(db, separate, "SkillBox", 1, index=index)["results"]


@pytest.mark.parametrize(("name", "owner"), [("星协", 4), ("Skill Box", 2), ("排产中心", 1)])
def test_short_names_require_the_action_and_subject_together(manuals, name, owner):
    db, docs = manuals
    elsewhere = add(db, "login.md", "登录后怎么配置日历", "登录后打开日历，在管理台中配置日历。")
    guides = [elsewhere, *docs]
    q = f"{name} 怎么登录"
    assert portal.preferred(guides, q)
    rows = portal.search(db, guides, q, 10)["results"]
    assert all(row["citation"]["asset_id"] != elsewhere["asset_id"] for row in rows)
    assert rows[0]["citation"]["asset_id"] == docs[owner]["asset_id"]
    assert "登录" in rows[0]["snippet"]


@pytest.mark.parametrize("client", ["OrbitCLI", "WorkDeck"])
def test_cross_service_task_is_only_a_lead_and_never_inherits_account_details(manuals, client):
    db, docs = manuals
    guide = add(
        db,
        "mail.md",
        f"在 {client} 中发送项目报告",
        f"打开 {client}，选择已归档的项目报告，再发送给主管。登录 {client}，选择配置面板。",
    )
    docs = [*docs, guide]
    simple = portal.search(db, docs, f"在 {client} 中如何发送项目报告", 4)["results"]
    assert simple and not simple[0].get("review_required")
    q = f"怎么把星协的项目报告发到 {client}？"
    partial = portal.search(db, docs, q, 4)["results"]
    assert partial and partial[0]["citation"]["asset_id"] == guide["asset_id"]
    assert partial[0]["review_required"]
    for action in ("登录", "配置"):
        q = f"星协的 {client} 怎么{action}？"
        assert not portal.search(db, docs, q, 4)["results"]
        assert not portal.rank_files(docs, q)
    paired = add(
        db,
        "paired.md",
        f"星辰协作与 {client} 互通步骤",
        f"使用星协的项目报告时，打开 {client} 并发送项目报告。",
    )
    rows = portal.search(db, [*docs, paired], f"星辰协作和 {client} 之间如何发送项目报告？", 4)
    direct = [r for r in rows["results"] if r["citation"]["asset_id"] == paired["asset_id"]]
    assert direct and not direct[0].get("review_required")


def test_shared_words_and_product_names_do_not_establish_a_service(manuals):
    _, docs = manuals
    docs = [*docs, dict(docs[0], aliases=["Hub Mini", "API Hub", "M5Stack"])]
    for name in ("API", "Hub", "Skill", "Hub Mini", "API Hub", "CoreS3", "M5Stack", "Skill Boxer"):
        assert not portal.preferred(docs, name)
        assert not portal.mentions_service(docs, name)
    for name, _ in NAMES:
        assert not portal.preferred(docs, f"CoreS3 在 {name} 中显示的电压是多少？")


def test_skill_with_an_action_can_find_instructions_without_a_named_client(manuals):
    db, docs = manuals
    guide = add(db, "install.md", "下载和安装 Skill", "安装 Skill 时先打开管理菜单。")
    assets = [*docs, guide]
    assert not portal.preferred(assets, "Skill")
    assert portal.preferred(assets, "Skill 怎么用？")
    for q in ("怎么安装 Skill？", "How do I install a skill?"):
        assert portal.preferred(assets, q)
        first = portal.search(db, assets, q, 3)["results"][0]
        assert first["citation"]["asset_id"] == guide["asset_id"]


def test_declared_short_name_can_find_a_reference_under_the_full_name(manuals):
    db, docs = manuals
    guide = add(db, "project.md", "整理项目报告", "使用星辰协作整理项目报告并发送给同事。")
    wrong = add(db, "other.md", "发布项目报告", "先整理项目报告，然后发给主管。")
    assets = [*docs, guide, wrong]
    full = portal.search(db, assets, "怎么使用星辰协作整理项目报告？", 5)["results"]
    short = portal.search(db, assets, "怎么使用星协整理项目报告？", 5)["results"]
    assert full and full[0]["citation"]["asset_id"] == guide["asset_id"]
    assert [r["citation"] for r in short] == [r["citation"] for r in full]
    assert not any(r["citation"]["asset_id"] == wrong["asset_id"] for r in short)
    assert not portal.mentions_service([guide, wrong], "怎么使用星协整理项目报告？")


def test_shared_or_undeclared_shorthand_never_selects_a_long_form(manuals):
    _, docs = manuals
    other = dict(docs[0], title="星图协同", aliases=["星图协同", "星协"])
    for visible in ([docs[4], other], [dict(docs[4], aliases=["星辰协作"])]):
        query = portal._Query(visible, "用星协更新项目")
        assert "星辰" not in query.words and "星图" not in query.words
        assert not set(query.services.values()) & {"星辰协作", "星图协同"}


@pytest.mark.parametrize("label", ["CoreDepot2", "M5Lab2", "TabDiagnostics2", "CoreS3", "A371"])
def test_declared_service_label_cannot_be_cleared_by_board_spelling(manuals, label):
    _, docs = manuals
    visible = [dict(docs[0], aliases=[label])]
    assert portal.mentions_service(visible, "Magnolia 在 " + label + " 中显示的电压是多少？")
    assert not portal.mentions_service(docs, "Magnolia 在 " + label + " 中显示的电压是多少？")


def test_mixed_product_filter_checks_authorized_aliases_before_models(
    store, admin, tmp_path, monkeypatch
):
    seed(store, SPEC, product="Magnolia")
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (INTERNAL,))
        for i, (title, aliases, content) in enumerate(GUIDES):
            if i == 0:
                aliases = [*aliases, "CoreDepot2"]
            path = f"Orbit/manual-{i}.md"
            meta = {
                "source": INTERNAL,
                "repo": INTERNAL,
                "source_rev": "a" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "family": "Orbit",
                "title": title,
                "aliases": aliases,
                "locale": "zh_CN",
                "role": "guide",
            }
            data = f"# {title}\n\n{content}".encode()
            publish(db, INTERNAL, f"guide-{i}", meta, stage(store, path, data))
    assert worker.run(store, once=True)["ready"] == len(GUIDES)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{INTERNAL}")
    probe = Probe()
    runtime = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    assert vectors.refresh(store, runtime)["embedded"]
    probe.requests.clear()
    scope = {"collections": ["products-docs"], "retrieval": "semantic"}
    with session(create_app(replace(store, models=runtime))) as client:
        for name, owner in NAMES:
            guide = ask(client, q=f"如何使用 {name}？")
            assert guide["retrieval"]["reason"] == "internal_docs"
            assert guide["results"][0]["citation"]["path"] == f"doc/Orbit/manual-{owner}.md"
            q = f"Magnolia 在 {name} 中显示的重量是多少"
            answer = ask(client, q=q, **scope)
            assert not probe.requests
            assert answer["retrieval"]["reason"] == "input_policy"
            assert all(r["citation"]["collection"] == "products-docs" for r in answer["results"])
        guarded = ask(client, q="Magnolia 在 CoreDepot2 中显示的重量是多少", **scope)
        assert not probe.requests
        assert guarded["retrieval"]["reason"] == "input_policy"
        ask(client, q="Magnolia 含包装的重量是多少", **scope)
        assert probe.requests
