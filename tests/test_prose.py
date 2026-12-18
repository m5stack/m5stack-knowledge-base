"""Synthetic instructions, distractors and evidence boundaries on local pages."""

import sqlite3
from copy import deepcopy

import pytest

from kb import knowledge, prose


@pytest.fixture
def page():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def add(body, sid="a", **changes):
        asset = {
            "asset_id": sid,
            "doc_id": "doc-" + sid,
            "revision": 4,
            "collection": "products-docs",
            "product": "Widget19",
            "sku": "X010",
            "version": "v3.2",
            "path": sid + ".md",
            **changes,
        }
        knowledge.publish(db, asset, knowledge.parse(asset, body.encode()))
        return {sid: asset}

    try:
        yield db, add
    finally:
        db.close()


def initial(*, outcome="found", **filters):
    return {
        "resolved_filters": filters or {"product": "Widget19"},
        "outcome": outcome,
        "total": 1,
        "results": [{"type": "fact", "attribute": "主控", "value": "QX110", "key": "soc"}],
    }


def test_topic_fact_is_not_an_answer_to_an_installation_question(page):
    db, add = page
    explanation = "安装排线时应将标记面朝向主控，按下锁扣后确认排线已固定。"
    scope = add(
        "## 产品介绍\n\n排线的标记面朝向主控。\n\n## 排线的标记面\n\n"
        + explanation
        + "\n\n## 规格参数\n\n|项目|参数|\n|---|---|\n|主控|QX110|"
    )
    previous = initial()
    saved = deepcopy(previous)
    q = "把排线装到主控时，标记面应该朝向哪里？"
    full = prose.refine(db, scope, q, ["soc"], "search", previous)
    assert previous == saved and full is not previous
    assert full["outcome"] == "found" and full["total"] == 2
    first = full["results"][0]
    assert first["type"] == "passage" and first["snippet"] == explanation
    assert first["heading"] == "排线的标记面" and first["version"] == "v3.2"
    assert first["product"] == "Widget19" and first["sku"] == "X010"
    assert first["citation"] == {
        "asset_id": "a",
        "parser_version": knowledge.PARSER_VERSION,
        "doc_id": "doc-a",
        "collection": "products-docs",
        "revision": 4,
        "line_start": 7,
        "line_end": 7,
    }
    assert "matched_keys" not in first and "value" not in first
    limited = prose.refine(db, scope, q, ["soc"], "search", previous, limit=1)
    assert limited["total"] == 2 and limited["results"] == [first]
    request = {"q": "X010 " + q, "limit": 1}
    answer = knowledge.query(db, list(scope.values()), request, "search")
    assert answer["outcome"] == "found" and answer["results"] == [first]
    assert "coverage" not in answer
    fact = knowledge.query(db, list(scope.values()), request, "facts")
    assert fact["results"][0]["value"] == "QX110"


def test_recommendation_needs_a_shared_subject_and_the_source_advice(page):
    db, add = page
    source = "长期存放时建议选用干燥且不透光的收纳袋。"
    scope = add(
        "## 收纳袋\n\n- 收纳袋\n\n材料 | 收纳袋\n\n户外运动时推荐选用耐磨收纳袋。\n\n"
        "## 存放说明\n\n" + source
    )
    prior = initial(sku="X010")
    answer = prose.refine(db, scope, "长期存放时，推荐哪种收纳袋？", [], "search", prior)
    assert answer["total"] == 1 and answer["results"][0]["snippet"] == source
    assert prose.refine(db, scope, "最好购买哪种防尘罩？", [], "search", prior) is prior


@pytest.mark.parametrize(
    "q",
    [
        "推荐哪种收纳袋适合户外活动？",
        "户外活动时，推荐哪种收纳袋？",
        "请问在户外活动时推荐哪种收纳袋？",
        "推荐哪种收纳袋用于航空运输？",
        "在潮湿环境下应该如何选择收纳袋？",
    ],
)
def test_advice_for_a_different_use_must_not_be_promoted(q, page):
    db, add = page
    scope = add("长期存放时建议选用干燥且不透光的收纳袋。")
    result = prose.refine(db, scope, q, [], "search", initial())
    assert result["outcome"] == "not_found" and not result["results"] and result["total"] == 0
    result = knowledge.query(db, list(scope.values()), {"q": "Widget19 " + q}, "search")
    assert result["outcome"] != "found" and not result["results"]


def test_callout_survives_but_headings_and_empty_feature_lists_are_not_explanations(page):
    db, add = page
    callout = r"\#> 适配提示 | 显示器需要支持镜像模式，否则无法完成画面翻转。"
    scope = add(
        "## 镜像模式\n\n- 显示器\n- 镜像模式\n\n"
        "| 显示器可支持镜像模式 | 旧值 |\n\n## 兼容性\n\n" + callout
    )
    prior = initial(outcome="insufficient_evidence")
    result = prose.refine(db, scope, "显示器要兼容哪种镜像模式？", ["display"], "search", prior)
    assert result["outcome"] == "found" and result["total"] == 1
    assert result["results"][0]["snippet"] == callout
    assert prose.refine(db, scope, "如何校准显示器？", ["display"], "search", prior) is prior


