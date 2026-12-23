"""Derive reversible spelling changes from complete, visible product names only."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from functools import lru_cache

_DASH = re.compile(r"[\u2010-\u2015\u2212]")
_WIDTH = re.compile(r"[\uff01-\uff5e\u3000²]")
_TOKEN = re.compile(r"[A-Za-z0-9_./+°\u2160-\u217f-]+(?:\([\u3400-\u9fff]+\))?", re.ASCII)
_BREAK = re.compile(r"[- ]|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-zA-Z])(?=\d)")
_CUT = re.compile(r"[- ]")
_ALLOWED = re.compile(r"[a-z0-9][a-z0-9.+/°]*(?:[ -][a-z0-9][a-z0-9.+/°]*)*(?:\([\u3400-\u9fff]+\))?")


def normalized(text):
    """Preserve original offsets when mapping typographic dashes and fullwidth ASCII."""
    text = _WIDTH.sub(lambda m: unicodedata.normalize("NFKC", m[0]), text)
    return _DASH.sub("-", text)


# Keep edition markers distinct from ordinary Japanese words such as
# プロトコル. An unconsumed marker is significant even when a later tokenizer
# accepts only Latin words and Han characters.
_KANA = {
    "ミニ": ("mini",),
    "プラス": ("plus",),
    "プロ": ("pro",),
    "ライト": ("lite",),
    "マックス": ("max",),
    "ウルトラ": ("ultra",),
    "ツー": ("2", "ii"),
    "スリー": ("3", "iii"),
}
_MARKER = re.compile(r"[\u2160-\u217f]|(?<![ァ-ヿ])(?:" + "|".join(_KANA) + r")(?![ァ-ヿ])")
_ROMAN = dict(zip("ⅱⅲⅳⅴⅵⅶⅷⅸ", "23456789", strict=True))
_EDITION = r"(?:plus|lite|pro|mini|max|ultra|adv|se)(?![a-z0-9_/-]|\.\w)"
_SEPARATED = re.compile(rf" (?:- ?)?({_EDITION})", re.ASCII)
# “可能是 -Lite”等独立后缀交给残缺型号消歧，只有紧连的后缀属于整个标识符。
_HYPHENATED = re.compile(r"(?<=\S)-" + _EDITION, re.ASCII)


def separated_edition(text):
    return _SEPARATED.match(text) is not None


def edition_spelling_request(text):
    return edition_marker(text) or _SEPARATED.search(text) is not None


def edition_marker(text):
    # 连字符本身属于标识符，未登记的完整变体不会产生基础型号的 span。
    return _MARKER.search(text) is not None or _HYPHENATED.search(normalized(text)) is not None


def edition_spellings(labels, text):
    """Match a localized suffix only between two complete, visible product titles.

    No inferred part numbers, versions, paths, platform digits or abbreviated
    product names. A collision with a declared spelling keeps that spelling.
    """
    if not edition_spelling_request(text):
        return {}
    owners = defaultdict(set)
    for group in labels.values():
        for product in group:
            name = " ".join(product.casefold().split())
            owners[name].add(product)
    aliases = {}
    # A printed separator before an edition may be entered as a space.
    # Do not strip the rest of the model, shorten a SKU or infer a grade.
    for m in _SEPARATED.finditer(text):
        suffix = "-" + m[1]
        for title, originals in owners.items():
            if not title.endswith(suffix):
                continue
            base = title[: -len(suffix)]
            alias = base + m[0]
            if (
                base in owners
                and len(base) >= 3
                and alias not in labels
                and len(originals) == 1
                and text[: m.end()].endswith(alias)
            ):
                aliases[alias] = originals
    for m in _MARKER.finditer(text):
        marker = m[0]
        if marker in _ROMAN:
            forms = (_ROMAN[marker], unicodedata.normalize("NFKC", marker))
        else:
            forms = _KANA.get(marker, ())
        if not forms or not m.start() or text[m.start() - 1] not in " -":
            continue
        before = text[: m.start() - 1]
        for base in owners:
            if len(base) < 3 or not before.endswith(base):
                continue
            alias = base + text[m.start() - 1 : m.end()]
            if alias in labels:
                continue
            matches = {
                name
                for form in forms
                for sep in ("", "-", " ")
                for name in owners.get(base + sep + form, ())
            }
            if len(matches) == 1:
                aliases[alias] = matches
    return aliases


def _key(text):
    return text.replace(" ", "").replace("-", "")


def _seams(text, pattern):
    """Offsets between attested words after removing separators."""
    pieces = pattern.split(text)
    pos = 0
    cuts = set()
    for part in pieces[:-1]:
        pos += len(part)
        cuts.add(pos)
    return cuts


@lru_cache(maxsize=2048)
def _shape(name):
    # Pure orthography only. The cache never holds queries, scopes or bindings.
    title = " ".join(unicodedata.normalize("NFKC", normalized(name)).split())
    if not _ALLOWED.fullmatch(title.lower()):
        return None
    key = _key(title.lower())
    return key, _seams(title, _BREAK)


def _phrases(text):
    """Bound work per token. Do not break through a slash, decimal or identifier."""
    norm = normalized(text).lower()
    phrases = defaultdict(set)
    words = []
    for token in _TOKEN.finditer(norm):
        if not words or norm[words[-1].end() : token.start()] != " ":
            words = []
        words = words[-8:] + [token]
        end = token.end() - int(token[0].endswith("."))
        for word in words:
            start = word.start()
            label = unicodedata.normalize("NFKC", norm[start:end])
            if "-" in label:
                label = re.sub(r" ?- ?", "-", label)
            if not _ALLOWED.fullmatch(label):
                continue
            original = text[start:end]
            phrases[_key(label)].add((original, label))
    return phrases


def spellings(rows, text, skus):
    """Only propose spellings in this query. Call with already visible rows.

    A word boundary printed in the title may be typed as a space, a hyphen or
    no separator. A new boundary inside an arbitrary word is never allowed.
    SKUs only accept width and dash typography changes, never abbreviation.
    Do not drop a series, infer a suffix, or alter exact filters.
    """
    if not 1 <= len(text) <= 2048:
        return {}
    phrases = _phrases(text)
    if not phrases:
        return {}
    compatible_codes = defaultdict(set)
    for options in phrases.values():
        for original, label in options:
            if original != label and " " not in original and any(c.isdigit() for c in label):
                compatible_codes[label].add(original)
    result = defaultdict(set)
    for row in getattr(rows, "products", rows):
        if row.get("collection") != "products-docs" or not (name := row.get("product")):
            continue
        if compatible_codes:
            for sku in skus(row):
                for alias in compatible_codes.get(sku.casefold(), ()):
                    result[alias].add(name)
        shape = _shape(name)
        if not shape or shape[0] not in phrases:
            continue
        for original, label in phrases[shape[0]]:
            if original == " ".join(name.casefold().split()) or (
                len(shape[0]) < 4 and label != name.casefold()
            ):
                continue
            if _seams(label, _CUT) <= shape[1]:
                result[original].add(name)
    return result
