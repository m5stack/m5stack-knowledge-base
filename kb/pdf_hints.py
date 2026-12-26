"""Offline MinerU heading suggestions. Only pdf_sections may anchor them to a page."""

from __future__ import annotations

import io
import json
import re
import stat
import unicodedata
import zipfile
import zlib

from . import pdf_sections
from .parsers import MAX_LINES, MAX_TEXT
from .pdf_text import MAX_PAGES

MAX_ZIP = 128 * 1024**2
MAX_JSON = MAX_TEXT
MAX_MEMBERS = 10_000
MAX_PER_PAGE = 256  # pdf_sections._anchors inspects at most this many hints.

_NOISE = re.compile(
    r"^(?:[*†‡]|\[\d+\]|页眉|页脚|脚注|注(?:释|意)?\s*\d*\s*[:：]|"
    r"(?:(?:page|running)\s+)?(?:footnotes?|header|footer)\b|www\.|rev(?:ision)?\.?\s*[:：]?\s*[\d.]+$)|"
    r"©|版权所有|\b(?:copyright|all rights reserved|page\s+\d+\s+of\s+\d+)\b",
    re.IGNORECASE,
)


def _heading(entry):
    level = entry.get("text_level")
    text = entry.get("text")
    if (
        entry["type"] != "text"
        or type(level) is not int
        or not 1 <= level <= 4
        or not isinstance(text, str)
        or len(text) > 256
    ):
        return None
    text = " ".join(text.split())
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in text):
        return None
    key = pdf_sections._key(text)
    if (
        not pdf_sections._title(key, level)
        or _NOISE.search(key)
        or pdf_sections._NOTE.match(key)
        or pdf_sections._CAPTION.match(key)
        or pdf_sections._COMMAND_LINE.match(key)
        or pdf_sections._CODE.match(key)
        or pdf_sections._header([key], 0)
    ):
        return None
    return key, {"text": text, "level": level, "source": "mineru"}


def extract(entries, page_count) -> dict[int, list[dict]]:
    """Map zero-based physical pages to suggestions. Empty pages may be absent."""
    if type(page_count) is not int or not 1 <= page_count <= MAX_PAGES:
        raise ValueError("Invalid PDF page count")
    if not isinstance(entries, list) or len(entries) > MAX_LINES:
        raise ValueError("Invalid MinerU content list")
    pages = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("type"), str) or not entry["type"]:
            raise ValueError("Invalid MinerU content entry")
        index = entry.get("page_idx")
        if type(index) is not int or not 0 <= index < page_count:
            raise ValueError("MinerU page outside the original PDF")
        if candidate := _heading(entry):
            key, hint = candidate
            page = pages.setdefault(index + 1, {})
            # Conflicting levels for the same printed title are not evidence.
            previous = page.setdefault(key, hint)
            if previous and previous["level"] != hint["level"]:
                page[key] = None
            if len(page) > MAX_PER_PAGE:
                raise ValueError("Too many MinerU headings on a page")
    return {
        page: hints
        for page, titles in sorted(pages.items())
        if (hints := [hint for hint in titles.values() if hint])
    }


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate MinerU JSON key")
    return data


def _invalid_number(_):
    raise ValueError("Invalid MinerU JSON number")


def unpack(raw: bytes, page_count) -> dict[int, list[dict]]:
    """Read a single bounded content list in memory. Never open PDF, Markdown or image entries."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_ZIP:
        raise ValueError("Invalid MinerU ZIP size")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                raise ValueError("Too many MinerU ZIP members")
            lists = [m for m in infos if m.filename.casefold().endswith("_content_list.json")]
            if len(lists) != 1:
                raise ValueError("Expected a single MinerU content list")
            member = lists[0]
            if (
                member.orig_filename != member.filename
                or "\\" in member.filename
                or ":" in member.filename
                or any(part in {"", ".", ".."} for part in member.filename.split("/"))
                or stat.S_ISLNK(member.external_attr >> 16)
                or member.flag_bits & 1
                or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or not 0 < member.file_size <= MAX_JSON
            ):
                raise ValueError("Invalid MinerU ZIP member")
            with archive.open(member) as stream:
                data = stream.read(MAX_JSON + 1)
            if len(data) != member.file_size or len(data) > MAX_JSON:
                raise ValueError("Invalid MinerU content list size")
        entries = json.loads(
            data.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_number
        )
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error) as error:
        raise ValueError("Unreadable MinerU result") from error
    return extract(entries, page_count)
