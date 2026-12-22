"""Offline mixed-load checks. All replies, bindings and timings are synthetic."""

import asyncio
import json
from argparse import Namespace
from collections import Counter
from itertools import pairwise
from types import SimpleNamespace

import httpx
import pytest

from benchmarks import mixed_readers as mixed
from benchmarks import service_load as load

PRIVATE = "private-fixture-value"
PROFILE = {"profile": "products-v3", "retrieval": "local", "mixed_readers": True}
LOCAL = {"requested": "local", "route": "local", "embedding": False, "judge": False}
METHODS = dict(mixed.UIFLOW)
PIN = {"doc_id": PRIVATE, "asset_id": PRIVATE + "-asset", "revision": 3}
READ = {"read": {**PIN, "line": 82, "limit": 1400}}


def answer(args):
    cite = {
        **PIN,
        "line_start": 82,
        "line_end": 83,
        "source_rev": load.PRODUCTS["source_rev"],
        "sha256": mixed.SHA256,
        "collection": "product-languages",
    }
    common = {"outcome": "found", "index_generation": 5}
    if "read" in args:
        assert args == READ
        read = {"citation": cite, "text": "| Flash | 16MB |\n" + PRIVATE}
        return {**common, "read": read, "results": []}
    q = args["q"]
    assert args == {"q": q, "retrieval": "local", "limit": 5}
    meta = dict(LOCAL)
    row = {"citation": cite, "snippet": PRIVATE}
    if q in METHODS:
        row["heading"] = "说明 · " + METHODS[q] + "()"
        cite["collection"] = "uiflow2-docs"
    elif q in mixed.INTERNAL:
        meta["reason"] = "internal_docs"
        cite["collection"] = "internal-docs"
    else:
        assert q == mixed.ENGLISH
    return {**common, "retrieval": meta, "results": [row]}


def response(body, seq=None):
    if seq is None:
        return httpx.Response(200, json=body)
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    result = {
        "content": [{"type": "text", "text": text}],
        "isError": False,
        "structuredContent": body,
    }
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": seq, "result": result})


def unpack(req):
    body = json.loads(req.content)
    if req.url.path == "/mcp":
        assert body["method"] == "tools/call" and body["params"]["name"] == "search"
        return body["params"]["arguments"], body["id"]
    assert req.url.path == "/api/v1/search"
    return body, None


def evaluate(handle, **kwargs):
    async def run():
        async with httpx.AsyncClient(
            base_url="https://kb.invalid", transport=httpx.MockTransport(handle)
        ) as client:
            return await load.evaluate(client, **PROFILE, **kwargs)

    return asyncio.run(run())


def assert_private(report, captured):
    output = json.dumps(report, ensure_ascii=False) + captured.out + captured.err
    for raw in (PRIVATE, "kb.invalid", mixed.ENGLISH, mixed.SHA256, *mixed.INTERNAL, *METHODS):
        assert raw not in output


