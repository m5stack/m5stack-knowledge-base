"""Replay or rescore the frozen Chinese product questions without using the engine.

    python -m benchmarks.check_semantic --verify-git ../nuxt-m5-docs
    python -m benchmarks.check_semantic --live
    python -m benchmarks.check_semantic --suite field --live

The live mode uses BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE. Only q
and limit are sent as search arguments. Offline, score({case_id: payload})
expects REST payloads or unwrapped MCP structuredContent. compare(http, mcp)
also checks full payload parity. Reports never include server-supplied text.

Passing requires a complete first result (first two for a pair, either order)
with outcome found, or the requested explicit negative decision. A correct
passage counts as evidence, separately from a structured specification.
Later recovery, wrong models and the rank of each required row stay visible.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import re
import subprocess
from pathlib import Path

import httpx

from .check_facts import run as run_service

FIXTURE = Path(__file__).with_name("products-semantic-blind.json")
LOCK = "02f12b1d78b1298b4c17989eff844776036f85c8f06c50cbc368a13bb2a24b27"
FIELD = Path(__file__).with_name("products-field-blind.json")
FIELD_LOCK = "b6644ccea3719e0e078f5c104b28e89563c3c6ad331b0b5c0190aed0e29fd085"
LIMIT = 10
POSITIVE = ("specification", "body_only")


RESERVE = Path(__file__).with_name("products-reserve-blind.json")
RESERVE_LOCK = "29895f49fda7323fb54700d50a4641a09a6c0d8d91db68fee5c28fe2948df7b5"


ACCEPTANCE = Path(__file__).with_name("products-acceptance-blind.json")
ACCEPTANCE_LOCK = "01b7df5c6f484ff010b698c96ec379f6934d92f636646f6dd6cdd917226587c2"
TRANSFER_A = Path(__file__).with_name("products-transfer-a.json")
TRANSFER_A_LOCK = "bf222a2d6c77037c7a4904b376c881c35295be841ba0e28999e8dfef40543ab5"
TRANSFER_B = Path(__file__).with_name("products-transfer-b.json")
TRANSFER_B_LOCK = "9a88155cbb9bb0e4c3c2deb4787a7ca8516b15d7f23ea6a8e10ec10853f14800"
SUITES = ("semantic", "field", "reserve", "acceptance", "transfer-a", "transfer-b")


def _sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def _require(condition):
    if not condition:
        raise ValueError("Fixture, source or response verification failed")


def fixture(suite):
    _require(suite in SUITES)
    if suite == "transfer-a":
        return TRANSFER_A, TRANSFER_A_LOCK
    if suite == "transfer-b":
        return TRANSFER_B, TRANSFER_B_LOCK
    if suite == "acceptance":
        return ACCEPTANCE, ACCEPTANCE_LOCK
    if suite == "reserve":
        return RESERVE, RESERVE_LOCK
    return (FIXTURE, LOCK) if suite == "semantic" else (FIELD, FIELD_LOCK)


def load_fixture(suite="semantic") -> dict:
    path, lock = fixture(suite)
    raw = path.read_bytes()
    _require(_sha(raw) == lock)
    return json.loads(raw)


def verify_git(docs: Path, suite="semantic") -> dict:
    """Recheck public catalog membership and immutable Git blobs, never the working tree."""
    data = load_fixture(suite)

    def blob(path):
        return subprocess.check_output(
            [
                "git",
                "--no-replace-objects",
                "-C",
                str(docs),
                "cat-file",
                "blob",
                data["source_rev"] + ":" + path,
            ],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )

    catalog = blob(data["catalog"]["path"])
    _require(_sha(catalog) == data["catalog"]["sha256"])
    public = {
        ("static" + p["link"] + ".md", p["name"], p["sku"], p["series"])
        for p in json.loads(catalog)["Products"]
        if p.get("public") is True
    }
    pages = {}
    checked = 0
    for case in data["cases"]:
        for e in case["evidence"]:
            path = e["path"]
            _require((path, e["product"], e["sku"], e["series"]) in public)
            if path not in pages:
                pages[path] = blob(path)
            _require(_sha(pages[path]) == e["sha256"])
            lines = pages[path].decode("utf-8-sig").splitlines()
            _require(lines[0] == "# " + e["title"])
            _require(lines[e["section_line"] - 1] == "## " + e["section"])
            line = lines[e["line"] - 1]
            _require(_sha(line) == e["line_sha256"])
            if "attribute" in e:
                cells = line.split("|")
                line = cells[e["column"]].strip()
                _require(cells[1].strip() == e["attribute"] and _sha(line) == e["raw_cell_sha256"])
            _require(all(key in line for key in e["key_values"]))
            checked += 1
    return {
        "fixture_sha256": fixture(suite)[1],
        "source_rev": data["source_rev"],
        "pages": len(pages),
        "evidence": checked,
    }


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _contains(text, key):
    # Keep unit case, signs and numeric boundaries. 150ms is not 50ms.
    left = r"(?<![a-zA-Z0-9.+±−-])" if key[0].isascii() else ""
    right = r"(?![a-zA-Z0-9]|\.[0-9])" if key[-1].isascii() else ""
    return bool(re.search(left + re.escape(key) + right, text))


def _classify(data, e, row):
    """Match a single source coordinate. Do not infer a value from the query."""
    cite = row.get("citation")
    if row.get("product") != e["product"] or row.get("sku") != e["sku"]:
        return "wrong_model"
    if not isinstance(cite, dict):
        return "wrong_source"
    if cite.get("sku") != e["sku"]:
        return "wrong_model"
    if not (
        cite.get("collection") == data["collection"]
        and cite.get("source_rev") == data["source_rev"]
        and cite.get("sha256") == e["sha256"]
        and cite.get("path", e["path"]) == e["path"]
        and _text(cite.get("asset_id"))
        and _text(cite.get("doc_id"))
        and type(cite.get("revision")) is int
        and cite["revision"] > 0
    ):
        return "wrong_source"
    start, end = cite.get("line_start"), cite.get("line_end")
    if not (type(start) is int and type(end) is int and 0 < start <= e["line"] <= end):
        return "wrong_line"
    attr = e.get("attribute")
    snippet = row.get("snippet")
    if not isinstance(snippet, str):
        return "missing_summary"
    if row.get("type") == "passage":
        # A multi-line hit must not combine a label from one row with a
        # different row's value or assemble a test condition across rows.
        lines = snippet.splitlines()
        if len(lines) == end - start + 1:
            lines = [lines[e["line"] - start]]
        for line in lines:
            text = _text(line)
            if attr:
                cells = [s.strip() for s in text.strip("|").split("|")]
                if len(cells) > 1:
                    if cells[0] != attr:
                        continue
                    text = cells[1]
                elif attr not in text:
                    continue
            if all(_contains(text, key) for key in e["key_values"]):
                return "passage"
        return "unrelated_passage"
    if row.get("type") != "fact" or not attr or row.get("attribute") != attr:
        return "wrong_attribute"
    if start != end or type(cite.get("column")) is not int or cite["column"] != e["column"]:
        return "wrong_cell"
    value = _text(row.get("value"))
    if not all(_contains(value, key) for key in e["key_values"]):
        return "wrong_value_or_condition"
    if _text(snippet) != attr + " | " + value:
        return "wrong_summary"
    return "fact"


def _cover(options, rows):
    """A repeated citation may only fill one slot. Prefer the earliest complete prefix."""

    def location(rank):
        cite = rows[rank - 1]["citation"]
        return cite["sha256"], cite["line_start"], cite["line_end"]

    choices = (r for r in itertools.product(*options) if len(set(map(location, r))) == len(r))
    best = min(choices, key=lambda r: (max(r), sum(r), r), default=())
    return list(best)


def _valid(response):
    return (
        isinstance(response, dict)
        and isinstance(response.get("outcome"), str)
        and isinstance(response.get("results"), list)
        and all(isinstance(row, dict) for row in response["results"])
    )


def _same(a, b):
    # Python equality alone treats true and 1 as identical.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _assess(data, case, response):
    positive = case["expect"] in POSITIVE
    valid = _valid(response)
    body = response if valid else {}
    rows = body.get("results", [])[:LIMIT]
    outcome = body.get("outcome")
    evidence = case["evidence"]
    matrix = [[_classify(data, e, row) for row in rows] for e in evidence]
    ranks = []
    for e, labels in zip(evidence, matrix):
        ranks.append(
            {
                "line": e["line"],
                "fact": [i for i, label in enumerate(labels, 1) if label == "fact"],
                "passage": [i for i, label in enumerate(labels, 1) if label == "passage"],
            }
        )
    matched = _cover([entry["fact"] + entry["passage"] for entry in ranks], rows)
    facts = _cover([entry["fact"] for entry in ranks], rows)
    wrong = [i for i, labels in enumerate(zip(*matrix), 1) if all(s == "wrong_model" for s in labels)]
    count = len(evidence)
    status = body.get("index_status")
    scope = body.get("resolved_filters", {})
    total = body.get("total", len(rows))
    if not valid:
        reason = "missing_capture" if response is None else "invalid_response"
    elif body.get("degraded"):
        reason = "degraded"
    elif status is not None and (
        not isinstance(status, dict) or type(status.get("ready")) is not int or status["ready"] < 1
    ):
        reason = "unindexed"
    elif type(total) is not int or total < len(rows) or len(body["results"]) > LIMIT:
        reason = "invalid_count"
    elif not isinstance(scope, dict) or (
        "product" in scope and any(e["product"] != scope["product"] for e in evidence)
    ):
        reason = "wrong_scope"
    elif positive:
        if outcome != "found":
            reason = "unexpected_outcome"
        elif not matched:
            reason = "incomplete_evidence"
        elif max(matched) > count:
            reason = "late_evidence"
        else:
            reason = "complete"
    elif case["expect"] == "clarify" and (
        outcome != "ambiguous" or not _text(body.get("clarification"))
    ):
        reason = "missing_clarification"
    elif case["expect"] == "insufficient_evidence" and outcome != "insufficient_evidence":
        reason = "missing_abstention"
    elif total != len(rows) or (
        rows
        and (
            not matched
            or any(not any(s in ("fact", "passage") for s in labels) for labels in zip(*matrix))
        )
    ):
        reason = "unverified_candidates"
    else:
        reason = "clarified" if case["expect"] == "clarify" else "abstained"
    report = {
        "id": case["id"],
        "expected": case["expect"],
        "outcome": outcome
        if outcome in ("found", "not_found", "insufficient_evidence", "ambiguous", "conflict")
        else "other",
        "passed": reason in ("complete", "clarified", "abstained"),
        "reason": reason,
        "ranks": ranks,
        "matched_ranks": matched,
        "wrong_model_ranks": wrong,
        "review_ranks": [i for i, row in enumerate(rows, 1) if row.get("review_required") is True],
        "first_checks": [labels[0] for labels in matrix if labels],
    }
    if positive:
        first = reason == "complete"
        top = reason in ("complete", "late_evidence")
        report.update(
            first_complete=first,
            top10_complete=top,
            structured_first=first and bool(facts) and max(facts) <= count,
            structured_top10=top and bool(facts),
        )
    return report


def score(responses: dict[str, dict], suite="semantic") -> dict:
    """Score the full locked set. A missing case always fails."""
    data = load_fixture(suite)
    cases = [_assess(data, case, responses.get(case["id"])) for case in data["cases"]]
    by_expect = {}
    for key in data["counts"]["expect"]:
        group = [c for c in cases if c["expected"] == key]
        stats = {"total": len(group), "passed": sum(c["passed"] for c in group)}
        if key in POSITIVE:
            for metric in ("first_complete", "top10_complete"):
                stats[metric] = sum(c[metric] for c in group)
        if key == "specification":
            for rank in ("first", "top10"):
                structured = sum(c["structured_" + rank] for c in group)
                stats["structured_" + rank] = structured
                stats["passage_fallback_" + rank] = stats[rank + "_complete"] - structured
        by_expect[key] = stats
    return {
        "fixture_sha256": fixture(suite)[1],
        "source_rev": data["source_rev"],
        "total": len(cases),
        "passed": sum(c["passed"] for c in cases),
        "positive_total": sum(c["expected"] in POSITIVE for c in cases),
        "first_with_review": sum(
            c.get("first_complete", False) and bool(set(c["matched_ranks"]) & set(c["review_ranks"]))
            for c in cases
        ),
        "first_complete": sum(c.get("first_complete", False) for c in cases),
        "top10_complete": sum(c.get("top10_complete", False) for c in cases),
        "wrong_model_first": sum(1 in c["wrong_model_ranks"] for c in cases),
        "wrong_model_top10": sum(bool(c["wrong_model_ranks"]) for c in cases),
        "by_expect": by_expect,
        "cases": cases,
    }


def compare(http_responses: dict[str, dict], mcp_responses: dict[str, dict], suite="semantic") -> dict:
    """Count a pass only when both protocols agree on the full payload and pass."""
    http = score(http_responses, suite)
    mcp = score(mcp_responses, suite)
    mismatches = []
    passed = 0
    for left, right in zip(http["cases"], mcp["cases"]):
        key = left["id"]
        a, b = http_responses.get(key), mcp_responses.get(key)
        if not (_valid(a) and _valid(b) and _same(a, b)):
            mismatches.append(key)
        elif left["passed"] and right["passed"]:
            passed += 1
    return {
        "fixture_sha256": fixture(suite)[1],
        "source_rev": http["source_rev"],
        "total": http["total"],
        "passed": passed,
        "parity": http["total"] - len(mismatches),
        "mismatches": mismatches,
        "http": http,
        "mcp": mcp,
    }


def _request(client, protocol, number, query, retrieval=None):
    args = {"q": query, "limit": LIMIT}
    if retrieval:
        args["retrieval"] = retrieval
    if protocol == "http":
        return client.post("/api/v1/search", json=args).raise_for_status().json()
    packet = (
        client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": number,
                "method": "tools/call",
                "params": {"name": "search", "arguments": args},
            },
        )
        .raise_for_status()
        .json()
    )
    _require(packet["jsonrpc"] == "2.0" and type(packet["id"]) is int and packet["id"] == number)
    result = packet["result"]
    _require(result["isError"] is False)
    body = result["structuredContent"]
    _require(_same(json.loads(result["content"][0]["text"]), body))
    return body


def evaluate(client: httpx.Client, suite="semantic", retrieval=None) -> dict:
    captures = {"http": {}, "mcp": {}}
    errors = []
    for number, case in enumerate(load_fixture(suite)["cases"], 1):
        for protocol, results in captures.items():
            try:
                results[case["id"]] = _request(client, protocol, number, case["q"], retrieval)
            except (httpx.HTTPError, ValueError, LookupError, TypeError):
                errors.append({"id": case["id"], "protocol": protocol})
    return {**compare(captures["http"], captures["mcp"], suite), "request_errors": errors}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--live", action="store_true")
    action.add_argument("--verify-git", type=Path, metavar="DOCS")
    parser.add_argument("--suite", choices=SUITES, default="semantic")
    parser.add_argument("--retrieval", choices=("auto", "semantic", "local"))
    args = parser.parse_args(argv)
    if args.live:
        return run_service(lambda client, _: evaluate(client, args.suite, args.retrieval))
    try:
        print(json.dumps(verify_git(args.verify_git, args.suite), indent=2))
    except (ValueError, LookupError, OSError, subprocess.SubprocessError):
        print(json.dumps({"error": "Frozen source verification failed"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
