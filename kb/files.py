"""Shared catalog operations for HTTP, Web and MCP."""

from __future__ import annotations

import hmac
import json
import re
import sqlite3
from bisect import bisect_left
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Form, Header, Request, Response, UploadFile
from pydantic import Field, field_validator

from . import (
    attachment_labels,
    attachment_words,
    center,
    design_directory,
    dimensions,
    file_constraints,
    guide_review,
    handbook_terms,
    linked_attachments,
    media,
    page_filename,
    pdf_previews,
    picture_requests,
    protocol_files,
    read_schedule,
    structure_requests,
    traffic,
    uiflow_examples,
    uiflow_review,
)
from .access import Collection, Identity, Model, Short, relative
from .catalog import (
    _JOINT_ROLES,
    CatalogView,
    _skus,
    _spelling,
    _validate,
    filter_assets,
    pdf_delivery,
    resolve_query,
    select_files,
    single_page_code,
)
from .db import advance, audit, canonical, check, consistent_read, digest, now, setting, transaction
from .originals import (
    ASSET,
    BINARY_TYPES,
    TEXT_TYPES,
    Blob,
    _bound_artwork,
    as_asset,
    blob_path,
    check_revision,
    current,
    document_key,
    extension,
    language_page,
    lookup,
    metadata,
    notices,
    publish,
    serving_asset,
    serving_descriptions,
    source_notice,
    stage,
    unavailable,
    valid_blob,
    verified_bytes,
    verify_index_source,
)


class Query(Model):
    q: str = Field(default="", max_length=2048)
    collections: list[Collection] | None = Field(default=None, min_length=1, max_length=128)
    filters: dict = Field(default_factory=dict, max_length=32)
    include_history: bool = False
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("filters")
    @classmethod
    def validate_filters(cls, value):
        # 意图分流也会使用过滤值。提前验证，保留请求原文用于游标绑定。
        _validate(value)
        return value


class FileQuery(Query):
    selection: Literal["one", "list"] | None = None
    cursor: Short | None = None
    evidence_collections: list[Collection] | None = Field(default=None, min_length=1, max_length=128)


class Directory(Model):
    collection: Collection
    path: str = ""
    commit: Short | None = None
    author: Short | None = None
    doc_date: Short | None = None
    cursor: Short | None = None
    limit: int = Field(default=20, ge=1, le=100)


class DocumentUpdate(Model):
    markdown: str
    metadata: dict = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=0, strict=True)


Revision = Annotated[int, Field(ge=1, le=2**63 - 1, strict=True)]


class Rollback(Model):
    revision: Revision
    expected_revision: Revision


def _refresh_catalog(cache, db):
    # Read the generations and change counts from the same SQLite snapshot.
    # A restore rotates the cursor secret. An older writer or an operation
    # spanning collections leaves a gap. Both require a complete refresh.
    values = dict(
        db.execute(
            """SELECT k,v FROM settings
            WHERE k IN ('catalog_generation','index_generation','cursor_secret')
               OR k GLOB 'touch:*'"""
        )
    )
    version = tuple(values.pop(k) for k in ("catalog_generation", "index_generation", "cursor_secret"))
    counts = {k[6:]: int(v) for k, v in values.items()}
    old = cache.get("version")
    prior = cache.get("counts", {})
    if old and old[2] == version[2] and prior.keys() <= counts.keys():
        steps = [int(version[i]) - int(old[i]) for i in (0, 1)]
        changes = {key: value - prior.get(key, 0) for key, value in counts.items()}
        if (
            min(steps) >= 0
            and sum(steps) == sum(changes.values())
            and all(delta >= 0 for delta in changes.values())
        ):
            changed = {key for key, delta in changes.items() if delta}
            if media.PRODUCTS in changed:
                changed.add(media.PROTOCOLS)
            if changed.intersection({media.PRODUCTS, media.DRAWINGS, media.IMAGES}):
                changed.add("schematic-desc")
            cache.pop("pdf_proofs", None)
            cache.pop("portal_index", None)
            cache.pop("directories", None)
            for key in changed:
                cache["collections"].pop(key, None)
                cache["parts"].pop(key, None)
            cache["views"] = {
                names: view for names, view in cache["views"].items() if changed.isdisjoint(names)
            }
            cache.update(version=version, counts=counts)
            return
    cache.clear()
    cache.update(version=version, counts=counts, collections={}, views={}, parts={})


def by_collection(store, db, allowed, *, indexed=False, browse=False):
    """Decode each authorized collection once per manifest/index generation.

    The caller has already computed a fresh allowlist. Only the raw rows for
    those collections participate. All projections and grants stay request-local.
    Browsing selects the default releases of a single collection before
    partitioning by display path. It never uses the search postings.
    """
    if browse and (indexed or len(allowed) != 1):
        raise ValueError("Browsing requires one collection without search postings")
    if not allowed:
        return []
    with store.catalog_lock:
        version = tuple(
            db.execute("""SELECT
          (SELECT v FROM settings WHERE k='catalog_generation'),
          (SELECT v FROM settings WHERE k='index_generation'),
          (SELECT v FROM settings WHERE k='cursor_secret')""").fetchone()
        )
        # A replacement Store can share this cache across app instances.
        if (
            store.catalog.get("pdf_review") is not store.pdf_review
            or store.catalog.get("guide_review") is not store.guide_review
        ):
            store.catalog.clear()
        if store.catalog.get("version") != version:
            _refresh_catalog(store.catalog, db)
            store.catalog["pdf_review"] = store.pdf_review
            store.catalog["guide_review"] = store.guide_review
        if indexed:
            key = tuple(allowed)
            views = store.catalog["views"]
            if key in views:
                result = views.pop(key)
                views[key] = result
                return result
        sections = store.catalog["collections"]
        missing = [c for c in allowed if c not in sections]
        if missing:
            sql = (
                ASSET
                + """ AND revision=current_revision
                          AND collection IN (SELECT value FROM json_each(?))
                          ORDER BY collection,d.path,asset_id"""
            )
            groups = {name: [] for name in missing}
            heads = {
                r[0][5:]: r[1]
                for r in db.execute("SELECT k,v FROM settings WHERE k LIKE 'head:code:%'")
            }
            for row in db.execute(sql, (canonical(missing),)):
                asset = as_asset(row)
                collection = asset["collection"]
                if collection != "schematic-desc":
                    asset = store.serving_asset(asset)
                if collection in heads:
                    asset["is_current"] = asset.get("commit") == heads[collection]
                groups[collection].append(asset)
            if descriptions := groups.get("schematic-desc"):
                groups["schematic-desc"] = serving_descriptions(store, db, descriptions)
            if "uiflow2-docs" in groups:
                from .uiflow_navigation import mark_common_inputs

                mark_common_inputs(db, groups["uiflow2-docs"])
            sections.update(groups)
        if browse:
            (name,) = allowed
            directories = store.catalog.setdefault("directories", {})
            if name not in directories:
                directories[name] = _DirectoryIndex(filter_assets(sections[name], {}))
            return directories[name]
        if not indexed:
            return [item for name in allowed for item in sections[name]]
        parts = store.catalog["parts"]
        for name in allowed:
            if name not in parts:
                rows = sections[name]
                if name == media.PROTOCOLS:
                    rows = _current_protocols(db, rows)
                parts[name] = CatalogView(rows)
        view = CatalogView.combine(parts[name] for name in allowed)
        if len(views) >= 16:
            del views[next(iter(views))]
        views[key] = view
        return view


