"""Natural qualifiers must pick a source, never weaken permissions or hard filters."""

from types import SimpleNamespace

import pytest

from kb import handbook_search as search
from kb import handbook_terms as terms
from tests.handbook_fixture import H, P, ask, dataset, identity


def case(role, name, text, *, family="peripheral", aliases=None):
    metadata = {"status": "published", "tests": []}
    if role == "test":
        metadata.update(status="confirmed", tests=[{"line_start": 1, "line_end": 2, "important": True}])
    return {
        "asset_id": name,
        "title": name,
        "aliases": aliases or [name],
        "role": role,
        "family": family,
        "handbook": metadata,
        "_body": text,
    }


def find(q, pages, criteria=None, visible=None):
    options = SimpleNamespace(q=q, filters={}, criteria=criteria)
    return search._matches(pages if visible is None else visible, options, pages)


def feature(name, heading="高亮测试", text="绿字"):
    return case("test", name, "## " + heading + "\n" + text)


def test_screen_and_controller_with_same_technology_keep_separate_identities():
    pages = [feature("EL", "亮度测试", "检查显示"), case("chip", "E51", "EL 总线 SPI 控制器")]
    for q, role in [("EL 方案库里哪款控制器", "chip"), ("EL 亮度测试", "test")]:
        rows, state, _ = find(q, pages)
        assert state == "found" and {p.asset["role"] for _, p in rows} == {role}
        assert not find(q, pages, visible=[p for p in pages if p["role"] != role])[0]


def test_a_signal_shared_with_another_feature_needs_explicit_part_evidence():
    pages = [feature("PortB"), feature("PortC", "插针复用", "Z92 模组占用 PortB，核对针脚")]
    rows, state, _ = find("PortB 在 Z92 的针脚测试", pages)
    assert state == "found" and [p.asset["title"] for _, p in rows] == ["PortC"]
    assert find("PortB 在 Z920 的针脚测试", pages)[1] == "insufficient_evidence"


def test_subject_after_an_exclusion_is_preserved():
    pages = [feature("PlugA"), feature("PlugB")]
    for sep in ("而是", "，", "。", ","):
        rows, state, _ = find(f"不是 PlugA{sep}PlugB 测试", pages)
        assert state == "found" and [p.asset["title"] for _, p in rows] == ["PlugB"]


def test_explicit_only_battery_prioritises_the_intended_heading():
    pages = [
        feature("Base", "USB 独立供电", "电池拔掉"),
        feature("Expansion", "电池独立供电", "USB 拔掉"),
    ]
    rows, state, _ = find("USB 拔了，只靠电池做供电测试", pages)
    assert state == "found" and rows[0][1].heading.startswith("电池")


def test_chip_file_hint_does_not_establish_a_chip_model_or_infer_a_version():
    pages = [case("chip", "E51", "## 资料\nZ82 调试 V2.1.pdf")]
    assert find("器件方案 Z82 文件 V2.1 入库了吗", pages)[1] == "found"
    assert find("器件方案 Z82 文件 V2.2 入库了吗", pages)[1] == "insufficient_evidence"
    assert find("Z82 芯片总线", pages)[1] == "insufficient_evidence"


def test_matching_existing_document_disambiguates_a_common_section():
    pages = [
        case("procedure", "Setup", "# Setup\n## 开发输入\n协议\n## 操作\n序号"),
        case("procedure", "Setup B", "# Setup B\n## 开发输入\n协议\n## 操作\n模块"),
    ]
    rows, state, _ = find("模块开发之前先准备哪些协议", pages)
    assert state == "found" and rows[0][1].asset["title"] == "Setup B"
    assert rows[0][1].first == 2


@pytest.mark.parametrize(
    "q,subject",
    [
        ("屏种还没确定，坏点测试", "显示屏"),
        ("只知道产品类型，插拔测试", "产品类别"),
        ("无线测试，没看到用的哪种通信", "通信方式"),
        ("什么动作能唤醒", "唤醒来源"),
    ],
)
def test_missing_conditions_return_options_and_request_scope(q, subject):
    pages = [feature(s, "坏点、无线通信、插拔及唤醒", "产品类型") for s in ("ScreenA", "ScreenB")]
    rows, state, hint = find(q, pages)
    assert state == "ambiguous" and subject in hint
    assert {p.asset["title"] for _, p in rows} == {"ScreenA", "ScreenB"}


