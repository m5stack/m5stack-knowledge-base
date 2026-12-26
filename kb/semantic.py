"""Optional semantic routing after authorization, never before local scope resolution."""

from __future__ import annotations

import re
import sqlite3
import time
from copy import copy

from . import (
    constraints,
    discovery,
    handbook_terms,
    knowledge,
    portal,
    ranking,
    technical,
    titles,
    uiflow_judge,
    vectors,
)
from .db import generation
from .models import MAX_CANDIDATES, MAX_QUERY, Unavailable
from .originals import verified_bytes
from .parsers import _cells
from .parsers_facts import has_duration

SUPPORT = 0.78
COVERAGE = 0.80
_MODE = re.compile(r"档|挡|模式|状态|档位|\b(?:mode|setting|level)\b", re.IGNORECASE)
_MEASURE = re.compile(
    r"几|多少|多[长大重远厚快高宽]|数值|how (?:many|much)|value|actual", re.IGNORECASE
)
_PRIVATE = {"author", "doc_date", "path", "path_in_repo", "commit", "repo", "doc_id", "asset_id"}
_SPECIAL = re.compile(r"\b[a-z_]+\.[a-z_]+\b|(?<!\w)[A-Z][A-Z0-9]+_[A-Z0-9_]+(?!\w)", re.ASCII)


def _requires(ctx):
    """Check only hard evidence requirements, never infer a value from the unit."""
    keys = ctx["keys"]
    if keys == ["runtime"]:
        return lambda text: has_duration(text) and technical.supports_runtime(ctx["rest"], text)
    if (
        len(keys) == 1
        and keys[0] in constraints.CURRENT_KEYS
        and (points := technical.points(ctx["rest"]))
    ):
        # A header may specify the voltage for an entire table. An unrelated
        # line mentioning the desired voltage must not qualify a current row.
        return lambda text: points.issubset(technical.points(text))
    return None


def _missing_measurement(idx, scoped, ctx, result):
    """Avoid a paid query if one complete scoped source has no possible measurement."""
    if (
        not ctx["scoped"]
        or len(scoped) != 1
        or result["outcome"] != "insufficient_evidence"
        or result["results"]
        or not (requires := _requires(ctx))
    ):
        return False
    row = idx.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=? AND length(text)<=131072",
        (next(iter(scoped)), knowledge.PARSER_VERSION),
    ).fetchone()
    return bool(row and not requires(row[0]))


def local(requested, reason):
    return {
        "requested": requested,
        "route": "local",
        "reason": reason,
        "embedding": False,
        "judge": False,
    }


def _protected_answer(ctx, result):
    """Typed answers keep their original order, conditions and conflict checks."""
    if result["outcome"] != "found" or not ctx["scoped"] or not result["results"]:
        return False
    return all(r["type"] == "fact" or r.get("matched_keys") for r in result["results"])


