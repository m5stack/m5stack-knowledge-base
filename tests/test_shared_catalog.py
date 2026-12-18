"""A shared datasheet is one asset, with a separate citation for each declared product."""

from copy import deepcopy

import pytest

from kb.catalog import filter_assets, names_in_query, resolve_query, select_files

PAIRS = (("Board A", "K123"), ("Board B", "K124"))


def manual(key="manual", pairs=PAIRS, **overrides):
    return {
        "asset_id": key,
        "collection": "datasheets",
        "kind": "datasheet",
        "role": "component",
        "path": f"{key}/Sensor123.pdf",
        "subject": "Sensor123",
        "version": "v1.0",
        "family": "Sensor123",
        "related_products": [p for p, _ in pairs],
        "product_sources": [
            {
                "product": p,
                "sku": s,
                "evidence_path": f"{s}.md",
                "evidence_line": i + 5,
                "evidence_sha256": str(i) * 64,
            }
            for i, (p, s) in enumerate(pairs)
        ],
        **overrides,
    }


def guide(product="Board A", sku="K700", alias="Panel"):
    return {
        "asset_id": sku,
        "collection": "products-docs",
        "kind": "document",
        "product": product,
        "sku": sku,
        "aliases": [alias],
        "hardware_version": "v1.0",
        "path": f"{sku}.md",
    }


@pytest.mark.parametrize("product,sku", PAIRS)
def test_product_and_sku_select_the_same_identity_and_canonical_source(product, sku):
    row = manual()
    before = deepcopy(row)
    expected = {"product": product, "sku": sku}
    assert names_in_query([row], f"{sku} 和 {product}") == [product]
    assert resolve_query([row], f"{sku} 手册") == {**expected, "kind": "datasheet"}
    for query, filters in [
        (f"找一下 {sku} 的手册", {}),
        (f"{product} {sku} Sensor123 数据手册", {}),
        (f"{product} 手册", {"sku": sku.lower()}),
        (f"{sku} 手册", {"product": product.lower()}),
        ("", {"product": product.lower()}),
        ("", {"sku": sku.lower()}),
        ("", expected),
    ]:
        original = filters.copy()
        result = select_files([row], {"q": query, "filters": filters})
        assert result["outcome"] == "found"
        assert result["results"] == [row] and result["results"][0] is row
        resolved = result["resolved_filters"]
        assert {k: resolved[k] for k in expected.keys() & resolved.keys()} == (
            expected if query else {k: expected[k] for k in filters}
        )
        assert filter_assets([row], resolved) == [row]
        assert filters == original and row == before


@pytest.mark.parametrize(
    "request_body",
    [
        {"q": "Sensor123"},
        {"q": "Sensor123.pdf"},
        {"q": "Board A 和 Board B 的手册"},
        {"filters": {"subject": "Sensor123"}},
        {"filters": {"filename": "Sensor123.pdf"}},
        {"filters": {"asset_id": "manual"}},
    ],
)
def test_one_physical_asset_no_arbitrary_binding(request_body):
    row = manual()
    result = select_files([row], request_body)
    assert result["outcome"] == "found"
    assert result["results"] == [row]
    assert not {"product", "sku"}.intersection(result["resolved_filters"])
    assert "product" not in row and "sku" not in row


