"""Synthetic guides only. Use the same parser, index and citation path as live reads."""

import re
import sqlite3

import pytest

from kb import knowledge, portal, titles


@pytest.mark.parametrize(
    "name",
    ["orbit-tool", "ORBIT-Tool 怎么用？", "如何使用 `orbit-tool`？", "How do I use orbit-tool?"],
)
def test_tool_name_needs_an_exact_authorized_declaration(db, name):
    intro = add(db, "intro.md", "资料说明", "选择 `orbit-tool-local`。\n\n参见 `orbit-tool`。")
    guide = add(db, "guide.md", "专用说明", "选择 `orbit-tool`。\n\n再次查看 `orbit-tool`。")
    other = add(db, "links.md", "工具", "可执行文件 `/bin/orbit-tool` 和 `orbit_tool`。")
    docs = [intro, other, guide]
    query = portal._Query(docs, name)
    assert query.tool == "orbit-tool"
    assert not portal.joint_evidence(db, query, lambda asset: asset is other)
    assert portal.joint_evidence(db, query, lambda asset: asset is intro)
    assert not portal.rank_files(docs, name)
    citations = [r["citation"] for r in portal.search(db, docs, name, 10)["results"]]
    assert citations == [knowledge._citation(guide, 3, 3), knowledge._citation(intro, 5, 5)]
    assert not portal.search(db, [other], name, 1)["results"]
    for missing in ("orbit-tool-42", "orbit_tool_local", "orbit-tools"):
        assert not portal.search(db, docs, missing, 1)["results"]
    db.execute("UPDATE extracted SET parser='old'")
    assert not portal.search(db, docs, name, 1)["results"]


def test_guide_title_can_declare_a_tool_without_markdown_code(db):
    older = add(db, "legacy.md", "客户端更新", "在菜单中点击更新。", aliases=["Orbit-Cli"])
    assert portal.search(db, [older], "orbit-cli", 1)["results"]
    assert not portal.search(db, [older], "orbit_cli", 1)["results"]
    assert portal.tool_name("下载 orbit-cli.pdf") is None
    assert portal.tool_name("orbit-cli 配置失败") is None


def test_compare_tools_in_one_verified_excerpt_not_across_instructions(db):
    words = "`lookup_ink` 和 `lookup_note`"
    comparing = add(
        db,
        "paper.md",
        "Paper Desk",
        f"| 命令 | 说明 |\n|---|---|\n| {words} | 见说明 |\n\n"
        "1. 先用 `lookup_note` 选择段落。\n2. 接着用 `lookup_ink` 选色。",
    )
    apart = add(db, "other.md", "Tools", "执行 `lookup_note`。\n\n## 章节\n\n执行 `lookup_ink`。")
    q = f"{words} 有什么区别？"
    assert portal.local_request(q)
    assert not portal.search(db, [apart], q, 5)["results"]
    result = portal.search(db, [apart, comparing], q, 5)["results"]
    assert len(result) == 1 and "选色" in result[0]["snippet"]
    assert result[0]["citation"] == knowledge._citation(comparing, 7, 8)
    assert not portal.search(db, [comparing], q.replace("ink", "inks"), 1)["results"]


def test_service_access_tasks_are_specific_to_the_requested_authority(db):
    general = add(
        db,
        "general.md",
        "企业知识库入门",
        "在内网打开知识库。访客无需登录，不能创建密钥。\n\n## 相册和 PDF\n\n从相册下载原图。",
        role="service",
    )
    access = add(
        db,
        "access.md",
        "知识库权限",
        "## 管理员创建密钥\n\n点创建密钥，填写有效期。\n\n## 变更\n\n选轮换来更换密钥。",
    )
    external = add(db, "other.md", "公司 API 平台", "## 创建密钥\n\n为 API 创建密钥。", role="service")
    manuals = [general, access, external]
    for q, expected, line in [
        ("怎么打开企业知识库", general, 3),
        ("知识库如何下载相册的原图", general, 7),
        ("知识库的 API Key 怎么创建", access, 5),
        ("知识库密钥如何轮换", access, 9),
        ("访客能创建知识库密钥吗", general, 3),
        ("怎么创建公司 API Key", external, 5),
    ]:
        result = portal.search(db, manuals, q, 1)["results"]
        assert result[0]["citation"] == knowledge._citation(expected, line, line), q
    assert portal.procedure("如何在知识库读取 PDF 第 3 页")
    assert not portal.procedure("请给我知识库里的 PDF 原件")
    assert not portal.procedure("我需要原理图文件")
    assert portal.procedure("更新后怎样核对文档与原件版本")
    assert portal.local_request("想借用一台测试设备")


def _paired_excerpt(db, docs, question, expected, line, last=None):
    """The compact index and ordinary FTS must cite the very same verified text."""
    results = portal.search(db, docs, question, 5)
    cached = portal.search(db, docs, question, 5, index=portal.DocumentIndex())
    assert results == cached
    row = results["results"][0]
    assert row["citation"] == knowledge._citation(expected, line, last or line), question
    assert not row.get("review_required")
    return row


def test_reader_limits_are_distinct_from_access_requests_and_authority(db):
    public = add(
        db,
        "read.md",
        "企业知识库入门",
        "内网只读无需登录，不能修改资料或创建访问密钥。",
    )
    admin = add(
        db,
        "manage.md",
        "知识库身份和权限",
        "## 登录知识库\n\n访客可登录并向负责人申请创建密钥。普通读者需要写入权限时请联系管理员。"
        "\n\n### 创建密钥需要哪些权限\n\n操作需要 admin.write 权限。"
        "\n\n### 为 Agent 创建密钥\n\n选创建密钥，核对普通读者的写入权限。",
    )
    docs = [public, admin]
    _paired_excerpt(db, docs, "访客没登录能创建知识库密钥吗", public, 3)
    _paired_excerpt(db, docs, "知识库普通读者需要写入权限找谁", admin, 5)
    _paired_excerpt(db, docs, "签发知识库密钥需要哪些权限", admin, 9)


def test_use_a_real_section_instead_of_footers_or_incidental_mentions(db):
    guide = add(
        db,
        "general.md",
        "企业知识库导航",
        "## 在哪里找公司服务\n\n打开内部文档，按工具查步骤。"
        "\n\n## 下载 PDF 原件并核验摘要\n\n确认下载来源，将摘要与文件逐项比较。"
        "\n\n查阅原文和下载文件 · 管理权限",
    )
    other = add(db, "api.md", "知识库接入", "查看知识库服务的步骤，请点击配置。")
    _paired_excerpt(db, [guide, other], "知识库哪里能看公司服务的步骤", guide, 5)
    _paired_excerpt(db, [guide, other], "如何核验下载的知识库 PDF 原件", guide, 9)


def test_nested_guide_uses_the_first_matching_body_below_a_parent(db):
    topic = add(
        db,
        "topic.md",
        "知识库排障",
        "## 能找到文件，为什么搜不到正文\n\n### 附件权限\n\n"
        "先核对文件类型和正文访问范围。扫描件需核对原件。",
    )
    row = _paired_excerpt(db, [topic], "为什么在知识库能找到文件却搜不到正文", topic, 7)
    assert row["heading"] == "附件权限"
    assert row["snippet"].startswith("先核对文件")


@pytest.mark.parametrize("separator", ["## 无关话题", "### 操作\n\n请联系负责人。", "# 下一章"])
def test_nested_excerpt_does_not_cross_a_sibling_or_skip_unrelated_text(db, separator):
    topic = add(
        db,
        "topic.md",
        "知识库排障",
        f"## 能找到文件，为什么搜不到正文\n\n{separator}\n\n文件和正文可用。",
    )
    other = add(db, "other.md", "知识库授权", "文件和正文应分别授权。")
    index = portal.DocumentIndex()
    portal.search(db, [other], "文件和正文", 1, index=index)
    rows = portal.search(db, [topic], "为什么在知识库能找到文件却搜不到正文", 1, index=index)
    row = rows["results"][0]
    assert row["review_required"]
    assert row["citation"] == knowledge._citation(topic, 3, 3)


