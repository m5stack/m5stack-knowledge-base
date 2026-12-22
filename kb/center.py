"""Read-only documentation center. No page ever widens caller permissions."""

from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter
from urllib.parse import quote, urlsplit

from .db import consistent_read

CENTER = "docs-center"
INTERNAL = "internal-docs"
LANGUAGES = "product-languages"
HANDBOOK = "embedded-handbook"
GUIDES = frozenset({CENTER, INTERNAL, LANGUAGES, HANDBOOK})
LANGUAGE_NOTICES = frozenset(
    {
        "mixed_language",
        "catalog_sku_only",
        "sku_shorthand",
        "grouped_sku",
        "shared_sku",
        "localized_name",
        "nonstandard_sku_tag",
        "partial_placeholder",
        "redacted",
    }
)
DIRECTORIES = {
    "json/start_page_cn.json": ("zh_CN", "start", "zh_CN/start"),
    "json/start_page_en.json": ("en", "start", "en/start"),
    "json/start_page_ja.json": ("ja", "start", "ja/start"),
    "json/download.json": ("multi", "download", "en/download"),
}


def source_url(path):
    if path in DIRECTORIES:
        route = DIRECTORIES[path][2]
    elif (
        path.endswith(".md")
        and path.split("/", 1)[0] in {"zh_CN", "en", "ja"}
        and ".." not in path.split("/")
    ):
        route = quote(path[:-3], safe="/")
    else:
        return None
    return "https://docs.m5stack.com/" + route


def portal_url(path, origin):
    """Build a portal link from deployment configuration, never from the Markdown."""
    if (
        not isinstance(origin, str)
        or not re.fullmatch(r"https?://[a-zA-Z0-9.\-:\[\]]+/?", origin)
        or not path.endswith(".md")
        or not path.isprintable()
        or "\\" in path
        or any(p in {"", ".", ".."} for p in path.split("/"))
    ):
        return None
    try:
        parts = urlsplit(origin)
        if parts.port == 0 or not parts.hostname or parts.netloc.endswith(":"):
            return None
    except ValueError:
        return None
    return origin.rstrip("/") + "/docs/" + quote(path, safe="/")


def public_details(asset, *, show_path):
    """Never follow a document-supplied URL. A scrubbed record is a copy."""
    details = {k: asset[k] for k in ("role", "family", "title", "locale") if asset.get(k)}
    path = asset["path"]
    if asset.get("collection") == LANGUAGES:
        details.update(
            product=asset["product"], sku=asset["sku"], series=asset["series"], review_required=True
        )
        if asset.get("language_notices"):
            details["language_notices"] = asset["language_notices"]
    if asset.get("guide_notice"):
        details.update(guide_notice=asset["guide_notice"], review_required=True)
    if asset.get("original_sha256"):
        details["redacted"] = True
    elif show_path and not asset.get("guide_review"):
        url = (
            portal_url(path, os.getenv("KB_PORTAL_ORIGIN"))
            if asset.get("collection") == INTERNAL
            else source_url(path)
        )
        if url:
            details["source_url"] = url
    return details


