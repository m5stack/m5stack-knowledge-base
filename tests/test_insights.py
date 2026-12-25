"""Dashboard calculations on a temporary manifest and already classified request rows."""

import json

import pytest
from fastapi import HTTPException

from kb import insights
from kb.access import Policy, issue
from kb.db import transaction
from kb.originals import publish, stage

TODAY = "2026-12-31T16:00:00.000+00:00"  # 2027-01-01 in Shanghai
PREVIOUS = "2026-12-31T15:59:59.999+00:00"
COVERAGE = {"excluded": 17, "uncertain": 4, "since": PREVIOUS}


def event(kind="search", **fields):
    return {
        "timestamp": TODAY,
        "actor": "lan-reader",
        "result": 200,
        "kind": kind,
        "asset_id": None,
        "doc_id": None,
        "query_hash": "private-query-hash",
        **fields,
    }


@pytest.fixture
def events(monkeypatch, store):
    store.migrate()
    records = []

    def rows(db, since, until):
        assert db.in_transaction
        assert until == "2027-01-01T16:00:00.000+00:00"
        yield from (entry for entry in records if since <= entry["timestamp"] < until)

    monkeypatch.setattr(insights, "now", lambda: TODAY)
    monkeypatch.setattr(insights.traffic, "rows", rows)
    monkeypatch.setattr(insights.traffic, "coverage", lambda db: COVERAGE.copy())
    return records


@pytest.mark.parametrize(
    ("days", "start", "first_day"),
    [
        (1, TODAY, "2027-01-01"),
        (7, "2026-12-25T16:00:00.000+00:00", "2026-12-26"),
        (30, "2026-12-02T16:00:00.000+00:00", "2026-12-03"),
    ],
)
def test_shanghai_window_and_unmeasured_history(store, events, days, start, first_day):
    events.extend(
        [
            event(timestamp=start[:10] + "T15:59:59.999+00:00"),
            event(timestamp=start),
            event(timestamp="2027-01-01T16:00:00.000+00:00"),
        ]
    )
    report = insights.report(store, days)
    assert report["days"] == len(report["daily"]) == days
    assert report["coverage"] == COVERAGE
    assert report["summary"] == {
        "requests": 1,
        "keys": 0,
        "visitors": None,
        "searches": 1,
        "reads": 0,
        "originals": 0,
        "errors": 0,
    }
    assert report["daily"][0] == {
        "day": first_day,
        "requests": 1,
        "keys": 0,
        "visitors": None,
        "searches": 1,
        "originals": 0,
    }
    assert report["daily"][-1]["day"] == "2027-01-01"
    assert all(row["requests"] == row["visitors"] == 0 for row in report["daily"][1:])
    assert report["latency"] == {"samples": 0, "mean_ms": None, "p95_ms": None, "p99_ms": None}
    assert not any(report["retrieval"].values())
    assert not any(report["leaders"].values())


def test_distinct_counts_search_denominators_and_routes(store, events):
    events.extend(
        [
            event(timestamp=PREVIOUS, visitor="first", hits=0, route="local", topic="datasheets"),
            event(
                timestamp=PREVIOUS, visitor="first", hits=5, route="hybrid", embedding=True, judge=True
            ),
            event(visitor="first", hits=2, outcome="insufficient_evidence", topic="datasheets"),
            event(visitor="second", hits=2, route="fallback", embedding=True, outcome="ambiguous"),
            event("files", actor="one", hits=0, route="local"),  # Directory listing.
            event("read", actor="one", timestamp=PREVIOUS, visitor="ignored"),
            event("original", actor="two"),
            event(actor="two", hits=0, route="local", result=500),
            event(actor="two"),  # Legacy search without outcome or count.
        ]
    )
    report = insights.report(store, 7)
    assert report["summary"] == {
        "requests": 9,
        "keys": 2,
        "visitors": 3,
        "searches": 6,
        "reads": 1,
        "originals": 1,
        "errors": 1,
    }
    assert report["daily"][-2:] == [
        {"day": "2026-12-31", "requests": 3, "keys": 1, "visitors": 1, "searches": 2, "originals": 0},
        {"day": "2027-01-01", "requests": 6, "keys": 2, "visitors": 2, "searches": 4, "originals": 1},
    ]
    assert report["retrieval"] == {
        "samples": 4,
        "empty": 1,
        "routed": 3,
        "local": 1,
        "embedding": 2,
        "judge": 1,
    }
    assert report["leaders"]["gaps"] == [{"name": "datasheets", "count": 2}]


