"""Versioned, bounded page text. The original PDF always remains authoritative."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import zlib

from .parsers import MAX_LINES, MAX_TEXT

FORMAT = "m5kb-pdf-1"
MAX_PAGES = 8192
MAX_JSON = 64 * 1024**2
COLLECTION = "pdf-extractions"


def reviewed_tail(raw):
    """One reviewed legacy PDF has a truncated free-entry table after EOF."""
    return (
        len(raw) == 409600
        and hashlib.sha256(raw).hexdigest()
        == "10d611536bf8aee5f5c9603ccee576a33708dbc9cb726ffdd9212b8f5c624627"
        and raw[-10538:-10533] == b"%%EOF"
        and re.fullmatch(rb"[0-9 f\r\n]+", raw[-10533:]) is not None
    )


def validate(data, original):
    if (
        not isinstance(data, dict)
        or set(data) != {"format", "sha256", "pages", "ocr_pages"}
        or data["format"] != FORMAT
        or data["sha256"] != original
        or not re.fullmatch(r"[0-9a-f]{64}", original)
    ):
        raise ValueError("Mismatched PDF extraction")
    pages, ocr = data["pages"], data["ocr_pages"]
    if (
        not isinstance(pages, list)
        or not 1 <= len(pages) <= MAX_PAGES
        or not all(isinstance(p, str) and "\0" not in p and "\r" not in p for p in pages)
        or sum(map(len, pages)) + len(pages) - 1 > MAX_TEXT
        or sum(p.count("\n") + 1 for p in pages) > MAX_LINES
        or not any(p.strip() for p in pages)
        or not isinstance(ocr, list)
        or not all(type(n) is int and 1 <= n <= len(pages) and pages[n - 1].strip() for n in ocr)
        or ocr != sorted(set(ocr))
    ):
        raise ValueError("Invalid PDF page text")
    method = "text"
    if ocr:
        method = "ocr" if len(ocr) == sum(bool(p.strip()) for p in pages) else "mixed"
    return {"method": method, "pages": len(pages), "ocr_pages": ocr}


def encode(original, pages, ocr_pages):
    data = {"format": FORMAT, "sha256": original, "pages": pages, "ocr_pages": ocr_pages}
    summary = validate(data, original)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > MAX_JSON:
        raise ValueError("Oversized PDF extraction")
    return gzip.compress(raw, compresslevel=6, mtime=0), summary


def decode(blob, original, expected):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            raw = stream.read(MAX_JSON + 1)
        if len(raw) > MAX_JSON:
            raise ValueError("Oversized PDF extraction")
        data = json.loads(raw.decode("utf-8"))
        summary = validate(data, original)
        if any(expected.get(k, [] if k == "ocr_pages" else None) != v for k, v in summary.items()):
            raise ValueError("Mismatched page metadata")
        for page in data["pages"]:
            page.encode("utf-8")
        return data["pages"]
    except (OSError, EOFError, RecursionError, zlib.error) as error:
        raise ValueError("Unreadable PDF extraction") from error
