"""Synthetic tests for incomplete names in a pre-authorized catalog."""

import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from kb import knowledge
from kb.variants import variant_candidates


def row(product, **fields):
    return {"product": product, "revision": 1, "series": "仪表", **fields}


@pytest.mark.parametrize(
    "stem, endings",
    [
        ("Unit VX", ["18", "36", "36 v1.1"]),
        ("Gauge77", ["-0.5A", "-10A"]),
        ("Module Wireless", ["470", "-CN851", "-EU880"]),
        ("Unit Rotor", ["485", "CAN", "CAN-Lite"]),
        ("Hat Range", [" RX", " TX"]),
        ("Unit RF77", ["T", "R"]),
    ],
)
def test_short_name_is_reversible_after_explicit_selection(stem, endings):
    rows = [row(stem + suffix) for suffix in endings]
    rows += [rows[0].copy(), row("Other"), row(stem + "-Q", deleted=True)]
    original = deepcopy(rows)
    q = f"只记得 {stem.swapcase()}，后缀看不清，供电 9V、负载 450g 时转速多少？"
    names, rest = variant_candidates(rows, q)
    assert names == sorted([stem + suffix for suffix in endings], key=str.casefold)
    assert rest == "只记得，后缀看不清，供电 9V、负载 450g 时转速多少？"
    assert variant_candidates(rows[::-1], q) == (names, rest)
    assert variant_candidates(rows, q, selected=True) == ([], q)
    for name in names:
        narrowed = [a for a in rows if a["product"] == name]
        assert variant_candidates(narrowed, q) == ([], q)
        assert variant_candidates(narrowed, q, selected=True) == ([name], rest)
    assert variant_candidates([row("Other")], q, selected=True) == ([], q)
    assert rows == original


def test_grouping_does_not_borrow_labels_from_other_rows_or_inactive_versions():
    visible = row("Unit VX18")
    q = "Unit VX 有多长"
    for other in (
        row("Unit VX18"),
        row("Unit VX18 v1.1"),
        row("Hat VX36"),
        row("Unit VXYZ36"),
        row("Other", aliases=["Unit VX36"], path="Unit VX36.md", subject="Unit VX36"),
        row("Unit VX36", series="驱动"),
        row("Unit VX36", lifecycle="deleted"),
        row("Unit VX36", deleted_at="2026-01-01"),
        row("Unit VX36", current_revision=2),
    ):
        assert variant_candidates([visible, other], q) == ([], q)
    assert variant_candidates([], q) == ([], q)


def test_sku_families_require_the_whole_stem_and_defer_to_exact_identifiers():
    first = row("Unit Gauge-Red", sku="SKU:P602-A/R555")
    second = row("Unit Gauge-Blue", sku="P602-B")
    rows = [first, second, row("Unrelated", sku="P6022-C")]
    names = ["Unit Gauge-Blue", "Unit Gauge-Red"]
    assert variant_candidates(rows, "P602 的量程") == (names, "的量程")
    assert variant_candidates(rows, "SKU：P602 的量程") == (names, "的量程")
    assert variant_candidates(rows, "SKU P602 的量程") == (names, "的量程")
    assert variant_candidates([second], "p602 的量程", selected=True) == ([names[0]], "的量程")
    for q in ["P60 的量程", "P602-Q 的量程", "Unit Gauge（R555）", "Unit Gauge，P602-B 的量程"]:
        assert variant_candidates(rows, q) == ([], q)
    for extra in [row("Unit Gauge"), row("Other", aliases=["Unit Gauge"]), row("Other", sku="P602")]:
        q = ("P602" if extra.get("sku") else "Unit Gauge") + " 的量程"
        assert variant_candidates([*rows, extra], q) == ([], q)


@pytest.mark.parametrize(
    "q",
    [
        "Unit VX18 量程",
        "Unit VX18 还是 Unit VX36",
        "比较 Unit VX 的量程",
        "Unit VX 各自的量程",
        "Unit VX 和 Unit QZ 的尺寸",
        "Unit VX88 的尺寸",
        "Unit VX 12A 的尺寸",
        "Unit VX-8",
        "Unit VX‐8",
        "Unit VX - 8",
        "Unit VX－8",
        "Unit VX–Pro",
        "Unit VXⅢ",
        "Unit VX Pro",
        "Unit VX v1.9",
        "Unit VX 第三代",
        "Unit VX（版本 3.1）",
        "Unit VX，修订版 V4",
        "Unit VX（Pro）",
        "Other Unit VX",
        "MiniUnit VX",
        "Unit V",
        "VX",
        "Unit",
    ],
)
def test_no_substrings_unseen_revisions_or_comparisons(q):
    rows = [row("Unit VX18"), row("Unit VX36")]
    assert variant_candidates(rows, q) == ([], q)
    assert variant_candidates(rows[:1], q, selected=True) == ([], q)