def test_mixed_load_has_separate_clock_counts_protocols_and_preflight(monkeypatch, capsys):
    # Keep the real primary scorer and use one case to distinguish the two clocks.
    primary = next(case for case in load.CASES if case.name == "abstention")
    monkeypatch.setattr(load, "CASES", (primary,))
    seen = []
    done = asyncio.Event()
    phase = load.phase
    measure = mixed.measure

    async def main_phase(*args, **kwargs):
        report = await phase(*args, **kwargs)
        if args[4] == "measurement":
            done.set()
        return report

    async def extra(*args):
        report = await measure(*args)
        await asyncio.wait_for(done.wait(), 2)
        return report

    monkeypatch.setattr(load, "phase", main_phase)
    monkeypatch.setattr(mixed, "measure", extra)

    def handle(req):
        args, seq = unpack(req)
        q = args.get("q")
        protocol = "http" if seq is None else "mcp"
        if q == primary.args["q"]:
            seen.append(("primary", q, protocol))
            return response(
                {
                    "outcome": "insufficient_evidence",
                    "results": [],
                    "resolved_filters": {"product": "CoreS3"},
                    "index_status": {"ready": 1},
                    "retrieval": LOCAL,
                },
                seq,
            )
        group = "uiflow" if q in METHODS else "internal" if q in mixed.INTERNAL else "read"
        seen.append((group, q, protocol))
        return response(answer(args), seq)

    report = evaluate(handle, seconds=1.6, qps=10, concurrency=2, warmup=0.1)
    assert report["passed"] and report["local_verified"]
    assert report["total"]["completed"] == report["planned"] == report["sent"] == 16
    assert report["warmup"]["completed"] == 1
    assert report["total"]["retrieval"]["requests"] == 16
    assert report["dropped"] == 0 and report["mixed_readers"]["passed"]
    assert len([q for label, q, _ in seen if label == "primary"]) == 17
    assert [(q, p) for _, q, p in seen[:28]] == [
        (q, p) for q in (*METHODS, *mixed.INTERNAL, mixed.ENGLISH, None) for p in ("http", "mcp")
    ]
    assert seen[28][0] == "primary"
    counts = report["mixed_readers"]["groups"]
    assert set(counts) == {"uiflow", "internal", "read"}
    for name, rate in (("uiflow", 12), ("internal", 10), ("read", 18)):
        stats = counts[name]
        actual = [(q, p) for label, q, p in seen[29:] if label == name]
        assert len(actual) == stats["sent"] <= stats["target"]
        assert stats["target_qps"] == rate and stats["errors"] == 0
        assert stats["completed_in_window"] >= stats["minimum"]
        assert set(stats["service_ms"]) >= {"p50", "p95", "p99"}
        assert [p for q, p in actual] == [("http", "mcp")[i % 2] for i in range(len(actual))]
        assert set(actual) == {(q, p) for q in {q for q, _ in actual} for p in ("http", "mcp")}
        assert stats["protocols"] == Counter(p for _, p in actual)
    assert_private(report, capsys.readouterr())


@pytest.mark.parametrize("model", [False, True])
def test_too_few_auxiliary_samples_cannot_pass_or_pollute_primary_counts(monkeypatch, model):
    primary = next(case for case in load.CASES if case.name == "passage")
    monkeypatch.setattr(load, "CASES", (primary,))
    monkeypatch.setattr(load, "validate", lambda *args: None)
    preflight = True

    def handle(req):
        nonlocal preflight
        args, seq = unpack(req)
        if args.get("q") == primary.args["q"]:
            return response({"retrieval": LOCAL})
        body = answer(args)
        if model and not preflight and args.get("q") in METHODS:
            body["retrieval"]["embedding"] = True
        if args == READ and seq is not None:
            preflight = False
        return response(body, seq)

    report = evaluate(handle, seconds=0.15, qps=10, concurrency=1, warmup=0)
    assert report["covered"] and report["fast_below_200ms"]
    assert report["total"]["correct"] == report["planned"] == 2
    assert report["total"]["errors"] == 0 and report["total"]["retrieval"]["embedding"] == 0
    assert not report["passed"] and not report["mixed_readers"]["passed"]
    group = report["mixed_readers"]["groups"]["uiflow"]
    assert 0 < group["completed_in_window"] < group["minimum"]
    assert group["errors"] == (group["sent"] if model else 0)
    assert report["local_verified"] is group["local_verified"] is not model


