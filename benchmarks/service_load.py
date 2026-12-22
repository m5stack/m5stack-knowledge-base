"""Open-loop pilot benchmark. No file downloads or parsing work.

The default auto workload can use configured models. Use --retrieval local
to require local-only search and facts, including during warmup. Route and
model participation counts describe server responses, not provider calls.

Set BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE. For a credential-free
HTTPS test use --lan-readonly instead of KB_TOKEN_FILE. Run
`python -m benchmarks.service_load --seconds 1800 --qps 50 --concurrency 8`.
Progress is JSON Lines on stderr. The final redacted JSON goes to stdout.
Use --profile products-v3 after the reviewed product and PDF refresh. The
same eight requests are checked against that edition's source and file bytes.
With products-v3 and local retrieval, --mixed-readers adds three paced readers
to the measurement only. Their results are reported separately.

Each request gets a fixed arrival deadline independent of previous responses.
Durations use the monotonic client clock. "service" measures the entire HTTP
exchange including transport. "end_to_end" starts at the planned arrival and
includes scheduling and queue delay. Response validation is outside both.
Each group's error and degradation rates are fractions of planned requests.
Wrong file versions count toward wrong files. All rates use the same window
including the final queue drain, except sent_qps which ends at the deadline.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import ssl
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import NamedTuple

import httpx

if __package__:
    from . import mixed_readers as mixed
    from .check_facts import assess
else:
    import mixed_readers as mixed
    from check_facts import assess

DATA = json.loads(Path(__file__).with_name("core-facts.json").read_text(encoding="utf-8"))
CELLS = {case["id"]: case for case in DATA["cases"]}
PRODUCTS = {
    "source_rev": "2df258bc9e08b7063ee52190fc33a96e592513c4",
    "collection": "products-docs",
    "sources": {
        "CoreS3": {
            "path": "static/zh_CN/core/CoreS3.md",
            "sha256": "93284eaeceeb1cc6b70cc4acc3e18a41fa31b88fc10a0969c3d9d2be2bdb2d8c",
        }
    },
}
PRODUCT_CELLS = {k: dict(CELLS[k], line=n) for k, n in (("f02", 74), ("f07", 80), ("f10", 87))}
MANUAL_SHA = "421011983c56034e1074d28e22826e8414d55f8dc5344cd67967942e3bc8b8d9"


def edition(profile):
    if profile == "pilot-v1":
        return DATA, CELLS
    if profile == "products-v3":
        return PRODUCTS, PRODUCT_CELLS
    raise ValueError("Unknown load profile")


def manual_source(row, profile):
    if profile == "pilot-v1":
        return (
            row["availability"] == "reference_only"
            and not row.get("links")
            and row["evidence_line"] == 319
        )
    source = row.get("source_citation", {})
    return (
        row["availability"] == "available"
        and row.get("sha256") == MANUAL_SHA
        and row.get("size_bytes") == 1586117
        and row.get("links", {}).get("original") == f"/api/v1/files/{row['asset_id']}/original"
        and row.get("media", {}).get("method") == "restricted"
        and row["media"]["pages"] == 64
        and bound(source)
        and source["collection"] == PRODUCTS["collection"]
        and source["sha256"] == PRODUCTS["sources"]["CoreS3"]["sha256"]
        and source["source_rev"] == PRODUCTS["source_rev"]
        and row["evidence_line"] == source["line_start"] == source["line_end"] == 312
    )


FILES = {
    "mainboard": {
        "filename": "Sch_M5_CoreS3_v1.0.pdf",
        "product": "CoreS3",
        "version": "v1.0",
        "collection": "schematics",
        "kind": "schematic_pdf",
        "sku": "K128",
        "sha256": "58a15454eccb11d2668e1a9a3ad85943b9a58b104c5f1ed137b790192ec27c04",
    },
    "base": {
        "filename": "SCH_DinBase_V1.1.pdf",
        "product": "Base DIN",
        "version": "v1.1",
        "collection": "schematics",
        "kind": "schematic_pdf",
        "sha256": "91298e0fbfb2b73b92f8d53a6f24dd68f543e40adba93f3be1b686b515515af2",
    },
    "mechanical": {
        "filename": "CoreS3.stl",
        "product": "CoreS3",
        "sku": "K128",
        "collection": "design-sources",
        "kind": "design_source",
        "sha256": "e113f76db8d829b8737cfcc79c1835fa98274a9fc828ef5df5173b1c9c58e585",
    },
}


class Case(NamedTuple):
    name: str
    protocol: str
    operation: str
    args: dict


CONTENT = ("search", "facts")
ROUTES = ("local", "hybrid", "fallback")


CASES = (
    Case("directory", "http", "files", {"collection": "schematics", "path": "K128", "limit": 100}),
    Case("weight", "mcp", "search", {"q": "CoreS3 机身有多沉", "limit": 1}),
    Case(
        "schematic",
        "http",
        "files/search",
        {
            "q": "找一下 K128 的原理图",
            "filters": {"sku": "K128", "kind": "schematic_pdf", "role": "mainboard"},
        },
    ),
    Case(
        "power_manual",
        "mcp",
        "find_files",
        {
            "q": "找 CoreS3 管供电的芯片手册",
            "collections": ["datasheets"],
            "evidence_collections": ["products-docs"],
        },
    ),
    Case(
        "passage",
        "http",
        "search",
        {"q": "CoreS3 BUS_OUT_EN", "collections": ["products-docs"], "limit": 5},
    ),
    Case("structure", "mcp", "find_files", {"q": "找一下 CoreS3 的结构文件"}),
    Case("flash", "http", "facts", {"q": "CoreS3 的 Flash 有多大", "limit": 1}),
    Case(
        "abstention",
        "mcp",
        "search",
        {"q": "CoreS3 一次充电能撑多久", "collections": ["products-docs"]},
    ),
)


def workload(retrieval):
    if retrieval == "auto":
        return CASES
    if retrieval != "local":
        raise ValueError("Expected auto or local retrieval")
    return tuple(
        case._replace(args={**case.args, "retrieval": "local"}) if case.operation in CONTENT else case
        for case in CASES
    )


def bound(item):
    return (
        item.get("asset_id")
        and item.get("doc_id")
        and type(item.get("revision")) is int
        and item["revision"] > 0
    )


def correct_file(row, role):
    return (
        bound(row)
        and row["role"] == role
        and all(row.get(k) == v for k, v in FILES[role].items())
        and row["availability"] == "available"
        and row["size_bytes"] > 0
        and row["links"]["original"] == f"/api/v1/files/{row['asset_id']}/original"
    )


def file_error(row, role):
    expected = FILES[role]
    if (
        row.get("product") == expected["product"]
        and row.get("role") == role
        and row.get("filename") == expected["filename"]
        and any(
            row.get(key) and row[key] != expected[key]
            for key in ("version", "sha256")
            if key in expected
        )
    ):
        return "wrong_file_version"
    return None if correct_file(row, role) else "wrong_file"


def validate(name, body, profile="pilot-v1"):
    """Return a fixed failure category, or None. Never save server-supplied text."""
    data, cells = edition(profile)
    if body.get("degraded"):
        return "degraded"
    rows = body["results"]
    if name == "directory":
        for role in ("mainboard", "base"):
            matches = [r for r in rows if r["filename"] == FILES[role]["filename"]]
            if not matches:
                return "missing_file"
            if len(matches) != 1:
                return "wrong_file"
            if failure := file_error(matches[0], role):
                return failure
        return None if body["collection"] == "schematics" and body["path"] == "K128" else "wrong_file"
    if name == "abstention":
        ok = (
            body["outcome"] == "insufficient_evidence"
            and rows == []
            and body["resolved_filters"].get("product") == "CoreS3"
            and body["index_status"].get("ready")
        )
        return None if ok else "wrong_abstention"
    if body["outcome"] != "found" or not rows:
        return (
            "missing_file" if name in {"schematic", "structure", "power_manual"} else "missing_evidence"
        )
    row = rows[0]
    if name in {"schematic", "structure"}:
        role = "mainboard" if name == "schematic" else "mechanical"
        return file_error(row, role) if len(rows) == 1 else "wrong_file"
    if name == "power_manual":
        if not (
            len(rows) == 1
            and bound(row)
            and row["subject"] == "AXP2101"
            and row["product"] == "CoreS3"
            and row["filename"] == "AXP2101_Datasheet_V1.0_en.pdf"
            and row["kind"] == "datasheet"
            and row["collection"] == "datasheets"
            and manual_source(row, profile)
        ):
            return "wrong_file"
        trace = [(s["step"], s["outcome"]) for s in body["trace"]]
        if trace != [("catalog", "not_found"), ("facts", "found"), ("component", "found")]:
            return "wrong_route"
        evidence = {"outcome": "found", "results": body["evidence"]}
        return "wrong_evidence" if assess(data, cells["f07"], evidence) else None
    if name == "passage":
        cite = row["citation"]
        ok = (
            row["type"] == "passage"
            and row["product"] == "CoreS3"
            and bound(cite)
            and cite["collection"] == data["collection"]
            and cite["source_rev"] == data["source_rev"]
            and cite["sha256"] == data["sources"]["CoreS3"]["sha256"]
            and cite["line_start"] <= (109 if profile == "pilot-v1" else 111) <= cite["line_end"]
            and "BUS_OUT_EN" in row["snippet"]
            and "USB_OTG_EN" in row["snippet"]
        )
        return None if ok else "wrong_evidence"
    cell = cells[{"flash": "f02", "weight": "f10"}[name]]
    return "wrong_evidence" if row["type"] != "fact" or assess(data, cell, body) else None


async def request(client, case, seq):
    if case.protocol == "mcp":
        return await client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": seq,
                "method": "tools/call",
                "params": {"name": case.operation, "arguments": case.args},
            },
        )
    url = "/api/v1/" + case.operation
    if case.operation == "files":
        return await client.get(url, params=case.args)
    return await client.post(url, json=case.args)


@dataclass(slots=True)
class Routing:
    route: str = "unknown"
    embedding: bool = False
    judge: bool = False
    confirmed_local: bool = False

    def observe(self, body):
        meta = body.get("retrieval")
        if not isinstance(meta, dict):
            return
        if meta.get("route") in ROUTES:
            self.route = meta["route"]
        self.embedding = meta.get("embedding") is True
        self.judge = meta.get("judge") is True
        self.confirmed_local = (
            meta.get("requested") == "local"
            and self.route == "local"
            and meta.get("embedding") is False
            and meta.get("judge") is False
        )


def check(case, seq, response, routing=None, profile="pilot-v1"):
    if response.status_code != 200:
        return f"http_{response.status_code}"
    try:
        body = response.json()
        if case.protocol == "mcp":
            if body["jsonrpc"] != "2.0" or body.get("id") != seq or "error" in body:
                return "rpc_error"
            result = body["result"]
            body = result["structuredContent"]
            if result.get("isError"):
                code = body.get("status")
                return f"tool_{code}" if type(code) is int and 400 <= code <= 599 else "tool_error"
        if routing is not None:
            routing.observe(body)
        return validate(case.name, body, profile)
    except (LookupError, TypeError, ValueError, AttributeError):
        return "response_schema"


class Sample(NamedTuple):
    name: str
    due: float
    enqueued: float
    sent: float
    received: float
    error: str | None
    app: float | None = None
    audit: float | None = None
    routing: Routing | None = None


def timing(response):
    """Optional aggregate server spans. Never copy response headers to the report."""
    match = re.fullmatch(
        r"app;dur=(\d{1,8}\.\d{3}), audit;dur=(\d{1,8}\.\d{3})",
        response.headers.get("server-timing", ""),
    )
    if match:
        return float(match[1]) / 1000, float(match[2]) / 1000
    return None, None


def percentiles(seconds):
    values = sorted(seconds)
    if not values:
        return None
    return {
        "p" + str(rank): round(values[math.ceil(len(values) * rank / 100) - 1] * 1000, 3)
        for rank in (50, 95, 99, 100)
    }


def retrieval_counts(samples):
    routes = Counter()
    embedding = judge = confirmed = 0
    for sample in samples:
        if info := sample.routing:
            routes[info.route] += 1
            embedding += info.embedding
            judge += info.judge
            confirmed += info.confirmed_local
    return {
        "requests": routes.total(),
        "routes": {key: routes[key] for key in (*ROUTES, "unknown")},
        "embedding": embedding,
        "judge": judge,
        "confirmed_local": confirmed,
    }


def latencies(samples, prefix=""):
    """Use identical clock boundaries for progress reports and the final summary."""
    return {
        prefix + "scheduler_ms": percentiles(s.enqueued - s.due for s in samples),
        prefix + "queue_ms": percentiles(s.sent - s.enqueued for s in samples),
        prefix + "dispatch_ms": percentiles(s.sent - s.due for s in samples),
        prefix + "service_ms": percentiles(s.received - s.sent for s in samples),
        prefix + "end_to_end_ms": percentiles(s.received - s.due for s in samples),
    }


def summary(samples, dropped, elapsed):
    errors = Counter(s.error for s in samples if s.error)
    if dropped:
        errors["client_overflow"] = dropped
    planned = len(samples) + dropped
    correct = planned - errors.total()
    return {
        "planned": planned,
        "completed": len(samples),
        "completed_qps": round(len(samples) / elapsed, 3),
        "correct": correct,
        "correct_qps": round(correct / elapsed, 3),
        "errors": errors.total(),
        "error_rate": round(errors.total() / planned, 8) if planned else None,
        "degraded": errors["degraded"],
        "degraded_rate": round(errors["degraded"] / planned, 8) if planned else None,
        "wrong_files": errors["wrong_file"] + errors["wrong_file_version"],
        "wrong_file_versions": errors["wrong_file_version"],
        "failures": dict(errors),
        "retrieval": retrieval_counts(samples),
        **latencies(samples),
        "server_timed": sum(s.app is not None for s in samples),
        "server_app_ms": percentiles(s.app for s in samples if s.app is not None),
        "server_audit_ms": percentiles(s.audit for s in samples if s.audit is not None),
    }


def progress(**values):
    print(json.dumps(values), file=sys.stderr, flush=True)


async def phase(
    client, seconds, qps, concurrency, name, retrieval="auto", profile="pilot-v1", *, start=None
):
    cases = workload(retrieval)
    count = math.ceil(seconds * qps)
    # Never slow the arrival clock or silently skip arrivals on overload.
    # Bound the pending queue at one second of demand or two worker batches.
    queue = asyncio.Queue(maxsize=max(math.ceil(qps), 2 * concurrency))
    samples = []
    dropped = Counter()
    inflight = peak = peak_queue = sent = 0
    if start is None:
        start = perf_counter()
    stop = start + seconds

    async def worker():
        nonlocal sent, inflight, peak
        while (job := await queue.get()) is not None:
            seq, due, enqueued = job
            case = cases[seq % len(cases)]
            routing = Routing() if case.operation in CONTENT else None
            sent += 1
            inflight += 1
            peak = max(peak, inflight)
            before = perf_counter()
            app = audit = None
            try:
                async with asyncio.timeout(10):
                    response = await request(client, case, seq)
                after = perf_counter()
                error = check(case, seq, response, routing, profile)
                if retrieval == "local" and routing and not routing.confirmed_local:
                    error = error or "local_retrieval_unconfirmed"
                app, audit = timing(response)
            except (httpx.TimeoutException, TimeoutError):
                after, error = perf_counter(), "timeout"
            except (httpx.HTTPError, OSError):
                after, error = perf_counter(), "transport"
            samples.append(Sample(case.name, due, enqueued, before, after, error, app, audit, routing))
            inflight -= 1

    marker = 60
    offset = 0
    previous_dropped = 0
    async with asyncio.TaskGroup() as group:
        for _ in range(concurrency):
            group.create_task(worker())
        for seq in range(count + 1):
            due = start + seq / qps if seq < count else stop
            await asyncio.sleep(max(0.0, due - perf_counter()))
            while marker <= seconds and perf_counter() - start >= marker:
                recent = samples[offset:]
                progress(
                    phase=name,
                    retrieval=retrieval,
                    interval_retrieval=retrieval_counts(recent),
                    seconds=marker,
                    scheduled=seq,
                    sent=sent,
                    completed=len(samples),
                    dropped=dropped.total(),
                    interval_dropped=dropped.total() - previous_dropped,
                    inflight=inflight,
                    queued=queue.qsize(),
                    interval_errors=sum(bool(s.error) for s in recent)
                    + dropped.total()
                    - previous_dropped,
                    interval_wrong_files=sum(
                        s.error in {"wrong_file", "wrong_file_version"} for s in recent
                    ),
                    **latencies(recent, "interval_"),
                    interval_app_ms=percentiles(s.app for s in recent if s.app is not None),
                    interval_audit_ms=percentiles(s.audit for s in recent if s.audit is not None),
                )
                offset = len(samples)
                previous_dropped = dropped.total()
                marker += 60
            if seq == count:
                break
            try:
                queue.put_nowait((seq, due, perf_counter()))
                peak_queue = max(peak_queue, queue.qsize())
            except asyncio.QueueFull:
                dropped[cases[seq % len(cases)].name] += 1
        for _ in range(concurrency):
            await queue.put(None)
    elapsed = perf_counter() - start

    def group_stats(cases):
        selected = {case.name for case in cases}
        return summary(
            [s for s in samples if s.name in selected], sum(dropped[c] for c in selected), elapsed
        )

    stats = summary(samples, dropped.total(), elapsed)
    return {
        "seconds": seconds,
        "elapsed_s": round(elapsed, 3),
        "planned": count,
        "sent": sent,
        "dropped": dropped.total(),
        "queue_capacity": queue.maxsize,
        "peak_queue": peak_queue,
        "peak_inflight": peak,
        "offered_qps": round(count / seconds, 3),
        "sent_qps": round(sum(s.sent < stop for s in samples) / seconds, 3),
        "completed_qps": stats["completed_qps"],
        "correct_qps": stats["correct_qps"],
        "total": stats,
        "fast": group_stats(c for c in cases if c.name != "power_manual"),
        "protocols": {p: group_stats(c for c in cases if c.protocol == p) for p in ("http", "mcp")},
        "scenarios": {case.name: group_stats([case]) for case in cases},
    }


async def evaluate(
    client,
    *,
    seconds=30,
    qps=50,
    concurrency=8,
    warmup=5,
    retrieval="auto",
    profile="pilot-v1",
    mixed_readers=False,
):
    report = {
        "profile": profile,
        "retrieval": retrieval,
        "target_qps": qps,
        "concurrency": concurrency,
        "source_rev": edition(profile)[0]["source_rev"],
        "warmup_seconds": warmup,
        "passed": False,
    }
    if retrieval == "local":
        report["local_verified"] = False
    if mixed_readers:
        if (profile, retrieval) != ("products-v3", "local"):
            raise ValueError("--mixed-readers requires --profile products-v3 --retrieval local")

        async def send(protocol, seq, args):
            return await request(client, Case("mixed", protocol, "search", args), seq)

        try:
            readers = await mixed.prepare(send, PRODUCTS["source_rev"])
        except mixed.Failure as exc:
            report["error"] = "mixed_preflight_failed"
            report["mixed_readers"] = {"passed": False, "preflight_error": str(exc)}
            return report
    if warmup:
        warm = await phase(client, warmup, qps, concurrency, "warmup", retrieval, profile)
        report["warmup"] = warm["total"]
        progress(
            phase="warmup_done",
            retrieval=retrieval,
            interval_retrieval=warm["total"]["retrieval"],
            errors=warm["total"]["errors"],
            completed=warm["total"]["completed"],
        )
        if warm["total"]["errors"] and not warm["total"]["correct"]:
            report["error"] = "warmup_failed"
            report["warmup_scenarios"] = warm["scenarios"]
            return report
    if mixed_readers:
        start = perf_counter()
        async with asyncio.TaskGroup() as group:
            extra = group.create_task(mixed.measure(send, readers, start, seconds, percentiles))
            # Record the main clock at its own queue drain, before joining the readers.
            result = await phase(
                client, seconds, qps, concurrency, "measurement", retrieval, profile, start=start
            )
        report["mixed_readers"] = extra.result()
    else:
        result = await phase(client, seconds, qps, concurrency, "measurement", retrieval, profile)
    report.update(result)
    report["covered"] = all(s["completed"] for s in result["scenarios"].values())
    fast = result["fast"]["end_to_end_ms"]
    report["fast_below_200ms"] = bool(fast and fast["p99"] < 200)
    report["passed"] = (
        report["covered"] and report["fast_below_200ms"] and result["total"]["errors"] == 0
    )
    if retrieval == "local":
        groups = [report[k]["retrieval"] for k in ("total", "warmup") if k in report]
        report["local_verified"] = groups[0]["requests"] > 0 and all(
            g["confirmed_local"] == g["requests"] for g in groups
        )
        report["passed"] = report["passed"] and report["local_verified"]
    if mixed_readers:
        report["local_verified"] = report["local_verified"] and all(
            reader["local_verified"] for reader in report["mixed_readers"]["groups"].values()
        )
        report["passed"] = report["passed"] and report["mixed_readers"]["passed"]
    return report


async def anonymous(request):
    for header in ("Authorization", "Proxy-Authorization", "Cookie"):
        request.headers.pop(header, None)


async def main(args):
    url = httpx.URL(os.environ["BASE_URL"])
    if url.userinfo or url.query or url.fragment or not url.host:
        raise ValueError
    options = vars(args).copy()
    guest = options.pop("lan_readonly", False)
    if url.scheme != "https" and not (
        not guest and url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError
    headers = {}
    if guest:
        if url.path != "/":
            raise ValueError
    else:
        token = Path(os.environ["KB_TOKEN_FILE"]).read_text().strip()
        if not token or not token.isascii() or not token.isprintable():
            raise ValueError
        headers["Authorization"] = "Bearer " + token
    tls = ssl.create_default_context(cafile=os.getenv("KB_CA_FILE") or None)
    capacity = args.concurrency + (len(mixed.RATES) if options.get("mixed_readers") else 0)
    limits = httpx.Limits(max_connections=capacity, max_keepalive_connections=capacity)
    async with httpx.AsyncClient(
        base_url=url,
        trust_env=False,
        follow_redirects=False,
        verify=tls,
        headers=headers,
        event_hooks={"request": [anonymous]} if guest else None,
        limits=limits,
        timeout=10,
    ) as client:
        if guest:
            from kb.client.fetch_original import Failure, checked, verify_profile

            try:
                verify_profile(checked(await client.get("/api/v1/me")).json())
            except Failure:
                raise ValueError("Expected a LAN reader") from None
        report = await evaluate(client, **options)
        report["identity"] = "lan-reader" if guest else "token"
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lan-readonly", action="store_true")
    parser.add_argument("--profile", choices=("pilot-v1", "products-v3"), default="pilot-v1")
    parser.add_argument("--retrieval", choices=("auto", "local"), default="auto")
    parser.add_argument(
        "--mixed-readers",
        action="store_true",
        help="Add three paced search readers (requires --profile products-v3 --retrieval local)",
    )
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--qps", type=float, default=50)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--warmup", type=float, default=5, help="warmup duration in seconds")
    options = parser.parse_args()
    if options.mixed_readers and (options.profile, options.retrieval) != ("products-v3", "local"):
        parser.error("--mixed-readers requires --profile products-v3 --retrieval local")
    if not all(
        math.isfinite(x) and x > 0 for x in (options.seconds, options.qps, options.concurrency)
    ) or not (math.isfinite(options.warmup) and options.warmup >= 0):
        parser.error("Use positive duration, rate and concurrency, and nonnegative warmup")
    try:
        result = asyncio.run(main(options))
    except (KeyError, ValueError, httpx.InvalidURL, httpx.HTTPError, OSError, ExceptionGroup):
        print(
            json.dumps(
                {"passed": False, "error": "Check configuration, fixture and service availability"}
            )
        )
        sys.exit(2)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["passed"] else 1)
