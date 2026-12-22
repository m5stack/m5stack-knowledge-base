"""Reviewed corrections for product media. Preserve the signed-off source identity.

An upstream filename, alt attribute or heading is not sufficient evidence for
these corrections. Apply a review only to the exact bytes and original role.
The manifest, file paths and evidence line numbers remain immutable.
"""

import re
from pathlib import Path

ESP32 = "4088efc2e1eb0736a5b8cca17d02e25db02a9bc39ffcf8907a222bf42541dd63"
IP5306 = "38f0f94adb2af36ea33242337ffe4e1bb0f51035fb201396a0d60f367b5bb06b"
TOUGH_C5_PAGE = "e45a92db09a7287436294b69a2f673131ee9a36da3d78d926a396cf75ced3a73"
# The same specs are linked from the pin tables and the datasheet lists.
_DOCUMENTS = {ESP32: "ESP32 系列技术规格书", IP5306: "IP5306 寄存器文档"}


def _images():
    # Keep the compact, byte-pinned evidence table reviewable in a text diff.
    table = Path(__file__).with_name("media_roles.tsv")
    header, *records = table.read_text(encoding="utf-8").splitlines()
    if header.split("\t") != ["sha256", "source_role", "category", "caption"]:
        raise ValueError("Unknown media review schema")
    result = {}
    for line in records:
        sha, source, role, caption = line.split("\t")
        if (
            not re.fullmatch("[a-f0-9]{64}", sha)
            or sha in result
            or source not in {"schematic", "pinout", "illustration", "diagram"}
            or role not in {"diagram", "illustration", "comparison", "dimension"}
            or not caption.strip()
            or len(caption) > 64
        ):
            raise ValueError("Invalid media review")
        result[sha] = source, role, caption
    return result


_IMAGES = _images()


def _captions():
    """A page can use a shared illustration for a different purpose."""
    table = Path(__file__).with_name("media_captions.tsv")
    header, *records = table.read_text(encoding="utf-8").splitlines()
    if header.split("\t") != ["sha256", "page_sha256", "line", "role", "caption"]:
        raise ValueError("Unknown caption review schema")
    result = {}
    for entry in records:
        sha, page, line, role, caption = entry.split("\t")
        if (
            not all(re.fullmatch("[a-f0-9]{64}", value) for value in (sha, page))
            or not re.fullmatch("[1-9][0-9]{0,6}", line)
            or role not in {"illustration", "pinout", "diagram"}
            or not caption.strip()
            or len(caption) > 64
        ):
            raise ValueError("Invalid caption review")
        key = sha, page, int(line), role
        if key in result:
            raise ValueError("Duplicate caption review")
        result[key] = caption
    return result


_CAPTIONS = _captions()


def _reviewed_title(row, media):
    if (
        row.get("collection") != "product-images"
        or row.get("evidence_collection") != "products-docs"
        or not row.get("product")
        or row.get("availability") != "available"
        or not row.get("evidence_source_rev")
        or any(
            media.get(k) for k in ("legacy", "grouped", "context", "language_proof", "reviewed_caption")
        )
    ):
        return None
    key = row.get("sha256"), row.get("evidence_sha256"), row.get("evidence_line"), row.get("role")
    if caption := _CAPTIONS.get(key):
        return dict(
            row,
            title=f"{row['product']} · {caption}",
            media=dict(media, reviewed_caption=caption, caption_basis="product_page"),
        )
    return None


def correction(collection, role, sha):
    """Return (role, caption, context) for a confirmed misclassification."""
    if collection == "product-pdfs" and role == "pinout" and sha in _DOCUMENTS:
        return "datasheet", _DOCUMENTS[sha], None
    if collection == "product-images" and (item := _IMAGES.get(sha)) and item[0] == role:
        _, category, caption = item
        if category == "comparison":
            return "illustration", caption, "comparison"
        return category, caption, None
    return None


def model_conflict(row):
    # The classic ESP32 manual is valid on many pages. Only the link which
    # identifies this particular document as an ESP32-C5 manual is wrong.
    return (
        row.get("collection") == "datasheets"
        and row.get("source") == "product-media"
        and row.get("sha256") == ESP32
        and row.get("kind") == "datasheet"
        and row.get("sku") == "K162"
        and row.get("subject") == "ESP32-C5"
    )


def project(row):
    """Use the same view for direct reads, search, directory and file details."""
    collection = row.get("collection")
    if collection == "products-docs" and row.get("sha256") == TOUGH_C5_PAGE:
        return dict(row, guide_notice="wrong_link")
    if row.get("source") != "product-media":
        return row
    if model_conflict(row):
        # Match the reference-only contract even for a previously published
        # revision. Do not substitute a different page's PDF or its citation.
        ref = dict(
            row,
            availability="reference_only",
            parse_status="skipped",
            sha256=None,
            size_bytes=None,
            review_required=True,
            source_review="model_conflict",
            title="ToughC5 · 手册型号不符 · 原链接待复核",
        )
        for key in ("media", "links", "subject", "aliases", "distribution_notice"):
            ref.pop(key, None)
        return ref
    role = row.get("role")
    fix = correction(collection, role, row.get("sha256"))
    if not (media := row.get("media")) or media.get("role") != role:
        return row
    if not fix:
        if reviewed := _reviewed_title(row, media):
            return reviewed
        # The original publisher used “接线图” for any diagram, including
        # orientation and assembly figures. Keep unreviewed captions neutral.
        if role == "diagram" and " · 接线图 · " in (row.get("title") or ""):
            return dict(row, title=row["title"].replace(" · 接线图 · ", " · 示意图 · ", 1))
        return row
    category, caption, context = fix
    props = dict(media, source_role=role, role=category, reviewed_caption=caption)
    if context:
        props["context"] = context
    return dict(row, role=category, title=f"{row['product']} · {caption}", media=props)