def test_catalog_task_needs_a_matching_visible_and_indexed_service_guide(db):
    article = add(
        db,
        "version.md",
        "M5Burner 固件与历史版本",
        "## 查历史版本\n\n请用 versions 检查历史构建。\n\n"
        "## 在 macOS 核对固件摘要\n\n~~~sh\nshasum -a 256 firmware.bin\n~~~\n\n"
        "## 找不到固件\n\n目录为空时检查机型和筛选项。",
    )
    incidental = add(db, "other.md", "示例教程", "使用 M5Burner 查固件。", aliases=["M5Burner"])
    docs = [article, incidental]
    for q, line in [
        ("M5Burner 怎么查历史版本", 5),
        ("M5Burner 固件如何在 macOS 核验摘要", 10),
        ("M5Burner 搜不到固件", 15),
    ]:

        def authorized(query):
            return portal.joint_evidence(db, query, lambda page: page is article)

        assert portal.preferred(docs, q, passages=authorized)
        assert not portal.preferred([incidental], q, passages=authorized)
        assert not portal.preferred(
            docs, q, passages=lambda query: portal.joint_evidence(db, query, lambda _: False)
        )
        _paired_excerpt(db, docs, q, article, line)
    assert not portal.preferred(docs, "CoreS3 用 M5Burner 烧录固件", passages=authorized)


def test_reference_questions_dont_replace_file_delivery():
    assert portal.library_help("Agent 如何回读 PDF 页，用什么字段和偏移")
    assert portal.library_help("知识库是否允许读正文")
    assert not portal.library_help("发我知识库 PDF 原件")
    assert not portal.library_help("MCP 读取参数，并下载原件")


def test_library_can_be_a_feature_of_a_different_named_app(db):
    app = add(db, "one.md", "BrightDesk 使用指南", "打开知识库，核对资料的版本号。")
    incidental = add(db, "two.md", "Bright 使用", "请查使用说明。")
    library = add(db, "lib.md", "企业知识库指南", "如何检索？\n\n## 找示例\n\n选择 PlainKit 积木工程。")
    kit = add(db, "kit.md", "PlainKit 开发指南", "从项目页选择积木工程。")
    docs = [library, app, incidental, kit]
    _paired_excerpt(db, docs, "Bright Desk 的知识库怎么用", app, 3)
    _paired_excerpt(db, docs, "通过知识库如何获取 PlainKit 积木工程", library, 7)


def test_unknown_subject_cannot_be_answered_by_generic_grant_actions(db):
    admin = add(db, "access.md", "知识库权限", "如果需要更多权限请联系负责人申请。")
    for q in ["公司月面飞船如何申请飞行权限", "公司远洋货轮怎么申请登船权限"]:
        assert not portal.search(db, [admin], q, 1)["results"]


def test_service_task_labels_distinguish_links_from_the_actual_service(db):
    directory = add(db, "links.md", "Atlas 教程", "要生成视频，参阅视频制作教程。")
    app = add(db, "service.md", "素材生成平台教程", "在时间线中生成视频。", aliases=["视频"])
    _paired_excerpt(db, [directory, app], "给我一个生成视频的教程", app, 3)


def test_table_references_are_preserved_in_general_guides(db):
    guide = add(db, "a.md", "PaintFox 教程", "## 输出示例\n\n画布尺寸 · 导出比例")
    _paired_excerpt(db, [guide], "PaintFox 导出比例", guide, 5)


def test_mixed_script_alias_boundaries_and_longest_match():
    # Keep the simple longest-first implementation as the reference for
    # each alias and its boundaries. The lookup uses separate automata.
    reference = re.compile(
        "|".join(
            rf"\b{re.escape(w)}\b" if w.isascii() else re.escape(w)
            for w in sorted(portal._SAME, key=lambda w: (-len(w), w))
        ),
        re.ASCII,
    )

    def slow(text):
        found = set()

        def take(match):
            found.add(portal._SAME[match[0]])
            return " "

        text = re.sub(r"[_+.-]+", " ", portal.fold(text))
        text = re.sub(r"\bknowledge\s+base\b", "knowledgebase", text, flags=re.ASCII)
        return found.union(w for w in knowledge._tokens(reference.sub(take, text)) if len(w) > 1)

    for word in portal._SAME:
        for example in (
            word,
            "A" + word + "7",
            "登录" + word.upper() + "客户端",
            word + ".knowledge-base",
        ):
            assert portal._terms(example) == slow(example)


def test_guide_terms_never_memoize_queries_or_search_results(db, manuals, tmp_path, monkeypatch):
    from kb.db import Store

    store = Store(tmp_path)
    index = portal.document_index(store)
    query = "DawnPad 桌面版怎样配置配色"
    expected = portal.search(db, manuals, query, 5)
    assert expected["results"]
    other = [a for a in manuals if a["path"] != "b.md"]
    filtered = portal.search(db, other, query, 5)
    assert expected != filtered
    seen = []
    original = portal._terms

    def track(text):
        seen.append(text)
        return original(text)

    monkeypatch.setattr(portal, "_terms", track)
    assert portal.search(db, manuals, query, 5, index=index) == expected
    assert "在“偏好设置”内选择配色。" in seen
    seen.clear()
    assert portal.search(db, manuals[::-1], query, 5, index=index) == expected
    assert "在“偏好设置”内选择配色。" not in seen
    assert any("dawnpad" in word and "配色" in word for word in seen)
    assert portal.search(db, other, query, 5, index=index) == filtered
    assert portal.search(db, [], query, 5, index=index)["results"] == []
    assert portal.document_index(store) is index
    assert portal.document_index(Store(tmp_path)) is not index
    assert not any(isinstance(v, str) for v in index.rows.values())


def test_document_terms_track_source_data_and_bound_growth(monkeypatch):
    index = portal.DocumentIndex()
    monkeypatch.setattr(index, "capacity", 2)
    for sid, value in [("x", "变量名"), ("x", "已改名"), ("y", "变量名"), ("z", "另一个标题")]:
        assert index(sid, value) == portal._terms(value)
        assert len(index.rows) <= 2
    assert len(index.rows) == 2
    assert all(isinstance(v, frozenset) for v in index.rows.values())


def test_staff_postings_are_identical_to_authorized_sqlite_scores(db, manuals):
    manual = add(
        db,
        "large.md",
        "DeskLamp 桌面版",
        "\n\n".join(f"## 设置 {i}\n\n桌面端配置颜色 theme.color 版本 {i}。" for i in range(280)),
    )
    index = portal.DocumentIndex()
    for group in ([manual], manuals, [manual, *manuals], manuals[1:], [manuals[-1]]):
        scope = {a["asset_id"]: a for a in group}
        for question in ("设置 桌面版", "theme.color 配置", "DawnPad 版本", "未找到", "颜色"):
            expected, _ = knowledge._passages(db, scope, question, 111)
            actual = index.postings.search(db, scope, question, 111, lambda row: ())
            assert actual is not None
            assert [hit.read(db, scope[hit.point.sid]) for hit in actual] == expected
    assert index.postings.rows > 512
    assert index.postings.search(db, scope, "1.5mm", 1, lambda row: ()) is None


