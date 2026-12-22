"""File-selection tests. HTTP and MCP exercise the independent auth/link layers."""

import json
from pathlib import Path

import pytest

from kb.catalog import (
    filter_assets,
    has_spoken_label,
    names_in_query,
    resolve_query,
    select_files,
    spoken_labels,
)

FIXTURE = json.loads((Path(__file__).parents[1] / "benchmarks/file-queries.json").read_text())


def ids(records):
    return {a["asset_id"] for a in records}


@pytest.mark.parametrize(
    "case",
    [case for case in FIXTURE["cases"] if case["expect"]["status"] == 200],
    ids=lambda case: case["id"],
)
def test_file_cases_after_authorization(case):
    scope = FIXTURE["principals"][case["principal"]]["files_collections"]
    visible = [a for a in FIXTURE["assets"] if a["collection"] in scope]
    result = select_files(visible, case["request"])
    assert result["outcome"] == case["expect"]["outcome"]
    assert ids(result["results"]) == set(case["expect"]["asset_ids"])
    assert len(result["results"]) == len(ids(result["results"]))
    assert all("links" not in a for a in result["results"])


def test_ambiguity_before_pagination_and_selection_by_identifier():
    assets = FIXTURE["assets"]
    q = {"q": "main.cpp", "limit": 1}
    result = select_files(assets, q)
    assert q == {"q": "main.cpp", "limit": 1}
    assert result["outcome"] == "ambiguous"
    assert result["clarification"]
    assert ids(result["results"]) == {"a04", "a05"}
    chosen = select_files(assets, dict(q, filters={"asset_id": "a05"}))
    assert chosen["outcome"] == "found"
    assert ids(chosen["results"]) == {"a05"}
    assert not filter_assets(assets, {"asset_id": "A05"})


def test_one_drawing_does_not_cover_two_independent_targets():
    rows = [
        record("p", product="PanelX", sku="T011", role="mainboard"),
        record("s", product="PanelY", sku="T012", kind="firmware"),
        record("t", product="DockZ", sku="T013", role="base", related_products=["PanelX"]),
    ]
    for q in ["PanelX 和 PanelY 的原理图", "PanelX 的原理图和底座原理图", "PanelX 主机和底座的原理图"]:
        match = select_files(rows, {"q": q})
        assert match["outcome"] == "ambiguous" and match["clarification"]
    assert select_files(rows, {"q": "PanelX 的底座原理图"})["outcome"] == "found"
    assert (
        select_files(rows, {"q": "PanelX 和 PanelY 的原理图", "selection": "list"})["outcome"]
        == "found"
    )


@pytest.mark.parametrize(
    "q",
    [
        "PanelX 主机和底座的原理图",
        "PanelX 的主机原理图和底座原理图",
        "PanelX 的底座原理图和主机原理图",
        "PanelX mainboard and base schematics",
        "PanelX base schematic and mainboard schematic",
    ],
)
def test_joint_roles_return_both_drawings_without_another_hosts_mainboard(q):
    main = record("p")
    dock = record("t", product="DockZ", sku="T013", role="base", related_products=["PanelX"])
    other = record("x", product="Other", sku="T014", related_products=["PanelX"])
    rows = [main, dock, other]
    choices = select_files(rows, {"q": q})
    assert choices["outcome"] == "ambiguous"
    assert ids(choices["results"]) == {"p", "t"}
    for args in [{"q": q, "selection": "list"}, {"q": q + " 都给我"}]:
        listing = select_files(rows, args)
        assert listing["outcome"] == "found"
        assert ids(listing["results"]) == {"p", "t"}
    for subset in [[main], [dock, other]]:
        partial = select_files(subset, {"q": q + " 都给我"})
        assert partial["outcome"] == "ambiguous" and partial["clarification"]
        assert ids(partial["results"]) == {subset[0]["asset_id"]}
    fixed = select_files(rows, {"q": q, "filters": {"asset_id": "p"}})
    assert fixed["outcome"] == "found" and ids(fixed["results"]) == {"p"}


def test_dotted_model_compact_spelling_and_shared_sku():
    rows = [
        record("p", product="Unit Example.IO", sku="SKU:XA01/XA02"),
        record("t", product="Unit Example-Ⅵ", sku="XA03"),
        record("s", product="Unit Example-Ⅴ", sku="XA03"),
        record("h", product="Bridge‑500\u202fBoard", sku="XA04"),
    ]
    for label, key in (
        ("Unit Example.IO", "p"),
        ("XA01", "p"),
        ("XA02", "p"),
        ("Unit Example-VI", "t"),
        ("Bridge‑500\u202fBoard", "h"),
        ("Bridge-500 Board", "h"),
    ):
        assert ids(select_files(rows, {"q": "找 " + label + " 的原理图"})["results"]) == {key}
    assert ids(filter_assets(rows, {"product": "Unit Example-VI"})) == {"t"}
    collision = record("exact", product="Unit Example-VI", sku="XA05")
    assert ids(filter_assets(rows + [collision], {"product": "Unit Example-VI"})) == {"exact"}
    assert names_in_query(rows + [collision], "Unit Example-VI") == ["Unit Example-VI"]
    shared = select_files(rows, {"q": "XA03"})
    assert shared["outcome"] == "ambiguous" and ids(shared["results"]) == {"s", "t"}
    assert "产品型号" in shared["clarification"]
    assert not filter_assets(rows, {"product": "Unit Example-VI", "sku": "XA04"})