def link(asset_id):
    return {"original": f"/api/v1/files/{asset_id}/original"}


def _current_protocols(db, rows):
    """Prune invalidated bindings even during the gap between two sync steps.

    A protocol-only library can have its own standalone files. As soon as
    product pages are managed here, check each pinned relationship against
    the current manifest. Never use one valid parent to validate a sibling.
    """
    if (
        not rows
        or not db.execute(
            "SELECT 1 FROM documents WHERE collection=? LIMIT 1", (media.PRODUCTS,)
        ).fetchone()
    ):
        return rows

    def current(source):
        if not source.get("evidence_path"):
            return True
        ref = _evidence_page(
            db,
            media.PRODUCTS,
            source["evidence_path"],
            source.get("evidence_source_rev"),
            source.get("evidence_sha256"),
        )
        return ref and all(ref[k] == source.get(k) for k in ("product", "sku"))

    result = []
    for item in rows:
        if peers := item.get("protocol_sources"):
            live = [source for source in peers if current(source)]
            if not live:
                continue
            if len(live) != len(peers):
                # Grouped labels on an attachment still describe the
                # original publication. Keep them only for validation.
                item = dict(
                    item,
                    protocol_sources=live,
                    related_products=[x["product"] for x in live],
                    _published_owners=tuple((x["product"], x["sku"]) for x in peers),
                )
        elif not current(item):
            continue
        result.append(item)
    return result


def _evidence_page(db, collection, path, revision, sha, historical=False):
    # Legacy references did not pin bytes. A conflicting historical digest makes
    # their line ambiguous, including when an old path is reused by another document.
    # (collection, path) is unique, so only superseded revisions can conflict.
    return db.execute(
        """SELECT c.show_path,d.doc_id,a.asset_id,a.revision,a.sha256,a.size_bytes,a.parse_status,a.indexed_version,
                  json_extract(a.metadata,'$.product') product,json_extract(a.metadata,'$.sku') sku
           FROM documents d JOIN assets a USING(doc_id)
           JOIN collections c ON c.id=d.collection
           WHERE d.collection=:collection AND c.channel='sync' AND d.path=:path AND d.deleted_at IS NULL
             AND (a.revision=d.current_revision OR (:history AND :sha IS NOT NULL)) AND a.availability='available'
             AND json_extract(a.metadata,'$.source_rev')=:revision
             AND CASE WHEN :sha IS NOT NULL THEN a.sha256=:sha ELSE NOT EXISTS (
                 SELECT 1 FROM documents owner JOIN assets old USING(doc_id)
                 WHERE owner.collection=:collection AND owner.current_revision>1
                   AND old.revision<owner.current_revision AND old.sha256 IS NOT a.sha256
                   AND json_extract(old.metadata,'$.path')=:path
                   AND json_extract(old.metadata,'$.source_rev')=:revision
             ) END""",
        {
            "collection": collection,
            "path": path,
            "revision": revision,
            "sha": sha,
            "history": historical,
        },
    ).fetchone()


def _citation(ref, origin, revision, line):
    from .parsers import PARSER_VERSION

    if not ref or ref["parse_status"] != "ready" or ref["indexed_version"] != PARSER_VERSION:
        return None
    return {
        "collection": origin,
        "doc_id": ref["doc_id"],
        "asset_id": ref["asset_id"],
        "revision": ref["revision"],
        "sha256": ref["sha256"],
        "source_rev": revision,
        "line_start": line,
        "line_end": line,
        "parser_version": PARSER_VERSION,
    }


def _shared_sources(db, pages, sources, item, filters):
    """Select only the requested product. A stale link cannot fall back to a sibling."""
    product, sku = filters.get("product"), filters.get("sku")
    citations = []
    for source in sources:
        if product and _spelling(product) != _spelling(source["product"]):
            continue
        if sku and sku.casefold() != source["sku"].casefold():
            continue
        revision = source.get("evidence_source_rev") or item["source_rev"]
        key = ("products-docs", source["evidence_path"], revision, source["evidence_sha256"])
        if key not in pages:
            pages[key] = _evidence_page(db, *key)
        ref = pages[key]
        if not ref or any(ref[k] != source[k] for k in ("product", "sku")):
            continue
        cite = _citation(ref, "products-docs", revision, source["evidence_line"])
        if cite:
            citations.append({"product": ref["product"], "sku": ref["sku"], "citation": cite})
    if citations:
        item["source_citations"] = citations
        # A query for a part or filename alone never selects one product,
        # even when just one page is currently readable.
        if (product or sku) and len(citations) == 1:
            item["source_citation"] = citations[0]["citation"]
    elif product or sku:
        # A product was requested but its own page is no longer eligible.
        # A later, unfiltered detail lookup must not offer a sibling instead.
        item["source_unavailable"] = True


def _language_reference(store, db, asset, proof):
    # Product permissions govern the citation only. The private Markdown is
    # never a search result, downloadable asset or readable text destination.
    ref = language_page(db, asset, historical=asset["revision"] < asset["current_revision"])
    if not ref or not valid_blob(blob_path(store, ref["sha256"]), ref["sha256"], ref["size_bytes"]):
        return None
    path = asset["evidence_path"]
    owner = db.execute(
        """SELECT c.show_path FROM assets a JOIN documents d USING(doc_id)
           JOIN collections c ON c.id=d.collection
           WHERE d.collection='products-docs' AND c.channel='sync' AND d.path=?
             AND d.deleted_at IS NULL AND a.revision=d.current_revision AND a.availability='available'
             AND json_extract(a.metadata,'$.product')=? AND json_extract(a.metadata,'$.sku')=?""",
        ("static/zh_CN/" + path.split("/", 2)[2], asset["product"], asset["sku"]),
    ).fetchone()
    if not owner:
        return None
    return {
        "repo": "nuxt-m5-docs",
        "source_rev": asset["evidence_source_rev"],
        "locale": ref["locale"],
        **({"path_in_repo": path} if owner["show_path"] else {}),
        "sha256": ref["sha256"],
        "line": asset["evidence_line"],
        "column": proof["column"],
        "line_sha256": proof["line_sha256"],
    }