def test_staff_candidates_always_read_the_current_authorized_text(db, manuals):
    index = portal.DocumentIndex()
    scope = {a["asset_id"]: a for a in manuals}
    rows = index.postings.search(db, scope, "安装", 5, lambda row: ())
    hit = rows[0]
    selected = scope[hit.point.sid]
    assert hit.read(db, selected)["snippet"]
    with pytest.raises(sqlite3.DatabaseError):
        hit.read(db, next(a for sid, a in scope.items() if sid != hit.point.sid))
    db.execute("UPDATE chunks SET snippet='changed' WHERE id=?", (hit.point.rid,))
    with pytest.raises(sqlite3.DatabaseError):
        hit.read(db, selected)


@pytest.mark.parametrize("bound", ["max_assets", "max_rows", "max_words"])
def test_large_staff_corpora_fall_back_without_changing_results(db, manuals, bound):
    index = portal.DocumentIndex()
    setattr(index.postings, bound, 1)
    question = "DawnPad 桌面版怎样配置配色"
    expected = portal.search(db, manuals, question, 3)
    assert portal.search(db, manuals, question, 3, index=index) == expected
    assert index.postings.docs == {}


def test_joint_evidence_is_local_to_one_question_and_exact_scope(db, manuals, monkeypatch):
    index = portal.DocumentIndex()
    question = "DawnPad 桌面版怎样配置配色"
    examined = {}
    expected = portal.search(db, manuals, question, 4)
    query = portal._Query(manuals, question, index)
    assert portal.joint_evidence(db, query, lambda _: True, examined=examined)
    calls = []
    rank = portal._rank

    def track(*args):
        calls.append(True)
        return rank(*args)

    monkeypatch.setattr(portal, "_rank", track)
    portal.search(db, manuals, "DawnPad 的安装路径", 4, index=index, examined=examined)
    other = [a for a in manuals if a["path"] != "b.md"]
    result = portal.search(db, other, question, 4, index=index, examined=examined)
    assert result != expected and len(calls) == 2
    assert portal.search(db, manuals, question, 4, index=index, examined=examined) == expected
    assert len(calls) == 2 and not examined
    assert portal.search(db, manuals, question, 4, index=index, examined=examined) == expected
    assert len(calls) == 3


@pytest.fixture
def db():
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        knowledge.init_index(conn)
        yield conn
    conn.close()


def add(db, path, title, content, **attrs):
    asset = {
        "asset_id": "asset-" + path,
        "doc_id": "doc-" + path,
        "revision": 3,
        "path": path,
        "title": title,
        "locale": "zh_CN",
        "family": "范例",
        "role": "guide",
        "collection": "internal-docs",
        "source_url": "https://example.org/forbidden",
        **attrs,
    }
    data = f"# {title}\n\n{content}".encode()
    knowledge.publish(db, asset, knowledge.parse(asset, data))
    return asset


@pytest.fixture
def manuals(db):
    return [
        add(db, "a.md", "DawnPad 安装", "请打开安装包。\n\n## 路径\n\n桌面版安装后会创建图标。"),
        add(db, "b.md", "DawnPad 桌面版", "选择菜单。\n\n## 配置\n\n在“偏好设置”内选择配色。"),
        add(db, "c.md", "DawnPad 命令行", "进入工作目录。\n\n## 配置\n\n通过参数调整配色。"),
        add(db, "d.md", "DawnPad 网页", "打开链接。\n\n## 配置\n\n在浏览器调整配色。"),
        add(db, "e.md", "SketchFox 命令行", "先创建账号。\n\n## 配置\n\n调整配色。"),
    ]


@pytest.mark.parametrize(
    "q,index",
    [
        ("DawnPad install", 0),
        ("如何设置 DawnPad 桌面端", 1),
        ("DawnPad desktop configure", 1),
        ("DawnPad CLI 配置", 2),
        ("DawnPad 终端设置", 2),
        ("DawnPad 网页版配置", 3),
        ("SketchFox CLI", 4),
    ],
)
def test_identify_the_requested_client_before_ranking_common_chapters(db, manuals, q, index):
    assert portal.preferred(manuals, q)
    assert portal.rank_files(manuals[::-1], q)[0] is manuals[index]
    first = portal.search(db, manuals, q, 1)["results"][0]
    assert first["citation"]["asset_id"] == manuals[index]["asset_id"]
    assert not first["snippet"].startswith("#")
    if index in (1, 2, 3):
        assert first["heading"] == "配置"
        assert first["citation"] == knowledge._citation(manuals[index], 7, 7)


def test_only_the_authorized_snapshot_can_supply_aliases_or_evidence(db, manuals):
    public = add(db, "public.md", "ColorFox", "配置颜色。", collection="docs-center")
    new = add(db, "new.md", "绘图软件", "调整颜色。", aliases=["ColorFox"])
    q = "ColorFox"
    scope = [public, *manuals]
    for assets, allowed in [(scope, False), ([*scope, new], True), (scope, False)]:
        assert portal.preferred(assets, q) is allowed
        assert portal.rank_files(assets, q) == ([new] if allowed else [])
        rows = portal.search(db, assets, q, 10)["results"]
        assert [r["citation"]["asset_id"] for r in rows] == ([new["asset_id"]] if allowed else [])


def test_chapter_search_retains_real_source_lines_and_separate_scores(db):
    doc = add(db, "manual.md", "绘图软件", "先新建画布。\n\n## 路径平滑\n\n选择自动拟合后松开鼠标。")
    for q in ("路径平滑", "自动拟合"):
        assert portal.rank_files([doc], q) == []
        row = portal.search(db, [doc], q, 2)["results"][0]
        assert row["type"] == "passage" and row["snippet"] == "选择自动拟合后松开鼠标。"
        assert not set(row).intersection({"path", "source_url", "aliases"})
        assert row["citation"] == knowledge._citation(doc, 7, 7)
        titles.score(db, q, [row], knowledge._tokens)
        assert row["title"] == "绘图软件 › 路径平滑"
        assert row["scores"]["content"] == int(q == "自动拟合")
        assert row["scores"]["title"] == int(q == "路径平滑")


def test_browse_and_stable_ranking_without_invisible_frequency(db):
    visible = [add(db, f"{name}.md", "光标工具", f"选择样式 {name}。") for name in ("b", "a")]
    for q in ("", "光标工具", "样式"):
        before = portal.search(db, visible, q, 5)
        assert before["total"] == 2
        for i in range(8):
            add(db, f"{q}-private-{i}.md", "光标工具", "选择样式 a。")
        assert portal.search(db, visible[::-1], q, 5) == before
        assert portal.search(db, visible, q, 1)["results"] == before["results"][:1]
        assert before["results"][0]["citation"] == knowledge._citation(visible[1], 3, 3)
    assert portal.rank_files(visible, " ") == visible[::-1]


def test_distinct_names_require_joint_evidence(db, manuals):
    q = "DawnPad SketchFox"
    assert portal.rank_files(manuals, q) == []
    assert not portal.search(db, manuals, q, 4)["results"]
    migration = add(db, "migration.md", "DawnPad 导入", "选择 SketchFox 导入模式。")
    result = portal.search(db, [*manuals, migration], q, 4)
    assert result["total"] == 1
    assert result["results"][0]["citation"] == knowledge._citation(migration, 3, 3)


@pytest.mark.parametrize("q", ["同事的绘图工具", "内网账号", "DawnPad 使用", "SketchFox", "公司平台"])
def test_mixed_route_positive(manuals, q):
    assert portal.preferred(manuals, q)
    assert not portal.preferred([], q)


@pytest.mark.parametrize(
    "q",
    [
        "",
        "引脚",
        "配置",
        "安装教程",
        "API",
        "接口文档",
        "公开工具",
        "Board47 如何安装",
        "Board47 API 接入",
        "DawnPad 开发板引脚",
        "Board47 如何接入 DawnPad",
        "How to connect Arduino to a web service",
        "外部固件下载",
        "How to flash firmware",
        "Tab5 原理图",
    ],
)
def test_public_hardware_and_generic_tutorials_do_not_select_staff_guides(manuals, q):
    assert not portal.preferred(manuals, q)