def record(id_, **attrs):
    row = {
        "asset_id": id_,
        "collection": "schematics",
        "product": "PanelX",
        "sku": "T042",
        "subject": "PanelX",
        "kind": "schematic_pdf",
        "role": "mainboard",
        "path": f"board/{id_}.pdf",
        "availability": "available",
        "family": "drawing",
        "version": "v1.0",
    }
    return dict(row, **attrs)


def test_sku_less_drawing_cannot_prove_compatibility_across_visible_variants():
    generic = record("unmarked", sku=None)
    page = record("page", kind="document", sku="T042/T042-B")
    query = {"q": "T042-B 主机原理图"}
    assert select_files([page, generic], query)["outcome"] == "not_found"
    assert not filter_assets([page, generic], {"sku": "T042-B", "kind": "schematic_pdf"})
    # A second SKU can also be declared on another asset for the same product.
    separate = [dict(page, sku="T042"), dict(page, asset_id="page2", sku="T042-B")]
    assert select_files([*separate, generic], query)["outcome"] == "not_found"
    explicit = record("revision-b", sku="T042-B")
    assert ids(select_files([page, generic, explicit], query)["results"]) == {"revision-b"}
    assert ids(select_files([page, generic], {"q": "PanelX 主机原理图"})["results"]) == {"unmarked"}
    single = [dict(page, sku="SKU: T042-B"), dict(page, sku="T042", lifecycle="deleted")]
    assert ids(select_files([*single, generic], query)["results"]) == {"unmarked"}


def test_standalone_brand_before_an_exact_model_only():
    rows = [record("board")]
    for q in ("找一下 M5Stack PanelX 的原理图", "找 m5stack T042 原理图"):
        assert ids(select_files(rows, {"q": q})["results"]) == {"board"}
    for q in ("M5Stack-X1 PanelX 原理图", "M5Stack UnknownBoard 原理图", "M5Stack PanelX Pro 原理图"):
        assert select_files(rows, {"q": q})["outcome"] == "not_found"


def test_spoken_model_names_bind_full_titles_and_preserve_mention_order():
    rows = [
        record("a", product="Unit Thermal2", sku="XA01"),
        record("b", product="Hat Mini JoyC", sku="XA02"),
        record("c", product="Module Prism3", sku="XA03"),
        record("d", product="Unit Mini Gyro-Pro", sku="XA04"),
        record("e", product="Base Orbit-Ⅳ", sku="XA05"),
        record("f", product="Beacon Mini", sku="XA06"),
        record("g", product="Unit Prism3 10A", sku="XA07"),
    ]
    for label, row in zip(
        (
            "Thermal 二代",
            "迷你版 JoyC",
            "Prism第三代",
            "迷你Gyro-Pro",
            "Orbit 四代",
            "Beacon 迷你版",
            "Prism 3代 10A",
        ),
        rows,
        strict=True,
    ):
        assert label in spoken_labels(row["product"])
        q = f"请找 {label.swapcase()} 的原理图"
        assert names_in_query(rows, q) == [row["product"]]
        assert resolve_query(rows, q) == {"product": row["product"], "kind": "schematic_pdf"}
        assert select_files(rows, {"q": q})["results"] == [row]
    q = "迷你版 JoyC 和 Thermal 二代、XA02、Module Prism 第3代"
    assert names_in_query(rows, q) == ["Hat Mini JoyC", "Unit Thermal2", "Module Prism3"]
    assert ids(select_files(rows, {"q": q, "selection": "list"})["results"]) == {"b"}
    q = "迷你版 JoyC 和 Thermal 二代、Module Prism 第3代"
    assert ids(select_files(rows, {"q": q, "selection": "list"})["results"]) == {"a", "b", "c"}


