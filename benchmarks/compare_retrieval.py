"""Compare strategies against 295 frozen product questions and 28 strict pairs.

For each strategy the caller supplies an already scoped products-only API client
and a separate private SQLite checkpoint. Switch the *server* strategy between
runs, never add model instructions, answers or product hints to a query.
Example (the environment must match the independently configured server):

    KB_RETRIEVAL_STRATEGY=local python -m benchmarks.compare_retrieval \
        --live --bundle /private/products --state /private/local.sqlite --run-id build-a

Use --retry to revisit only transport, parity and degraded responses. Keep
first-pass scores separate from the latest pass. No key, text, source path,
question identifier or result payload is recorded. Treat checkpoints as private.
Timing covers the search requests, excluding evidence reads and grading.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from kb.client import fetch_original as api

from . import check_pairs as pairs
from . import check_semantic as semantic
from . import check_v2_blind as v2
from . import measure_retrieval as meter

STRATEGIES = ("local", "vector", "hybrid", "hybrid_jev", "legacy", "lexical_jev")
FROZEN = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
SUITES = (*meter.SUITES, "pairs")
ERRORS = (*v2.ERRORS, api.Failure)


@dataclass(frozen=True)
class Question:
    suite: str
    number: int
    case: dict | pairs.Case
    data: dict

    @property
    def positive(self):
        if self.suite == "pairs":
            return self.case.kind != "partial"
        return self.case["expect"] in semantic.POSITIVE

    @property
    def multiline(self):
        if self.suite == "pairs":
            return self.positive
        return self.positive and len(self.case["evidence"]) > 1


def questions(bundle):
    rev, paired = pairs.corpus(Path(bundle))
    if rev != FROZEN:
        raise ValueError("Wrong snapshot")
    items = []
    for suite in meter.SUITES:
        data = v2.load() if suite == "v2" else semantic.load_fixture(suite)
        if data["source_rev"] != rev:
            raise ValueError("Inconsistent snapshots")
        for case in data["cases"]:
            items.append(Question(suite, len(items) + 1, case, data))
    if len(items) != 295 or len(paired) != 28:
        raise ValueError("Unexpected panel size")
    for case in paired:
        items.append(Question("pairs", len(items) + 1, case, {"source_rev": rev}))
    return items


class Probe:
    """Time search once per channel and validate the untouched MCP envelopes."""

    def __init__(self, http, mode):
        self.http = http
        self.mode = mode
        self.metrics = {}

    def get(self, *args, **kwargs):
        return self._request("GET", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self._request("POST", *args, **kwargs)

    def _request(self, method, path, **kwargs):
        rpc = path == "/mcp"
        packet = kwargs.get("json")
        search = path == "/api/v1/search" or (rpc and packet["params"]["name"] == "search")
        start = time.perf_counter_ns()
        try:
            response = getattr(self.http, method.lower())(path, **kwargs)
        finally:
            if search:
                self.metrics["ns"] = time.perf_counter_ns() - start
        if response.status_code in (401, 403, 429):
            # Stop the run without changing credentials or replaying provider calls.
            raise RuntimeError("Access or rate limit")
        # Starlette TestClient may use httpx2, which raises a distinct
        # HTTPStatusError. Normalize unsuccessful replies before grading.
        if not response.is_success:
            raise api.Failure("http_error", response.status_code)
        if rpc or search:
            body = meter._unpack(response.json(), packet["id"]) if rpc else response.json()
            if search:
                meta = body["retrieval"]
                route = meta["route"]
                embed, judge = meta["embedding"], meta["judge"]
                if (
                    not semantic._valid(body)
                    or meta["requested"] != self.mode
                    or route not in meter.ROUTES
                    or type(embed) is not bool
                    or type(judge) is not bool
                    or (self.mode == "local" and (route != "local" or embed or judge))
                ):
                    raise ValueError("Invalid retrieval metadata")
                self.metrics.update(
                    route=route,
                    reason=meter._enum(meta, "reason", meter.REASONS),
                    embedding=int(embed),
                    judge=int(judge),
                    both=int(embed and judge),
                    degraded=int(bool(body.get("degraded"))),
                )
        return response


def _score(q, response):
    if q.suite == "v2":
        counts, selected = v2.assess(q.data, q.case, response)
        return {k: int(counts[k]) for k in meter.QUALITY if k in counts}, selected
    result = semantic._assess(q.data, q.case, response)
    return {
        "passed": int(result["passed"]),
        "top10_complete": int(result.get("top10_complete", False)),
        "first_complete": int(result.get("first_complete", False)),
        "wrong_model_top10": int(bool(result["wrong_model_ranks"])),
        "wrong_model_first": int(1 in result["wrong_model_ranks"]),
        "negative_found": int(not q.positive and response["outcome"] == "found"),
    }, []


def _one(http, q, mode):
    probes = {}
    scores = []
    traces = []
    reads = Counter()
    for channel in ("http", "mcp"):
        probe = Probe(http, mode)
        probes[channel] = probe.metrics
        try:
            if q.suite == "pairs":
                trace, scores_for_side = pairs.probe(
                    probe, q.case, q.data["source_rev"], "search", mode, channel == "mcp"
                )
                scores_for_side["negative_found"] = scores_for_side["partial_claimed_found"]
                traces.append(trace)
            else:
                body = semantic._request(probe, channel, q.number, q.case["q"], mode)
                scores_for_side, selected = _score(q, body)
                traces.append(body)
            scores.append(scores_for_side)
        except ERRORS:
            probe.metrics["error"] = 1

    same = len(scores) == 2 and semantic._same(*traces)
    if same and q.suite == "v2":
        for evidence, row in selected:
            reads["checked"] += 1
            try:
                v2._read(probe, 1000 + reads["checked"], q.data, evidence, row)
                reads["matched"] += 1
            except ERRORS:
                reads["read_errors"] += 1
    error = int(len(scores) < 2 or reads["read_errors"] > 0)
    degraded = int(any(m.get("degraded") or m.get("route") == "fallback" for m in probes.values()))
    exact = same and not error and not degraded
    values = dict(
        parity=int(same),
        errors=error,
        degraded=degraded,
        retryable=int(not exact),
        **reads,
    )
    for name in (
        "passed",
        "first_complete",
        "top10_complete",
        "display_passed",
        "verified_lines",
        "display_verified_lines",
    ):
        if any(name in s for s in scores):
            values[name] = int(min(s.get(name, 0) for s in scores)) if exact else 0
    for name in ("negative_found", "wrong_model_top10", "wrong_model_first"):
        values[name] = int(any(s.get(name) for s in scores))
    return {"quality": values, **probes}


def _summary(items):
    quality = Counter(passed=0, parity=0, errors=0, degraded=0, retryable=0)
    for q, row in items:
        values = row["quality"]
        quality.update(values)
        for key, include in (
            ("positive", q.positive),
            ("negative", not q.positive),
            ("multiline", q.multiline),
        ):
            if include:
                quality[key] += 1
                quality[key + "_passed"] += values.get("passed", 0)
    out = dict(total=len(items), accuracy_pct=meter._percent(quality["passed"], len(items)), **quality)
    for channel in ("http", "mcp"):
        counts, reasons, durations = Counter(local=0, hybrid=0, fallback=0), Counter(), []
        for _, row in items:
            m = row[channel]
            if "ns" in m:
                durations.append(m["ns"])
            if "route" in m:
                counts[m["route"]] += 1
                reasons[m["reason"]] += 1
            for k in ("embedding", "judge", "both", "degraded", "error"):
                counts[k] += m.get(k, 0)
        out[channel] = dict(counts, reason=reasons, latency_ms=meter._latency(durations))
    return out


def _report(rows):
    return {
        "products": _summary([(q, r) for q, r in rows if q.suite != "pairs"]),
        "suites": {s: _summary([(q, r) for q, r in rows if q.suite == s]) for s in SUITES},
        "pair_kinds": {
            k: _summary([(q, r) for q, r in rows if q.suite == "pairs" and q.case.kind == k])
            for k in ("complete", "conditions", "partial")
        },
    }


def _checkpoint(path, strategy, run_id):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError("Checkpoint must be a private regular file")
    finally:
        os.close(fd)
    identity = hashlib.sha256()
    for file in (__file__, semantic.__file__, v2.__file__, pairs.__file__, meter.__file__):
        identity.update(Path(file).read_bytes())
    identity.update(json.dumps([strategy, run_id, FROZEN]).encode())
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("CREATE TABLE IF NOT EXISTS panel (id INTEGER PRIMARY KEY, fingerprint TEXT)")
        db.execute("INSERT OR IGNORE INTO panel VALUES(1,?)", (identity.hexdigest(),))
        if db.execute("SELECT fingerprint FROM panel WHERE id=1").fetchone()[0] != identity.hexdigest():
            raise ValueError("Mismatched checkpoint")
        db.execute("CREATE TABLE IF NOT EXISTS attempts (number INTEGER, metrics TEXT)")
        db.commit()
    except Exception:
        db.close()
        raise
    return db


def run(client, bundle, state, strategy, jobs=3, *, retry=False, run_id=""):
    """One strategy per checkpoint. Never switch runtime settings during a run."""
    if strategy not in STRATEGIES or not 1 <= jobs <= 8:
        raise ValueError("Unexpected strategy or concurrency")
    mode = "local" if strategy == "local" else "auto"
    panel = questions(bundle)
    started = time.monotonic()
    first, latest = {}, {}
    with closing(_checkpoint(Path(state), strategy, run_id)) as db:
        for number, raw in db.execute("SELECT number,metrics FROM attempts ORDER BY rowid"):
            latest[number] = json.loads(raw)
            first.setdefault(number, latest[number])
        todo = [
            q
            for q in panel
            if q.number not in latest or (retry and latest[q.number]["quality"]["retryable"])
        ]
        pool = ThreadPoolExecutor(max_workers=jobs)
        try:
            work = {pool.submit(_one, client, q, mode): q.number for q in todo}
            for future in as_completed(work):
                number, metrics = work[future], future.result()
                db.execute("INSERT INTO attempts VALUES (?,?)", (number, json.dumps(metrics)))
                db.commit()
                latest[number] = metrics
                first.setdefault(number, metrics)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        attempts = db.execute("SELECT count(*) FROM attempts").fetchone()[0]
    return {
        "strategy": strategy,
        "retrieval": mode,
        "source_rev": FROZEN,
        "jobs": jobs,
        "attempts": attempts,
        "executed": len(todo),
        "elapsed_s": round(time.monotonic() - started, 3),
        **_report([(q, latest[q.number]) for q in panel]),
        "first_pass": _report([(q, first[q.number]) for q in panel]) if attempts > len(panel) else None,
    }


def main(argv=None):
    parser = meter.Options(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--lan-readonly", action="store_true")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args(argv)
    try:
        with api.client(lan_readonly=args.lan_readonly) as client:
            if args.lan_readonly:
                api.verify_reader(client)
            result = run(
                client,
                args.bundle,
                args.state,
                os.environ["KB_RETRIEVAL_STRATEGY"],
                args.jobs,
                retry=args.retry,
                run_id=args.run_id,
            )
        print(json.dumps(result, allow_nan=False))
    except Exception:  # noqa: BLE001 - prevent provider or deployment details reaching stdout
        print('{"error":"comparison_failed"}')
        return 2
    return int(result["products"]["passed"] != 295 or result["suites"]["pairs"]["passed"] != 28)


if __name__ == "__main__":
    raise SystemExit(main())
