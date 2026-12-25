import json

from kb.agent_view import compact
from tests.test_models import PRODUCTS, seed


def rpc(client, headers, name, args):
    packet = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    result = client.post("/mcp", json=packet, headers=headers).raise_for_status().json()["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def test_compact_matches_pins_and_allows_full(client, store, key):
    seed(store)
    reader = key(
        scopes=["search", "text.read"], search_collections=[PRODUCTS], text_collections=[PRODUCTS]
    )
    agent = {**reader, "X-M5KB-Response": "compact"}
    args = {"q": "Board Seven 产品重量", "retrieval": "local"}
    raw = rpc(client, reader, "search", args)
    view = rpc(client, agent, "search", args)
    assert rpc(client, agent, "search", {**args, "detail": "full"}) == raw
    assert rpc(client, {**reader, "User-Agent": "m5kb-skill/2.2"}, "search", args) == view
    assert rpc(client, {**reader, "User-Agent": "m5kb-skill/2.3"}, "search", args) == raw
    assert view["detail"] == "compact" and view["outcome"] == raw["outcome"]
    assert "scores" in raw["results"][0] and "scores" not in view["results"][0]
    assert rpc(client, reader, "search", {**args, "detail": "compact"}) == view
    pin = {k: view["results"][0]["citation"][k] for k in ["asset_id", "doc_id", "revision"]}
    assert "7.1g" in rpc(client, agent, "search", {"read": pin})["read"]["text"]
    assert (
        rpc(client, agent, "search", {"detail": "full", "collections": ["progress"], **args})["status"]
        == 403
    )
    assert rpc(client, agent, "search", {"detail": "other", **args})["status"] == 400


def test_bounded_response_preserves_warnings_and_source():
    row = {
        "snippet": "original",
        "context": {"text": "a" * 3000},
        "review_required": True,
        "citation": {"line_start": 12, "distribution_notice": "intranet_only"},
    }
    data = {"total": 8, "results": [row] * 3, "outcome": "conflict"}
    view = compact("search", data)
    assert view["has_more"] and view["truncated"] and view["outcome"] == "conflict"
    assert view["results"][0] == row and view["results"][-1]["context_omitted"]
    assert all(r["review_required"] and r["citation"] == row["citation"] for r in view["results"])
    assert "context" in row
    large = compact("search", dict(data, results=[dict(row, snippet="x" * 20000)]))
    assert large["detail_required"] and not large["results"] and "full" in large["hint"]


def test_file_cursor_crosses_pages_without_drops(client, store, key):
    for i in range(5):
        seed(store, key=f"product{i}")
    agent = {**key(scopes=["files.read"], files_collections=[PRODUCTS]), "X-M5KB-Response": "compact"}
    args = {"collection": PRODUCTS}
    full = rpc(client, agent, "list_files", {**args, "detail": "full"})
    first = rpc(client, agent, "list_files", args)
    second = rpc(client, agent, "list_files", {**args, "cursor": first["next_cursor"]})
    assert len(first["results"]) == 3 and not second["next_cursor"]
    assert [row["asset_id"] for row in first["results"] + second["results"]] == [
        row["asset_id"] for row in full["results"]
    ]