def test_spoken_collision_needs_disambiguation_and_respects_hard_filters():
    rows = [
        record("u", product="Unit Nimbus2", sku="XZ10"),
        record("h", product="Hat Nimbus-II", sku="XZ20", version="v2.0"),
        record("o", product="Nimbus", sku="XZ30"),
        record("old", product="Hat Nimbus-II", sku="XZ20", version="v1.0"),
    ]
    q = "Nimbus 二代原理图"
    assert names_in_query(rows, q) == ["Hat Nimbus-II", "Unit Nimbus2"]
    result = select_files(rows, {"q": q, "limit": 1})
    assert result["outcome"] == "ambiguous" and ids(result["results"]) == {"u", "h"}
    assert "产品型号" in result["clarification"]
    assert "product" not in resolve_query(rows, q)
    assert select_files(rows, {"q": "Hat " + q})["results"] == [rows[1]]
    assert select_files(rows, {"q": q, "filters": {"sku": "XZ10"}})["results"] == [rows[0]]
    for filters in ({"product": "Nimbus"}, {"sku": "XZ30"}, {"product": "Nimbus 二代"}):
        assert select_files(rows, {"q": q, "filters": filters})["outcome"] == "not_found"
    assert not filter_assets(rows, {"product": "Nimbus 二代"})
    # An exact, visible canonical title retains priority over inferred aliases.
    literal = record("lit", product="Nimbus 二代", sku="XZ40")
    assert names_in_query([*rows, literal], q) == ["Nimbus 二代"]


def test_spoken_aliases_do_not_drop_unknown_markers_prefixes_or_suffixes():
    rows = [
        record("n", product="Nimbus", sku="XZ01"),
        record("s", product="Unit Nimbus2", sku="XZ02"),
        record("t", product="Hat Mini Nimbus", sku="XZ03"),
        record("w", product="Module Mini Wing-Pro", sku="XZ04"),
        record("z", product="Module Volt2 10A", sku="XZ05"),
    ]
    for label in (
        "Nimbus 三代",
        "Nimbus 二代-Pro",
        "Nimbus 二代 Lite",
        "Nimbus 二代 1A",
        "Hat Nimbus 二代",
        "Unit 迷你版 Nimbus",
        "迷你版 NimbusX",
        "迷你版 Nimbus-Pro",
        "迷你版 Wing",
        "Volt 二代",
        "Volt 二代 1A",
        "Extra-Nimbus 二代",
    ):
        assert names_in_query(rows, label) == [], label
        assert select_files(rows, {"q": label + "的原理图"})["outcome"] == "not_found", label
    for title in (
        "Unit Switch10A",
        "Sensor 1A",
        "Zoom123",
        "Readout4-20mA",
        "Miniature",
        "Focus v1.2",
        "CoreS3",
        "Module DeltaC6-Pro",
    ):
        assert spoken_labels(title) == []
    assert names_in_query(rows, "Nimbus 三代和迷你版 Nimbus") == ["Hat Mini Nimbus"]
    assert select_files(rows, {"q": "Nimbus 二代", "filters": {"product": "Nimbus"}})["results"] == []


def test_spoken_aliases_use_only_authorized_visible_canonical_models():
    rows = [
        record("base", product="Pixel", aliases=["Unit Pixel2"], sku="XX11"),
        record("other", product="Unit Pixel2", collection="elsewhere", sku="XX12"),
        record("gone", product="Hat Mini Pixel", lifecycle="deleted", sku="XX13"),
        record("old", product="Pixel3", revision=1, current_revision=2, sku="XX14"),
    ]
    visible = [r for r in rows if r["collection"] == "schematics"]
    for q in ("Pixel 二代", "Pixel 三代", "迷你版 Pixel"):
        assert names_in_query(visible, q) == []
        assert not resolve_query(visible, q)
        result = select_files(rows, {"q": q, "collections": ["schematics"]})
        assert result == {"outcome": "not_found", "resolved_filters": {}, "results": []}


def test_ordinary_queries_skip_spoken_alias_generation(monkeypatch):
    def unexpected(_product):
        pytest.fail("ordinary lookup generated spoken forms")

    monkeypatch.setattr("kb.catalog.spoken_labels", unexpected)
    rows = [record("p", product="Unit Pixel2")]
    for q in ("Unit Pixel2", "Unit Pixel2代码", "找一下 Unit Pixel2 的源代码"):
        assert not has_spoken_label(q)
        assert names_in_query(rows, q) == ["Unit Pixel2"]
        assert resolve_query(rows, q)["product"] == "Unit Pixel2"


@pytest.fixture
def catalog():
    return [
        record("board", aliases=["Panel X", "面板X"]),
        record("lite", sku="T042-Lite", product="PanelX-Lite", subject="PanelX-Lite"),
        record(
            "base",
            sku="T012",
            product="Base DIN",
            subject="Base DIN",
            role="base",
            related_products=["PanelX"],
            version="v9",
        ),
        record(
            "template",
            collection="design-sources",
            role="template",
            subject="Adapter",
            kind="design_source",
            path="Type_A.PcbDoc",
        ),
        record(
            "case",
            collection="design-sources",
            kind="design_source",
            role="mechanical",
            path="design/case.stl",
        ),
        record(
            "code",
            collection="code:firmware",
            kind="source_code",
            role="firmware",
            repo="uiflow2",
            commit="c" * 40,
            path="drivers/imu.c",
        ),
        record("bin", collection="firmware", kind="firmware", role="firmware", path="firmware.bin"),
        record(
            "power",
            collection="datasheets",
            kind="datasheet",
            role="component",
            subject="PMIC-123",
            product=None,
            sku=None,
            related_products=["PanelX", "Widget"],
        ),
        record(
            "camera",
            collection="datasheets",
            kind="datasheet",
            role="component",
            subject="CAM123",
            product=None,
            sku=None,
            related_products=["PanelX"],
        ),
    ]


