"""Scope and work bounds for catalog lookups. No timing thresholds or private inputs."""

from copy import deepcopy

import pytest

from kb import catalog


def asset(product, sku, **kwargs):
    return {
        "collection": "products-docs",
        "asset_id": sku,
        "product": product,
        "sku": sku,
        "revision": 1,
        "current_revision": 1,
        **kwargs,
    }


def test_label_reuse_keeps_each_eligible_api_revision(monkeypatch):
    from kb import knowledge

    pages = [
        asset(
            "UIFlow2",
            "K099",
            asset_id=str(i),
            collection="uiflow2-docs",
            aliases=["UIFlow 2"],
            indexed_revision=1 if i % 3 else 0,
        )
        for i in range(256)
    ]
    question = "UIFlow2 K099 ADC.read_u16()"
    expected = knowledge._scope(pages, question, {}, pages)
    assert set(expected[0]) == {str(i) for i in range(len(pages)) if i % 3}
    view = catalog.CatalogView(pages)
    visited = []
    original = knowledge._labels

    def record(row):
        visited.append(row["asset_id"])
        return original(row)

    monkeypatch.setattr(knowledge, "_labels", record)
    assert knowledge._scope(pages, question, {}, view) == expected
    assert len(visited) == 1
    assert len(view) == len(pages)
    assert catalog.names_in_query(view, "UIFlow 2") == ["UIFlow2"]


@pytest.mark.parametrize(
    "change",
    [
        {"product": "Hub X Pro"},
        {"product": "HUB X"},
        {"sku": "K1/K2"},
        {"aliases": ["Alternate"]},
        {"collection": "datasheets", "subject": "ZX-77"},
        {"product_sources": [{"product": "Hub X", "sku": "K2"}]},
    ],
)
def test_common_label_requires_exact_text_owner_and_labels(change):
    pages = [asset("Hub X", "K1"), {**asset("Hub X", "K1"), "asset_id": "extra", **change}]
    assert catalog.CatalogView(pages).common_label_row is None
    assert (
        catalog.CatalogView.combine([catalog.CatalogView([p]) for p in pages]).common_label_row is None
    )
    visible = catalog.CatalogView([pages[0], {**pages[1], "deleted": True}])
    assert visible.common_label_row is pages[0]
    assert catalog.CatalogView([]).common_label_row is None


def test_ordinary_name_scans_only_relevant_labels(monkeypatch):
    # Count the labels examined by the expensive position/boundary matcher,
    # independently of CPU load, for a catalog the size of the public pilot.
    rows = [
        asset(f"Meter {n:04d}", f"T{n:04d}", aliases=[f"表{n:04d}"], related_products=[f"Hub {n:04d}"])
        for n in range(661)
    ]
    original = catalog._word_spans
    sizes = []

    def observe(text, labels):
        labels = tuple(labels)
        sizes.append(len(labels))
        return original(text, labels)

    monkeypatch.setattr(catalog, "_word_spans", observe)
    assert catalog.names_in_query(rows, "Meter 0432 的重量") == ["Meter 0432"]
    assert catalog.names_in_query(rows, "T0091 and Meter 0432") == ["Meter 0091", "Meter 0432"]
    assert catalog.names_in_query(rows, "Meter 0432-U") == []
    assert catalog.names_in_query(rows, "Hub 0002 和 表0044") == ["Hub 0002", "Meter 0044"]
    assert sizes and max(sizes) <= 2


def test_text_owner_index_preserves_scope_and_never_aliases_the_board(monkeypatch):
    board = asset("Violet", "K101")
    part = asset("Violet", "K101", subject="ZX-77", collection="datasheets", aliases=["Board Kit"])
    other = asset("Petal", "K102", subject="ZX-88", collection="datasheets", deleted=True)
    part["asset_id"] = "sheet"
    boards, sheets = catalog.CatalogView([board]), catalog.CatalogView([part, other])
    joined = catalog.CatalogView.combine([boards, sheets])
    calls = []
    project = catalog.text_record

    def record(row):
        calls.append(row)
        return project(row)

    monkeypatch.setattr(catalog, "text_record", record)
    assert catalog.text_records(boards) is boards
    visible = catalog.text_records(joined)
    assert visible is catalog.text_records(joined)
    assert catalog.names_in_query(visible, "K101 and ZX-77") == ["Violet", "ZX-77"]
    assert catalog.names_in_query(catalog.text_records(sheets), "K101") == []
    assert catalog.names_in_query(visible, "Board Kit and ZX-88") == []
    assert catalog.names_in_query(joined, "Board Kit") == ["Violet"]
    assert calls == [board, part]
    assert catalog.names_in_query(catalog.text_records([part]), "K101") == []
    assert calls == [board, part, part]