@pytest.mark.parametrize(
    "q", ["☀", '" OR heading:* NOT xxx', "UnknownLab 配置", "DawnPad8 安装", "x" * 2048]
)
def test_absent_project_and_raw_fts_syntax(db, manuals, q):
    assert portal.search(db, manuals, q, 1) == {"outcome": "not_found", "total": 0, "results": []}
    assert not portal.rank_files(manuals, q)


@pytest.mark.parametrize(
    ("q", "limit"), [("hello", True), ("hello", 0), ("hello", 101), ("x" * 2049, 5)]
)
def test_bounds(db, q, limit):
    with pytest.raises(ValueError):
        portal.search(db, [], q, limit)


@pytest.mark.parametrize(
    ("platform", "line"), [("Mac", 7), ("苹果电脑", 7), ("Win", 11), ("Windows", 11)]
)
def test_platform_must_match_the_cited_section_not_just_the_app(db, platform, line):
    doc = add(
        db,
        "manual.md",
        "PlotMill 安装",
        "首先选择系统。\n\n## macOS\n\n打开磁盘映像。\n\n## Windows\n\n运行安装向导。",
    )
    q = f"PlotMill {platform} 安装"
    row = portal.search(db, [doc], q, 1)["results"][0]
    assert row["citation"] == knowledge._citation(doc, line, line)
    assert portal.rank_files([doc], q) == []


@pytest.mark.parametrize(
    "q",
    ["PlotMill Linux", "PlotMill iOS 安装", "PlotMill 网页版配置", "PlotMill MCP", "PlotMill 停车缴费"],
)
def test_known_application_does_not_validate_an_unrelated_task_or_protocol(db, q):
    doc = add(db, "config.md", "PlotMill 配置", "桌面版可选择 HTTP 接口。")
    assert portal.search(db, [doc], q, 5)["outcome"] == "not_found"
    assert portal.rank_files([doc], q) == []


def test_locator_uses_a_numbered_section_even_with_an_unrelated_client_guide(db):
    a = add(db, "a.md", "PlotMill 桌面版", "配置消息提示。")
    b = add(db, "b.md", "PlotMill 提示设置", "通知。\n\n## 2.3 桌面版消息提示\n\n请选择提示时长。")
    first = portal.search(db, [a, b], "PlotMill 桌面版消息提示", 1)["results"][0]
    assert first["citation"] == knowledge._citation(b, 7, 7)


def test_named_service_outranks_incidental_mention_and_comparison_keeps_two_clients(db, manuals):
    addendum = add(db, "f.md", "SketchFox 说明", "DawnPad 桌面版配置参考。")
    r = portal.search(db, [*manuals, addendum], "DawnPad 桌面版和命令行的配置", 2)
    assert {row["citation"]["asset_id"] for row in r["results"]} == {
        manuals[1]["asset_id"],
        manuals[2]["asset_id"],
    }


def test_multi_system_title_cannot_confirm_the_wrong_installation_steps(db):
    article = add(
        db,
        "systems.md",
        "PlotMill Windows / Linux 安装",
        "预备工作。\n\n## Windows\n\n启动图形安装向导。\n\n## Linux\n\n运行安装脚本。",
    )
    row = portal.search(db, [article], "PlotMill Linux 安装", 1)["results"][0]
    assert row["heading"] == "Linux"
    assert row["citation"] == knowledge._citation(article, 11, 11)


def test_generic_task_navigation_is_flagged_for_review(db, manuals):
    result = portal.search(db, manuals, "配置", 2)
    assert result["total"] > 1
    assert all(row["review_required"] for row in result["results"])
    assert portal.search(db, manuals, "内网", 2) == portal.search(db, manuals, " ", 2)


def test_shared_brand_and_service_names_do_not_capture_public_manuals(db):
    team = add(db, "team.md", "示范团队桌面客户端", "演示。", aliases=["M5Stack", "AWS IoT", "Azure"])
    assert portal.preferred([team], "Azure 桌面客户端")
    assert portal.preferred([team], "内部 Azure API")
    for q in (
        "Azure API",
        "M5Stack 开发工具",
        "M5Stack 快速入口",
        "M5Stack Camera guide",
        "Azure Arduino",
    ):
        assert not portal.preferred([team], q)


def test_compound_client_spelling_and_optional_supplier(db):
    editor = add(db, "edit.md", "SketchFox 插件", "安装工作区工具。")
    for q in ("Sketch Fox 插件安装", "GitHub SketchFox 插件"):
        assert portal.preferred([editor], q)
        assert (
            portal.search(db, [editor], q, 5)["results"][0]["citation"]["asset_id"]
            == editor["asset_id"]
        )
    assert not portal.preferred([editor], "Sketch Frog 插件")


def test_mixed_tutorial_requires_joint_evidence_without_widening_metadata(db):
    page = add(db, "setup.md", "SketchFox 安装教程", "打开 MoonPad，选择默认工作区。")
    other = add(db, "alternate.md", "SketchFox 连接教程", "安装其他插件。")
    q = "SketchFox 安装教程中如何设置 MoonPad"
    check = lambda query: portal.joint_evidence(db, query, lambda page: True)
    assert not portal.preferred([page], q)
    assert not portal.preferred([other], q, passages=check)
    assert portal.preferred([page, other], q, passages=check)
    assert not portal.preferred(
        [page, other], q, passages=lambda query: portal.joint_evidence(db, query, lambda p: p == other)
    )


def test_shared_terminology_or_a_single_action_does_not_establish_a_topic(db):
    page = add(
        db, "docs.md", "工具培训", "注册用户可以申请编辑权限。", aliases=["注册", "模型", "测试"]
    )
    assert not portal.preferred([page], "模型性能测试")
    assert not portal.preferred([page], "M5Stack 文档中心快速入口与开发工具")
    assert not portal.search(db, [page], "公司如何申请轨道升降机驾驶许可证", 2)["total"]


def test_local_directory_prompts_list_guides_instead_of_matching_incidental_prose(db):
    misc = add(db, "a.md", "编辑器插件", "修改服务列表。")
    hub = add(db, "b.md", "工具选择指南", "按任务选择。")
    api = add(db, "c.md", "接入平台", "登录获取访问权限。", role="service")
    for q in ("内部文档中心有哪些服务和教程", "内网服务列表", "全部内部服务"):
        rows = portal.search(db, [misc, api, hub], q, 2)
        assert rows["total"] == 3
        assert [row["citation"]["asset_id"] for row in rows["results"]] == [
            hub["asset_id"],
            api["asset_id"],
        ]
        assert all(row["review_required"] for row in rows["results"])
        assert portal.rank_files([misc, api, hub], q) == [hub, api, misc]
    assert not portal.search(db, [misc, api, hub], "内部 QuillCube 服务列表", 3)["results"]


def test_instructions_with_primary_service_and_task_outrank_a_client_integration(db):
    client = add(
        db,
        "a.md",
        "SketchFox 安装配置",
        "## 联网搜索\n\n配置 DawnPad 搜索。",
        aliases=["DawnPad"],
    )
    service = add(
        db,
        "b.md",
        "DawnPad 搜索指南",
        "## 配置教程\n\n配置 DawnPad 搜索。",
        aliases=["联网"],
    )
    row = portal.search(db, [client, service], "DawnPad 联网搜索接入方法", 1)["results"][0]
    assert row["citation"]["asset_id"] == service["asset_id"]


