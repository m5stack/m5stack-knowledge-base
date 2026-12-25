"""Exercise the usage filter, durable request journal and dashboard together."""

import json

from kb import insights, request_audit, traffic
from kb.app import create_app
from kb.db import Store, canonical, transaction
from kb.recovery import backup, restore
from tests.test_agent_view import rpc
from tests.test_lan import HOST, session
from tests.test_models import DOC, PRODUCTS, seed

ADMIN = "/api/v1/admin/"
SEARCH = "/api/v1/search"
QUERY = {"q": "Board Seven 产品重量", "retrieval": "local"}


def review(store, **fields):
    with store.connect() as db, transaction(db):
        db.execute(
            "INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (traffic.BASELINE, canonical(fields))
        )


def test_admin_access_and_control_plane_do_not_add_visits(client, key, admin):
    reader = key(scopes=["search"], search_collections=[PRODUCTS])
    for endpoint in ("insights", "usage"):
        assert client.get(ADMIN + endpoint).status_code == 401
        assert client.get(ADMIN + endpoint, headers=reader).status_code == 403
    for query in ("insights?days=2", "usage?before_id=1", "usage?offset=-1", "usage?limit=501"):
        assert client.get(ADMIN + query, headers=admin).status_code == 400
    for method in ("initialize", "tools/list"):
        body = {"jsonrpc": "2.0", "id": 1, "method": method}
        assert "result" in client.post("/mcp", headers=reader, json=body).json()
    assert client.get(ADMIN + "usage", headers=admin).json() == {"filtered": True, "results": []}
    info = client.get(ADMIN + "insights", headers=admin).json()
    assert info["days"] == 7 and info["summary"]["requests"] == 0
    assert info["coverage"]["since"] is None


def test_review_preserves_raw_audit_and_counts_real_http_and_mcp_calls(store, client, key, admin):
    seed(store)
    reader = key(
        scopes=["search", "text.read"], search_collections=[PRODUCTS], text_collections=[PRODUCTS]
    )
    bot = key(name="scheduled replay", scopes=["search"], search_collections=[PRODUCTS])
    bot_id = client.get("/api/v1/me", headers=bot).json()["id"]
    for identity in (reader, bot, reader):
        client.post(SEARCH, headers=identity, json=QUERY).raise_for_status()
    with store.connect() as db:
        prior, replay, manual = [
            row[0]
            for row in db.execute(
                "SELECT id FROM audit WHERE action=? ORDER BY id", ("POST " + SEARCH,)
            )
        ]
    review(store, through=prior, ids=[manual], test_actors=[bot_id], excluded=2, uncertain=1)

    # User-controlled labels never opt a real request out of the aggregate.
    agent = {**reader, "User-Agent": "scheduled replay", "X-M5KB-Response": "compact"}
    match = rpc(client, agent, "search", QUERY)
    pin = {k: match["results"][0]["citation"][k] for k in ("doc_id", "revision", "asset_id")}
    assert "7.1g" in rpc(client, agent, "search", {"read": pin})["read"]["text"]
    # Tool-level denial travels in a successful HTTP envelope.
    assert rpc(client, agent, "search", dict(QUERY, collections=["progress"]))["status"] == 403
    missing = {"q": "ZZZunknownSKU98326", "collections": [PRODUCTS], "retrieval": "local"}
    assert client.post(SEARCH, headers=reader, json=missing).json()["results"] == []

    overview = client.get(ADMIN + "insights?days=30", headers=admin).json()
    assert overview["coverage"]["excluded"] == 2 and overview["coverage"]["uncertain"] == 1
    assert overview["coverage"]["since"]
    assert overview["summary"] == {
        "requests": 4,
        "keys": 1,
        "visitors": 0,
        "searches": 3,
        "reads": 1,
        "originals": 0,
        "errors": 1,
    }
    assert overview["latency"]["samples"] == 4
    assert overview["retrieval"] == {
        "samples": 2,
        "empty": 1,
        "local": 2,
        "embedding": 0,
        "judge": 0,
        "routed": 2,
    }
    assert overview["leaders"]["gaps"] == [{"name": "产品文档", "count": 1}]
    assert overview["leaders"]["keys"] == [{"name": "tester", "count": 3}]
    assert client.get(ADMIN + "usage", headers=admin).json()["results"] == [
        {"action": "mcp.search", "requests": 3, "bytes": 0},
        {"action": "POST " + SEARCH, "requests": 1, "bytes": 0},
    ]
    raw = client.get(ADMIN + "audit", headers=admin).json()["results"]
    assert {prior, replay, manual} <= {row["id"] for row in raw}
    assert all("detail" not in row and "elapsed_ms" not in row for row in raw)
    assert any(row["action"] == "mcp.search" and row["result"] == 403 for row in raw)
    with store.connect() as db:
        details = list(db.execute("SELECT detail FROM request_metrics"))
    assert len(details) == 7
    for query in (QUERY, missing):
        assert query["q"] not in str([overview, raw, [row[0] for row in details]])


