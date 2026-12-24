"""Process-local search controls for an isolated benchmark with judge=False.

Enter once around a complete run, outside its worker pool. Never install these
process-wide patches on a serving instance. Only the ranking of reviewable
passages changes. Policy, identity, eligibility and title lookup run upstream.
"""

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from functools import partial
from unittest.mock import patch

from kb import constraints, knowledge, ranking, semantic


def _ranked(result, body, ctx, choices):
    """Use the pool order without fabricating a vote or a confidence threshold."""
    result["retrieval"].update(route="hybrid", reason="titles_only")
    if (
        semantic._protected_answer(ctx, result)
        or body.attribute
        or ctx["literal"]
        or result["outcome"] in ("ambiguous", "conflict")
    ):
        return
    if not ctx["scoped"] and (ctx["keys"] or ctx["unknown"] or semantic._MEASURE.search(ctx["rest"])):
        # There is no identity judge to bind a description to a measured product.
        return
    missing = constraints.missing_fields(ctx, result)
    checks = constraints.requirements(ctx, missing=missing)
    requires = semantic._requires(ctx)
    coverage = result.get("coverage", {})
    if (
        coverage.get("unindexed_products")
        or (missing and not checks)
        or (result["outcome"] == "insufficient_evidence" and not checks and not requires)
    ):
        return

    ranked = []
    for candidate in choices:
        row = candidate.row
        if requires and not requires(
            " ".join(row.get(k) or "" for k in ("heading", "table_header", "snippet"))
        ):
            continue
        if checks and not any(check(row) for check in checks):
            continue
        lead = deepcopy(row)
        lead["review_required"] = True
        candidate.annotate(lead)
        ranked.append(lead)
    if not ranked:
        return

    products = result["resolved_filters"].get("products")
    owners = {r["product"] for r in ranked}
    if not all(owners) or (set(products) != owners if products else len(owners) != 1):
        return
    # Keep existing cell references. Do not manufacture new matched keys, or
    # count the original reading twice when a second value shares its cell.
    known = [r for r in result["results"] if r["type"] == "fact" or r.get("matched_keys")]
    if known and not missing:
        return
    first, duplicates = knowledge._partition_fields(deepcopy(known), ctx["keys"])
    bound = {ranking.location(r): r for r in first + duplicates if r["type"] == "fact"}
    additional = []
    sources = []
    for row in ranked:
        fact = bound.get(ranking.location(row))
        if fact and semantic._same_cell(fact, row):
            sources.append((fact, row))
            fact["review_required"] = True
            if "table_header" in row:
                fact["table_header"] = row["table_header"]
        else:
            sources.append((row, row))
            additional.append(row)

    # Enforce every required observation for every named product on the
    # visible page, without promoting a lower-ranked row into the top K.
    page = (first + additional + duplicates)[: body.limit]
    for product in owners:
        evidence = [r for shown, r in sources if r["product"] == product and shown in page]
        if not evidence or any(not any(check(r) for r in evidence) for check in checks):
            return
    if "coverage" in result:
        result["structured_coverage"] = result.pop("coverage")
    prior = result["total"] if known and len(known) == len(result["results"]) else len(known)
    result.update(results=page, total=prior + len(additional), outcome="found")


@contextmanager
def controls(strategy):
    """Use the same authorized candidate budget for title and fused ranking."""
    if strategy not in ("vector", "hybrid"):
        raise ValueError("Expected vector or hybrid")
    with ExitStack() as stack:
        if strategy == "vector":
            stack.enter_context(patch.object(ranking, "pool", partial(ranking.pool, title_only=True)))
        stack.enter_context(patch.object(semantic, "_unjudged", _ranked))
        yield