@pytest.mark.parametrize(
    "target,mutate,error",
    [
        (
            next(iter(METHODS)),
            lambda b: b["retrieval"].update(judge=True),
            "local_retrieval_unconfirmed",
        ),
        (next(iter(METHODS)), lambda b: b.update(outcome=PRIVATE), "missing_evidence"),
        (next(iter(METHODS)), lambda b: b["results"][0].update(heading="I2C.scanning"), "wrong_method"),
        (mixed.INTERNAL[0], lambda b: b["retrieval"].update(reason=PRIVATE), "wrong_route"),
        (
            mixed.INTERNAL[0],
            lambda b: b["results"][0]["citation"].update(revision=True),
            "invalid_citation",
        ),
        (
            mixed.INTERNAL[0],
            lambda b: b["results"][0]["citation"].update(collection=PRIVATE),
            "invalid_citation",
        ),
        (mixed.ENGLISH, lambda b: b["results"][0]["citation"].update(line_start=81), "wrong_source"),
        (
            mixed.ENGLISH,
            lambda b: b["results"][0]["citation"].update(source_rev="f" * 40),
            "wrong_source",
        ),
        (mixed.ENGLISH, lambda b: b["results"][0]["citation"].update(sha256="a" * 64), "wrong_source"),
        (None, lambda b: b.update(retrieval=LOCAL), "local_retrieval_unconfirmed"),
        (None, lambda b: b["read"]["citation"].update(asset_id=PRIVATE), "wrong_read"),
        (None, lambda b: b["read"].update(text="| RAM | 16MB |\n| Flash | 16MB |"), "wrong_read"),
        (None, lambda b: b["read"].update(text="| Flash | 16MB extra |"), "wrong_read"),
    ],
)
def test_preflight_proves_each_binding_before_warmup(target, mutate, error, capsys):
    def handle(req):
        args, seq = unpack(req)
        body = answer(args)
        if args.get("q") == target:
            mutate(body)
        return response(body, seq)

    report = evaluate(handle)
    assert report["error"] == "mixed_preflight_failed"
    assert report["mixed_readers"]["preflight_error"] == error
    assert not report["passed"] and "warmup" not in report and "total" not in report
    assert_private(report, capsys.readouterr())


@pytest.mark.parametrize(
    "error",
    [
        "http_403",
        "transport",
        "timeout",
        "response_schema",
        "tool_error",
        "rpc_error",
        "text_mismatch",
        "protocol_mismatch",
    ],
)
def test_auth_transport_and_mcp_failures_are_redacted(error, capsys):
    def handle(req):
        args, seq = unpack(req)
        if seq is None:
            return response(answer(args))
        if error == "http_403":
            return httpx.Response(403, text=PRIVATE)
        if error == "timeout":
            raise httpx.ReadTimeout(PRIVATE)
        if error == "transport":
            raise httpx.ConnectError(PRIVATE)
        if error == "response_schema":
            return httpx.Response(200, text=PRIVATE)
        body = answer(args)
        if error == "protocol_mismatch":
            body["index_generation"] += 1
        reply = response(body, seq).json()
        if error == "rpc_error":
            reply["id"] = PRIVATE
        if error == "tool_error":
            reply["result"]["isError"] = True
        if error == "text_mismatch":
            reply["result"]["content"][0]["text"] = PRIVATE
        return httpx.Response(200, json=reply)

    report = evaluate(handle)
    assert report["mixed_readers"]["preflight_error"] == error
    assert not report["passed"] and "warmup" not in report
    assert_private(report, capsys.readouterr())


@pytest.mark.parametrize("fault", ["drift", "model", "slow", "tail"])
def test_paced_reader_never_catches_up_or_accepts_thin_or_changed_traffic(monkeypatch, fault):
    now = 10.0
    sent = []

    async def sleep(delay):
        nonlocal now
        now += delay

    async def send(protocol, seq, args):
        nonlocal now
        body = answer(args)
        if seq != -1:
            sent.append(now)
            if fault == "drift":
                body["results"][0]["snippet"] += "!"
            if fault == "model":
                body["retrieval"]["embedding"] = True
            now += {"drift": 0.01, "model": 0.01, "slow": 0.24 if len(sent) <= 3 else 0.01, "tail": 3}[
                fault
            ]
        return response(body, seq if protocol == "mcp" else None)

    async def run():
        groups = await mixed.prepare(send, load.PRODUCTS["source_rev"])
        return await mixed._reader(send, "internal", groups["internal"], now, 2, load.percentiles)

    monkeypatch.setattr(mixed, "perf_counter", lambda: now)
    monkeypatch.setattr(mixed, "asyncio", SimpleNamespace(sleep=sleep, timeout=asyncio.timeout))
    report = asyncio.run(run())
    assert not report["passed"]
    assert all(b - a >= 0.1 - 1e-10 for a, b in pairwise(sent))
    if fault in ("drift", "model"):
        code = "response_changed" if fault == "drift" else "local_retrieval_unconfirmed"
        assert report["failures"] == {code: report["sent"]}
        assert report["completed_in_window"] >= report["minimum"]
    else:
        assert report["errors"] == 0 and report["completed_in_window"] < report["minimum"]
        if fault == "tail":
            assert report["sent"] == 1 and report["completed_in_window"] == 0


