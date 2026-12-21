"""Check product/SKU identity, not factual recall, across both service protocols.

Run python -m benchmarks.check_identity FIRST/plan.json MORE/plan.json.
Only public product labels and the standard weight question are sent. The
service never sees the expected names, digests or paths as filtering hints.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import httpx

from .check_facts import run

COLLECTION = "products-docs"
REVISION = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"


def cases(plans):
    expected = defaultdict(dict)
    names = set()
    for plan in plans:
        for group in json.loads(plan.read_text(encoding="utf-8"))["sources"]:
            if group["collection"] != COLLECTION:
                continue
            if group["source_rev"] != REVISION:
                raise ValueError("Unexpected revision")
            for page in group["entries"]:
                meta = page["metadata"]
                name, sku = meta["product"], meta["sku"]
                if name in names or not name or not sku:
                    raise ValueError("Expected one approved guide per product")
                names.add(name)
                digest = page["sha256"]
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("Missing digest")
                raw = sku.removeprefix("SKU:")
                plain = unicodedata.normalize("NFKC", name).replace("‐", "-")
                for label in {name, plain, sku, raw, *sku.split("/"), *raw.split("/")}:
                    if label:
                        expected[label][name] = (sku, digest)
    if not expected:
        raise ValueError("No product pages supplied")
    return dict(sorted(expected.items()))


def request(client, operation, q, number, mcp, *, all_readable=False):
    body = {"q": q, **({"retrieval": "local"} if all_readable else {"collections": [COLLECTION]})}
    if mcp:
        packet = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": number,
            "params": {"name": operation, "arguments": body},
        }
        response = (
            client.post("/mcp", json=packet, headers={"Accept": "application/json, text/event-stream"})
            .raise_for_status()
            .json()
        )
        if response.get("id") != number or response["result"]["isError"]:
            raise ValueError
        result = response["result"]
        if result["structuredContent"] != json.loads(result["content"][0]["text"]):
            raise ValueError
        return result["structuredContent"]
    route = "files/search" if operation == "find_files" else "search"
    return client.post("/api/v1/" + route, json=body).raise_for_status().json()


def assess(operation, body, expected):
    if body.get("degraded") or body.get("next_cursor"):
        return "incomplete"
    rows = body["results"]
    names = set(expected)
    files = operation == "find_files"
    if files:
        desired = "found" if len(names) == 1 else "ambiguous"
        if body["outcome"] != desired or (desired == "ambiguous" and not body.get("clarification")):
            return "selection"
        if {r["product"] for r in rows} != names or len(rows) != len(names):
            return "file_set"
    else:
        coverage = body.get("coverage", {})
        if set(coverage.get("members", ())) != names or coverage.get("unindexed_products"):
            return "knowledge_scope"
        missing = names.difference(row["product"] for row in rows)
        if set(coverage["missing_products"]) != missing:
            return "coverage"
        if missing and body["outcome"] not in {"insufficient_evidence", "conflict"}:
            return "unresolved"
        if not missing and body["outcome"] not in {"found", "conflict"}:
            return "unexpected_status"
    for row in rows:
        if files:
            if row["availability"] != "available":
                return "unavailable"
            if len(names) > 1:
                if "links" in row:
                    return "premature_download"
            elif row["links"]["original"] != "/api/v1/files/" + row["asset_id"] + "/original":
                return "wrong_link"
            source = row
        else:
            if row["type"] != "fact" or row["key"] != "product_weight":
                return "wrong_property"
            source = row["citation"]
        if (
            source.get("collection") != COLLECTION
            or source.get("source_rev") != REVISION
            or not source.get("asset_id")
            or not source.get("doc_id")
            or not source.get("revision")
            or expected.get(row["product"]) != (row["sku"], source["sha256"])
        ):
            return "wrong_source"
    return "ok"


def evaluate(client, entries):
    failures = []
    search = Counter()
    for number, (label, gold) in enumerate(entries.items(), 1):
        for op, query in (("find_files", label), ("search", label + " 的产品重量是多少？")):
            try:
                http = request(client, op, query, number, False)
                mcp = request(client, op, query, number, True)
                reason = assess(op, http, gold) if http == mcp else "protocol_difference"
                if op == "search" and reason == "ok":
                    search[http["outcome"]] += 1
            except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
                reason = "request_or_response"
            if reason != "ok":
                failures.append({"input": number, "operation": op, "reason": reason})
    return {
        "source_rev": REVISION,
        "protocols": ["http", "mcp"],
        "products": len({p for record in entries.values() for p in record}),
        "labels": len(entries),
        "labels_sha256": hashlib.sha256("\n".join(entries).encode()).hexdigest(),
        "ambiguous_labels": sum(len(v) > 1 for v in entries.values()),
        "total": len(entries) * 2,
        "passed": len(entries) * 2 - len(failures),
        "weight_outcomes": dict(search),
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", type=Path, nargs="+")
    args = parser.parse_args()
    raise SystemExit(run(lambda client, _: evaluate(client, cases(args.plans))))