def test_authoritative_guide_beats_one_extra_term_in_a_client_description(db):
    client = add(
        db,
        "client.md",
        "InkShell 安装配置",
        "InkShell 可配置 CloverAI 进行联网搜索。",
        aliases=["CloverAI"],
    )
    guide = add(
        db,
        "lookup.md",
        "CloverAI 搜索指南",
        "## 接入\n\n配置 CloverAI 的搜索。",
        aliases=["联网"],
    )
    issuer = add(
        db,
        "issuer.md",
        "API 接入指南",
        "## 创建密钥\n\n获取 API Key 后妥善保存。",
        aliases=["开通"],
        role="service",
    )
    intro = add(db, "reader.md", "AtlasBox 使用", "无需申请 API Key 就能浏览。", aliases=["注册"])
    for q, page in (
        ("CloverAI 搜索接入方法，能否联网？", guide),
        ("如何申请 API Key？", issuer),
        ("AtlasBox 要申请 API Key 吗？", intro),
        ("InkShell 怎么配置 CloverAI 联网搜索？", client),
    ):
        out = portal.search(db, [intro, client, guide, issuer], q, 2)
        assert out["results"][0]["citation"]["asset_id"] == page["asset_id"]


def test_translation_of_documents_needs_a_matching_approved_title(db):
    editor = add(db, "a.md", "DawnPad 翻译实战", "在工作区中选择文档。")
    other = add(db, "b.md", "文档配置", "替换翻译。")
    assert portal.preferred([editor], "我要翻译文档")
    assert not portal.preferred([other], "我要翻译文档")
    assert not portal.preferred([editor], "产品电压说明文档")
    assert not portal.preferred([editor], "翻译固件文档")


def test_client_and_product_sharing_an_ordinary_component_name(db):
    tool = add(db, "a.md", "DawnPad 配置", "安装软件。", aliases=["Nimbus Hub", "Hub", "Mini"])
    for q in ("Hub", "Mini 配置", "Hub 安装指南"):
        assert not portal.preferred([tool], q)
        assert not portal.mentions_service([tool], q)
    assert portal.mentions_service([tool], "Magnolia 和 Nimbus Hub 配置")
    assert portal.preferred([tool], "Nimbus Hub 配置")
    assert not portal.mentions_service([], "Nimbus Hub 配置")


def test_service_label_and_specific_failure_outweigh_incidental_hardware_terms(db):
    publishing = add(
        db,
        "publish.md",
        "培训发布审核服务",
        "按下发布按钮即可申请审核。\n\n## 分享\n\n先创建桌面端的网页链接。"
        "\n\n## 排障\n\n桌面端提交固件后超时，请检查审核记录。",
        aliases=["资料发布台"],
    )
    other = add(db, "steps.md", "固件提交步骤", "在桌面端提交固件。")
    docs = [other, publishing]
    for q, line in [
        ("培训发布审核服务提交固件后 timeout 如何处理？", 11),
        ("资料发布台怎样创建网页链接？", 7),
    ]:
        assert portal.preferred(docs, q)
        assert not portal.preferred([other], q)
        assert portal.search(db, docs, q, 1)["results"][0]["citation"] == knowledge._citation(
            publishing, line, line
        )


def test_generic_labels_and_public_platforms_need_one_shared_topic(db):
    product = add(
        db,
        "docs.md",
        "安装说明",
        "下载产品指南。\n\n## 安装教程\n\n以 CoreS3 为例，参考固件安装教程与 PDF。",
        aliases=["产品文档", "硬件设计", "管理工具", "设备服务", "M5Burner", "UIFlow2", "PDF"],
    )
    desktop = add(db, "tool.md", "调试服务", "安装内测版。", aliases=["桌面客户端"])
    for q in (
        "UIFlow2 桌面客户端",
        "M5Burner 固件烧录教程",
        "同事需要 M5Burner 下载",
        "管理工具怎么安装",
        "硬件设计文档下载",
        "设备服务使用说明",
        "查看产品文档 PDF",
        "M5Stack CoreS3 产品文档",
        "CoreS3 安装教程",
        "CoreS3 固件安装教程与 PDF",
        "Base LAN 固件安装教程与 PDF",
        "语音套件固件安装教程与 PDF",
    ):
        assert not portal.preferred(
            [desktop, product],
            q,
            passages=lambda query: portal.joint_evidence(db, query, lambda _: True),
        )


def test_named_application_can_document_a_board_without_claiming_its_public_manual(db):
    depot = add(
        db,
        "mixed.md",
        "FirmwareDepot 安装教程",
        "选择 CoreS3 后按流程安装固件。",
        aliases=["CoreS3"],
    )

    def check(query):
        return portal.joint_evidence(db, query, lambda _: True)

    assert not portal.preferred([depot], "CoreS3 安装教程", passages=check)
    assert portal.preferred([depot], "在 FirmwareDepot 里如何给 CoreS3 安装固件？", passages=check)


def test_one_subject_can_be_introduced_in_the_lead_but_not_in_another_file(db):
    content = "\n\n## 如何返工\n\n预审退回后修改颜色并重新提交。"
    topic = "拍摄规范与图像评审"
    first = add(db, "photo.md", topic, "本指南解释 BeamLab 的素材要求。" + content)
    second = add(db, "spec.md", topic, "预审适用于所有拍摄。" + content)
    q = "BeamLab 图像评审，预审退回后怎么修改颜色？"
    docs = [first, second]
    assert portal.rank_files(docs, q) == []
    assert not portal.preferred(docs, q)

    def with_ready(visible):
        def confirm(query):
            return portal.joint_evidence(db, query, lambda p: p == visible)

        return portal.preferred(docs, q, passages=confirm)

    assert with_ready(first) and not with_ready(second)
    rows = portal.search(db, docs, q, 5)["results"]
    assert [r["citation"] for r in rows] == [knowledge._citation(first, 7, 7)]
    assert not portal.search(db, docs, "GlobeApp 和 " + q, 5)["results"]


@pytest.fixture
def service_limits(db):
    return [
        add(
            db,
            "submit.md",
            "飞行项目填报中心",
            "支持上传单据和申请设备。"
            "\n\n## 上传配额\n\n每天最多上传 6 个附件，单份大小不得超过 25MB。"
            "\n\n导出结果保留 14 天，到期自动清理。"
            "\n\n## 预警\n\n计算完成后展示进度百分比，使用进度条查看。",
        ),
        add(
            db,
            "draft.md",
            "打样评估中心",
            "1. 进入项目后创建副本。\n2. 打开分析页面。\n3. 导出结果。"
            "\n\n## 编译\n\n处理时间最长 5 分钟。"
            "\n\n测试机型号为 YX340，固件 7.3.1。"
            "\n\n## 领取样品\n\n领取份数，建议 3–5。",
        ),
    ]


@pytest.mark.parametrize(
    "q,doc,line",
    [
        ("飞行项目填报中心导出结果保留多少天？", 0, 9),
        ("飞行项目填报中心每天最多上传几个附件？", 0, 7),
        ("飞行项目填报中心单份附件上限是多少 MB？", 0, 7),
        ("飞行项目填报中心怎样看进度百分比？", 0, 13),
        ("打样评估中心固件编译最长要多少分钟？", 1, 9),
        ("打样评估中心建议领取多少份？", 1, 15),
    ],
)
def test_numeric_evidence_requires_the_requested_quantity(db, service_limits, q, doc, line):
    assert portal.preferred(service_limits, q)
    first = portal.search(db, service_limits, q, 1)["results"][0]
    assert first["citation"] == knowledge._citation(service_limits[doc], line, line)


