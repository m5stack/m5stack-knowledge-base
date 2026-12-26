"""Locate audited image labels without changing the searchable OCR or its citations."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated

from pydantic import Field, TypeAdapter

from . import knowledge, pdf_previews, pdf_query
from .pdf_text import MAX_PAGES


class _Labels(pdf_previews.Record):
    sha256: pdf_previews.Hash
    page: int = Field(ge=1, le=MAX_PAGES)
    image_sha256: pdf_previews.Hash
    lines: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        min_length=1, max_length=64
    )


_FILE = TypeAdapter(list[_Labels])


def _unique(entries):
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("Duplicate visual evidence field")
    return obj


def _load():
    path = Path(os.environ.get("KB_PDF_VISUAL_FILE", ""))
    expected = os.environ.get("KB_PDF_VISUAL_SHA256")
    if not expected or not path.is_absolute() or path.resolve() != path:
        return []
    raw = pdf_previews.checked_file(path.parent, path.name, 1024 * 1024)
    if pdf_previews.sha(raw) != expected:
        return []
    entries = _FILE.validate_python(json.loads(raw, object_pairs_hook=_unique), strict=True)
    if len({(r.sha256, r.page) for r in entries}) != len(entries):
        return []
    if any(not s.strip() or not s.isprintable() for r in entries for s in r.lines):
        return []
    return entries


def _probe(query, filename):
    # Recheck the original query. The ordinary locator can remove a product,
    # a version or an unquoted instruction before looking up printed words.
    quoted = list(pdf_query._QUOTED.finditer(query))
    if len(quoted) != 1:
        return None
    label = quoted[0][0][1:-1].strip()
    if len(label) > 256 or not label.isprintable() or not any(c.isalnum() for c in label):
        return None
    rest = pdf_query._QUOTED.sub(" ", query)
    rest, count = re.subn(re.escape(filename), " ", rest, flags=re.IGNORECASE | re.ASCII)
    if (
        count != 1
        or not pdf_query.LOCATION.search(rest)
        or pdf_query.PAGE.search(rest)
        or pdf_query.focus(rest).strip(" \t\n，。！？：,.!?:")
    ):
        return None
    # An image label is literal, including case, operators and subscripts.
    # Periods may terminate a sentence but cannot split decimals or members.
    token = r"\w+\-*/=<>!&|^%\[\]±−"
    return re.compile(rf"(?<![{token}.]){re.escape(label)}(?![{token}]|\.\w)")


def locate(store, db, asset, query, limit):
    """Only one already-authorized original may supply OCR and image evidence."""
    if not (probe := _probe(query, asset["filename"])) or not pdf_previews.metadata(store, asset):
        return [], 0
    media = asset["media"]
    pages = media.get("ocr_pages")
    if (
        media["method"] not in {"mixed", "ocr"}
        or not isinstance(pages, list)
        or not all(type(n) is int and 1 <= n <= media["pages"] for n in pages)
    ):
        return [], 0
    hits = []
    count = 0
    try:
        for record in _load():
            if record.sha256 != asset["sha256"] or record.page not in pages:
                continue
            label = next((line for line in record.lines if probe.search(line)), None)
            if not label:
                continue
            # Verify the actual WebP bytes and their dimensions, not just a
            # matching page number in the preview manifest.
            frame, _ = store.pdf_previews.frame(record.sha256, record.page)
            if frame.sha256 != record.image_sha256:
                return [], 0
            row = db.execute(
                """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
                   WHERE c.asset_id=? AND c.page=? AND e.parser=? ORDER BY c.id LIMIT 1""",
                (asset["asset_id"], record.page, knowledge.PARSER_VERSION),
            ).fetchone()
            if not row:
                continue
            count += 1
            if len(hits) < limit:
                hit = knowledge._passage(asset, row, 1.0, {}, chunk_id=row["id"])
                hit.update(visual_match=label, match_scope="pdf_visual", review_required=True)
                hits.append(hit)
    except (OSError, ValueError, KeyError, RuntimeError, OverflowError):
        # An optional sidecar must never block the normal search path.
        return [], 0
    return hits, count