def _policy(rt, ctx, result, body, mode):
    if body.retrieval == "local":
        return "requested"
    if not rt or not rt.settings.enabled:
        return "disabled"
    if (
        not ctx
        or not ctx.get("scope")
        or body.include_history
        or body.attribute
        or getattr(body, "related", False)
    ):
        return "scope"
    if body.collections and not set(body.collections) <= rt.settings.collections:
        return "scope"
    if _PRIVATE.intersection(body.filters) or result.get("degraded"):
        return "scope"
    if (
        ctx["family"]
        or ctx.get("ask_condition")
        or result["outcome"] in ("conflict", "ambiguous")
        or result.get("clarification")
    ):
        return "clarification"
    if (
        "series" in result["resolved_filters"]
        or len(result["resolved_filters"].get("products", [])) > 3
    ):
        return "multiple_products"
    rest = ctx["rest"].strip()
    if (
        not rest
        or not body.q
        or portal.local_request(body.q)
        or handbook_terms.private(body.q)
        or portal.tool_name(body.q)
        or len(body.q) > MAX_QUERY
        or not titles.public_text(body.q)
        or not titles.public_text(rest)
    ):
        return "input_policy"
    # An unqualified mass or a related paragraph cannot fill a missing
    # assembly condition. Preserve separate gross-weight evidence and gaps.
    if ctx.get("assembly"):
        return "structured"
    if ctx.get("method_gap"):
        if (
            (body.retrieval != "semantic" and rt.settings.strategy == "legacy")
            or not rt.settings.judge
            or mode != "search"
            or body.filters
            or result["outcome"] != "insufficient_evidence"
            or result["results"]
        ):
            return "scope"
        return None
    if mode == "facts" and (body.retrieval != "semantic" or not result["results"]):
        return "structured"
    if ctx["unresolved"] and not ctx["scoped"] and not discovery.applies(ctx, mode, rt):
        return "identifier"
    if body.retrieval == "auto":
        if ctx["api_scope"] or _SPECIAL.search(rest):
            return "identifier"
        if (
            ctx.get("raw_count")
            and result["outcome"] == "found"
            and len(result["results"]) == 1
            and result["results"][0].get("review_required")
        ):
            return "structured"
        if _protected_answer(ctx, result):
            return "structured"
        # A vote cannot replace a literal cell in _change.
        if rt.settings.strategy != "legacy" and ctx["scoped"] and ctx["literal"]:
            return "structured"
        if not ctx["scoped"] and (len(rest) < 6 or not re.search(r"[\u3400-\u9fff]|\s", rest)):
            return "keyword"
    return None


def _eligible(db, ctx, rt, result):
    authorized = vectors.allowed_sources(db, rt.settings)
    scoped = {sid: a for sid, a in ctx["scope"].items() if vectors.eligible(a, authorized)}
    if not scoped or any(r["citation"]["asset_id"] not in scoped for r in result["results"]):
        return {}
    if ctx["scoped"]:
        # A pending or hidden sibling cannot be silently replaced by a near model.
        owners = {knowledge._owner(a) for a in scoped.values()}
        requested = result["resolved_filters"].get("products")
        if (set(requested) != owners if requested else len(owners) != 1) or not all(owners):
            return {}
    return scoped


def _same_cell(fact, passage):
    """Line equality alone is not enough in a multi-column table."""
    citation = fact["citation"]
    return (
        fact.get("origin") == "spec"
        and citation.get("column") == 2
        and citation.get("header_line") == passage["citation"].get("header_line")
        and _cells(passage["snippet"]) == [fact["attribute"], fact["value"]]
    )


def _annotation(row, entries):
    if row["type"] != "fact":
        return entries.get(ranking.point(row))
    matches = [value for key, value in entries.items() if key[:3] == ranking.location(row)]
    return matches[0] if len(matches) == 1 else None


