"""Offline comparison of approved manuals. Never grants rights or merges assets.

Keep receipts in a private, independently pinned manifest. Only identical bytes
can share a blob automatically. For alternate exports, record the reviewed pair
of original digests separately. Re-evaluate when either original changes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path

_FORMAT = "m5kb-manual-identity-1"
_HEX = re.compile(r"[0-9a-f]{64}")
_MAX_FILE = 64 * 1024**2
_MAX_PAGES = 8192
_WORKERS = threading.BoundedSemaphore(2)
_NOTICE = re.compile(
    r"\b(confidential|draft|restricted|watermark|development partners? only|"
    r"internal use only|not for distribution|do not (distribute|share|copy))\b"
    r"|保密|[机機]密|草稿|禁止(?:外[传傳]|[转轉][发發]|复制)|[内內]部使用",
    re.IGNORECASE,
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _seal(record):
    return _sha(json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def _notice(text):
    return _NOTICE.search(unicodedata.normalize("NFKC", text))


def _page(page, copyable, printing, warnings, pdf):
    width, height = page.get_size()
    if not all(math.isfinite(n) and 0 < n <= 100000 for n in (width, height)):
        raise ValueError("Invalid PDF geometry")
    row = {
        "size": [width, height],
        "rotation": page.get_rotation(),
        "annotations": pdf.FPDFPage_GetAnnotCount(page),
        "text_sha256": None,
        "pixels_sha256": None,
    }
    if row["annotations"]:
        warnings.add("annotations")
    if copyable:
        layer = page.get_textpage()
        try:
            text = layer.get_text_bounded()
        finally:
            layer.close()
        if len(text) > 16 * 1024**2:
            raise ValueError("Oversized PDF page")
        # Keep punctuation, units, case, whitespace and version suffixes intact.
        row["text_sha256"] = _sha(text.encode())
        if len(text.strip()) < 8 or "\ufffd" in text or "\0" in text:
            warnings.add("incomplete_text")
        if _notice(text):
            warnings.add("notice")
    if printing:
        # Only a transient low resolution print digest. Never OCR, save a
        # preview or read the text layer of a print-only document.
        bitmap = page.render(
            scale=min(2.0, 1535.99 / max(width, height)),
            optimize_mode="print",
            may_draw_forms=False,
            draw_annots=True,
            rev_byteorder=True,
        )
        try:
            pixels = bytes(bitmap.buffer)
            row["pixels_sha256"] = _sha(pixels)
            if pixels.count(pixels[:1]) == len(pixels):
                warnings.add("uniform_print")
        finally:
            bitmap.close()
    return row


def _inspect(raw, render):
    import pypdfium2 as pdfium

    if str(pdfium.PYPDFIUM_INFO) != "5.15.2":
        raise ValueError("Use the pinned offline PDFium build")
    pdf = pdfium.raw
    rows = []
    warnings = set()
    with pdfium.PdfDocument(raw) as doc:
        if not 0 < len(doc) <= _MAX_PAGES:
            raise ValueError("Invalid page count")
        permissions = pdf.FPDF_GetDocUserPermissions(doc)
        copyable, printable = bool(permissions & 16), bool(permissions & 4)
        if not copyable or not printable:
            warnings.add("restricted")
        if doc.get_formtype() or doc.count_attachments() or pdf.FPDF_GetSignatureCount(doc):
            warnings.add("non_page_content")
        if pdf.FPDFDoc_GetJavaScriptActionCount(doc):
            warnings.add("script")
        meta = doc.get_metadata_dict()
        if any(_notice(v) for v in meta.values()):
            warnings.add("notice")
        for i in range(len(doc)):
            page = doc[i]
            try:
                rows.append(_page(page, copyable, render and printable, warnings, pdf))
            finally:
                page.close()
    return {
        "format": _FORMAT,
        "tools": {"pypdfium2": str(pdfium.PYPDFIUM_INFO), "pdfium": str(pdfium.PDFIUM_INFO)},
        "sha256": _sha(raw),
        "size_bytes": len(raw),
        "labels_sha256": _seal([meta.get(key) for key in ("Title", "Subject", "Keywords")]),
        "copyable": copyable,
        "printable": printable,
        "warnings": sorted(warnings),
        "page_count": len(rows),
        "pages": rows,
    }


def _repeated_xref(raw):
    """A legacy catalog export can end in a repeated run of free xref entries."""
    end = raw.rfind(b"%%EOF", max(0, len(raw) - 65536))
    if end < 0:
        return None
    prefix = raw[: end + 5]
    tail = raw[end + 5 :].lstrip(b"\r\n")
    trailer = prefix.rfind(b"trailer")
    start = prefix.rfind(b"\nxref", 0, trailer)
    if start < 0 or trailer < 0 or len(tail) < 4096:
        return None
    # Match the whole suffix, including partially copied first/last lines.
    # Whitespace, another PDF, arbitrary objects or a second trailer do not qualify.
    rows = tail.splitlines()
    if (
        len(rows) < 3
        or not b"0000000000 65535 f".endswith(rows[0])
        or not b"0000000000 65535 f".startswith(rows[-1])
        or any(row != b"0000000000 65535 f" for row in rows[1:-1])
        or tail not in prefix[start:trailer]
    ):
        return None
    return prefix


def _read(path, sha256, *, catalog=False):
    if not path.is_absolute() or not _HEX.fullmatch(sha256) or path.is_symlink():
        raise ValueError("Expected an absolute regular file and SHA-256")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_FILE:
            raise ValueError("Invalid PDF file")
        raw = f.read(info.st_size + 1)
    if (
        len(raw) != info.st_size
        or _sha(raw) != sha256
        or not raw.startswith((b"%PDF-", b"\xef\xbb\xbf%PDF-"))
        or (b"%%EOF" not in raw[-4096:] and not (catalog and _repeated_xref(raw)))
    ):
        raise ValueError("PDF format or digest mismatch")
    return raw


def fingerprint(path: Path, sha256: str, *, render=True, timeout=180, catalog=False) -> dict:
    """Inspect exactly the pinned bytes. Requires the offline development environment.

    No network, credentials or document paths are passed to the parser.
    Reject failures for review instead of issuing an incomplete receipt.
    """
    if type(render) is not bool or type(catalog) is not bool or not 0 < timeout <= 600:
        raise ValueError("Invalid fingerprint options")
    with _WORKERS:
        raw = _read(Path(path), sha256, catalog=catalog)
        record = _isolated(raw, render, timeout)
        if b"%%EOF" not in raw[-4096:]:
            # Existing, approved files only. Neither the input nor the receipt
            # is replaced by the shorter stream. Never allow automatic reuse.
            prefix = _repeated_xref(raw)
            if not (prefix and render and record["copyable"] and record["printable"]):
                raise ValueError("Incomplete repeated xref proof")
            other = _isolated(prefix, render, timeout)
            if any(record[k] != other[k] for k in record if k not in {"sha256", "size_bytes"}):
                raise ValueError("Repeated xref changed the document")
            record["warnings"] = sorted([*record["warnings"], "repeated_xref_tail"])
    return {**record, "evidence_sha256": _seal(record)}


def _isolated(raw, render, timeout):
    child = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "print" if render else "text"]
    try:
        result = subprocess.run(
            child,
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath},
            check=True,
            timeout=timeout,
        )
        record = json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("PDF inspection failed") from exc
    if record["sha256"] != _sha(raw) or record["size_bytes"] != len(raw):
        raise ValueError("PDF changed during inspection")
    return record


def _checked(record):
    data = record.copy()
    pin = data.pop("evidence_sha256", None)
    if (
        pin != _seal(data)
        or data["format"] != _FORMAT
        or not _HEX.fullmatch(data["sha256"])
        or not 0 < data["page_count"] == len(data["pages"]) <= _MAX_PAGES
    ):
        raise ValueError("Invalid manual evidence")
    return {key: record[key] for key in ("sha256", "tools", "evidence_sha256")}


def compare(new: dict, old: dict) -> dict:
    """Compare trusted receipts. Missing evidence is unknown, never a match.

    A distinct edition still needs a publication decision. A visual match
    alone cannot establish equivalence (fine print, links and permissions).
    """
    identity = {"new": _checked(new), "old": _checked(old)}
    same = new["sha256"] == old["sha256"]
    compatible = new["tools"] == old["tools"]
    x, y = new["pages"], old["pages"]
    flags = set(new["warnings"] + old["warnings"])
    if not compatible:
        flags.add("different_tools")
    if new["labels_sha256"] != old["labels_sha256"]:
        flags.add("different_labels")
    if len(x) != len(y):
        flags.add("different_page_count")
    changes = set(range(min(len(x), len(y)) + 1, max(len(x), len(y)) + 1))

    def match(key):
        if not compatible or any(page[key] is None for pages in (x, y) for page in pages):
            flags.add("unknown_" + key.removesuffix("_sha256"))
            return None
        positions = {i for i, (a, b) in enumerate(zip(x, y), 1) if a[key] != b[key]}
        if positions:
            flags.add("different_" + key.removesuffix("_sha256"))
            changes.update(positions)
        return not positions and len(x) == len(y)

    text = match("text_sha256")
    pixels = match("pixels_sha256")
    match("size")
    match("rotation")
    match("annotations")
    if same:
        decision = "identical"
    elif len(x) != len(y) or (text is False and pixels is False):
        decision = "distinct"
    elif text and pixels and not flags:
        decision = "equivalent_candidate"
    else:
        decision = "review"
    return {
        **identity,
        "decision": decision,
        "same_sha256": same,
        "same_text": text,
        "same_pixels": pixels,
        "differing_pages": sorted(changes),
        "reasons": sorted(flags),
    }


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("print", "text"):
        raise SystemExit(2)
    if os.name == "posix":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if sys.platform == "linux":
            cap = 1536 * 1024**2
            hard = resource.getrlimit(resource.RLIMIT_AS)[1]
            if hard != resource.RLIM_INFINITY:
                cap = min(cap, hard)
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    content = sys.stdin.buffer.read(_MAX_FILE + 1)
    if not 0 < len(content) <= _MAX_FILE:
        raise SystemExit(2)
    print(json.dumps(_inspect(content, sys.argv[1] == "print")))