def test_mutating_and_switching_the_same_visible_rows_never_reuses_a_binding():
    first = asset("Cedar", "P700", aliases=["Amber"])
    other = asset("Amber", "P701")
    rows = [first]
    assert catalog.names_in_query(rows, "Amber 的尺寸") == ["Cedar"]
    rows.append(other)
    assert catalog.names_in_query(rows, "Amber 的尺寸") == ["Amber"]
    other["current_revision"] += 1
    assert catalog.names_in_query(rows, "Amber 的尺寸") == ["Cedar"]
    first["aliases"].clear()
    assert not catalog.names_in_query(rows, "Amber 的尺寸")
    first.update(product="Juniper", sku="P701")
    assert catalog.names_in_query(rows, "P701") == ["Juniper"]
    assert not catalog.names_in_query(rows, "Cedar 和 P700")
    first["deleted_at"] = "removed"
    assert not catalog.names_in_query(rows, "P701")


@pytest.mark.parametrize(
    "status",
    [
        {"lifecycle": "deleted"},
        {"deleted": True},
        {"deleted_at": "removed"},
        {"current_revision": 2},
        {"current_revision": None},
    ],
)
def test_invisible_rows_cannot_shadow_a_visible_code_or_supply_an_alias(status):
    visible = asset("Marker", "R100")
    shadow = asset("R100", "X999", aliases=["Secret"], **status)
    rows = [shadow, visible]
    assert catalog.names_in_query(rows, "R100") == ["Marker"]
    assert not catalog.names_in_query(rows, "Secret X999")
    assert catalog.filter_assets(rows, {}, include_history=True) == [visible]


def test_unfiltered_reads_remain_fresh_and_honor_history_and_families():
    rows = [
        asset("Panel", "P10", family="release", version="1.0"),
        asset("Panel", "P11", family="release", version="1.1"),
        asset("Panel", "P12", family="release", version="1.2", lifecycle="superseded"),
        {"asset_id": "loose", "product": "Loose"},
    ]
    original = deepcopy(rows)
    current = catalog.filter_assets(rows, {})
    assert [r["asset_id"] for r in current] == ["loose", "P11"]
    current.clear()
    assert catalog.filter_assets(rows, {}, include_history=True) == rows
    assert catalog.filter_assets(rows, {"product": "Panel"}) == [rows[1]]
    assert rows == original


def test_shared_source_and_typographic_spelling_keep_the_same_precedence():
    primary = asset("Probe Ⅱ", "SKU:AB9/CD9", aliases=["Duo", "Probe 3"])
    related = asset("Bridge", "B8", related_products=["Module 9"])
    shared = {
        "product_sources": [
            {"product": "Probe 3", "sku": "P9"},
            {"product": "Probe Ⅱ", "sku": "P9"},
        ]
    }
    rows = [primary, related, shared]
    assert catalog.names_in_query(rows, "CD9") == ["Probe Ⅱ"]
    assert catalog.names_in_query(rows, "Probe 3") == ["Probe 3"]
    assert catalog.names_in_query(rows, "Probe II and Module 9") == ["Probe Ⅱ", "Module 9"]
    assert catalog.names_in_query(rows, "P9") == ["Probe 3", "Probe Ⅱ"]
    assert catalog.names_in_query(rows, "Probe 二代") == ["Probe Ⅱ"]
    assert catalog.names_in_query(rows, "Ｐｒｏｂｅ３") == []
    shared["product_sources"].pop()
    assert catalog.names_in_query(rows, "P9") == ["Probe 3"]
    # Disambiguating file queries requires labels absent from the query.
    assert set(catalog._labels(rows, "Duo")) >= {"probe 3", "module 9", "duo", "cd9", "p9"}


