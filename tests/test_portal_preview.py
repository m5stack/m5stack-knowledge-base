"""Viewer instructions and literal client evidence use the authorized staff guide."""

import pytest
from fastapi import HTTPException

from kb import db, portal, semantic, worker
from kb.originals import publish, stage
from tests import test_unified as mixed
from tests.test_portal_lookup_intent import ask as scoped
from tests.test_unified import ask

site = mixed.site
STAFF = portal.COLLECTION
PRODUCTS = "products-docs"
GUIDES = {
    "viewer": """# 企业知识库看 PDF 原页

点「打开原页」按钮。看 PDF 时，切换窗口后按「返回引用页」回到引用位置。
""",
    "client": """# 让 MCP 与 Agent 读取企业知识库

MCP 返回的 `sheet_preview` 表示允许预览。先确认文件权限。

`sheet_hash` 和 `source_hash` 分别表示预览摘要和来源摘要。

用 `--sheet-image` 保存图片需要文件权限。

```sh
kb find --trace-source |
kb export --raw \\
  --sheet-image ./sample.webp
```
""",
    "help": """# 企业知识库排障

- 没有「打开原页」时请检查权限、来源和 `sheet_preview`。
- 资料刚同步后看不到 PDF 页图时，确认页图已经发布。

如果提示 `Catalog expired, refresh listing`，请刷新并重新查询。
""",
}


@pytest.fixture
def preview(site, store):
    with store.connect() as conn, db.transaction(conn):
        for name, body in GUIDES.items():
            path = name + ".md"
            meta = {
                "source": STAFF,
                "repo": STAFF,
                "source_rev": "a" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "title": body.splitlines()[0][2:],
                "family": "综合",
                "locale": "zh_CN",
                "role": "guide",
            }
            publish(conn, STAFF, name, meta, stage(store, path, body.encode()))
    assert worker.run(store, once=True)["ready"] == len(GUIDES)
    return site


def test_pdf_workflow_uses_the_matching_step_in_both_protocols(preview, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Staff help must stay local")

    monkeypatch.setattr(semantic, "apply", forbidden)
    for q, article, evidence in [
        ("看 PDF 如何返回引用页？", "viewer", "切换窗口"),
        ("知识库为什么没有打开原页的按钮？", "help", "检查权限"),
        ("知识库同步后为什么看不到 PDF 页图？", "help", "已经发布"),
        ("MCP 返回字段 sheet_preview 表示什么？", "client", "允许预览"),
        ("What does sheet_preview mean?", "client", "允许预览"),
        ("sheet_hash 和 source_hash 分别是什么？", "client", "来源摘要"),
        ("What do source_hash and sheet_hash mean?", "client", "来源摘要"),
        ("知识库的 --sheet-image 需要什么权限？", "client", "文件权限"),
        ("kb export --sheet-image 如何使用？", "client", "sample.webp"),
        ("Catalog expired, refresh listing", "help", "重新查询"),
    ]:
        for scope in (None, [STAFF]):
            hit = ask(preview, q=q, collections=scope, retrieval="semantic", context_chars=600)
            assert hit["retrieval"]["reason"] == "internal_docs", q
            assert hit["results"], (q, scope)
            top = hit["results"][0]
            assert top["citation"]["path"] == f"doc/{article}.md", q
            assert evidence in top["snippet"], q
            assert evidence in top["context"]["text"], q


def test_nearby_options_commands_fields_and_warnings_are_not_interchangeable(preview):
    for q in (
        "kb find --sheet-image 怎么用？",
        "kb export --trace-source 怎么用？",
        "kb export --SHEET-image 怎么用？",
        "kb export --trace-source --sheet-image 怎么用？",
        "知识库如何使用 --image-sheet",
        "如何使用 --sheet-image --absent",
        "sheet_hash 与 sheet_preview 有什么区别？",
        "Catalog expired, refresh",
        "Catalog expired, refresh assets",
    ):
        for scope in (None, [STAFF]):
            hit = ask(preview, q=q, collections=scope)
            assert not hit["results"], q
            if q.startswith(("kb ", "知识库")):
                assert hit["retrieval"]["reason"] == "internal_docs", q


def test_staff_instructions_never_expand_a_scope(preview, store, monkeypatch):
    q = "看 PDF 时怎样返回引用页？"
    assert "files" in ask(preview, q=q, mode="files")
    assert "files" in ask(preview, q=q, filters={"ext": "pdf"})
    assert "files" in ask(preview, q="下载 Magnolia.step")

    def forbidden(*args, **kwargs):
        pytest.fail("Do not inspect staff passages when another scope was requested")

    monkeypatch.setattr(portal, "document_index", forbidden)
    monkeypatch.setattr(portal, "search", forbidden)
    for options in ({"collections": [PRODUCTS]}, {"filters": {"sku": "Z999"}}):
        assert "files" in scoped(store, q, scope=[PRODUCTS, STAFF], **options)
    assert "files" in scoped(store, q, scope=[PRODUCTS])
    with pytest.raises(HTTPException) as error:
        scoped(store, q, scope=[PRODUCTS], collections=[STAFF])
    assert error.value.status_code == 403


@pytest.mark.parametrize(
    "q",
    [
        "查看 Alpine PDF 的第 2 页图",
        "Maple 手册的引脚图在哪一页？",
        "Lime 图纸 PDF 如何查看原页？",
        "如何返回引用页，顺便下载 Maple 的原理图",
        "网页图片怎么做标注？",
        "UIFlow2 里怎么回到原页面？",
        "显示截图怎么保存成原图？",
        "如何安装 git --version",
    ],
)
def test_documents_and_products_are_not_viewer_controls(q):
    assert not portal.guide_request(q)
