"""Verify an entire prepared documentation center via a single authorized reader.

Set BASE_URL and KB_TOKEN_FILE, or choose --lan-readonly on a trusted HTTPS LAN.
Supply the prepare directory with --snapshot. Both HTTP and MCP must see the
same center, paginated files, and revision-pinned text. --originals also hashes
the admitted file bytes over HTTP, without following upstream links or saving
copies. Use --internal for a screened staff snapshot and the unified search
surface. The request budget is shared across all calls, including guest lookup.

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
from ops import portal_source
from ops.center_source import COLLECTION, load_bundle, read_page

BATCH = 100
CHUNK = 16_000
REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
FACETS = ("locale", "family", "role")


class Mismatch(Exception):
    """Only constant local labels can reach the report."""


def require(condition, label):
    if not condition:
        raise Mismatch(label)


def match(data, expected, label):
    # Compare typed JSON, so e.g. a boolean cannot stand in for a count.
    require(canonical({key: data[key] for key in expected}) == canonical(expected), label)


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


def pair(http, tool, args, *, internal=False):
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
    elif tool == "find_files":
        body = metadata(http, False, tool, args)
    else:
        url = f"/api/v1/docs/{args['doc_id']}/revisions/{args['revision']}/text"
        params = {k: v for k, v in args.items() if k not in ("doc_id", "revision")}
        body = checked(http.get(url, params=params)).json()
    other = metadata(http, True, tool, args)
    require(canonical(body) == canonical(other), "http_mcp_disagree")
    return body


def overview(http, bundle):
    internal = isinstance(bundle, portal_source.Bundle)
    name = INTERNAL if internal else COLLECTION
    data = directory(pair(http, "docs_center", {}, internal=internal), name)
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
    match(data, expected, "center_mismatch")
    return data


def check_public(data, page, path):
    internal = isinstance(page, portal_source.Page)
    name = INTERNAL if internal else COLLECTION
    expected = {"collection": name, "path": path, "sha256": page.sha256, "title": page.title}
    expected.update({k: getattr(page, k) for k in FACETS})
    match({"collection": data["collection"], **guide_fields(data)}, expected, "page_mismatch")
    redacted = page.original_sha256 is not None
    require(data.get("redacted", False) is redacted, "redaction_mismatch")
    require("original_sha256" not in data, "private_metadata")
    if redacted:
        require("source_url" not in data, "private_metadata")
    elif internal:
        if origin := os.getenv("KB_PORTAL_ORIGIN"):
            expected_url = portal_url(page.path, origin)
            require(expected_url and data.get("source_url") == expected_url, "source_link_mismatch")
    else:
        require(data["source_url"] == page.source_url, "source_link_mismatch")


def pin_file(row, page):
    check_public(row, page, page.path)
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
            "availability": "available",
            "parse_status": "ready",
        },
        "file_mismatch",
    )
    require(row["links"]["original"] == pin.original, "invalid_original_link")
    return pin


def enumerate_files(http, bundle, generation, counts):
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
        data = pair(http, "find_files", query, internal=internal)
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
            pin = pin_file(row, expected[path])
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


def verify_text(http, page, pin, raw, counts):
    internal = isinstance(page, portal_source.Page)
    # Text offsets count Unicode characters after BOM and newline normalization.
    # The file and citation hashes still refer to the admitted raw byte stream.
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    require(text, "empty_text")
    identity = {"doc_id": pin.doc_id, "revision": pin.revision, "asset_id": pin.asset_id}
    offset, line = 0, 1
    while offset < len(text):
        data = pair(http, "read", {**identity, "offset": offset, "limit": CHUNK}, internal=internal)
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
        check_public(cite, page, ("doc/" if internal else "static/") + page.path)
        match(
            cite,
            {
                **identity,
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


def inspect_center(http, folder, *, lan_readonly, originals, qps, internal=False):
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
        if lan_readonly:
            stage = "identity"
            verify_reader(http)
        stage = "center"
        start = overview(http, bundle)
        counts["overview_pairs"] += 1
        stage = "catalog"
        pins = enumerate_files(http, bundle, start["catalog_generation"], counts)
        for page in bundle.pages:
            stage = "source"
            pin = pins[page.path]
            raw = portal_source.read_page(folder, page) if internal else read_page(folder, page)
            require(len(raw) == pin.size_bytes, "file_size_mismatch")
            counts["raw_bytes"] += len(raw)
            counts["redacted"] += int(page.original_sha256 is not None)
            stage = "read"
            verify_text(http, page, pin, raw, counts)
            if originals:
                stage = "original"
                verify_original(http, page, pin)
                counts["originals_checked"] += 1
        stage = "recheck"
        end = overview(http, bundle)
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
        "--snapshot", type=Path, required=True, help="Directory containing center.json and pages/"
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
    lan_option(parser)
    args = parser.parse_args(argv)
    if not math.isfinite(args.qps) or args.qps <= 0 or not math.isfinite(1 / args.qps):
        parser.error("Expected a positive finite request rate")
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
