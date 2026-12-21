"""Frozen bilingual two-specification benchmark. Prints aggregates only.

    python -m benchmarks.check_pairs <products-v1 bundle>
    python -m benchmarks.check_pairs <bundle> --live --retrieval local [--tool facts]

The default is offline provenance validation. Live mode uses the read-only
test identity in BASE_URL / KB_TOKEN_FILE (optional KB_CA_FILE). For each
protocol an exact hit needs one cited row per available specification and a
byte-faithful read of each normalized Markdown line, without extra results.
A partial question also requires insufficient_evidence. Joint passes require
identical payloads across HTTP and MCP. A secondary display metric permits
the parser's whitespace and <br> presentation only in the passage snippet.
Both require the exact original line on readback. The original strict
score still determines the exit code. Scores measure retrieval only.
Model-ranked excerpts remain subject to review. Exit 1 for any miss, 2 on
invalid input or setup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import Failure, checked, citation_source, client, metadata
from kb.db import canonical, digest
from kb.importer import read_local
from ops.product_sync import COLLECTION, LIMIT, Bundle, Page, _bytes

FROZEN = "19ad9fba8aa1b71c32a8083080c885a9e0760d3d9a564cfbbd80ffcf8c716bbe"
QUESTIONS = Path(__file__).with_name("evidence-pairs.json")


@dataclass(frozen=True)
class Case:
    page: Page
    source: str
    kind: str
    lang: str
    q: str
    evidence: dict[int, dict]


def _case(page, source, entry):
    # Read the two-column Markdown independently of the indexed fact parser.
    evidence = {item["line"]: item for item in entry["evidence"]}
    partial = entry["kind"] == "partial"
    if (
        page.product != entry["product"]
        or page.sku != entry["sku"]
        or page.product not in entry["q"]
        or len(evidence) != len(entry["evidence"])
        or len(evidence) != (1 if partial else 2)
        or ("missing" in entry) != partial
    ):
        raise ValueError("Inconsistent pair")
    specs = False
    seen = set()
    for number, line in enumerate(source.split("\n"), 1):
        if line.lstrip().startswith("#"):
            specs = line.strip() == "## 规格参数"
        if number not in evidence:
            continue
        cell = evidence[number]
        fields = [s.strip() for s in line.strip().split("|")]
        if (
            not specs
            or fields != ["", cell["label"], cell["value"], ""]
            or not cell["value"]
            or cell.get("focus", cell["value"]) not in cell["value"]
        ):
            raise ValueError("Wrong evidence")
        seen.add(number)
    if seen != evidence.keys():
        raise ValueError("Missing source line")
    if partial:
        # Absences were reviewed on the entire frozen page. The cues guard
        # against accidentally changing this page or the intended condition.
        missing = entry["missing"]
        text = "".join(source.casefold().split())
        if (
            not missing["field"]
            or not missing["cues"]
            or any("".join(cue.casefold().split()) in text for cue in missing["cues"])
        ):
            raise ValueError("Unexpected evidence for missing item")
    return Case(page, source, entry["kind"], entry["lang"], entry["q"], evidence)


def corpus(folder):
    raw = QUESTIONS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != FROZEN:
        raise ValueError("Question set changed")
    fixture = json.loads(raw)
    bundle = Bundle.model_validate_json(read_local(folder, "products.json", LIMIT))
    signature = sorted((p.product, p.sku, p.path, p.sha256) for p in bundle.pages)
    if (
        len(signature) != 661
        or bundle.target != fixture["target"]
        or digest(canonical(signature)) != fixture["snapshot_sha256"]
    ):
        raise ValueError("Wrong product snapshot")
    selected = {(q["product"], q["sku"]): q for q in fixture["cases"]}
    cases = []
    for page in bundle.pages:
        data = _bytes(folder, page, LIMIT)
        if entry := selected.pop((page.product, page.sku), None):
            source = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            cases.append(_case(page, source, entry))
    if (
        selected
        or len({case.page.product for case in cases}) != 28
        or len({case.q for case in cases}) != 28
        or Counter(c.kind for c in cases) != {"complete": 12, "conditions": 8, "partial": 8}
        or Counter(c.lang for c in cases) != {"zh": 16, "en": 12}
    ):
        raise ValueError("Incomplete pair coverage")
    return fixture["target"], cases


def _plain(value):
    return " ".join(re.sub(r"<br\s*/?>", " / ", value, flags=re.IGNORECASE).split())


def _matches(row, cell, raw):
    if "matched_condition" in row:
        condition = row["matched_condition"]
        if (
            not condition
            or condition not in _plain(cell["value"])
            or ("focus" in cell and condition != _plain(cell["focus"]))
        ):
            return False
    if row["type"] == "passage":
        return row["snippet"].strip() == raw.strip()
    value = _plain(cell["value"])
    return (
        row["type"] == "fact"
        and row["origin"] == "spec"
        and row["citation"]["column"] == 2
        and row["attribute"] == cell["label"]
        and row["value"] == value
        and row["snippet"] == cell["label"] + " | " + value
    )


def _location(cite, page, revision):
    # citation_source validates the immutable identifiers and a single line.
    source = citation_source(cite)
    if (
        cite["collection"] != COLLECTION
        or cite["source_rev"] != revision
        or cite["sha256"] != page.sha256
        or cite["sku"] != page.sku
    ):
        raise ValueError("Wrong citation")
    return {key: source[key] for key in ("doc_id", "revision", "asset_id")}


def _read(http, mcp, ref, line, limit):
    if mcp:
        return metadata(http, True, "read", {**ref, "line": line, "limit": limit})
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    params = {"asset_id": ref["asset_id"], "line": line, "limit": limit}
    return checked(http.get(path, params=params)).json()


def probe(http, case, revision, tool, retrieval, mcp):
    query = {"q": case.q, "collections": [COLLECTION], "retrieval": retrieval}
    if mcp:
        body = metadata(http, True, tool, query)
    else:
        body = checked(http.post("/api/v1/" + tool, json=query)).json()
    trace = [digest(canonical(body))]
    rows = body["results"]
    if not isinstance(rows, list) or type(body["total"]) is not int or body["total"] < len(rows):
        raise ValueError("Invalid result count")
    lines = case.source.split("\n")
    seen = set()
    displayed = set()
    ref = None
    for row in rows:
        cite = row["citation"]
        number = cite["line_start"]
        if (
            number not in case.evidence
            or number in seen
            or row["product"] != case.page.product
            or row["sku"] != case.page.sku
        ):
            continue
        raw = lines[number - 1]
        strict = _matches(row, case.evidence[number], raw)
        if not strict and (
            row["type"] != "passage"
            or number in displayed
            or not _matches(row, case.evidence[number], _plain(raw))
        ):
            continue
        pointer = _location(cite, case.page, revision)
        if ref and ref != pointer:
            raise ValueError("Mixed revisions")
        ref = pointer
        result = _read(http, mcp, ref, number, len(raw))
        trace.append(digest(canonical(result)))
        if (
            _location(result["citation"], case.page, revision) != ref
            or result["citation"]["line_start"] != number
            or result["text"] != raw
            or result["total"] != len(case.source)
            or result["offset"] != sum(len(t) + 1 for t in lines[: number - 1])
        ):
            raise ValueError("Mismatched readback")
        displayed.add(number)
        if strict:
            seen.add(number)

    partial = case.kind == "partial"
    expected = "insufficient_evidence" if partial else "found"
    policy = body.get("retrieval", {})
    flags = {
        "wrong_route": policy.get("requested") != retrieval
        or (
            retrieval == "local"
            and (policy.get("route") != "local" or policy.get("embedding") or policy.get("judge"))
        ),
        "degraded": bool(body.get("degraded")),
        "wrong_outcome": body["outcome"] != expected,
        "missing_lines": len(seen) != len(case.evidence),
        "extra_results": len(seen) != body["total"],
    }
    counts = Counter({name: 1 for name, failed in flags.items() if failed})
    counts.update(
        passed=int(not counts),
        verified_lines=len(seen),
        display_verified_lines=len(displayed),
        display_passed=int(
            not (flags["wrong_route"] or flags["degraded"] or flags["wrong_outcome"])
            and len(displayed) == len(case.evidence) == body["total"]
        ),
        with_judge=int(policy.get("judge") is True),
        with_embedding=int(policy.get("embedding") is True),
        partial_claimed_found=int(partial and body["outcome"] == "found"),
        review_required=int(any(row.get("review_required") for row in rows)),
    )
    return trace, counts


def evaluate(http, cases, revision, tool, retrieval):
    stats = {k: Counter(passed=0, verified_lines=0) for k in ("http", "mcp")}
    passed = parity = display_passed = 0
    by_kind, by_language = Counter(), Counter()
    for case in cases:
        traces = []
        for name, counts in stats.items():
            try:
                trace, result = probe(http, case, revision, tool, retrieval, name == "mcp")
            except (httpx.HTTPError, Failure):
                counts.update(request_or_citation_error=1)
            except (AttributeError, LookupError, TypeError, ValueError):
                counts.update(invalid_response_or_source=1)
            else:
                counts.update(result)
                traces.append((trace, result["passed"], result["display_passed"]))
        if len(traces) == 2 and traces[0] == traces[1]:
            parity += 1
            display_passed += traces[0][2]
            if traces[0][1]:
                passed += 1
                by_kind[case.kind] += 1
                by_language[case.lang] += 1
    return {
        "tool": tool,
        "retrieval": retrieval,
        "passed": passed,
        "display_passed": display_passed,
        "protocol_parity": parity,
        "protocols": stats,
        "passed_by_kind": by_kind,
        "passed_by_language": by_language,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--retrieval", choices=("local", "auto"))
    parser.add_argument("--tool", choices=("search", "facts"), default="search")
    args = parser.parse_args(argv)
    if args.live != bool(args.retrieval):
        parser.error("Use --live and --retrieval together")
    try:
        revision, cases = corpus(args.bundle)
    except (HTTPException, ValueError, OSError, LookupError, TypeError):
        print(json.dumps({"error": "invalid_pair_fixture_or_bundle"}))
        return 2
    summary = {
        "mode": "live" if args.live else "offline",
        "source_rev": revision,
        "source_pages": 661,
        "question_sha256": FROZEN,
        "total": len(cases),
        "series": len({c.page.series for c in cases}),
        "target_lines": sum(len(c.evidence) for c in cases),
        "by_kind": Counter(c.kind for c in cases),
        "by_language": Counter(c.lang for c in cases),
    }
    if args.live:
        try:
            with client() as http:
                summary.update(evaluate(http, cases, revision, args.tool, args.retrieval))
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, KeyError):
            print(json.dumps({"error": "invalid_test_client"}))
            return 2
    print(json.dumps(summary, sort_keys=True))
    return int(args.live and summary["passed"] != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