@pytest.mark.parametrize(
    ("q", "expect"),
    [
        ("找一下 T042 主机的原理图", {"board"}),
        ("请发我 Panel X 的原理图 PDF", {"board"}),
        ("面板X原理图", {"board"}),
        ("Get the schematic for PanelX.", {"board"}),
        ("PanelX-Lite schematic", {"lite"}),
        ("T042-Lite 原理图", {"lite"}),
        ("发我 Base DIN 的图", {"base"}),
        ("PanelX 底座原理图", {"base"}),
        ("帮我找一下 PanelX 主板的 PCB 工程", set()),
        ("PanelX 硬件设计工程", set()),
        ("PanelX 适配板 PCB 模板", {"template"}),
        ("把 PanelX 的源文件找给我", {"case", "code"}),
        ("PanelX 结构文件", {"case"}),
        ("找一下 PanelX 的 3D 模型", {"case"}),
        ("T042 的三维结构文件", {"case"}),
        ("PanelX STL 模型", {"case"}),
        ("find the 3D model for PanelX", {"case"}),
        ("PanelX 3D 模型 STEP", set()),
        ("PanelX 3D 模型 PCB 工程", set()),
        ("PanelX 3D 模型 v8.9", set()),
        ("PanelX 3D 打印参数", set()),
        ("PanelX-Plus 三维模型", set()),
        ("PanelX 固件源码", {"code"}),
        ("PanelX firmware source code", {"code"}),
        ("PanelX 固件", {"bin"}),
        ("请帮我找 UIFlow2 的 imu.c", {"code"}),
        ("drivers/imu.c", {"code"}),
        ("Widget PMIC-123 数据手册", {"power"}),
        ("T042 datasheets", {"power", "camera"}),
        ("PanelX 数据手册", {"power", "camera"}),
        ("找 PanelX 管供电的芯片手册", set()),
        ("PanelX-Special 原理图", set()),
        ("T04 原理图", set()),
        ("PanelX 原理图 硬件版本 v3.0", set()),
        ("PanelX 资料 v3.2 原理图", set()),
        ("Panel X data sheet CAM12", set()),
        ("missing/imu.c", set()),
        ("CAM12 manual", set()),
        ("drivers/imu.c " + "a" * 40, set()),
        ("drivers/imu.c " + "c" * 40, {"code"}),
    ],
)
def test_colloquial_queries(catalog, q, expect):
    result = select_files(catalog, {"q": q})
    assert ids(result["results"]) == expect
    assert result["outcome"] == (
        "not_found" if not expect else "ambiguous" if len(expect) > 1 else "found"
    )


def test_list_browses_related_material_without_guessing_one(catalog):
    result = select_files(catalog, {"q": "列出 PanelX 的所有资料"})
    assert result["outcome"] == "found"
    assert ids(result["results"]) == ids(catalog) - {"lite"}
    assert result["results"][0]["product"] == "PanelX"
    listed = select_files(catalog, {"q": "PanelX 源文件", "selection": "list"})
    assert listed["outcome"] == "found"
    assert ids(listed["results"]) == {"code", "case", "template"}


def test_hard_filters_cannot_be_replaced_by_intent(catalog):
    for filters in [
        {"sku": "T042-Lite"},
        {"product": "PanelX-Lite"},
        {"kind": "document"},
        {"repo": "unknown"},
        {"path": "other/board.pdf"},
        {"hardware_version": "v1.0"},
    ]:
        assert (
            select_files(catalog, {"q": "PanelX 原理图", "filters": filters})["outcome"] == "not_found"
        )
    filters = {"product": "Panel X", "ext": ".PDF"}
    response = select_files(catalog, {"q": "PanelX 原理图", "filters": filters})
    assert response["resolved_filters"] == {"kind": "schematic_pdf", "product": "PanelX", "ext": "pdf"}
    assert filters == {"product": "Panel X", "ext": ".PDF"}
    assert resolve_query(catalog, "找 T042 管供电的芯片手册") == {
        "sku": "T042",
        "product": "PanelX",
        "kind": "datasheet",
    }


def test_longest_visible_name_only():
    assets = [
        {"product": "Core2", "sku": "K010"},
        {"product": "Core2 v1.3", "sku": "K010-V13"},
        {"product": "CoreS3", "sku": "K128", "aliases": ["Core S3"]},
        {"product": "CoreS3 Thread BR", "sku": "K149"},
        {"product": "Tab5", "sku": "C145/K145"},
        {"product": "Unit CamS3"},
    ]
    q = "比较 Core2 v1.3 和 CoreS3 Thread BR、Core S3、Unit CamS3、K010、K128 和 K145"
    assert names_in_query(assets, q) == [
        "Core2 v1.3",
        "CoreS3 Thread BR",
        "CoreS3",
        "Unit CamS3",
        "Core2",
        "Tab5",
    ]
    assert names_in_query(assets, "CoreS3-SE Core2Plus MyCore2 X-K128 K128-X") == []
    assert filter_assets(assets, {"sku": "K145"}) == [assets[4]]