def manual(store, db, allowed, body, *, search_text=False, examined=None):
    """Return a single authorized manual source, respecting explicit locators first."""
    from . import operating
    from .files import by_collection

    if LANGUAGES in allowed and body.filters.keys() & {"path", "path_in_repo", "asset_id", "filename"}:
        from .catalog import filter_assets

        if filter_assets(by_collection(store, db, [LANGUAGES]), body.filters, body.include_history):
            return LANGUAGES

    # A product name can also appear in employee guides. An unqualified
    # device action belongs to the product page even if the guides match.
    if (
        search_text
        and "products-docs" in allowed
        and not body.include_history
        and body.filters.get("kind", "document") == "document"
        and body.filters.keys() <= {"product", "sku", "hardware_version", "version", "locale", "kind"}
        and operating.possible(body.q)
        and operating.named(by_collection(store, db, ["products-docs"], indexed=True), body.q)
        is not None
    ):
        return None
    if INTERNAL in allowed:
        from . import catalog, portal

        filters = body.filters
        if len(allowed) == 1 or filters.get("source") == INTERNAL or filters.get("repo") == INTERNAL:
            return INTERNAL
        if filters.get("kind", "document") == "document" and not filters.keys() & {
            "sku",
            "product",
            "hardware_version",
            "subject",
        }:
            visible = by_collection(store, db, [INTERNAL])
            if filters:
                visible = catalog.filter_assets(visible, filters, body.include_history)

            def passage_match(query):
                from .retrieval import ready

                try:
                    with store.connect(index=True) as idx:
                        return portal.joint_evidence(idx, query, ready, examined=examined)
                except sqlite3.DatabaseError:
                    # Let the normal internal lookup report the unavailable
                    # index. Never fall through to a different source or model.
                    return True

            if visible and filters.keys() & {"path", "path_in_repo", "asset_id", "family", "filename"}:
                return INTERNAL
            if visible and portal.preferred(
                visible,
                body.q,
                passages=passage_match if search_text else None,
                index=portal.document_index(store),
            ):
                # A tool guide and a hardware product may share a name.
                # Consult physical files only on an explicit shape lookup.
                if not search_text and catalog.shape_request(body.q):
                    groups = [name for name in allowed if name not in GUIDES]
                    sources = by_collection(store, db, groups, indexed=True)
                    if catalog.available_shape(sources, body.q, filters, body.include_history):
                        return None
                return INTERNAL
    return CENTER if preferred(store, db, allowed, body, search_text=search_text) else None


def preferred(store, db, allowed, body, *, search_text=False):
    """Separate instructional evidence from product, code, and hardware records."""
    if CENTER not in allowed:
        return False
    if len(allowed) == 1:
        return True
    filters = body.filters
    if filters.keys() & {"path", "path_in_repo", "asset_id", "family"}:
        # Only route an explicit locator if a visible document actually matches.
        # Product pages and guides can have the same language or prefix.
        from .catalog import filter_assets
        from .files import by_collection

        return bool(filter_assets(by_collection(store, db, [CENTER]), filters, body.include_history))
    if filters.get("source") == CENTER or filters.get("role") in (
        "tutorial",
        "example",
        "service",
        "reference",
        "guide",
    ):
        return True
    if filters.get("kind", "document") != "document" or filters.keys() & {
        "sku",
        "hardware_version",
        "subject",
    }:
        return False
    from . import center_search

    if center_search.intent(body.q):
        return True
    if not search_text or not center_search.task_request(body.q):
        return False
    from .catalog import filter_assets
    from .files import by_collection
    from .retrieval import ready

    visible = by_collection(store, db, [CENTER], indexed=True)
    rows = filter_assets(visible, filters, body.include_history)
    if not all(map(ready, rows)):
        rows = [a for a in rows if ready(a)]
    return center_search.task_subject(body.q, rows)


@consistent_read
def overview(store, db, user, collection=CENTER, *, snapshot):
    """Discover only the current, authorized tree. This call reads no page body."""
    from .files import by_collection
    from .retrieval import ready

    if collection not in GUIDES:
        raise ValueError("Unknown documentation source")
    user.restrict("search", [collection])
    head = db.execute(
        "SELECT source_rev,coverage,created_at FROM snapshots WHERE collection=? AND source=? ORDER BY rowid DESC LIMIT 1",
        (collection, collection),
    ).fetchone()
    rows = by_collection(store, db, [collection])
    counts = {}
    keys = ["locale", "role", "family"]
    if collection == LANGUAGES:
        keys.append("series")
    extra = {}
    if collection == HANDBOOK:
        from .handbook import counts as criterion_counts

        extra["criteria"] = criterion_counts(r for r in rows if ready(r))
    for key in keys:
        counts[key] = dict(sorted(Counter(r[key] for r in rows if r.get(key)).items()))
    return {
        "collection": collection,
        "source_rev": head["source_rev"] if head else None,
        "coverage_sha256": head["coverage"] if head else None,
        "published_at": head["created_at"] if head else None,
        "total": len(rows),
        "indexed": sum(1 for r in rows if ready(r)),
        "held_for_review": sum(1 for r in rows if r.get("guide_review")),
        "with_notices": sum(1 for r in rows if r.get("guide_notice") or r.get("language_notices")),
        "redacted": sum(1 for r in rows if r.get("original_sha256")),
        "facets": counts,
        **extra,
        "catalog_generation": snapshot.catalog,
        "index_generation": snapshot.index,
    }