def test_materials_and_keys_never_expose_private_fields(store, events):
    with store.connect() as db, transaction(db):
        key = issue(db, Policy(name="研发工具", scopes=["search"]), actor="owner")
        unsafe = issue(db, Policy(name=key["token"], scopes=["search"]), actor="owner")
        pages = []
        for n in (1, 2):
            path = f"private-folder/page{n}.md"
            pages.append(
                publish(
                    db,
                    "products-docs",
                    "device",
                    {"path": path, "product": "CoreS3", "title": f"CoreS3 手册 {n}"},
                    stage(store, path, b"private-content"),
                    expected=n - 1 or None,
                )
            )
        db.execute("INSERT INTO collections VALUES ('staff-only','sync',0)")
        internal = publish(
            db, "staff-only", "private", {"path": "private.md", "product": "private"}, None
        )
    events.extend(
        [
            event(
                "original", actor=key["id"], asset_id=pages[0]["asset_id"], doc_id=pages[0]["doc_id"]
            ),
            event("read", actor=key["id"], doc_id=pages[0]["doc_id"]),
            event("files", actor=unsafe["id"], asset_id=pages[1]["asset_id"]),
            event("original", actor=key["id"], asset_id=pages[1]["asset_id"], result=409),
            event("original", visitor="private-visitor", asset_id=internal["asset_id"]),
            event(match_asset=pages[0]["asset_id"], query="private-question", route="private-route"),
            event(match_asset=internal["asset_id"], product="private-input"),
        ]
    )
    report = insights.report(store, 1)
    assert report["leaders"] == {
        "keys": [{"name": "研发工具", "count": 2}],
        "documents": [{"name": "CoreS3 手册 2", "count": 3}],
        "products": [{"name": "CoreS3", "count": 4}],
        "originals": [{"name": "page1.md", "count": 1}],
        "gaps": [],
    }
    serialized = json.dumps(report, ensure_ascii=False)
    for value in (
        "private",
        str(store.root),
        key["id"],
        key["prefix"],
        unsafe["id"],
        pages[0]["doc_id"],
        pages[0]["asset_id"],
        internal["asset_id"],
    ):
        assert value not in serialized


def test_measured_zero_nearest_rank_and_top_five(store, events):
    events.append(event(elapsed_ms=0))
    assert insights.report(store, 1)["latency"] == {
        "samples": 1,
        "mean_ms": 0,
        "p95_ms": 0,
        "p99_ms": 0,
    }
    events.extend(event(elapsed_ms=n) for n in range(1, 100))
    events.extend(event(elapsed_ms=value) for value in (None, -1, False, float("nan")))
    events.extend(event(hits=0, topic=name) for name in ("F", "A", "Z", "Z", "B", "D", "C"))
    report = insights.report(store, 1)
    assert report["latency"] == {"samples": 100, "mean_ms": 49.5, "p95_ms": 94, "p99_ms": 98}
    assert [item["name"] for item in report["leaders"]["gaps"]] == ["Z", "A", "B", "C", "D"]


def test_storage_complete_snapshots_and_empty_totals(store, events):
    empty = insights.report(store, 1)
    assert not any(empty["summary"].values())
    assert empty["storage"]["last_sync"] is None
    with store.connect() as db:
        db.executemany(
            """INSERT INTO snapshots VALUES (?, 'private', 'products-docs', 'r', 'git', 'x', 1, ?, ?)""",
            [("first", 1, PREVIOUS), ("later", 0, TODAY)],
        )
    manifest = (store.root / "manifest.sqlite").stat().st_size
    for name in (
        "index.sqlite",
        "title_vectors.sqlite",
        "title_vectors.sqlite-wal",
        "model_usage.sqlite",
        "pending-audit.sqlite",
        "unrelated.sqlite",
        "index.sqlite-shm",
    ):
        (store.root / name).write_bytes(b"abc")
    storage = insights.report(store, 1)["storage"]
    assert storage["last_sync"] == PREVIOUS
    assert storage["database_bytes"] == manifest + 15
    assert storage["disk_total"] >= storage["disk_free"] >= 0
    with pytest.raises(HTTPException) as error:
        insights.report(store, 365)
    assert error.value.status_code == 400


def test_local_choice_after_vector_lookup_is_not_pure_local(store, events):
    events.append(event(hits=1, route="local", embedding=True))
    retrieval = insights.report(store, 1)["retrieval"]
    assert retrieval["local"] == 0 and retrieval["embedding"] == 1
