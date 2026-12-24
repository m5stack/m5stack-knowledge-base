"""Only synthetic grading units. Never inspect or print a held-out question."""

import json
import sqlite3
from collections import Counter

import httpx
import pytest

from benchmarks import compare_retrieval as bench
from tests.test_measure_retrieval import CITE, LINE, SECRET, answer, client, packet, synthetic
from tests.test_pairs import PAGE, REV, SOURCE, _example


def _panel():
    data = synthetic()
    return [
        bench.Question(suite, n, data["cases"][0], data)
        for n, suite in enumerate(("v2", "semantic"), 1)
    ]


def _query(request):
    msg = json.loads(request.content) if request.content else {}
    rpc = request.url.path == "/mcp"
    args = msg["params"]["arguments"] if rpc else msg
    return msg, rpc, args


def test_grading_uses_same_questions_and_hides_data(monkeypatch, tmp_path):
    monkeypatch.setattr(bench, "questions", lambda _: _panel())
    calls = Counter()

    def handler(request):
        msg, rpc, args = _query(request)
        calls[(rpc, "q" in args)] += 1
        if "q" in args:
            assert args == {"q": SECRET, "limit": 10, "retrieval": "auto"}
            body = answer()
            body["retrieval"]["reason"] = SECRET
        else:
            body = {"citation": CITE, "text": LINE}
        return httpx.Response(200, json=packet(msg["id"], body) if rpc else body)

    db = tmp_path / "state"
    with client(handler) as api:
        got = bench.run(api, ".", db, "hybrid_jev", jobs=2)
        assert got["products"]["passed"] == got["products"]["parity"] == 2
        assert got["products"]["http"]["latency_ms"]["n"] == 2
        assert got["products"]["http"]["both"] == 2
        assert got["products"]["matched"] == 1
        assert bench.run(api, ".", db, "hybrid_jev", retry=True)["executed"] == 0
        with pytest.raises(ValueError):
            bench.run(api, ".", db, "hybrid")
        with pytest.raises(ValueError):
            bench.run(api, ".", db, "hybrid_jev", run_id="other")
    assert calls == {(False, True): 2, (True, True): 2, (False, False): 1, (True, False): 1}
    assert SECRET not in json.dumps(got)
    assert db.stat().st_mode & 0o077 == 0
    with sqlite3.connect(db) as con:
        assert SECRET not in "".join(con.iterdump())


@pytest.mark.parametrize(
    "fault", ["fallback", "error", "parity", "not_found", "bad_read", "wrong_mode"]
)
def test_strict_resume_only_retries_execution_problems(monkeypatch, tmp_path, fault):
    monkeypatch.setattr(bench, "questions", lambda _: _panel()[:1])
    first = True

    def handler(request):
        msg, rpc, args = _query(request)
        if "q" in args:
            body = answer()
            if first:
                if fault == "fallback":
                    body["degraded"] = "models_unavailable"
                    body["retrieval"]["route"] = "fallback"
                elif fault == "error" and rpc:
                    raise httpx.ReadTimeout(SECRET)
                elif fault == "parity" and rpc:
                    body["other"] = True
                elif fault == "not_found":
                    body.update(results=[], total=0, outcome="not_found")
                elif fault == "wrong_mode":
                    body["retrieval"]["requested"] = "local"
        else:
            body = {"citation": CITE, "text": SECRET if first and fault == "bad_read" else LINE}
        return httpx.Response(200, json=packet(msg["id"], body) if rpc else body)

    with client(handler) as api:
        args = (api, ".", tmp_path / "state", "legacy")
        first_pass = bench.run(*args)
        assert first_pass["products"]["passed"] == 0
        assert first_pass["products"]["degraded"] == int(fault == "fallback")
        first = False
        resume = bench.run(*args, retry=True)
        if fault == "not_found":
            assert resume["executed"] == resume["products"]["passed"] == 0
        else:
            assert resume["executed"] == resume["products"]["passed"] == 1
            assert resume["first_pass"]["products"] == first_pass["products"]


