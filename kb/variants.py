"""Recognize a shared model stem only in an already authorized catalog."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from . import identity
from .catalog import (
    _BRAND,
    _EXTRA_VARIANT,
    _SERIES_PREFIX,
    _SERIES_WORD,
    _WRONG_SERIES,
    _labels,
    _model_spans,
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
    r"|[一二三四五六七八九十0-9]+\s*版(?!本|次)|[\u2160-\u217f]",
    _FLAGS,
)
_PART = r"(?:后缀|尾号|尾码|末尾|后面(?:的)?(?:数字|字母|几位)|型号|版本(?:号)?|版次|新旧版)"
_LOST = (
    r"(?:看不清|没看清|看不到|看不全|看不出|没拍到|没拍全|不完整|不全|模糊|糊了|磨掉|磨损|缺失|残缺|"
    r"分不清|分辨不出|辨认不出|无法(?:分辨|辨认|确定|确认)|不确定|不清|不详|记不清|不记得|没记|忘了|不知道)"
)
_PARTIAL = re.compile(
    rf"{_PART}[\u3400-\u9fff]{{0,6}}{_LOST}|{_LOST}[\u3400-\u9fff]{{0,6}}{_PART}"
    r"|(?:只能|仅能|只)(?:辨认|认出|认得|看得清|看清)(?:出|了)?\s*(?=[a-zA-Z])|只记得(?:型号)?(?:前面|开头|前半)"
    r"|(?:没说|没写|没标明|不清楚|不知道)(?:是)?哪一?款"
)
_MISSING_CODE = re.compile(
    r"(?:仅|只)(?:写|标|印|记)(?:了|着|有)?\s*(?:SKU\s*[:：]?\s*)?"
    r"(?P<code>[a-z]+-?\d+(?:-[a-z0-9]+)*)(?![a-z0-9_./+-])",
    _FLAGS,
)
_TRAILING_DOUBT = re.compile(
    rf"{_PART}(?:有没有|有无|带不带|是否(?:带|是))\s*"
    rf"(?P<suffix>-[a-z0-9][a-z0-9.-]*|v\d+(?:\.\d+)*)\s*(?:还)?{_LOST}",
    _FLAGS,
)
_OTHER_PART = re.compile(
    r"(?:蓝牙|固件|软件|驱动|协议|主控|芯片|传感器|SDK)的?\s*(?:型号|版本)", _FLAGS
)
_MAYBE = re.compile(
    rf"(?:可能|好像|也许|不清楚|{_LOST})"
    r"(?:[\u3400-\u9fff]{0,6}?(?:是不是|是否|有没有|有无|带不带)(?:带有?|有)?"
    r"|是|有|带有?|后缀|版本|(?=\s*(?:-|v\d)))\s*(?:后缀|版本)?\s*"
    r"(?P<suffix>-[a-z0-9][a-z0-9.-]*|v\d+(?:\.\d+)*|[a-z][a-z0-9]{0,11})"
    r"(?![a-z0-9_.+/-]|\s+[a-z0-9])",
    _FLAGS,
)
_MIXED = re.compile(
    r"混在|混放|混到|弄混|混装|混了|没分出|没法分|分不出|分不清|无法区分|(?:随手|随便|随机)(?:抽|拿|取)"
)
_ALTERNATIVE = re.compile(
    r"(?:(?:旧|老|原|基础|标准|普通)版\s*(?:和|与|或)\s*|(?:和|与|或)带\s*)"
    r"(?P<suffix>v\d+(?:\.\d+)*|-?[a-z]{2,12}(?=\s*后缀))(?![a-z0-9_.+/-])",
    _FLAGS,
)


_normalized = identity.normalized


def _stem(label, titles):
    # A protocol may be part of a real model. Stop peeling off conditions
    # as soon as the longest attested title prefix is found.
    stem = _spelling(_BRAND.sub("", label))
    while (condition := _CONDITION.search(label)) and not any(
        t.casefold().startswith(stem) for t in titles
    ):
        label = label[: condition.start()]
        stem = _spelling(_BRAND.sub("", label))
    return label, stem


def _forms(rows):
    """Keep full names and series-relative names in distinct namespaces."""
    for row in rows:
        if row.get("collection") != "products-docs" or not (name := row.get("product")):
            continue
        title = " ".join(unicodedata.normalize("NFKC", name).replace("‐", "-").split())
        series = _spelling(row.get("series") or "")
        short = _SERIES_PREFIX.sub("", title)
        if series and title.casefold().startswith(series + " "):
            short = title[len(series) + 1 :]
        for form in {title, short}:
            prefix = title[: len(title) - len(form)].casefold()
            yield (series, prefix), name, form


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
        code := re.match(r"[A-Z]{1,3}\d*(?=$|-[A-Z][a-z]| [vV]\d+(?:\.\d+)*$)", tail)
    ):
        return code[0]
    if (
        (tail.startswith(" ") or tail.istitle())
        and tail.strip().isalpha()
        and _EXTRA_VARIANT.fullmatch(" " + tail.strip().casefold())
    ):
        return tail.strip()
    if re.fullmatch(r" (?:[A-Z]{1,2}|[vV]?\d+(?:\.\d+)*°?)", tail):
        return tail.strip()
    return ""


_SKU_STEM = re.compile(r"[a-z]+-?\d+(?:-[a-z0-9]+)*", _FLAGS)
_MASKED_CODE = re.compile(
    r"(?<![a-z0-9_.+/-])(?P<stem>[a-z]+-?\d+(?:-[a-z0-9]+)*)"
    r"-(?:\?+|\*+|…+|\.{3,})(?![a-z0-9_.+/-])",
    _FLAGS,
)


def _sku_groups(rows, *, include_exact=False):
    """Index complete segments only, allowing nested suffixes on real codes."""
    groups = defaultdict(set)
    for row in rows:
        if not (name := row.get("product")):
            continue
        for raw in _skus(row):
            code = _spelling(raw)
            if not _SKU_STEM.fullmatch(code):
                continue
            if include_exact:
                groups[code].add((name, ""))
            for mark in re.finditer("-", code):
                base = code[: mark.start()]
                if _SKU_STEM.fullmatch(base):
                    groups[base].add((name, code[mark.end() :]))
    return groups


def _options(forms, stem):
    # Full names take precedence over shorthand. Never union a Hat with a
    # Unit, or variants from different categories with the same prefix.
    groups = defaultdict(set)
    for group, name, form in forms:
        branch = _branch(form, stem)
        if form.casefold() == stem or branch:
            groups[group].add((name, branch.casefold()))
    if len(groups) <= 1:
        return next(iter(groups.values()), None)
    prefixes = {prefix for _, prefix in groups}
    bases = [
        opts
        for (_, prefix), opts in groups.items()
        if (not prefix or len(prefixes) == 1) and any(not branch for _, branch in opts)
    ]
    return bases[0] if len(bases) == 1 else set()


def _sku_options(rows, stem, *, allow_partial):
    """Handle a reported missing ending when the prefix is itself an issued SKU.

    A plain exact SKU still wins, and the existing no-exact-match route handles
    abbreviated families. A root need not be the part before the first dash.
    """
    stem = stem.removeprefix("sku ")
    if not _SKU_STEM.fullmatch(stem):
        return None
    products = [r for r in rows if r.get("collection") == "products-docs"]
    options = _sku_groups(products, include_exact=True).get(stem)
    if not options:
        return None
    names = {name for name, _ in options}
    if not allow_partial and (not any(not tail for _, tail in options) or len(names) < 2):
        return None
    if len({_spelling(row.get("series") or "") for row in products if row.get("product") in names}) > 1:
        return set()
    return options


def _suffix_hint(text, titles):
    """A tentative protocol or model name is not itself a suffix."""
    if maybe := _TRAILING_DOUBT.search(text):
        return maybe
    if _MIXED.search(text) and (pair := _ALTERNATIVE.search(text)):
        return pair
    if not (maybe := _MAYBE.search(text)):
        return None
    word = _spelling(maybe["suffix"])
    if word.startswith("-") or re.match(r"v\d", word) or _EXTRA_VARIANT.fullmatch(" " + word):
        return maybe
    if word in titles or _BUS.fullmatch(word) or _PORT.fullmatch(word):
        return None
    if len(word) <= 3 and any(t + word in titles for t in titles):
        return maybe
    if re.search(r"尾号|后缀|尾码", text) or any(t.endswith("-" + word) for t in titles):
        return maybe
    return None


def _alias_scope(assets, q, *, selected, series):
    """Keep the alias out of the requested property and any condition tokens.

    Use the same longest labels as the file catalog. The knowledge parser
    removes declared labels separately. A complete name always wins over a
    derived spelling, and separate requested models are not one family.
    """
    if series or has_spoken_label(q):
        return None
    clean = " ".join(q.split())
    text = clean.casefold()
    if len(clean) != len(text):
        return None
    rows = _visible(assets)
    proposals = identity.spellings(rows, text, _skus)
    if not proposals:
        return None
    labels = _labels(rows, text)
    spans = _model_spans(text, labels)
    hits = [
        (start, end, key)
        for start, end, key in spans
        if key in proposals and labels[key] == proposals[key]
    ]
    if len(hits) != 1:
        return None
    start, end, key = hits[0]
    names = labels[key]
    # Fullwidth typography of an existing shared code has exactly the same
    # coverage as the literal code. It is not an abbreviated model family.
    plain = _spelling(key)
    if len(names) > 1 and plain != key and labels.get(plain) == names:
        return None
    if selected and len(names) != 1:
        return None
    if any(labels[label] != names for _, _, label in spans):
        return None
    if _EXTRA_VARIANT.match(text[end:]) or _WRONG_SERIES.search(text[:start]):
        return [], q
    return sorted(names, key=lambda v: (_spelling(v), v)), (clean[:start] + " " + clean[end:]).strip()


def partial_family(assets, q, *, selected=False, series=None):
    """An explicitly unreadable suffix can make even a real base title ambiguous.

    Return None for normal resolution, including fully identified alternatives.
    An empty list means an incomplete hint cannot safely identify any visible row.
    """
    series_hint = series and "系列" in q
    text = _normalized(q)
    if not series and (masked := _MASKED_CODE.search(text)):
        options = _sku_options(_visible(assets), _spelling(masked["stem"]), allow_partial=True)
        # A visible separator before a missing ending excludes a bare code.
        names = {name for name, tail in (options or ()) if tail}
        rest = (q[: masked.start()] + " " + q[masked.end() :]).strip()
        if (
            (not selected and len(names) < 2)
            or (selected and len(names) != 1)
            or _MASKED_CODE.search(_normalized(rest))
            or names_in_query(assets, rest)
        ):
            return [], q
        return sorted(names, key=lambda v: (_spelling(v), v)), rest
    if not (
        series_hint
        or _PARTIAL.search(q)
        or _MAYBE.search(q)
        or _MIXED.search(q)
        or _TRAILING_DOUBT.search(text)
    ):
        # A shared, complete code can still be the only information on a
        # label. Do not add suffix variants or reinterpret a comparison.
        if not (selected or series or _COMPARE.search(text)) and (only := _MISSING_CODE.search(text)):
            rows = _visible(assets)
            options = _sku_options(rows, _spelling(only["code"]), allow_partial=False)
            names = {name for name, tail in options or () if not tail}
            start, end = only.span("code")
            rest = (q[:start] + " " + q[end:]).strip()
            if len(names) > 1 and not names_in_query(rows, rest):
                return sorted(names, key=_spelling), rest
        return _alias_scope(assets, q, selected=selected, series=series)
    comparisons = re.sub(r"(?:两|多|几)款", "", q) if _MIXED.search(q) else q
    if _COMPARE.search(comparisons) or has_spoken_label(q):
        return None
    rows = _visible(assets)
    # "X 系列" can mean a partial product name, but a real catalog series wins.
    if series and any(_spelling(a.get("series") or "") == _spelling(series) for a in rows):
        return None
    forms = list(_forms(rows))
    titles = {form.casefold() for _, _, form in forms}
    maybe = _suffix_hint(text, titles)
    model_text = _OTHER_PART.sub(" ", text)
    partial = _PARTIAL.search(model_text) or (
        _MIXED.search(model_text) and re.search(_PART, model_text)
    )
    if not (series_hint or partial) and (not maybe or _OTHER_PART.search(text)):
        return _alias_scope(assets, q, selected=selected, series=series)
    suffix = ""
    if maybe:
        start, stop = maybe.span("suffix")
        suffix = _spelling(maybe["suffix"]).lstrip("-")
        text = text[:start] + " " * (stop - start) + text[stop:]
        q = q[:start] + " " * (stop - start) + q[stop:]
    if _VERSION.search(text):
        return None
    exact = names_in_query(rows, text)
    hit = None
    for phrase in _PHRASE.finditer(text):
        label, stem = _stem(phrase[0], titles)
        if (
            len(stem) < 2
            or re.fullmatch(_SERIES_WORD, stem)
            or not re.search("[a-z]", stem)
            or _BUS.fullmatch(stem)
            or _PORT.fullmatch(stem)
            or _EXTRA_VARIANT.fullmatch(" " + stem)
        ):
            continue
        options = _options(forms, stem)
        if options is None:
            aliases = identity.spellings(rows, stem, _skus).get(stem, ())
            if len(aliases) == 1 and set(names_in_query(rows, stem)) == set(aliases):
                stem = _spelling(next(iter(aliases)))
                options = _options(forms, stem)
        if options is None:
            options = _sku_options(rows, stem, allow_partial=bool(suffix or selected or series_hint))
        if options is None:
            if _SERIES_PREFIX.match(stem) and not names_in_query(rows, label):
                return [], q
            continue
        if hit or not options:
            return [], q
        tail = text[phrase.start() + len(label) :].lstrip(" (").casefold()
        if _EXTRA_VARIANT.match(" " + tail) or re.match(
            r"[-+/_.]\s*(?:[a-z]|\d+(?![\d.°℃%a-z]))", tail
        ):
            return [], q
        base = {name for name, branch in options if not branch}
        if suffix:
            branches = {name for name, branch in options if branch == suffix}
            complete = {
                name
                for _, name, form in forms
                if form.casefold() in {stem + suffix, stem + "-" + suffix, stem + " " + suffix}
            }
            if complete:
                branches &= complete
            # A user choosing the exact base model after clarification
            # has intentionally ruled out the tentative suffix.
            if not branches and not (selected and base):
                return [], q
            names = base | branches
        else:
            names = {name for name, _ in options}
        left, right = q[: phrase.start()], q[phrase.start() + len(label) :]
        if "系列" in text and not re.match(r"^\s*系列", right):
            return None
        rest = left + " " + re.sub(r"^\s*系列", "", right)
        if re.search(r"(?<![a-z0-9])-\s*[a-z]", _normalized(rest), _FLAGS):
            return [], q
        extra = names_in_query(rows, rest)
        if extra:
            if not set(extra) <= names:
                return [], q
            names = set(extra)
        elif exact and set(exact) != base:
            return None
        elif (
            not selected and not base and (len(names) < 2 or len({branch for _, branch in options}) < 2)
        ):
            return [], q
        # An undeclared series is not a second spelling for a single title.
        if series_hint and not (partial or suffix or selected) and len(names) < 2:
            return None
        if selected and len(names) != 1:
            return None
        hit = sorted(names, key=_spelling), rest.strip()
    if hit:
        return hit
    if series_hint and not (partial or suffix):
        return None
    # Preserve the ordinary exact-title and abbreviated SKU routes.
    products = [a for a in rows if a.get("collection") == "products-docs"]
    if exact or (not suffix and variant_candidates(products, q, selected=selected)[0]):
        return None
    return [], q


def variant_candidates(assets: list[dict], q: str, *, selected: bool = False) -> tuple[list[str], str]:
    """Return exact visible titles and the remaining question, or ([], q).

    Use selected only after an explicit product or SKU filter has narrowed
    the supplied rows to one model. No other catalog is consulted on retry.
    """
    text = _normalized(q)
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
        label, stem = _stem(phrase[0], titles.values())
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