def project(store, db, user, asset, *, links=True, pages=None, filters=None, evidence_collections=None):
    private = {
        "indexed_version",
        "_published_owners",
        "language_parent_sha256",
        "handbook",
        "source_references",
        "schematic_sources",
        "schematic_notice",
    }
    item = {k: v for k, v in asset.items() if k not in private}
    uiflow_review.annotate(item, asset)
    # Several separately cited product paths may contain the very same
    # export. Keep their IDs and citations separate. Only report equality
    # inside the authorized collection, without disclosing sibling names.
    if (
        item["collection"] == "design-sources"
        and item.get("role") == "mechanical"
        and item.get("sha256")
        and item["collection"] in user.allowed("files.read")
        and db.execute(
            """SELECT 1 FROM assets a JOIN documents d USING(doc_id)
               WHERE a.sha256=? AND d.collection=? AND d.doc_id<>?
                 AND d.deleted_at IS NULL AND a.revision=d.current_revision
                 AND a.availability='available' AND json_extract(a.metadata,'$.role')='mechanical'
               LIMIT 1""",
            (item["sha256"], item["collection"], item["doc_id"]),
        ).fetchone()
    ):
        item["shared_design_bytes"] = True
    if asset["collection"] in center.GUIDES:
        show = db.execute(
            "SELECT show_path FROM collections WHERE id=?", (asset["collection"],)
        ).fetchone()[0]
        if asset["collection"] == center.HANDBOOK:
            from . import handbook

            item.update(handbook.details(store, db, user, asset, show_path=show))
        else:
            item.update(center.public_details(asset, show_path=show))
        item.pop("original_sha256", None)
    if (
        item["collection"] in {"product-pdfs", "product-images"}
        and item.get("role") == "dimension"
        and item.get("source") == "product-media"
        and item.get("sha256")
        and item.get("product")
        and item["collection"] in user.allowed("files.read")
        and db.execute(
            """SELECT 1 FROM assets a JOIN documents d USING(doc_id)
               WHERE a.sha256=? AND d.collection=? AND d.deleted_at IS NULL
                 AND a.revision=d.current_revision AND a.availability='available'
                 AND json_extract(a.metadata,'$.source')='product-media'
                 AND json_extract(a.metadata,'$.product')<>? LIMIT 1""",
            (item["sha256"], item["collection"], item["product"]),
        ).fetchone()
    ):
        # An identical drawing may show the bare board in one product and
        # just one component of another kit. Do not infer common dimensions.
        item["shared_dimension_bytes"] = True
    # The initial pilot referenced product pages. Other connectors explicitly
    # identify a synchronized source at the same revision as the target.
    if media := item.get("media"):
        item["media"] = {k: v for k, v in media.items() if k not in {"text_sha256", "link_sha256"}}
        if proof := item["media"].pop("language_proof", None):
            item["match_scope"] = proof["purpose"]
            if proof["purpose"] == "packaging_reference":
                item["review_required"] = True
            if "products-docs" in user.allowed("text.read") and (
                not evidence_collections or "products-docs" in evidence_collections
            ):
                if ref := _language_reference(store, db, asset, proof):
                    item["source_reference"] = ref
                else:
                    item["source_unavailable"] = True
        if media.get("context") in {"comparison", "protocol_section"}:
            item["review_required"] = True
            item["match_scope"] = media["context"]
    origin = item.pop("evidence_collection", "products-docs")
    path = item.pop("evidence_path", None)
    line = item.pop("evidence_line", None)
    sha = item.pop("evidence_sha256", None)
    revision = item.pop("evidence_source_rev", None)
    item.pop("license_ref", None)
    item.pop("attribution_ref", None)
    if "licenses" in user.allowed("files.read"):
        for name, role, ref, notice_revision in notices(asset):
            document = source_notice(db, role, ref, notice_revision)
            if not document:
                continue
            item[name + "_file"] = {
                "collection": "licenses",
                "filename": ref["path"].rsplit("/", 1)[-1],
                "source_rev": notice_revision,
                **dict(document),
            }
    drawings = item.pop("drawing_sources", None)
    sources = item.pop("product_sources", None) or item.pop("protocol_sources", None) or drawings
    if (
        sources
        and "products-docs" in user.allowed("text.read")
        and (not evidence_collections or "products-docs" in evidence_collections)
    ):
        _shared_sources(db, {} if pages is None else pages, sources, item, filters or {})
    if (
        path
        and (not evidence_collections or origin in evidence_collections)
        and any(origin in user.allowed(scope) for scope in ("files.read", "search", "text.read"))
    ):
        # Several leads often share a page. Deduplicate within this response only.
        if pages is None:
            pages = {}
        key = (origin, path, revision or item.get("source_rev"), sha)
        if item.get("media", {}).get("legacy"):
            key += (True,)
        if key not in pages:
            pages[key] = _evidence_page(db, *key)
        ref = pages[key]
        if (
            ref
            and revision
            and origin == "products-docs"
            and (
                (item.get("product") and item["product"] != ref["product"])
                or (
                    item.get("sku")
                    and item["sku"] != ref["sku"]
                    # A pinned source page may now cover additional boards.
                    # Joining the citation must not enlarge the file's own SKU.
                    and not (
                        (item.get("media") or (item["collection"] == "design-sources" and sha))
                        and item["sku"] in _skus(dict(ref))
                    )
                )
            )
        ):
            ref = None
        if ref:
            item["evidence_collection"] = origin
            if ref["show_path"]:
                item["evidence_path"] = path
            if line is not None:
                item["evidence_line"] = line
                if (
                    origin in user.allowed("text.read")
                    and (cite := _citation(ref, origin, revision or item["source_rev"], line))
                    and not (drawings and item.get("source_unavailable"))
                ):
                    item.setdefault("source_citation", cite)
                    if (
                        item["collection"] == "design-sources"
                        and item["source_citation"] == cite
                        and (directory := design_directory.reference(store, asset, ref, cite))
                    ):
                        item["source_references"] = [directory]
    if item["availability"] == "available":
        p = blob_path(store, item["sha256"])
        try:
            present = not p.is_symlink() and p.stat().st_size == item["size_bytes"]
        except OSError:
            present = False
        if not present:
            unavailable(store, db, item["sha256"], item["size_bytes"])
            item["availability"] = "unavailable"
        elif links:
            item["links"] = link(item["asset_id"])
            if item["collection"] in user.allowed("files.read") and (
                preview := pdf_previews.metadata(store, asset)
            ):
                item["pdf_preview"] = preview
    if item.get("role") == "dimension":
        dimensions.file_notice(store, db, user, asset, item)
    return item


