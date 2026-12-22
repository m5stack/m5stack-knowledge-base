"""Check a reviewed handbook edition through an anonymous HTTPS LAN reader.

Use BASE_URL and optionally KB_CA_FILE. Supply the ready directory and the
independently approved edition digest. An optional pinned preview manifest
checks the rendered bytes against the offline build. Otherwise each advertised
frame is verified against its response headers. No originals are saved.

The catalog identifies the edition. Unchanged files retain their source
revision. A single edition cannot establish the ancestry of those revisions.
The bundle contains extraction proofs for its own manuals.
For reused external manuals we verify the approved original digest and check
page continuity and HTTP/MCP agreement without claiming a local text proof.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from benchmarks import check_center_inventory as base
from benchmarks.check_center_inventory import Pin, match, require
from kb import handbook, pdf_previews, pdf_text
from kb.center import HANDBOOK
from kb.client.center import directory
from kb.client.fetch_original import (
    FILES,
    ID,
    SHA,
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    lan_option,
    verify_reader,
)
from kb.db import canonical, digest
from kb.handbook_source import _origin
from kb.parsers import MAX_TEXT
from ops import handbook_bundle as offline

_IDENTITY = (
    "collection",
    "doc_id",
    "asset_id",
    "revision",
    "sha256",
    "source_rev",
    "distribution_notice",
)
_PAGE = (
    "handbook",
    "title",
    "family",
    "role",
    "locale",
    "redacted",
    "review_required",
    "source_url",
    "path",
    "repo",
)


def _lookup(http, **query):
    # Compare both the structured MCP response and its text mirror.
    return base.pair(http, "search", query, reviewed=True)


def _indexable(page):
    return not page.media or bool(page.media.text_sha256)


def _catalog(http, edition):
    data = _lookup(http, mode="catalog", collections=[HANDBOOK])
    overview = directory(data["catalog"], HANDBOOK)
    pages = edition.pages
    criteria = Counter(total=0, confirmed=0, review=0, unreviewed=0, important=0)
    for page in pages:
        if tests := page.handbook.tests:
            criteria["total"] += len(tests)
            criteria[page.handbook.status] += len(tests)
            criteria["important"] += sum(t.important for t in tests)
    match(
        data,
        {"outcome": "found", "total": len(pages), "index_generation": overview["index_generation"]},
        "catalog_mismatch",
    )
    match(
        overview,
        {
            "source_rev": edition.target,
            "coverage_sha256": digest(canonical(sorted((p.path, p.sha256) for p in pages))),
            "total": len(pages),
            "indexed": sum(map(_indexable, pages)),
            "held_for_review": 0,
            "with_notices": 0,
            "redacted": sum(bool(p.original_sha256) for p in pages),
            "facets": {k: Counter(getattr(p, k) for p in pages) for k in base.FACETS},
            "criteria": criteria,
        },
        "edition_mismatch",
    )
    require(overview["published_at"], "missing_publication")
    return overview


def _pin(row):
    pin = Pin(row["doc_id"], row["asset_id"], row["revision"], row.get("source_rev"), row["size_bytes"])
    require(ID.fullmatch(pin.doc_id) and ID.fullmatch(pin.asset_id), "invalid_identifier")
    require(type(pin.revision) is int and 0 < pin.revision < 2**63, "invalid_revision")
    require(type(pin.size_bytes) is int and 0 < pin.size_bytes <= 100 * 1024**2, "invalid_size")
    match(
        row,
        {
            "availability": "available",
            "current_revision": pin.revision,
            "links": {"original": pin.original},
        },
        "unavailable_file",
    )
    require(row.get("distribution_notice") in (None, "intranet_only"), "invalid_distribution")
    return pin


def _detail(http, asset_id):
    require(ID.fullmatch(asset_id), "invalid_identifier")
    row = base.pair(http, "get_original_file", {"asset_id": asset_id}, reviewed=True)
    require(_pin(row).asset_id == asset_id, "detail_mismatch")
    return row


def _files(http, edition, generation, counts):
    expected = {p.path for p in edition.pages}
    query = {
        "mode": "files",
        "collections": [HANDBOOK],
        "filters": {"source": HANDBOOK},
        "selection": "list",
        "limit": base.BATCH,
    }
    rows, ids, assets, cursors = {}, set(), set(), set()
    while True:
        listing = _lookup(http, **query)["files"]
        counts["batches"] += 1
        match(
            listing,
            {"outcome": "found", "total": len(expected), "catalog_generation": generation},
            "catalog_mismatch",
        )
        require(
            not listing.get("degraded") and 0 < len(listing["results"]) <= base.BATCH, "invalid_batch"
        )
        for row in listing["results"]:
            path = row["path"]
            require(path in expected and path not in rows, "unexpected_or_duplicate_file")
            pin = _pin(row)
            require(pin.doc_id not in ids and pin.asset_id not in assets, "duplicate_identifier")
            ids.add(pin.doc_id)
            assets.add(pin.asset_id)
            require(SHA.fullmatch(pin.source_rev), "invalid_revision")
            require(canonical(_detail(http, pin.asset_id)) == canonical(row), "detail_mismatch")
            rows[path] = row
            counts["files"] += 1
            counts["at_target" if pin.source_rev == edition.target else "other_revision"] += 1
        cursor = listing["next_cursor"]
        if cursor is None:
            require(rows.keys() == expected, "incomplete_catalog")
            return rows
        require(
            len(rows) < len(expected)
            and isinstance(cursor, str)
            and 1 <= len(cursor) <= 256
            and cursor.isprintable()
            and cursor not in cursors,
            "invalid_cursor",
        )
        cursors.add(cursor)
        query["cursor"] = cursor


def _metadata(row, page):
    expected = {
        **page.model_dump(include={"path", "locale", "title", "family", "role", "aliases", "sha256"}),
        "collection": HANDBOOK,
        "source": HANDBOOK,
        "repo": HANDBOOK,
        "kind": page.kind,
        "path_in_repo": page.path,
        "size_bytes": page.size,
        "filename": page.path.rsplit("/", 1)[-1],
        "ext": page.path.rsplit(".", 1)[-1].lower(),
        "parse_status": "ready" if _indexable(page) else "skipped",
    }
    match(row, expected, "file_metadata")
    require(("media" in row) == bool(page.media), "unexpected_media")
    if page.media:
        media = page.media.model_dump(exclude_none=True, exclude={"link_sha256", "text_sha256"})
        match(row, {"media": media}, "media_metadata")
    if page.role != "manual":
        require(
            "pdf_preview" not in row and "distribution_notice" not in row, "unexpected_pdf_metadata"
        )
    info = page.handbook
    require(row.get("redacted", False) is bool(page.original_sha256), "redaction_mismatch")
    review = info.status in ("review", "unreviewed") or info.truncated
    require(row.get("review_required", False) is review, "review_mismatch")
    require(
        not {"original_sha256", "bindings", "route", "anchor", "tests", "source_sha256"}.intersection(
            row
        ),
        "private_metadata",
    )
    if "source_url" in row:
        parts = urlsplit(row["source_url"])
        origin = _origin(f"{parts.scheme}://{parts.netloc}")
        expected_url = origin + info.route + ("#" + info.anchor if info.anchor else "")
        require(not page.original_sha256 and row["source_url"] == expected_url, "invalid_source_link")


def _candidates(http, page, entries, counts):
    """Prove each separate catalog suggestion against the product original."""
    require(
        page.role == "chip"
        and page.aliases
        and page.handbook.status == "published"
        and not page.original_sha256
        and all(b.action == "pending" for b in page.handbook.bindings)
        and isinstance(entries, list)
        and 1 <= len(entries) <= 5,
        "unexpected_candidates",
    )
    titles = {b.title.casefold() for b in page.handbook.bindings}
    model = re.split(r"[/、]", page.aliases[0], maxsplit=1)[0].casefold()
    parts = re.findall(r"\d+|[a-z]+", model)
    require(parts and any(p.isdigit() for p in parts), "invalid_candidate_model")
    pattern = re.compile(r"(?<![a-z0-9])" + r"[-_ ]?".join(parts) + r"(?![a-z0-9])")
    seen = set()
    for entry in entries:
        row = _detail(http, entry["asset_id"])
        name = row["filename"].casefold()
        exact = name in titles
        require(
            row["role"] == "component"
            and row["collection"] == "datasheets"
            and row["source"] == "product-media"
            and row["ext"] == "pdf"
            and row["sha256"] not in seen
            and (exact or pattern.search(name)),
            "wrong_candidate",
        )
        seen.add(row["sha256"])
        expected = {k: row[k] for k in (*_IDENTITY, "filename", "size_bytes", "role") if k in row}
        expected.update(match="filename" if exact else "model", review_required=True)
        if pages := (row.get("media") or {}).get("pages"):
            expected["pages"] = pages
        require(canonical(entry) == canonical(expected), "candidate_pin")
        base.verify_original(http, SimpleNamespace(sha256=row["sha256"]), _pin(row))
        counts["candidate_originals"] += 1
        counts["candidate_bytes"] += row["size_bytes"]
        counts["candidate_" + expected["match"]] += 1
    counts["chips_with_candidates"] += 1


def _bindings(http, page, row, local, external, manuals, counts):
    """Check each label but expect only one downloadable pin per distinct digest."""
    info = page.handbook
    expected = info.model_dump(exclude_none=True, exclude={"anchor", "route", "tests", "bindings"})
    labels, seen, files = [], set(), []
    links = row["handbook"].get("attachments", [])
    for ref in info.bindings:
        sha = ref.sha256
        manual = manuals.get(ref.key)
        if manual:
            require(
                manual.page_key == info.key and (ref.source_sha256 or "") == manual.sha256,
                "manual_source",
            )
            require(manual.status == ("ready" if sha else ref.action), "manual_status")
            counts["manual_" + ref.action] += 1
            label = {"title": ref.title, "status": ref.action}
            if sha in seen:
                label["same_file"] = True
                counts["same_file"] += 1
            labels.append(label)
        if not sha:
            continue
        alias = ref.source_sha256 != sha
        if sha in local:
            target = local[sha]
            require(ref.action != "new" or target["handbook"]["key"] == ref.key, "wrong_owner")
        else:
            require(manual and ref.action == "reference", "missing_owner")
            if sha not in external:
                require(
                    len(files) < len(links) and links[len(files)]["sha256"] == sha, "missing_reference"
                )
                target = _detail(http, links[len(files)]["asset_id"])
                require(
                    target["collection"] in handbook.PDF_COLLECTIONS
                    and target["role"] in handbook.MANUAL_ROLES
                    and target["ext"] == "pdf"
                    and target["sha256"] == sha,
                    "wrong_reference",
                )
                external[sha] = (target, manual.pages)
            target, pages = external[sha]
            require(pages == manual.pages, "reference_page_count")
        if manual:
            require(alias or target["size_bytes"] == manual.bytes, "manual_size")
            require(target.get("media", {}).get("pages", manual.pages) == manual.pages, "manual_pages")
        if sha in seen:
            continue
        seen.add(sha)
        counts["aliases"] += int(alias)
        role = "manual" if manual else "illustration"
        pin = {k: target[k] for k in (*_IDENTITY, "size_bytes") if k in target}
        pin.update(
            role=role,
            attachment_role=role,
            target_role=target["role"],
            title=target.get("title") or target["filename"],
            alias=alias,
            truncated=target.get("handbook", {}).get("truncated", False),
        )
        files.append(pin)
    if files:
        expected["attachments"] = files
    if labels:
        statuses = {m["status"] for m in labels}
        expected["manuals"] = labels
        expected["manual_status"] = (
            next(iter(statuses))
            if len(statuses) == 1
            else ("new" if statuses == {"reference", "new"} else "review")
        )
    if "catalog_matches" in row["handbook"]:
        entries = row["handbook"]["catalog_matches"]
        _candidates(http, page, entries, counts)
        expected["catalog_matches"] = entries
    match(row, {"handbook": expected}, "handbook_mismatch")


def _read(http, row, parts, pages, generation, counts):
    """Read one complete Markdown stream or every physical page, including empty pages."""
    pin = _pin(row)
    shared = (*_IDENTITY, "links") + (_PAGE if row["collection"] == HANDBOOK else ())
    cite = {k: row[k] for k in shared if k in row}
    total = sum(map(len, parts)) + len(parts) - 1 if parts is not None else None
    offset, line = 0, 1
    for n in range(1, (pages or 1) + 1):
        args = {**pin.identity, "limit": base.CHUNK}
        if pages:
            args["page"] = n
            cite.update(page=n, page_end=n)
            if media := row.get("media"):
                method = "ocr" if n in media["ocr_pages"] else "text"
                cite.update(pages=pages, extraction=method, filename=row["filename"])
        start = offset
        boundary = start + len(parts[n - 1]) if parts is not None else None
        while True:
            response = _lookup(http, read={**args, "offset": offset})
            match(
                response,
                {"outcome": "found", "total": 1, "index_generation": generation},
                "read_generation",
            )
            data = response["read"]
            if total is None:
                total = data["total"]
                require(type(total) is int and 0 < total <= MAX_TEXT, "invalid_text_size")
            if boundary is None:
                boundary = data["page_end_offset"]
                require(type(boundary) is int and offset <= boundary <= total, "invalid_page_offset")
            stop = min(offset + base.CHUNK, boundary)
            match(
                data,
                {
                    "offset": offset,
                    "limit": base.CHUNK,
                    "total": total,
                    "next_offset": stop if stop < boundary else None,
                    **({"page_end_offset": boundary} if pages else {}),
                },
                "read_cursor",
            )
            fragment = data["text"]
            require(isinstance(fragment, str) and len(fragment) == stop - offset, "read_length")
            if parts is not None:
                require(fragment == parts[n - 1][offset - start : stop - start], "text_mismatch")
            location = data["citation"]
            require(
                not (set(shared) - cite.keys()).intersection(location)
                and "original_sha256" not in location,
                "unexpected_metadata",
            )
            match(
                location,
                {**cite, "line_start": line, "line_end": line + fragment[:-1].count("\n")},
                "read_citation",
            )
            counts["reads"] += 1
            counts["characters"] += len(fragment)
            line += fragment.count("\n")
            offset = stop
            if offset == boundary:
                break
        if pages:
            counts["proof_pages" if parts is not None else "reference_pages"] += 1
            if n < pages:
                offset += 1
                line += 1
    require(offset == total, "incomplete_text")


def _frames(http, row, pages, manifest, counts):
    sha = row["sha256"]
    params = {"revision": row["revision"], "sha256": sha}
    path = f"{FILES}/{row['asset_id']}/pdf-pages/"
    doc = manifest.documents.get(sha) if manifest else None
    eligible = (
        row["source"] in {HANDBOOK, "product-media"}
        and row.get("media", {}).get("method") in pdf_previews.METHODS
        and not (row.get("distribution_notice") or row.get("source_review"))
    )
    # A shared digest in a combined manifest does not grant this binding preview access.
    if manifest and eligible:
        require(
            doc
            and doc.size_bytes == row["size_bytes"]
            and len(doc.pages) == pages
            and "pdf_preview" in row,
            "missing_preview",
        )
    if "pdf_preview" not in row:
        base.denial(
            http, "GET", path + "1", 404, {"detail": "PDF page image not available"}, params=params
        )
        counts["preview_unavailable"] += 1
        return
    require(eligible, "unexpected_preview")
    edge = pdf_previews.edge(pages)
    match(
        row, {"pdf_preview": {"format": "webp", "pages": pages, "max_edge": edge}}, "preview_metadata"
    )
    for number in range(1, pages + 1):
        with http.stream("GET", path + str(number), params=params) as reply:
            h = checked(reply).headers
            frame = pdf_previews.Page(
                sha256=h["x-page-sha256"],
                size_bytes=int(h["content-length"]),
                width=int(h["x-page-width"]),
                height=int(h["x-page-height"]),
            )
            require(
                not h.get("content-encoding") and max(frame.width, frame.height) <= edge,
                "preview_bounds",
            )
            match(
                h,
                {
                    "content-type": "image/webp",
                    "x-revision": str(row["revision"]),
                    "x-original-sha256": sha,
                    "x-pdf-page": str(number),
                    "x-pdf-pages": str(pages),
                    "cache-control": "private, no-store",
                    "cross-origin-resource-policy": "same-origin",
                },
                "preview_header",
            )
            if doc:
                require(frame == doc.pages[number - 1], "preview_manifest")
            raw = bytearray()
            for chunk in reply.iter_raw():
                require(len(raw) + len(chunk) <= frame.size_bytes, "preview_size")
                raw.extend(chunk)
            frame.check(bytes(raw))
        counts["preview_frames"] += 1


def _verify(http, row, parts, pages, catalog, manifest, counts):
    pin = _pin(row)
    base.verify_original(http, SimpleNamespace(sha256=row["sha256"]), pin)
    counts["originals"] += 1
    counts["bytes"] += pin.size_bytes
    if row["parse_status"] == "skipped":
        require(
            row.get("media", {}).get("method") in {"image", "restricted", "empty", "unreadable"},
            "unexpected_skip",
        )
        detail = {"detail": "Text unavailable for this revision"}
        base.denial(http, "POST", "/api/v1/search", 409, detail, json={"read": pin.identity})
        base.review_rpc(http, "search", {"read": pin.identity}, {"status": 409, **detail}, error=True)
        counts["non_text"] += 1
    else:
        require(row["parse_status"] == "ready", "not_ready")
        _read(http, row, parts, pages, catalog["index_generation"], counts)
    if pages:
        _frames(http, row, pages, manifest, counts)


def inspect_handbook(http, folder, *, target, qps=10, previews=None, previews_sha256=None):
    counts = Counter()
    report = {"status": "fail", "counts": counts, "preview_manifest": previews is not None}
    stage = "snapshot"
    pace = base.Pace(qps)
    hooks = http.event_hooks["request"]
    hooks.append(pace)
    try:
        edition = offline.load_bundle(folder)
        require(edition.target == target, "unexpected_snapshot")
        require((previews is None) == (previews_sha256 is None), "missing_preview_pin")
        manifest = pdf_previews.Library.load(previews, previews_sha256).index if previews else None
        counts["expected"] = len(edition.pages)
        stage = "identity"
        verify_reader(http)
        stage = "catalog"
        catalog = _catalog(http, edition)
        counts.update(
            indexed=catalog["indexed"],
            redacted=catalog["redacted"],
            criteria=catalog["criteria"]["total"],
        )
        rows = _files(http, edition, catalog["catalog_generation"], counts)
        manuals = {m.key: m for m in edition.manuals}
        local = {p.sha256: rows[p.path] for p in edition.pages if p.media}
        external = {}
        for page in edition.pages:
            stage = "metadata"
            row = rows[page.path]
            _metadata(row, page)
            _bindings(http, page, row, local, external, manuals, counts)
            stage = "original_and_text"
            raw = offline.read_page(folder, page)
            parts = None
            if not page.media:
                parts = [raw.decode("utf-8-sig")]
                counts["documents"] += 1
            elif page.media.text_sha256:
                parts = pdf_text.decode(
                    offline.read_text(folder, page), page.sha256, page.media.model_dump()
                )
            if page.media:
                counts[page.role] += 1
            _verify(
                http, row, parts, page.media.pages if page.media else None, catalog, manifest, counts
            )
        stage = "references"
        for row, pages in external.values():
            _verify(http, row, None, pages, catalog, manifest, counts)
            counts["external_originals"] += 1
        stage = "recheck"
        require(canonical(_catalog(http, edition)) == canonical(catalog), "publication_changed")
        report["status"] = "pass"
    except base.Mismatch as exc:
        report["error"] = str(exc)
    except Failure as exc:
        report["error"] = "request_failed"
        if "status" in exc.report:
            report["http_status"] = exc.report["status"]
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        report["error"] = "transport_error"
    except (
        OSError,
        HTTPException,
        ValueError,
        OverflowError,
        TypeError,
        AttributeError,
        LookupError,
        RecursionError,
    ):
        report["error"] = "invalid_data"
    finally:
        hooks.remove(pace)
        counts["requests"] = pace.requests
    if report["status"] != "pass":
        report["stage"] = stage
    return report


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--target", required=True, help="Approved edition digest")
    parser.add_argument(
        "--previews", type=Path, help="Absolute canonical path to the offline preview manifest"
    )
    parser.add_argument("--previews-sha256")
    parser.add_argument(
        "--qps", type=float, default=10, help="Maximum combined request starts per second"
    )
    lan_option(parser, default=True)
    args = parser.parse_args(argv)
    if not SHA.fullmatch(args.target) or not 0 < args.qps < math.inf or not math.isfinite(1 / args.qps):
        parser.error("Invalid snapshot pin or request rate")
    if (args.previews or args.previews_sha256 is not None) and (
        not args.previews or not SHA.fullmatch(args.previews_sha256 or "")
    ):
        parser.error("Provide a paired preview manifest and digest")
    try:
        with client(lan_readonly=True) as http:
            report = inspect_handbook(
                http,
                args.snapshot,
                target=args.target,
                qps=args.qps,
                previews=args.previews,
                previews_sha256=args.previews_sha256,
            )
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(True)
    except KeyboardInterrupt:
        return 130
    print(json.dumps(report, sort_keys=True))
    return int(report["status"] != "pass")


if __name__ == "__main__":
    sys.exit(main())
