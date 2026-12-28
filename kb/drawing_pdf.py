"""Corroborate a component row with adjacent, literal labels on one authorized PDF page."""

import re

from . import knowledge, pdf_index
from .db import digest
from .parsers import PARSER_VERSION


def _designator(reference, query):
    if re.fullmatch(r"[A-Z]{1,4}\d{1,4}", reference):
        return reference
    group = re.fullmatch(r"([A-Z]{1,4})(\d{1,4})[-–]\1(\d{1,4})", reference)
    if not group:
        return None
    asked = re.findall(rf"\b{group[1]}(\d{{1,4}})\b", query.upper(), re.ASCII)
    if len(asked) == 1 and int(group[2]) <= int(asked[0]) <= int(group[3]):
        return group[1] + asked[0]


def original_pair(idx, candidates, page, description, row, query=""):
    """Never turn a loose token match, OCR guess or neighboring part into a pin."""
    if not (
        (ref := _designator(row.ref, query))
        and re.fullmatch(r"[A-Z][A-Z0-9./_+-]{3,62}", row.value, re.IGNORECASE | re.ASCII)
        and re.search(r"\d", row.value)
        and len(row.references) == 1
    ):
        return None
    reference = row.references[0]
    files = []
    for item in candidates.values():
        media = item.get("media") or {}
        if (
            item["collection"] != "schematics"
            or item.get("kind") != "schematic_pdf"
            or item.get("product") != description["product"]
            or item.get("sku") not in description["schematic_skus"]
            or item.get("evidence_path") != description["evidence_path"]
            or media.get("legacy")
            or media.get("grouped")
            or media.get("method") not in {"text", "mixed"}
        ):
            continue
        if reference["role"] == "pdf":
            if item["sha256"] != reference["sha256"]:
                continue
            number = reference["page"]
        else:
            # An image's own page coordinate is unrelated to a PDF page.
            # Require a single current single-sheet document, named by the
            # product's actual link, plus a literal match on that sheet.
            if not page or len(description["schematic_skus"]) != 1 or media.get("pages") != 1:
                continue
            content = idx.execute(
                "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
                (page["asset_id"], PARSER_VERSION),
            ).fetchone()
            if not content or media.get("link_sha256") not in {
                digest(url)
                for url in re.findall(r"""https://[^\s)>"']+?\.pdf\b""", content[0], re.IGNORECASE)
            }:
                continue
            number = 1
        if number not in media.get("ocr_pages", []):
            files.append((item, number))
    if len(files) != 1:
        return None
    item, number = files[0]
    result = pdf_index.read(idx, item["asset_id"], PARSER_VERSION, number)
    if not result:
        return None
    text, _, first, _ = result
    lines = text.split("\n")
    offsets = [n for n, line in enumerate(lines) if line.strip().upper() == ref]
    if len(offsets) != 1:
        return None
    n = offsets[0]
    if n + 1 >= len(lines) or lines[n + 1].strip().upper() != row.value.upper():
        return None
    hit = knowledge._passage(
        item,
        {
            "line_start": first + n,
            "line_end": first + n + 1,
            "page": number,
            "heading": ref,
            "snippet": "\n".join(lines[n : n + 2]),
        },
        1,
        {},
    )
    hit["citation"]["refdes"] = ref
    hit["review_required"] = True
    return hit
