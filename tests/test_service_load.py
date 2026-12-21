import asyncio
import json
from argparse import Namespace
from copy import deepcopy

import httpx
import pytest

from benchmarks import service_load
from benchmarks.replay_files import service
from benchmarks.service_load import Sample, summary, timing


def test_load_guest_does_not_reuse_cookies_or_tokens(monkeypatch):
    profile = {
        "id": "lan-reader",
        "name": "公司内网",
        "scopes": ["files.read", "search", "text.read"],
        "guest": True,
    }
    seen = []

    def handle(request):
        seen.append(request.url.path)
        assert not {"cookie", "authorization"} & set(request.headers)
        return httpx.Response(200, json=profile, headers={"Set-Cookie": "session=unsafe; Path=/"})

    async def measure(client, **options):
        await client.post("/mcp")
        return {"passed": True}

    original = httpx.AsyncClient
    monkeypatch.setenv("BASE_URL", "https://kb.example")
    monkeypatch.setenv("KB_TOKEN_FILE", "does-not-exist")
    monkeypatch.delenv("KB_CA_FILE", raising=False)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **opts: original(transport=httpx.MockTransport(handle), **opts)
    )
    monkeypatch.setattr(service_load, "evaluate", measure)
    args = Namespace(lan_readonly=True, concurrency=2)
    assert asyncio.run(service_load.main(args))["identity"] == "lan-reader"
    assert seen == ["/api/v1/me", "/mcp"]
    profile["scopes"].append("write")
    with pytest.raises(ValueError):
        asyncio.run(service_load.main(args))
    monkeypatch.setenv("BASE_URL", "http://localhost")
    with pytest.raises(ValueError):
        asyncio.run(service_load.main(args))
    assert seen == ["/api/v1/me", "/mcp", "/api/v1/me"]


def test_cli_keeps_connections_past_default_client_pool_expiry(store, admin, monkeypatch):
    from kb import cli

    settings = {}
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setattr("sys.argv", ["kb", "serve"])
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: settings.update(kwargs))
    monkeypatch.setattr(cli.os, "umask", lambda mode: None)
    cli.main()
    assert 5 < settings["timeout_keep_alive"] <= 30


def test_timing_phase_boundaries_are_opt_in_and_sanitized(store, key, monkeypatch):
    user = key(scopes=["files.read"], files_collections=["products-docs"])
    uri = "/api/v1/files"
    query = {"collection": "products-docs"}
    monkeypatch.delenv("KB_SERVER_TIMING", raising=False)
    with service(store, live=True) as http:
        response = http.get(uri, params=query, headers=user)
        assert response.status_code == 200 and timing(response) == (None, None)
    monkeypatch.setenv("KB_SERVER_TIMING", "1")
    with service(store, live=True) as http:
        response = http.get(uri, params=query)
        assert response.status_code == 401 and "server-timing" not in response.headers
        response = http.get(uri, params=query, headers=user)
        assert response.status_code == 200
        app, audit = timing(response)
        assert app >= 0 and audit >= 0
        response = http.get(uri, params={"collection": "firmware"}, headers=user)
        assert response.status_code == 403 and "server-timing" not in response.headers
    bad = httpx.Response(200, headers={"server-timing": "unknown;dur=1.000, audit;dur=0.200"})
    assert timing(bad) == (None, None)


def test_timing_aggregation_keeps_all_planned_requests():
    result = summary(
        [
            Sample("sample", 0.0, 0.0, 0.01, 0.2, None, 0.045, 0.014),
            Sample("sample", 0.1, 0.1, 0.11, 0.4, "timeout"),
        ],
        1,
        0.4,
    )
    assert result["server_timed"] == 1
    assert result["server_app_ms"]["p99"] == 45
    assert result["server_audit_ms"]["p99"] == 14
    assert result["end_to_end_ms"]["p99"] == 300
    assert result["planned"] == 3 and result["correct"] == 1
    assert result["failures"] == {"timeout": 1, "client_overflow": 1}


def test_local_changes_only_search_and_facts_on_the_wire():
    original = deepcopy(service_load.CASES)
    assert len(original) == 8

    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200))
        async with httpx.AsyncClient(transport=transport, base_url="https://kb.example") as client:
            for mode in ("auto", "local", "auto"):
                changed = set()
                cases = service_load.workload(mode)
                assert [case[:3] for case in cases] == [case[:3] for case in original]
                for seq, case in enumerate(cases):
                    sent = (await service_load.request(client, case, seq)).request
                    expected = original[seq].args
                    if case.operation == "files":
                        assert sent.method == "GET" and sent.url.params == httpx.QueryParams(expected)
                        continue
                    body = json.loads(sent.content)
                    args = body["params"]["arguments"] if case.protocol == "mcp" else body
                    if args != expected:
                        changed.add(case.name)
                        assert args == {**expected, "retrieval": "local"}
                assert changed == (
                    {"weight", "passage", "flash", "abstention"} if mode == "local" else set()
                )

    asyncio.run(run())
    assert service_load.CASES == original
    with pytest.raises(ValueError):
        service_load.workload("invalid")


LOCAL = {"route": "local", "requested": "local", "embedding": False, "judge": False}
PRIVATE = "sensitive-response-marker"


