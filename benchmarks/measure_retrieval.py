"""Produce aggregate-only retrieval measurements with the existing frozen graders.

    python -m benchmarks.measure_retrieval --live --suite v2 --retrieval auto --read-back
    python -m benchmarks.measure_retrieval --live --suite transfer-a --retrieval local

Set BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE. Use a search grant limited
to products-docs. The v2 read-back option also needs text.read there.

Each grader already sends HTTP first and immediately repeats via MCP. This tool
adds no probes or retries. Latencies use the nearest rank over all search attempts
including errors, excluding reference reads and local grading. The two positions
also differ in transport. No assumptions about cache hits or provider calls are
made. Model flags reflect returned metadata. Score coverage uses all returned
rows in the indicated population, including rows without an optional score.
Exit 0/1 follows the grader. Exit 2 indicates invalid setup or execution failure.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import time
from collections import Counter

import httpx

from kb.client.fetch_original import client as service_client

from . import check_semantic as semantic
from . import check_v2_blind as v2

SUITES = ("v2", *semantic.SUITES)
MODES = ("auto", "local", "semantic")
ROUTES = ("local", "hybrid", "fallback")
# Never accept an arbitrary "safe-looking" server string as a public counter key.
REASONS = frozenset(
    [
        "requested",
        "files",
        "internal_docs",
        "docs_center",
        "product_protocol",
        "pdf_pages",
        "disabled",
        "scope",
        "clarification",
        "multiple_products",
        "input_policy",
        "structured",
        "identifier",
        "keyword",
        "incomplete_comparison",
        "local_passages",
        "insufficient_support",
        "supported_passages",
        "unconfirmed_product",
        "no_candidates",
        "titles_only",
        "budget",
        "busy",
        "catalog_changed",
        "cooldown",
        "credential",
        "input_limit",
        "invalid_response",
        "invalid_title",
        "meter",
        "provider",
        "timeout",
        "warming",
        "cache",
    ]
)
SCORES = ("title", "content", "title_cosine", "jev")
QUALITY = [
    "total",
    "passed",
    "positive",
    "positive_total",
    "negative",
    "missing",
    "variant",
    "first_hit",
    "single_result_complete",
    "first_complete",
    "top10_complete",
    "structured_first",
    "structured_top10",
    "first_requires_review",
    "first_with_review",
    "correct_abstentions",
    "correct_clarifications",
    "correct_negative",
    "negative_found",
    "wrong_model_first",
    "wrong_model_top10",
    "packaging_swap_first",
    "degraded",
    "read_failures",
]
DIMENSIONS = {
    "by_expect": (*semantic.POSITIVE, "insufficient_evidence", "clarify"),
    "by_group": (
        "single",
        "conditions",
        "two_rows",
        "packaging",
        "body",
        "missing",
        "variant",
        "description",
    ),
    "by_language": ("zh", "mixed", "en"),
    "by_anchor": ("name", "alias", "sku", "uncertain", "description"),
}


def _percent(n, total):
    return round(100 * n / total, 2) if total else None


def _latency(samples):
    ordered = sorted(samples)
    n = len(ordered)

    def rank(p):
        return round(ordered[math.ceil(p * n / 100) - 1] / 1_000_000, 3) if n else None

    return {"n": n, "p50": rank(50), "p95": rank(95), "p99": rank(99), "max": rank(100)}


class Scores:
    def __init__(self):
        self.queries = self.rows = self.paired = self.malformed = 0
        self.valid = Counter()
        self.invalid = Counter()

    def add(self, rows):
        self.queries += bool(rows)
        self.rows += len(rows)
        for row in rows:
            scores = row.get("scores", {}) if isinstance(row, dict) else None
            if not isinstance(scores, dict):
                self.malformed += 1
                continue
            valid = set()
            for key in SCORES:
                if key not in scores:
                    continue
                value = scores[key]
                low = -1 if key == "title_cosine" else 0
                # The bounds also exclude NaN and infinities, without converting large integers.
                if type(value) in (float, int) and low <= value <= 1:
                    self.valid[key] += 1
                    valid.add(key)
                else:
                    self.invalid[key] += 1
            self.paired += {"title", "content"} <= valid

    def report(self):
        return {
            "queries": self.queries,
            "rows": self.rows,
            "malformed_maps": self.malformed,
            "valid_title_and_content": self.paired,
            "scores": {
                key: {
                    "valid": self.valid[key],
                    "invalid": self.invalid[key],
                    "missing": self.rows - self.valid[key] - self.invalid[key],
                    "coverage_pct": _percent(self.valid[key], self.rows),
                }
                for key in SCORES
            },
        }


def _enum(meta, key, choices):
    if key not in meta:
        return "missing"
    value = meta[key]
    return value if isinstance(value, str) and value in choices else "other"


class Channel:
    def __init__(self):
        self.time = []
        self.errors = Counter()
        self.route = Counter()
        self.reason = Counter()
        self.requested = Counter()
        self.models = {"embedding": Counter(), "judge": Counter()}
        self.both = self.bad_identification = self.identity_attempts = 0
        self.results = Scores()
        self.identification = Scores()

    def observe(self, body):
        if not semantic._valid(body):
            self.errors["invalid_payload"] += 1
            return
        meta = body.get("retrieval")
        meta = meta if isinstance(meta, dict) else {}
        self.requested[_enum(meta, "requested", MODES)] += 1
        self.route[_enum(meta, "route", ROUTES)] += 1
        self.reason[_enum(meta, "reason", REASONS)] += 1
        for key, counter in self.models.items():
            flag = meta.get(key)
            if type(flag) is bool:
                counter["yes" if flag else "no"] += 1
            else:
                counter["missing" if key not in meta else "invalid"] += 1
        self.both += meta.get("embedding") is True and meta.get("judge") is True
        self.identity_attempts += (
            type(meta.get("identity_candidates")) is int and meta["identity_candidates"] > 0
        )
        self.results.add(body["results"])
        identity = body.get("identification", [])
        if not isinstance(identity, list) or any(not isinstance(r, dict) for r in identity):
            self.bad_identification += 1
        else:
            self.identification.add(identity)

    def report(self):
        return {
            "attempts": len(self.time),
            "failures": self.errors.total(),
            "failure_types": self.errors,
            "requested": self.requested,
            "route": self.route,
            "reason": self.reason,
            **self.models,
            "both": self.both,
            "fallback": self.route["fallback"],
            "results": self.results.report(),
            "identification": self.identification.report(),
            "invalid_identification": self.bad_identification,
            "identity_attempts": self.identity_attempts,
        }


def _unpack(packet, number):
    # Verify the envelope before counting a model event. The grader receives
    # the untouched HTTP response and makes its own parity and evidence checks.
    r = packet["result"]
    body = r["structuredContent"]
    if (
        packet["jsonrpc"] != "2.0"
        or "error" in packet
        or type(packet["id"]) is not int
        or packet["id"] != number
        or r["isError"] is not False
        or not semantic._same(body, json.loads(r["content"][0]["text"]))
    ):
        raise ValueError
    return body


class Recorder:
    """Observe only search. Never retain or print raw questions, responses or errors."""

    def __init__(self, client, retrieval):
        self.client = client
        self.retrieval = retrieval
        self.http = Channel()
        self.mcp = Channel()
        self.pending = None
        self.pairs = 0

    def get(self, *args, **kwargs):
        return self.client.get(*args, **kwargs)

    def post(self, path, **kwargs):
        packet = kwargs["json"]
        rpc = path == "/mcp"
        if rpc and packet["params"]["name"] == "search":
            channel = self.mcp
            args = packet["params"]["arguments"]
        elif path == "/api/v1/search":
            channel = self.http
            args = packet
        else:
            return self.client.post(path, **kwargs)
        # Older semantic graders omit retrieval. Add the requested mode to
        # the outbound search arguments only, without touching the fixture.
        if "retrieval" not in args:
            args = {**args, "retrieval": self.retrieval}
            kwargs["json"] = (
                {**packet, "params": {**packet["params"], "arguments": args}} if rpc else args
            )
        if args["retrieval"] != self.retrieval:
            raise RuntimeError
        # A digest lasts one pair only and is never included in the report.
        fingerprint = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).digest()
        if rpc:
            self.pairs += self.pending == fingerprint
            self.pending = None
        else:
            self.pending = fingerprint
        start = time.perf_counter_ns()
        try:
            response = self.client.post(path, **kwargs)
        except httpx.HTTPError:
            channel.errors["transport"] += 1
            raise
        finally:
            channel.time.append(time.perf_counter_ns() - start)
        if not response.is_success:
            channel.errors["http_status"] += 1
        else:
            try:
                body = response.json()
                channel.observe(_unpack(body, packet["id"]) if rpc else body)
            except (ValueError, TypeError, LookupError, AttributeError, RecursionError):
                channel.errors["invalid_rpc" if rpc else "invalid_payload"] += 1
        return response

    def latency(self):
        if self.pairs != len(self.http.time) or self.pairs != len(self.mcp.time):
            raise ValueError
        return {
            "all": _latency(self.http.time + self.mcp.time),
            "first_http": _latency(self.http.time),
            "repeat_mcp": _latency(self.mcp.time),
        }


def _counts(raw, keys):
    # Counter.update preserves a boolean on its first update. A one-question
    # group must still report that as an integer, even in a larger suite.
    return {k: int(raw[k]) for k in keys if type(raw.get(k)) in (int, bool) and raw[k] >= 0}


def _breakdown(raw, dimension):
    groups = raw.get(dimension, {})
    keys = (
        "total",
        "passed",
        "first_complete",
        "top10_complete",
        "wrong_model_first",
        "wrong_model_top10",
        "structured_first",
        "structured_top10",
        "passage_fallback_first",
        "passage_fallback_top10",
    )
    return {group: _counts(groups[group], keys) for group in DIMENSIONS[dimension] if group in groups}


def evaluate(client, suite="v2", retrieval="auto", read_back=False):
    if suite not in SUITES or retrieval not in MODES or (read_back and suite != "v2"):
        raise ValueError
    measured = Recorder(client, retrieval)
    if suite == "v2":
        raw = v2.evaluate(measured, v2.load(), retrieval=retrieval, read_back=read_back)
    else:
        # Use the grader's own mode selection when available. Its older
        # signature delegates that single request field to Recorder.post.
        kwargs = (
            {"retrieval": retrieval}
            if "retrieval" in inspect.signature(semantic.evaluate).parameters
            else {}
        )
        raw = semantic.evaluate(measured, suite, **kwargs)
    total, passed, parity = raw["total"], raw["passed"], raw["parity"]
    if total == 1 and type(passed) is bool:
        passed = int(passed)
    if not (
        type(total) is type(passed) is type(parity) is int
        and 0 <= passed <= parity <= total == measured.pairs
    ):
        raise ValueError
    errors = raw["request_errors"]
    report = {
        "suite": suite,
        "retrieval": retrieval,
        "total": total,
        "passed": passed,
        "accuracy_pct": _percent(passed, total),
        "parity": parity,
        "request_errors": measured.http.errors.total() + measured.mcp.errors.total(),
        "grader_request_errors": len(errors) if isinstance(errors, list) else int(errors),
        "latency_ms": measured.latency(),
    }
    for protocol, meter in (("http", measured.http), ("mcp", measured.mcp)):
        graded = raw[protocol]
        report[protocol] = meter.report()
        report[protocol]["quality"] = _counts(graded, QUALITY)
        if suite != "v2":
            report[protocol]["by_expect"] = _breakdown(graded, "by_expect")
    if suite == "v2":
        report["paired"] = _counts(raw["paired"], QUALITY)
        report.update({key: _breakdown(raw, key) for key in DIMENSIONS})
        report["read_back"] = _counts(raw["read_back"], ("checked", "matched")) if read_back else None
    return report


class Options(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"error":"invalid_options"}\n')


def main(argv=None):
    parser = Options(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--suite", choices=SUITES, default="v2")
    parser.add_argument("--retrieval", choices=MODES, default="auto")
    parser.add_argument("--read-back", action="store_true", help="Verify exact source lines for v2")
    args = parser.parse_args(argv)
    if args.read_back and args.suite != "v2":
        parser.error("--read-back requires --suite v2")
    try:
        with service_client() as client:
            client.timeout = httpx.Timeout(90, connect=10)
            report = evaluate(client, args.suite, args.retrieval, args.read_back)
        print(json.dumps(report, allow_nan=False, separators=(",", ":")))
    except Exception:  # noqa: BLE001 - do not echo a provider message or a credential path
        # HTTP exceptions, credential/configuration errors and unexpected
        # response shapes may all contain private data. Fail closed.
        print('{"error":"measurement_failed"}')
        return 2
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
