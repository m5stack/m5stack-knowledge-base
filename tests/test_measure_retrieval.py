"""No live data, credentials or fixture items are needed by these tests."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from benchmarks import measure_retrieval as meter

SECRET = "mustneverbeexported"
LINE = f"{SECRET} independent evidence"
CITE = {
    "collection": SECRET,
    "source_rev": SECRET,
    "path": f"{SECRET}.md",
    "sku": SECRET,
    "doc_id": SECRET,
    "asset_id": SECRET,
    "revision": 1,
    "line_start": 4,
    "line_end": 4,
    "sha256": meter.v2.sha(SECRET),
}


def synthetic(*args, **kwargs):
    evidence = {
        "product": SECRET,
        "sku": SECRET,
        "path": CITE["path"],
        "sha256": CITE["sha256"],
        "line": 4,
        "line_chars": len(LINE),
        "line_sha256": meter.v2.sha(LINE),
        "key_values": [LINE],
    }
    case = {
        "id": SECRET,
        "q": SECRET,
        "expect": "body_only",
        "anchor": "name",
        "group": "body",
        "language": "en",
        "evidence": [evidence],
    }
    return {
        "collection": SECRET,
        "source_rev": SECRET,
        "counts": {"expect": {"body_only": 1}},
        "cases": [case],
    }


@pytest.fixture(autouse=True)
def stub_grader_inputs(monkeypatch):
    monkeypatch.setattr(meter.v2, "load", synthetic)
    monkeypatch.setattr(meter.semantic, "load_fixture", synthetic)


def answer():
    row = {
        "type": "passage",
        "snippet": LINE,
        "sku": SECRET,
        "product": SECRET,
        "citation": CITE,
        "scores": {"title": 0.2, "content": 0, "title_cosine": -0.3, "jev": 1},
    }
    return {
        "outcome": "found",
        "total": 1,
        "index_status": {"ready": 1},
        "results": [row],
        "identification": [row],
        "retrieval": {
            "requested": "auto",
            "route": "hybrid",
            "reason": "supported_passages",
            "embedding": True,
            "judge": True,
            "judge_version": SECRET,
            "identity_candidates": 3,
        },
    }


def packet(number, data):
    return {
        "jsonrpc": "2.0",
        "id": number,
        "result": {
            "isError": False,
            "structuredContent": data,
            "content": [{"type": "text", "text": json.dumps(data)}],
        },
    }


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), base_url=f"http://{SECRET}.invalid")


def safe(report):
    dumped = json.dumps(report, allow_nan=False)
    assert all(s not in dumped for s in (SECRET, CITE["sha256"], "http://", "https://"))


@pytest.mark.parametrize("wrong_line", [False, True])
def test_v2_cli_grades_exact_reads_and_times_only_search(monkeypatch, capsys, wrong_line):
    called = []

    def handler(request):
        data = json.loads(request.content) if request.content else {}
        rpc = request.url.path == "/mcp"
        args = data["params"]["arguments"] if rpc else data
        search = "q" in args
        called.append((rpc, search))
        if search:
            assert args == {"q": SECRET, "limit": 10, "retrieval": "auto"}
            body = answer()
        else:
            assert request.method == ("POST" if rpc else "GET")
            body = {"citation": CITE, "text": SECRET if wrong_line else LINE}
        return httpx.Response(200, json=packet(data["id"], body) if rpc else body)

    ticks = iter([0, 90_000_000, 91_000_000, 93_000_000])
    monkeypatch.setattr(meter, "time", SimpleNamespace(perf_counter_ns=ticks.__next__))
    monkeypatch.setattr(meter, "service_client", lambda: client(handler))
    assert meter.main(["--live", "--suite", "v2", "--retrieval", "auto", "--read-back"]) == int(
        wrong_line
    )
    assert called == [(False, True), (True, True), (False, False), (True, False)]
    stdout, stderr = capsys.readouterr()
    assert not stderr and len(stdout.splitlines()) == 1
    report = json.loads(stdout)
    safe(report)
    assert report["total"] == report["parity"] == 1
    assert report["accuracy_pct"] == (0 if wrong_line else 100)
    assert report["read_back"] == {"checked": 1, "matched": int(not wrong_line)}
    assert report["request_errors"] == report["grader_request_errors"] == 0
    assert report["paired"]["read_failures"] == int(wrong_line)
    assert report["by_anchor"]["name"]["passed"] == int(not wrong_line)
    assert report["by_language"]["en"]["total"] == report["by_group"]["body"]["total"] == 1
    latency = report["latency_ms"]
    assert latency["all"] == {"n": 2, "p50": 2, "p95": 90, "p99": 90, "max": 90}
    assert latency["first_http"]["p50"] == 90 and latency["repeat_mcp"]["p50"] == 2
    for side in ("http", "mcp"):
        protocol = report[side]
        assert protocol["attempts"] == protocol["both"] == protocol["identity_attempts"] == 1
        assert protocol["embedding"] == protocol["judge"] == {"yes": 1}
        assert protocol["route"] == {"hybrid": 1}
        assert protocol["reason"] == {"supported_passages": 1}
        assert protocol["requested"] == {"auto": 1}
        assert protocol["quality"]["first_complete"] == 1
        for population in ("results", "identification"):
            counts = protocol[population]
            assert counts["valid_title_and_content"] == counts["rows"] == counts["queries"] == 1
            assert all(s["coverage_pct"] == 100 for s in counts["scores"].values())


@pytest.mark.parametrize("suite", meter.semantic.SUITES)
@pytest.mark.parametrize("mode", meter.MODES)
def test_all_legacy_suites_use_identical_arguments_and_existing_grading(suite, mode):
    calls = []

    def handler(request):
        data = json.loads(request.content)
        rpc = request.url.path == "/mcp"
        calls.append(data["params"]["arguments"] if rpc else data)
        body = answer()
        body["retrieval"]["requested"] = mode
        return httpx.Response(200, json=packet(data["id"], body) if rpc else body)

    with client(handler) as api:
        report = meter.evaluate(api, suite, mode)
    safe(report)
    assert calls == [{"q": SECRET, "limit": 10, "retrieval": mode}] * 2
    assert report["suite"] == suite and report["retrieval"] == mode
    assert report["passed"] == report["parity"] == 1
    for side in ("http", "mcp"):
        assert report[side]["quality"]["first_complete"] == 1
        assert report[side]["by_expect"]["body_only"]["passed"] == 1


@pytest.mark.parametrize("suite", ["semantic", "v2"])
def test_unreported_flag_mismatch_still_fails_full_parity(suite):
    def handler(request):
        data = json.loads(request.content)
        body = answer()
        body[SECRET] = 1 if "id" in data else True
        return httpx.Response(200, json=packet(data["id"], body) if "id" in data else body)

    with client(handler) as api:
        report = meter.evaluate(api, suite)
    safe(report)
    assert report["http"]["quality"]["passed"] == report["mcp"]["quality"]["passed"] == 1
    assert report["passed"] == report["parity"] == report["request_errors"] == 0


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("timeout", "transport"),
        ("status", "http_status"),
        ("json", "invalid_rpc"),
        ("wrong_id", "invalid_rpc"),
        ("discordant", "invalid_rpc"),
        ("malformed", "invalid_payload"),
    ],
)
@pytest.mark.parametrize("suite", ["semantic", "v2"])
def test_bad_responses_counted_without_payloads(kind, error, suite):
    def handler(request):
        if request.url.path != "/mcp":
            return httpx.Response(200, json=answer())
        if kind == "timeout":
            raise httpx.ReadTimeout(SECRET)
        if kind == "status":
            return httpx.Response(503, text=SECRET)
        if kind == "json":
            return httpx.Response(200, text=SECRET)
        rpc = packet(1, {"results": SECRET, "outcome": "found"} if kind == "malformed" else answer())
        if kind == "wrong_id":
            rpc["id"] = True
        if kind == "discordant":
            rpc["result"]["content"][0]["text"] = json.dumps(SECRET)
        return httpx.Response(200, json=rpc)

    with client(handler) as api:
        report = meter.evaluate(api, suite)
    safe(report)
    assert report["latency_ms"]["all"]["n"] == 2
    assert report["parity"] == report["passed"] == 0
    assert report["http"]["failures"] == 0
    assert report["mcp"]["failure_types"] == {error: 1}
    assert report["request_errors"] == 1
    # Legacy captures can be invalid for scoring without raising during transport.
    assert report["grader_request_errors"] == int(suite == "v2" or kind != "malformed")


def test_untrusted_metadata_and_missing_scores_do_not_change_grade():
    def handler(request):
        data = json.loads(request.content)
        body = answer()
        body["retrieval"] = {
            "requested": SECRET,
            "route": "fallback",
            "reason": SECRET,
            "embedding": 1,
            "identity_candidates": True,
        }
        body["identification"] = [SECRET]
        del body["results"][0]["scores"]
        return httpx.Response(200, json=packet(data["id"], body) if "id" in data else body)

    with client(handler) as api:
        report = meter.evaluate(api)
    safe(report)
    assert report["passed"] == 1
    for side in ("http", "mcp"):
        observed = report[side]
        assert observed["fallback"] == observed["invalid_identification"] == 1
        assert observed["identity_attempts"] == 0
        assert observed["requested"] == observed["reason"] == {"other": 1}
        assert observed["embedding"] == {"invalid": 1}
        assert observed["judge"] == {"missing": 1}
        assert all(s["missing"] == 1 for s in observed["results"]["scores"].values())
        assert observed["identification"]["scores"]["jev"]["coverage_pct"] is None


def test_nonfinite_out_of_range_and_non_numeric_scores():
    channel = meter.Channel()
    rows = [
        {"title": True, "content": "1", "title_cosine": -1.01, "jev": None},
        {"title": -1, "content": 2, "title_cosine": 1.1, "jev": 10**400},
        {"title": float("nan"), "content": float("inf"), "title_cosine": 0, "jev": -float("inf")},
        {"title": 1, "content": 0, "title_cosine": -1, "jev": 0.5},
        SECRET,
    ]
    channel.observe({"outcome": "found", "results": [{"scores": row} for row in rows]})
    report = channel.report()
    safe(report)
    assert report["route"] == report["reason"] == report["requested"] == {"missing": 1}
    assert report["results"]["malformed_maps"] == report["results"]["valid_title_and_content"] == 1
    scores = report["results"]["scores"]
    assert (
        scores["title"]
        == scores["content"]
        == scores["jev"]
        == {"valid": 1, "invalid": 3, "missing": 1, "coverage_pct": 20}
    )
    assert scores["title_cosine"] == {"valid": 2, "invalid": 2, "missing": 1, "coverage_pct": 40}


def test_nearest_rank():
    assert meter._latency([n * 1_000_000 for n in range(100, 0, -1)]) == {
        "n": 100,
        "p50": 50,
        "p95": 95,
        "p99": 99,
        "max": 100,
    }


def test_configuration_errors_do_not_disclose_details(monkeypatch, capsys):
    def broken():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(meter, "service_client", broken)
    assert meter.main(["--live"]) == 2
    assert capsys.readouterr() == ('{"error":"measurement_failed"}\n', "")
    for options in (["--suite", SECRET], ["--suite", "semantic", "--read-back"]):
        with pytest.raises(SystemExit) as err:
            meter.main(["--live", *options])
        assert err.value.code == 2
        assert capsys.readouterr() == ("", '{"error":"invalid_options"}\n')