def test_uncertain_question_keeps_filtered_candidates_flagged_for_review():
    with dataset() as (store, db, _):
        user = identity(db, [H])
        result = ask(
            store, db, user, q="产品型号还没确定，哪一个高亮支路", criteria={"important": True}
        )
        assert result["outcome"] == "ambiguous" and result["clarification"]
        assert len(result["results"]) == 2
        assert all(
            r["review_required"] and r["citation"]["handbook"]["important"] for r in result["results"]
        )
        assert not store.models.called


@pytest.mark.parametrize(
    "q",
    [
        "上周工作汇总怎么提交",
        "MIS 交接条件",
        "样板改版测试准备",
        "功耗采样报告用哪个工具",
        "UIFlow2 适配提交到哪个分支",
        "VA Meter 空载校准",
        "功耗台架测量边界",
        "关机后如何检查倒灌",
    ],
)
def test_natural_workflow_stays_local_and_uses_authorised_pages(q):
    assert terms.private(q)
    with dataset() as (store, db, _):
        result = ask(store, db, identity(db, [P, H]), q=q)
        assert result["retrieval"]["reason"] == "handbook" and not store.models.called


@pytest.mark.parametrize(
    "q", ["Orbit93 功耗是多少", "VA Meter 产品规格", "UIFlow2 的 API 用法", "芯片 PDF 第 3 页"]
)
def test_ordinary_product_queries_do_not_request_the_handbook(q):
    assert not terms.requested(SimpleNamespace(q=q, collections=[], filters={}, criteria=None))


def test_tool_notes_are_sections_not_test_verdicts_or_archive_metadata():
    page = case(
        "reference",
        "功耗工具使用说明",
        "# 功耗工具使用说明\n\n仅限内网查阅。工具包整理稿，待复核。\n\n"
        "## 读数范围\n|稳定段|休眠|\n|完整工作窗口|周期|\n\n"
        "## 稳定段\n统计功耗，忽略全窗口内的瞬态。\n\n来源包 SHA-256：" + "3" * 64,
    )
    pages = [feature("功耗"), page]
    rows, state, _ = find("功耗工具如何选择稳定段还是全窗口", pages)
    assert state == "found" and rows[0][1].heading == "读数范围"
    assert [(p.first, p.last) for p in search._blocks(page, page["_body"])] == [(5, 7), (9, 10)]
    assert not find("功耗工具需要多少秒", pages)[0]
    only = SimpleNamespace(status=None, important=True)
    rows, _, _ = find("功耗工具", pages, criteria=only)
    assert all(p.point and p.point["important"] for _, p in rows)


def test_a_file_review_notice_is_not_a_criterion_status_filter():
    pages = [case("chip", "E82", "器件资料待核对"), feature("对照")]
    rows, state, _ = find("E82 芯片手册仍为待核对", pages)
    assert state == "found" and rows[0][1].asset["title"] == "E82"
    assert not find("E82 已确认的测试", pages)[0]


def test_equipment_variants_in_one_table_require_a_discriminator():
    page = case(
        "procedure",
        "交接材料",
        "## 交接\n| AX92 (主机模块) | 左侧 |\n| AX92（治具模块） | 右侧 |",
    )
    assert find("AX92 交接", [page])[1] == "ambiguous"
    assert find("AX92 治具模块交接", [page])[1] == "found"
    assert find("AX92 主机模块和治具模块交接", [page])[1] == "ambiguous"
    page["_body"] = page["_body"].replace("治具模块", "主机模块")
    assert find("AX92 交接", [page])[1] == "found"


def test_repeated_test_steps_with_distinct_counts_need_an_operation():
    page = feature("E82", "供电插入", "插入 7 次")
    page["_body"] += "\n## 供电拔出\n拔出 10 次"
    page["handbook"]["tests"].append({"line_start": 3, "line_end": 4, "important": False})
    rows, state, _ = find("E82 供电测试重复几次", [page])
    assert state == "ambiguous" and len(rows) == 2
    assert find("E82 供电拔出几次", [page])[1] == "found"