@pytest.mark.parametrize(
    "q",
    [
        "飞行项目填报中心可以保留多少 GB 的备份？",
        "飞行项目填报中心最多能上传多少个视频？",
        "飞行项目填报中心进度条的准确百分比是多少？",
        "飞行项目填报中心怎么升级会员才能设置企业主题背景？",
        "打样评估中心可以生成多少份副本？",
        "打样评估中心的测试机支持多少个并发任务？",
        "打样评估中心的预览链接多少天过期？",
        "打样评估中心导出服务承诺多少分钟处理完毕？",
        "打样评估中心的编译配额是多少？",
        "打样评估中心的打印精度是多少 DPI？",
    ],
)
def test_list_markers_versions_and_unrelated_limits_are_not_evidence(db, service_limits, q):
    assert portal.preferred(service_limits, q)
    assert portal.search(db, service_limits, q, 5) == {
        "outcome": "not_found",
        "total": 0,
        "results": [],
    }


@pytest.mark.parametrize(
    "question, correct, unrelated",
    [
        (
            "导出净重会保留几位小数？",
            "导出净重保留两位小数。",
            "导出净重时由一位同事确认，记录编码保留 8 位。",
        ),
        (
            "导出结果有小数时会自动舍入到多少位？",
            "导出结果的小数位保留 3 位。",
            "导出结果的编号保留 3 位，小数如何舍入见业务规则。",
        ),
        (
            "同一草稿最多能连续延期几次？",
            "同一草稿最多延期两次。",
            "同一草稿预览一次。延期需要申请，每月最多提交三次。",
        ),
        (
            "每天最多可以重试多少次？",
            "每天最多重试 3 次。",
            "不要连续重试。每天最多可以导出一次。",
        ),
    ],
)
def test_precision_and_repetition_need_values_for_the_requested_operation(
    db, question, correct, unrelated
):
    title = "飞行项目填报中心"
    q = title + question
    page = add(db, "submit.md", title, unrelated + "\n\n" + correct)
    other = add(db, "draft.md", title, unrelated)
    _paired_excerpt(db, [page, other], q, page, 5)
    assert not portal.search(db, [other], q, 5)["results"]


def test_limits_are_specific_to_the_field_period_and_direction(db):
    title = "飞行项目填报中心"
    page = add(
        db,
        "fields.md",
        title,
        "净重保留两位小数，每天最多重试 3 次。延期后每周最多提交 2 次。结果可下载一次。",
    )
    for q in ["每天最多能重试几次？", "每天最多几次重试？", "净重带小数时会舍入到几位？"]:
        _paired_excerpt(db, [page], title + q, page, 3)
    for q in [
        "毛重带小数时会舍入到几位？",
        "每周最多能重试几次？",
        "每天至少要重试几次？",
        "每天最多能延期几次？",
        "最多能下载几次？",
        "每天延期次数上限是多少？",
    ]:
        assert not portal.search(db, [page], title + q, 1)["results"]
    labelled = add(db, "quota.md", title, "每日延期次数上限为 3。")
    _paired_excerpt(db, [labelled], title + "每天延期次数上限是多少？", labelled, 3)


@pytest.mark.parametrize(
    "q",
    [
        "预览工具安装失败，下载超时怎么办？",
        "压缩包导入后报错，应该怎么处理？",
        "worker.toml 应该保存在哪个目录？",
        "Where should I put the plugin config file?",
        "The asset download failed. How do I restart it?",
        "替换项目中的资源文件以后，还能使用之前的预览吗？",
        "准备编辑产品图时要画几个标注？",
        "如何给照片添加标注？",
        "How do I annotate a product image?",
        "图片里的蒙版在哪儿编辑？",
    ],
)
def test_file_in_a_procedure_is_not_a_request_for_an_original(q):
    assert portal.procedure(q)


@pytest.mark.parametrize(
    "q",
    [
        "下载 firmware.ini",
        "下载 host-config.json，发我源文件",
        "找不到新版本，给我旧版的原理图",
        "GridPad 启动失败怎么排查，顺便下载底座的 PDF",
        "Installation failed. Send me the original file.",
        "修改版图纸的原始附件",
        "取一份控制器的数据手册，核对第 6 页",
        "MaplePad 屏幕分辨率和尺寸图 PNG",
        "下载 MaplePad 带标注的产品图",
        "请给我照片原件，我想给它添加标注",
        "Can you send me an annotated product image?",
    ],
)
def test_delivery_is_preserved_even_alongside_a_question(q):
    assert not portal.procedure(q)


def test_editor_privacy_settings_do_not_fall_through_to_incidental_api_words(db, manuals):
    for q in (
        "WindPen 怎么设置仓库索引的隐私模式？",
        "How do I configure codebase privacy in my editor?",
        "编辑器里如何开启代码库隐私保护？",
    ):
        assert portal.local_request(q)
        assert portal.preferred(manuals, q)
        assert not portal.search(db, manuals, q, 4)["results"]
    for q in ("UIFlow2 Display.setCursor(x, y)", "摄像头的隐私遮挡如何控制？", "索引库的位置"):
        assert not portal.local_request(q)
        assert not portal.preferred(manuals, q)


def test_incidental_aspect_and_subject_do_not_dominate_an_instruction(db):
    filler = add(db, "home.md", "Maple 工作区", "Maple 已经把图标导入。")
    steps = add(db, "actions.md", "Maple 工作区", "撤销上次操作。")
    out = portal.search(db, [filler, steps], "Maple 已经把东西导入，怎么撤销上次操作？", 2)
    assert out["results"][0]["citation"]["asset_id"] == steps["asset_id"]
    assert not {"已经", "经把"} & portal._Query([filler], "Maple 已经把文件导入").words


def test_incidental_generic_term_cannot_displace_a_section_instruction(db):
    guide = add(db, "study.md", "课件下载", "单击链接下载课件。\n\n- AI\n- IoT")
    out = portal.search(db, [guide], "AI 课件在哪下载？", 2)
    assert out["results"][0]["snippet"] == "单击链接下载课件。"


def test_title_echo_must_not_displace_a_fault_procedure(db):
    guide = add(
        db,
        "drawing.md",
        "网页绘图教程",
        "在网页绘图环境中运行演示。\n\n## 故障排查\n\n演示无法启动，请检查网页缓存。",
    )
    q = "网页绘图演示起不来，要查运行环境吗？"
    assert "检查网页缓存" in portal.search(db, [guide], q, 1)["results"][0]["snippet"]


def test_platform_and_diagnostic_aliases_require_same_passage(db):
    one = add(db, "one.md", "安装包", "打开苹果菜单，查看处理器系列。")
    two = add(db, "two.md", "安装包", "在其他设备上查看处理器系列。")
    data = portal.search(db, [one, two], "Mac 怎么查看处理器系列？", 2)
    assert [r["citation"]["asset_id"] for r in data["results"]] == [one["asset_id"]]
    guide = add(db, "upload.md", "上传", "请把错误信息交给管理员。")
    data = portal.search(db, [guide], "上传报错时找维护人员", 2)
    assert data["results"][0]["snippet"] == "请把错误信息交给管理员。"


def test_existing_item_guides_excerpt_selection_without_adding_unrelated_tools(db):
    doc = add(
        db,
        "stage.md",
        "StagePad 资源",
        "长期同步素材时，照片可以放入项目。\n\n## 内容\n\n- 实景照片\n- 三维场景",
    )
    q = "用 StagePad 长期同步素材时，项目里除了实景照片还可以放什么？"
    row = portal.search(db, [doc], q, 3)["results"][0]
    assert "实景照片" in row["snippet"] and "三维场景" in row["snippet"]
    assert not portal.search(db, [doc], q.replace("StagePad", "BirchPad"), 3)["results"]


def test_equal_coverage_prefers_the_task_over_repeating_the_application(db):
    app = add(
        db,
        "order.md",
        "CloudSlate 报表导出",
        "CloudSlate 报表 issueCount 值列于配置。\n\n导出 issueCount 时，循环不能立即重试。",
    )
    q = "CloudSlate 报表导出，issueCount 会让循环停止吗？"
    _paired_excerpt(db, [app], q, app, 5)
    _paired_excerpt(db, [app], "CloudSlate 报表导出 issueCount", app, 3)
    assert not portal.search(db, [app], q.replace("issueCount", "jobCount"), 1)["results"]


