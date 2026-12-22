"""Synthetic access, setup and diagnosis questions through both staff indexes."""

import pytest

from kb import portal, semantic, unified
from tests import test_portal_search as guides
from tests import test_unified as mixed

db = guides.db
site = mixed.site
add = guides.add
paired = guides._paired_excerpt


@pytest.mark.parametrize(
    "question",
    [
        "图片生成插件返回的任务编号在哪里？",
        "images 接口的 API key 和文本服务有什么不同？",
        "用户配置 myapp.json 里的令牌变成 [REDACTED] 怎么办？",
        "调用 /images/generations 接口报 415 是什么问题？",
        "网络订阅配置怎么刷新？",
    ],
)
def test_service_configuration_does_not_request_a_download(question):
    assert portal.local_request(question)
    assert portal.procedure(question)
    assert not unified._file_request(question)


@pytest.mark.parametrize(
    "question",
    [
        "请给我图片生成插件的安装包",
        "下载网络客户端的配置文件",
        "api_key.toml",
        "下载 generate_image.json",
        "获取文生图接口的 PDF 手册",
        "文生图接口有问题，顺便下载设备的原理图",
        "下载画图工具的图片安装示意图.png",
        "网络客户端读取的芯片电压是多少？",
        "图片生成工具的固件版本有哪些？",
    ],
)
def test_product_and_original_requests_stay_available(question):
    assert not portal.procedure(question)


def test_http_status_is_part_of_the_cited_service_evidence(db):
    desk = add(
        db,
        "desk.md",
        "Vega 智能服务",
        "## 请求状态\n\n"
        "| 状态 | 建议 |\n|---|---|\n"
        "| 410 | 检查服务，请联系值班管理员 |\n"
        "| 413 | 拆分任务 |\n"
        "| 503 | 事务延迟 502 ms |\n\n"
        "返回的版本号为 1.419.2。",
    )
    other = add(db, "alt.md", "Blot 服务", "返回 413 时，检查权限，再联系服务管理员。")
    docs = [desk, other]
    paired(db, docs, "Vega 服务报 413，我要联系管理员吗？", desk, 8)
    web = add(db, "web.md", "Vega 接口", "## HTTP 请求状态\n\n返回 413 时请拆分任务。")
    transfer = add(db, "transfer.md", "Vega 接口", "## FTP 请求状态\n\n返回 413 时请暂停任务。")
    paired(db, [*docs, web, transfer], "Vega HTTP 413", web, 5)
    assert not portal.search(db, [*docs, transfer], "Vega HTTP 413", 1)["results"]
    paired(db, docs, "Vega 413", desk, 8)
    for q in (
        "Vega 服务报 410 和 413，怎么办？",
        "Vega 服务显示 419，应该怎么处理？",
        "Vega 服务出现 502，怎么排查？",
        "Vega 服务返回 417 谁能解决？",
        "Vega 417",
        "Vega 417 怎么办？",
        "Vega 接 HTTP 接口报 413",
        "Gale 服务报 413 怎么办？",
        "413",
        "HTTP 413.",
        "API 413，凭据错了吗？",
        "请求出现 413，联系谁？",
    ):
        assert not portal.search(db, docs, q, 3)["results"], q
    assert not portal.search(db, [other], "Vega 服务报 413", 3)["results"]
    assert portal.local_request("API 413，凭据错了吗？")
    section = add(db, "empty.md", "Vega 诊断", "## 状态码 418")
    assert not portal.search(db, [section], "Vega 服务报 418", 3)["results"]


def test_unqualified_mask_cannot_establish_credential_ownership(db):
    note = add(
        db,
        "note.md",
        "企业知识库接入",
        "字段 redacted=true 表示某些内容隐藏。需要权限时请联系管理员。\n\n"
        "[REDACTED] 是替换标记，不是可申请的令牌。",
    )
    app = add(db, "app.md", "Iris 配置", "把应用令牌保存到凭据管理器，字段 apiKey。")
    for question in ("令牌 [REDACTED] 属于哪个平台？", "这个 apiKey 属于哪一种系统？"):
        assert not portal.search(db, [app, note], question, 2)["results"]
    paired(db, [note], "知识库里的 [REDACTED] 表示什么？", note, 5)


def test_two_tool_owners_must_be_disambiguated_in_one_passage(db):
    kb = add(db, "guide.md", "企业知识库的 MCP", "先运行 note_export。\n\n然后运行 note_read。")
    other = add(db, "memo.md", "摘录 MCP", "摘录 MCP 的两个工具是 note_export 和 note_read。")
    q = "note_export、note_read 出自知识库还是摘录 MCP？"
    paired(db, [kb, other], q, other, 3)
    assert not portal.search(db, [kb], q, 2)["results"]
    assert not portal.search(db, [kb, other], q.replace("note_read", "note_read_extra"), 2)["results"]
    assert not portal.search(db, [kb, other], "知识库 MCP 支持 note_read 和 note_export 吗？", 2)[
        "results"
    ]