def test_indexed_candidates_keep_every_pair_and_conflict_from_linear_search():
    rows = [
        asset("Probe Ⅱ", "SKU:AB9/CD9", aliases=["Pair", "Maker"], path="kit/r1.pdf"),
        asset("Probe Ⅱ", "Z9", path="kit/r2.pdf"),
        asset("Maker", "Z9", path="maker/handbook.pdf"),
        asset("Shadow", "AB9", deleted=True, path="hidden.pdf"),
        asset("Bridge", "B8", related_products=["Module 9"], path="base/bridge.pdf", role="base"),
        asset("Module 9", None, asset_id="om", path="m9.pdf"),
        asset("Module 9", "M9", path="m900.pdf"),
        asset(
            "Unnamed",
            None,
            asset_id="shared",
            path="pair.pdf",
            kind="datasheet",
            subject="Chip1",
            product_sources=[
                {"product": "Probe Ⅱ", "sku": "AB9"},
                {"product": "Module 9", "sku": "M9"},
            ],
        ),
        asset("New", "N1", family="release", version="1.1", path="a.pdf"),
        asset("New", "N2", family="release", version="1.0", path="b.pdf"),
    ]
    for i, r in enumerate(rows):
        r["asset_id"] = str(i)
    view = catalog.CatalogView(rows)
    assert len(view) == len(rows) - 1
    for query in (
        "Probe II",
        "Probe 二代",
        "Pair",
        "AB9",
        "Ｐｒｏｂｅ３",
        "Maker",
        "AB9 或 M9",
        "m9.pdf",
        "kit/r1.pdf",
        "Z9",
        "B8",
        "Maker M9",
        "Z9 与 B8",
        "Module 9 底座",
        "Chip1 数据手册",
        "Shadow",
    ):
        assert catalog._labels(view, query) == catalog._labels(list(view), query)
        assert catalog.names_in_query(view, query) == catalog.names_in_query(rows, query)
        req = {"q": query}
        assert catalog.select_files(view, req) == catalog.select_files(rows, req)
    for product in ("Probe II", "Probe Ⅱ", "Pair", "Maker", "Module 9", "New", "Shadow", None):
        for sku in ("M9", "Z9", "AB9", "CD9", "N1", None):
            filters = {k: v for k, v in {"product": product, "sku": sku}.items() if v}
            for include_history in (True, False):
                assert list(
                    catalog.filter_assets(view, filters, include_history)
                ) == catalog.filter_assets(rows, filters, include_history)
            if filters:
                assert catalog.select_files(view, {"filters": filters}) == catalog.select_files(
                    rows, {"filters": filters}
                )


def test_attachment_index_bounds_work_without_assuming_sku_uniqueness():
    rows = [asset(f"Meter {i}", f"T{i}", path=f"product/{i}.png") for i in range(1000)]
    rows += [asset("Meter 30", "T30", path="other.png"), asset("Meter 30", "K8", path="alias.png")]
    view = catalog.CatalogView(rows)
    assert len(view.candidates("meter 30", "t30")) == 3
    assert len(view.candidates("", "k8")) == 3
    assert view.candidates("unknown", "") == []
    assert len(view.named(["Meter 30"])) == 3
    assert list(catalog.filter_assets(view, {})) == rows


@pytest.mark.parametrize("mixed", [False, True])
def test_joined_views_preserve_alias_priority_collisions_and_release_order(mixed):
    from itertools import permutations

    groups = [
        [
            asset("Board", "Q1", path="one/X.pdf", aliases=["Maker"], family="release", version="1"),
            asset("Board", "Q1", path="one/x.PDF", aliases=["Maker"], family="release", version="2"),
        ],
        [
            asset("Maker", "A1/Q1", path="two/x.PDF", related_products=["Board"]),
            asset("NoShow", "Q2", deleted=True),
        ],
        [
            asset(
                "C",
                "C1",
                path="three/Y.pdf",
                subject="IC",
                product_sources=[
                    {"product": "Board", "sku": "Q1"},
                    {"product": "Board Mini", "sku": "Q3"},
                ],
                family="manual" if mixed else None,
            ),
            asset("Board Mini", "Q3", path="three/Z.pdf", subject="IC", aliases=["Board"]),
        ],
    ]
    for i, group in enumerate(groups):
        for j, row in enumerate(group):
            row["collection"] = ("products-docs", "schematics", "datasheets")[i]
            row["asset_id"] = str(i) + str(j)
    parts = [catalog.CatalogView(rows) for rows in groups]
    for order in permutations(parts):
        joined = catalog.CatalogView.combine(order)
        linear = catalog.CatalogView([r for part in order for r in part])
        for a, b in ((joined, linear), (joined.default_releases, linear.default_releases)):
            assert a == b
            for name in (
                "labels",
                "codes",
                "owners",
                "aliases",
                "collections",
                "products",
                "skus",
                "repos",
                "subjects",
                "subject_rows",
                "paths",
                "files",
            ):
                assert getattr(a, name) == getattr(b, name), name
                if isinstance(getattr(a, name), dict):
                    assert tuple(getattr(a, name)) == tuple(getattr(b, name)), name
            for q in ("Maker", "Board", "Q1", "IC", "Board Mini", "x.PDF", "NoShow"):
                assert catalog.select_files(a, {"q": q}) == catalog.select_files(list(b), {"q": q})
    assert parts[0].labels["maker"] == {"Board"}


def test_join_never_reuses_postings_outside_a_view():
    base = catalog.CatalogView([asset("Hub X", "P1", aliases=["Shared"])])
    extra = catalog.CatalogView([asset("Shared", "X1", collection="design-sources")])
    assert catalog.CatalogView.combine([base, extra]).labels["shared"] == {"Shared"}
    assert catalog.CatalogView.combine([base]).labels["shared"] == {"Hub X"}
    assert not catalog.CatalogView.combine([]).owners