@pytest.mark.parametrize("host", ["笔记本", "电脑"])
def test_host_dependency_is_distinct_from_the_paired_client(db, host):
    setup = "手机配对之后，OrbitRelay 在手机显示图标。"
    instruction = f"OrbitRelay 在{host}保持运行时才会转发提醒消息。"
    app = add(db, "relay.md", "OrbitRelay 消息", setup + "\n\n" + instruction)
    mobile = add(db, "mobile.md", "OrbitRelay 手机", setup)
    q = f"手机已经完成 OrbitRelay 配对，办公{host}休眠后为什么没有提醒消息？"
    _paired_excerpt(db, [app], q, app, 5)
    assert not portal.search(db, [mobile], q, 1)["results"]
    _paired_excerpt(db, [app], "OrbitRelay 手机配对后会显示图标吗？", app, 3)
    unrelated = add(
        db,
        "other.md",
        "OrbitRelay 消息",
        setup + f"\n\nOrbitRelay 在办公{host}运行时可开启控制台。",
    )
    assert not portal.search(db, [unrelated], q, 1)["results"]


def test_host_state_cannot_be_substituted_for_a_hardware_question(db):
    page = add(
        db,
        "host.md",
        "OrbitRelay 消息",
        "OrbitRelay 在电脑运行，CoreS3 只能转发消息。",
    )
    q = "手机已经完成 OrbitRelay 配对，办公电脑关机时 CoreS3 消息寄存器地址？"
    assert not _with_passages(db, [page], q)
    assert not portal.search(db, [page], q, 1)["results"]


def test_a_request_for_permission_prefers_instructions_about_that_action(db):
    app = add(
        db,
        "release.md",
        "InkDesk 项目出图",
        "## 提交成果\n\n提交成果时，列出项目、出图和底稿。"
        "\n\n不要把项目底稿作为交付物，先生成最终版本。",
        aliases=["底稿"],
    )
    q = "InkDesk 提交成果时用项目底稿可行吗？"
    _paired_excerpt(db, [app], q, app, 7)
    _paired_excerpt(db, [app], "InkDesk 提交成果要列出什么？", app, 5)
    other = add(
        db,
        "extra.md",
        "InkDesk 项目出图",
        "## 提交成果\n\n提交成果时，列出项目、出图和底稿。\n\n归档项目底稿。不要上传个人照片。",
        aliases=["底稿"],
    )
    _paired_excerpt(db, [other], q, other, 5)


def test_service_rules_only_read_the_winning_passage_from_the_compact_index(db, monkeypatch):
    page = add(
        db,
        "preview.md",
        "CanvasKit 输出",
        "项目底稿需归档。不要上传个人照片。\n\n不得将项目底稿发给第三方。",
    )
    index = portal.DocumentIndex()
    portal.search(db, [page], "CanvasKit 输出设置", 1, index=index)
    reads = []
    original = portal.Hit.read

    def track(hit, db, asset):
        reads.append(hit.point.line)
        return original(hit, db, asset)

    monkeypatch.setattr(portal.Hit, "read", track)
    result = portal.search(db, [page], "CanvasKit 项目底稿发给第三方可以吗？", 1, index=index)
    assert result["results"][0]["citation"] == knowledge._citation(page, 5, 5)
    assert reads == [5]


def test_reusable_workflow_ends_with_its_verification_section(db):
    app = add(
        db,
        "section.md",
        "CloudDesk 渲染插件安装",
        "本文演示 CloudDesk 插件安装，以及交付前检查渲染结果的流程。"
        "\n\n## 安装说明\n\n先添加插件。"
        "\n\n## 检查输出\n\n检查渲染结果是否包含透明通道。",
    )
    q = "先完成 CloudDesk 渲染插件安装，交付前要检查什么结果？"
    assert portal.search(db, [app], q, 1)["results"][0]["citation"] == knowledge._citation(app, 11, 11)
    intro = portal.search(db, [app], "CloudDesk 渲染插件安装教程", 1)["results"][0]
    assert intro["citation"] == knowledge._citation(app, 3, 3)


def test_exact_field_in_visible_service_beats_split_tokens_in_another_step(db):
    app = add(
        db,
        "events.md",
        "EventBus 任务推送",
        "EventBus 推送队列的列表入口。\n\n## 事件"
        "\n\nEventBus 推送队列 topic 对应的 ready 事件，事件推送日志。"
        "\n\n事件 topic_ready 推送给订阅者。",
    )
    q = "EventBus 里的 topic_ready 事件推送给谁？"
    assert not portal.preferred([app], q)
    assert portal.preferred(
        [app], q, passages=lambda query: portal.joint_evidence(db, query, lambda _: True)
    )
    assert not portal.rank_files([app], q)
    assert portal.search(db, [app], q, 1)["results"][0]["citation"] == knowledge._citation(app, 9, 9)


def _with_passages(db, docs, q, ready=lambda _: True):
    return portal.preferred(docs, q, passages=lambda query: portal.joint_evidence(db, query, ready))


@pytest.mark.parametrize("rate", ["12.5 kHz", "12.5kHz"])
@pytest.mark.parametrize("printed", ["12.5 kHz", "12.5kHz"])
def test_numeric_constraint_preserves_literal_quantity_and_requires_same_passage(db, rate, printed):
    studio = add(
        db,
        "export.md",
        "LarkDesk 工作台",
        f"Aurora Packet 导出可选 5 kHz。\n\n导出 Aurora Packet 时可选 {printed}，附字幕。",
    )
    q = f"LarkDesk 导出 Aurora Packet 时能选 {rate} 并带字幕吗？"
    assert not portal.preferred([studio], q)
    assert _with_passages(db, [studio], q)
    assert not _with_passages(db, [studio], q, lambda _: False)
    _paired_excerpt(db, [studio], q, studio, 5)
    for unsupported in (q.replace(rate, "2.5 kHz"), q.replace("Packet", "UnknownKit")):
        assert not _with_passages(db, [studio], unsupported)
        assert not portal.search(db, [studio], unsupported, 1)["results"]


def test_a_named_tool_requires_the_literal_identifier_in_the_ready_guide(db):
    page = add(
        db,
        "plugins.md",
        "CaskDesk 插件",
        "启用 `render_vector` 后，刷新工具栏无效时重启应用。",
    )
    other = add(
        db,
        "jobs.md",
        "CaskDesk 任务",
        "启用 render 之后刷新工具栏，选择 vector。",
    )
    q = "CaskDesk 启用 render_vector 后刷新工具栏还没反应，怎么办？"
    docs = [page, other]
    assert not portal.preferred(docs, q)
    assert _with_passages(db, docs, q)
    assert not _with_passages(db, docs, q, lambda item: item is other)
    assert not _with_passages(db, docs, q.replace("render_vector", "vector_render"))
    assert not portal.search(db, [other], q, 1)["results"]
    _paired_excerpt(db, docs, q, page, 3)


def test_named_section_can_supply_a_tool_only_for_its_own_matching_steps(db):
    title = "CaskDesk 插件"
    heading = "## 开启 `render_vector`"
    step = "\n\n刷新工具栏无效时先重启应用。"
    q = "CaskDesk 开启 render_vector 后刷新工具栏还没反应，怎么办？"
    for i, content in enumerate(
        [
            heading,
            heading + "\n\n另见项目目录。",
            heading + "\n\n## 另一个插件" + step,
            "## 开启 render 与 vector" + step,
            heading.replace("render_vector", "render_vector_v2") + step,
        ]
    ):
        other = add(db, f"other{i}.md", title, content)
        assert not _with_passages(db, [other], q)
        assert not portal.search(db, [other], q, 1)["results"]
    guide = add(db, "steps.md", title, heading + step)
    assert _with_passages(db, [guide], q)
    _paired_excerpt(db, [guide], q, guide, 5)
    mention = add(db, "notice.md", title, heading + "\n\n工作电流另见资料。")
    detail = "CaskDesk 插件 render_vector 的工作电流？"
    assert not _with_passages(db, [mention], detail)
    assert not portal.search(db, [mention], detail, 1)["results"]


