"""An agent can ask how to verify a citation or ask for the device fact itself."""

import pytest
from fastapi import HTTPException

from kb import access, db, importer, lan, portal, semantic, unified, worker
from kb.retrieval import UnifiedQuery

STAFF = portal.COLLECTION
CHIPS = "component-notes"
GUIDE = """# 企业知识库的 Agent 和 MCP 操作

## 核对 ZX840 的模式和原表行

先回读原表，再核对模式和原表行。ZX840 示例使用普通模式和 0x03。

## 同一文件与结构件

不同版本的结构件先核对文件名。`shared_asset_hash=true` 表示多条记录的内容相同。另一个字段 `event_code` 与芯片符号同名。

## 多个 SKU 共用产品页时如何选图

从共用产品页筛选图纸时，按 SKU 和图例核对。读取 `files.next_page` 继续浏览。

## 用 search 回读项目附件

MCP 用 `source_citation` 定位项目附件，再用 `read` 回读原文。Agent 可取对应引用。
"""
TABLE = """# ZX840 寄存器

## 普通模式

| 模式 | 地址 | 属性 |
| --- | --- | --- |
| 普通模式 Work mode | 0x03 · EVENT_CODE | RO |
"""


@pytest.fixture(scope="module")
def lookup_store(tmp_path_factory):
    root = tmp_path_factory.mktemp("lookup")
    store = db.Store(root / "store")
    store.migrate()
    with store.connect() as conn, db.transaction(conn):
        conn.executemany("INSERT INTO collections VALUES (?, 'sync', 1)", [(STAFF,), (CHIPS,)])
        db.advance(conn)
    for collection, text, props in [
        (
            STAFF,
            GUIDE,
            {
                "repo": STAFF,
                "path_in_repo": "doc/guide.md",
                "family": "综合",
                "role": "service",
                "title": "企业知识库的 Agent 和 MCP 操作",
            },
        ),
        (CHIPS, TABLE, {"role": "register_table", "title": "ZX840 寄存器", "subject": "ZX840"}),
    ]:
        folder = root / collection
        folder.mkdir()
        (folder / "guide.md").write_text(text, encoding="utf-8")
        entry = importer.Entry(path="guide.md", metadata={**props, "locale": "zh_CN"})
        source = importer.Source(
            source=collection,
            collection=collection,
            source_rev="a" * 40,
            root=collection,
            entries=[entry],
        )
        importer.sync(store, source, root)
    assert worker.run(store, once=True) == {"ready": 2}
    return store


def ask(store, question, *, scope=(CHIPS, STAFF), **kwargs):
    policy = access.Policy(
        name="fixture",
        scopes=["search", "files.read", "text.read"],
        search_collections=list(scope),
        files_collections=list(scope),
        text_collections=list(scope),
    )
    with store.connect() as conn:
        return unified.lookup(
            store, conn, lan.Reader("fixture", 1, policy), UnifiedQuery(q=question, **kwargs)
        )


@pytest.mark.parametrize(
    ("q", "line"),
    [
        ("如何通过 MCP 查 ZX840 的原表行？", 5),
        ("Agent 怎样核对 ZX840 的模式和原表行？", 5),
        ("如何查看不同版本的结构件文件？", 9),
        ("如何从共用产品页筛选多个 SKU 的图纸？", 13),
        ("shared_asset_hash 是什么意思？", 9),
        ("What does shared_asset_hash mean?", 9),
        ("返回字段 files.next_page 表示什么？", 13),
    ],
)
def test_instructions_use_authorized_passage(lookup_store, monkeypatch, q, line):
    def forbidden(*args, **kwargs):
        pytest.fail("Guide evidence must stay local")

    monkeypatch.setattr(semantic, "apply", forbidden)
    result = ask(lookup_store, q, retrieval="semantic", limit=1, context_chars=500)
    assert result["retrieval"] == semantic.local("semantic", "internal_docs")
    row = result["results"][0]
    assert row["citation"]["collection"] == STAFF
    assert row["citation"]["line_start"] == line
    assert row["context"]["citation"]["asset_id"] == row["citation"]["asset_id"]