@pytest.mark.parametrize(
    "request_body",
    [
        {"q": "Board A K124 数据手册"},
        {"q": "K123 Board B Sensor123 手册"},
        {"q": "K123 K124 手册"},
        {"q": "Board A 手册", "filters": {"sku": "K124"}},
        {"q": "K123 手册", "filters": {"product": "Board B"}},
        {"q": "Board B K124 手册", "filters": {"sku": "K123"}},
        {"filters": {"product": "Board B", "sku": "K123"}},
        {"filters": {"product": "Board A", "sku": "K124", "asset_id": "manual"}},
        {"q": "K123-X 手册"},
        {"q": "Board A K700 手册"},
        {"q": "Board A 硬件 v1.0 手册"},
        {"filters": {"sku": "K700"}},
        {"filters": {"sku": "K999"}},
        {"filters": {"product": "Board C"}},
        {"filters": {"sku": "K123", "hardware_version": "v1.0"}},
    ],
)
def test_no_cross_binding_or_hardware_inference(request_body):
    rows = [manual(), guide()]
    body = {**request_body, "filters": {"kind": "datasheet", **request_body.get("filters", {})}}
    result = select_files(rows, body)
    assert result["outcome"] == "not_found" and not result["results"]
    if not body.get("q"):
        assert not filter_assets(rows, body["filters"])


def test_visible_aliases_and_nested_skus_do_not_grant_other_products():
    row = manual()
    rows = [row, guide(), guide("Board C", "K900")]
    body = {"q": "Panel 手册", "filters": {"sku": "K124"}}
    assert not select_files(rows, body)["results"]
    body["filters"]["sku"] = "K123"
    assert select_files(rows, body)["results"] == [row]
    body = {"filters": {"product": "Panel", "kind": "datasheet"}}
    result = select_files(rows, body)
    assert result["resolved_filters"]["product"] == "Board A"
    mixed = {"filters": {"product": "Panel"}, "selection": "list"}
    assert select_files(rows[:2], mixed)["resolved_filters"] == {"product": "Board A"}
    assert select_files(rows, mixed)["resolved_filters"] == {"product": "Panel"}
    assert not select_files(rows, {**body, "collections": ["datasheets"]})["results"]
    assert not select_files([row, dict(guide(), deleted=True)], body)["results"]
    stale = manual("stale", [("Board A", "K999")], revision=1, current_revision=2)
    assert not names_in_query([row, stale], "K999")
    assert not select_files([row, stale], {"q": "K999 手册"})["results"]


def test_other_source_and_legacy_manual_do_not_inherit_nested_sku():
    row = manual()
    legacy = manual("legacy", product_sources=None, family="legacy")
    rows = [row, legacy, guide("Board C", "K123")]
    assert filter_assets(rows, {"kind": "datasheet", "sku": "K123"}) == [row]
    assert filter_assets(rows, {"product": "Board A", "sku": "K123"}) == [row]
    assert not filter_assets(rows, {"product": "Board C", "sku": "K123", "kind": "datasheet"})
    assert select_files(rows, {"q": "Board A K123 手册"})["results"] == [row]
    assert not select_files(rows, {"q": "Board C K123 手册"})["results"]
    assert filter_assets([legacy, guide()], {"sku": "K700", "kind": "datasheet"}) == [legacy]


def test_release_groups_distinguish_exact_pairs_and_count_assets_before_paging():
    original = manual("a")
    updated = manual("b", PAIRS[::-1], version="v2")
    swapped = manual("c", [("Board A", "K124"), ("Board B", "K123")], version="v3")
    rows = [swapped, updated, original]
    assert filter_assets(rows, {"sku": "K123", "product": "Board A"}) == [updated]
    assert filter_assets(rows, {"sku": "K123", "product": "Board B"}) == [swapped]
    for query in ("Sensor123", "Sensor123.pdf", "Board A 手册", "K123 手册"):
        result = select_files(rows, {"q": query, "limit": 1})
        assert result["outcome"] == "ambiguous" and result["clarification"]
        assert result["results"] == [updated, swapped]
    query = {"q": "Board A K123 手册"}
    assert select_files(rows, query)["results"] == [updated]
    assert select_files(rows, {**query, "include_history": True})["results"] == [original, updated]
    for filters in ({"asset_id": "a"}, {"version": "v1.0"}):
        assert select_files(rows, {**query, "filters": filters})["results"] == [original]
    assert not select_files(rows, {**query, "filters": {"asset_id": "c"}})["results"]
    assert not select_files(rows, {**query, "filters": {"version": "v3"}})["results"]
