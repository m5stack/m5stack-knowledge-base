"""Verify a reviewed offline media package against its exact Markdown sources."""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from kb import pdf_text
from kb.catalog import _skus
from kb.db import canonical, check, digest
from kb.importer import read_local
from kb.originals import validate_file
from ops import media_verify
from ops.media_policy import REJECTED
from ops.product_media import extract, inventory, sha
from ops.product_media_io import DIRECT_PIXELS
from ops.product_sync import Page

MANIFEST_LIMIT = 48 * 1024**2
NORMAL = 64 * 1024**2
LARGE = 100 * 1024**2
PRODUCTS = "products-docs"
PROTOCOLS = "product-protocols"
IMAGES = "product-images"
PDFS = "product-pdfs"
SOURCE = "product-media"
LANGUAGE = "language-media"
EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "application/pdf": "pdf",
}


@dataclass(frozen=True)
class Object:
    folder: Path
    path: str
    sha256: str
    size: int
    large_gif: bool = False

    def read(self):
        data = read_local(self.folder, self.path, LARGE if self.large_gif else NORMAL)
        check(len(data) == self.size and sha(data) == self.sha256, 409, "Media object changed")
        return data


def manifest(base):
    raw = read_local(base, "manifest.json", MANIFEST_LIMIT)
    data = json.loads(raw)
    check(data["format"] == "product-media-v1", 400, "Unknown media package")
    return data, sha(raw)


def position(ref):
    return ref["path"], ref["line"], ref["column"]


def match(record, ref):
    check(
        ref["status"] == "pending"
        and all(
            record.get(k) == v
            for k, v in ref.items()
            if k not in {"size_bytes", "status", "sha256", "mime"}
        ),
        409,
        "Changed media reference",
    )
    check(
        record["status"] in {"ok", "unavailable", "blocked", "invalid"}, 400, "Unexpected media state"
    )
    if record["status"] == "ok":
        check(not record.get("reason"), 400, "Successful media cannot have a rejection reason")
    else:
        reason = record.get("reason")
        check(
            isinstance(reason, str)
            and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", reason)
            and record == ref | {"status": record["status"], "reason": reason},
            400,
            "Invalid unavailable media record",
        )


def bound_rows(part, original, manifest):
    check(manifest | {"entries": original["entries"]} == original, 409, "Media source mismatch")
    rows = {}
    for observed, ref in zip(manifest["entries"], original["entries"], strict=True):
        if ref["status"] == "blocked":
            check(observed == ref, 409, "Blocked source changed")
        else:
            match(observed, ref)
        rows[position(ref)] = (part, observed)
    check(len(rows) == len(original["entries"]), 409, "Duplicate source position")
    return rows


def _historical_page(db, store, path, page_sha256, revision):
    from kb.originals import ASSET, as_asset, blob_path

    page = as_asset(
        db.execute(
            ASSET
            + """ AND d.collection='products-docs' AND d.path=?
        AND a.availability='available' AND a.sha256=? AND json_extract(a.metadata,'$.source_rev')=?
        AND a.revision<d.current_revision""",
            (path, page_sha256, revision),
        ).fetchone()
    )
    check(page, 409, "Historical product page unavailable")
    raw = read_local(store.root, str(blob_path(store, page["sha256"]).relative_to(store.root)), NORMAL)
    check(sha(raw) == page["sha256"], 409, "Historical product page changed")
    source = Page(
        sha256=page["sha256"], **{key: page[key] for key in ("path", "product", "series", "sku")}
    )
    return source, raw.decode("utf-8-sig")


