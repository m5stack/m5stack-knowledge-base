"""Verify a frozen set of mechanical specifications and their exact raw source lines.

Use the complete products-v1 bundle from ops.product_sync prepare. The probe
does not read the service index. It sends the product name and literal field
names, then follows a returned immutable citation via both HTTP and MCP.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import ID, Failure, checked, metadata
from kb.db import canonical
from ops.product_sync import LIMIT, Bundle, _bytes

from .check_facts import run
from .check_identity import COLLECTION, REVISION

LABELS = ("产品重量", "毛重", "产品尺寸", "包装尺寸")
TARGET = dict(zip(LABELS, (644, 649, 633, 654), strict=True))


def cells(source):
    """Deliberately independent of the production markdown and label parsers."""
    selected = {}
    specs = False
    for number, raw in enumerate(source.split("\n"), 1):
        if raw.lstrip().startswith("#"):
            specs = raw.strip() == "## 规格参数"
        fields = raw.strip().split("|")
        if not specs or len(fields) != 4 or fields[0] or fields[-1]:
            continue
        label, value = (v.strip() for v in fields[1:3])
        if label not in LABELS:
            continue
        if label in selected or not value:
            raise ValueError("Repeated or empty field")
        value = " ".join(re.sub(r"<br\s*/?>", " / ", value, flags=re.IGNORECASE).split())
        selected[label] = (number, value)
    return selected


def fingerprint(pages):
    return hashlib.sha256(
        canonical(sorted((p.product, p.sku, p.path, p.sha256) for p in pages)).encode()
    ).hexdigest()


def corpus(folder):
    bundle = Bundle.model_validate_json((folder / "products.json").read_bytes())
    if bundle.target != REVISION or fingerprint(bundle.pages) != SNAPSHOT:
        raise ValueError("Wrong snapshot")
    cases = []
    counts = Counter()
    for i, page in enumerate(bundle.pages, 1):
        source = _bytes(folder, page, LIMIT).decode("utf-8-sig")
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        expected = cells(source)
        if expected:
            counts.update(expected.keys())
            cases.append((i, page, source, expected))
    if counts != TARGET or len(cases) != 656 or len(bundle.pages) != 661:
        raise ValueError("Coverage changed")
    return cases


def _facts(http, query):
    left = checked(http.post("/api/v1/facts", json=query)).json()
    right = metadata(http, True, "facts", query)
    if canonical(left) != canonical(right):
        return None
    return left


def _read(http, ref, start, size):
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    params = {"asset_id": ref["asset_id"], "line": start, "limit": size}
    left = checked(http.get(path, params=params)).json()
    right = metadata(http, True, "read", {**ref, "line": start, "limit": size})
    if canonical(left) != canonical(right):
        return None
    return left


def probe(http, page, source, expected):
    labels = [label for label in LABELS if label in expected]
    q = page.product + " 的" + "、".join(labels) + "分别是多少？"
    body = _facts(http, {"collections": [COLLECTION], "q": q})
    if body is None:
        return "fact_parity"
    if body.get("outcome") != "found" or body.get("degraded"):
        return "outcome"
    rows = body["results"]
    if body["total"] != len(expected) or len(rows) != len(expected):
        return "count"
    if {row["attribute"] for row in rows} != set(labels):
        return "labels"
    pointers = set()
    for row in rows:
        line, value = expected[row["attribute"]]
        cite = row["citation"]
        if (
            row["type"] != "fact"
            or row["origin"] != "spec"
            or row["product"] != page.product
            or row["sku"] != page.sku
            or row["value"] != value
            or row["snippet"] != row["attribute"] + " | " + value
        ):
            return "cell"
        if (
            cite["collection"] != COLLECTION
            or cite["source_rev"] != REVISION
            or cite["sha256"] != page.sha256
            or cite["column"] != 2
            or cite["line_start"] != line
            or cite["line_end"] != line
            or not ID.fullmatch(cite["doc_id"])
            or not ID.fullmatch(cite["asset_id"])
            or type(cite["revision"]) is not int
            or cite["revision"] < 1
        ):
            return "location"
        pointers.add((cite["doc_id"], cite["revision"], cite["asset_id"]))
    if len(pointers) != 1:
        return "mixed_revisions"
    ref = dict(zip(("doc_id", "revision", "asset_id"), pointers.pop(), strict=True))
    numbers = [line for line, _ in expected.values()]
    first, last = min(numbers), max(numbers)
    lines = source.split("\n")
    raw = "\n".join(lines[first - 1 : last])
    if not 1 <= len(raw) <= 16000:
        return "range"
    result = _read(http, ref, first, len(raw))
    if result is None:
        return "read_parity"
    cite = result["citation"]
    if (
        any(cite[k] != v for k, v in ref.items())
        or cite["collection"] != COLLECTION
        or cite["source_rev"] != REVISION
        or cite["sha256"] != page.sha256
        or cite["line_start"] != first
        or cite["line_end"] != last
        or result["text"] != raw
        or result["total"] != len(source)
        or result["offset"] != sum(len(line) + 1 for line in lines[: first - 1])
    ):
        return "raw_text"
    return "verified"


def evaluate(http, cases):
    errors = []
    verified = Counter()
    for number, page, source, expected in cases:
        try:
            reason = probe(http, page, source, expected)
        except (httpx.HTTPError, Failure):
            reason = "request_error"
        except (TypeError, AttributeError, LookupError, ValueError):
            reason = "malformed_response"
        if reason == "verified":
            verified.update(expected.keys())
        else:
            errors.append({"entry": number, "reason": reason})
    return {
        "source_rev": REVISION,
        "snapshot_sha256": SNAPSHOT,
        "source_pages": 661,
        "protocols": ["http", "mcp"],
        "total": len(cases),
        "passed": len(cases) - len(errors),
        "target_cells": TARGET,
        "verified_cells": dict(verified),
        "cells_on_verified_pages": sum(verified.values()),
        "failures": errors,
    }


SNAPSHOT = "0754a12ef79c9ce0929ffc7b06d7bab89c7c791df08fb1b76a1a62342b719174"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    try:
        cases = corpus(args.bundle)
    except (HTTPException, ValueError, OSError, TypeError):
        print(json.dumps({"error": "invalid_source_bundle"}))
        return 2
    return run(lambda client, _: evaluate(client, cases))


if __name__ == "__main__":
    raise SystemExit(main())
