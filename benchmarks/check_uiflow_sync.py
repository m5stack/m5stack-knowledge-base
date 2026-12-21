"""Replay API declaration queries against a reviewed UIFlow2 publication bundle.

Set BASE_URL and KB_TOKEN_FILE, or use --lan-readonly on the authorized HTTPS LAN.
Use --mcp to replay the same search contract through tools/call. All expected
lines and digests come from the local candidate, independently of search scores.
This measures documentation retrieval only. No firmware or examples are run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import Failure, checked, client, metadata, verify_reader
from ops.uiflow_source import COLLECTION, load_bundle, read_page, summary

_DECLARATION = re.compile(r"^#{2,6} `([A-Za-z_]\w*(?:\.[a-zA-Z_]\w*)+)(?=\s*\(|`)", re.ASCII)


def declarations(folder, bundle):
    expected = defaultdict(list)
    for page in bundle.pages:
        if page.locale != "en" or page.role != "api_reference":
            continue
        text = read_page(folder, page).decode("utf-8-sig")
        for number, line in enumerate(text.splitlines(), 1):
            if match := _DECLARATION.match(line):
                expected[match[1]].append({"path": page.path, "sha256": page.sha256, "line": number})
    if not expected:
        raise ValueError("No API declarations")
    return dict(sorted(expected.items()))


def assess(method, expected, data):
    if data.get("outcome") != "found" or len(data.get("results", [])) != 1 or data.get("degraded"):
        return {"result": "not_found"}
    row = data["results"][0]
    cite = row["citation"]
    if not (
        row["type"] == "passage"
        and cite["collection"] == COLLECTION
        and cite["asset_id"]
        and cite["doc_id"]
        and type(cite["revision"]) is int
        and cite["revision"] > 0
        and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", cite["source_rev"])
        and re.fullmatch("[0-9a-f]{64}", cite["sha256"])
        and type(cite["line_start"]) is int
        and cite["line_start"] >= 1
    ):
        return {"result": "bad_citation"}
    same_file = [candidate for candidate in expected if candidate["sha256"] == cite["sha256"]]
    exact = any(candidate["line"] == cite["line_start"] for candidate in same_file)
    label = re.match(r"^#{2,6}\s+" + re.escape(method) + r"[ \t]*(?:\(|\n|$)", row["snippet"])
    status = "pass" if exact and label else ("other_line" if same_file else "wrong_document")
    return {"result": status, "sha256": cite["sha256"], "line": cite["line_start"]}


def evaluate(http, folder, *, mcp=False, mixed=False, limit=None, expected_sha256=None):
    bundle = load_bundle(folder)
    fingerprint = summary(bundle)["bundle_sha256"]
    if expected_sha256 and expected_sha256 != fingerprint:
        raise ValueError("Review bundle digest")
    cases = declarations(folder, bundle)
    rows = []
    for method, expected in list(cases.items())[:limit]:
        body = {"q": "UIFlow2 " + method, "limit": 1, "retrieval": "local"}
        if not mixed:
            body["collections"] = [COLLECTION]
        start = time.perf_counter()
        try:
            data = (
                metadata(http, True, "search", body)
                if mcp
                else checked(http.post("/api/v1/search", json=body)).json()
            )
            result = assess(method, expected, data)
        except (Failure, httpx.HTTPError, LookupError, ValueError, TypeError, AttributeError):
            result = {"result": "request_or_response_error"}
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        rows.append({"method": method, "expected": expected, **result, "elapsed_ms": elapsed})
    latencies = sorted(row["elapsed_ms"] for row in rows)
    counts = Counter(row["result"] for row in rows)
    return {
        "target": bundle.target,
        "bundle_sha256": fingerprint,
        "protocol": "mcp" if mcp else "http",
        "scope": "all_visible" if mixed else COLLECTION,
        "available": len(cases),
        "total": len(rows),
        "passed": counts["pass"],
        "counts": dict(counts),
        "p50_ms": latencies[len(rows) // 2],
        "p95_ms": latencies[int(0.95 * len(rows))],
        "cases": rows,
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expect", help="SHA-256 from the trusted preparation report")
    parser.add_argument("--lan-readonly", action="store_true")
    parser.add_argument("--mcp", action="store_true")
    parser.add_argument("--mixed", action="store_true", help="Exercise all visible collections")
    parser.add_argument("--limit", type=int, help="Smoke test the first N identifiers")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("Use a positive limit")
    try:
        with client(lan_readonly=args.lan_readonly) as http:
            if args.lan_readonly:
                verify_reader(http)
            result = evaluate(
                http,
                args.bundle,
                mcp=args.mcp,
                mixed=args.mixed,
                limit=args.limit,
                expected_sha256=args.expect,
            )
    except (
        Failure,
        httpx.HTTPError,
        httpx.InvalidURL,
        HTTPException,
        OSError,
        ValueError,
        KeyError,
    ) as exc:
        parser.error(f"Check the bundle, reader and service configuration ({type(exc).__name__})")
    print(json.dumps(result, ensure_ascii=False))
    return int(result["passed"] != result["total"])


if __name__ == "__main__":
    raise SystemExit(main())