def verify_retired_drawing(store, db, meta, current_urls):
    """Retain only a direct drawing proven on an earlier edition of this page."""
    info = meta.get("media") or {}
    check(
        current_urls
        and meta.get("source") == SOURCE
        and meta.get("evidence_collection") == PRODUCTS
        and info.get("role") == "schematic"
        and not (meta.get("related_products") or meta.get("drawing_sources")),
        409,
        "Expected a direct drawing with a current replacement",
    )
    revision = meta.get("evidence_source_rev")
    page, text = _historical_page(
        db, store, meta.get("evidence_path"), meta.get("evidence_sha256"), revision
    )
    matches = [
        r["url"]
        for r in extract(page, revision, text)
        if r["status"] == "pending"
        and r["role"] == "schematic"
        and r["line"] == meta.get("evidence_line")
        and r["filename"] == info.get("filename")
        and digest(r["url"]) == info.get("link_sha256")
        and (meta.get("kind"), r["kind"]) in {("image", "image"), ("schematic_pdf", "pdf")}
    ]
    check(
        page.product == meta.get("product")
        and meta.get("sku") in _skus({"sku": page.sku})
        and len(matches) == 1
        and matches[0] not in current_urls,
        409,
        "Check historical drawing link, product and revision",
    )


def historical(db, store, row):
    """A retired link is eligible only with its original immutable page still present."""
    source, text = _historical_page(db, store, row["path"], row["page_sha256"], row["source_rev"])
    refs = [ref for ref in extract(source, row["source_rev"], text) if position(ref) == position(row)]
    check(len(refs) == 1, 409, "Missing historical link")
    match(row, refs[0])


def verify_text(folder, receipts, row, objects):
    h = row["sha256"]
    receipt = receipts.get(h)
    check(receipt, 409, "Missing PDF extraction receipt")
    check(
        type(receipt.get("pages")) is int
        and receipt["pages"] == row["pages"]
        and type(receipt.get("encrypted")) is bool
        and receipt["encrypted"] is row["encrypted"]
        and type(receipt.get("copyable")) is bool
        and receipt["copyable"] is row["copyable"],
        409,
        "Mismatched PDF inspection",
    )
    method = receipt["method"]
    if method in {"restricted", "empty"}:
        check(
            not receipt.get("text_sha256")
            and not receipt.get("ocr_pages")
            and not receipt.get("size_bytes"),
            400,
            "Unexpected text for a restricted or empty PDF",
        )
        check(method == "restricted" or row["copyable"] is True, 403, "Copy permission required")
        return {"method": method, "pages": row["pages"]}
    check(row["copyable"] is True, 403, "Copy permission required")
    check(
        re.fullmatch("[0-9a-f]{64}", str(receipt.get("text_sha256", "")))
        and type(receipt.get("size_bytes")) is int
        and receipt["size_bytes"] > 0
        and isinstance(receipt.get("ocr_pages"), list),
        409,
        "Missing PDF text reference",
    )
    check(method in {"ocr", "text", "mixed"}, 400, "Unreviewed extraction failure")
    info = {k: receipt[k] for k in ("method", "pages", "ocr_pages", "text_sha256")}
    data = Object(
        folder / "text", f"objects/{h[:2]}/{h}.json.gz", info["text_sha256"], receipt["size_bytes"]
    )
    prior = objects.get(info["text_sha256"])
    if prior is None:
        pdf_text.decode(data.read(), h, info)
        objects[info["text_sha256"]] = data
    else:
        # A decoded text object contains the original PDF digest. A cache hit
        # for a different original cannot certify this receipt.
        check(prior == data, 409, "Conflicting PDF extraction binding")
    return info


def _inspection(row):
    keys = (
        "mime",
        "size_bytes",
        "width",
        "height",
        "validation",
        "frames",
        "duration_ms",
        "total_pixels",
        "encoded_pixels",
        "auto_preview",
        "pages",
        "copyable",
        "encrypted",
        "printable",
    )
    return canonical([row.get(k) for k in keys])


