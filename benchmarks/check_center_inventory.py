"""Verify an entire prepared documentation center via a single authorized reader.

Set BASE_URL and KB_TOKEN_FILE, or choose --lan-readonly on a trusted HTTPS LAN.
Supply the prepare directory with --snapshot. Both HTTP and MCP must see the
same center, paginated files, and revision-pinned text. --originals also hashes
the admitted file bytes over HTTP, without following upstream links or saving
copies. Use --internal for a screened staff snapshot and the unified search
surface. The request budget is shared across all calls, including guest lookup.

By default every page must be readable and no undeclared tutorial decisions
are accepted. For docs-center only, --guide-review and --guide-review-sha256
bind expected holds and notices to a separately approved local decision file.
Never infer a decision from the service or the ambient review configuration.

The directory source_rev identifies the publication. A file's source_rev
identifies its last change and can predate even the bundle's direct parents.
Verify the latter against the citation on every read and report the difference
in aggregate. One bundle alone cannot establish the ancestry of older commits.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb import guide_review as guides
from kb.center import INTERNAL, portal_url
from kb.client.center import directory
from kb.client.fetch_original import (
    FILES,
    ID,
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    guide_fields,
    lan_option,
    metadata,
    verify_reader,
)
from kb.db import canonical, digest
from kb.importer import read_local
from ops import portal_source
from ops.center_source import COLLECTION, LIMIT, load_bundle, read_page

BATCH = 100
CHUNK = 16_000
REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
SHA = re.compile("[a-f0-9]{64}")
FACETS = ("locale", "family", "role")
HELD_FIELDS = frozenset(
    [
        "asset_id",
        "availability",
        "collection",
        "created_at",
        "current_revision",
        "doc_id",
        "doc_key",
        "ext",
        "family",
        "filename",
        "guide_review",
        "kind",
        "locale",
        "mime",
        "parse_status",
        "path",
        "path_in_repo",
        "redacted",
        "repo",
        "review_required",
        "revision",
        "role",
        "sha256",
        "size_bytes",
        "source",
        "source_rev",
        "title",
    ]
)


class Mismatch(Exception):
    """Only constant local labels can reach the report."""


def require(condition, label):
    if not condition:
        raise Mismatch(label)


def match(data, expected, label):
    # Compare typed JSON, so e.g. a boolean cannot stand in for a count.
    require(canonical({key: data[key] for key in expected}) == canonical(expected), label)


def reviewed_pages(bundle, path, pin, counts):
    """Parse only the pinned bytes. A stale rule must fail, even if the service calls it 'changed'."""
    require(
        not isinstance(bundle, portal_source.Bundle)
        and path is not None
        and isinstance(pin, str)
        and SHA.fullmatch(pin),
        "invalid_review_arguments",
    )
    path = Path(path)
    raw = read_local(path.parent, path.name, LIMIT)
    require(hashlib.sha256(raw).hexdigest() == pin, "review_digest")
    data = json.loads(raw, object_pairs_hook=guides._unique)
    require(isinstance(data, dict) and data, "invalid_review")
    pages = {p.path: p.sha256 for p in bundle.pages}
    current = {}
    historical = other = 0
    for key, decisions in data.items():
        # Same syntax and decision vocabulary as GuideReview.from_env, without
        # opening its environment-selected path or rewriting process state.
        product = key.startswith("static/zh_CN/")
        allowed = (
            {"approved", "wrong_link"} if product else guides.REASONS | guides.NOTICES | {"approved"}
        )
        require(
            (product or key.startswith(("zh_CN/", "en/", "ja/")))
            and key.endswith(".md")
            and key.isprintable()
            and not any(c in key for c in "\\%?#")
            and not any(part in ("", ".", "..") for part in key.split("/"))
            and isinstance(decisions, dict)
            and decisions
            and all(
                SHA.fullmatch(sha) and isinstance(code, str) and code in allowed
                for sha, code in decisions.items()
            ),
            "invalid_review",
        )
        if product:
            other += len(decisions)
            continue
        require(key in pages, "review_path_missing")
        require(pages[key] in decisions, "review_revision_missing")
        current[key] = decisions[pages[key]]
        historical += len(decisions) - 1
    require(current, "missing_center_decisions")
    counts.update(
        reviewed_paths=len(current),
        historical_decisions=historical,
        other_collection_decisions=other,
        held_for_review=sum(code in guides.REASONS for code in current.values()),
        with_notices=sum(code in guides.NOTICES for code in current.values()),
        held_verified=0,
        notices_read=0,
    )
    return current


class Pace:
    """One clock for HTTP, MCP and streaming. Time spent idle never earns a burst."""

    def __init__(self, qps):
        self.interval = 1.0 / qps
        self.next_start = 0.0
        self.requests = 0

    def __call__(self, request):
        while (delay := self.next_start - time.monotonic()) > 0:
            time.sleep(delay)
        self.next_start = time.monotonic() + self.interval
        self.requests += 1


@dataclass(frozen=True)
class Pin:
    doc_id: str
    asset_id: str
    revision: int
    source_rev: str
    size_bytes: int

    @property
    def original(self):
        return f"{FILES}/{self.asset_id}/original"

    @property
    def identity(self):
        return {"doc_id": self.doc_id, "asset_id": self.asset_id, "revision": self.revision}


def review_rpc(http, tool, args, expected, *, error=False):
    # A withheld page must not leak through the MCP text mirror. The usual
    # client reads only structuredContent and collapses failures into codes.
    envelope = {"jsonrpc": "2.0", "id": 1}
    response = checked(
        http.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={**envelope, "method": "tools/call", "params": {"name": tool, "arguments": args}},
        )
    )
    result = {
        "isError": error,
        "structuredContent": expected,
        "content": [{"type": "text", "text": canonical(expected)}],
    }
    require(
        canonical(response.json(object_pairs_hook=guides._unique))
        == canonical({**envelope, "result": result}),
        "http_mcp_disagree",
    )


def pair(http, tool, args, *, internal=False, reviewed=False):
    if internal:
        if tool == "docs_center":
            query, key = {"mode": "catalog", "collections": [INTERNAL]}, "catalog"
        elif tool == "find_files":
            query, key = {"mode": "files", **args}, "files"
        else:
            query, key = {"read": args}, "read"
        body = checked(http.post("/api/v1/search", json=query)).json()
        other = metadata(http, True, "search", query)
        require(canonical(body) == canonical(other), "http_mcp_disagree")
        return body[key]
    if tool == "docs_center":
        body = checked(http.get("/api/v1/center")).json()
    elif tool in ("find_files", "get_original_file"):
        body = metadata(http, False, tool, args)
    elif tool == "search":
        body = checked(http.post("/api/v1/search", json=args)).json()
    else:
        url = f"/api/v1/docs/{args['doc_id']}/revisions/{args['revision']}/text"
        params = {k: v for k, v in args.items() if k not in ("doc_id", "revision")}
        body = checked(http.get(url, params=params)).json()
    if reviewed:
        review_rpc(http, tool, args, body)
    else:
        other = metadata(http, True, tool, args)
        require(canonical(body) == canonical(other), "http_mcp_disagree")
    return body


def overview(http, bundle, decisions):
    internal = isinstance(bundle, portal_source.Bundle)
    name = INTERNAL if internal else COLLECTION
    data = directory(pair(http, "docs_center", {}, internal=internal, reviewed=bool(decisions)), name)
    facets = {name: Counter(getattr(page, name) for page in bundle.pages) for name in FACETS}
    expected = {
        "collection": name,
        "source_rev": bundle.target,
        "coverage_sha256": digest(canonical(sorted((page.path, page.sha256) for page in bundle.pages))),
        "total": len(bundle.pages),
        "indexed": len(bundle.pages),
        "redacted": sum(page.original_sha256 is not None for page in bundle.pages),
        "facets": facets,
    }
    if not internal:
        held = sum(reason in guides.REASONS for reason in decisions.values())
        expected["indexed"] -= held
        if decisions or "held_for_review" in data:
            expected["held_for_review"] = held
        if decisions or "with_notices" in data:
            expected["with_notices"] = sum(reason in guides.NOTICES for reason in decisions.values())
    match(data, expected, "center_mismatch")
    return data


def check_public(data, page, path, decision):
    internal = isinstance(page, portal_source.Page)
    name = INTERNAL if internal else COLLECTION
    expected = {"collection": name, "path": path, "sha256": page.sha256, "title": page.title}
    expected.update({k: getattr(page, k) for k in FACETS})
    held = decision in guides.REASONS
    if held:
        expected.update(guide_review=decision, review_required=True)
    elif decision in guides.NOTICES:
        expected.update(guide_notice=decision, review_required=True)
    elif not internal:
        require(
            not {"guide_review", "guide_notice", "review_required"}.intersection(data),
            "undeclared_review",
        )
    if held or decision in guides.HIDE_ALIASES:
        require(not {"aliases", "related_products"}.intersection(data), "hidden_aliases")
    match({"collection": data["collection"], **guide_fields(data)}, expected, "page_mismatch")
    redacted = page.original_sha256 is not None
    require(data.get("redacted", False) is redacted, "redaction_mismatch")
    require("original_sha256" not in data, "private_metadata")
    if redacted or held:
        require("source_url" not in data, "private_metadata")
    elif internal:
        if origin := os.getenv("KB_PORTAL_ORIGIN"):
            expected_url = portal_url(page.path, origin)
            require(expected_url and data.get("source_url") == expected_url, "source_link_mismatch")
    else:
        require(data["source_url"] == page.source_url, "source_link_mismatch")


def pin_file(row, page, decision):
    check_public(row, page, page.path, decision)
    held = decision in guides.REASONS
    internal = isinstance(page, portal_source.Page)
    pin = Pin(row["doc_id"], row["asset_id"], row["revision"], row["source_rev"], row["size_bytes"])
    require(ID.fullmatch(pin.doc_id) and ID.fullmatch(pin.asset_id), "invalid_identifier")
    require(type(pin.revision) is int and 1 <= pin.revision < 2**63, "invalid_revision")
    require(REVISION.fullmatch(pin.source_rev), "invalid_revision")
    require(type(pin.size_bytes) is int and pin.size_bytes > 0, "invalid_file_size")
    match(
        row,
        {
            "path_in_repo": ("doc/" if internal else "static/") + page.path,
            "source": INTERNAL if internal else COLLECTION,
            "kind": "document",
            "current_revision": pin.revision,
            "availability": "reference_only" if held else "available",
            "parse_status": "skipped" if held else "ready",
        },
        "file_mismatch",
    )
    if decision:
        match(
            row,
            {
                "repo": "nuxt-m5-docs",
                "filename": page.path.rsplit("/", 1)[-1],
                "ext": "md",
                "mime": "text/markdown",
            },
            "review_metadata",
        )
    if held:
        # Reject any extra channel (including embedded bytes or snippets)
        # in the metadata-only record of a held tutorial.
        require(row.keys() <= HELD_FIELDS, "unexpected_held_metadata")
    else:
        require(row["links"]["original"] == pin.original, "invalid_original_link")
    return pin


def enumerate_files(http, bundle, generation, counts, decisions):
    internal = isinstance(bundle, portal_source.Bundle)
    expected = {page.path: page for page in bundle.pages}
    pins = {}
    docs, assets, cursors = set(), set(), set()
    query = {
        "collections": [INTERNAL if internal else COLLECTION],
        "filters": {"kind": "document"},
        "selection": "list",
        "limit": BATCH,
    }
    while True:
        data = pair(http, "find_files", query, internal=internal, reviewed=bool(decisions))
        match(
            data,
            {"outcome": "found", "total": len(expected), "catalog_generation": generation},
            "catalog_mismatch",
        )
        rows = data["results"]
        require(data.get("degraded", False) is False, "catalog_degraded")
        require(isinstance(rows, list) and 0 < len(rows) <= BATCH, "invalid_batch")
        for row in rows:
            path = row["path"]
            require(path in expected and path not in pins, "unexpected_or_duplicate_path")
            decision = decisions.get(path)
            pin = pin_file(row, expected[path], decision)
            if decision:
                detail = pair(http, "get_original_file", {"asset_id": pin.asset_id}, reviewed=True)
                require(canonical(detail) == canonical(row), "review_detail_mismatch")
            require(pin.doc_id not in docs and pin.asset_id not in assets, "duplicate_identifier")
            pins[path] = pin
            docs.add(pin.doc_id)
            assets.add(pin.asset_id)
            counts["files"] += 1
            counts[
                "pages_at_target" if pin.source_rev == bundle.target else "pages_other_revision"
            ] += 1
        counts["find_pairs"] += 1
        cursor = data["next_cursor"]
        if cursor is None:
            require(pins.keys() == expected.keys(), "incomplete_catalog")
            return pins
        require(
            len(pins) < len(expected)
            and isinstance(cursor, str)
            and 1 <= len(cursor) <= 256
            and cursor.isprintable()
            and cursor not in cursors,
            "invalid_cursor",
        )
        cursors.add(cursor)
        query["cursor"] = cursor


def verify_search(http, page, pin, decision, generation):
    """An explicit path may open a cautionary example, never a held page."""
    filters = {"path": page.path}
    body = pair(
        http,
        "search",
        {
            "mode": "search",
            "collections": [COLLECTION],
            "filters": filters,
            "limit": 1,
            "retrieval": "local",
        },
        reviewed=True,
    )
    require(body.get("degraded", False) is False, "review_search_degraded")
    held = decision in guides.REASONS
    expected = {
        "index_generation": generation,
        "resolved_filters": filters,
        "index_status": {"reference_only": 1} if held else {"ready": 1},
        "outcome": "not_found" if held else "found",
        "total": 0 if held else 1,
        "retrieval": {
            "requested": "local",
            "route": "local",
            "reason": "docs_center",
            "embedding": False,
            "judge": False,
        },
    }
    if "degraded" in body:
        expected["degraded"] = False
    if held:
        require(canonical(body) == canonical({**expected, "results": []}), "held_search_visible")
        return
    match(body, expected, "review_search")
    require(isinstance(body["results"], list) and len(body["results"]) == 1, "review_search_missing")
    hit = body["results"][0]
    require(
        hit["type"] == "passage" and hit.get("review_required", False) is (decision in guides.NOTICES),
        "review_search_notice",
    )
    citation = hit["citation"]
    check_public(citation, page, "static/" + page.path, decision)
    match(citation, {**pin.identity, "source_rev": pin.source_rev}, "review_search_citation")
    require(citation["links"]["original"] == pin.original, "invalid_original_link")


def denial(http, method, url, status, expected, **kwargs):
    # Do not consume a successful original, or accept a login failure, stale
    # citation, generic 409, or an error carrying additional response data.
    with http.stream(method, url, **kwargs) as response:
        require(
            response.status_code == status
            and "Location" not in response.headers
            and "Content-Disposition" not in response.headers,
            "denial_status",
        )
        data = bytearray()
        for part in response.iter_bytes():
            require(len(data) + len(part) <= 4096, "denial_size")
            data.extend(part)
        require(
            canonical(json.loads(data, object_pairs_hook=guides._unique)) == canonical(expected),
            "denial_body",
        )


def verify_held(http, pin):
    detail = {"detail": "Text unavailable for this revision"}
    url = f"/api/v1/docs/{pin.doc_id}/revisions/{pin.revision}/text"
    denial(http, "GET", url, 409, detail, params={"asset_id": pin.asset_id})
    denial(http, "POST", "/api/v1/search", 409, detail, json={"read": pin.identity})
    error = {"status": 409, **detail}
    for name, args in (("read", pin.identity), ("search", {"read": pin.identity})):
        review_rpc(http, name, args, error, error=True)
    denial(http, "GET", pin.original, 410, {"detail": "Original not available"})


def verify_text(http, page, pin, raw, counts, decision, generation):
    internal = isinstance(page, portal_source.Page)
    # Text offsets count Unicode characters after BOM and newline normalization.
    # The file and citation hashes still refer to the admitted raw byte stream.
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    require(text, "empty_text")
    offset, line = 0, 1
    while offset < len(text):
        args = {**pin.identity, "offset": offset, "limit": CHUNK}
        data = pair(http, "read", args, internal=internal, reviewed=bool(decision))
        if decision in guides.NOTICES:
            other = pair(http, "search", {"read": args}, reviewed=True)
            match(
                other,
                {"outcome": "found", "total": 1, "read": data, "index_generation": generation},
                "review_text_mismatch",
            )
        part = text[offset : offset + CHUNK]
        stop = offset + len(part)
        match(
            data,
            {
                "offset": offset,
                "limit": CHUNK,
                "total": len(text),
                "next_offset": stop if stop < len(text) else None,
            },
            "invalid_text_cursor",
        )
        require(data["text"] == part, "text_mismatch")
        cite = data["citation"]
        check_public(cite, page, ("doc/" if internal else "static/") + page.path, decision)
        match(
            cite,
            {
                **pin.identity,
                "source_rev": pin.source_rev,
                "line_start": line,
                "line_end": line + part[:-1].count("\n"),
            },
            "citation_mismatch",
        )
        require(cite["links"]["original"] == pin.original, "invalid_original_link")
        counts["read_pairs"] += 1
        line += part.count("\n")
        offset = stop
    counts["pages_read"] += 1
    counts["characters"] += len(text)


def verify_original(http, page, pin):
    # Construct this service-relative path from the checked ID. Never request a supplied URL.
    sha, size = hashlib.sha256(), 0
    with http.stream("GET", pin.original) as response:
        checked(response)
        require(response.headers.get("X-Content-SHA256") == page.sha256, "original_digest_header")
        require(response.headers.get("Content-Length") == str(pin.size_bytes), "original_length_header")
        for block in response.iter_raw():
            size += len(block)
            require(size <= pin.size_bytes, "original_size_mismatch")
            sha.update(block)
    require(size == pin.size_bytes and sha.hexdigest() == page.sha256, "original_mismatch")


def inspect_center(
    http,
    folder,
    *,
    lan_readonly,
    originals,
    qps,
    internal=False,
    guide_review=None,
    guide_review_sha256=None,
):
    counts = {
        "overview_pairs": 0,
        "find_pairs": 0,
        "files": 0,
        "pages_at_target": 0,
        "pages_other_revision": 0,
        "read_pairs": 0,
        "pages_read": 0,
        "characters": 0,
        "raw_bytes": 0,
        "redacted": 0,
        "originals_checked": 0,
    }
    result = {"status": "fail", "counts": counts, "originals_requested": originals, "qps": qps}
    pace = Pace(qps)
    hooks = http.event_hooks["request"]
    hooks.append(pace)
    stage = "snapshot"
    try:
        bundle = portal_source.load_bundle(folder) if internal else load_bundle(folder)
        counts["expected"] = len(bundle.pages)
        decisions = {}
        if guide_review is not None or guide_review_sha256 is not None:
            stage = "review"
            decisions = reviewed_pages(bundle, guide_review, guide_review_sha256, counts)
            result["guide_review_sha256"] = guide_review_sha256
        if lan_readonly:
            stage = "identity"
            verify_reader(http)
        stage = "center"
        start = overview(http, bundle, decisions)
        counts["overview_pairs"] += 1
        stage = "catalog"
        pins = enumerate_files(http, bundle, start["catalog_generation"], counts, decisions)
        for page in bundle.pages:
            stage = "source"
            pin = pins[page.path]
            raw = portal_source.read_page(folder, page) if internal else read_page(folder, page)
            require(len(raw) == pin.size_bytes, "file_size_mismatch")
            counts["raw_bytes"] += len(raw)
            counts["redacted"] += int(page.original_sha256 is not None)
            decision = decisions.get(page.path)
            if decision:
                stage = "review_search"
                verify_search(http, page, pin, decision, start["index_generation"])
                if decision in guides.REASONS:
                    stage = "held"
                    verify_held(http, pin)
                    counts["held_verified"] += 1
                    continue
            stage = "read"
            verify_text(http, page, pin, raw, counts, decision, start["index_generation"])
            if decision in guides.NOTICES:
                counts["notices_read"] += 1
            if originals:
                stage = "original"
                verify_original(http, page, pin)
                counts["originals_checked"] += 1
        stage = "recheck"
        end = overview(http, bundle, decisions)
        require(canonical(start) == canonical(end), "publication_changed")
        counts["overview_pairs"] += 1
        result["status"] = "pass"
    except Mismatch as exc:
        result["error"] = str(exc)
    except Failure as exc:
        result["error"] = "request_failed"
        if "status" in exc.report:
            result["http_status"] = exc.report["status"]
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        result["error"] = "transport_error"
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
        result["error"] = "invalid_data"
    finally:
        hooks.remove(pace)
        counts["requests"] = pace.requests
    if result["status"] != "pass":
        result["stage"] = stage
    return result


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--snapshot", type=Path, required=True, help="Prepared center or internal portal bundle"
    )
    parser.add_argument(
        "--qps", type=float, default=50, help="Max combined request starts per second (default 50)"
    )
    parser.add_argument(
        "--originals", action="store_true", help="Also stream and hash every admitted file"
    )
    parser.add_argument(
        "--internal", action="store_true", help="Check internal-docs via unified search"
    )
    parser.add_argument("--guide-review", type=Path, help="Explicit docs-center review JSON")
    parser.add_argument("--guide-review-sha256", help="Independent SHA-256 of the raw review file")
    lan_option(parser)
    args = parser.parse_args(argv)
    if not math.isfinite(args.qps) or args.qps <= 0 or not math.isfinite(1 / args.qps):
        parser.error("Expected a positive finite request rate")
    if (args.guide_review is not None or args.guide_review_sha256 is not None) and (
        args.internal or args.guide_review is None or not SHA.fullmatch(args.guide_review_sha256 or "")
    ):
        parser.error("Expected a paired tutorial review file and digest")
    try:
        http = client(lan_readonly=args.lan_readonly)
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(args.lan_readonly)
    try:
        with http:
            result = inspect_center(
                http,
                args.snapshot,
                lan_readonly=args.lan_readonly,
                internal=args.internal,
                originals=args.originals,
                qps=args.qps,
                guide_review=args.guide_review,
                guide_review_sha256=args.guide_review_sha256,
            )
    except KeyboardInterrupt:
        print('{"status":"interrupted"}', file=sys.stderr)
        return 130
    except (OSError, httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        result = {"status": "fail", "error": "client_error"}
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "pass")


if __name__ == "__main__":
    sys.exit(main())