def _change(result, body, ctx, choices, decision):
    """Keep typed facts local. Scored excerpts remain leads with an explicit review boundary."""
    if _protected_answer(ctx, result) or body.attribute or ctx["literal"]:
        return "structured"
    selected = []
    requires = _requires(ctx)
    missing = constraints.missing_fields(ctx, result)
    checks = constraints.requirements(ctx, missing=missing)
    if missing and not checks:
        return "insufficient_support"
    supported = {}
    for c, value in zip(choices, decision.scores, strict=True):
        if value < SUPPORT:
            continue
        if (
            ctx["scoped"]
            and not ctx.get("procedure")
            and not constraints.supports_test_conditions(ctx["rest"], c.row)
        ):
            continue
        matches = [check for check in checks if check(c.row)]
        if checks and not matches:
            continue
        if requires:
            source = " ".join(c.row.get(k) or "" for k in ("heading", "table_header", "snippet"))
            if not requires(source):
                continue
        row = copy(c.row)
        row["review_required"] = True
        c.annotate(row, value)
        supported[ranking.point(row)] = matches
        selected.append(row)

    # In a close cluster prefer the printed specification over prose repeating
    # the same value. Keep exact local order for strongly supported ties.
    prior = {ranking.point(r): i for i, r in enumerate(result["results"])}

    def order(row):
        scores = row["scores"]
        return (
            -(
                scores["jev"]
                + 0.065 * bool(row.get("field_title"))
                + 0.035 * (prior.get(ranking.point(row)) == 0 and ctx.get("prose", False))
            ),
            -scores["rrf"],
            ranking.point(row),
        )

    selected.sort(key=order)
    products = result["resolved_filters"].get("products")
    if len(checks) > 1:
        if missing and body.limit < len(checks):
            # If one source independently proves several missing readings,
            # prefer it when separate citations would not fit on the page.
            selected.sort(key=lambda row: -len(supported[ranking.point(row)]))
        # Require coverage per product. A strong vote for a current reading
        # cannot replace the requested noise level at the same duty cycle.
        first = []
        for product in products or {r["product"] for r in selected}:
            for check in checks:
                match = next(
                    (
                        r
                        for r in selected
                        if r["product"] == product and check in supported[ranking.point(r)]
                    ),
                    None,
                )
                if not match:
                    selected = []
                    break
                if match not in first:
                    first.append(match)
        if selected:
            selected = first + [r for r in selected if r not in first]
    if products:
        if decision.enough < COVERAGE or any(
            not any(r["product"] == p for r in selected) for p in products
        ):
            return "incomplete_comparison"
        first = [next(r for r in selected if r["product"] == p) for p in products]
        selected = first + [r for r in selected if r not in first]
    if decision.enough < COVERAGE or not selected:
        if missing:
            return "insufficient_support"
        if (
            not requires
            and result["outcome"] == "found"
            and (
                ctx.get("prose")
                or (
                    ctx["scoped"]
                    and ctx["unknown"]
                    and not ctx["unresolved"]
                    and not ctx["keys"]
                    and not _MEASURE.search(ctx["rest"])
                    and len(result["results"]) == 1
                    and result["results"][0]["type"] == "passage"
                )
            )
        ):
            for row in result["results"]:
                row["review_required"] = True
            return "local_passages"
        # A classifier cannot negate an established local fact. Keep incomplete
        # typed results visible as such; suppress unsupported keyword matches.
        if result["outcome"] != "found" or not any(r.get("review_required") for r in result["results"]):
            facts = [r for r in result["results"] if r["type"] == "fact" and ctx["scoped"]]
            result.update(results=facts, total=len(facts), outcome="insufficient_evidence")
        return "insufficient_support"
    owners = {r["product"] for r in selected}
    if not ctx["scoped"] and len(owners) > 1:
        # Topical matches from different pages do not jointly prove one model.
        result.update(
            results=selected[: body.limit],
            total=len(selected),
            outcome="ambiguous",
            candidate_products=sorted(o for o in owners if o),
            clarification="有多款产品的原文符合描述，请确认产品名或 SKU。",
        )
        return "multiple_products"
    total = len(selected)
    if missing:
        # Keep each already established fact and its exact cell citation.
        # Insert newly supported passages before duplicate observations.
        known = [r for r in result["results"] if r["type"] == "fact" or r.get("matched_keys")]
        first, duplicates = knowledge._partition_fields(known, ctx["keys"])
        # A single value can contain a second, explicitly labelled reading.
        # Cite it once without assigning another structured key or value.
        bound = {ranking.location(r): r for r in known if r["type"] == "fact"}
        additional = []
        for row in selected:
            fact = bound.get(ranking.location(row))
            if fact and _same_cell(fact, row):
                fact["review_required"] = True
                if "table_header" in row:
                    fact["table_header"] = row["table_header"]
            else:
                additional.append(row)
        selected = first + additional + duplicates
        total = len(additional)
        total += result["total"] if known and len(known) == len(result["results"]) else len(known)
    if "coverage" in result:
        # Report the structured gaps separately. Passage support is not a new typed value.
        result["structured_coverage"] = result.pop("coverage")
    result.update(outcome="found", results=selected[: body.limit], total=total)
    return "supported_passages"


