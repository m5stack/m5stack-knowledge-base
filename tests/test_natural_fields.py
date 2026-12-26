"""Only a scoped product's printed count can disambiguate a conversational noun."""

import sqlite3

import pytest

from kb import knowledge

BOARD = "Module13.2 4Relay v1.1"
COUNT = "4x (COM, NO 接口)"
ROW = f"|继电器通道数|{COUNT}|"


@pytest.fixture
def index():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    pages = []

    def add(rows, product=BOARD, **fields):
        sid = str(len(pages))
        page = {
            "asset_id": sid,
            "collection": "products-docs",
            "doc_id": "doc-" + sid,
            "path": sid + ".md",
            "revision": 2,
            "product": product,
            "sku": "FX4" + sid,
            **fields,
        }
        source = f"# {product}\n\n## 规格参数\n|项目|参数|\n|---|---|\n" + rows
        knowledge.publish(db, page, knowledge.parse(page, source.encode()))
        pages.append(page)
        return page

    def ask(q, *, mode="search", visible=None, **options):
        assets = pages if visible is None else visible
        return knowledge.query(db, assets, {"q": q, **options}, mode)

    try:
        yield add, ask
    finally:
        db.close()


@pytest.mark.parametrize(
    "question",
    [
        BOARD + " 有几个继电器通道？",
        "FX40 一共有多少个继电器通道",
        "SwitchPro 的继电器通道有几个",
        BOARD + " 有几个通道？",
        BOARD + " 有几路？",
        BOARD + " 有多少路继电器？",
        BOARD + " 继电器有几路？",
    ],
)
def test_count_noun_is_not_a_second_product(index, question):
    add, ask = index
    target = add(ROW + "\n|输入电压|5 V|", aliases=["SwitchPro"])
    add("|通道数|9|", "Other", aliases=["继电器"])
    result = ask(question)
    assert result["outcome"] == "found", result
    assert result["resolved_filters"] == {"product": BOARD}
    (row,) = result["results"]
    assert row["citation"]["asset_id"] == target["asset_id"]
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == 6
    assert "继电器通道数" in row["snippet"] and COUNT in row["snippet"]
    assert row["review_required"] and "value" not in row


def test_count_noun_can_be_an_alias_of_the_same_owner(index):
    add, ask = index
    add("|脉冲通道数|6|\n|采集通道数量|8|", "SensorB", aliases=["脉冲"])
    result = ask("SensorB 有几个脉冲通道？")
    assert result["outcome"] == "found" and result["total"] == 1
    assert "脉冲通道数" in result["results"][0]["snippet"]
    both = ask("SensorB 有几路？", limit=1)
    assert both["outcome"] == "ambiguous" and both["total"] == 2
    assert both["clarification"] and len(both["results"]) == 1


def test_qualified_subject_is_never_supplied_by_another_kind_of_channel(index):
    add, ask = index
    add("|传感器通道数|8|", "SensorB")
    add("|通道数|4|", "Other", aliases=["继电器"])
    result = ask("SensorB 有几个继电器通道")
    assert result["outcome"] != "found"
    assert result["resolved_filters"] == {"products": ["SensorB", "Other"]}
    assert ask("SensorB 有几个传感器通道")["outcome"] == "found"
    assert ask("SensorB 有几个通道")["outcome"] == "found"


@pytest.mark.parametrize(
    "value",
    [
        "8.5",
        "XA420",
        "12 mA",
        "8 × 4",
        "4x (待机) / 8x (运行)",
        "未知",
        "4x (不支持)",
        "4x (低功耗)",
        "4 路输出、8 路输入",
        "4 组通道",
        "4x (另配)",
    ],
)
def test_wrong_quantity_condition_or_model_number_is_not_a_total(index, value):
    add, ask = index
    add(f"|驱动通道数量|{value}|")
    for suffix in ("有几个驱动通道", "有几路"):
        answer = ask(f"{BOARD} {suffix}")
        assert answer["outcome"] != "found" and not answer["results"], (suffix, answer)


@pytest.mark.parametrize(
    "question",
    [
        "每个模块有几个通道",
        "每通道有几路",
        "在低功耗模式下有几个通道",
        "输入有几路",
        "有几个测量通道",
        "每组有几个继电器通道",
        "排除继电器后有几个通道",
        "最多有几路",
        "有几路输出",
        "3.3 V 下有几路",
        "不含继电器有几个通道",
        "通道有几个不是继电器",
    ],
)
def test_unmatched_qualifiers_do_not_use_the_only_printed_total(index, question):
    add, ask = index
    add(ROW)
    result = ask(f"{BOARD} {question}")
    assert result["outcome"] != "found"
    assert not result["results"]


def test_same_field_different_values_conflict_before_pagination(index):
    add, ask = index
    add(ROW + "\n|继电器通道数|8|")
    for limit in (1, 10):
        result = ask(BOARD + " 有几路？", limit=limit)
        assert result["outcome"] == "conflict" and result["total"] == 2
        assert len(result["results"]) == min(limit, 2)