@pytest.mark.parametrize(
    "q",
    [
        "ZX840 普通模式 0x03",
        "用知识库查 ZX840 普通模式 0x03",
        "Agent 怎么查 ZX840 原表里的 0x03 是否只读？",
        "MCP 怎么核对 ZX840 原表，普通模式 0x03 可以写入吗？",
        "EVENT_CODE 是什么意思？",
        "event_code 是什么意思？",
        "MCP 怎么用 search 回读项目附件，ZX840 普通模式 0x03 只读吗？",
    ],
)
def test_device_question_keeps_register_source(lookup_store, q):
    result = ask(lookup_store, q)
    assert result["retrieval"]["reason"] == "component_notes"
    assert all(row["citation"]["collection"] == CHIPS for row in result["results"])


def test_lookup_respects_scope_before_examining_guides(lookup_store, monkeypatch):
    q = "MCP 如何核对 ZX840 的原表行？"

    def forbidden(*args, **kwargs):
        pytest.fail("Must not read or probe a guide outside the selected scope")

    monkeypatch.setattr(portal, "search", forbidden)
    monkeypatch.setattr(portal, "document_index", forbidden)
    for options in [{"collections": [CHIPS]}, {"filters": {"subject": "ZX840"}}, {"scope": [CHIPS]}]:
        result = ask(lookup_store, q, **options)
        assert result["retrieval"]["reason"] == "component_notes"
    with pytest.raises(HTTPException) as error:
        ask(lookup_store, q, scope=[CHIPS], collections=[STAFF])
    assert error.value.status_code == 403
    assert portal.local_request(q)


def test_no_guessed_fields_or_products(lookup_store):
    for q in ("shared_asset_hash_v2 是什么意思？", "如何用 MCP 查 XY999 的原表行？"):
        result = ask(lookup_store, q)
        assert not result["results"]
        assert portal.local_request(q)


@pytest.mark.parametrize(
    "q",
    [
        "MCP 怎样用 search 回读项目附件？",
        "Agent 如何通过 `search` 回读项目的附件？",
        "通过 MCP 如何用 search 回读项目附件的原文？",
    ],
)
def test_readback_instructions_in_an_unqualified_search(lookup_store, monkeypatch, q):
    def forbidden(*args, **kwargs):
        pytest.fail("Staff guide evidence must stay local")

    monkeypatch.setattr(semantic, "apply", forbidden)
    result = ask(lookup_store, q, scope=("products-docs", CHIPS, STAFF), retrieval="semantic")
    assert result["retrieval"] == semantic.local("semantic", "internal_docs")
    row = result["results"][0]
    assert row["citation"]["collection"] == STAFF
    assert row["citation"]["line_start"] == 17


def test_readback_requires_the_requested_subject_and_respects_the_grant(lookup_store, monkeypatch):
    q = "MCP 如何用 search 回读项目附件？"
    other = q.replace("项目", "安装")
    assert not ask(lookup_store, other)["results"]
    assert portal.local_request(other)
    assert not portal.guide_request(q.rstrip("？") + "，并下载原件")
    assert "files" in ask(lookup_store, q, mode="files")
    assert not ask(lookup_store, q, filters={"subject": "ZX840"})["results"]

    def forbidden(*args, **kwargs):
        pytest.fail("Explicit scope and permissions must win before inspecting staff guides")

    monkeypatch.setattr(portal, "search", forbidden)
    monkeypatch.setattr(portal, "document_index", forbidden)
    for opts in [
        {"collections": [CHIPS]},
        {"scope": ("products-docs", CHIPS, STAFF), "filters": {"subject": "ZX840"}},
        {"scope": [CHIPS]},
    ]:
        assert not ask(lookup_store, q, **opts)["results"]


def test_no_implicit_rewrite_of_an_explicit_file_request(lookup_store):
    q = "如何从共用产品页筛选 SKU 的图纸？"
    assert "files" in ask(lookup_store, q, mode="files")
    assert "files" in ask(lookup_store, q, scope=[CHIPS])
    assert "files" in ask(lookup_store, q, filters={"sku": "Z999"})
    assert "files" in ask(lookup_store, q, collections=[CHIPS])
