"""Whole printed fields may describe a scale or alternatives, never a guessed reading."""

import sqlite3

import pytest

from kb import knowledge


@pytest.fixture
def catalog():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    visible = []

    def add(rows, product="Lamp42", **other):
        sid = f"source{len(visible)}"
        page = {
            "asset_id": sid,
            "collection": "products-docs",
            "doc_id": f"doc-{sid}",
            "revision": 1,
            "product": product,
            "sku": "FIX-72",
            "path": f"{sid}.md",
        }
        page.update(other)
        body = "# " + product + "\n\n## 规格参数\n|项目|参数|\n|---|---|\n" + rows
        knowledge.publish(db, page, knowledge.parse(page, body.encode()))
        visible.append(page)
        return page

    def ask(q, *, scope=None, mode="search", **extra):
        return knowledge.query(db, visible if scope is None else scope, {"q": q, **extra}, mode)

    try:
        yield add, ask
    finally:
        db.close()


def cell(reply, field, value, line=6):
    assert reply["outcome"] == "found"
    item = reply["results"][0]
    assert item["type"] == "fact" and item["origin"] == "spec"
    assert item["attribute"] == field and item["value"] == value
    assert item["snippet"] == field + " | " + value
    assert item["citation"]["line_start"] == item["citation"]["line_end"] == line
    assert item["citation"]["column"] == 2
    assert not any(k.startswith("_") for k in item)
    return item


@pytest.mark.parametrize(
    "field,value",
    [
        ("分辨率", "微米级别"),
        ("位置分辨率", "厘米级"),
        ("线性分辨率", "纳米级别"),
        ("位移分辨率", "μm 级"),
    ],
)
def test_descriptive_grade_uses_source_text_and_preserves_units(catalog, field, value):
    add, ask = catalog
    add(f"|{field}|{value}|")
    for suffix in ("是什么", "是啥", "有哪些"):
        result = cell(ask(f"请问 Lamp42 的{field}{suffix}？"), field, value)
        assert result["unit"] is None and "matched_condition" not in result
    assert ask(f"Lamp43 的{field}是什么")["outcome"] != "found"


@pytest.mark.parametrize(
    "question",
    [
        "分辨率是多少",
        "分辨率是多少毫米",
        "分辨率有几米",
        "分辨率是多少 bit",
        "分辨率是1mm吗",
        "分辨率是 2 mm 吗",
        "分辨率是 5 微米吗",
        "分辨率是 320x240 吗",
        "最小分辨率是多少",
        "分辨率是多少像素",
        "输出分辨率是多少",
    ],
)
def test_no_precision_or_resolution_dimension_inferred_from_grade(catalog, question):
    add, ask = catalog
    add("|分辨率|毫米级别|\n|量程|1mm 至 2mm|")
    reply = ask(f"Lamp42 的{question}？")
    assert not any(x["type"] == "fact" for x in reply["results"])


@pytest.mark.parametrize(
    "field,value",
    [
        ("电压分辨率", "毫米级别"),
        ("分辨率", "毫秒级别"),
        ("分辨率", "毫米"),
        ("分辨率", "未验证"),
        ("分辨率", "毫米级别或更好"),
        ("频率", "速率待确认"),
        ("支持最大图像传输速率", "RGB888、YCbCr"),
    ],
)
def test_unrelated_or_unverified_dimension_is_not_a_grade(catalog, field, value):
    add, ask = catalog
    add(f"|{field}|{value}|")
    assert not any(x["type"] == "fact" for x in ask(f"Lamp42 的{field}是什么")["results"])


SWITCHED = "12 轨道（开启滤镜） / 36 轨道（关闭滤镜）"


def test_describing_a_cell_preserves_both_states_and_never_picks_a_default(catalog):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|")
    for suffix in ("是什么", "是啥", "有哪些"):
        item = cell(ask(f"Lamp42 的轨道数{suffix}？"), "轨道数", SWITCHED)
        assert "matched_condition" not in item
    for query in ("轨道数是多少", "最多多少轨道", "有多少轨道"):
        reply = ask("Lamp42 " + query)
        assert reply["outcome"] == "ambiguous" and reply["clarification"]
        assert reply["results"][0]["value"] == SWITCHED
        assert "matched_condition" not in reply["results"][0]