def test_a_lookup_heading_is_not_a_read_instruction(db):
    title = "企业知识库 MCP 接入"
    heading = "## 用 search 和 read 回读项目附件"
    q = "MCP 怎样用 search 回读项目附件？"
    empty = add(db, "outline.md", title, heading)
    assert not portal.search(db, [empty], q, 1)["results"]
    guide = add(db, "steps.md", title, heading + "\n\n用 read.line 回读原文。")
    _paired_excerpt(db, [guide], q, guide, 5)


def test_secondary_identifiers_and_the_operation_must_be_in_the_same_passage(db):
    app = add(
        db,
        "main.md",
        "CaskDesk 工作台",
        "导出 Aurora Packet 时可选字幕语言。",
    )
    separate = add(
        db,
        "other.md",
        "CaskDesk 任务",
        "Aurora Packet 可用于其他操作。\n\n导出完成后调整字幕。",
    )
    q = "CaskDesk 导出 Aurora Packet 时能带字幕吗？"
    assert not portal.preferred([app], q)
    assert _with_passages(db, [app], q)
    assert not _with_passages(db, [separate], q)
    assert not _with_passages(db, [app, separate], q, lambda doc: doc is separate)
    assert not _with_passages(db, [app], q.replace("字幕", "编码"))
    assert not _with_passages(db, [app], q.replace("Packet", "Worker"))
    assert not _with_passages(db, [app], q + "请提供寄存器地址。")
    another = add(db, "publish.md", "CaskDesk 任务", "发布 Aurora Packet 时支持插入水印。")
    assert _with_passages(db, [another], "CaskDesk 发布 Aurora Packet 时支持水印吗？")


@pytest.mark.parametrize(
    "topic",
    [
        "工作电流",
        "供电范围",
        "工作温度范围",
        "电池容量",
        "按键数量",
        "功耗",
        "接口数据帧",
        "图像传感器型号",
        "装配重量",
        "输出功率",
        "最大发射功率",
    ],
)
def test_an_unrecognized_product_detail_is_not_a_service_action(db, topic):
    example = add(
        db,
        "extra.md",
        "CaskDesk 插件",
        f"此处用 Borne 演示如何显示字段，{topic}需再查产品资料。",
    )
    assert not _with_passages(db, [example], f"CaskDesk Borne 的{topic}是什么？")


@pytest.mark.parametrize("prefix", ["CoreS3", "UIFlow2", "Arduino", "M5Stack", "Hub"])
def test_a_parameter_or_method_in_a_public_example_is_not_a_named_service(db, prefix):
    page = add(db, "tips.md", f"{prefix} 工具", "使用 `sample_start` 选择 Aurora Packet 12.5 kHz。")
    for target in ("sample_start", "Aurora Packet 12.5 kHz"):
        assert not _with_passages(db, [page], f"{prefix} 怎么使用 {target}？")


def test_a_named_app_cannot_turn_unknown_part_numbers_or_a_device_fact_into_service_tasks(db):
    page = add(
        db,
        "catalog.md",
        "LarkDesk 工作台",
        "控制器 LarkDesk WX989 的 Borne 系列输出 3.3 V。开启 `power_mode` 可在工具栏预览。",
    )
    for q in [
        "LarkDesk WX989 输出 3.3 V 吗？",
        "LarkDesk Borne 3.3 V",
        "LarkDesk WX989 的 power_mode 字段怎么在工具栏预览？",
        "LarkDesk Borne 的输出电压是 3.3 V 吗？",
    ]:
        assert not _with_passages(db, [page], q)


def test_old_interface_reference_requires_a_version_warning_not_a_claim_about_the_api(db):
    name = "PocketShelf 离线资料"
    note = add(
        db,
        "sync.md",
        name,
        "PocketShelf 的同步目录可能保留 NimbusKit 旧文档，不能据此判断当前版本支持的功能。",
    )
    intro = add(db, "folder.md", name, "PocketShelf 在同步目录里整理 NimbusKit 当前版本的资料。")
    q = "在 PocketShelf 的同步目录看到 NimbusKit 旧接口，能据此判断当前版本还支持吗？"
    _paired_excerpt(db, [intro, note], q, note, 3)
    assert _with_passages(db, [intro, note], q)
    assert not portal.search(db, [intro], q, 1)["results"]
    for unsupported in [
        q.replace("NimbusKit", "FernSDK"),
        q.replace("旧接口", "旧 API"),
        q.replace("旧接口", "HTTP API"),
        "PocketShelf 同步目录里 NimbusKit 的接口怎么调用？",
        "PocketShelf 里 NimbusKit 的接口参数有哪些？",
        "PocketShelf 同步目录中的 NimbusKit 当前接口说明",
        "PocketShelf 同步目录里的 NimbusKit 旧接口，如何确认当前寄存器地址？",
        "PocketShelf 同步目录说明了 NimbusKit 当前接口的引脚吗？",
    ]:
        assert not portal.search(db, [note], unsupported, 1)["results"]


def test_a_condition_and_the_ui_location_select_the_original_instruction(db):
    app = add(
        db,
        "preview.md",
        "WaveBox 信号预览",
        "在入口页调节预览信号。\n\n## 调节\n\n退出之前保存信号源。\n\n修改线路后重新载入信号源。",
    )
    menu = add(db, "menu.md", "WaveBox 列表", "左侧可以找回收藏记录。\n\n## 右侧\n\n显示最近记录。")
    for q, doc, n in [
        ("WaveBox 修改线路以后，信号预览还需要重新载入吗？", app, 9),
        ("WaveBox 退出之前如何处理信号源？", app, 7),
        ("WaveBox 列表左边的记录包括什么？", menu, 3),
    ]:
        first = portal.search(db, [app, menu], q, 1)["results"][0]
        assert first["citation"] == knowledge._citation(doc, n, n)


def test_language_and_web_content_do_not_imply_the_wrong_client(db):
    article = add(db, "tool.md", "团队知识库 Skill 和 MCP 操作指南", "在 Linux 上导入 profile。")
    q = "Knowledge base Skill on Linux, should I import a profile?"
    assert portal.preferred(
        [article], q, passages=lambda query: portal.joint_evidence(db, query, lambda _: True)
    )
    assert portal.search(db, [article], q, 1)["results"][0]["citation"] == knowledge._citation(
        article, 3, 3
    )
    tool = add(db, "merge.md", "工具选择指南", "多个 PDF 合并后可直接导出。")
    q = "怎样选择适合合并多个 PDF 并导出的工具，网页问答能做吗？"
    assert portal.search(db, [tool], q, 1)["results"][0]["citation"] == knowledge._citation(tool, 3, 3)
    assert not portal.search(db, [tool], "网页端怎么合并多个 PDF？", 1)["results"]


def test_document_feedback_needs_a_visible_matching_title(db):
    page = add(db, "review.md", "M5Stack 文档反馈与跟进", "举例说明问题。")
    other = add(db, "other.md", "M5Stack 文档教程", "这里有反馈。")
    q = "M5Stack 官方文档有误，怎样反馈？"
    assert portal.preferred([page], q)
    assert not portal.preferred([other], q)
    assert not portal.preferred([page], "M5Stack 官方文档示例")
    assert not portal.preferred([page], "CoreS3 引脚文档的信号反馈是什么？")
