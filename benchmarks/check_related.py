"""Measure optional same-model source discovery without promoting leads to answers.

    python -m benchmarks.check_related --live --suite semantic [--all-related]

Use the same authentication and immutable fixtures as check_semantic. Only q
and limit=10 leave the evaluator, plus related=true on the optional request.
Each protocol decides independently. Positive evidence counts only on exact
HTTP/MCP agreement and only within one response, never by pooling two lists.
First means the first N results for N distinct required source coordinates.
Review refers to the earliest complete cover, including every related hit.
Confirmed counts ordinary covers with no review flag. Wrong-model counts
flag either protocol. A negative clue is never treated as an answer.
The passed gate remains the ordinary rubric with a valid, identical request
chain. An optional hit cannot turn an unanswered question into a pass.

--all-related runs a separate diagnostic after the ordinary workflow. Only
positive single-model searches enter that diagnostic, including answered ones.
No per-case information, queries or response text enter the report.
"""

from __future__ import annotations

import argparse
from collections import Counter

import httpx

from . import check_semantic as frozen
from .check_facts import run as run_service

_PROTOCOLS = ("http", "mcp")
_MISSING = ("insufficient_evidence", "not_found")
_EXCLUDED = {"products", "series", "attribute"}
_FACT_FIELDS = {"value", "attribute", "matched_keys"}


class _RelatedClient:
    """Use the frozen runner's envelope, RPC and duplicate-content checks."""

    def __init__(self, client):
        self.client = client

    def post(self, path, *, json, **options):
        args = json["params"]["arguments"] if path == "/mcp" else json
        if set(args) != {"q", "limit"} or args["limit"] != 10:
            raise ValueError("Unexpected search arguments")
        args["related"] = True
        return self.client.post(path, json=json, **options)


def _single(body):
    if not frozen._valid(body) or body.get("degraded") or body.get("related"):
        return False
    scope = body.get("resolved_filters")
    if not isinstance(scope, dict) or _EXCLUDED.intersection(scope):
        return False
    fields = {"product", "sku"}.intersection(scope)
    return bool(fields) and all(frozen._text(scope[key]) for key in fields)


def _can_follow(body):
    return _single(body) and body["outcome"] in _MISSING


def _related_ok(body, ordinary):
    if not frozen._valid(body) or body.get("related") is not True or body.get("degraded"):
        return False
    rows = body["results"]
    total = body.get("total", len(rows))
    if (
        body["outcome"] != ("found" if rows else "not_found")
        or type(total) is not int
        or total < len(rows)
        or len(rows) > frozen.LIMIT
        or (not rows and total)
        or _FACT_FIELDS.intersection(body)
    ):
        return False
    original = ordinary["resolved_filters"]
    scope = body.get("resolved_filters", original)
    if not isinstance(scope, dict) or _EXCLUDED.intersection(scope):
        return False
    bound = {k: v for k, v in (original | scope).items() if k in ("product", "sku")}
    if any(not frozen._text(v) or original.get(k, v) != v for k, v in bound.items()):
        return False
    return all(
        row.get("type") == "passage"
        and row.get("review_required") is True
        and not _FACT_FIELDS.intersection(row)
        and frozen._text(row.get("snippet"))
        and isinstance(row.get("citation"), dict)
        and all(row.get(k) == v for k, v in bound.items())
        for row in rows
    )


def _request(client, number, question, protocols):
    pair = {}
    for protocol in protocols:
        try:
            pair[protocol] = frozen._request(client, protocol, number, question)
        except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
            pair[protocol] = None
    return pair


def _agree(pair):
    return all(frozen._valid(pair.get(p)) for p in _PROTOCOLS) and frozen._same(
        pair["http"], pair["mcp"]
    )


