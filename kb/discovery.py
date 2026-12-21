"""Find a product by its description before looking for a requested property.

Only the original question and a bounded set of authorized public descriptions
are assessed. A model can select among these locations; it cannot name a SKU.
"""

from __future__ import annotations

import re

from . import knowledge, ranking, titles

MAX_PRODUCTS = 8
MIN_IDENTIFICATION = 0.86
MIN_UNIQUE = 0.75
MIN_MARGIN = 0.25
_DESCRIPTIVE = re.compile(
    r"描述|介绍|概述|产品特性|主要功能|特点|功能特点|产品简介|description|features|overview",
    re.IGNORECASE,
)
_SKU = re.compile(r"[a-z]\d{3}(?:-[a-z0-9]+)*", re.ASCII | re.IGNORECASE)
_GENERIC = re.compile(
    r"是什么|是什么型号|电压|重量|产品|尺寸|多少|几克|功耗|电流|电池|有多|包装|单元|模块|传感器|芯片|使用|工作|这个|那个|\b(?:unit|module|sensor|weight|size|what|chip|with|the|this|that|using|current|voltage|how|much|many)\b",
    re.IGNORECASE | re.ASCII,
)


def applies(ctx, mode, rt):
    return bool(
        mode == "search"
        and rt.settings.judge
        and not ctx["scoped"]
        and len(ctx["rest"].strip()) >= 7
        and not ctx["api_scope"]
        and not ctx["family"]
        and any(a["collection"] == "products-docs" for a in ctx["scope"].values())
    )


def descriptions(idx, scope, rest, unknown):
    """A question's component number is a constraint, never an inferred device ID."""
    products = {
        sid: a for sid, a in scope.items() if a["collection"] == "products-docs" and a.get("product")
    }
    if not products or any(_SKU.fullmatch(t) for t in unknown):
        return []
    terms = knowledge._terms(_GENERIC.sub(" ", rest))
    if not knowledge._tokens(terms):
        return []

    def relevant(hit, owner):
        return (
            bool(_DESCRIPTIVE.search(hit["heading"]))
            and not knowledge._REVIEW_SKIP.search(hit["heading"])
            and bool(titles.body(hit["snippet"], True).strip())
            and titles.public_text(hit["snippet"])
        )

    matches, _ = knowledge._passages(idx, products, terms, 128, required=unknown, support=relevant)
    candidates = {}
    for row in matches:
        target = row["product"]
        if target in candidates:
            continue
        candidate = ranking.Candidate(row)
        if len(candidate.text) > 600 or not titles.public_text(candidate.text):
            continue
        candidates[target] = candidate
        if len(candidates) >= MAX_PRODUCTS:
            break
    return list(candidates.values())


def resolve(candidates, answer):
    """Require unique identity as well as a positive decision for this particular excerpt."""
    ranked = sorted(zip(candidates, answer.scores, strict=True), key=lambda p: -p[1])
    best, score = ranked[0]
    next_score = ranked[1][1] if len(ranked) > 1 else 0
    if score >= MIN_IDENTIFICATION and score - next_score >= MIN_MARGIN and answer.enough >= MIN_UNIQUE:
        row = best.row
        row.update(review_required=True)
        row.setdefault("scores", {})["jev"] = score
        return best, []
    return None, [c.row["product"] for c, s in ranked if s >= 0.45]
