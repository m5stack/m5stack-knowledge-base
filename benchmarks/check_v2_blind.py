"""Replay a frozen panel of 92 questions on 96 previously untargeted product pages.

    python -m benchmarks.check_v2_blind --verify-git ../nuxt-m5-docs
    python -m benchmarks.check_v2_blind --loopback ../nuxt-m5-docs --read-back
    python -m benchmarks.check_v2_blind --live --read-back [--retrieval local]

Live runs use BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE. Use a principal
limited to search on products-docs (and text.read there for --read-back). Use an
unconfigured shell for loopback. It stages all 661 public pages in a fresh store.
By default the server chooses its strategy. Only q, limit and an optional explicit
retrieval mode go to search. No questions, cases, responses or URLs are logged.

The first N results must cover a complete set of N source coordinates, in any
order. A single self-contained passage can be an approved alternative to a pair.
The stricter single-result count, top-ten recovery, structured results, review
flags and wrong products are separate. These are retrieval metrics, not generated
answer accuracy. Negative controls require indexed data and an explicit decision.
Raw HTTP and unwrapped MCP results must agree including scores. Optional read-back
also verifies the exact source line via both interfaces for paired top-ten hits.
Exit 1 means misses or protocol failures, 2 means setup or source failure.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import httpx

from kb.access import Policy, bootstrap, issue
from kb.client.fetch_original import ID
from kb.db import Store, transaction
from kb.importer import sync
from kb.worker import run as work

from . import check_semantic as scoring
from .check_facts import run as run_service
from .check_held_out import require, sha, stage
from .replay_files import Difference, service

FIXTURE = Path(__file__).with_name("products-v2-blind.json")
LOCK = "72e6b6fa81aafa751ec43ae1bd4d77ddcffd796fb7890c31767721c7b18fc4df"
ERRORS = (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError)
DIMENSIONS = ("expect", "group", "anchor", "language")


def load(path=FIXTURE):
    raw = path.read_bytes()
    require(sha(raw) == LOCK)
    return json.loads(raw)


def _sets(case):
    return (case["evidence"], *case.get("alternatives", ()))


def _visible(value):
    return " ".join(re.sub(r"<br\s*/?>", " / ", value, flags=re.IGNORECASE).split())


def _compact(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def _verify(data, plan, root):
    """Check all approved targets, distractors, body anchors and absent-condition controls."""
    entries = {s.path: s for s in plan.entries}
    pages = {path: (root / path).read_bytes().decode("utf-8-sig") for path in entries}
    corpus = {path: _compact(page) for path, page in pages.items()}
    checked = 0
    targets = set()
    for case in data["cases"]:
        for group in _sets(case):
            for e in group:
                path = e["path"]
                source = entries[path]
                require(source.sha256 == e["sha256"])
                require(all(source.metadata[k] == e[k] for k in ("product", "sku", "series")))
                lines = pages[path].splitlines()
                require(re.sub(r"<!--.*?-->", "", lines[0]).strip() == "# " + e["title"])
                require(lines[e["section_line"] - 1] == "## " + e["section"])
                line = lines[e["line"] - 1]
                require(len(line) == e["line_chars"] and sha(line) == e["line_sha256"])
                if "attribute" in e:
                    fields = line.split("|")
                    require(len(fields) == 4 and fields[1].strip() == e["attribute"])
                    cell = fields[e["column"]].strip()
                    require(sha(cell) == e["raw_cell_sha256"])
                    line = _visible(cell)
                    require(sha(line) == e["visible_cell_sha256"])
                require(all(scoring._contains(line, key) for key in e["key_values"]))
                targets.add(path)
                checked += 1
        primary = case["evidence"][0]["path"]
        if case["expect"] == "insufficient_evidence":
            require(not re.search(case["absence_pattern"], pages[primary], re.IGNORECASE))
        if case["anchor"] == "description":
            loc = case["locator"]
            line = pages[primary].splitlines()[loc["line"] - 1]
            require(all(term in line for term in loc["phrases"]))
            # Uniqueness of the documented phrases in this snapshot only.
            terms = list(map(_compact, loc["phrases"]))
            require([k for k, page in corpus.items() if all(t in page for t in terms)] == [primary])
    counts = data["counts"]
    require(len(targets) == counts["products"] and checked == counts["evidence"])
    return dict(fixture_sha256=LOCK, source_rev=data["source_rev"], corpus=len(pages), **counts)


def _match(data, e, row):
    label = scoring._classify(data, e, row)
    if label not in ("fact", "passage"):
        return label
    cite = row["citation"]
    if not all(ID.fullmatch(cite[k]) for k in ("doc_id", "asset_id")):
        return "wrong_source"
    if "attribute" in e:
        # A single correct number in a modified cell is insufficient.
        if label == "fact":
            value = row["value"]
        else:
            lines = row["snippet"].splitlines()
            if len(lines) != cite["line_end"] - cite["line_start"] + 1:
                return "wrong_line"
            cell = lines[e["line"] - cite["line_start"]].strip().strip("|").split("|")
            if len(cell) != 2 or cell[0].strip() != e["attribute"]:
                return "wrong_cell"
            value = cell[1]
        if sha(_visible(value)) != e["visible_cell_sha256"]:
            return "wrong_cell"
    return label


def _matches(data, case, rows):
    """Keep each complete approved set separate, including its all-fact recovery."""
    for group in _sets(case):
        matrix = [[_match(data, e, row) for row in rows] for e in group]
        for accepted in (("fact", "passage"), ("fact",)):
            options = [[i for i, v in enumerate(row, 1) if v in accepted] for row in matrix]
            ranks = scoring._cover(options, rows)
            if not ranks:
                continue
            matches = [(e, rows[i - 1]) for e, i in zip(group, ranks, strict=True)]
            if case["expect"] in scoring.POSITIVE:
                refs = {
                    tuple(row["citation"][k] for k in ("doc_id", "revision", "asset_id"))
                    for _, row in matches
                }
                if len(refs) != 1:
                    continue
            yield max(ranks), matches
            if all(r["type"] == "fact" for _, r in matches):
                break


def assess(data, case, response):
    """Return only integer counters and transient references for the optional read check."""
    positive = case["expect"] in scoring.POSITIVE
    clarify = case["expect"] == "clarify"
    evidence = case["evidence"]
    products = {e["product"] for e in evidence}
    skus = {e["sku"] for e in evidence}
    valid = scoring._valid(response)
    body = response if valid else {}
    scope = body.get("resolved_filters", {})
    status = body.get("index_status")
    total = body.get("total")
    rows = body.get("results", [])[: scoring.LIMIT]
    ready = status.get("ready") if isinstance(status, dict) else None
    usable = (
        valid
        and not body.get("degraded")
        and type(total) is int
        and total >= len(rows)
        and type(ready) is int
        and ready >= len(products)
        and len(body["results"]) <= scoring.LIMIT
        and isinstance(scope, dict)
        and ("product" not in scope or products == {scope["product"]})
        and ("sku" not in scope or skus == {scope["sku"]})
    )
    wrong = [all(scoring._classify(data, e, row) == "wrong_model" for e in evidence) for row in rows]
    swap = (
        case["group"] == "packaging"
        and bool(rows)
        and any(
            _match(data, other["evidence"][0], rows[0]) in ("fact", "passage")
            for other in data["cases"]
            if other["group"] == "packaging"
            and other["id"] != case["id"]
            and other["evidence"][0]["path"] == evidence[0]["path"]
        )
    )
    found = body.get("outcome") == "found"
    hits = list(_matches(data, case, rows)) if usable and (found or clarify) else []
    first = [(n, m) for n, m in hits if n <= len(m)]
    confirmed = [(n, m) for n, m in first if all(r.get("review_required") is not True for _, r in m)]
    selected = min(confirmed or first or hits, key=lambda pair: pair[0], default=(0, []))[1]
    abstained = (
        usable
        and not positive
        and not clarify
        and body.get("outcome") == "insufficient_evidence"
        and total == 0
        and (scope.get("product") in products or scope.get("sku") in skus)
    )
    # An optional list of alternatives must match the actual unresolved family.
    # Empty clarification responses still need explicit wording and a ready index.
    clarified = (
        usable
        and clarify
        and body.get("outcome") == "ambiguous"
        and bool(scoring._text(body.get("clarification")))
        and all(
            isinstance(names, list) and len(names) == len(products) and set(names) == products
            for names in (body.get("candidate_products"), scope.get("products"))
            if names is not None
        )
        and total == len(rows)
        and (
            not rows
            or (
                bool(hits)
                and all(any(_match(data, e, r) in ("fact", "passage") for e in evidence) for r in rows)
            )
        )
    )
    complete = positive and found and bool(first)
    structured = [m for n, m in hits if all(r["type"] == "fact" for _, r in m)]
    counts = Counter(
        total=1,
        positive=positive,
        negative=not positive,
        missing=not (positive or clarify),
        variant=clarify,
        passed=complete or clarified or abstained,
        first_hit=positive
        and found
        and usable
        and bool(rows)
        and any(
            _match(data, e, rows[0]) in ("fact", "passage") for group in _sets(case) for e in group
        ),
        single_result_complete=positive and found and any(n == 1 for n, m in first),
        first_complete=complete,
        top10_complete=positive and found and bool(hits),
        structured_first=complete and any(all(r["type"] == "fact" for _, r in m) for n, m in first),
        structured_top10=positive and found and bool(structured),
        first_requires_review=complete and not confirmed,
        correct_abstentions=abstained,
        correct_clarifications=clarified,
        correct_negative=clarified or abstained,
        negative_found=not positive and found,
        wrong_model_first=bool(wrong) and wrong[0],
        wrong_model_top10=any(wrong),
        packaging_swap_first=swap,
        request_errors=not valid,
        degraded=bool(body.get("degraded")),
    )
    return counts, selected if (positive and found) or clarified else []


def _rpc(client, number, name, args):
    packet = (
        client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": number,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        )
        .raise_for_status()
        .json()
    )
    require(packet["jsonrpc"] == "2.0" and "error" not in packet)
    require(type(packet["id"]) is int and packet["id"] == number)
    result = packet["result"]
    require(result["isError"] is False)
    body = result["structuredContent"]
    require(scoring._same(json.loads(result["content"][0]["text"]), body))
    return body


def _read(client, number, data, e, row):
    cite = row["citation"]
    ref = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
    params = {"line": e["line"], "limit": e["line_chars"]}
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    left = client.get(path, params={**params, "asset_id": ref["asset_id"]}).raise_for_status().json()
    right = _rpc(client, number, "read", {**ref, **params})
    expect = {
        **ref,
        "source_rev": data["source_rev"],
        "collection": data["collection"],
        "line_start": e["line"],
        "line_end": e["line"],
        "sha256": e["sha256"],
        "sku": e["sku"],
    }
    require(scoring._same(left, right))
    require(scoring._same({key: left["citation"][key] for key in expect}, expect))
    require(sha(left["text"]) == e["line_sha256"])


def _request(client, number, data, case, args, protocol):
    try:
        if protocol == "http":
            body = client.post("/api/v1/search", json=args).raise_for_status().json()
        else:
            body = _rpc(client, number, "search", args)
        require(scoring._valid(body))
        counts, selected = assess(data, case, body)
        return body, counts, selected
    except ERRORS:
        counts, _ = assess(data, case, None)
        return None, counts, []


def evaluate(client, data, *, retrieval=None, read_back=False):
    """Keep paired full responses in memory only for the duration of a question."""
    http, mcp, paired = Counter(), Counter(), Counter()
    groups = {key: {} for key in DIMENSIONS}
    reads = Counter(checked=0, matched=0)
    for number, case in enumerate(data["cases"], 1):
        args = {"q": case["q"], "limit": scoring.LIMIT}
        if retrieval:
            args["retrieval"] = retrieval
        left, one, hits = _request(client, number, data, case, args, "http")
        right, two, _ = _request(client, number, data, case, args, "mcp")
        http.update(one)
        mcp.update(two)
        same = left is not None and scoring._same(left, right)
        failed = 0
        if same and read_back:
            for e, row in hits:
                reads["checked"] += 1
                try:
                    _read(client, len(data["cases"]) + reads["checked"], data, e, row)
                    reads["matched"] += 1
                except ERRORS:
                    failed += 1
        # Paired successes require full equality. Count wrong-product exposure
        # on either route even if its counterpart was unavailable.
        joint = Counter({k: min(one[k], two[k]) if same and not failed else 0 for k in one})
        for key in (
            "total",
            "positive",
            "negative",
            "missing",
            "variant",
            "wrong_model_first",
            "wrong_model_top10",
            "packaging_swap_first",
            "negative_found",
            "degraded",
            "request_errors",
        ):
            joint[key] = max(one[key], two[key])
        joint.update(parity=int(same), read_failures=failed)
        paired.update(joint)
        for dim in DIMENSIONS:
            groups[dim].setdefault(case[dim], Counter()).update(joint)
    return {
        "fixture_sha256": LOCK,
        "source_rev": data["source_rev"],
        "retrieval": retrieval or "default",
        "read_back": dict(reads) if read_back else None,
        "total": paired["total"],
        "passed": paired["passed"],
        "parity": paired["parity"],
        "request_errors": http["request_errors"] + mcp["request_errors"],
        "http": http,
        "mcp": mcp,
        "paired": paired,
        **{f"by_{dim}": entries for dim, entries in groups.items()},
    }


def offline(docs, *, verify_only=False, **options):
    data = load()
    with tempfile.TemporaryDirectory(prefix="v2-blind-") as tmp:
        root = Path(tmp)
        pages = root / "pages"
        plan = stage(docs, pages, {**data, "sources": {}})
        verified = _verify(data, plan, pages)
        if verify_only:
            return verified
        store = Store(root / "state")
        bootstrap(store)
        imported = sync(store, plan, pages)
        require(imported["changed"] == 661 and work(store, once=True) == {"ready": 661})
        collection = [data["collection"]]
        policy = Policy(name="v2-blind", scopes=["search"], search_collections=collection)
        if options.get("read_back"):
            policy = Policy(
                name="v2-blind",
                scopes=["search", "text.read"],
                search_collections=collection,
                text_collections=collection,
            )
        with store.connect() as db, transaction(db):
            reader = issue(db, policy, actor="local")
        with service(store, live=True) as client:
            client.headers["Authorization"] = "Bearer " + reader["token"]
            result = evaluate(client, data, **options)
        return {**result, "corpus_ready": imported["registered"], "transport": "loopback"}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--live", action="store_true")
    action.add_argument("--verify-git", type=Path, metavar="DOCS")
    action.add_argument("--loopback", type=Path, metavar="DOCS")
    parser.add_argument("--retrieval", choices=("local", "auto", "semantic"))
    parser.add_argument("--read-back", action="store_true")
    args = parser.parse_args(argv)
    options = {"retrieval": args.retrieval, "read_back": args.read_back}
    if args.live:

        def live(client, _):
            client.timeout = httpx.Timeout(90, connect=10)
            return evaluate(client, load(), **options)

        return run_service(live)
    if args.verify_git and any(options.values()):
        parser.error("--retrieval and --read-back require --live or --loopback")
    try:
        report = offline(args.verify_git or args.loopback, verify_only=bool(args.verify_git), **options)
    except (*ERRORS, OSError, subprocess.SubprocessError, Difference):
        print(json.dumps({"error": "Frozen source or loopback setup failed"}))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if args.verify_git else int(report["total"] != report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