def _measure(data, case, pair, traffic, *, ordinary=None):
    """Return a set of case-level signals so repeated hits count only once."""
    if not pair:
        return set(), True
    positive = case["expect"] in frozen.POSITIVE
    related = ordinary is not None
    signals = {"positive" if positive else "negative"}
    traffic["attempts"] += 1
    traffic["both"] += len(pair) == 2
    parity = _agree(pair)
    traffic["parity"] += parity
    valid = parity and (not related or _agree(ordinary))
    scores = {}
    for protocol, body in pair.items():
        traffic[protocol + "_calls"] += 1
        if not frozen._valid(body):
            traffic[protocol + "_errors"] += 1
            continue
        if (related and not _related_ok(body, ordinary[protocol])) or (
            not related and body.get("related")
        ):
            traffic[protocol + "_invalid_contract"] += 1
            valid = False
        # Surface a wrong model even if another protocol disagreed or the
        # related endpoint returned an out-of-scope row.
        scores[protocol] = frozen._assess(data, case, body)
        wrong = scores[protocol]["wrong_model_ranks"]
        if wrong:
            signals.add("wrong_model_top10")
            if 1 in wrong:
                signals.add("wrong_model_first")
    if not valid:
        return signals, False
    body = pair["http"]
    score = scores["http"]
    if related:
        traffic[body["outcome"]] += 1
    if not related and score["passed"]:
        signals.add("ordinary_pass")
    if not positive:
        if body["results"] and (related or body["outcome"] in ("ambiguous", *_MISSING)):
            signals.add("negative_with_clues")
            if any(r["passage"] or r["fact"] for r in score["ranks"]):
                signals.add("negative_with_matching_clues")
    else:
        review = related or bool(set(score["matched_ranks"]) & set(score["review_ranks"]))
        for rank in ("first", "top10"):
            if score[rank + "_complete"]:
                signals.add(rank + "_complete")
                if review:
                    signals.add(rank + "_with_review")
    return signals, True


def _summary(counts):
    confirmed = counts["top10_complete"] - counts["top10_with_review"]
    return {
        "positive_total": counts["positive"],
        "negative_total": counts["negative"],
        **{
            rank + suffix: counts[rank + suffix]
            for rank in ("first", "top10")
            for suffix in ("_complete", "_with_review")
        },
        "confirmed_first": counts["first_complete"] - counts["first_with_review"],
        "confirmed_top10": confirmed,
        "missing_source_top10": counts["positive"] - counts["top10_complete"],
        "missing_confirmation_top10": counts["positive"] - confirmed,
        "wrong_model_first": counts["wrong_model_first"],
        "wrong_model_top10": counts["wrong_model_top10"],
        "negative_with_clues": counts["negative_with_clues"],
        "negative_with_matching_clues": counts["negative_with_matching_clues"],
    }


def _traffic(*, related=False):
    return Counter(
        attempts=0,
        both=0,
        parity=0,
        http_calls=0,
        mcp_calls=0,
        http_errors=0,
        mcp_errors=0,
        http_invalid_contract=0,
        mcp_invalid_contract=0,
        **({"found": 0, "not_found": 0} if related else {}),
    )


def evaluate(client: httpx.Client, suite="semantic", *, all_related=False) -> dict:
    data = frozen.load_fixture(suite)
    total = len(data["cases"])
    primary, optional, combined = Counter(), Counter(), Counter()
    normal_calls, optional_calls = _traffic(), _traffic(related=True)
    follow = _RelatedClient(client)
    diagnostic = []
    passed = parity = 0
    for number, case in enumerate(data["cases"], 1):
        base = _request(client, number, case["q"], _PROTOCOLS)
        eligible = [p for p in _PROTOCOLS if _can_follow(base[p])]
        extra = _request(follow, number + total, case["q"], eligible)
        direct, ok = _measure(data, case, base, normal_calls)
        leads, checked = _measure(data, case, extra, optional_calls, ordinary=base)
        primary.update(direct)
        optional.update(leads)
        combined.update(direct | leads)
        passed += ok and checked and "ordinary_pass" in direct
        parity += _agree(base) and (not extra or _agree(extra))
        if all_related and case["expect"] in frozen.POSITIVE:
            diagnostic.append((number, case, base))

    report = {
        "suite": suite,
        "total": total,
        "passed": passed,
        "chain_parity": parity,
        "ordinary": {**_summary(primary), "passed": primary["ordinary_pass"], "traffic": normal_calls},
        "optional": {
            **_summary(optional),
            "traffic": optional_calls,
            "eligible_fraction": round(optional_calls["both"] / total, 6) if total else 0,
        },
        "after_optional": _summary(combined),
    }
    if all_related:
        separate, calls = Counter(), _traffic(related=True)
        for number, case, base in diagnostic:
            protocols = [p for p in _PROTOCOLS if _single(base[p])]
            pair = _request(follow, number + 2 * total, case["q"], protocols)
            signals, _ = _measure(data, case, pair, calls, ordinary=base)
            separate.update(signals)
        report["all_related"] = {**_summary(separate), "traffic": calls}
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--suite", choices=frozen.SUITES, default="semantic")
    parser.add_argument("--all-related", action="store_true")
    args = parser.parse_args(argv)
    return run_service(lambda client, _: evaluate(client, args.suite, all_related=args.all_related))


if __name__ == "__main__":
    raise SystemExit(main())