def page(db, user, query, generation, rows):
    request = query.model_dump(exclude={"cursor"}, mode="json")
    prefix = canonical([user.id, user.version, generation, request])
    secret = setting(db, "cursor_secret").encode()

    def sign(start):
        return (
            str(start) + "." + hmac.digest(secret, (prefix + ":" + str(start)).encode(), "sha256").hex()
        )

    offset = 0
    if query.cursor:
        value = query.cursor.partition(".")[0]
        check(value.isascii() and value.isdecimal() and query.cursor.isascii(), 400, "Invalid cursor")
        offset = int(value)
        check(hmac.compare_digest(query.cursor, sign(offset)), 409, "Cursor expired, repeat the query")
    end = offset + query.limit
    return rows[offset:end], sign(end) if end < len(rows) else None


def named_file(q, hints=None):
    """A recognized suffix distinguishes file references from dotted API names."""
    raw = q.strip()
    if "." in raw and extension(raw) in TEXT_TYPES | BINARY_TYPES:
        return True
    if hints is None:
        hints = resolve_query([], q)
    return any(extension(hints.get(k, "")) in TEXT_TYPES | BINARY_TYPES for k in ("filename", "path"))


def named_pdf_delivery(store, db, user, query):
    """Filename tokens can look like test instructions, guide titles or model revisions."""
    if not (name := pdf_delivery(query.q)):
        return False
    allowed = user.restrict("files.read", query.collections, query.filters)
    return bool(allowed and name in by_collection(store, db, allowed, indexed=True).files)


_INVENTORY = re.compile(
    r"(?:请\s*)?(?:帮我\s*)?(?:列出|列一下|查找|查一下|找一下|给我|查|找)?\s*"
    r"(.{1,160}?)\s*(?:的\s*)?(?:(?:所有|全部)\s*(?:的\s*)?(?:产品\s*)?(?:资料|文件)|"
    r"(?:产品\s*)?(?:资料|文件)列表)\s*[?？。]?"
)


def inventory_target(store, db, allowed, query):
    """A whole product can be named Guide Rail or contain a staff tool's name."""
    if media.PRODUCTS not in allowed or not ("资料" in query.q or "文件" in query.q):
        return
    if not (match := _INVENTORY.fullmatch(" ".join(query.q.split()))):
        return
    from . import product_pages

    subject = match[1].strip()
    if product_pages._SKU.fullmatch(subject):
        return subject
    pages = by_collection(store, db, [media.PRODUCTS], indexed=True)
    if product_pages.named(pages, subject):
        return subject


def _inventory_page(store, user, query, subject, assets, result):
    """Offer the product page itself for a printed variant with no files of its own."""
    from . import product_pages
    from .retrieval import ready

    if (
        query.filters
        or query.include_history
        or not product_pages._SKU.fullmatch(subject)
        or media.PRODUCTS not in user.allowed("text.read") & user.allowed("search")
        or query.evidence_collections
        and media.PRODUCTS not in query.evidence_collections
    ):
        return
    pages = {a["asset_id"]: a for a in assets if a["collection"] == media.PRODUCTS and ready(a)}
    if not pages:
        return
    try:
        with store.connect(index=True) as idx:
            matches = list(product_pages._headers(idx, pages, subject))
    except sqlite3.Error:
        return
    if len(matches) != 1 or len(matches[0][1]) < 2:
        return
    page, codes, _, _ = matches[0]
    code = next(c for c in codes if c.casefold() == subject.casefold())
    result.update(
        outcome="ambiguous",
        resolved_filters={"sku": code},
        match_scope="product_page",
        requested_sku=code,
        review_required=True,
        clarification=f"{code} 与其他型号共用产品页。未找到已确认属于 {code} 的独立文件。",
        results=[page],
    )


def _page_choices(db, user, assets, query, raw, result):
    """An exact SKU miss may suggest its verified page, never a sibling SKU."""
    filters = result["resolved_filters"]
    role, code = filters.get("role"), filters.get("sku")
    if (
        role not in {"dimension", "gallery", "pinout", "manual"}
        or not code
        or query.filters
        or query.include_history
        or filters.keys() - {"role", "ext", "product", "sku"}
        or media.PRODUCTS not in user.allowed("text.read")
        or (query.evidence_collections and media.PRODUCTS not in query.evidence_collections)
        or not single_page_code(raw["q"], code)
    ):
        return
    available = [
        a
        for a in assets
        if a.get("role") == role
        and a.get("source") == "product-media"
        and a["collection"] in {media.IMAGES, media.PDFS}
    ]
    # Keep the full page binding, including the exact source and digest.
    fields = ("product", "sku", "evidence_path", "evidence_source_rev", "evidence_sha256")
    grouped = {}
    for asset in available:
        label = asset.get("sku")
        if (
            asset.get("media", {}).get("grouped")
            and not asset["media"].get("legacy")
            and asset.get("evidence_collection") == media.PRODUCTS
            and label != code
            and code in _skus({"sku": label})
        ):
            grouped.setdefault(tuple(asset.get(k) for k in fields), []).append(asset)
    if len(grouped) != 1:
        return
    origin, rows = grouped.popitem()
    product, group, path, revision, sha = origin
    if not all(origin) or filters.get("product", product) != product:
        return
    page = _evidence_page(db, media.PRODUCTS, path, revision, sha)
    if not page or page["product"] != product or page["sku"] != group:
        return
    # Some tables assign a separate drawing to each edition. A generic
    # picture alongside those drawings cannot fill a gap for one SKU.
    if any(a.get("evidence_path") == path and not a.get("media", {}).get("grouped") for a in available):
        return
    eligible = [
        a
        for a in rows
        if a.get("evidence_line")
        and a["availability"] == "available"
        and _citation(page, media.PRODUCTS, revision, a["evidence_line"])
    ]
    choices = select_files(
        eligible, {"filters": {**filters, "sku": group, "product": product}, "selection": "list"}
    )
    media.order_attachments(choices, query.q)
    if not choices["results"]:
        return
    choices.update(match_scope="product_page", requested_sku=code, review_required=True)
    if query.selection != "list":
        choices.update(
            outcome="ambiguous",
            clarification=f"{group} 共用 {product} 产品页。以下是页面附件，无法确认适用于 {code}。请核对型号和版次。",
        )
    result.update(choices)


def attachment_target(allowed, query):
    """Narrow the view to the requested original. General guides retain their own path."""
    q = query.q
    if not q:
        return None
    if page_filename.requested(q):
        collections = (media.PDF_COLLECTIONS | {media.IMAGES}).intersection(allowed)
        if collections:
            return sorted(collections), page_filename
    if label := attachment_labels.request(q):
        return ([label.collection] if label.collection in allowed else []), label
    # File-level constraints are applied after establishing page order,
    # including a historical edition or an explicitly mixed collection set.
    if media.IMAGES in allowed and picture_requests.requested(q):
        return [media.IMAGES], picture_requests
    if (
        "design-sources" in allowed
        and not query.include_history
        and not query.filters.keys() & {"repo", "path_in_repo", "family", "locale"}
        and not re.search(r"验收|厂测|交付|测试标准|文档中心|入门教程|guide for", q, re.IGNORECASE)
        and structure_requests.requested(q)
    ):
        return ["design-sources"], structure_requests
    return None