def test_bytes_count_successful_transfers_only(store, client, key, admin):
    item = seed(store)
    reader = key(scopes=["files.read"], files_collections=[PRODUCTS])
    url = "/api/v1/files/" + item["asset_id"]
    for suffix in ("", "/original"):
        client.get(url + suffix, headers=reader).raise_for_status()
    usage = client.get(ADMIN + "usage", headers=admin).json()["results"]
    assert {row["action"]: row["bytes"] for row in usage} == {
        "GET /api/v1/files/{asset_id}": 0,
        "GET /api/v1/files/{asset_id}/original": len(DOC.encode()),
    }


def test_lan_source_is_deduplicated_and_rotates_without_disclosing_peer(store, admin, monkeypatch):
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", PRODUCTS)
    seed(store)
    with session(create_app(store)) as http:
        for _ in range(2):
            http.post(SEARCH, json=QUERY).raise_for_status()
        result = http.get(ADMIN + "insights", headers=admin).json()
        assert result["summary"]["visitors"] == 1 and result["summary"]["keys"] == 0
        monkeypatch.setattr(traffic, "today", lambda: "2100-01-01")
        http.post(SEARCH, json=QUERY).raise_for_status()
    with store.connect() as db:
        raw = [tuple(r) for r in db.execute("SELECT * FROM audit")]
        details = [
            json.loads(r[0]) for r in db.execute("SELECT detail FROM request_metrics ORDER BY audit_id")
        ]
    first, again, later = [item["visitor"] for item in details]
    assert first == again != later and first not in str(result)
    assert "127.0.0.1" not in str([raw, details, result])


def test_legacy_and_measured_pending_events_survive_replay_and_restore(
    store, admin, tmp_path, monkeypatch
):
    # Hold the primary writer to exercise real durable queue records of both formats.
    action = "POST " + SEARCH
    with store.connect() as db, transaction(db):
        request_audit.record(store, "lan-reader", action, 200, {})
        sample = {"hits": 1, "elapsed_ms": 5, "storage_sample": ["2026-01-02", 128]}
        request_audit.record(store, "lan-reader", action, 200, {"_detail": sample})
    assert request_audit.drain(store) == 2 and request_audit.drain(store) == 0
    snapshot = tmp_path / "before"
    backup(store, snapshot)
    with store.connect() as db:
        measured = db.execute("SELECT audit_id FROM request_metrics").fetchone()[0]
    review(store, ids=[measured], excluded=1)
    sample.update(elapsed_ms=20, storage_sample=["2026-01-02", 999])
    request_audit.record(store, "lan-reader", action, 200, {"_detail": sample})
    target = tmp_path / "after"
    restore(store, snapshot, target)
    recovered = Store(target)
    with recovered.connect() as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("SELECT count(*) FROM request_metrics").fetchone()[0] == 2
        legacy, current = sorted(traffic.rows(db, "", "9999"), key=lambda r: r["id"])
        assert "elapsed_ms" not in legacy and current["elapsed_ms"] == 20
        assert "storage_sample" not in current
        assert traffic.coverage(db)["excluded"] == 1
    monkeypatch.setattr(insights, "now", lambda: "2026-01-03T00:00:00.000+00:00")
    monkeypatch.setattr(insights, "database_bytes", lambda root: 200)
    assert insights.report(recovered, 7)["storage"]["growth_bytes"] == 72
    assert insights.report(recovered, 1)["storage"]["growth_bytes"] is None


def test_operator_filter_is_explicit_reversible_and_never_deletes(store, client, key, admin):
    import pytest

    from ops.review_usage import review_ids

    seed(store)
    reader = key(scopes=["search"], search_collections=[PRODUCTS])
    client.post(SEARCH, json=QUERY, headers=reader).raise_for_status()
    client.get(ADMIN + "usage", headers=admin).raise_for_status()
    with store.connect() as db:
        audit = db.execute("SELECT * FROM audit ORDER BY id").fetchall()
    real, control = (r["id"] for r in audit[-2:])
    with pytest.raises(ValueError):
        review_ids(store, [real, control], apply=True)
    assert review_ids(store, [real]) == {"applied": False, "change_in_excluded": 1}
    assert review_ids(store, [real, real], apply=True)["change_in_excluded"] == 1
    assert not review_ids(store, [real], apply=True)["applied"]
    assert insights.report(store, 1)["summary"]["requests"] == 0
    assert review_ids(store, [real], restore=True, apply=True)["change_in_excluded"] == -1
    assert insights.report(store, 1)["summary"]["requests"] == 1
    with store.connect() as db:
        assert db.execute("SELECT * FROM audit ORDER BY id").fetchall() == audit