def test_versions_current_marker_and_independent_dimensions():
    versions = [
        record("old", version="v0.2"),
        record("new", version="v0.10"),
        record("other", version="v0.1", family="wiring"),
        record("en", version="v0.1", locale="en"),
        record("board", version="v0.1", hardware_version="v2.0"),
        record("no-family", version="v0.1", family=None),
        record("deleted", version="v0.11", lifecycle="deleted"),
    ]
    assert ids(filter_assets(versions, {})) == {"new", "other", "en", "board", "no-family"}
    assert ids(filter_assets(versions, {}, include_history=True)) == ids(versions) - {"deleted"}
    assert ids(filter_assets(versions, {"version": "0.2"})) == {"old"}
    assert not filter_assets(versions, {"hardware_version": "0.1"})
    assert ids(filter_assets(versions, {"hardware_version": "2.0", "version": "v0.1"})) == {"board"}
    versions[0]["is_current"] = True
    assert ids(filter_assets(versions, {})) == {"old", "other", "en", "board", "no-family"}
    assert not filter_assets(versions, {"version": "v0.11"})


def test_unknown_or_tied_version_cannot_choose_single_by_recency_or_availability():
    newer = record("unavailable", version="v2", availability="unavailable")
    older = record("available")
    assert ids(filter_assets([newer, older], {})) == {"unavailable"}
    for other in ("v2", None, "pilot"):
        rows = [newer, dict(older, version=other)]
        assert select_files(rows, {"q": "PanelX 原理图", "limit": 1})["outcome"] == "ambiguous"


def test_filename_and_path_preserve_case_collision():
    rows = [
        record("a", path="src/main.cpp", kind="source_code"),
        record("b", path="src/MAIN.cpp", kind="source_code"),
        record("c", path="src/newmain.cpp", kind="source_code"),
    ]
    for key, value in (("filename", "main.cpp"), ("path", "src/main.cpp")):
        assert ids(filter_assets(rows, {key: value})) == {"a", "b"}
        assert ids(select_files(rows, {"q": value})["results"]) == {"a", "b"}
    assert ids(select_files(rows, {"q": "main"})["results"]) == {"a", "b", "c"}


def test_daily_reports_require_a_single_identity_and_date():
    rows = [
        record("a", collection="daily-reports", author_id="a1", author="Lee", doc_date="2026-12-17"),
        record("b", collection="daily-reports", author_id="a2", author="Lee", doc_date="2026-12-18"),
    ]
    personal = {"filters": {"author": "a1", "doc_date": "2026-12-17"}}
    assert not select_files(rows, personal)["results"]
    request = dict(personal, collections=["daily-reports"])
    assert ids(select_files(rows, request)["results"]) == {"a"}
    for changes in (
        {"author": "Lee"},
        {"author": ""},
        {"doc_date": {"from": "2026-12-17", "to": "2026-12-18"}},
    ):
        with pytest.raises(ValueError):
            select_files(rows, dict(request, filters=personal["filters"] | changes))
    assert ids(filter_assets(rows, {"doc_date": {"from": "2026-12-18", "to": "2026-12-18"}})) == {"b"}


@pytest.mark.parametrize(
    "request_body",
    [
        {},
        {"q": " "},
        {"q": "a", "selection": "any"},
        {"filters": {"version": 1}},
        {"filters": {"product": []}},
        {"filters": {"comit": "aaa"}},
        {"filters": {"ext": "."}},
        {"filters": {"doc_date": "2026-02-29"}},
        {"filters": {"doc_date": "20260101"}},
        {"filters": {"doc_date": {"from": "2026-01-02", "to": "2026-01-01"}}},
        {"q": "a", "include_history": "false"},
    ],
)
def test_invalid_hard_conditions_are_errors(request_body):
    with pytest.raises(ValueError):
        select_files([], request_body)


def test_git_snapshots_accept_either_path_but_never_fall_back():
    old, new = "a" * 40, "b" * 40
    path = "src/Main.cpp"
    rows = [
        record(
            commit,
            collection="code:fixture",
            repo="fixture",
            kind="source_code",
            commit=commit,
            path=f"{commit}/{path}",
            path_in_repo=path,
            is_current=commit == new,
        )
        for commit in (old, new)
    ]
    assert ids(filter_assets(rows, {"path": path})) == {new}
    assert ids(filter_assets(rows, {"path_in_repo": path, "commit": old})) == {old}
    assert ids(filter_assets(rows, {"path": f"{old}/{path}"})) == {old}
    assert ids(filter_assets(rows, {"commit": old, "path": path})) == {old}
    assert not filter_assets(rows, {"commit": "d" * 40, "path": path})
    assert not filter_assets(rows, {"commit": new, "path": f"{old}/{path}"})
    assert not filter_assets(rows, {"commit": old, "path_in_repo": f"{old}/{path}"})
    assert not filter_assets(rows, {"commit": old, "path": "Main.cpp"})
    for q in (f"{old} {path}", f"请发我 {old}/{path}", f"{old}/{path}"):
        result = select_files(rows, {"q": q})
        assert ids(result["results"]) == {old}
        assert result["resolved_filters"]["commit"] == old
    assert ids(select_files(rows, {"q": path})["results"]) == {new}
    assert select_files(rows, {"q": path, "include_history": True})["outcome"] == "ambiguous"