def test_version_requirement_can_name_a_tool_in_its_direct_parent(db):
    q = "Vega 安装 paint_preview 插件要什么 Delta.js 版本？"
    child = "### 运行版本\n\n安装 Delta.js 需要版本 8 以上。"
    title = "## 安装 paint_preview\n\n"
    good = add(db, "good.md", "Vega 插件安装", title + child)
    sibling = add(db, "sib.md", "Vega 插件安装", title + child[1:])
    other = add(db, "other.md", "Vega 插件安装", title + "## 配置 paint_data\n\n" + child)
    missing = add(db, "missing.md", "Vega 插件安装", title + child.replace("Delta.js", "Delta js"))
    paired(db, [sibling, other, missing, good], q, good, 7)
    assert not portal.search(db, [sibling, other, missing], q, 2)["results"]


def test_operation_and_verification_choose_the_action_over_setup(db):
    service = add(
        db,
        "guide.md",
        "Vega 摘录",
        "## API 设置\n\n配置文档正文读取的 API 网址。\n\n"
        "| 路径 | 用途 |\n|---|---|\n| POST /article | 读取正文 |\n\n"
        "## 验证连接\n\n检查 Vega 摘录是否正常显示。",
    )
    paired(db, [service], "Vega 摘录用哪个接口读取正文？", service, 9)
    paired(db, [service], "配置 Vega 摘录后怎么验证？", service, 13)


def test_masked_setup_uses_only_visible_articles_in_http_and_mcp(site, monkeypatch):
    q = "Orbit 设置里显示 [REDACTED]，怎么配置？"
    with monkeypatch.context() as patch:
        patch.setattr(semantic, "apply", lambda *a, **kw: pytest.fail("Guide reached semantic path"))
        for scope in (None, [portal.COLLECTION]):
            result = mixed.ask(site, q=q, collections=scope)
            assert result["retrieval"]["reason"] == "internal_docs"
            assert result["results"][0]["citation"]["line_start"] == 3
    for options in ({"collections": ["products-docs"]}, {"filters": {"locale": "en"}}):
        result = mixed.ask(site, q=q, **options)
        assert result["retrieval"]["reason"] != "internal_docs"
        assert not result["results"]


def test_unknown_agent_setting_needs_its_literal_in_the_ready_snapshot(db):
    q = "Agent 插件提示 FLOW_CACHE_MISS，如何刷新？"
    a = add(db, "one.md", "Agent 插件", "出现 FLOW_CACHE_MISS 时只刷新当前项目。")
    b = add(db, "two.md", "Agent 插件", "出现 FLOW_CACHE_MISS_EXT 时请刷新全部项目。")
    index = portal.DocumentIndex()

    def resolve(docs, indexed):
        return portal.preferred(
            docs,
            q,
            index=index,
            passages=lambda x: portal.joint_evidence(db, x, lambda item: item in indexed),
        )

    assert portal.local_request(q)
    assert not portal.preferred([a, b], q)
    assert not resolve([a, b], [b])
    assert resolve([a, b], [a])
    assert not resolve([b], [a, b])
    paired(db, [a, b], q, a, 3)


def test_offline_constraint_and_literal_setting_keep_their_meaning(db):
    service = add(
        db,
        "service.md",
        "Nova 网络订阅",
        "在网络订阅中找到配置。\n\n在网络订阅中找到 config。\n\n联网检查配置。\n\n不联网检查配置。",
    )
    paired(db, [service], "Nova 的网络订阅里怎么找到 config？", service, 5)
    paired(db, [service], "Nova 检查配置，别联网。", service, 9)


def test_diagnostic_row_beats_an_example_that_repeats_the_output_name(db):
    app = add(
        db,
        "asset.md",
        "Rivet 生成图片",
        "返回 asset_data 就可以打开预览。\n\n"
        "| 问题 | 处理 |\n|---|---|\n"
        "| asset_data 加载失败 | 刷新窗口 |",
    )
    # The article describes a related symptom, not necessarily its cause.
    # Ranking it higher must not turn the suggestion into a confirmed fact.
    q = "Rivet 的 asset_data 解不出来该怎么办？"
    plain = portal.search(db, [app], q, 1)
    assert plain == portal.search(db, [app], q, 1, index=portal.DocumentIndex())
    result = plain["results"][0]
    assert result["citation"]["line_start"] == 7
    assert result["review_required"]