def test_protocol_and_mode_cannot_be_borrowed_from_another_sentence_or_revision(page):
    db, add = page
    scope = add(
        "## UART\n\nSPI 可以长按按钮恢复出厂设置。\n\n"
        "UART 已连接。SPI 可以长按按钮恢复出厂设置。\n\n"
        "UART-A 可以按下侧键恢复出厂设置。\n\n"
        "待机时保持原设置。充电时可以通过侧键关闭背光。"
    )
    hidden = add("UART 可以通过旋钮恢复出厂设置。", sid="other", revision=5)
    prior = initial()
    for q, required in [
        ("UART 如何恢复出厂设置？", ()),
        ("怎么恢复出厂设置？", ("UART",)),
        ("待机时怎么关闭背光？", ()),
    ]:
        assert prose.refine(db, scope, q, [], "search", prior, required=required) is prior
    result = prose.refine(
        db, hidden, "UART 如何恢复出厂设置？", [], "search", prior, required=("UART",)
    )
    assert result is not prior and result["results"][0]["citation"]["revision"] == 5
    assert result["results"][0]["citation"]["asset_id"] == "other"


def test_ranking_ignores_unauthorized_pages_and_keeps_one_contiguous_quotation(page):
    db, add = page
    source = "USB 转 DAC 扩展线连接到控制盒。它的 DAC 端口作为耳机输出端。"
    scope = add(source)
    q = "USB 转 DAC 的耳机端口应该接到哪端？"
    prior = initial()
    before = prose.refine(db, scope, q, [], "search", prior)
    assert before["results"][0]["snippet"] == source
    add(("耳机端口连接到 USB 转 DAC 适配器。\n\n" * 50), sid="other", product="Widget19-Lite")
    assert prose.refine(db, scope, q, [], "search", prior) == before


@pytest.mark.parametrize(
    "q,keys",
    [
        ("UIFlow2 如何初始化设备？", []),
        ("怎么用 Panel.reset() 重置？", []),
        ("如何重启 API？", []),
        ("怎么调用驱动程序", []),
        ("显示器和主控如何通信", ["display", "soc"]),
        ("显示器兼容的刷新率是多少？", ["display"]),
        ("推荐设置的采样率", []),
        ("建议的量程范围", []),
        ("推荐使用 5V 时如何接线", []),
        ("怎样安装麦克风，灵敏度如何？", ["sensitivity"]),
        ("如何去皮", []),
        ("建议使用哪个电池", ["battery_capacity"]),
        ("怎么测待机电流", []),
        ("主控是哪一款", ["soc"]),
    ],
)
def test_api_queries_and_missing_technical_properties_are_never_reopened(page, q, keys):
    _, add = page
    scope = add("## 操作说明\n\n设备支持所有功能。")
    prior = initial(outcome="insufficient_evidence")
    assert prose.refine(None, scope, q, keys, "search", prior) is prior


def test_clarifications_hard_filters_and_multiple_products_do_not_trigger_lookup(page):
    _, add = page
    scope = add("通过侧键可以重启。")
    other = add("通过旋钮可以重启。", sid="b", product="Widget19-Pro")
    q = "怎么重启"
    prior = initial()
    for response in (
        initial(outcome="conflict"),
        initial(outcome="ambiguous"),
        initial(product="Widget19", attribute="主控"),
        initial(product="Widget19", series="演示"),
        initial(product="Widget19-Pro"),
        initial(sku="X010-Pro"),
        {**prior, "degraded": "index_unavailable"},
        {**prior, "results": [{"type": "fact", "matched_condition": "空载"}]},
    ):
        assert prose.refine(None, scope, q, [], "search", response) is response
    assert prose.refine(None, scope | other, q, [], "search", prior) is prior
    assert prose.refine(None, {}, q, [], "search", prior) is prior
    assert prose.refine(None, scope, q, [], "facts", prior) is prior
    assert prose.refine(None, add(q, collection="uiflow2-docs"), q, [], "search", prior) is prior


def test_outdated_parser_or_oversized_page_keeps_original_response(page):
    db, add = page
    prior = initial()
    q = "怎么重启控制器"
    scope = add("按住旋钮可重启控制器。\n\n" * 300)
    assert prose.refine(db, scope, q, [], "search", prior) is prior
    valid = add("按住旋钮可以重启控制器。")
    db.execute("UPDATE extracted SET parser='obsolete'")
    assert prose.refine(db, valid, q, [], "search", prior) is prior
