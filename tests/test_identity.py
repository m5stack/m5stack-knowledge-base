import json

from benchmarks.check_identity import COLLECTION, REVISION, assess, cases


def test_measure_aliases_and_skus_against_expected_product_sets(tmp_path):
    entries = [
        {
            "metadata": {"product": product, "sku": sku},
            "sha256": digit * 64,
        }
        for product, sku, digit in (
            ("Indoor Ⅳ", "SKU:F4/F5", "a"),
            ("Indoor Ⅵ", "F5", "b"),
        )
    ]
    source = {"source_rev": REVISION, "collection": COLLECTION, "entries": entries}
    file = tmp_path / "plan.json"
    file.write_text(json.dumps({"sources": [source]}))
    expected = cases([file])
    assert expected["Indoor Ⅳ"] == expected["Indoor IV"] == expected["F4"]
    assert set(expected["F5"]) == {"Indoor Ⅳ", "Indoor Ⅵ"}


def test_only_selected_file_can_offer_a_link():
    gold = {"Device": ("K1", "a" * 64), "Device Lite": ("K1", "b" * 64)}
    rows = [
        {
            "product": name,
            "collection": COLLECTION,
            "source_rev": REVISION,
            "doc_id": "d" + str(i),
            "asset_id": "a" + str(i),
            "revision": 2,
            "availability": "available",
            "sku": sku,
            "sha256": sha,
        }
        for i, (name, (sku, sha)) in enumerate(gold.items())
    ]
    response = {"results": rows, "outcome": "ambiguous", "clarification": "请选择型号"}
    assert assess("find_files", response, gold) == "ok"
    rows[0]["links"] = {"original": "/api/v1/files/a0/original"}
    assert assess("find_files", response, gold) == "premature_download"
    confirmed = {"results": [rows[0]], "outcome": "found"}
    selected = {"Device": gold["Device"]}
    assert assess("find_files", confirmed, selected) == "ok"
    rows[0]["links"] = {"original": "/api/v1/files/a1/original"}
    assert assess("find_files", confirmed, selected) == "wrong_link"
    row = {
        "product": "Device",
        "key": "product_weight",
        "sku": "K1",
        "type": "fact",
        "citation": rows[0],
    }
    result = {
        "results": [row],
        "outcome": "found",
        "coverage": {"members": ["Device"], "missing_products": []},
    }
    assert assess("search", result, selected) == "ok"
    row["key"] = "gross_weight"
    assert assess("search", result, selected) == "wrong_property"
    row["key"] = "product_weight"
    row["citation"]["sha256"] = "b" * 64
    assert assess("search", result, selected) == "wrong_source"