def test_generic_labels_and_multiple_possible_short_names_are_not_resolved():
    rows = [row("Bench-A", series="Bench"), row("Bench-B", series="Bench")]
    rows.extend([row("Unit Mini Wheel"), row("Unit Mini Knob"), row("Unit-A"), row("Unit-B")])
    rows.extend([row("Unit Mini X"), row("Unit Mini Y")])
    rows.extend(row("Unit " + x) for x in ["Probe7", "Probe8", "VX18", "VX36"])
    for q in ["Bench", "Unit Mini", "Unit", "Unit VX；Unit Probe", "没有型号，量程是多少？"]:
        assert variant_candidates(rows, q) == ([], q)


def test_conditions_survive_and_are_not_used_to_select_a_model():
    rows = [row("Unit Probe7"), row("Unit Probe8")]
    for condition in ["在 25℃ 环境下", "USB-C 5V", "负载 40g，DC 9V", "RS-485", "400mV"]:
        q = f"Unit   Probe {condition} 待机电流和功耗"
        assert variant_candidates(rows, q) == (
            ["Unit Probe7", "Unit Probe8"],
            f"{condition} 待机电流和功耗",
        )
    rows.extend([row("Unit Probe CAN-A"), row("Unit Probe CAN-B")])
    assert variant_candidates(rows, "Unit Probe CAN 工作电压") == (
        ["Unit Probe CAN-A", "Unit Probe CAN-B"],
        "工作电压",
    )
    assert variant_candidates(rows, "Unit Probe CAN 5V 待机功耗") == (
        ["Unit Probe CAN-A", "Unit Probe CAN-B"],
        "5V 待机功耗",
    )
    assert variant_candidates(rows, "M5Stack Unit Probe I²C 地址") == (
        ["Unit Probe7", "Unit Probe8"],
        "I²C 地址",
    )
    assert variant_candidates(rows, "Ｕｎｉｔ　Ｐｒｏｂｅ 在 25℃ 时的功耗") == (
        ["Unit Probe7", "Unit Probe8"],
        "在 25℃ 时的功耗",
    )


def test_multiple_skus_on_one_product_never_count_as_multiple_models():
    rows = [row("Unit Rotor", sku="R317-A/R317-B"), row("Unit Rotor", sku="R317-C")]
    assert variant_candidates(rows, "R317 尺寸") == ([], "R317 尺寸")
    rows.append(row("Unit Rotor V2", sku="R317-C"))
    for order in [rows, rows[::-1]]:
        assert variant_candidates(order, "R317 尺寸") == (["Unit Rotor", "Unit Rotor V2"], "尺寸")


def test_knowledge_clarifies_model_then_conditions_even_with_one_result_per_page():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        rows = []
        for i, (product, sku) in enumerate(
            [("Unit Rotor485", "Z106-A"), ("Unit RotorCAN", "Z106-B"), ("Unit Other", "Z107")]
        ):
            asset = row(
                product,
                sku=sku,
                asset_id=str(i),
                doc_id=str(i),
                collection="products-docs",
                path="a.md",
            )
            spec = (
                "## 规格参数\n| 项目 | 参数 |\n| --- | --- |\n"
                f"| 待机电流 | USB-C 口 DC 5V @{10 + i}mA / RS-485 口 DC 9V @{6 + i}mA |"
            )
            knowledge.publish(db, asset, knowledge.parse(asset, spec.encode()))
            rows.append(asset)

        def ask(q, members, filters=None):
            request = {"q": q, "filters": filters or {}, "limit": 1}
            return knowledge.query(db, members, request, "facts")

        question = "Unit Rotor 待机电流多少？"
        response = ask(question, rows)
        assert response["outcome"] == "ambiguous" and len(response["results"]) == 1
        assert response["candidate_products"] == ["Unit Rotor485", "Unit RotorCAN"]
        for i, field in enumerate(["product", "sku"]):
            asset = rows[i]
            filters = {field: asset[field]}
            selected = ask(question, [asset], filters)
            assert selected["outcome"] == "ambiguous" and "接口" in selected["clarification"]
            assert "candidate_products" not in selected
            answer = ask("Unit Rotor USB-C 5V 待机电流", [asset], filters)
            assert answer["outcome"] == "found"
            assert answer["results"][0]["matched_condition"].endswith(f"@{10 + i}mA")
            assert answer["results"] == ask(asset["sku"] + " USB-C 5V 待机电流", rows)["results"]
        assert ask("Unit Rotor v7.1 待机电流", rows)["results"] == []
