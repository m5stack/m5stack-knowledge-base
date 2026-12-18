"""Review passages must stay on one permitted page and keep its immutable citation."""

import sqlite3

import pytest

from kb import knowledge
from kb.db import transaction
from kb.originals import blob_path, publish, stage
from kb.worker import run

DOC = """# Gauge9

## 规格参数
|项目|参数|
|---|---|
|端子间距|2.8 mm|
|待机电流|USB 5V@12mA / Grove 3V@7mA|

## 线缆
端子插拔时应握住接头。

## 规格参数
|项目|Gauge9|Gauge9-Mini|
|---|---|---|
|端子间距|2.8 mm|9.9 mm|

## 产品对比
另一款端子间距为 9.8 mm。

## 修订记录
原型的端子未装配。
"""


def put(store, key="gauge", name="Gauge9", sku="G999", text=DOC, **options):
    path = key + ".md"
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "products-docs",
            key,
            {"path": path, "product": name, "sku": sku, "series": "Bench"},
            stage(store, path, text.encode()),
            **options,
        )


@pytest.fixture
def reader(store, key):
    headers = key(scopes=["search"], search_collections=["products-docs"])
    put(store)
    put(store, "other", "Meter8", "M888", "另一款端子间距为 7.6 mm。")
    assert run(store, once=True) == {"ready": 2}
    return headers


def both(client, headers, q="Gauge9 端子", *, op="search", status=200, **options):
    args = {"q": q, "related": True, **options}
    http = client.post("/api/v1/" + op, headers=headers, json=args)
    assert http.status_code == status
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": op, "arguments": args},
    }
    mcp = client.post("/mcp", headers=headers, json=body).raise_for_status().json()["result"]
    assert mcp["isError"] == (status != 200)
    if status == 200:
        assert http.json() == mcp["structuredContent"]
    else:
        assert status == mcp["structuredContent"]["status"]
    return http.json()


def test_opt_in_only_one_page_even_with_comparison_columns_and_history(reader, client):
    first = both(client, reader)
    assert first["related"] is True and first["outcome"] == "found" and first["total"] == 2
    assert first["resolved_filters"] == {"product": "Gauge9"}
    rows = first["results"]
    assert {(r["citation"]["line_start"], r["citation"]["line_end"]) for r in rows} == {
        (6, 6),
        (9, 10),
    }
    for row in rows:
        assert row["product"] == "Gauge9" and row["type"] == "passage" and row["review_required"]
        assert row["citation"]["revision"] == 1 and "links" not in row["citation"]
        assert not {"value", "attribute", "matched_condition", "matched_keys"}.intersection(row)
    assert both(client, reader, limit=1)["results"] == rows[:1]
    assert both(client, reader, "端子", filters={"sku": "G999"})["results"] == rows
    original = both(client, reader, "Gauge9 待机电流", related=False)
    assert original["outcome"] == "ambiguous" and "related" not in original
    review = both(client, reader, "Gauge9 待机电流 5V")
    (lead,) = review["results"]
    assert "USB 5V@12mA / Grove 3V@7mA" in lead["snippet"]
    assert "matched_condition" not in lead


@pytest.mark.parametrize(
    ("q", "filters"),
    [
        ("Gauge9", {}),
        ("端子", {}),
        ("Gauge9 和 Meter8 的端子", {}),
        ("Bench 系列 端子", {}),
        ("Gauge9 X404 端子", {}),
        ("Gauge9 端子 5.8mm", {}),
        ("Gauge9 待机电流 16V", {}),
        ("Gauge9 端子", {"sku": "M888"}),
        ("Gauge9 端子", {"series": "Bench"}),
        ("Gauge9 端子", {"product": "Meter8"}),
        ("Gauge9 端子", {"version": "v8.9"}),
        ("Gauge9 线缆", {}),  # heading only
    ],
)
def test_no_global_or_cross_model_fallback(reader, client, q, filters):
    empty = both(client, reader, q, filters=filters)
    assert empty["outcome"] == "not_found" and empty["related"]
    assert empty["total"] == 0 and not empty["results"]


@pytest.mark.parametrize(
    "options",
    [
        {"op": "facts"},
        {"attribute": "Flash"},
        {"include_history": True},
        {"related": 1},
        {"related": "true"},
        {"q": " ", "filters": {"sku": "G999"}},
    ],
)
def test_invalid_combinations_rejected(reader, client, options):
    both(client, reader, status=400, **options)


def test_pending_or_duplicate_version_never_promotes_the_other(reader, client, store):
    put(store, key="third", text="另一份端子说明。")
    for _ in range(2):
        assert both(client, reader)["outcome"] == "not_found"
        run(store, once=True)


def test_each_request_rechecks_current_page_and_access(reader, client, store, admin, key):
    cite = both(client, reader)["results"][0]["citation"]
    put(store, text="新端子正在验证。", expected=1)
    assert not both(client, reader)["results"]
    run(store, once=True)
    row = both(client, reader)["results"][0]
    assert row["citation"]["revision"] == 2 and row["citation"]["asset_id"] != cite["asset_id"]
    assert row["snippet"] == "新端子正在验证。"
    limited = key(scopes=["search"], search_collections=["progress"])
    assert not both(client, limited)["results"]
    both(client, limited, collections=["products-docs"], status=403)
    client.delete(
        "/api/v1/admin/docs/" + cite["doc_id"], headers={**admin, "If-Match": '"2"'}
    ).raise_for_status()
    assert both(client, reader)["outcome"] == "not_found"


def test_corrupt_original_cannot_supply_review_text(reader, client, store):
    sha = both(client, reader)["results"][0]["citation"]["sha256"]
    blob_path(store, sha).unlink()
    r = client.post("/api/v1/search", headers=reader, json={"q": "Gauge9 端子", "related": True})
    assert r.status_code == 503 and "results" not in r.json()
    assert not both(client, reader)["results"]


def test_unavailable_index_is_not_an_ordinary_negative(reader, client, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.DatabaseError()

    monkeypatch.setattr(knowledge, "_passages", fail)
    missing = both(client, reader)
    assert missing["related"] and missing["degraded"] == "index_unavailable"
    assert not missing["results"] and missing["outcome"] == "insufficient_evidence"
