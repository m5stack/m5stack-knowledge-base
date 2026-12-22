"""Verify a pinned product language bundle through the anonymous HTTPS LAN reader.

Set BASE_URL to the service root and KB_CA_FILE if needed. Every run compares
the full catalog and directory tree over HTTP and MCP. By default it also
checks every file detail, streams the service original, replays the entire
normalized text, and verifies a path-filtered first-passage search. --sample
limits only those per-page checks. No source link or returned URL is followed.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from fastapi import HTTPException

from benchmarks.check_media_delivery import (
    CHUNK,
    FILES,
    SHA,
    Mismatch,
    Pace,
    Reader,
    canonical,
    check_file,
    digest,
    match,
    require,
)
from kb.client.center import directory
from kb.client.fetch_original import (
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    guide_fields,
    metadata,
    verify_reader,
)
from kb.parsers import PARSER_VERSION, parse
from ops.product_language_source import COLLECTION, PAGE_LIMIT, load_bundle, read_page


def _search(reader, args):
    body = checked(reader.http.post("/api/v1/search", json=args)).json()
    other = metadata(reader.http, True, "search", args)
    require(canonical(body) == canonical(other), "http_mcp_disagree")
    reader.counts[args["mode"] + "_pairs"] += 1
    require(body.get("degraded", False) is False, "search_degraded")
    return body


def _overview(reader, bundle):
    body = _search(reader, {"mode": "catalog", "collections": [COLLECTION]})
    info = directory(body["catalog"], COLLECTION)
    pages = bundle.pages
    match(
        body,
        {"outcome": "found", "total": len(pages), "index_generation": info["index_generation"]},
        "catalog_envelope",
    )
    match(
        body["catalog"],
        {
            "source_rev": bundle.target,
            "total": len(pages),
            "indexed": len(pages),
            "held_for_review": 0,
            "redacted": sum(p.original_sha256 is not None for p in pages),
            "with_notices": sum(bool(p.notices) for p in pages),
            "coverage_sha256": digest(canonical(sorted((p.path, p.sha256) for p in pages))),
            "facets": {
                k: Counter(getattr(p, k) for p in pages) for k in ("locale", "family", "role", "series")
            },
        },
        "catalog_mismatch",
    )
    return info


def _privacy(data, page):
    if page.original_sha256:
        payload = canonical(data)
        require(
            page.original_sha256.encode() not in payload and page.source_url.encode() not in payload,
            "redaction_leak",
        )


def _public(data, page, *, citation=False):
    match(
        data,
        {
            "collection": COLLECTION,
            "path": ("static/" if citation else "") + page.path,
            "repo": "nuxt-m5-docs",
            "sha256": page.sha256,
            "review_required": True,
            **{
                k: getattr(page, k)
                for k in ("product", "sku", "series", "locale", "title", "role", "family")
            },
        },
        "page_mismatch",
    )
    require(data.get("language_notices", []) == page.notices, "notice_mismatch")
    require(not {"original_sha256", "language_parent_sha256"}.intersection(data), "private_metadata")
    redacted = page.original_sha256 is not None
    require(data.get("redacted", False) is redacted, "redaction_mismatch")
    if redacted:
        require("source_url" not in data, "redaction_leak")
        _privacy(data, page)
    else:
        require(data["source_url"] == page.source_url, "source_mismatch")


def _files(reader, bundle):
    # The Git manifest decides every directory to visit, including nested product
    # folders. The API displays repository paths, not the shorter collection path.
    tree = defaultdict(dict)
    for p in bundle.pages:
        path = ""
        for name in ("static/" + p.path).split("/")[:-1]:
            tree[path][name] = None
            path = (path + "/" + name).lstrip("/")
        tree[path][p.path.rsplit("/", 1)[1]] = p
    files = {}
    docs, assets = set(), set()
    for path, children in sorted(tree.items()):
        unseen = set(children)
        cursors = set()
        cursor = None
        while True:
            reply = reader.listing(COLLECTION, path, cursor)
            match(reply, {"total": len(children)}, "directory_total")
            folders, rows = reply["directories"], reply["results"]
            require(
                isinstance(folders, list)
                and isinstance(rows, list)
                and 0 < len(folders) + len(rows) <= 100,
                "directory_size",
            )
            for folder in folders:
                name = folder["name"]
                require(name in unseen and children[name] is None, "unexpected_folder")
                require(folder["path"] == (path + "/" + name).lstrip("/"), "directory_path")
                unseen.remove(name)
            for row in rows:
                name = row["filename"]
                require(name in unseen and children[name] is not None, "unexpected_file")
                unseen.remove(name)
                p = children[name]
                check_file(row)
                _public(row, p)
                match(
                    row,
                    {
                        "kind": "document",
                        "ext": "md",
                        "path_in_repo": "static/" + p.path,
                        "source": COLLECTION,
                        "aliases": p.aliases,
                        "related_products": p.related_products,
                        "availability": "available",
                        "parse_status": "ready",
                    },
                    "file_mismatch",
                )
                require(0 < row["size_bytes"] <= PAGE_LIMIT, "size_mismatch")
                require(
                    row["doc_id"] not in docs and row["asset_id"] not in assets, "duplicate_identifier"
                )
                docs.add(row["doc_id"])
                assets.add(row["asset_id"])
                files[p.path] = row
                reader.counts["listed"] += 1
                if row["source_rev"] != bundle.target:
                    reader.counts["prior_source_revision"] += 1
            cursor = reply["next_cursor"]
            if cursor is None:
                require(not unseen, "truncated_directory")
                break
            require(
                unseen
                and isinstance(cursor, str)
                and 0 < len(cursor) <= 256
                and cursor.isprintable()
                and cursor not in cursors,
                "invalid_cursor",
            )
            cursors.add(cursor)
    require(len(files) == len(bundle.pages), "incomplete_listing")
    return files


def _citation(data, page, row, first, last):
    _public(data, page, citation=True)
    match(
        data,
        {
            **{k: row[k] for k in ("doc_id", "asset_id", "revision", "source_rev", "links")},
            "line_start": first,
            "line_end": last,
            "parser_version": PARSER_VERSION,
        },
        "citation_mismatch",
    )


def _read(reader, page, row, text):
    pinned = {k: row[k] for k in ("doc_id", "revision", "asset_id")}
    line, offset = 1, 0
    while offset < len(text):
        # Keep complete lines when possible. A single long line can still
        # span several requests, in which case resume at the exact offset.
        stop = min(len(text), offset + CHUNK)
        if stop < len(text) and (last := text.rfind("\n", offset, stop)) >= offset:
            stop = last + 1
        position = {"line": line} if not offset or text[offset - 1] == "\n" else {"offset": offset}
        size = stop - offset
        section = reader.pair("read", {**pinned, **position, "limit": size})
        _privacy(section, page)
        part = text[offset:stop]
        match(
            section,
            {
                "text": part,
                "offset": offset,
                "total": len(text),
                "limit": size,
                "next_offset": stop if stop < len(text) else None,
            },
            "text_mismatch",
        )
        _citation(section["citation"], page, row, line, line + part[:-1].count("\n"))
        line += part.count("\n")
        offset = stop
    reader.counts["characters"] += len(text)
    reader.counts["lines"] += line


def _first(reader, page, row, first, index_generation):
    filters = {"path": page.path}
    answer = _search(
        reader,
        {
            "mode": "search",
            "collections": [COLLECTION],
            "filters": filters,
            "retrieval": "local",
            "limit": 1,
        },
    )
    _privacy(answer, page)
    match(
        answer,
        {
            "outcome": "found",
            "total": 1,
            "resolved_filters": filters,
            "index_generation": index_generation,
            "index_status": {"ready": 1},
        },
        "missing_search",
    )
    match(
        answer["retrieval"],
        {"route": "local", "embedding": False, "judge": False},
        "unexpected_retrieval",
    )
    require(isinstance(answer["results"], list) and len(answer["results"]) == 1, "missing_passage")
    hit = answer["results"][0]
    match(hit["title_source"], {"document": page.title}, "wrong_title")
    match(
        hit,
        {
            "type": "passage",
            "title": page.title,
            "product": page.product,
            "sku": page.sku,
            "review_required": True,
            "snippet": first.snippet,
            "heading": first.heading,
        },
        "wrong_passage",
    )
    _citation(hit["citation"], page, row, first.line_start, first.line_end)
    return hit["citation"]


def _comparison(reader, page, citation):
    """Confirm the approved Chinese bytes and identity through both search transports."""
    pin = guide_fields(citation).get("zh_reference")
    require(pin and pin["sha256"] == page.zh_sha256, "missing_or_stale_chinese_reference")
    keys = ("doc_id", "asset_id", "revision")
    expected = {key: pin[key] for key in keys}
    args = {"read": {**expected, "line": 1, "limit": 200}}
    result = checked(reader.http.post("/api/v1/search", json=args)).json()
    require(
        canonical(result) == canonical(metadata(reader.http, True, "search", args)), "http_mcp_disagree"
    )
    section = result["read"]
    require(result["outcome"] == "found" and section["text"], "empty_chinese_reference")
    match(
        section["citation"],
        {
            **expected,
            "collection": "products-docs",
            "source_rev": pin["source_rev"],
            "sha256": page.zh_sha256,
            "sku": page.sku,
            "line_start": 1,
        },
        "wrong_chinese_reference",
    )
    # Product paths are intentionally hidden by default. Verify them when
    # explicitly enabled, without widening the deployment's reader scope.
    if "path" in section["citation"]:
        require(
            section["citation"]["path"] == "static/zh_CN/" + page.path.partition("/")[2],
            "wrong_chinese_path",
        )
        reader.counts["chinese_paths"] += 1
    reader.counts["chinese_reference_pairs"] += 1


def _original(reader, row, raw):
    # MCP get_original_file returns metadata, not an alternate byte channel.
    # Fetch its shared HTTP stream only after the two tools and listing agree.
    require(canonical(reader.detail(row["asset_id"])) == canonical(row), "detail_mismatch")
    reader.pace.phase = "original"
    sha = hashlib.sha256()
    size = 0
    with reader.http.stream("GET", f"{FILES}/{row['asset_id']}/original") as response:
        checked(response)
        require(
            response.headers.get("X-Content-SHA256") == row["sha256"]
            and response.headers.get("ETag") == f'"{row["sha256"]}"'
            and response.headers.get("Content-Length") == str(len(raw)),
            "original_headers",
        )
        for block in response.iter_raw():
            require(block == raw[size : size + len(block)], "original_bytes")
            size += len(block)
            sha.update(block)
    require(size == len(raw) and sha.hexdigest() == row["sha256"], "original_digest")
    reader.counts["originals"] += 1
    reader.counts["original_bytes"] += size


def _sample(pages, files, n):
    if not n or n >= len(pages):
        return pages
    # Exercise both locales, long files, redaction and each available warning
    # before filling a deterministic sample, without relying on product names.
    chosen = {}
    for locale in ("en", "ja"):
        group = [p for p in pages if p.locale == locale]
        if group:
            largest = max(group, key=lambda p: files[p.path]["size_bytes"])
            chosen[largest.path] = largest
    for p in pages:
        if p.original_sha256:
            chosen[p.path] = p
    flags = set()
    for p in pages:
        if flags.union(p.notices) != flags:
            flags.update(p.notices)
            chosen[p.path] = p
    for p in sorted(pages, key=lambda p: p.sha256):
        chosen[p.path] = p
    return list(chosen.values())[:n]


def inspect_languages(
    http, folder, *, bundle_sha256, qps=40, progress=False, sample=None, compare_zh=False
):
    pace = Pace(qps, progress)
    reader = Reader(http, pace)
    counts = reader.counts
    report = {"status": "fail", "counts": counts, "qps": qps}
    hooks = http.event_hooks["request"]
    hooks.append(pace)
    try:
        pace.phase = "bundle"
        require(isinstance(bundle_sha256, str) and SHA.fullmatch(bundle_sha256), "invalid_pin")
        require(sample is None or (type(sample) is int and sample > 0), "invalid_sample")
        bundle = load_bundle(folder, expected_sha256=bundle_sha256)
        counts["expected"] = len(bundle.pages)
        report["bundle_sha256"] = bundle_sha256
        pace.phase = "identity"
        verify_reader(http)
        pace.phase = "catalog"
        start = _overview(reader, bundle)
        reader.generation = start["catalog_generation"]
        pace.phase = "list_files"
        rows = _files(reader, bundle)
        selected = _sample(bundle.pages, rows, sample)
        counts["selected"] = len(selected)
        report["scope"] = "full" if len(selected) == len(bundle.pages) else "sample"
        for page in selected:
            pace.phase = "bundle_page"
            raw = read_page(folder, page)
            row = rows[page.path]
            require(len(raw) == row["size_bytes"], "size_mismatch")
            parsed = parse(
                {
                    "collection": COLLECTION,
                    "path": page.path,
                    "product": page.product,
                    "sku": page.sku,
                    "locale": page.locale,
                },
                raw,
            )
            require(parsed.text and parsed.passages, "missing_local_passage")
            pace.phase = "get_original_file"
            _original(reader, row, raw)
            pace.phase = "read"
            _read(reader, page, row, parsed.text)
            pace.phase = "search"
            citation = _first(reader, page, row, parsed.passages[0], start["index_generation"])
            if compare_zh:
                pace.phase = "comparison"
                _comparison(reader, page, citation)
            counts["verified"] += 1
            counts[page.locale] += 1
            counts["redacted"] += int(page.original_sha256 is not None)
            counts["with_notices"] += int(bool(page.notices))
        pace.phase = "recheck"
        require(canonical(start) == canonical(_overview(reader, bundle)), "publication_changed")
        report["status"] = "pass"
    except Mismatch as exc:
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
        TypeError,
        LookupError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        report["error"] = "invalid_data"
    finally:
        hooks.remove(pace)
        counts["requests"] = pace.requests
    if report["status"] != "pass":
        report["stage"] = pace.phase
    return report


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--bundle-sha256", required=True, help="Independently approved prepare digest")
    parser.add_argument("--qps", type=int, default=40, help="Combined HTTP and MCP rate, 1 to 74")
    parser.add_argument("--progress", action="store_true", help="Emit aggregate progress to stderr")
    parser.add_argument(
        "--compare-zh",
        action="store_true",
        help="Also follow and verify the Chinese counterpart of every selected reference",
    )
    parser.add_argument(
        "--sample",
        type=int,
        nargs="?",
        const=16,
        help="Check only N pages in depth (default 16 with flag)",
    )
    args = parser.parse_args(argv)
    if not (
        1 <= args.qps < 75
        and SHA.fullmatch(args.bundle_sha256)
        and (args.sample is None or args.sample > 0)
    ):
        parser.error("Invalid arguments")
    try:
        with client(lan_readonly=True) as http:
            result = inspect_languages(
                http,
                args.bundle,
                bundle_sha256=args.bundle_sha256,
                qps=args.qps,
                progress=args.progress,
                sample=args.sample,
                compare_zh=args.compare_zh,
            )
    except (OSError, ValueError, KeyError, httpx.InvalidURL):
        return configuration_error(True)
    except KeyboardInterrupt:
        print('{"status":"interrupted"}', file=sys.stderr)
        return 130
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
