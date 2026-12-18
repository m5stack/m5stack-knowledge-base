"""Recognize a shared model stem only in an already authorized catalog."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from .catalog import (
    _BRAND,
    _EXTRA_VARIANT,
    _SERIES_PREFIX,
    _SERIES_WORD,
    _skus,
    _spelling,
    _visible,
    has_spoken_label,
    names_in_query,
)
from .technical import _BUS, _POINT, _PORT

_FLAGS = re.IGNORECASE | re.ASCII

# Keep the entire identifier phrase. An extra word, decimal or punctuation
# inside an identifier may be a version the current catalog does not contain.
_PHRASE = re.compile(
    r"(?<![a-z0-9_.+/-])[a-z0-9][a-z0-9_.+/-]*(?:\s+[a-z0-9][a-z0-9_.+/-]*)*",
    _FLAGS,
)
_CONDITION = re.compile(rf"\s+(?:{_POINT.pattern}|{_PORT.pattern}|{_BUS.pattern})$", _FLAGS)
_COMPARE = re.compile(
    r"对比|比较|区别|差异|分别|各自|(?:两|多|几|各)款|\bvs\.?\b|[a-z0-9]\s*(?:和|与|及|或|、)\s*[a-z]",
    _FLAGS,
)
_VERSION = re.compile(
    r"(?<![a-z0-9])(?:v|rev\.?)\s*\d|(?:版[次本]|修订)\s*[:：]?\s*[a-z0-9]"
    r"|[一二三四五六七八九十0-9]+\s*版|[\u2160-\u217f]",
    _FLAGS,
)


def _branch(title: str, stem: str) -> str:
    """Return the first distinguishing component, never an arbitrary substring."""
    if len(title) <= len(stem) or title[: len(stem)].casefold() != stem:
        return ""
    tail = title[len(stem) :]
    if tail.startswith("-"):
        return re.split(r"[ -]", tail[1:])[0]
    if stem[-1].isalpha() and (digits := re.match(r"\d+(?=[ -]|$)", tail)):
        return digits[0]
    if (title[len(stem) - 1].islower() or stem[-1].isdigit()) and (
        code := re.match(r"[A-Z]{1,3}(?=$|-[A-Z][a-z])", tail)
    ):
        return code[0]
    if re.fullmatch(r" (?:[A-Z]{1,2}|[vV]?\d+(?:\.\d+)*°?)", tail):
        return tail.strip()
    return ""


def _sku_groups(rows):
    groups = defaultdict(set)
    for row in rows:
        for sku in _skus(row):
            base, _, suffix = _spelling(sku).partition("-")
            if row.get("product") and suffix and "/" not in suffix and re.fullmatch(r"[a-z]+\d+", base):
                groups[base].add((row["product"], suffix))
    return groups


def variant_candidates(assets: list[dict], q: str, *, selected: bool = False) -> tuple[list[str], str]:
    """Return exact visible titles and the remaining question, or ([], q).

    Use selected only after an explicit product or SKU filter has narrowed
    the supplied rows to one model. No other catalog is consulted on retry.
    """
    # Only one-to-one substitutions here. Slice the original query below
    # so that Unicode units, signs and punctuation in the evidence request survive.
    text = re.sub(r"[\uff01-\uff5e\u3000²]", lambda m: unicodedata.normalize("NFKC", m[0]), q)
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text)
    if (
        not re.search("[A-Za-z]", text)
        or _COMPARE.search(text)
        or _VERSION.search(text)
        or has_spoken_label(text)
    ):
        return [], q
    rows = _visible(assets)
    if names_in_query(rows, text):
        return [], q
    text = re.sub(r"(?<![a-z0-9])sku:", "SKU ", text, flags=_FLAGS)
    products = {a["product"] for a in rows if a.get("product")}
    if selected and len(products) != 1:
        return [], q
    series = {_spelling(a.get("series") or "") for a in rows}
    titles = {p: " ".join(unicodedata.normalize("NFKC", p).replace("‐", "-").split()) for p in products}
    sku_groups = _sku_groups(rows)
    hits = []
    for phrase in _PHRASE.finditer(text):
        label = phrase[0]
        # A protocol can itself be part of the model. Peel off one verified
        # condition at a time and stop at the longest attested title prefix.
        stem = _spelling(_BRAND.sub("", label))
        while (condition := _CONDITION.search(label)) and not any(
            t.casefold().startswith(stem) for t in titles.values()
        ):
            label = label[: condition.start()]
            stem = _spelling(_BRAND.sub("", label))
        end = phrase.start() + len(label)
        tail = text[end:].lstrip(" (").casefold()
        if _EXTRA_VARIANT.match(" " + tail) or re.match(r"[-+/_.]\s*[a-z0-9]", tail):
            continue
        if (
            len(stem) < 3
            or stem in series
            or re.fullmatch(_SERIES_WORD, stem)
            or _EXTRA_VARIANT.fullmatch(" " + _SERIES_PREFIX.sub("", stem))
        ):
            continue
        branches = {(p, branch.casefold()) for p, t in titles.items() if (branch := _branch(t, stem))}
        branches.update(sku_groups.get(stem.removeprefix("sku "), ()))
        matches = {p for p, _ in branches}
        # Several revisions of the same longer name do not attest to a
        # shorter family. Nor do two documents about the same product.
        if not matches or (not selected and (len(matches) < 2 or len({b for _, b in branches}) < 2)):
            continue
        groups = {
            _spelling(a["series"]) for a in rows if a.get("product") in matches and a.get("series")
        }
        if len(groups) > 1:
            return [], q
        names = sorted(matches, key=lambda p: (_spelling(p), p))
        left, right = q[: phrase.start()].rstrip(), q[end:].lstrip()
        rest = (left + ("" if right[:1] in "，。？！、；" else " ") + right).strip()
        hits.append((names, rest))
    return hits[0] if len(hits) == 1 else ([], q)