@pytest.mark.parametrize(
    "q,position",
    [
        ("开启滤镜后最多多少轨道", 0),
        ("带滤镜时的轨道数是多少", 0),
        ("在有滤镜的情况下轨道数是什么", 0),
        ("启用滤镜时的轨道数是多少", 0),
        ("无滤镜时的轨道数是多少", 1),
        ("禁用滤镜后最多多少轨道", 1),
        ("不带滤镜的轨道数是多少", 1),
        ("关闭滤镜后最多多少轨道", 1),
        ("轨道数在关闭滤镜时是多少", 1),
        ("开启滤镜后多少个轨道", 0),
        ("开启滤镜之后最多支持多少个轨道", 0),
        ("没开滤镜的时候有多少轨道", 1),
        ("关闭滤镜时轨道数是多少个", 1),
    ],
)
def test_select_only_attested_switch_for_the_counted_noun(catalog, q, position):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|")
    item = cell(ask("Lamp42 " + q), "轨道数", SWITCHED)
    assert item["matched_condition"] == SWITCHED.split(" / ")[position]


@pytest.mark.parametrize(
    "q",
    [
        "开启滤镜器后最多多少轨道",
        "关闭滤镜和开启滤镜时的轨道数分别是多少",
        "关闭滤镜后最多多少字节",
        "开启滤镜时的轨道数是多少伏",
        "每个单元开启滤镜后最多多少轨道",
        "低温时的轨道数是多少",
        "3V供电时开启滤镜后最多多少轨道",
        "轨道数是108吗",
        "开启滤镜时轨道数是128吗",
        "在没开降噪的情况下轨道数是多少",
    ],
)
def test_another_condition_or_unit_cannot_select_one_of_the_states(catalog, q):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|")
    reply = ask("Lamp42 的" + q)
    assert reply["outcome"] != "found"
    assert all("matched_condition" not in x for x in reply["results"])


def test_typed_measurements_keep_condition_checks(catalog):
    add, ask = catalog
    add(
        "|工作电流|DC 5V@130mA / DC 3.3V@85mA|\n"
        "|启动时间|冷启动: 30 seconds，热启动: 5 seconds|\n"
        "|灵敏度|跟踪: -160dBm，捕捉: -145dBm|"
    )
    for field in ("工作电流", "启动时间", "灵敏度"):
        reply = ask(f"Lamp42 的{field}是什么？")
        assert reply["outcome"] == "ambiguous" and reply["clarification"]
        assert "matched_condition" not in reply["results"][0]


def test_length_is_part_of_a_cable_label_not_the_question_or_a_gender_claim(catalog):
    add, ask = catalog
    add("|母头线 15cm|6.2g/pcs|\n|公头线 15cm|5.1g/pcs|\n|母头线 25cm|9.8g/pcs|")
    for expected, field, value in [
        (6, "母头线 15cm", "6.2g/pcs"),
        (7, "公头线 15cm", "5.1g/pcs"),
        (8, "母头线 25cm", "9.8g/pcs"),
    ]:
        cell(ask(f"Lamp42 的{field}是什么？"), field, value, expected)
    for unknown in (
        "母头线 75cm是什么",
        "公头线 15cm是多少厘米",
        "公头线规格是多少",
        "公头线 15cm 给什么电压",
        "母头线是什么",
    ):
        assert not ask("Lamp42 " + unknown)["results"]


def test_no_borrowed_field_from_another_product_or_revision(catalog):
    add, ask = catalog
    grade = add("|分辨率|厘米级别|")
    other = add("|分辨率|缺失|", "Lamp42 X")
    # An unbound prefix can return a visible page title. It must not
    # expose the hidden row or treat the other model as a fact source.
    query = "Lamp42 的分辨率是什么"
    for hit in ask(query, scope=[other])["results"]:
        assert hit["type"] == "passage" and hit["citation"]["asset_id"] == other["asset_id"]
    assert not ask(query, scope=[other], filters={"product": "Lamp42"})["results"]
    assert not ask("Lamp42 的分辨率是什么", scope=[grade | {"indexed_revision": 0}])["results"]
    assert not ask("Lamp42 的分辨率是什么", scope=[])["results"]


def test_selected_counts_on_duplicate_rows_must_agree(catalog):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|\n|轨道数|36 轨道（无滤镜） / 7 轨道（带滤镜）|")
    reply = ask("Lamp42 开启滤镜时的轨道数是多少")
    assert reply["outcome"] == "conflict"
    assert [r["citation"]["line_start"] for r in reply["results"]] == [6, 7]
    assert ask("Lamp42 关闭滤镜时的轨道数是多少")["outcome"] == "found"
    assert ask("Lamp42 的轨道数是什么")["outcome"] == "ambiguous"