def test_deleted_aliases_and_false_aliases_do_not_change_identity():
    rows = [
        record("deleted", product="Other", aliases=["Secret"], lifecycle="deleted"),
        record("actual"),
        record("spurious", product="PanelXL", aliases=["PanelX"]),
    ]
    assert names_in_query(rows, "Secret") == []
    assert not filter_assets(rows, {"product": "Secret"}, include_history=True)
    assert names_in_query(rows, "PanelX") == ["PanelX"]
    assert ids(filter_assets(rows, {"product": "PanelX"})) == {"actual"}


def test_snapshot_path_and_query_must_agree_and_only_complete_commits_match():
    commit = "a" * 40
    row = record(
        "r",
        path=f"{commit}/src/a.c",
        path_in_repo="src/a.c",
        commit=commit,
        is_current=False,
        kind="source_code",
        revision=3,
        current_revision=3,
    )
    rows = [row, dict(row, asset_id="stale", revision=2)]
    response = select_files(rows, {"q": "src/a.c", "filters": {"path": row["path"]}})
    assert ids(response["results"]) == {"r"}
    assert not select_files(rows, {"q": "src/a.c commit aaaaaaa", "include_history": True})["results"]
    assert not select_files(rows, {"q": "src/b.c", "filters": {"path": row["path"]}})["results"]
    assert ids(filter_assets(rows, {"commit": commit}, True)) == {"r"}


def test_bare_hardware_version_does_not_revive_every_release():
    rows = [
        record("current", hardware_version="v1.0", version="v1.3"),
        record("old", hardware_version="v1.0", version="v1.2", is_current=False),
        record("different", hardware_version="v0.9", version="v1.0", is_current=False),
    ]
    assert ids(select_files(rows, {"q": "PanelX v1.0 原理图"})["results"]) == {"current", "different"}
    assert ids(
        select_files(rows, {"q": "PanelX v1.0 原理图", "filters": {"hardware_version": "1.0"}})[
            "results"
        ]
    ) == {"current"}
    assert ids(select_files(rows, {"q": "PanelX 资料 v1.0 原理图"})["results"]) == {"different"}


def test_electronic_projects_distinguish_pcb_schematic_and_case(catalog):
    rows = catalog + [
        record("pcb", kind="design_source", role="pcb", path="Panel.kicad_pcb"),
        record("circuit", kind="design_source", role="schematic", path="Panel.kicad_sch"),
    ]
    for q, expected in [
        ("PanelX 硬件设计工程", {"pcb", "circuit"}),
        ("PanelX hardware project", {"pcb", "circuit"}),
        ("PanelX 主板 PCB 工程", {"pcb"}),
        ("PanelX 原理图工程", {"circuit"}),
        ("PanelX 原理图源文件", {"circuit"}),
        ("PanelX 原理图 PDF", {"board"}),
        ("PanelX 结构文件", {"case"}),
    ]:
        assert ids(select_files(rows, {"q": q})["results"]) == expected


def test_repo_sources_do_not_substitute_a_license():
    def source(name, role):
        return record(
            name,
            subject="SensorLib",
            repo="SensorLib",
            product=None,
            sku=None,
            collection="code:lib",
            kind="source_code",
            role=role,
            path=name,
        )

    rows = [source("LICENSE", "license"), source("src/sensor.cpp", "library")]
    for q in ("SensorLib 的源代码", "SensorLib 源文件", "SensorLib source code"):
        result = select_files(rows, {"q": q})
        assert ids(result["results"]) == {"src/sensor.cpp"}
        assert result["resolved_filters"]["repo"] == "SensorLib"
        assert not select_files(rows[:1], {"q": q})["results"]
    assert ids(select_files(rows, {"q": "SensorLib 文件列表"})["results"]) == ids(rows)
    for q in ("LICENSE", "SensorLib LICENSE", "查找 SensorLib 的 license"):
        assert ids(select_files(rows, {"q": q})["results"]) == {"LICENSE"}