def resolve_attachment(store, db, resolver, assets, query, allowed):
    """Permit an image to use PDF role evidence only inside the file grant."""
    if (
        resolver is picture_requests
        and media.DRAWINGS in allowed
        and (not query.evidence_collections or media.DRAWINGS in query.evidence_collections)
        and picture_requests.needs_drawings(query.q)
    ):
        drawings = by_collection(store, db, [media.DRAWINGS], indexed=True)
        return resolver.select(assets, query, drawings=drawings)
    return resolver.select(assets, query)


def _schematic_images(store, db, allowed, query, result, conditions):
    """Consider image originals before pagination, retaining explicit formats."""
    if (
        media.IMAGES not in allowed
        or media._PDF.search(query.q)
        or query.filters.get("kind") not in {None, "image"}
        or query.filters.get("role") not in {None, "schematic"}
        or query.filters.get("ext", "").lower() == "pdf"
        or not media._SCHEMATIC.search(query.q)
        or not (
            result["resolved_filters"].get("kind") in {"schematic_pdf", "image"}
            or media._board_part(query.q)
        )
    ):
        return result
    images = by_collection(store, db, [media.IMAGES], indexed=True)
    drawings = ()
    if (
        media.DRAWINGS in allowed
        and (not query.evidence_collections or media.DRAWINGS in query.evidence_collections)
        and any(picture_requests._board_parts(query.q))
    ):
        drawings = by_collection(store, db, [media.DRAWINGS], indexed=True)
    pictures = picture_requests.select(images, query, drawings=drawings, schematic=True)
    if not pictures or not pictures["results"]:
        return result
    if conditions:
        pictures["results"] = [r for r in pictures["results"] if conditions.accepts(r)]
        if not pictures["results"]:
            return result
    if not result["results"]:
        return pictures

    # A PDF already includes its page previews. Keep other editions
    # distinct. A grouped album cannot prove a further board revision.
    def covered(image):
        # Preview rows often lack the release number printed on the PDF.
        parts = {role for role, _ in picture_requests._named_parts(image)}
        return any(
            image.get("product") == row.get("product")
            and (
                image.get("media", {}).get("legacy")
                and row.get("hardware_version")
                and not row.get("media", {}).get("legacy")
                or image.get("sku") == row.get("sku")
                and all(
                    not image.get(k) or image[k] == row.get(k) for k in ("hardware_version", "version")
                )
            )
            and (not parts or row.get("role") in parts)
            for row in result["results"]
        )

    extra = [r for r in pictures["results"] if not r.get("media", {}).get("grouped") and not covered(r)]
    if extra:
        result["results"].extend(extra)
        result["resolved_filters"].pop("kind", None)
        if query.selection != "list" and not re.search(
            r"全部|所有|列出|列表|\b(?:all|list)\b", query.q, re.IGNORECASE | re.ASCII
        ):
            result.update(outcome="ambiguous", clarification="请确认所需的产品版次和图纸格式。")
    return result


def named_attachment(store, db, allowed, query):
    """A visible product and explicit file request can override an incidental guide hint."""
    if (
        query.collections
        and set(query.collections) & center.GUIDES
        or query.filters.keys()
        & {"source", "repo", "role", "family", "path", "path_in_repo", "asset_id", "filename", "locale"}
        or handbook_terms.files_only(allowed, query)
        or re.search(
            r"验收|厂测|交付|测试标准|如何|文档中心|入门教程|guide for", query.q, re.IGNORECASE
        )
        or not (topic := linked_attachments.target(query))
    ):
        return False
    names = sorted(topic.names.intersection(allowed))
    if not names:
        return False
    visible = by_collection(store, db, names, indexed=True)
    return linked_attachments.has_owner(visible, query.q)


