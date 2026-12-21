"""Offline page extraction for reviewed product media. No viewer plugins or network calls.

Run from the source root with pinned PDFium and Pillow in an isolated environment.
Only digest-verified, copyable PDFs are eligible. Never prompt for passwords.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from kb import pdf_text
from kb.parsers import MAX_TEXT, pdf_pages
from ops.media_policy import REJECTED

VERSION = "pdfium-5.15.2-pages-1"
LIMIT = 64 * 1024**2


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw)
    os.replace(f.name, path)


def serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def scan_png(page):
    width, height = page.get_size()
    if not (width > 0 and height > 0 and math.isfinite(width + height)):
        raise ValueError("Invalid PDF geometry")
    bitmap = page.render(scale=min(4, 2240 / max(width, height)), grayscale=True)
    try:
        with io.BytesIO() as out:
            bitmap.to_pil().save(out, format="PNG")
            return base64.b64encode(out.getvalue()) + b"\n"
    finally:
        bitmap.close()


def recognize(helper, pending, pages, recognized):
    proc = subprocess.run(
        [helper],
        input=b"".join(pending.values()),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=180,
    )
    for n, raw in zip(pending, proc.stdout.splitlines(), strict=True):
        text = "\n".join(json.loads(raw)).replace("\r", "").replace("\0", "").strip()
        if text and len(text) > len(pages[n].strip()):
            pages[n] = text
            recognized.append(n + 1)
    pending.clear()


def extract(doc, helper):
    pages, ocr, pending = [], [], {}
    chars = 0
    for n in range(len(doc)):
        page = doc[n]
        try:
            text = page.get_textpage()
            try:
                raw = (
                    text.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n").replace("\0", "")
                )
            finally:
                text.close()
            chars += len(raw)
            if chars > MAX_TEXT:
                raise ValueError("PDF too large")
            pages.append(raw)
            if helper and len(re.sub(r"\s", "", raw)) < 8:
                pending[n] = scan_png(page)
                if len(pending) == 8:
                    recognize(helper, pending, pages, ocr)
        finally:
            page.close()
    if pending:
        recognize(helper, pending, pages, ocr)
    return pages, ocr


def produce(raw, row, helper, dest):
    import pypdfium2 as pdfium

    if str(pdfium.PYPDFIUM_INFO) != "5.15.2":
        raise ValueError("Use pinned PDFium")
    digest = row["sha256"]
    summary = {"method": "restricted", "pages": row["pages"]}
    if row.get("copyable") is False or row["encrypted"] and not row.get("copyable"):
        return summary
    with pdfium.PdfDocument(raw) as doc:
        if len(doc) != row["pages"] or not 0 < len(doc) <= pdf_text.MAX_PAGES:
            raise ValueError("Page count mismatch")
        if not pdfium.raw.FPDF_GetDocUserPermissions(doc) & 16:
            return summary
        pages, ocr = extract(doc, helper)
    if not any(p.strip() for p in pages):
        return {**summary, "method": "empty"}
    blob, summary = pdf_text.encode(digest, pages, ocr)
    parsed = pdf_pages({}, pages)
    if not parsed.passages:
        raise ValueError("No PDF passages")
    target = dest / "objects" / digest[:2] / (digest + ".json.gz")
    write(target, blob)
    return {
        **summary,
        "text_sha256": sha(blob),
        "characters": len(parsed.text),
        "passages": len(parsed.passages),
        "size_bytes": len(blob),
        "empty_pages": sum(not p.strip() for p in pages),
    }


def process(args):
    root, dest, helper, row = args
    digest = row["sha256"]
    label = {
        "sha256": digest,
        "version": VERSION,
        "vision": bool(helper),
        "pages": row["pages"],
        "copyable": row.get("copyable"),
        "encrypted": row["encrypted"],
    }
    # A later review must also override any older, successful receipt. Do
    # not open the original, cached text, parser or OCR worker for this SHA.
    # The publisher checks the source digest independently before exclusion.
    if reason := REJECTED.get(digest):
        return {**label, "method": "withheld", "reason": reason}
    path = dest / "receipts" / (digest + ".json")
    source = root / "objects" / digest[:2] / digest
    try:
        if (
            source.is_symlink()
            or source.stat().st_size != row["size_bytes"]
            or row["size_bytes"] > LIMIT
        ):
            raise ValueError("Invalid original")
        raw = source.read_bytes()
        if (
            sha(raw) != digest
            or not raw.startswith((b"%PDF-", b"\xef\xbb\xbf%PDF-"))
            or (b"%%EOF" not in raw[-4096:] and not pdf_text.reviewed_tail(raw))
        ):
            raise ValueError("Invalid PDF identity")
        if path.exists():
            result = json.loads(path.read_bytes())
            if all(k in result and result[k] == v for k, v in label.items()):
                if not result.get("text_sha256"):
                    return result
                target = dest / "objects" / digest[:2] / (digest + ".json.gz")
                if target.exists() and sha(target.read_bytes()) == result["text_sha256"]:
                    return result
        result = {**label, **produce(raw, row, helper, dest)}
        write(path, serialize(result))
        return result
    except Exception as e:  # noqa: BLE001 - do not leak filenames or parser messages
        return {**label, "method": "error", "error": type(e).__name__}


def run(root, manifest, dest, helper=None, workers=3):
    original = manifest.read_bytes()
    batch = json.loads(original)
    if batch["format"] != "product-media-v1":
        raise ValueError("Unexpected media manifest")
    items = {}
    for r in batch["entries"]:
        if r["kind"] != "pdf" or r["status"] != "ok":
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", r["sha256"]):
            raise ValueError("Invalid media key")
        other = items.setdefault(r["sha256"], r)
        if any(r.get(k) != other.get(k) for k in ("encrypted", "copyable", "pages", "size_bytes")):
            raise ValueError("Conflicting PDF metadata")
    results = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for n, receipt in enumerate(
            pool.map(process, [(root, dest, helper, r) for r in items.values()]), 1
        ):
            results.append(receipt)
            if n % 25 == 0 or receipt["method"] == "error":
                print(n, len(items), receipt["method"], receipt.get("error", ""), flush=True)
    summary = {
        "manifest_sha256": sha(original),
        "version": VERSION,
        "documents": len(results),
        "counts": dict(Counter(v["method"] for v in results)),
        "pages": sum(r["pages"] or 0 for r in results),
        "unknown_page_count": sum(not r["pages"] for r in results),
        "ocr_pages": sum(len(r.get("ocr_pages", [])) for r in results),
        "characters": sum(r.get("characters", 0) for r in results),
        "passages": sum(r.get("passages", 0) for r in results),
    }
    write(dest / (summary["manifest_sha256"] + ".json"), serialize({**summary, "results": results}))
    print(serialize(summary).decode(), flush=True)
    return int("error" in summary["counts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--vision", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=3)
    args = parser.parse_args()
    raise SystemExit(
        run(
            args.root,
            args.manifest or args.root / "manifest.json",
            args.destination,
            args.vision.resolve(strict=True) if args.vision else None,
            args.workers,
        )
    )