def test_component_function_needs_evidence_even_if_only_one_manual_is_visible():
    rows = [
        record(
            f"chip-{i}",
            kind="datasheet",
            collection="datasheets",
            subject=f"PART{i:03d}",
            role="component",
            availability="reference_only",
        )
        for i in range(11)
    ]
    for visible in (rows, rows[:1]):
        result = select_files(visible, {"q": "找 PanelX 管供电的芯片手册"})
        assert result == {
            "outcome": "not_found",
            "resolved_filters": {"product": "PanelX", "kind": "datasheet"},
            "results": [],
        }
    assert ids(select_files(rows, {"q": "PanelX PART008 手册"})["results"]) == {"chip-8"}
    assert len(select_files(rows, {"q": "PanelX 芯片手册"})["results"]) == 11


def test_sku_and_model_must_identify_the_same_product_even_for_shared_manuals(catalog):
    shared = record(
        "shared",
        kind="datasheet",
        subject="ABC123",
        product="PanelX-Lite",
        sku="T042-Lite",
        related_products=["PanelX"],
    )
    rows = [*catalog, shared]
    for request in (
        {"q": "PanelX T042-Lite 原理图"},
        {"q": "PanelX T042-Lite 数据手册"},
        {"q": "PanelX 手册", "filters": {"sku": "T042-Lite"}},
        {"filters": {"sku": "T042-Lite", "product": "PanelX", "kind": "datasheet"}},
    ):
        assert select_files(rows, request)["outcome"] == "not_found"
    assert not filter_assets([shared], {"product": "PanelX", "sku": "T042-Lite"})
    assert ids(select_files(rows, {"q": "Panel X T042 原理图"})["results"]) == {"board"}
    assert ids(select_files(rows, {"q": "PanelX-Lite T042-Lite 手册"})["results"]) == {"shared"}


def test_other_collection_cannot_turn_a_firmware_constraint_into_an_alternative():
    example = record(
        "demo",
        collection="firmware",
        kind="firmware",
        product="CoreS3",
        sku="K128",
        role="example",
        subject="Arduino Display 显示例程重建镜像",
        path="display.ino.merged.bin",
    )
    guide = record(
        "guide",
        collection="uiflow2-docs",
        kind="document",
        product="UIFlow2",
        sku=None,
        role="guide",
        subject="IMU",
        path="hardware/imu.md",
    )
    for rows in ([example], [example, guide]):
        for q in (
            "CoreS3 UIFlow2 固件",
            "UIFlow2 firmware for CoreS3",
            "K128 UIFlow2 固件",
            "CoreS3 K128 UIFlow2 固件",
            "CoreS3 出厂固件",
            "CoreS3 factory firmware",
            "列出 CoreS3 的所有 UIFlow2 固件",
        ):
            assert select_files(rows, {"q": q})["outcome"] == "not_found"
        assert ids(select_files(rows, {"q": "找 CoreS3 的 Arduino 显示例程固件"})["results"]) == {
            "demo"
        }
    for filters in (
        {"kind": "firmware"},
        {"product": "CoreS3", "kind": "firmware"},
        {"asset_id": "demo"},
    ):
        result = select_files([example, guide], {"q": "CoreS3 UIFlow2", "filters": filters})
        assert result["outcome"] == "not_found"


def test_firmware_requires_each_group_but_preserves_coordinated_targets():
    def image(asset_id, product, sku, subject, **extra):
        return record(
            asset_id,
            product=product,
            sku=sku,
            subject=subject,
            collection="firmware",
            kind="firmware",
            family=asset_id,
            path=f"{asset_id}.bin",
            role="firmware",
            **extra,
        )

    rows = [
        image("p", "PanelX", "T001", "DemoOS v1.0", aliases=["Panel X"]),
        image("l", "PanelX-Lite", "T002", "DemoOS v1.0"),
        image("wrong", "PanelX", "T001", "DemoOS-Pro"),
        image("unrelated", "OtherBoard", "T003", "PanelX DemoOS"),
        record("guide", product="DemoOS", sku=None, kind="document", subject="User guide"),
    ]
    for q in (
        "DemoOS firmware for Panel X",
        "PanelX DemoOS 固件",
        "T001 DemoOS 固件",
        "PanelX T001 DemoOS 固件",
    ):
        result = select_files(rows, {"q": q})
        assert result["outcome"] == "found" and ids(result["results"]) == {"p"}
    q = "DemoOS firmware for PanelX and PanelX-Lite"
    request = {"q": q, "limit": 1}
    result = select_files(rows, request)
    assert result["outcome"] == "ambiguous" and ids(result["results"]) == {"p", "l"}
    for body in (dict(request, selection="list"), {"q": "列出 PanelX 和 PanelX-Lite 的 DemoOS 固件"}):
        result = select_files(rows, body)
        assert result["outcome"] == "found" and ids(result["results"]) == {"p", "l"}
    chosen = select_files(rows, dict(request, filters={"asset_id": "l"}))
    assert chosen["outcome"] == "found" and ids(chosen["results"]) == {"l"}
    assert ids(select_files(rows, {"q": "列出 PanelX、PanelX-Lite 的固件"})["results"]) == {
        "p",
        "l",
        "wrong",
    }
    assert not select_files(rows, {"q": "PanelX T002 固件"})["results"]