def test_pairs_original_parameters_and_full_readback(monkeypatch, tmp_path):
    case = bench.pairs._case(PAGE, SOURCE, _example(True))
    monkeypatch.setattr(
        bench, "questions", lambda _: [bench.Question("pairs", 1, case, {"source_rev": REV})]
    )
    cite = {
        "collection": "products-docs",
        "source_rev": REV,
        "sha256": PAGE.sha256,
        "sku": PAGE.sku,
        "doc_id": "d",
        "asset_id": "a",
        "revision": 1,
        "line_start": 4,
        "line_end": 4,
        "column": 2,
    }

    def handler(request):
        msg, rpc, args = _query(request)
        if "q" in args:
            assert args == {"q": case.q, "retrieval": "local", "collections": ["products-docs"]}
            item = {
                "type": "fact",
                "product": PAGE.product,
                "sku": PAGE.sku,
                "citation": cite,
                "attribute": "间距",
                "origin": "spec",
                "value": "2mm",
                "snippet": "间距 | 2mm",
            }
            body = {
                "results": [item],
                "total": 1,
                "outcome": "insufficient_evidence",
                "retrieval": {
                    "route": "local",
                    "requested": "local",
                    "embedding": False,
                    "judge": False,
                },
            }
        else:
            line = SOURCE.splitlines()[3]
            body = {"citation": cite, "text": line, "total": len(SOURCE), "offset": SOURCE.index(line)}
        return httpx.Response(200, json=packet(msg["id"], body) if rpc else body)

    with client(handler) as api:
        got = bench.run(api, ".", tmp_path / "state", "local")
    assert got["products"]["total"] == 0
    score = got["suites"]["pairs"]
    assert score["passed"] == score["verified_lines"] == score["negative_passed"] == 1
    assert score["http"]["latency_ms"]["n"] == 1
    assert score["mcp"]["latency_ms"]["n"] == 1
    assert got["pair_kinds"]["partial"] == score


def test_access_denied_terminates_without_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(bench, "questions", lambda _: _panel()[:1])
    with client(lambda req: httpx.Response(403)) as api, pytest.raises(RuntimeError):
        bench.run(api, ".", tmp_path / "state", "local")


def test_asgi_status_errors_are_resumable(monkeypatch, tmp_path):
    from fastapi import FastAPI, Response
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/api/v1/search")
    @app.post("/mcp")
    def unavailable():
        return Response(status_code=503)

    monkeypatch.setattr(bench, "questions", lambda _: _panel())
    with TestClient(app) as api:
        report = bench.run(api, ".", tmp_path / "checkpoint", "legacy")
    assert report["products"]["errors"] == report["products"]["retryable"] == 2
    for channel in ("http", "mcp"):
        assert report["products"][channel]["error"] == 2
        assert report["products"][channel]["fallback"] == 0


def test_frozen_panel_shape_and_cli(monkeypatch, tmp_path, capsys):
    counts = dict(zip(bench.meter.SUITES, (92, 27, 16, 24, 36, 50, 50), strict=True))

    def fixtures(suite="v2"):
        data = synthetic()
        data.update(source_rev=bench.FROZEN, cases=data["cases"] * counts[suite])
        return data

    cases = [bench.pairs._case(PAGE, SOURCE, _example(i >= 20)) for i in range(28)]
    monkeypatch.setattr(bench.pairs, "corpus", lambda _: (bench.FROZEN, cases))
    monkeypatch.setattr(bench.v2, "load", fixtures)
    monkeypatch.setattr(bench.semantic, "load_fixture", fixtures)
    monkeypatch.setenv("KB_RETRIEVAL_STRATEGY", "hybrid")
    calls = Counter()

    def handler(request):
        msg, rpc, args = _query(request)
        assert args["retrieval"] == "auto"
        calls["mcp" if rpc else "http"] += 1
        body = answer()
        body.update(outcome="not_found", results=[], total=0)
        body["retrieval"]["judge"] = False
        return httpx.Response(200, json=packet(msg["id"], body) if rpc else body)

    monkeypatch.setattr(bench.api, "client", lambda **_: client(handler))
    args = ["--live", "--bundle", ".", "--run-id", SECRET, "--state", str(tmp_path / "panel")]
    assert bench.main(args) == 1
    log = capsys.readouterr().out
    assert SECRET not in log
    report = json.loads(log)
    assert calls == {"http": 323, "mcp": 323}
    assert report["products"]["parity"] == report["products"]["total"] == 295
    assert report["products"]["http"]["embedding"] == 295
    assert report["products"]["http"]["both"] == 0
    assert report["suites"]["pairs"]["positive"] == report["suites"]["pairs"]["multiline"] == 20
    assert report["suites"]["pairs"]["negative"] == 8
    assert report["products"]["retryable"] == report["suites"]["pairs"]["retryable"] == 0
    assert {s: r["total"] for s, r in report["suites"].items()} == {**counts, "pairs": 28}
    cases.pop()
    assert bench.main(args) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "comparison_failed"}
    assert calls == {"http": 323, "mcp": 323}