@consistent_read
def find_files(store, db, user: Identity, query: FileQuery, *, snapshot):
    from . import product_languages

    allowed = user.restrict("files.read", query.collections, query.filters)
    requested_collections = allowed
    check(query.q.strip() or query.filters, 400, "Provide q or filters")
    generation = snapshot.catalog
    if query.evidence_collections:
        user.restrict("search", query.evidence_collections)
    original_query = query
    conditions = file_constraints.parse(query.q)
    if conditions and not (query := conditions.bind(original_query)):
        _, cursor = page(db, user, original_query, generation, [])
        return {
            "outcome": "not_found",
            "resolved_filters": original_query.filters,
            "clarification": "文件条件冲突或无法完整识别，请指定明确的型号、版本和文件格式。",
            "results": [],
            "total": 0,
            "next_cursor": cursor,
            "catalog_generation": generation,
        }
    raw = query.model_dump(exclude_none=True)
    # A known filename, even a versioned or multilingual one, must pass
    # catalog checks. A guide merely mentioning its stems is not that file.
    literal = named_file(query.q) or named_pdf_delivery(store, db, user, query)
    attachment = not literal and media.media_terms(query.q)
    protocol = attachment and attachment[0] != {media.MANUALS} and protocol_files.request(query.q)
    example = uiflow_examples.request(query.q)
    inventory = inventory_target(store, db, allowed, query)
    specific = None
    handbook = handbook_terms.files_only(allowed, query)
    if not (inventory or example or handbook) and (target := attachment_target(allowed, query)):
        names, resolver = target
        if isinstance(resolver, attachment_labels.Label):
            attachment_view = by_collection(store, db, names, indexed=True)

            def verified(row, filters):
                item = project(store, db, user, row, links=False, filters=filters)
                return attachment_labels.bound_label(store, row, item.get("source_citation"))

            specific = resolver.select(attachment_view, query, verified=verified)
        elif resolver is page_filename or not (literal or protocol):
            attachment_view = by_collection(store, db, names, indexed=True)
            specific = resolve_attachment(store, db, resolver, attachment_view, query, allowed)
    installer = (
        not (literal or example or handbook or protocol or specific)
        and not (query.collections and set(query.collections) & center.GUIDES)
        and attachment_words.executable(query.q)
    )
    guide = None
    if handbook:
        guide = center.HANDBOOK
    elif not (attachment or example or specific or installer):
        if product_languages.requested(allowed, query):
            guide = center.LANGUAGES
        elif not (literal or inventory):
            guide = center.manual(store, db, allowed, query)
            if guide == center.CENTER and named_attachment(store, db, allowed, query):
                guide = None
    if specific is not None:
        assets, result = attachment_view, specific
    elif installer and "exe" not in BINARY_TYPES:
        # EXE files are not in the archive allowlist. In particular do not
        # substitute a flash image or a similarly named document.
        assets = ()
        result = select_files([], raw)
        result["clarification"] = "原件库暂未收录 EXE 安装程序，请核对产品页中的发布链接。"
    elif guide == center.HANDBOOK:
        from .handbook_search import file_matches

        assets = by_collection(store, db, [guide], indexed=True)
        result = file_matches(assets, query, literal=literal)
    elif example:
        allowed = [name for name in allowed if name == media.UIFLOW]
        assets = by_collection(store, db, allowed, indexed=True)
        result = uiflow_examples.select(assets, raw, example)
    elif protocol:
        names = [c for c in allowed if c in protocol]
        assets = by_collection(store, db, names, indexed=True)
        proofs = user.allowed("text.read") & {media.PRODUCTS, media.PROTOCOLS}
        if query.evidence_collections:
            proofs = proofs.intersection(query.evidence_collections)
        sources = by_collection(store, db, sorted(proofs), indexed=True)
        result = protocol_files.select(store, db, assets, sources, query, citation=_citation)
    elif guide:
        filters = query.filters
        if guide == center.INTERNAL:
            from .portal import rank_files
        elif guide == center.LANGUAGES:
            from .product_languages import rank_files
        else:
            from .center_search import document_filters, rank_files

            filters = document_filters(query.q, filters)

        assets = filter_assets(by_collection(store, db, [guide]), filters, query.include_history)
        if query.q.strip() and not query.filters.get("path"):
            assets = [a for a in assets if guide_review.eligible(a, query)]
        ranked = rank_files(assets, query.q.strip())
        found = len(ranked) == 1 or query.selection == "list"
        result = {
            "results": ranked,
            "resolved_filters": filters,
            "outcome": "not_found" if not ranked else "found" if found else "ambiguous",
        }
        if result["outcome"] == "ambiguous":
            result["clarification"] = "Choose a specific language, guide, or path."
    else:
        # Do not feed thousands of incidental tutorial aliases into hardware disambiguation.
        if query.q.strip() and not literal and not query.filters.get("path"):
            allowed = [name for name in allowed if name not in center.GUIDES]
        allowed, raw = media.files(allowed, raw, literal)
        assets = by_collection(store, db, allowed, indexed=True)
        subject = None
        if attachment:
            assets = media.matching_attachments(assets, attachment[0], query.q)
            if attachment[1].get("role") == "dimension":
                subject = media.dimension_subject(query.q)
            if subject:
                assets = [a for a in assets if dimensions.current_file(store, db, user, a)]
        if conditions and conditions.exclude:
            result = select_files(assets, raw, accepts=conditions.accepts)
        else:
            result = select_files(assets, raw)
        if not literal and (not attachment or attachment[0] == {media.DRAWINGS}):
            result = _schematic_images(store, db, requested_collections, query, result, conditions)
        if literal and result["outcome"] == "not_found" and "design-sources" in allowed:
            result = structure_requests.model_filename(assets, query) or result
        if attachment:
            media.order_attachments(result, query.q)
            if attachment[1].get("role") == "dimension":
                media.prefer_dimension_pdf(result, query)
            if result["outcome"] == "not_found":
                _page_choices(db, user, assets, query, raw, result)
            if attachment[1].get("role") == "manual":
                media.review_handbook(result)
        if result["outcome"] == "ambiguous" and not query.include_history and query.selection != "list":
            media.same_original(result, assets, query.q)
        if (
            subject
            and subject.lastgroup == "base"
            and query.selection != "list"
            and any(dimensions.multiple_bases(a) for a in result["results"])
        ):
            result.update(outcome="ambiguous", clarification="请说明要查挂墙底座，还是积木适配件。")
        if inventory and result["outcome"] == "not_found":
            _inventory_page(store, user, query, inventory, assets, result)
    if (
        result["outcome"] == "not_found"
        and not (guide or example or inventory or literal or installer or specific)
        and (topic := linked_attachments.target(query))
    ):
        names = [c for c in requested_collections if c in topic.names]
        if names and (topic.family != "protocol" or media.PRODUCTS in user.allowed("text.read")):
            visible = by_collection(store, db, names, indexed=True)
            result = linked_attachments.select(visible, query, topic) or result
    if (
        result["outcome"] == "not_found"
        and user.allowed("search")
        and not (guide or example or protocol or installer or specific)
    ):
        from .retrieval import follow_component

        result = follow_component(store, db, user, query, assets, result)
    rows = result["results"]
    if conditions:
        rows = [r for r in rows if conditions.accepts(r)]
        if not rows:
            result = {"outcome": "not_found", "resolved_filters": result["resolved_filters"]}
    result["total"] = len(rows)
    # 元件手册候选依赖规格证据；后台索引完成时目录代次可能不变。
    cursor_generation = (generation, snapshot.index) if "trace" in result else generation
    rows, result["next_cursor"] = page(db, user, original_query, cursor_generation, rows)
    pages = {}
    result["results"] = [
        project(
            store,
            db,
            user,
            a,
            links=result["outcome"] == "found",
            pages=pages,
            filters=result["resolved_filters"],
            evidence_collections=query.evidence_collections,
        )
        for a in rows
    ]
    result["catalog_generation"] = generation
    return result


def attach_drawings(store, db, user, body, result, plan, files):
    """Resolve cited originals in this caller's current file scope only."""
    evidence = [
        item for item in result["results"] if item.get("citation", {}).get("drawing_references")
    ]
    if not evidence:
        return files
    allowed = user.allowed("files.read") & {media.DRAWINGS, media.IMAGES}
    if body.collections:
        allowed.intersection_update(body.collections)
    if plan and plan.collections:
        allowed.intersection_update(plan.collections)
    if not allowed:
        return files
    descriptions = {}
    projected = {}
    images = {}
    for item in evidence:
        citation = item["citation"]
        for ref in citation["drawing_references"]:
            collection = media.DRAWINGS if ref["role"] == "pdf" else media.IMAGES
            if collection not in allowed:
                continue
            asset_id = citation["asset_id"]
            if asset_id not in descriptions:
                descriptions[asset_id] = store.serving_asset(lookup(db, asset_id))
            key = asset_id, collection, ref["sha256"]
            if key not in projected:
                desc = descriptions[asset_id]
                source = next(
                    (
                        s
                        for s in desc["schematic_sources"]
                        if s["sha256"] == ref["sha256"] and s["role"] == ref["role"]
                    ),
                    None,
                )
                row = source and _bound_artwork(store, db, desc, source)
                projected[key] = project(store, db, user, row) if row else {}
                if row and collection == media.IMAGES:
                    images[row["asset_id"]] = row
            if "links" in projected[key]:
                if notice := projected[key].get("distribution_notice"):
                    ref["distribution_notice"] = citation["distribution_notice"] = notice
                ref.update(
                    {
                        k: projected[key][k]
                        for k in ("collection", "asset_id", "revision", "filename", "links")
                    }
                )
    # An automatic second arm can ask for the sheet behind a component.
    # Only disambiguate against its exact original, with the same constraints.
    if (
        not files
        or files["outcome"] != "ambiguous"
        or result["outcome"] != "found"
        or body.files
        or plan.selection
        or plan.include_history
        or "asset_id" in plan.filters
        or result["results"][0] is not evidence[0]
        or len(media._SCHEMATIC.findall(plan.q)) != 1
        or _JOINT_ROLES.search(plan.q.casefold())
        or files["resolved_filters"].get("kind") != "schematic_pdf"
        or files["resolved_filters"].get("product") != evidence[0]["product"]
    ):
        return files
    refs = evidence[0]["citation"]["drawing_references"]
    ids = {ref.get("asset_id") for ref in refs}
    if len(ids) == 1 and media.DRAWINGS in allowed and (image := images.get(next(iter(ids)))):
        drawings = by_collection(store, db, [media.DRAWINGS], indexed=True)
        if pdf := picture_requests.cited_pdf(image, drawings, plan):
            ids = {pdf["asset_id"]}
    if len(ids) == 1 and ids.intersection(r["asset_id"] for r in files["results"]):
        pin = {**plan.filters, "asset_id": ids.pop()}
        bound = find_files(store, db, user, plan.model_copy(update={"filters": pin}))
        if bound["outcome"] == "found":
            return bound
    return files