def _unjudged(result, body, ctx, choices):
    """Title-only deployments annotate local hits without promoting new passages."""
    by_id = {ranking.point(c.row): c for c in choices}
    for row in result["results"]:
        if (item := _annotation(row, by_id)) is not None:
            item.annotate(row)
    result["retrieval"].update(route="hybrid", reason="titles_only")


def apply(store, db, user, idx, body, mode, result, ctx, snapshot):
    rt = store.models
    reason = _policy(rt, ctx, result, body, mode)
    outbound = body.q
    if not reason and ctx.get("method_gap"):
        # The platform itself is also a staff guide label. Only review a
        # public method question after removing that token from the actual
        # payload. Check both forms and keep all other private labels local.
        outbound = uiflow_judge.public_question(body.q)
        if (
            not outbound
            or portal.local_request(outbound)
            or portal.tool_name(outbound)
            or not titles.public_text(outbound)
        ):
            reason = "input_policy"
    if not reason and portal.COLLECTION in user.allowed("search"):
        from .files import by_collection

        # An explicit product filter restricts results, not the input text.
        # Only this reader's own approved labels can influence the decision.
        if portal.mentions_service(by_collection(store, db, [portal.COLLECTION]), outbound):
            reason = "input_policy"
    meta = result["retrieval"] = local(body.retrieval, reason or "scope")
    if reason:
        return
    scoped = _eligible(db, ctx, rt, result)
    if not scoped:
        return
    if _missing_measurement(idx, scoped, ctx, result):
        meta["reason"] = "insufficient_support"
        return

    def check_source():
        user.recheck(db)
        if generation(db) != snapshot:
            raise Unavailable("catalog_changed")

    try:
        question = outbound.strip()
        rest = ctx["rest"].strip()
        deadline = time.monotonic() + rt.settings.timeout
        if ctx.get("method_gap"):
            uiflow_judge.suggest(store, db, idx, scoped, question, result, rt, deadline, check_source)
            return
        identity = None
        required = ctx["unknown"]
        probe = discovery.applies(ctx, mode, rt)
        if probe:
            candidates = discovery.descriptions(idx, scoped, rest, required)
            if candidates:
                for candidate in candidates:
                    verified_bytes(store, db, scoped[ranking.point(candidate.row)[0]])
                check_source()
                match = rt.choose(
                    question,
                    [c.text for c in candidates],
                    deadline,
                    identify=True,
                    before_send=check_source,
                )
                check_source()
                meta.update(
                    judge=True,
                    judge_version=match.model,
                    identity_candidates=len(candidates),
                    identity_support=match.enough,
                    route="hybrid",
                )
                identity, options = discovery.resolve(candidates, match)
                if identity:
                    sid = ranking.point(identity.row)[0]
                    scoped = {sid: scoped[sid]}
                    # Literal constraints are already bound to this very revision by the first hop.
                    required = []
                elif len(options) > 1:
                    result.update(
                        outcome="ambiguous",
                        results=[],
                        total=0,
                        candidate_products=options,
                        clarification="多份产品说明符合描述，请补充产品名或 SKU。",
                    )
                    meta["reason"] = "multiple_products"
                    return
            if not identity and (required or ctx["keys"] or _MEASURE.search(rest)):
                result.update(outcome="insufficient_evidence", results=[], total=0)
                meta["reason"] = "unconfirmed_product"
                return
        nodes = list(vectors.anchors(idx, scoped))
        if not nodes:
            return
        if ctx["unresolved"] and not identity:
            # A qualifier like a mode code may be a *printed* field, not a device.
            # Require an exact field anchor and retain the literal in every candidate.
            labels = {n.label.casefold() for n in nodes if n.kind == "field"}
            if _MODE.search(rest):
                labels.update(ranking.printed_modes(idx, scoped))
            if any(w.casefold() not in labels for w in ctx["unknown"]):
                meta["reason"] = "identifier"
                if result["outcome"] == "not_found" and ctx["scoped"] and _MEASURE.search(rest):
                    result["outcome"] = "insufficient_evidence"
                return
        products = result["resolved_filters"].get("products")
        check_fields = (
            not products
            and mode == "search"
            and rt.settings.judge
            and ctx["scoped"]
            and not ctx["literal"]
        )
        balanced = check_fields and rt.settings.strategy != "legacy" and body.retrieval == "auto"
        checks = ()
        if check_fields:
            missing = constraints.missing_fields(ctx, result)
            if missing:
                checks = constraints.requirements(ctx, missing=missing)
                if balanced and not checks:
                    meta["reason"] = "insufficient_support"
                    return
            elif balanced:
                requirements = constraints.requirements(ctx)
                if len(requirements) > 1:
                    checks = requirements
        # For a single page with explicit measurement predicates we can
        # nominate rows directly. Title similarity cannot prove a reading.
        direct = balanced and bool(checks) and len(scoped) == 1
        similarities = {}
        if rt.settings.embedding and not direct:
            lookup = vectors.lookup(rt.root, nodes)
            if not lookup:
                raise Unavailable("warming")
            check_source()
            vector = rt.encode([rest], deadline=deadline, before_send=check_source)
            similarities = vectors.similarity(rt.root, nodes, vector, lookup=lookup)
            meta["embedding"] = True
        if products:
            choices = []
            for name in products:
                group = {sid: a for sid, a in scoped.items() if knowledge._owner(a) == name}
                group_choices = ranking.pool(
                    idx,
                    group,
                    rest,
                    ctx["unknown"],
                    result["results"],
                    [n for n in nodes if n.sid in group],
                    similarities,
                )
                if not group_choices:
                    meta["reason"] = "incomplete_comparison"
                    return
                choices.extend(group_choices[: MAX_CANDIDATES // len(products)])
        else:
            choices = ranking.pool(
                idx,
                scoped,
                rest,
                required,
                result["results"],
                nodes,
                similarities,
                checks=checks,
                balanced=balanced,
            )
            if (
                balanced
                and checks
                and result["outcome"] == "insufficient_evidence"
                and any(not any(check(c.row) for c in choices) for check in checks)
            ):
                meta.update(reason="insufficient_support", candidates=len(choices))
                if meta["embedding"]:
                    meta["route"] = "hybrid"
                return
        meta["candidates"] = len(choices)
        if not choices:
            meta["reason"] = "no_candidates"
            return
        if not rt.settings.judge:
            _unjudged(result, body, ctx, choices)
            return
        for sid in {ranking.point(c.row)[0] for c in choices}:
            verified_bytes(store, db, scoped[sid])
        check_source()
        answer = rt.choose(
            question,
            [c.text for c in choices],
            deadline,
            prior=identity.text if identity else "",
            before_send=check_source,
        )
        check_source()
        scores = {
            ranking.point(c.row): (c, value) for c, value in zip(choices, answer.scores, strict=True)
        }
        if not identity:
            for row in result["results"]:
                if (pair := _annotation(row, scores)) is not None:
                    pair[0].annotate(row, pair[1])
        if mode == "facts":
            reason = "structured"
        else:
            if identity:
                result.update(
                    identification=[identity.row], results=[], total=0, outcome="insufficient_evidence"
                )
            reason = _change(result, body, ctx, choices, answer)
        meta.update(
            route="hybrid", reason=reason, judge=True, judge_version=answer.model, support=answer.enough
        )
    except (Unavailable, sqlite3.Error, OSError) as exc:
        # Index and original integrity errors remain the authority of the normal read path.
        # This fallback handles the optional derived cache and provider only.
        meta.update(route="fallback", reason=str(exc) if isinstance(exc, Unavailable) else "cache")
        result["degraded"] = "models_unavailable"