def probe(monkeypatch, responses, *, warmup=0, **kwargs):
    # Exercise the real abstention scorer without needing the rest of the pilot archive.
    case = next(c for c in service_load.CASES if c.name == "abstention")
    monkeypatch.setattr(service_load, "CASES", (case,))
    replies = iter(responses)

    def handle(request):
        rpc = json.loads(request.content)
        body = {
            "results": [],
            "outcome": "insufficient_evidence",
            "resolved_filters": {"product": "CoreS3"},
            "index_status": {"ready": 1},
            "detail": PRIVATE,
            **next(replies),
        }
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": rpc["id"],
                "result": {"structuredContent": body, "isError": False},
            },
        )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url="https://kb.example"
        ) as client:
            return await service_load.evaluate(
                client,
                seconds=(len(responses) - warmup) / 128,
                qps=128,
                concurrency=1,
                warmup=warmup / 128,
                **kwargs,
            )

    return asyncio.run(run())


def test_auto_routes_include_fallback_but_never_provider_text(monkeypatch, capsys):
    legacy = probe(monkeypatch, [{}])
    assert legacy["passed"] and legacy["total"]["retrieval"]["routes"]["unknown"] == 1
    result = probe(
        monkeypatch,
        [
            {"retrieval": {"route": PRIVATE}},
            {"retrieval": dict(LOCAL, requested="auto")},
            {"retrieval": {"route": "hybrid", "embedding": True, "judge": True, "reason": PRIVATE}},
            {"retrieval": {"route": "fallback", "embedding": True}, "degraded": PRIVATE},
            {},
        ],
        warmup=1,
    )
    assert result["retrieval"] == "auto" and not result["passed"]
    assert result["total"]["failures"] == {"degraded": 1}
    assert result["warmup"]["correct"] == 1
    counts = result["total"]["retrieval"]
    assert counts["routes"] == {"local": 1, "hybrid": 1, "fallback": 1, "unknown": 1}
    assert counts["requests"] == 4 and counts["embedding"] == 2 and counts["judge"] == 1
    assert counts == result["protocols"]["mcp"]["retrieval"]
    assert counts == result["scenarios"]["abstention"]["retrieval"]
    assert result["protocols"]["http"]["retrieval"]["requests"] == 0
    progress = capsys.readouterr().err
    assert PRIVATE not in json.dumps(result) + progress
    assert json.loads(progress)["interval_retrieval"]["routes"]["unknown"] == 1


def test_local_requires_explicit_confirmation_including_warmup(monkeypatch):
    clean = {"retrieval": LOCAL}
    result = probe(monkeypatch, [clean], retrieval="local")
    assert result["passed"] and result["local_verified"]
    bad = [
        {},
        {"retrieval": dict(LOCAL, route=[PRIVATE])},
        {"retrieval": dict(LOCAL, route="hybrid")},
        {"retrieval": dict(LOCAL, requested="auto")},
        {"retrieval": dict(LOCAL, embedding=True)},
        {"retrieval": dict(LOCAL, judge=True)},
        {"retrieval": dict(LOCAL, judge=0)},
        {"retrieval": {"requested": "local", "route": "local"}},
    ]
    failed = probe(monkeypatch, bad, retrieval="local")
    assert not failed["passed"] and not failed["local_verified"]
    assert failed["total"]["failures"] == {"local_retrieval_unconfirmed": len(bad)}
    assert PRIVATE not in json.dumps(failed)
    warm = probe(monkeypatch, [clean, bad[4], clean], warmup=2, retrieval="local")
    assert warm["total"]["errors"] == 0 and warm["warmup"]["errors"] == 1
    assert not warm["passed"] and not warm["local_verified"]


def test_progress_separates_client_scheduling_and_waiting_from_the_round_trip():
    samples = [service_load.Sample("example", 10.0, 10.004, 10.010, 10.023, None)]
    interval = service_load.latencies(samples, "interval_")
    totals = service_load.summary(samples, 1, 1.0)
    assert totals["failures"] == {"client_overflow": 1}
    expected = {"scheduler": 4, "queue": 6, "dispatch": 10, "service": 13, "end_to_end": 23}
    for name, elapsed in expected.items():
        assert interval[f"interval_{name}_ms"] == totals[f"{name}_ms"]
        assert totals[f"{name}_ms"]["p99"] == elapsed
    assert not any(service_load.latencies([], "interval_").values())


def test_products_load_keeps_content_hashes_but_pins_new_lines_and_original():
    current, cells = service_load.edition("products-v3")
    assert current["source_rev"] != service_load.DATA["source_rev"]
    for key, n in (("f02", 74), ("f07", 80), ("f10", 87)):
        assert cells[key] == dict(service_load.CELLS[key], line=n)
    src = {
        "asset_id": "a",
        "doc_id": "d",
        "revision": 2,
        "collection": "products-docs",
        "line_start": 312,
        "line_end": 312,
        "sha256": current["sources"]["CoreS3"]["sha256"],
        "source_rev": current["source_rev"],
    }
    row = {
        "availability": "available",
        "asset_id": "file",
        "source_citation": src,
        "evidence_line": 312,
        "sha256": service_load.MANUAL_SHA,
        "size_bytes": 1586117,
        "media": {"pages": 64, "method": "restricted"},
        "links": {"original": "/api/v1/files/file/original"},
    }
    assert service_load.manual_source(row, "products-v3")
    assert not service_load.manual_source(row, "pilot-v1")
    for field, bad in (
        ("source_citation", dict(src, line_end=313)),
        ("evidence_line", 319),
        ("links", {}),
        ("sha256", "a" * 64),
        ("size_bytes", 1),
    ):
        assert not service_load.manual_source({**row, field: bad}, "products-v3")
    with pytest.raises(ValueError):
        service_load.edition("latest")
