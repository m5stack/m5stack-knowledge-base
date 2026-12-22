"""Resolve requests for mechanical originals in a caller's authorized design catalog."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import catalog, identity

if TYPE_CHECKING:
    from .files import FileQuery

_FLAGS = re.IGNORECASE | re.ASCII
_STL = re.compile(r"(?<![a-z0-9_.+/-])\.?stl\b", _FLAGS)
_MODEL = re.compile(
    r"结构(?:件|模型|文件)|机械(?:模型|文件)|(?:三维|\b3[ -]?d)\s*(?:结构|机械|打印)?\s*(?:模型|文件)|"
    r"\b(?:3[ -]?d|mechanical|cad)\s+(?:models?|files?)\b",
    _FLAGS,
)
_INFORMATION = re.compile(
    r"怎么|如何|怎样|为何|为什么|什么|多少|多[大沉重]|尺寸|重量|规格|参数|原理|教程|步骤|方法|材料|耗材|想知道|请教|"
    r"转换|生成|导出|查看|打开|支持|兼容|许可|版权|商用|授权|切片|层高|(?:能|可以|适合)打印|"
    r"使い方|印刷方法|手順|やり方|[?？]\s*[^?？。.！!\s]|"
    r"\b(?:how|what|why|does|instructions?|tutorials?|printable|print|convert|generate|export|open|"
    r"dimensions?|weight(?=\s+(?:of|and)\b|[,?])|licenses?|licences?|commercial|compatible|support(?:s|ed)?)\b",
    _FLAGS,
)
_DELIVERY = re.compile(
    r"发我|发给|能发|给我|找|求|要|想拿|该拿|下载|获取|在哪|哪里|链接|提供|列出|有没有|有.+吗|"
    r"ください|どこ|ありますか|入手|ダウンロード|"
    r"\b(?:find|locate|share|download|send|get|need|want|provide|where|available|give|fetch)\b",
    _FLAGS,
)


def requested(q: str) -> bool:
    """A file request can describe a repair or a fit check without asking for instructions."""
    if len(q) > 2048:
        return False
    target = _STL.search(q) or _MODEL.search(q)
    if not target or _INFORMATION.search(q):
        return False
    return bool(
        _DELIVERY.search(q) or re.fullmatch(r"\s*(?:模型|文件|ファイル)?[ ?？。.!]*", q[target.end() :])
    )


# Remove only complete descriptions of intended use. A bracket requested as
# a part, unlike a bracket to be designed *using* a model, must stay in scope.
_PURPOSE = re.compile(
    r"(?:方便|用于|用来|以便)(?:我)?(?:画|做|设计|制作)(?:一个|个)?(?:外壳|支架|夹具|底座)(?=\s*(?:[,，。.!！?？]|$))|"
    r"(?:装(?:到|在)(?:面板|机箱|外壳)上?(?:之)?前)?(?:我)?(?:想|要|准备)?(?:试|查|检查|确认|测试)"
    r"(?:一下|下)?(?:干涉|间隙|装配|配合)|"
    r"\b(?:for (?:a )?(?:fit|clearance|interference) (?:check|test)|to check (?:the )?(?:fit|clearance))\b",
    _FLAGS,
)
_UNSURE = re.compile(
    r"(?:工单|同事|需求单)?(?:上)?(?:没说|没写|没标|不清楚|不确定|不知道)(?:要|是)?哪一?(?:半边|一半|边|件)"
)
_ZH = re.compile(
    r"开裂|摔坏|坏了|裂了|断了|掉了|丢了|磨损|缺了?|(?:重新|再|补|重)(?:打印|打)|"
    r"能不能|能否|可否|可以|有没有|哪里|在哪[里儿]?|下载(?:链接|地址)?|请问|麻烦|帮忙|帮我|"
    r"查找|寻找|找(?:一下|下|到)?|发(?:一下|下|给我|我)?|拿到|获取|提供|给我|单独|配套|"
    r"哪(?:一)?(?:个|件|份)|[这那一]一?(?:个|份|件)|就好|就行|文件|模型|原件|链接|料号|"
    r"列出|所有|全部|都给|一下|请|求|把|给|我|想|需要|要|能|该|有|拿|的|了|吗|么|吧"
)
_EN = re.compile(
    r"\b(?:(?:can|could|may|would) i|i (?:want|need)|please|can|could|would|may|you|me|want|need|"
    r"where|is|are|available|download|give|send|"
    r"get|provide|find|locate|share|fetch|files?|models?|original|copy|in|format|for|of|to|the|"
    r"all|list|sku|m5stack)\b",
    _FLAGS,
)
# A standalone "A" following a product may be an edition. Consume articles
# only inside delivery phrases, before any owner spans are removed.
_ARTICLE = re.compile(
    r"(\b(?:want|need|me|find|send|get|share|download|provide|fetch) )an? (?=stl|3[ -]?d|mechanical|copy|file|model)\b",
    _FLAGS,
)
_JA = re.compile(r"ファイル|モデル|ダウンロード|どこですか|ありますか|ください|入手したい|の|は|を")
_PARTS = {**catalog._PART_WORDS, "壳子": "shell", "壳": "shell", "侧边按键": "side button"}
_PART = re.compile(
    r"(?<![a-z0-9_.+/-])(?P<variant>[a-z])\s*(?P<style>版本?|型)|"
    r"\b(?P<english>[a-z][ -](?:version|type)|"
    + "|".join(sorted(set(_PARTS.values()), key=lambda word: (-len(word), word)))
    + r")\b|"
    + "|".join(sorted(_PARTS, key=len, reverse=True)),
    _FLAGS,
)


_EDITION = re.compile(r"[a-z]|(?:v\d+|\d+\.\d+)(?:\.\d+)*|pro|plus|mini|lite|se|adv|ultra|max")
_ORIGINAL = re.compile(r"[a-z0-9_+-]\.(?:" + "|".join(sorted(catalog._SHAPE_EXT)) + r")\b", _FLAGS)


def _qualifiers(rest):
    words = set()

    def piece(match):
        if match["variant"]:
            style = "type" if match["style"] == "型" else "version"
            words.add(match["variant"] + " " + style)
        elif match["english"]:
            words.add(match["english"].replace("-", " "))
        else:
            words.add(_PARTS[match[0]])
        return " "

    rest = _PURPOSE.sub(" ", _UNSURE.sub(" ", rest))
    rest = _PART.sub(piece, _MODEL.sub(" ", _STL.sub(" ", rest)))
    rest = _ZH.sub(" ", _EN.sub(" ", _JA.sub(" ", rest)))
    # Unparsed adjectives, SKUs, release numbers and suffix punctuation
    # are constraints. A near match on a sibling file is not sufficient.
    suffix = rest.strip(" \t,.!?:;，。！？：；、")
    if suffix and not _EDITION.fullmatch(suffix):
        return None
    if words and words.isdisjoint(_PARTS.values()):
        # A bare edition marker can refer to hardware, not a part variant.
        return None
    return words, suffix


def _owner(assets, q):
    text = _ARTICLE.sub(r"\1", identity.normalized(catalog._query_text(q)))
    labels = catalog._labels(assets, text, mentions_only=True)
    # "Frame" can be a standalone product and part of "middle frame".
    # Only the complete part phrase can displace a shorter overlapping name.
    parts = [m for m in _PART.finditer(text) if m["english"]]
    spans = [
        (start, end, key)
        for start, end, key in catalog._model_spans(text, labels)
        if not any(p.start() < start and end <= p.end() for p in parts)
    ]
    names = {name for _, _, key in spans for name in labels[key]}
    return names, text, spans


def _piece(row):
    # Only the basename identifies the part. A host name (e.g. Unit Button)
    # or a directory named Left_Arm is not evidence of a separate part.
    stem = catalog._value(row, "filename").rsplit(".", 1)[0]
    label = " ".join(re.findall("[a-z0-9]+", stem.casefold()))
    owner = " ".join(re.findall("[a-z0-9]+", catalog._fold(row.get("product"))))
    return " " + (label + " ").removeprefix(owner + " ")


def _clarify(rows):
    if len({r.get("product") for r in rows}) == 1:
        parts = [_piece(r) for r in rows]
        for left, right in (("底壳", "面壳"), ("左臂", "右臂"), ("底壳", "前壳")):
            names = [catalog._PART_WORDS[w] for w in (left, right)]
            if all(any(" " + name + " " in p for p in parts) for name in names) and all(
                any(" " + name + " " in p for name in names) for p in parts
            ):
                return f"需要{left}还是{right}？"
    return catalog._clarify(rows)


def model_filename(assets: catalog.CatalogView, query: FileQuery) -> dict | None:
    """Allow a complete product title plus .stl after literal lookup missed."""
    if (
        query.include_history
        or (query.collections and "design-sources" not in query.collections)
        or (query.evidence_collections and "products-docs" not in query.evidence_collections)
    ):
        return None
    text = catalog._query_text(query.q)
    if not text.endswith(".stl") or " " not in text or text in assets.files:
        return None
    # Only bridge a title to its own whole-model basename. Never replace
    # spaces in paths, explicit file filters, part descriptions or editions.
    name = text[:-4]
    filename = text.replace(" ", "_")
    if filename not in assets.files:
        return None
    matches = [
        row
        for row in assets.candidates(name, "")
        if row.get("collection") == "design-sources"
        and row.get("kind") == "design_source"
        and row.get("role") == "mechanical"
        and row.get("evidence_collection") == "products-docs"
        and row.get("availability") == "available"
        and row.get("sha256")
        and row.get("sku")
        and catalog._fold(row.get("product")) == name
        and catalog._fold(catalog._value(row, "ext")) == "stl"
        and catalog._fold(catalog._value(row, "filename")) == filename
    ]
    if not matches:
        return None
    request = query.model_dump(exclude_none=True)
    request["q"] = catalog._value(matches[0], "filename")
    return catalog.select_files(matches, request)


def select(assets: catalog.CatalogView, query: FileQuery) -> dict | None:
    """Match one exact product and all part qualifiers. Leave projection to files.find_files."""
    if (
        not assets
        or not requested(query.q)
        or query.include_history
        or _ORIGINAL.search(query.q)
        or (query.collections and "design-sources" not in query.collections)
        or (query.evidence_collections and "products-docs" not in query.evidence_collections)
    ):
        return None
    names, text, spans = _owner(assets, query.q)
    if len(names) > 1 or not (names or query.filters.keys() & {"product", "sku"}):
        return None
    hints = catalog._Intent()
    if names:
        hints.add("product", next(iter(names)))
    for _, _, label in spans:
        if label in assets.skus:
            hints.add("sku", assets.skus[label])
    hints.add("kind", "design_source")
    hints.add("role", "mechanical")
    if _STL.search(text):
        hints.add("ext", "stl")
    filters = catalog._validate(query.filters)
    catalog._merge_hints(assets, filters, hints)
    qualifiers = _qualifiers(catalog._without(text, spans))
    if hints.inconsistent or qualifiers is None:
        return None
    pieces, suffix = qualifiers
    candidates = [
        r
        for r in catalog.filter_assets(assets, filters)
        if r.get("collection") == "design-sources"
        and r.get("evidence_collection") == "products-docs"
        and r.get("availability") == "available"
        and r.get("sha256")
        and (
            "sku" not in filters
            or any(catalog._equal("sku", code, filters["sku"]) for code in catalog._skus(r))
        )
        and catalog._fold(catalog._value(r, "ext")) in catalog._SHAPE_EXT
    ]
    if not candidates:
        return None
    listing = query.selection == "list" or (
        query.selection is None and re.search(catalog._LIST_WORDS, text, re.ASCII)
    )
    if suffix:
        # An unconsumed edition next to the model is a constraint, even
        # when the general matcher would discard an "A" as an article.
        if not any(
            re.match(rf"\s*(?:的\s*)?{re.escape(suffix)}\b", text[end:], _FLAGS) for _, end, _ in spans
        ):
            return None
        if any(
            catalog._equal(field, catalog._value(row, field), suffix)
            for row in candidates
            for field in ("version", "hardware_version")
        ):
            return None  # Let the ordinary release resolver handle a recorded edition.
    rows = (
        []
        if suffix
        else [r for r in candidates if all(" " + part + " " in _piece(r) for part in pieces)]
    )
    if not rows:
        # A separate part absent from the basename cannot be supplied by
        # a directory or owner name. Leave inventories and pinned originals alone.
        if (
            not names
            or listing
            or filters.keys() & {"filename", "path", "path_in_repo", "asset_id", "commit"}
        ):
            return None
        return {"outcome": "not_found", "results": [], "resolved_filters": filters}
    rows.sort(key=lambda r: (catalog._fold(r.get("path")), r.get("asset_id", "")))
    result = {"outcome": "found", "results": rows, "resolved_filters": filters}
    if not listing and (len(rows) > 1 or _UNSURE.search(text)):
        result.update(outcome="ambiguous", clarification=_clarify(rows))
    return result
