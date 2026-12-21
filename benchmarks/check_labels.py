"""Ask one mechanical question per distinct, plain-text specification field.

Extract from the frozen public product bundle, independently of the service.
This measures field retrieval, not the naturalness of a question, the
physical correctness of a specification or the validity of an abstention.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import time
from collections import Counter
from functools import partial
from itertools import pairwise
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.db import canonical
from ops.product_sync import LIMIT, Bundle, _bytes

from .check_cells import SNAPSHOT, _facts, fingerprint
from .check_facts import run
from .check_identity import COLLECTION, REVISION, request

HEADERS = {("规格", "参数"), ("主控资源", "参数"), ("项目", "参数"), ("参数", "说明")}
TEMPLATE = "{product} 的{label}是什么？"
ADJACENT = "{product} 的{left}和{right}分别是什么？"
SEPARATE = "{product} 的{left}是什么？{right}是什么？"
PLACEHOLDER = "测试占位字段"


def fields(source):
    in_specs = False
    header = False
    pending = False
    cells = []
    counts = Counter()
    for line, text in enumerate(source.splitlines(), 1):
        text = text.strip()
        if text.startswith("#"):
            in_specs = text == "## 规格参数"
        columns = [v.strip() for v in text.split("|")]
        if not in_specs or len(columns) != 4 or columns[0] or columns[-1]:
            header = False
            pending = False
            continue
        a, b = columns[1:3]
        if (a, b) in HEADERS:
            pending, header = True, False
            continue
        if pending:
            header = all(re.fullmatch(r":?-{2,}:?", v) for v in [a, b])
            pending = False
            continue
        if not header or not a:
            continue
        a = " ".join(a.split())
        counts[a.casefold()] += 1
        # Leave Markdown links, styled text, missing cells and long
        # paragraphs out. Their projections are not exact source strings.
        b = re.sub(r"<br\s*/?>", " / ", b, flags=re.IGNORECASE)
        if (
            len(a) > 100
            or len(a + b) > 380
            or any(s in a + b for s in ("**", chr(96), "](", "\\|"))
            or re.search(r"</?[a-zA-Z][^>]*>", a + b)
            or html.unescape(a + b) != a + b
            or b.casefold() in ("", "-", "—", "/", "n/a", "待确认", "未知")
        ):
            continue
        cells.append((line, a, " ".join(b.split())))
    return [row for row in cells if counts[row[1].casefold()] == 1]


def corpus(folder, *, check_placeholder=False):
    bundle = Bundle.model_validate_json((folder / "products.json").read_bytes())
    if bundle.target != REVISION or len(bundle.pages) != 661 or fingerprint(bundle.pages) != SNAPSHOT:
        raise ValueError("Wrong snapshot")
    cases = []
    for number, page in enumerate(bundle.pages, 1):
        source = _bytes(folder, page, LIMIT).decode("utf-8-sig")
        if check_placeholder and PLACEHOLDER in source:
            raise ValueError("Placeholder appears in the source")
        for line, label, value in fields(source):
            cases.append((number, page, line, label, value))
    if (len(cases), len({r[0] for r in cases}), len({r[3] for r in cases})) != (7469, 660, 1466):
        raise ValueError("Coverage changed")
    return cases


def assess(body, page, line, label, value):
    if body.get("degraded"):
        return "degraded"
    if body["outcome"] in {"conflict", "ambiguous", "not_found", "insufficient_evidence"}:
        return body["outcome"]
    if body["outcome"] != "found" or not body["results"]:
        return "malformed"
    return _match_cell(body, page, line, label, value)


def _match_cell(body, page, line, label, value):
    for rank, row in enumerate(body["results"], 1):
        cite = row["citation"]
        if (
            row.get("product") != page.product
            or row.get("sku") != page.sku
            or cite["collection"] != COLLECTION
            or cite["sha256"] != page.sha256
            or cite["source_rev"] != REVISION
        ):
            return "other_source"
        if cite["line_start"] != line or cite["line_end"] != line:
            continue
        if row["type"] == "fact":
            if (
                row.get("origin") != "spec"
                or cite.get("column") != 2
                or row.get("attribute") != label
                or row.get("value") != value
                or row["snippet"] != label + " | " + value
            ):
                return "different_cell"
            return "first_cell" if rank == 1 else "late_cell"
        if row["type"] == "passage" and label in row["snippet"] and value in row["snippet"]:
            return "first_passage" if rank == 1 else "late_passage"
    return "missing_line"


def _is_local(body):
    policy = body["retrieval"]
    return (
        policy["requested"] == policy["route"] == "local"
        and not policy["judge"]
        and not policy["embedding"]
    )


def evaluate(client, cases, rate=30, *, all_readable=False):
    results = Counter()
    misses = []
    for index, (entry, page, line, label, value) in enumerate(cases, 1):
        start = time.monotonic()
        q = TEMPLATE.format(product=page.product, label=label)
        try:
            left = request(client, "search", q, index, False, all_readable=all_readable)
            right = request(client, "search", q, index, True, all_readable=all_readable)
            if canonical(left) != canonical(right):
                reason = "parity"
            elif all_readable and not _is_local(left):
                reason = "wrong_route"
            else:
                reason = assess(left, page, line, label, value)
        except (httpx.HTTPError, TypeError, AttributeError, LookupError, ValueError):
            reason = "request_error"
        results[reason] += 1
        if reason != "first_cell":
            misses.append({"entry": entry, "line": line, "reason": reason})
        # Bound the combined HTTP/MCP traffic without scheduling catch-up bursts.
        if wait := max(0, 1 / rate - (time.monotonic() - start)):
            time.sleep(wait)
    return {
        "source_rev": REVISION,
        "snapshot_sha256": SNAPSHOT,
        "template": TEMPLATE,
        **({"scope": "all_readable", "retrieval": "local"} if all_readable else {}),
        "protocols": ["http", "mcp"],
        "total": len(cases),
        "pages": len({c[0] for c in cases}),
        "distinct_labels": len({c[3] for c in cases}),
        "passed": results["first_cell"],
        "counts": dict(sorted(results.items())),
        "other": misses,
    }


def _assess_pair(body, page, left, right):
    if body is None:
        return "parity"
    if not _is_local(body):
        return "wrong_route"
    if left[0] is None or right[0] is None:
        if body.get("degraded"):
            return "degraded"
        if body["outcome"] != "insufficient_evidence":
            return body["outcome"]
        # Both a precise, visible gap and the other original cell are required.
        real = left if left[0] is not None else right
        if (
            body["total"] == len(body["results"]) == 1
            and _match_cell(body, page, *real) == "first_cell"
            and body.get("coverage", {}).get("missing_attributes") == {page.product: [PLACEHOLDER]}
        ):
            return "partial_verified"
        return "insufficient_evidence"
    for cell in (left, right):
        status = assess(body, page, *cell)
        if status not in {"first_cell", "late_cell"}:
            return status
    if body["total"] != 2 or len(body["results"]) != 2:
        return "extra_results"
    return "both_cells"


def _pairs(cases, missing):
    if missing:
        seen = set()
        absent = (None, PLACEHOLDER, None)
        for entry, page, *cell in cases:
            if entry not in seen:
                seen.add(entry)
                yield entry, page, cell, absent
                yield entry, page, absent, cell
    else:
        for (entry, page, *left), (other, _, *right) in pairwise(cases):
            if entry == other:
                yield entry, page, left, right


def adjacent(client, cases, rate=30, *, template=ADJACENT, missing=False, all_readable=False):
    """Full pairs use successive fields. Partial pairs use the first field in each page."""
    counts = Counter()
    pages = set()
    misses = []
    expected = "partial_verified" if missing else "both_cells"
    for entry, page, left, right in _pairs(cases, missing):
        start = time.monotonic()
        pages.add(entry)
        q = template.format(product=page.product, left=left[1], right=right[1])
        try:
            params = {"q": q, "retrieval": "local"}
            if not all_readable:
                params["collections"] = [COLLECTION]
            body = _facts(client, params)
            reason = _assess_pair(body, page, left, right)
        except (httpx.HTTPError, TypeError, AttributeError, LookupError, ValueError):
            reason = "request_error"
        counts[reason] += 1
        if reason != expected:
            misses.append({"entry": entry, "lines": [left[0], right[0]], "reason": reason})
        if wait := max(0, 1 / rate - (time.monotonic() - start)):
            time.sleep(wait)
    return {
        "source_rev": REVISION,
        "snapshot_sha256": SNAPSHOT,
        "template": template,
        **({"scope": "all_readable"} if all_readable else {}),
        **({"placeholder": PLACEHOLDER} if missing else {}),
        "tool": "facts",
        "retrieval": "local",
        "protocols": ["http", "mcp"],
        "total": counts.total(),
        "pages": len(pages),
        "passed": counts[expected],
        "counts": dict(sorted(counts.items())),
        "other": misses,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    pair = parser.add_mutually_exclusive_group()
    pair.add_argument("--adjacent", action="store_true", help="Ask for two printed fields at a time")
    pair.add_argument("--separate", action="store_true", help="Ask the same pairs in two sentences")
    pair.add_argument("--missing", action="store_true", help="Ask for a printed and an absent field")
    parser.add_argument(
        "--all-readable",
        action="store_true",
        help="Omit collection filters and require local retrieval",
    )
    parser.add_argument(
        "--pairs-per-second", type=int, choices=range(1, 41), default=30, metavar="1-40"
    )
    args = parser.parse_args()
    try:
        cases = corpus(args.bundle, check_placeholder=args.missing)
    except (HTTPException, ValueError, OSError, TypeError):
        print(json.dumps({"error": "invalid_source_bundle"}))
        return 2
    evaluator = evaluate
    if args.adjacent or args.separate or args.missing:
        evaluator = partial(
            adjacent, template=ADJACENT if args.adjacent else SEPARATE, missing=args.missing
        )
    return run(
        lambda client, _: evaluator(
            client, cases, args.pairs_per_second, all_readable=args.all_readable
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
