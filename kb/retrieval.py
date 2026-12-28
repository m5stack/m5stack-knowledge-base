"""Authorize each evidence hop against the active manifest, including historical reads."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from . import (
    catalog,
    center,
    command_tables,
    component_notes,
    constraints,
    dimensions,
    guide_review,
    handbook,
    handbook_terms,
    knowledge,
    literal,
    media,
    pdf_layout,
    portal,
    product_languages,
    product_pages,
    protocol_context,
    protocols,
    read_schedule,
    schematic_evidence,
    semantic,
    titles,
    traffic,
    uiflow,
    uiflow_declarations,
    uiflow_review,
    variants,
)
from .access import Collection, Model, Short
from .catalog import CatalogView, _spelling, filter_assets, names_in_query, select_files
from .db import canonical, check, consistent_read, digest, transaction
from .files import FileQuery, Query, Revision, by_collection, link
from .originals import ASSET, as_asset, serving_asset, verified_bytes, verify_index_source
from .parsers_facts import LABELS, fold, requested_keys
from .worker import reindex


class ContentQuery(Query):
    attribute: str = Field(default="", max_length=128)
    retrieval: Literal["auto", "local", "semantic"] = Field(
        default="auto",
        description="Use automatic routing, local-only matching, or request title vectors and JEV on eligible public sources.",
    )


class SearchQuery(ContentQuery):
    related: bool = Field(default=False, strict=True)
    criteria: handbook.Criteria | None = Field(
        default=None,
        description="Find individual embedded test criteria. Constrain the source review status and/or priority.",
    )


class TextRequest(Model):
    doc_id: Short
    revision: Revision
    offset: int = Field(default=0, ge=0, le=16777216)
    limit: int = Field(default=4000, ge=1, le=16000)
    line: int | None = Field(default=None, ge=1, le=16777216, strict=True)
    page: int | None = Field(default=None, ge=1, le=8192, strict=True)
    before: int = Field(default=0, ge=0, le=20, strict=True)
    asset_id: Short | None = None


class UnifiedQuery(SearchQuery):
    """Start with q alone. Advanced options reuse the dedicated read contracts."""

    mode: Literal["auto", "search", "files", "facts", "read", "catalog"] = "auto"
    files: FileQuery | None = None
    read: TextRequest | None = None
    context_chars: int | None = Field(default=None, ge=1, le=4000, strict=True)
    selection: Literal["one", "list"] | None = None
    cursor: Short | None = None
    evidence_collections: list[Collection] | None = Field(default=None, min_length=1, max_length=128)


class IndexRequest(Model):
    collection: Collection | None = None
    doc_id: Short | None = None


def enrich(db, user, citation, asset, *, store=None, point=None):
    from .evidence_sources import public_url

    uiflow_review.annotate(citation, asset)
    for key in ("source_rev", "sha256", "version", "hardware_version", "repo", "commit", "sku"):
        if asset.get(key):
            citation[key] = asset[key]
    if citation.get("edition_notice"):
        citation["sku"] = "/".join(citation["schematic_skus"])
    show_path = db.execute(
        "SELECT show_path FROM collections WHERE id=?", (asset["collection"],)
    ).fetchone()[0]
    if asset["collection"] == center.HANDBOOK:
        citation.update(handbook.details(store, db, user, asset, show_path=show_path, point=point))
    elif asset["collection"] in center.GUIDES:
        citation.update(center.public_details(asset, show_path=show_path))
        if zh := product_languages.chinese_page(db, user, asset):
            citation["zh_reference"] = zh
    elif asset.get("guide_notice"):
        citation["guide_notice"] = asset["guide_notice"]
        if asset.get("review_required"):
            citation["review_required"] = True
    if show_path:
        if url := public_url(asset, citation):
            citation["source_url"] = url
        if asset["collection"] == "uiflow2-docs":
            citation["path"] = asset["path"]
            if asset.get("path_in_repo"):
                citation["path_in_repo"] = asset["path_in_repo"]
        else:
            citation["path"] = asset.get("path_in_repo") or asset["path"]
    if notice := asset.get("distribution_notice"):
        citation["distribution_notice"] = notice
    if (page := citation.get("page")) and (media := asset.get("media")):
        last = citation.get("page_end", page)
        citation["pages"] = media["pages"]
        citation["extraction"] = "ocr" if any(page <= n <= last for n in media["ocr_pages"]) else "text"
        citation["filename"] = media["filename"]
    if asset["collection"] in user.allowed("files.read"):
        citation["links"] = link(asset["asset_id"])


def ready(asset):
    return (
        asset["availability"] == "available"
        and asset["parse_status"] == "ready"
        and asset["indexed_version"] == knowledge.PARSER_VERSION
    )


def _guides(store, db, user, body, snapshot, collection, examined, *, instruction=None):
    filters = body.filters
    if collection == center.INTERNAL:
        from . import portal as engine
    elif collection == center.LANGUAGES:
        engine = product_languages
    else:
        from . import center_search as engine

        filters = engine.document_filters(body.q, filters)

    rows = filter_assets(
        by_collection(store, db, [collection], indexed=True), filters, body.include_history
    )
    candidates = {r["asset_id"]: r for r in rows if ready(r) and guide_review.eligible(r, body)}
    try:
        with store.connect(index=True) as idx:
            options = (
                {"index": engine.document_index(store), "examined": examined}
                if collection == center.INTERNAL
                else {}
            )
            if instruction:
                options["instruction"] = instruction
            result = engine.search(
                idx, list(candidates.values()), body.q.strip(), body.limit, **options
            )
            titles.score(idx, body.q, result["results"], knowledge._tokens)
    except sqlite3.DatabaseError:
        result = {
            "results": [],
            "total": 0,
            "outcome": "insufficient_evidence",
            "degraded": "index_unavailable",
        }
    checked = set()
    for row in result["results"]:
        cite = row["citation"]
        asset = candidates[cite["asset_id"]]
        if asset["asset_id"] not in checked:
            verified_bytes(store, db, asset)
            checked.add(asset["asset_id"])
        enrich(db, user, cite, asset)
        if asset.get("guide_notice"):
            row["review_required"] = True
    result.update(
        resolved_filters=filters,
        retrieval=semantic.local(body.retrieval, collection.replace("-", "_")),
        index_status=Counter(
            r["parse_status"] if r["availability"] == "available" else r["availability"] for r in rows
        ),
        index_generation=snapshot.index,
    )
    return result


# Do not treat a protocol document, register, command or an extra bus
# as a field. The entire subject must be the name on one product page.
_PROTOCOL_FIELD = re.compile(
    r"(?:请问\s*)?(\S(?:.*?\S)?)\s*(?:的\s*)?协议(?:标准|规范|类型|版本)"
    r"\s*(?:是什么|是啥|有哪些|是多少)?[。?]?"
)


def _product_field(store, db, allowed, body, *, protocol_owner=None):
    """A product or field name may contain a guide term or the name of a bus."""
    if "products-docs" not in allowed or body.include_history or not body.q.strip():
        return False
    pages = filter_assets(
        by_collection(store, db, ["products-docs"], indexed=True), body.filters, False
    )
    # A kit name can also be a keyword in an unrelated application guide.
    # Let the product route clarify an explicitly unresolved variant first.
    if protocol_owner is None and not (body.filters.get("product") or body.filters.get("sku")):
        partial = variants.partial_family(
            pages, body.q, series=knowledge.series_in_query(pages, body.q)
        )
        if partial and len(partial[0]) > 1:
            return True
    # Names such as "Guide Rail" are products as well as guide vocabulary.
    if protocol_owner is None and (intro := product_pages.request(body.q)):
        if intro.possible_name and product_pages.named(pages, intro.possible_name):
            return True
        if intro.editions:
            active = {p["asset_id"]: p for p in pages if ready(p)}
            try:
                with store.connect(index=True) as idx:
                    if any(
                        len(codes) > 1
                        for code in intro.editions
                        for _, codes, _, _ in product_pages._headers(idx, active, code)
                    ):
                        return True
            except sqlite3.DatabaseError:
                return False
        elif product_pages.named(pages, intro.subject):
            return True
    names = names_in_query(pages, body.q)
    if len(names) != 1 or (protocol_owner is not None and fold(names[0]) != protocol_owner):
        return False
    owners = [p for p in pages if p.get("product") == names[0]]
    if len(owners) != 1 or not ready(owners[0]):
        return False
    rest = knowledge._without_models(body.q, owners)
    try:
        with store.connect(index=True) as idx:
            if protocol_owner is not None:
                # Require a single resolvable row before overriding an
                # explicit protocol route. A matching label alone can repeat.
                scope = {owners[0]["asset_id"]: owners[0]}
                return bool(literal.key(idx, scope, rest, requested_keys(rest, "")))
            return literal.names_printed_field(idx, owners[0], rest)
    except sqlite3.DatabaseError:
        # Preserve the original route in the event of an index outage.
        return False


def _index_unavailable(body, generation, related):
    return {
        **({"related": True} if related else {}),
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
        "degraded": "index_unavailable",
        "resolved_filters": body.filters,
        "index_generation": int(generation),
    }


def authorize_content(user, body, mode):
    """翻页可跳过正文检索，不能跳过本次请求的授权和参数检查。"""
    allowed = user.restrict("search", body.collections, body.filters)
    related = isinstance(body, SearchQuery) and body.related
    if getattr(body, "criteria", None) is not None:
        user.restrict("search", [center.HANDBOOK])
        check(mode == "search" and center.HANDBOOK in allowed, 400, "Expected a handbook search")
        return allowed, related
    if related:
        check(
            mode == "search"
            and body.q.strip()
            and not body.attribute.strip()
            and not body.include_history,
            400,
            "Related passages require a current search question without an attribute",
        )
    check(
        body.q.strip() or body.filters or body.attribute.strip(), 400, "Provide q, filters or attribute"
    )
    return allowed, related


def declaration_leads(store, db, user, body, result):
    """Supplement an empty local lookup without promoting an API to a device fact."""
    if (
        result["outcome"] not in {"not_found", "insufficient_evidence"}
        or result["results"]
        or result.get("degraded")
        or result.get("retrieval", {}).get("route") != "local"
        or body.collections
        or body.filters
        or body.include_history
        or body.attribute
        or body.related
        or body.criteria
        or not (calls := uiflow_declarations.requested(body.q))
        or "uiflow2-docs" not in user.restrict("search")
    ):
        return
    pages = by_collection(store, db, ["uiflow2-docs"], indexed=True)
    candidates = [a for a in pages if ready(a) and guide_review.eligible(a, body)]
    try:
        with store.connect(index=True) as idx:
            matches = list(uiflow_declarations.leads(idx, candidates, calls))
    except sqlite3.DatabaseError:
        return
    if not matches:
        return
    items = []
    for page, item in matches[: body.limit]:
        verified_bytes(store, db, page)
        enrich(db, user, item["citation"], page)
        items.append(item)
    result.update(
        results=items,
        total=len(matches),
        outcome="insufficient_evidence",
        resolved_filters={},
        review_required=True,
        index_status={"ready": len(candidates)},
    )
    result["retrieval"]["reason"] = "uiflow_declarations"


@consistent_read
def search(store, db, user, body: ContentQuery, mode, *, snapshot):
    from .evidence_sources import SOURCES

    allowed, related = authorize_content(user, body, mode)
    # Code identifiers and snippets of build configuration are not hardware
    # specifications. Unscoped code retrieval uses the local evidence path.
    if not body.collections and not body.filters:
        allowed = [name for name in allowed if name not in SOURCES]
    if (
        mode == "search"
        and center.HANDBOOK in allowed
        and handbook_terms.preferred(store, db, allowed, body)
        and (getattr(body, "criteria", None) is not None or not (related or body.attribute))
    ):
        from . import handbook_search

        check(
            body.q.strip() or body.filters or getattr(body, "criteria", None) is not None,
            400,
            "Provide q, filters or criteria",
        )
        return handbook_search.search(store, db, user, body, snapshot=snapshot)
    if center.HANDBOOK in allowed:
        allowed = [c for c in allowed if c != center.HANDBOOK]
    if (
        mode == "search"
        and not related
        and not body.attribute.strip()
        and product_languages.requested(allowed, body)
        and not media.page_request(body.q)
    ):
        return _guides(store, db, user, body, snapshot, center.LANGUAGES, None)
    index_generation = snapshot.index
    physical = (
        mode == "search"
        and not related
        and not body.attribute.strip()
        and media.page_request(body.q)
        and not (center.INTERNAL in allowed and portal.library_help(body.q))
    )
    lookup = mode == "search" and not (physical or related or body.attribute.strip())
    manual = lookup and "uiflow2-docs" in allowed
    if (
        manual
        and not body.include_history
        and uiflow.names_v2(body.q)
        and (review := portal.run_review(body.q))
    ):
        if center.INTERNAL in allowed and not (body.collections or body.filters):
            guide = _guides(store, db, user, body, snapshot, center.INTERNAL, None, instruction=review)
            if guide["results"] or guide.get("degraded"):
                return guide
        # Never infer the validity of an old preview from e.g. a device
        # method that happens to mention editing code or a prior value.
        return {
            "results": [],
            "total": 0,
            "outcome": "ambiguous",
            "clarification": "请确认预览服务名称和复测要求，并在该服务的使用指南中核对。",
            "resolved_filters": body.filters,
            "retrieval": semantic.local(body.retrieval, "clarification"),
            "index_status": {},
            "index_generation": snapshot.index,
        }
    if manual and uiflow.explicit(body.q):
        # Example pages frequently mention the same class name. A declared
        # API or built-in operation requires evidence from the API manual.
        allowed = ["uiflow2-docs"]
    notes = None
    collection = component_notes.COLLECTION
    if lookup and collection in allowed:
        # These derived notes are useful for looking up printed register
        # definitions. They must not supply product facts or model inputs.
        if set(allowed) == {collection}:
            notes = "explicit"
        elif component_notes.relevant(body.q):
            members = by_collection(store, db, [collection], indexed=True)
            scoped = filter_assets(members, body.filters, body.include_history)
            try:
                notes = component_notes.requested(store, body.q, [a for a in scoped if ready(a)])
            except sqlite3.DatabaseError:
                return _index_unavailable(body, index_generation, related)
    # A lookup guide can use a chip as its example. Keep an actual register
    # match ahead of a bare, identically spelled response field.
    if (
        lookup
        and center.INTERNAL in allowed
        and not (body.collections or body.filters or body.include_history)
        and (instruction := portal.guide_request(body.q))
        and (not notes or instruction == "citation")
    ):
        guide = _guides(store, db, user, body, snapshot, center.INTERNAL, None, instruction=instruction)
        if guide["results"]:
            return guide
    if collection in allowed:
        allowed = [collection] if notes else [k for k in allowed if k != collection]
    sheet_request = (
        lookup
        and not notes
        and schematic_evidence.COLLECTION in allowed
        and schematic_evidence.interested(body.q)
    )
    protocol_eligible = lookup and media.PROTOCOLS in allowed
    inline = lookup and (protocol_eligible or media.PRODUCTS in allowed) and protocols.inline(body.q)
    protocol = protocol_eligible and protocols.explicit(body.q)
    # A complete model name can contain the only bus mentioned.
    if protocol and (field := _PROTOCOL_FIELD.fullmatch(fold(body.q))):
        protocol = not _product_field(store, db, allowed, body, protocol_owner=field[1])
    command_result = None
    exact_sheet = (
        schematic_evidence.selected(store, db, body)
        if sheet_request and not (inline or protocol)
        else None
    )
    sheet_owner = exact_sheet and schematic_evidence.hardware(body.q)
    if protocol_eligible and not (inline or notes or sheet_owner):
        column = not protocol and protocols.possible_column(body.q)
        command = not body.include_history and command_tables.possible(body.q)
        contextual = not body.include_history and protocol_context.possible(body.q)
        if column or command or contextual:
            # Only a current, authorized protocol can supply an implicit match.
            members = by_collection(store, db, [media.PROTOCOLS], indexed=True)
            scoped = filter_assets(members, body.filters, body.include_history)
            current = [a for a in scoped if ready(a)]
            if column:
                protocol = protocols.implied(current, body.q)
            if (command or contextual) and current:
                try:
                    if command:
                        command_result = command_tables.lookup(store, current, body)
                    if contextual and (
                        not command_result or command_result["outcome"] == "insufficient_evidence"
                    ):
                        command_result = protocol_context.lookup(store, current, body) or command_result
                except sqlite3.DatabaseError:
                    return _index_unavailable(body, index_generation, related)
                protocol = protocol or command_result is not None
    if inline:
        protocol = True
        allowed = [a for a in allowed if a in {media.PRODUCTS, media.PROTOCOLS}]
    elif protocol:
        allowed = [media.PROTOCOLS]
    if center.GUIDES.intersection(allowed):
        examined = {}
        # Tutorials are evidence for instructions. Code examples, sample
        # credentials and threshold values cannot establish a hardware fact.
        if (
            mode == "search"
            and not related
            and not body.attribute.strip()
            and not (physical and set(allowed) - center.GUIDES)
            and not (set(allowed) - center.GUIDES and uiflow.unsupported_api(body.q))
            and (guide := center.manual(store, db, allowed, body, search_text=True, examined=examined))
            and not _product_field(store, db, allowed, body)
            # A named net can look like an API. Respect explicit guide scope,
            # but let an exact sheet handle unscoped component questions.
            and not (
                guide == center.CENTER
                and sheet_owner
                and not (body.collections or body.filters)
                and schematic_evidence.part_request(body.q)
            )
        ):
            # A missing API, register or software build is not answered by
            # unrelated product claims and must not fall through to a model.
            return _guides(store, db, user, body, snapshot, guide, examined)
        allowed = [name for name in allowed if name not in center.GUIDES]
    sheet_request = sheet_request and not protocol
    if not protocol:
        allowed = media.text_scope(allowed, body, mode)
    if schematic_evidence.COLLECTION in allowed and not sheet_request:
        # Keep derived descriptions out of unrelated product specifications,
        # title-ranking and programming routes. A legacy pilot may also hold
        # ordinary Markdown in this collection; retain its existing behavior.
        sheets = by_collection(store, db, [schematic_evidence.COLLECTION], indexed=True)
        if sheets and all(a.get("schematic_sources") for a in sheets):
            allowed = [a for a in allowed if a != schematic_evidence.COLLECTION]
    visible = by_collection(store, db, allowed, indexed=True)
    originals = {}
    if physical and media.PROTOCOLS in allowed and media.PDFS in allowed:
        parents = [a for a in visible if a["collection"] == media.PROTOCOLS and ready(a)]
        owners = media.protocol_owners(visible, filter_assets(parents, {}, body.include_history))
        if owners:
            originals = {a["asset_id"]: a for a in visible if a["asset_id"] in owners}
            visible = [owners.get(a["asset_id"], a) for a in visible]
    rows = filter_assets(visible, body.filters, body.include_history)
    if (
        exact_sheet
        and not protocol
        and exact_sheet.get("is_current") is False
        and exact_sheet not in rows
    ):
        rows = [*rows, exact_sheet]
    original_body = body
    if not (physical or protocol or notes):
        filters = dict(body.filters)
        rows, bound = catalog.bind_text_scope(rows, body.q, filters)
        if bound is None:
            return {
                **knowledge.clarify_target(filters),
                "retrieval": semantic.local(body.retrieval, "clarification"),
                "index_generation": snapshot.index,
                "index_status": {},
            }
        if bound != body.q:
            body = body.model_copy(update={"q": bound, "filters": filters})
    focus = None
    pages = {}
    if (
        mode == "search"
        and not (physical or protocol or related or body.attribute or body.include_history)
        and media.PRODUCTS in allowed
        and (focus := product_pages.request(body.q))
    ):
        pages = {a["asset_id"]: a for a in rows if a["collection"] == media.PRODUCTS and ready(a)}
    # 普通上传的 PDF 也有物理页索引。明确翻页时即使筛选后没有 PDF 也不能回退全文。
    physical = physical and (
        media.page_number(body.q) is not None
        or any(a.get("path", "").lower().endswith(".pdf") for a in rows)
    )
    series = None if physical or protocol or notes else knowledge.series_in_query(rows, body.q)
    # Do not discard suffix variants before the model clarification step.
    partial = (
        None
        if physical or protocol or notes
        else variants.partial_family(
            rows,
            body.q,
            selected=bool(body.filters.get("product") or body.filters.get("sku")),
            series=series,
        )
    )
    if physical:
        # Product identification is optional, and observes exactly the same
        # search grants, request filters, current snapshot and parser checks.
        products = {}
        if (
            media.DRAWINGS in allowed
            and media.PRODUCTS in allowed
            and media.page_number(body.q) is None
        ):
            products = {
                a["asset_id"]: a for a in rows if a["collection"] == media.PRODUCTS and ready(a)
            }
        rows = [r for r in rows if r.get("path", "").lower().endswith(".pdf")]
    elif partial is not None:
        rows = [a for a in rows if knowledge._owner(a) in partial[0]]
    elif series:
        rows = filter_assets(rows, {"series": series}, body.include_history)
    elif not (protocol or notes):
        names = names_in_query(rows, body.q)
        if rows and body.q and (body.filters.get("product") or body.filters.get("sku")):
            # Resolving only within a filter can hide a different named model.
            # A deliberately incomplete name is handled above, where the user
            # may choose a confirmed suffix after clarification.
            named = names_in_query(visible, body.q)
            if named and set(named).isdisjoint(names):
                rows = []
        # A whole API manual can have one owner and one set of labels.
        # Keep its authorized postings when every row already matches.
        if names and not (
            isinstance(rows, CatalogView)
            and (common := rows.common_label_row)
            and common["product"] in names
        ):
            if isinstance(rows, CatalogView):
                rows = rows.named(names)
            rows = [
                a
                for a in rows
                if a.get("product") in names
                or a.get("subject") in names
                or set(a.get("related_products", [])).intersection(names)
            ]
    drawings = {}
    if schematic_evidence.COLLECTION in allowed:
        if sheet_request and not partial and not series:
            drawings = {a["asset_id"]: a for a in rows if a.get("schematic_sources") and ready(a)}
        # Partial models and mixed pilot/verified collections must never
        # leak an unreviewed section through the general passage ranker.
        rows = [a for a in rows if not a.get("schematic_sources")]
    if (
        len(drawings) == 1
        and protocol_eligible
        and media.PROTOCOLS not in allowed
        and re.search("地址|address", body.q, re.IGNORECASE)
    ):
        # Only supplement the circuit comparison. A failed comparison must
        # not expand the scope of an ordinary product-field lookup.
        members = by_collection(store, db, [media.PROTOCOLS], indexed=True)
        scoped = filter_assets(members, body.filters, body.include_history)
        owner = next(iter(drawings.values()))["product"]
        drawings.update(
            (r["asset_id"], r)
            for r in scoped
            if ready(r) and (r.get("product") == owner or owner in r.get("related_products", []))
        )
    candidates = {a["asset_id"]: a for a in rows if ready(a)}
    state = Counter(
        r["parse_status"] if r["availability"] == "available" else r["availability"] for r in rows
    )
    if not candidates and not pages and not drawings:
        result = knowledge.query(None, [], body.model_dump(), mode, members=rows)
        result["retrieval"] = semantic.local(body.retrieval, "scope")
        result.update(index_generation=int(index_generation), index_status=state)
        return result
    try:
        with store.connect(index=True) as idx:
            context = {}
            if not (physical or notes or protocol) and product_pages.sku_conflict(
                idx, pages or candidates, body
            ):
                result = product_pages.sku_mismatch(body)
                result["retrieval"] = semantic.local(body.retrieval, "product_page")
            elif drawings and (
                result := schematic_evidence.lookup(db, idx, {**candidates, **drawings}, body)
            ):
                candidates.update(drawings)
                state["ready"] += len(drawings)
                result["retrieval"] = semantic.local(body.retrieval, "schematic_description")
            elif pages and (result := product_pages.lookup(idx, pages, focus, body)):
                candidates.update(pages)
                result["retrieval"] = semantic.local(body.retrieval, "product_page")
            elif not candidates:
                result = knowledge.query(None, [], body.model_dump(), mode, members=rows)
                result["retrieval"] = semantic.local(body.retrieval, "scope")
            elif physical:
                result = media.page_hits(
                    idx,
                    list(candidates.values()),
                    body.model_dump(),
                    max(body.limit, 8),
                    parents=products.values(),
                    store=store,
                )
                if result.get("identification"):
                    candidates.update(products)
                result["retrieval"] = semantic.local(body.retrieval, "pdf_pages")
            elif notes:
                result = component_notes.search(idx, candidates, body, route=notes)
                result["retrieval"] = semantic.local(body.retrieval, "component_notes")
            elif protocol:
                result = command_result or protocols.search(idx, list(candidates.values()), body)
                result["retrieval"] = semantic.local(body.retrieval, "product_protocol")
            elif (
                mode == "search"
                and not related
                and (result := dimensions.lookup(store, db, user, idx, candidates, body))
            ):
                result["retrieval"] = semantic.local(body.retrieval, "dimension_drawing")
            else:
                result = knowledge.query(
                    idx,
                    list(candidates.values()),
                    body.model_dump(),
                    mode,
                    members=rows,
                    context=context,
                )
                if product_pages.constrain_facts(idx, candidates, body, result):
                    result["retrieval"] = semantic.local(body.retrieval, "product_page")
                else:
                    semantic.apply(store, db, user, idx, original_body, mode, result, context, snapshot)
                if (
                    result["outcome"] == "found"
                    and result["results"]
                    and context.get("scoped")
                    and not context.get("procedure")
                    and result["results"][0]["citation"]["collection"] == media.PRODUCTS
                    and not constraints.supports_test_conditions(context["rest"], result["results"][0])
                ):
                    # Show only observations of this quantity as review leads.
                    # A product heading or a weight row is not useful context
                    # when the requested detection distance is undocumented.
                    leads = [
                        {**row, "review_required": True}
                        for row in result["results"]
                        if row["citation"]["collection"] == media.PRODUCTS
                        and constraints.supports_test_conditions(
                            context["rest"], row, related_only=True
                        )
                    ]
                    result.update(outcome="insufficient_evidence", total=len(leads), results=leads)
            if (
                not protocol
                and result["outcome"] == "found"
                and result["results"]
                and result["results"][0]["citation"]["collection"] == media.PROTOCOLS
            ):
                product_languages.protocol_command(idx, result, lambda *_: True)
            terms = context.get("related_terms", body.q or body.attribute)
            if physical:
                pdf_layout.rank(
                    idx, candidates, result, body.q, body.limit, knowledge._tokens, knowledge._WORD
                )
            else:
                pdf_layout.annotate(idx, candidates, result["results"], terms, knowledge._tokens)
            titles.score(idx, terms, result["results"], knowledge._tokens)
            if result.get("identification"):
                titles.score(idx, body.q, result["identification"], knowledge._tokens)
    except sqlite3.DatabaseError:
        return _index_unavailable(body, index_generation, related)
    if any(
        row.get("key") == "dimensions"
        and dimensions.part_fact(
            originals.get(row["citation"]["asset_id"]) or candidates[row["citation"]["asset_id"]], body
        )
        for row in result["results"]
    ):
        # A structured product dimension is not the answer for a named part,
        # even when a facts-only or historical request skips drawing lookup.
        result.update(outcome="insufficient_evidence", total=0, results=[])
    checked = set()
    for row in [*result["results"], *result.get("identification", [])]:
        cite = row["citation"]
        asset = originals.get(cite["asset_id"]) or candidates[cite["asset_id"]]
        if asset["asset_id"] not in checked:
            if asset.get("schematic_sources"):
                asset = serving_asset(store, db, asset, verify=True)
            verify_index_source(store, db, asset)
            checked.add(asset["asset_id"])
        enrich(db, user, cite, asset)
        if cite.get("method_notices") or (cite.get("guide_notice") and cite.get("review_required")):
            row["review_required"] = True
        dimensions.annotate(store, db, user, cite, asset, body.q)
        if (
            row.get("key") == "dimensions" or result["retrieval"].get("reason") == "dimension_drawing"
        ) and (scope := cite.get("dimension_scope")):
            if scope != "measurement_endpoints":
                row["review_required"] = True
            if scope in {"numeric_conflict", "scope_conflict"} and result["outcome"] == "found":
                result["outcome"] = "conflict"
    uiflow_review.pair(result["results"], user)
    result.update(index_generation=int(index_generation), index_status=state)
    return result


def read(store, db, user, body: TextRequest, *, page_focus=None, line_focus=None):
    user.require("text.read")
    item = as_asset(
        db.execute(ASSET + "AND a.doc_id=? AND revision=?", (body.doc_id, body.revision)).fetchone()
    )
    check(item and item["collection"] in user.allowed("text.read"), 404, "Unknown revision")
    item = serving_asset(store, db, item, verify=True)
    check(body.asset_id is None or body.asset_id == item["asset_id"], 409, "Citation mismatch")
    check(ready(item), 409, "Text unavailable for this revision")
    verify_index_source(store, db, item)
    try:
        with store.connect(index=True) as idx:
            result = knowledge.read_text(
                idx,
                item,
                body.offset,
                body.limit,
                line=body.line,
                before=body.before,
                page=body.page,
                page_focus=page_focus,
                line_focus=line_focus,
            )
            if result and result["citation"].get("page"):
                pdf_layout.annotate(
                    idx,
                    {item["asset_id"]: item},
                    [result],
                    "",
                    knowledge._tokens,
                    focus=page_focus[0] if page_focus else body.line,
                )
    except sqlite3.DatabaseError:
        check(False, 503, "Index unavailable")
    check(result, 409, "Text unavailable for this revision")
    point = None
    if item["collection"] == center.HANDBOOK and body.line:
        point = next(
            (t for t in item["handbook"]["tests"] if t["line_start"] <= body.line <= t["line_end"]),
            None,
        )
    enrich(db, user, result["citation"], item, store=store, point=point)
    dimensions.annotate(store, db, user, result["citation"], item, focus=body.line)
    user.recheck(db)
    check(
        db.execute(
            "SELECT 1 FROM documents WHERE doc_id=? AND deleted_at IS NULL", (body.doc_id,)
        ).fetchone(),
        404,
        "Unknown revision",
    )
    return result


COMPONENTS = frozenset({"pmic", "imu", "camera", "microphone", "soc", "rtc", "magnetometer", "speaker"})


def follow_component(store, db, user, body, assets, direct):
    """A visible fact may identify a manual. A known component must still match all file constraints."""
    filters = direct["resolved_filters"]
    if (
        direct["outcome"] != "not_found"
        or filters.get("kind") != "datasheet"
        or not filters.get("product")
        or not user.allowed("search")
        or set(filters) & {"filename", "path", "asset_id", "commit", "repo", "path_in_repo"}
        or "subject" in body.filters
    ):
        return direct
    names = names_in_query(assets, body.q)
    if len(names) > 1 or (names and _spelling(names[0]) != _spelling(filters["product"])):
        return direct
    # A suffix in a complete product title or SKU can look like an extra
    # version constraint. Check only the words outside that exact identity.
    role = knowledge._without_models(
        body.q,
        [{"collection": "products-docs", "product": filters["product"], "sku": filters.get("sku")}],
    )
    keys = requested_keys(role, "")
    if len(keys) != 1 or keys[0] not in COMPONENTS:
        return direct
    if re.search(r"(?i)(?:\bv|版次?\s*)\d+|[a-z0-9_-]+\.(?:pdf|zip)", role):
        return direct
    if subject := filters.get("subject"):
        # A guide in another collection may have a generic subject such as
        # IMU. Never drop an explicit subject, a part number or a real manual.
        if not LABELS[keys[0]].fullmatch(subject) or any(
            row.get("kind") == "datasheet" and row.get("subject") == subject for row in assets
        ):
            return direct
        filters = {k: v for k, v in filters.items() if k != "subject"}
    needed = {k: v for k, v in filters.items() if k in ("product", "sku", "hardware_version")}
    evidence = search(
        store,
        db,
        user,
        ContentQuery(
            q=body.q, collections=body.evidence_collections, filters=needed, attribute=keys[0], limit=20
        ),
        "facts",
    )
    direct["trace"] = [
        {"step": "catalog", "outcome": "not_found"},
        {"step": "facts", "outcome": evidence["outcome"]},
    ]
    if evidence.get("degraded"):
        direct["degraded"] = evidence["degraded"]
    if evidence["outcome"] not in {"found", "conflict"}:
        return direct
    facts = [row for row in evidence["results"] if row["type"] == "fact" and row["key"] == keys[0]]
    direct["evidence"] = facts
    if evidence["outcome"] == "conflict" or not facts:
        return direct
    # Intersect a complete part identifier with an explicitly reviewed applicability relation.
    candidates = filter_assets(assets, filters, body.include_history)
    subjects = set()
    for item in candidates:
        part = item.get("subject")
        if part and any(
            re.search(
                r"(?<![a-z0-9_-])" + re.escape(part) + r"(?![a-z0-9_-])",
                f["value"],
                re.IGNORECASE | re.ASCII,
            )
            for f in facts
        ):
            subjects.add(part)
    if not subjects:
        return direct
    user.recheck(db)
    retained = [r for r in candidates if r.get("subject") in subjects]
    chosen = select_files(
        retained,
        {
            "filters": filters,
            "include_history": body.include_history,
            "selection": body.selection or "one",
        },
    )
    direct["trace"].append({"step": "component", "outcome": chosen["outcome"]})
    direct.update(chosen)
    return direct


def register_retrieval(app, store):
    router = APIRouter(prefix="/api/v1")

    @router.get("/center")
    def center_overview(req: Request):
        """Discover available service and tutorial languages, categories and snapshot."""
        with store.connect() as db:
            return center.overview(store, db, req.state.identity)

    @router.post("/search")
    async def query_search(req: Request, body: UnifiedQuery):
        from .unified import lookup

        req.state.audit["query_hash"] = digest(canonical(body.model_dump()))
        return traffic.observe(
            req, await read_schedule.dispatch(req, store, lookup, body), body.collections
        )

    @router.post("/facts")
    async def query_facts(req: Request, body: ContentQuery):
        req.state.audit["query_hash"] = digest(canonical(body.model_dump()))
        return traffic.observe(
            req, await read_schedule.dispatch(req, store, search, body, "facts"), body.collections
        )

    @router.get("/docs/{doc_id}/revisions/{revision}/text")
    def read_text(
        req: Request,
        doc_id: Short,
        revision: int,
        offset: int = 0,
        limit: int = 4000,
        line: int | None = None,
        page: int | None = None,
        before: int = 0,
        asset_id: str | None = None,
    ):
        body = TextRequest(
            doc_id=doc_id,
            revision=revision,
            offset=offset,
            limit=limit,
            line=line,
            page=page,
            before=before,
            asset_id=asset_id,
        )
        with store.connect() as db:
            result = read(store, db, req.state.identity, body)
            req.state.audit.update(result["citation"])
            return result

    @router.post("/admin/reindex", status_code=202)
    def rebuild(req: Request, body: IndexRequest):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            count = reindex(db, user.id, body.collection, body.doc_id)
            return {"queued": count}

    app.include_router(router)