def test_extension_templates_and_component_footprints_have_distinct_purposes():
    def design(name, path, role, subject, **kw):
        return record(
            name,
            collection="design-sources",
            kind="design_source",
            family=name,
            path=path,
            role=role,
            subject=subject,
            **kw,
        )

    rows = [
        design(
            "bus", "Common/Module_Type_A_Bus.PcbDoc", "template", "Module Type A M5 Bus 扩展模块总线"
        ),
        design("smd", "KiCad/PanelX_SMD.kicad_mod", "footprint", "SMD 贴片"),
        design("dip", "KiCad/PanelX_DIP.kicad_mod", "footprint", "DIP 直插"),
        design("other", "Part/PanelX.Fp", "footprint", "other"),
        design(
            "sibling",
            "KiCad/PanelX2_SMD.kicad_mod",
            "footprint",
            "SMD 贴片",
            product="PanelX2",
            sku="T043",
        ),
        design("mechanical", "PanelX.stl", "mechanical", "PanelX"),
    ]
    for q, targets in (
        ("PanelX M5 Bus 总线模板", {"bus"}),
        ("T042 PcbDoc", {"bus"}),
        ("PanelX 的 .PcbDoc", {"bus"}),
        ("PanelX 扩展模块 PCB 模板", {"bus"}),
        ("PanelX Module Type A PCB 模板", {"bus"}),
        ("PanelX KiCad Footprint Library", {"smd", "dip"}),
        ("T042 KiCad 封装库", {"smd", "dip"}),
        ("T042 封装", {"smd", "dip", "other"}),
        ("T042 贴片封装", {"smd"}),
        ("PanelX SMD 封装", {"smd"}),
        ("PanelX DIP footprint", {"dip"}),
        ("做贴片板，要 PanelX 那个 KiCad 封装文件，能下载吗？", {"smd"}),
        ("设计直插板，想要 PanelX 的 KiCad 封装库，可以下载吗？", {"dip"}),
        ("T042 .kicad_mod", {"smd", "dip"}),
        ("T042 的结构文件", {"mechanical"}),
        ("T042 的源文件", {"mechanical", "bus", "smd", "dip", "other"}),
    ):
        result = select_files(rows, {"q": q})
        assert ids(result["results"]) == targets, q
        assert result["outcome"] == ("found" if len(targets) == 1 else "ambiguous")
    for q in (
        "PanelX PCB",
        "T042 PCB 设计源文件",
        "PanelX 主板 PCB 模板",
        "T042 主板 PcbDoc",
        "PanelX 硬件设计",
        "PanelX 主板 PCB 工程",
        "T042 的主板封装",
        "PanelX KiCad 贴片封装 PcbDoc",
        "PanelX KiCad 通孔封装",
        "做贴片板，要 PanelX KiCad DIP 封装文件，能下载吗？",
        "设计直插板，想要 PanelX2 的 KiCad 封装库，可以下载吗？",
        "PanelX KiCad 封装 v8.0",
        "PanelX2 PcbDoc",
    ):
        assert select_files(rows, {"q": q})["outcome"] == "not_found", q
    for query, filters in (
        ("PanelX KiCad 封装", {"ext": "pcbdoc"}),
        ("T042 PcbDoc", {"role": "mainboard"}),
        ("PanelX PCB", {"role": "template"}),
        ("T042 的 PCB 模板", {"sku": "T043"}),
        ("T042 贴片封装", {"subject": "DIP 直插"}),
    ):
        assert select_files(rows, {"q": query, "filters": filters})["outcome"] == "not_found"
    # An explicit file format can name either use. Asking for a host
    # project must still exclude the template even if they share a suffix.
    rows.append(design("pcb", "PanelX.PcbDoc", "pcb", "PanelX"))
    result = select_files(rows, {"q": "PanelX PcbDoc"})
    assert result["outcome"] == "ambiguous" and ids(result["results"]) == {"pcb", "bus"}
    assert ids(select_files(rows, {"q": "PanelX 主板 PCB 工程"})["results"]) == {"pcb"}


def test_open_design_request_clarifies_without_turning_a_template_into_a_host_project(catalog):
    designs = [r for r in catalog if r["collection"] == "design-sources"]
    for q in ["PanelX 的源文件", "T042 设计源文件", "PanelX source files"]:
        answer = select_files(designs, {"q": q, "limit": 1})
        assert answer["outcome"] == "ambiguous" and ids(answer["results"]) == {"template", "case"}
        assert answer["clarification"] == "需要结构设计，还是扩展模板？"
        assert select_files(designs[:1], {"q": q})["outcome"] == "not_found"
        assert ids(select_files(designs[1:], {"q": q})["results"]) == {"case"}
        assert ids(select_files(designs, {"q": q, "filters": {"ext": "stl"}})["results"]) == {"case"}
        assert not select_files(designs, {"q": q, "filters": {"version": "v99"}})["results"]
    assert not select_files(designs, {"q": "PanelX 主板 PCB"})["results"]