@pytest.mark.parametrize("profile,retrieval", [("pilot-v1", "local"), ("products-v3", "auto")])
def test_invalid_workloads_make_no_requests(profile, retrieval):
    with pytest.raises(ValueError, match="mixed-readers"):
        asyncio.run(load.evaluate(None, mixed_readers=True, profile=profile, retrieval=retrieval))


@pytest.mark.parametrize("mixed_readers,capacity", [(False, 8), (True, 11)])
def test_connection_pool_extends_only_in_mixed_mode(monkeypatch, mixed_readers, capacity):
    def handle(req):
        assert req.url.path == "/api/v1/me"
        return httpx.Response(
            200,
            json={
                "id": "lan-reader",
                "name": "公司内网",
                "scopes": ["files.read", "search", "text.read"],
                "guest": True,
            },
        )

    original = httpx.AsyncClient

    def create(**options):
        limits = options["limits"]
        assert limits.max_connections == limits.max_keepalive_connections == capacity
        return original(transport=httpx.MockTransport(handle), **options)

    async def measure(client, **options):
        assert options["mixed_readers"] == mixed_readers
        return {"passed": True}

    monkeypatch.setenv("BASE_URL", "https://kb.invalid")
    monkeypatch.delenv("KB_CA_FILE", raising=False)
    monkeypatch.setattr(httpx, "AsyncClient", create)
    monkeypatch.setattr(load, "evaluate", measure)
    args = Namespace(lan_readonly=True, concurrency=8, mixed_readers=mixed_readers)
    assert asyncio.run(load.main(args))["passed"]


def test_reader_timing_tracks_the_slow_tail_without_changing_the_clock(monkeypatch):
    now = 10.0
    total = 0

    async def sleep(delay):
        nonlocal now
        now += delay

    async def send(protocol, seq, args):
        nonlocal now, total
        result = response(answer(args), seq if protocol == "mcp" else None)
        if seq == -1:
            return result
        total += 1
        if total == 1:
            result.headers["server-timing"] = "app;dur=8.125, audit;dur=172.000"
            now += 0.19
        elif total == 2:
            result.headers["server-timing"] = "app;dur=2.010, audit;dur=1.001, opaque"
            now += 0.01
        else:
            now += 0.01
        return result

    async def run():
        groups = await mixed.prepare(send, load.PRODUCTS["source_rev"])
        return await mixed._reader(send, "internal", groups["internal"], now, 2, load.percentiles)

    monkeypatch.setattr(mixed, "perf_counter", lambda: now)
    monkeypatch.setattr(mixed, "asyncio", SimpleNamespace(sleep=sleep, timeout=asyncio.timeout))
    stats = asyncio.run(run())
    assert stats["sent"] == stats["target"] == 20
    assert stats["completed_in_window"] >= stats["minimum"] and stats["passed"]
    assert stats["start_lag_ms"]["p100"] == 90
    assert stats["server_timed"] == stats["service_over_period"] == stats["audit_over_period"] == 1
    assert stats["server_audit_ms"]["p99"] == 172
    assert stats["server_app_ms"]["p50"] == 8.125
    assert stats["service_overrun_mean_ms"] == 4.5
    assert "opaque" not in json.dumps(stats)
