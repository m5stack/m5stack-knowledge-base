"""Verify immutable physical PDF pages via the reader's HTTP and MCP catalog.

Use an independently approved local preview manifest with its external digest.
By default check every unique PDF page and the first page of each additional
binding. --all-bindings fetches all pages through every citation. No content,
file paths, credentials or source titles are printed. No model is needed.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from contextlib import closing
from functools import partial
from pathlib import Path

import httpx

from benchmarks.check_media_delivery import (
    FILES,
    PDFS,
    Checks,
    Failure,
    Mismatch,
    Pace,
    Reader,
    canonical,
    client,
    digest,
    match,
    require,
    verify_reader,
)


def index(path, pin):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 32 * 1024**2,
        "invalid_manifest",
    )
    data = path.read_bytes()
    require(digest(data) == pin, "wrong_manifest_digest")
    parsed = json.loads(data)
    match(
        parsed,
        {"format": "m5kb-pdf-previews-v1", "renderer": "pdfium-5.15.2-rgb-lossless-v1"},
        "wrong_manifest_version",
    )
    docs = parsed["documents"]
    require(isinstance(docs, dict) and bool(docs), "empty_manifest")
    return docs


def frame(reader, row, meta, page, count):
    key = row["sha256"]
    reader.context["page"] = page
    with reader.http.stream(
        "GET",
        f"{FILES}/{row['asset_id']}/pdf-pages/{page}",
        params={"revision": row["revision"], "sha256": key},
    ) as reply:
        require(reply.status_code == 200, "page_unavailable")
        for header, value in {
            "content-type": "image/webp",
            "cache-control": "private, no-store",
            "cross-origin-resource-policy": "same-origin",
            "x-page-sha256": meta["sha256"],
            "x-original-sha256": key,
            "x-revision": row["revision"],
            "x-pdf-page": page,
            "x-pdf-pages": count,
            "x-page-width": meta["width"],
            "x-page-height": meta["height"],
            "content-length": meta["size_bytes"],
        }.items():
            require(reply.headers.get(header) == str(value), "wrong_header_" + header)
        require(
            not reply.headers.get("content-encoding") and 26 <= meta["size_bytes"] <= 8388608,
            "unexpected_encoding",
        )
        data = bytearray()
        for block in reply.iter_bytes():
            require(len(data) + len(block) <= meta["size_bytes"], "oversize")
            data.extend(block)
    require(len(data) == meta["size_bytes"] and digest(data) == meta["sha256"], "wrong_image")
    require(
        data[:4] == b"RIFF" and data[8:21].startswith(b"WEBPVP8L") and data[20] == 47, "wrong_format"
    )
    dims = int.from_bytes(data[21:25], "little")
    require(
        (dims % 16384 + 1, dims // 16384 + 1) == (meta["width"], meta["height"]), "wrong_dimensions"
    )
    reader.counts["frames"] += 1
    reader.counts["bytes"] += len(data)


def reject(reader, row, status, **override):
    args = {"revision": row["revision"], "sha256": row.get("sha256") or "0" * 64, **override}
    response = reader.http.get(f"{FILES}/{row['asset_id']}/pdf-pages/1", params=args)
    require(
        response.status_code == status
        and response.headers.get("content-type") == "application/json"
        and "x-page-sha256" not in response.headers,
        "unexpected_page_access",
    )


def detail(reader, row):
    reader.context = {"asset_hash": digest(row["asset_id"].encode())}
    require(canonical(reader.detail(row["asset_id"])) == canonical(row), "detail_mismatch")


def verify_frame(reader, number, *, row, pages, unique):
    frame(reader, row, pages[number - 1], number, len(pages))
    if unique:
        reader.counts["unique_physical_pages"] += 1
        reader.counts["unique_bytes"] += pages[number - 1]["size_bytes"]


def verify(reader, docs, *, all_bindings=False, sample=False, workers=1):
    with closing(Checks(reader, workers)) as checks:
        _verify(reader, docs, checks, all_bindings, sample)


def _verify(reader, docs, checks, all_bindings, sample):
    seen = set()
    rows = reader.catalog(checks=checks)
    reader.pace.phase = "pdf_preview"
    if checks.workers > 1:
        checks.each((r for r in rows if r.get("ext") == "pdf"), detail)
    for row in rows:
        if row.get("ext") != "pdf":
            require("pdf_preview" not in row, "non_pdf_preview")
            continue
        reader.context = {"asset_hash": digest(row["asset_id"].encode())}
        if checks.workers == 1:
            detail(reader, row)
        media = row.get("media") or {}
        if (
            row["availability"] != "available"
            or row.get("source_review")
            or row.get("distribution_notice")
            or row["source"] != "product-media"
            or media.get("method") not in ("text", "mixed", "ocr")
        ):
            require("pdf_preview" not in row, "unexpected_preview")
            reject(reader, row, 404)
            reader.counts["denied"] += 1
            continue
        key = row["sha256"]
        require(key in docs, "missing_from_manifest")
        doc = docs[key]
        pages = doc["pages"]
        n = len(pages)
        require(
            n == media["pages"] and n > 0 and row["size_bytes"] == doc["size_bytes"], "wrong_original"
        )
        require(
            row.get("pdf_preview")
            == {"format": "webp", "pages": n, "max_edge": 3072 if n <= 3 else 2304},
            "wrong_preview_metadata",
        )
        if not seen:
            reject(reader, row, 409, revision=row["revision"] + 1)
            reject(reader, row, 409, sha256=("1" if key[0] == "0" else "0") + key[1:])
            reader.counts["stale_denied"] += 2
        if key not in seen or all_bindings:
            selected = sorted({1, (n + 1) // 2, n}) if sample else range(1, n + 1)
        else:
            selected = (1,)
        checks.each(selected, partial(verify_frame, row=row, pages=pages, unique=key not in seen))
        reader.counts["eligible_bindings"] += 1
        seen.add(key)
    require(seen == set(docs), "orphaned_preview")
    reader.context = {}
    reader.counts["unique_pdfs"] = len(seen)
    reader.pace.phase = "catalog_fence"
    reader.listing(PDFS, "")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--lan-readonly", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--all-bindings", action="store_true")
    mode.add_argument("--sample", action="store_true", help="First, middle and last page per original")
    parser.add_argument("--qps", type=int, default=45)
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 7),
        default=1,
        help="Concurrent checks sharing the same aggregate --qps limit",
    )
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    reader = None
    report = {"passed": False, "all_bindings": args.all_bindings, "sample": args.sample}
    try:
        docs = index(args.manifest, args.sha256)
        report["manifest_sha256"] = args.sha256
        pace = Pace(args.qps, args.progress)
        with client(lan_readonly=args.lan_readonly) as http:
            http.event_hooks["request"].append(pace)
            reader = Reader(http, pace)
            if args.lan_readonly:
                verify_reader(http)
            verify(
                reader, docs, all_bindings=args.all_bindings, sample=args.sample, workers=args.workers
            )
            report["passed"] = True
    except Mismatch as exc:
        report["error"] = str(exc)
    except Failure as exc:
        report.update(exc.report)
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        IndexError,
        OSError,
        OverflowError,
        RecursionError,
    ) as exc:
        report["error"] = type(exc).__name__
    if reader:
        report.update(
            counts=reader.counts,
            requests=pace.requests,
            catalog_generation=reader.generation,
            phase=pace.phase,
        )
        if not report["passed"] and reader.context:
            report["failure_context"] = reader.context
    report["elapsed_seconds"] = round(time.monotonic() - started, 2)
    print(json.dumps(report, sort_keys=True))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