def _display_path(row):
    if row["collection"] == "uiflow2-docs":
        return row["path"]
    return row.get("path_in_repo") or row["path"]


class _DirectoryIndex:
    """One raw reference per visible release, one key per direct parent.

    Only store source paths. Missing paths, intermediate prefixes, cursors,
    projected results and access decisions never populate the index.
    """

    def __init__(self, rows):
        groups = {}
        for row in rows:
            # Preserve release order, which can differ from display path order.
            groups.setdefault(_display_path(row).rpartition("/")[0], []).append(row)
        self.files = {parent: tuple(group) for parent, group in groups.items()}
        self.parents = tuple(sorted(self.files))

    def folders(self, prefix):
        folders = set()
        for i in range(bisect_left(self.parents, prefix), len(self.parents)):
            parent = self.parents[i]
            if not parent.startswith(prefix):
                break
            if parent:
                folders.add(parent[len(prefix) :].partition("/")[0])
        return folders


@consistent_read
def directory(store, db, user: Identity, query: Directory, *, snapshot):
    filters = {k: v for k, v in {"author": query.author, "doc_date": query.doc_date}.items() if v}
    allowed = user.restrict("files.read", [query.collection], filters)
    generation = snapshot.catalog
    path = relative(query.path.removesuffix("/"), root=True)
    prefix = path + "/" if path else ""
    if query.commit:
        filters["commit"] = query.commit
    if filters:
        # Author ambiguity and pinned commits must see the full collection
        # before release selection. Never cache a filtered subset.
        folders = set()
        files = []
        for row in filter_assets(by_collection(store, db, allowed), filters):
            display = _display_path(row)
            if display.startswith(prefix):
                name, slash, _ = display[len(prefix) :].partition("/")
                if slash:
                    folders.add(name)
                else:
                    files.append(row)
    else:
        index = by_collection(store, db, allowed, browse=True)
        folders = index.folders(prefix)
        files = index.files.get(path, ())
    items = files
    if folders:
        items = [{"name": n, "path": prefix + n} for n in sorted(folders)]
        items.extend(files)
    results, cursor = page(db, user, query, generation, items)
    pages = {}
    return {
        "catalog_generation": generation,
        "path": path,
        "collection": query.collection,
        "total": len(items),
        "directories": [r for r in results if "asset_id" not in r],
        "results": [project(store, db, user, r, pages=pages) for r in results if "asset_id" in r],
        "next_cursor": cursor,
    }


def authorize_asset(store, db, user, asset_id):
    user.require("files.read")
    item = lookup(db, asset_id)
    check(item and item["collection"] in user.allowed("files.read"), 404, "Original not found")
    return serving_asset(store, db, item, verify=True)


def revision_header(value, expected=None):
    if value is not None:
        check(re.fullmatch(r'"[0-9]{1,16}"|[0-9]{1,16}', value), 400, "Invalid If-Match")
        number = int(value.strip('"'))
        check(expected is None or number == expected, 400, "Inconsistent revision conditions")
        return number
    return expected


def write(store, user, collection, key, values, data, *, expected=None, create=False):
    user.require("write")
    with store.connect() as db:
        if not isinstance(key, str) or ("path" in values and not isinstance(values["path"], str)):
            raise ValueError("Invalid key or path")
        check(
            db.execute(
                "SELECT 1 FROM collections WHERE id=? AND channel='upload'", (collection,)
            ).fetchone(),
            403,
            "Read-only source",
        )
        key = document_key(key)
        before = current(db, collection, key)
        old = json.loads(before["metadata"]) if before else {}
        path = relative(values.get("path") or old.get("path") or (key.replace(":", "_") + ".md"))
        check(
            user.can_write(collection, key, path)
            and (not before or user.can_write(collection, key, old["path"])),
            403,
            "Outside write grant",
        )
        check(
            not set(values)
            & {
                "source",
                "source_rev",
                "repo",
                "commit",
                "path_in_repo",
                "evidence_collection",
                "evidence_path",
                "evidence_line",
                "evidence_sha256",
                "evidence_source_rev",
                "license_ref",
                "attribution_ref",
                "product_sources",
            },
            400,
            "Source fields reserved for connectors",
        )
        if not create:
            check(path.lower().endswith((".md", ".txt")), 415, "Markdown requires a text file")
        # Do not stage already-stale bytes or merge metadata from a different
        # base. Publication checks the revision again inside the write lock.
        check_revision(before, expected, create)
        merged = metadata(collection, key, {**old, **values, "path": path})
        blob = stage(store, path, data)
        with transaction(db):
            return publish(
                db, collection, key, merged, blob, identity=user, expected=expected, create=create
            )


def job_receipt(db, user: Identity, job_id: str, *, allow_admin=False):
    job = db.execute(
        """SELECT j.job_id,j.status,j.error,j.actor,j.created_at,j.updated_at,a.asset_id,
        a.revision,a.doc_id,a.parse_status,d.collection,d.doc_key,d.path FROM jobs j JOIN assets a
        USING(asset_id) JOIN documents d USING(doc_id) WHERE job_id=? AND d.deleted_at IS NULL""",
        (job_id,),
    ).fetchone()
    check(
        job
        and (
            (allow_admin and "admin.read" in user.policy.scopes)
            or (
                job["actor"] == user.id
                and user.can_write(job["collection"], job["doc_key"], job["path"])
            )
        ),
        404,
        "Unknown job",
    )
    user.recheck(db)
    return {k: v for k, v in dict(job).items() if k not in {"actor", "doc_key", "path"}}