@pytest.mark.parametrize("first", ["12 组轨道", "12 轨道"])
def test_count_of_groups_cannot_supply_individual_items(catalog, first):
    add, ask = catalog
    add(f"|轨道数|{first}（开启滤镜） / 36 组轨道（关闭滤镜）|")
    reply = ask("Lamp42 关闭滤镜后有多少个轨道")
    assert reply["outcome"] != "found"
    assert not any(x.get("matched_condition") for x in reply["results"])


@pytest.mark.parametrize("ending", ["数", "数量", "个数"])
def test_count_headings_keep_the_state_choices_when_a_number_is_requested(catalog, ending):
    add, ask = catalog
    label = "轨道" + ending
    add(f"|{label}|{SWITCHED}|")
    cell(ask(f"Lamp42 的{label}是什么"), label, SWITCHED)
    reply = ask(f"Lamp42 的{label}是多少？")
    assert reply["outcome"] == "ambiguous" and reply["clarification"]
    assert reply["results"][0]["value"] == SWITCHED
    assert "matched_condition" not in reply["results"][0]
    assert not ask(f"Lamp42 的{label}是多少伏？")["results"]


@pytest.mark.parametrize("ending", ["数", "数量", "个数"])
def test_duplicate_count_headings_cannot_trigger_the_single_cell_shortcut(catalog, ending):
    add, ask = catalog
    label = "轨道" + ending
    add(f"|{label}|{SWITCHED}|\n|{label}|36 个轨道（无滤镜） / 7 个轨道（带滤镜）|")
    reply = ask(f"Lamp42 的{label}是什么")
    assert reply["outcome"] == "ambiguous" and reply["clarification"]
    assert [r["citation"]["line_start"] for r in reply["results"]] == [6, 7]
    assert all("matched_condition" not in r for r in reply["results"])
    assert ask(f"Lamp42 在有滤镜时{label}是多少")["outcome"] == "conflict"
    assert ask(f"Lamp42 在无滤镜时{label}是多少")["outcome"] == "found"


@pytest.mark.parametrize("prefix", ["无和有", "带和不带", "开启和关闭", "未开启和开启", "启用和禁用"])
def test_opposite_switches_may_share_the_feature_name(catalog, prefix):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|")
    reply = ask(f"Lamp42 的{prefix}滤镜时的轨道数是多少")
    assert reply["outcome"] == "ambiguous" and reply["clarification"]
    assert reply["results"][0]["value"] == SWITCHED
    assert "matched_condition" not in reply["results"][0]


def test_repeated_feature_on_separate_fields_keeps_each_explicit_state(catalog):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|\n|声部数|14 声部（有滤镜） / 18 声部（无滤镜）|")
    reply = ask("Lamp42 启用滤镜时的轨道数和禁用滤镜时的声部数是多少")
    assert reply["outcome"] == "found"
    assert [r["matched_condition"] for r in reply["results"]] == [
        "12 轨道（开启滤镜）",
        "18 声部（无滤镜）",
    ]


@pytest.mark.parametrize(
    "question",
    [
        "当启用滤镜时最多可同时支持多少轨道",
        "请问开启滤镜后，最多还能有多少个轨道",
        "带滤镜模式下轨道数能达到多少",
        "如果打开滤镜，轨道上限是多少",
        "带滤镜时最多可以支持几个轨道",
    ],
)
def test_neutral_modal_words_keep_the_named_count_and_switch(catalog, question):
    add, ask = catalog
    add("|轨道数|" + SWITCHED + "|")
    result = cell(ask("Lamp42 " + question), "轨道数", SWITCHED)
    assert result["matched_condition"] == SWITCHED.split(" / ")[0]


def test_audio_shorthand_requires_an_audio_field_and_a_whole_feature(catalog):
    add, ask = catalog
    value = "9 声部（带效果） / 21 声部（无效果）"
    add("|声部数|" + value + "|\n|节点数|2 节点（带效果） / 6 节点（无效果）|")
    r = cell(ask("Lamp42 打开音效后，最多能同时播放多少声部"), "声部数", value)
    assert r["matched_condition"] == value.split(" / ")[0]
    for question in (
        "打开音效后最多多少节点",
        "打开灯效后最多多少声部",
        "打开功效后最多多少声部",
        "打开效果器后最多多少声部",
        "打开立体音效后最多多少声部",
        "每个通道打开音效后有多少声部",
        "未关闭效果时最多多少声部",
    ):
        reply = ask("Lamp42 " + question)
        assert reply["outcome"] != "found" and not any(
            r.get("matched_condition") for r in reply["results"]
        )
