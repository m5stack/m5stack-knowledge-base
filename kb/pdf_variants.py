"""Suggest printed spelling variants only after exact PDF page lookup fails."""

from __future__ import annotations

import re

from . import knowledge, pdf_index, pdf_query, pdf_topics
from .parsers import MAX_SNIPPET

_FLAGS = re.IGNORECASE | re.ASCII
# Intentionally narrower than pdf_query.focus. For instance, "exactly", "and",
# numbers, negations and additional conditions cannot disappear here.
_NAVIGATION = re.compile(
    r"请问|请|查找|查阅|一下|提到|提及|出现|写了|写有|包含|列出|介绍|关于|"
    r"所在|位于|的|中|在|里|有|了|是|吗|"
    r"\b(?:please|of|in|on|the|is|has|mentions?|contains?|lists?|includes?|shows?|appears?)\b",
    _FLAGS,
)
# Only inflect a regular common noun at the end of a multiword phrase.
# Keep every modifier, in order. Never stem an arbitrary model or register name.
_NOUN = re.compile(
    r"(application|assignment|channel|circuit|command|condition|connection|definition|"
    r"description|diagram|dimension|example|feature|function|interface|limit|map|mode|"
    r"note|operation|output|parameter|pin|port|rating|register|resistor|signal|"
    r"specification|table|terminal|timing|waveform)s?"
)
_COMPOUNDS = {"baud rate", "pin out", "power down", "power up", "wake up"}


def _label(query, filename):
    # Use the unparsed request, before document resolution or stopword removal.
    quoted = list(pdf_query._QUOTED.finditer(query))
    if len(quoted) != 1 or quoted[0][0].startswith("\x60"):
        return None
    label = quoted[0][0][1:-1].strip()
    if not label or len(label) > 128 or not label.isprintable():
        return None
    rest = pdf_query._QUOTED.sub(" ", query)
    if filename.casefold() not in rest.casefold():
        rest = rest.replace("&amp;", "&")
    rest, files = re.subn(re.escape(filename), " ", rest, flags=_FLAGS)
    rest, locations = pdf_query.LOCATION.subn(" ", rest)
    if files != 1 or locations != 1 or _NAVIGATION.sub(" ", rest).strip(" \t\n，。！？：,.!?:"):
        return None
    return label


def _probe(label):
    words = label.lower().split()
    if not (
        label.isascii()
        and 2 <= len(words) <= 6
        and all(re.fullmatch(r"[a-z]{2,}|pull-(?:up|down)", w) for w in words)
    ):
        return None
    phrase = " ".join(words)
    # Flattened superscripts are ambiguous. Only accept a standalone label
    # when the very next line expands the same lowercase footnote marker.
    spaced = r"[ \t]+".join(map(re.escape, words))
    patterns = [rf"^{spaced}(?-i:([a-z])(?=\n\1\.[ \t]+\S))"]
    postings = [phrase]
    if phrase in _COMPOUNDS:
        # A separate printed word, never a prefix such as wakeup_any_low.
        joined = "".join(words)
        patterns.append(rf"(?<![a-z0-9_.+-]){joined}(?![a-z0-9_+(\[]|[.-][a-z0-9])")
        postings.append(joined)
    elif noun := _NOUN.fullmatch(words[-1]):
        prefix = r"\s+".join(map(re.escape, words[:-1]))
        # Document covers can embed a spaced title between an underscore and
        # a version suffix. Do not skip separators inside the phrase itself.
        patterns.append(
            rf"(?<![a-z0-9.+-]){prefix}\s+{noun[1]}s?"
            r"(?:(?![a-z0-9_+]|[.-][a-z0-9])|(?=_v\d+(?:\.\d+)*(?![a-z0-9_.+-])))"
        )
        postings.extend([noun[1], noun[1] + "s"])
    return " ".join(postings), re.compile("|".join(patterns), _FLAGS | re.MULTILINE)


def schematic(label, text):
    # A package suffix, pin prefix or connector family is part of the
    # printed identifier. Expose the entire code, never infer equivalence.
    if not (
        re.fullmatch(r"[A-Z][A-Z0-9_]{4,31}", label)
        and re.search("[0-9]", label)
        and re.search("[A-Z]{2}", label)
    ):
        return None
    segment = r"[A-Za-z0-9_]+(?:[./][A-Za-z0-9_]+)*"
    for code in re.finditer(rf"(?<![\w./+-]){segment}(?:-{segment}){{1,6}}(?![\w./+-])", text):
        if len(code[0]) <= 80 and label in code[0].split("-"):
            return code[0]
    return None


def _boundary(db, asset, candidates, pattern, limit):
    # Read one contiguous excerpt from the verified page. Never manufacture
    # adjacency from neighbouring chunk strings or cross a physical page.
    hits = []
    count = 0
    for number in sorted(candidates):
        part = pdf_index.read(db, asset["asset_id"], knowledge.PARSER_VERSION, number)
        if part is None:
            continue
        text, _, first, _ = part
        if not (found := pattern.search(text)) or len(found[0]) > MAX_SNIPPET:
            continue
        count += 1
        if len(hits) >= limit:
            continue
        start = max(0, found.start() - 90, found.end() - MAX_SNIPPET)
        end = min(start + MAX_SNIPPET, len(text))
        row = {
            "page": number,
            "heading": "",
            "snippet": text[start:end],
            "line_start": first + text.count("\n", 0, start),
            "line_end": first + text.count("\n", 0, end - 1),
        }
        hit = knowledge._passage(asset, row, 1.0, {})
        hit.update(
            match_scope="pdf_variant", review_required=True, matched_text=" ".join(found[0].split())
        )
        hits.append(hit)
    return hits, count


def locate(db, asset, query, limit, *, product=None):
    """Return marked, verifiable excerpts in one authorized original."""
    filename = asset["filename"]
    if product:
        # A product-qualified link title must contain the literal, full
        # product name directly before this file, with no extra qualifiers.
        if product != asset.get("product"):
            return [], 0
        filename = product + " " + filename
    if not (label := _label(query, filename)):
        return [], 0
    drawing = asset.get("kind") == "schematic_pdf"
    probe = _probe(label)
    if not probe and not drawing:
        return [], 0
    postings, pattern = probe or (label, None)
    printed = {}
    candidates = set()
    first = label.split()[0].lower()
    last = label.split()[-1].lower()

    def supports(row, _):
        if not row["page"]:
            return False
        raw = row["snippet"]
        match = pattern and pattern.search(raw)
        actual = match[0] if match else drawing and schematic(label, raw)
        if not actual:
            if (
                pattern
                and len(candidates) < 48
                and (raw.lower().rstrip().endswith(first) or raw.lower().lstrip().startswith(last))
            ):
                candidates.add(row["page"])
            return False
        printed[row["id"]] = " ".join(actual.split())
        return True

    hits, count = knowledge._passages(
        db,
        {asset["asset_id"]: asset},
        postings,
        limit,
        support=supports,
        pages=True,
        prefer_row=lambda row: (bool(pdf_topics.CONTENTS.search(row["snippet"])), row["page"]),
    )
    if not hits and candidates:
        return _boundary(db, asset, candidates, pattern, limit)
    for hit in hits:
        hit.update(match_scope="pdf_variant", review_required=True, matched_text=printed[hit.chunk_id])
    return hits, count