def register_files(app, store):
    router = APIRouter(prefix="/api/v1")

    @router.post("/files/search")
    async def search(req: Request, query: FileQuery):
        req.state.audit["query_hash"] = digest(canonical(query.model_dump()))
        return traffic.observe(
            req, await read_schedule.dispatch(req, store, find_files, query), query.collections
        )

    @router.get("/files")
    async def browse(
        req: Request,
        collection: Collection,
        path: str = "",
        commit: str | None = None,
        author: str | None = None,
        doc_date: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ):
        query = Directory(
            collection=collection,
            path=path,
            commit=commit,
            author=author,
            doc_date=doc_date,
            limit=limit,
            cursor=cursor,
        )
        req.state.audit.update(collection=collection, query_hash=digest(canonical(query.model_dump())))
        return await read_schedule.dispatch(req, store, directory, query)

    @router.get("/files/{asset_id}")
    def detail(req: Request, asset_id: str):
        with store.connect() as db:
            asset = authorize_asset(store, db, req.state.identity, asset_id)
            req.state.audit.update(asset)
            return project(store, db, req.state.identity, asset)

    @router.get("/files/{asset_id}/pdf-pages/{page}")
    def preview(req: Request, asset_id: str, page: str, revision: str, sha256: str):
        with store.connect() as db:
            user = req.state.identity
            asset = authorize_asset(store, db, user, asset_id)
            req.state.audit.update(asset)
            check(
                re.fullmatch("[1-9][0-9]{0,3}", page)
                and re.fullmatch("[1-9][0-9]{0,15}", revision)
                and re.fullmatch("[0-9a-f]{64}", sha256)
                and sorted(req.query_params.multi_items())
                == [("revision", revision), ("sha256", sha256)],
                400,
                "Expected a single revision, original digest and physical page",
            )
            pin = pdf_previews.metadata(store, asset)
            number = int(page)
            check(pin and number <= pin["pages"], 404, "PDF page image not available")
            check(
                asset["revision"] == int(revision) and sha256 == asset["sha256"],
                409,
                "PDF preview reference has changed",
            )
            verify_index_source(store, db, asset)
            try:
                frame, data = store.pdf_previews.frame(sha256, number)
            except (OSError, ValueError):
                # A damaged derivative must not change the original's availability.
                check(False, 503, "PDF page image could not be verified")
            user.recheck(db)
            current = authorize_asset(store, db, user, asset_id)
            check(
                current.get("sha256") == sha256
                and current["revision"] == int(revision)
                and pdf_previews.metadata(store, current) == pin,
                409,
                "PDF preview reference has changed",
            )
            return Response(
                data,
                media_type="image/webp",
                headers={
                    "Cross-Origin-Resource-Policy": "same-origin",
                    "X-Page-SHA256": frame.sha256,
                    "X-Original-SHA256": sha256,
                    "X-Revision": revision,
                    "X-PDF-Page": page,
                    "X-PDF-Pages": str(pin["pages"]),
                    "X-Page-Width": str(frame.width),
                    "X-Page-Height": str(frame.height),
                },
            )

    @router.get("/files/{asset_id}/original")
    def original(req: Request, asset_id: str):
        with store.connect() as db:
            user = req.state.identity
            asset = authorize_asset(store, db, user, asset_id)
            data = verified_bytes(store, db, asset)
            user.recheck(db)
            authorize_asset(store, db, user, asset_id)
            req.state.audit.update(asset)
            return Response(
                data,
                media_type="application/octet-stream",
                headers={
                    "Content-Disposition": "attachment; filename*=UTF-8''"
                    + quote(asset["filename"], safe=""),
                    "ETag": '"' + asset["sha256"] + '"',
                    "X-Content-SHA256": asset["sha256"],
                    **(
                        {"X-KB-Distribution-Notice": asset["distribution_notice"]}
                        if asset.get("distribution_notice")
                        else {}
                    ),
                },
            )

    @router.post("/collections/{collection}/files", status_code=202)
    def upload(req: Request, collection: Collection, file: UploadFile, metadata: str = Form("{}")):
        user = req.state.identity
        user.require("write")
        values = json.loads(metadata)
        check(isinstance(values, dict), 400, "Expected metadata object")
        filename = relative(file.filename or "")
        check("/" not in filename, 400, "Expected a filename")
        path = values.setdefault("path", filename)
        check(
            isinstance(path, str) and path.rsplit("/", 1)[-1] == filename,
            400,
            "Filename does not match path",
        )
        key = values.pop("doc_key", None) or (filename if path == filename else "path-" + digest(path))
        return write(
            store, user, collection, key, values, file.file.read(store.max_bytes + 1), create=True
        )

    @router.put("/collections/{collection}/docs/{doc_key}")
    def update(
        req: Request,
        collection: Collection,
        doc_key: Short,
        body: DocumentUpdate,
        if_match: str | None = Header(None),
    ):
        expected = revision_header(if_match, body.expected_revision)
        return write(
            store,
            req.state.identity,
            collection,
            doc_key,
            body.metadata,
            body.markdown.encode(),
            expected=expected,
        )

    @router.get("/jobs/{job_id}")
    def job(req: Request, job_id: str):
        with store.connect() as db:
            return job_receipt(db, req.state.identity, job_id, allow_admin=True)

    @router.delete("/admin/docs/{doc_id}")
    def delete(
        req: Request,
        doc_id: str,
        expected_revision: int | None = None,
        if_match: str | None = Header(None),
    ):
        user = req.state.identity
        user.require("admin.write")
        expected = revision_header(if_match, expected_revision)
        check(expected is not None, 428, "Expected revision required")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            row = db.execute(
                "SELECT * FROM documents WHERE doc_id=? AND deleted_at IS NULL", (doc_id,)
            ).fetchone()
            check(row, 404, "Unknown document")
            check(row["current_revision"] == expected, 409, "Revision conflict")
            db.execute("UPDATE documents SET deleted_at=? WHERE doc_id=?", (now(), doc_id))
            advance(db, collection=row["collection"])
            audit(
                db,
                user.id,
                "withdraw",
                200,
                collection=row["collection"],
                doc_id=doc_id,
                revision=expected,
            )
        return {"status": "deleted"}

    @router.post("/admin/docs/{doc_id}/rollback")
    def rollback(req: Request, doc_id: str, body: Rollback):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db:
            row = db.execute(
                ASSET + "AND a.doc_id=? AND revision=?", (doc_id, body.revision)
            ).fetchone()
            check(row, 404, "Unknown revision")
            blob = None
            if row["sha256"]:
                verified_bytes(store, db, as_asset(row))
                blob = Blob(row["sha256"], row["size_bytes"])
            with transaction(db):
                return publish(
                    db,
                    row["collection"],
                    row["doc_key"],
                    json.loads(row["metadata"]),
                    blob,
                    identity=user,
                    expected=body.expected_revision,
                    rollback=True,
                    force=True,
                )

    app.include_router(router)
