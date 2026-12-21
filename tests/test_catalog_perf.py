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