def _parallel_image(raw, large):
    # Scheduling only. Never use a manifest dimension to decide if untrusted
    # bytes can bypass the serial path for time-limited PNG and GIF readers.
    if large or len(raw) > 8 * 1024**2:
        return False
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 33:
        return int.from_bytes(raw[16:20], "big") * int.from_bytes(raw[20:24], "big") <= DIRECT_PIXELS
    return raw.startswith(b"\xff\xd8\xff") or (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")


def load(store, db, folder, *, image_workers=1, supplement=None):
    check(type(image_workers) is int and image_workers in (1, 2), 400, "Invalid image worker count")
    if image_workers == 1:
        return _load(store, db, folder, media_verify.image, supplement)

    # Only verified, immutable input buffers enter the bounded queue. All
    # filesystem access, PDFium calls and publication stay on the caller.
    from PIL import Image

    Image.init()
    pending = deque()
    with ThreadPoolExecutor(max_workers=image_workers) as pool:

        def drain(keep=0):
            while len(pending) > keep:
                pending[0].result()
                pending.popleft()

        def inspect(raw, row, large):
            if not _parallel_image(raw, large):
                drain()
                return media_verify.image(raw, row, large)
            drain(image_workers - 1)
            pending.append(pool.submit(media_verify.image, raw, row, large))
            return pending[-1]

        try:
            return _load(store, db, folder, inspect, supplement)
        finally:
            # Surface an earlier decoder failure before any later input error.
            drain()


def _load(store, db, folder, inspect, supplement):
    products = folder / "products"
    original = inventory(products)
    packs = {"media": original}
    if (folder / "protocols").exists():
        packs["protocol-media"] = inventory(folder / "protocols", products)
    rows, reports = {}, {}
    for part, expected in packs.items():
        actual, reports[part] = manifest(folder / part)
        subset = bound_rows(part, expected, actual)
        check(not rows.keys() & subset.keys(), 409, "Product and protocol references overlap")
        rows.update(subset)
    anchors = {position(r): r for r in original["entries"]}
    for part, reason, validation in (
        ("large", "too_large", "gif_frames"),
        ("exceptions", "missing_pdf_eof", "reviewed_xref_tail"),
    ):
        if not (folder / part).exists():
            continue
        extra, reports[part] = manifest(folder / part)
        check(
            extra["source_rev"] == original["source_rev"]
            and extra["products_sha256"] == original["products_sha256"],
            409,
            "Supplement source mismatch",
        )
        for row in extra["entries"]:
            pos = position(row)
            check(
                pos in anchors
                and rows[pos][1].get("reason") == reason
                and row.get("validation") == validation
                and row["status"] == "ok",
                409,
                "Supplement cannot replace a working link",
            )
            match(row, anchors[pos])
            rows[pos] = (part, row)
    if (folder / "legacy-media").exists():
        archived, reports["legacy-media"] = manifest(folder / "legacy-media")
        for row in archived["entries"]:
            historical(db, store, row)
            check(row["kind"] == "pdf" and row["status"] == "ok", 400, "Expected an archived PDF")
            rows[("legacy", *position(row))] = ("legacy-media", row)
    receipts = {}
    for part, h in reports.items():
        if any(p == part and r["kind"] == "pdf" and r["status"] == "ok" for p, r in rows.values()):
            report = json.loads(read_local(folder / "text", h + ".json", MANIFEST_LIMIT))
            check(report["manifest_sha256"] == h, 409, "Stale extraction report")
            entries = report.get("results")
            check(
                isinstance(entries, list)
                and all(
                    isinstance(r, dict) and re.fullmatch("[0-9a-f]{64}", str(r.get("sha256", "")))
                    for r in entries
                ),
                400,
                "Invalid extraction receipt",
            )
            receipts[part] = {r["sha256"]: r for r in entries}
            check(len(entries) == len(receipts[part]), 409, "Duplicate PDF extraction receipts")
    if supplement:
        from ops.media_supplement import load_references

        location, pin = supplement
        extra, receipts[LANGUAGE], pages = load_references(
            products, location, pin, original["products_sha256"]
        )
        existing = {r["url"] for _, r in rows.values()}
        existing_hashes = {r["sha256"] for _, r in rows.values() if r.get("sha256")}
        for row in extra:
            check(
                position(row) not in rows
                and row["url"] not in existing
                and row["sha256"] not in existing_hashes,
                409,
                "Localized link duplicates an existing attachment",
            )
            rows[position(row)] = LANGUAGE, row
        reports[LANGUAGE] = pin
    else:
        location, pages = None, {}
    return _verify_rows(
        folder, original["source_rev"], rows, reports, receipts, inspect, location, pages
    )


def _verify_rows(folder, target, rows, reports, receipts, inspect, location, pages):
    """Use identical byte, permission and extraction checks for every approved package."""
    signatures, objects = {}, {}
    copies = set()
    selected, checks, sources, failed, rejected = [], {}, {}, [], []
    for part, row in rows.values():
        if row["url"]:
            identity = row["source_rev"], row["url"]
            outcome = row["status"], row.get("reason"), row.get("sha256"), row.get("resolved_rev")
            check(sources.setdefault(identity, outcome) == outcome, 409, "Conflicting link identity")
        if row["status"] != "ok":
            failed.append(row)
            continue
        h = row["sha256"]
        check(re.fullmatch("[0-9a-f]{64}", h) and row["mime"] in EXT, 400, "Invalid media identity")
        pdf = row["kind"] == "pdf"
        check((row["mime"] == "application/pdf") == pdf, 400, "Unexpected media type")
        large = part == "large"
        origin = location if part == LANGUAGE else folder / part
        obj = Object(origin, f"objects/{h[:2]}/{h}", h, row["size_bytes"], large)
        mark = _inspection(row)
        check(signatures.setdefault(h, mark) == mark, 409, "Inconsistent media inspection")
        if reason := REJECTED.get(h):
            # Review is bound to bytes, not a filename. Do not stage even the
            # extracted text of a mislabeled file or of any of its aliases.
            obj.read()
            rejected.append({**row, "part": part, "reason": reason})
            continue
        if (part, h) not in copies:
            raw = obj.read()
            copies.add((part, h))
        if h not in objects:
            validate_file("asset." + EXT[row["mime"]], raw, LARGE if large else NORMAL, product_pdf=pdf)
            if part == "exceptions":
                check(pdf_text.reviewed_tail(raw), 400, "Unapproved PDF exception")
            if pdf:
                media_verify.pdf(raw, row)
            else:
                checks[h] = inspect(raw, row, large)
            objects[h] = obj
        check(row["size_bytes"] == objects[h].size, 409, "Inconsistent object size")
        if pdf:
            info = verify_text(location if part == LANGUAGE else folder, receipts[part], row, objects)
            check(checks.setdefault(h, info) == info, 409, "Different extractions of the same PDF")
        selected.append({**row, "part": part})
    for row in selected:
        h = row["sha256"]
        if isinstance(checks[h], Future):
            checks[h] = checks[h].result()
        if row["kind"] != "pdf":
            check(
                (checks[h]["width"], checks[h]["height"]) == (row["width"], row["height"]),
                409,
                "Different image dimensions",
            )
        row["extraction"] = checks[h]
    excluded = failed + rejected
    stats = {
        "links": len(rows),
        "accepted": len(selected),
        "excluded": dict(Counter(r["reason"] for r in excluded)),
        "excluded_references": [
            {k: r[k] for k in ("source_rev", "path", "line", "column", "reason")} for r in excluded
        ],
        "distinct_originals": len(checks),
        "original_bytes": sum(objects[h].size for h in checks),
        "methods": dict(Counter(i["method"] for i in checks.values())),
        "packages": reports,
    }
    check(not objects.keys() & pages.keys(), 409, "Evidence conflicts with a media object")
    objects.update(pages)
    return target, selected, objects, stats, rejected