def test_explicit_targets_shared_aliases_and_exclusions_remain_bound(index):
    add, ask = index
    add(ROW, aliases=["共同别名"])
    add("|通道数|8|", "Other", aliases=["继电器", "共同别名"])
    for q in ("共同别名 有几路", BOARD + " 和继电器有几个通道", BOARD + "、Other 各有几路"):
        result = ask(q)
        assert set(result["resolved_filters"]["products"]) == {BOARD, "Other"}, result
        assert result["outcome"] != "found"
    excluded = ask(f"不要{BOARD}，只看 Other 有几个通道")
    assert excluded["resolved_filters"] == {"product": "Other"}
    assert all(row["product"] == "Other" for row in excluded["results"])


def test_current_single_page_only_and_literal_field_keeps_its_type(index):
    add, ask = index
    page = add(ROW)
    direct = ask(BOARD + " 的继电器通道数是多少", mode="facts")
    assert direct["outcome"] == "found"
    assert [(row["type"], row["value"]) for row in direct["results"]] == [("fact", COUNT)]
    q = BOARD + " 有几路？"
    assert not ask(q, mode="facts")["results"]
    assert not ask(q, include_history=True)["results"]
    for changes in ({"is_current": False}, {"indexed_revision": 1}, {"lifecycle": "superseded"}):
        assert not ask(q, visible=[page | changes])["results"]
    add(ROW, indexed_revision=1)
    assert not ask(q)["results"]


@pytest.mark.parametrize(
    ("field", "value", "question"),
    [
        ("键位数量", "8", "有几个键位"),
        ("麦克风", "双麦克风", "有几个麦克风"),
        ("脉冲通道数", "3", "脉冲通道的数量是多少"),
        ("脉冲通道数", "3 路", "脉冲有几个通道"),
        ("集线器数量", "3 ×", "有几个集线器"),
    ],
)
def test_named_component_alias_keeps_its_unambiguous_owner(index, field, value, question):
    add, ask = index
    add(f"|{field}|{value}|", product="Station3")
    add("|通道数|1|", product="Other", aliases=["键位", "麦克风", "脉冲", "集线器"])
    reply = ask("Station3 " + question)
    assert reply["outcome"] == "found", reply
    assert reply["resolved_filters"] == {"product": "Station3"}
    (row,) = reply["results"]
    assert field in row["snippet"] and value in row["snippet"]


def test_semantic_channel_count_must_establish_the_same_counted_noun():
    from kb import constraints

    for query in ("有几个脉冲通道", "脉冲有几路", "脉冲通道的数量是多少"):
        guard = constraints.validator({"rest": query, "keys": [], "scoped": True})
        row = {"table_header": "| 规格 | 参数 |", "snippet": "| 脉冲通道数 | 4 |"}
        assert guard(row)
        assert not guard({**row, "snippet": "| 采样通道数 | 8 |"})


def test_an_own_alias_cannot_be_erased_to_make_an_unrelated_count_match(index):
    add, ask = index
    add("|采样通道数|12|", product="Station3", aliases=["脉冲"])
    result = ask("Station3 有几个脉冲通道")
    assert result["outcome"] != "found" and not result["results"], result


def test_visible_catalog_indexes_keep_aliases_and_quantity_evidence_in_scope(index):
    from kb.catalog import CatalogView

    add, ask = index
    page = add(ROW)
    other = add("|通道数|9|", product="Separate", aliases=["继电器"])
    q = BOARD + " 有几个继电器通道？"
    visible = CatalogView([other, page])
    assert ask(q, visible=visible) == ask(q, visible=[page])
    assert not ask(q, visible=CatalogView([other]))["results"]
    for changes in ({"sku": "FX40/FX40-A"}, {"availability": "pending"}, {"indexed_revision": 0}):
        assert not ask(q, visible=CatalogView([page | changes, other]))["results"]


@pytest.mark.parametrize("qualifier", ["待机", "输入", "每组", "低功耗", "开关模式", "带滤波"])
def test_an_omitted_condition_cannot_select_a_lone_qualified_count(index, qualifier):
    add, ask = index
    add(f"|{qualifier}通道数|8|")
    for q in ("有几路", "有几个通道"):
        assert not ask(BOARD + " " + q)["results"]


@pytest.mark.parametrize(
    "phrase,label,value",
    [
        ("の電源電圧は何ボルトですか", "供电电压", "5V"),
        ("最高通信速率是多少", "通讯速率", "高达 921600 bps"),
        ("外接 DC 电源的电压范围", "外接 DC 电源", "12 ~ 24V"),
        ("Which audio codec is used", "音频编解码芯片", "ES8388"),
    ],
)
def test_complete_table_prompt(index, phrase, label, value):
    add, ask = index
    add(f"|{label}|{value}|", "Sample7")
    result = ask(f"Sample7 {phrase}?")
    assert result["outcome"] == "found"
    (row,) = result["results"]
    assert row["type"] == "passage" and row["review_required"]
    assert value in row["snippet"] and "value" not in row


@pytest.mark.parametrize(
    "phrase", ["最高通信速率是多少", "外接 DC 电源电压范围", "の電源電圧は何 V ですか"]
)
def test_no_limit_from_nominal_or_wrong_unit(index, phrase):
    from kb import lexical

    assert lexical.table_prompt(phrase)
    assert not lexical.table_prompt(phrase + " 不超过 120")
    add, ask = index
    add("|通讯速率|9600 bps|\n|外接 DC 电源|5 V|\n|供电电压|12 mA|", "Sample7")
    assert not any(r.get("review_required") for r in ask(f"Sample7 {phrase}")["results"])
