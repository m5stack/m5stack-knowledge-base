"""Save one revision-bound, verified PDF page image with no automatic downloads."""

import os
import re

from ..page_image import MAX_EDGE, MAX_FRAME, valid_frame
from . import handbook
from .fetch_original import (
    FILES,
    ID,
    SHA,
    Failure,
    checked,
    guard_output,
    language_fields,
    original,
    save,
)


def _number(header, cap):
    if not re.fullmatch("[1-9][0-9]{0,7}", header or "") or int(header) > cap:
        raise Failure("invalid_page_image")
    return int(header)


def available(asset):
    if "pdf_preview" not in asset:
        return {}
    info = asset["pdf_preview"]
    media = asset.get("media")
    if (
        not isinstance(media, dict)
        or not isinstance(asset.get("links"), dict)
        or not isinstance(asset.get("asset_id"), str)
    ):
        raise Failure("invalid_page_image")
    source = asset.get("source")
    if source == handbook.COLLECTION or asset.get("collection") == handbook.COLLECTION:
        if (
            source != handbook.COLLECTION
            or asset.get("kind") != "datasheet"
            or asset.get("role") != "manual"
            or media.get("role") != "manual"
            or media.get("method") != "text"
        ):
            raise Failure("invalid_page_image")
        handbook.fields(asset)
    elif source != "product-media":
        raise Failure("invalid_page_image")
    if (
        not isinstance(info, dict)
        or set(info) != {"format", "pages", "max_edge"}
        or info["format"] != "webp"
        or type(info["max_edge"]) is not int
        or not 1 <= info["max_edge"] <= MAX_EDGE
        or type(info["pages"]) is not int
        or not 1 <= info["pages"] <= 8192
        or type(media.get("pages")) is not int
        or info["pages"] != media["pages"]
        or media.get("method") not in ("mixed", "ocr", "text")
        or asset.get("availability") != "available"
        or asset.get("ext") != "pdf"
        or "distribution_notice" in asset
        or "source_review" in asset
        or (asset.get("links") or {}).get("original") != f"{FILES}/{asset['asset_id']}/original"
    ):
        raise Failure("invalid_page_image")
    return {"pdf_preview": info}


def read_image(http, mcp, cite, output):
    if not SHA.fullmatch(cite.get("sha256") or "") or type(cite.get("page")) is not int:
        raise Failure("invalid_page_citation")
    asset = original(http, mcp, cite["asset_id"], cite["sha256"])
    if any(asset.get(k) != cite.get(k) for k in ("doc_id", "revision", "collection")) or (
        (asset.get("media") or {}).get("pages") != cite.get("pages")
    ):
        raise Failure("identity_mismatch")
    return image(http, asset, cite["page"], output)


def image(http, asset, page, output):
    if os.path.lexists(output):
        raise Failure("output_exists")
    if output.suffix.lower() != ".webp":
        raise Failure("expected_webp_path")
    info = available(asset).get("pdf_preview")
    if not info or type(page) is not int or not 1 <= page <= info["pages"]:
        raise Failure("page_image_unavailable")
    identifier, revision, digest = asset["asset_id"], asset["revision"], asset["sha256"]
    if (
        not ID.fullmatch(identifier)
        or not SHA.fullmatch(digest)
        or type(revision) is not int
        or not 1 <= revision <= 9999999999999999
    ):
        raise Failure("invalid_page_image")
    path = f"{FILES}/{identifier}/pdf-pages/{page}"
    with http.stream("GET", path, params={"revision": revision, "sha256": digest}) as response:
        checked(response)
        h = response.headers
        size = _number(h.get("content-length"), MAX_FRAME)
        width = _number(h.get("x-page-width"), info["max_edge"])
        height = _number(h.get("x-page-height"), info["max_edge"])
        expected = h.get("x-page-sha256", "")
        if not SHA.fullmatch(expected) or any(
            h.get(k) != v
            for k, v in {
                "content-type": "image/webp",
                "x-original-sha256": digest,
                "x-revision": str(revision),
                "x-pdf-page": str(page),
                "x-pdf-pages": str(info["pages"]),
            }.items()
        ):
            raise Failure("invalid_page_image")
        result = {
            "outcome": "verified",
            "asset_id": identifier,
            "revision": revision,
            "page": page,
            "pages": info["pages"],
            "original_sha256": digest,
            "page_sha256": expected,
            "size_bytes": size,
            "width": width,
            "height": height,
            "format": "webp",
            **language_fields(asset),
        }
        guard_output(http, result)
        save(
            response, output, expected, size, check_bytes=lambda data: valid_frame(data, width, height)
        )
        return result
