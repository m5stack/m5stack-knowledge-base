"""Read-only documentation center. No page ever widens caller permissions."""

from __future__ import annotations

from collections import Counter
from urllib.parse import quote

from .db import consistent_read

CENTER = "docs-center"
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


def public_details(asset, *, show_path):
    """Never follow a document-supplied URL. A scrubbed record is a copy."""
    details = {k: asset[k] for k in ("role", "family", "title", "locale") if asset.get(k)}
    path = asset["path"]
    if asset.get("original_sha256"):
        details["redacted"] = True
    elif show_path and (url := source_url(path)):
        details["source_url"] = url
    return details


def preferred(store, db, allowed, body):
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
    from .center_search import intent

    return intent(body.q)


@consistent_read
def overview(store, db, user, *, snapshot):
    """Discover only the current, authorized tree. This call reads no page body."""
    from .files import by_collection
    from .retrieval import ready

    user.restrict("search", [CENTER])
    head = db.execute(
        "SELECT source_rev,coverage,created_at FROM snapshots WHERE collection=? AND source=? ORDER BY rowid DESC LIMIT 1",
        (CENTER, CENTER),
    ).fetchone()
    rows = by_collection(store, db, [CENTER])
    counts = {}
    for key in ("locale", "role", "family"):
        counts[key] = dict(sorted(Counter(r[key] for r in rows if r.get(key)).items()))
    return {
        "collection": CENTER,
        "source_rev": head["source_rev"] if head else None,
        "coverage_sha256": head["coverage"] if head else None,
        "published_at": head["created_at"] if head else None,
        "total": len(rows),
        "indexed": sum(1 for r in rows if ready(r)),
        "redacted": sum(1 for r in rows if r.get("original_sha256")),
        "facets": counts,
        "catalog_generation": snapshot.catalog,
        "index_generation": snapshot.index,
    }
