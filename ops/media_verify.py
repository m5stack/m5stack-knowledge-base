"""Independent publication checks on actual bytes, separate from download receipts."""

from __future__ import annotations

from kb import pdf_text
from kb.db import check
from ops.product_media_gif import gif_metadata
from ops.product_media_io import Rejected, inspect_bytes


def image(raw, row, large):
    """Require the archive and the decoder to agree, even for a renamed file."""
    try:
        actual = gif_metadata(raw) if large else inspect_bytes(raw, "image")
    except ImportError as exc:
        raise RuntimeError("Media publication needs the Pillow development dependency") from exc
    except (Rejected, ValueError, SyntaxError, OSError, EOFError) as exc:
        raise ValueError("Cannot verify the image") from exc
    keys = ("mime", "width", "height", "validation")
    if large:
        keys += ("frames", "total_pixels", "encoded_pixels", "duration_ms", "auto_preview")
    check(
        all(type(actual.get(k)) is type(row.get(k)) and actual.get(k) == row.get(k) for k in keys),
        409,
        "Image does not match its inspection",
    )
    return {"method": "image", "width": actual["width"], "height": actual["height"]}


def pdf(raw, row) -> bool:
    """Recheck the PDF inspection and report print permission without reading text."""
    import pypdfium2 as pdfium

    check(str(pdfium.PYPDFIUM_INFO) == "5.15.2", 409, "Use the pinned PDFium build")
    flag = "pdf_bom" if raw.startswith(b"\xef\xbb\xbf%PDF-") else None
    if pdf_text.reviewed_tail(raw):
        flag = "reviewed_xref_tail"
    check(row.get("validation") == flag, 409, "Unexpected PDF exception")
    try:
        with pdfium.PdfDocument(raw) as doc:
            pages = len(doc)
            encrypted = pdfium.raw.FPDF_GetSecurityHandlerRevision(doc) >= 0
            permissions = pdfium.raw.FPDF_GetDocUserPermissions(doc)
            copyable = bool(permissions & 16)
    except (ValueError, OSError, pdfium.PdfiumError) as exc:
        raise ValueError("PDF could not be inspected") from exc
    check(
        type(row["pages"]) is int
        and 1 <= pages == row["pages"] <= pdf_text.MAX_PAGES
        and row["encrypted"] is encrypted
        and row["copyable"] is copyable,
        409,
        "PDF does not match its inspection",
    )
    return bool(permissions & 4)
