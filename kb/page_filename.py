"""Find a complete original filename explicitly bound to a named product page."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import catalog, identity, media

if TYPE_CHECKING:
    from .files import FileQuery

_COLLECTIONS = media.PDF_COLLECTIONS | {media.IMAGES}
_FLAGS = re.IGNORECASE | re.ASCII
_EXT = re.compile(r"\.(?:pdf|" + "|".join(sorted(media._IMAGE_FORMATS)) + ")", _FLAGS)
_LEAD = re.compile(
    r"^(?:(?:请|麻烦|能否|可以|能不能|帮忙|帮我)\s*){0,3}"
    r"(?:给我|发给我|发我|提供|找(?:一下|下)?|下载|获取|我要|我想要|我需要|求)\s*|"
    r"^(?:(?:can|could|would)\s+(?:you|i)\s+)?(?:please\s+)?"
    r"(?:(?:download|find|fetch|get|send|give|share|provide|locate)(?:\s+me)?|i (?:need|want))\s+"
    r"(?:(?:a|an|the)\s+(?:original\s+(?:(?:file|copy)(?: of)?\s+)?)?)?",
    _FLAGS,
)
_TAIL = re.compile(
    r"(?:(?:的\s*)?(?:原件|原文件|原始文件|原图|下载链接)(?:发给?我)?|"
    r"(?:请|能否|能|可以)?(?:发给?我|给我|下载)(?:一份|一下)?(?:吗)?|"
    r"(?:の(?:原本|元ファイル|オリジナル)\s*)?(?:を\s*)?(?:送って|ダウンロードして)?ください|"
    r"(?:を\s*)?ダウンロードしたい(?:です)?|\bplease)$",
    _FLAGS,
)
_FROM = re.compile(r"^(?:(?:请|麻烦|帮我)\s*){0,2}(?:从|在|把)\s*|^(?:from|on)\s+", _FLAGS)
_INFIX = re.compile(
    r"产品(?:详情)?页(?:面)?[上中里内下]?(?:下载|获取)|product\s+page,\s*(?:download|get|send me)\s+",
    _FLAGS,
)
# Keep both slots intact. In particular a title, chip name, SKU or version within
# the basename must not be interpreted as another constraint on the product.
_OWNER = r"(?P<owner>(?=\S)[^,，、!?！？\\\n]{1,160}?(?<!\s))"
_QUOTES = {"'": "'", '"': '"', "\x60": "\x60", "“": "”", "「": "」", "『": "』", "《": "》"}
_FILE = (
    r"""(?P<file>(?=\S)['"\x60“「『《]?[^/\\:*?"'<>|\x60“”「」『』《》\n]{1,255}"""
    + _EXT.pattern
    + r"""['"\x60”」』》]?)"""
)
_ZH_PAGE = _OWNER + r"\s*(?:的\s*)?(?:产品(?:详情)?页(?:面)?|页面?(?=上?链接))"
_EN_PAGE = r"(?:the\s+)?" + _OWNER + r"(?:['’]s)?\s+product\s+page"
_JA_PAGE = _OWNER + r"\s*(?:の\s*)?製品ページ"
_FORMS = tuple(
    re.compile(pattern, _FLAGS)
    for pattern in (
        _ZH_PAGE + r"(?:[上中里内]|下(?!载))?(?:所?(?:链接|引用|列出?|挂|提供|附带))?"
        r"(?:的|下载(?=\s)|获取(?=\s)|文件名为)?\s*" + _FILE,
        _FILE + r"\s*(?:原件\s*)?(?:[，,]\s*)?(?:来自|出自|从|链接在)\s*" + _ZH_PAGE,
        _FILE + r"\s+(?:(?:linked|listed|attached)\s+)?(?:from|on|under|to)\s+" + _EN_PAGE,
        _FILE + r"\s+linked\s+(?:from|on|under|to)\s+(?:the\s+)?" + _OWNER + r"(?:\s+page)?",
        _EN_PAGE + r"(?:['’]s|,\s*(?:download|get|send me))?\s+" + _FILE,
        _JA_PAGE
        + r"(?:に(?:ある|載っている|掲載(?:されている|の)|リンクされている)|から|の)\s*"
        + _FILE,
        _FILE + r"\s*を\s*" + _JA_PAGE + r"から",
    )
)
_OTHER = re.compile(
    r"旧版|历史|归档|過去|旧バージョン|指南|教程|文档中心|ガイド|"
    r"怎么|如何|为什么|不要|别给|://|^/|"
    r"\b(?:history|historical|previous|archived?|old|guide (?:for|to)|user guide|"
    r"instructions?|tutorial|how|what|not|except|instead)\b",
    _FLAGS,
)
_HISTORY = re.compile(r"旧版|历史|旧バージョン|(?:old|older|previous|archived|historical)\s", _FLAGS)
_MULTIPLE = re.compile(_EXT.pattern + r"(?:[,，、]|\s*(?:和|及|与|と)|\s+(?:and|or)\s+)", _FLAGS)


def _parse(q):
    if len(q) > 2048 or not _EXT.search(q):
        return None
    text = q.strip().rstrip("。.!！?？").rstrip()
    text, tail = _TAIL.subn("", text, count=1)
    # A filename can itself begin with a delivery verb. A trailing request
    # allows the literal to start at the beginning of the sentence.
    if tail and re.match(r"下载[^\s/]*\.(?:pdf|png|webp|gif|bmp|jpe?g)(?:\s|来自|出自)", text, _FLAGS):
        lead = False
    else:
        text, lead = _LEAD.subn("", text, count=1)
    if not (lead or tail or _INFIX.search(text)):
        return None
    text = _FROM.sub("", text).rstrip(" ,，")
    for form in _FORMS:
        if m := form.fullmatch(text):
            owner, filename = m["owner"].strip(), m["file"].strip()
            if not owner or _OTHER.search(owner) or _EXT.search(owner):
                return None
            if filename[0] in _QUOTES:
                if _QUOTES[filename[0]] != filename[-1]:
                    return None
                filename = filename[1:-1]
            elif (
                filename[-1] in _QUOTES.values()
                or _HISTORY.match(filename)
                or _MULTIPLE.search(filename)
            ):
                return None
            if not filename.rsplit(".", 1)[0].strip():
                return None
            return owner, filename
    return None


def requested(q: str) -> bool:
    """Recognize retrieval grammar only. A bare filename stays on its usual route."""
    return _parse(q) is not None


_SKU = re.compile(r"(?:^|[ (])sku(?:\s*[:#]\s*|\s+)([a-z0-9][a-z0-9./+-]*)\)?$", _FLAGS)


def _page(assets, owner):
    name = catalog._spelling(identity.normalized(owner))
    if m := _SKU.search(name):
        return name[: m.start()].strip(), m[1]
    if name in assets.skus and name not in assets.owners:
        return "", name
    return name, ""


def _bindings(row):
    # A related product need not link this file. Only direct source records
    # (including a shared drawing's individual page references) establish that.
    if (
        row.get("source") != "product-media"
        or row.get("availability") != "available"
        or not row.get("sha256")
        or row.get("media", {}).get("legacy")
        or row.get("protocol_sources")
        or row.get("evidence_collection") not in {None, media.PRODUCTS}
    ):
        return
    shared = row.get("product_sources") or row.get("drawing_sources")
    for ref in shared or (row,):
        if (
            ref.get("evidence_collection", media.PRODUCTS if shared else None) == media.PRODUCTS
            and ref.get("evidence_line")
            and ref.get("evidence_path")
            and ref.get("evidence_sha256")
            and (ref.get("evidence_source_rev") or row.get("source_rev"))
            and ref.get("product")
            and ref.get("sku")
        ):
            yield ref


def select(assets: catalog.CatalogView, query: FileQuery) -> dict | None:
    """Return the original rows and the page binding for normal review and projection."""
    if (
        query.include_history
        or query.filters.keys() & {"path", "path_in_repo", "repo", "commit"}
        or query.collections
        and _COLLECTIONS.isdisjoint(query.collections)
        or not (parts := _parse(query.q))
    ):
        return None
    filters = catalog._validate(query.filters)

    def missing():
        return {"outcome": "not_found", "resolved_filters": filters, "results": []}

    owner, filename = parts
    if not catalog._equal("filename", filters.setdefault("filename", filename), filename):
        return missing()
    if not assets or query.evidence_collections and media.PRODUCTS not in query.evidence_collections:
        return missing()
    current = assets.default_releases
    name, code = _page(current, owner)
    if code and not catalog._equal("sku", filters.setdefault("sku", code), code):
        return missing()
    if name and name in current.owners:
        filters.setdefault("product", name)
    candidates = current.candidates(name, code)
    scope = _COLLECTIONS.intersection(query.collections or _COLLECTIONS)
    matches = {}
    for row in candidates:
        if row["collection"] not in scope or not catalog._equal(
            "filename", catalog._value(row, "filename"), filename
        ):
            continue
        for ref in _bindings(row):
            if name and catalog._spelling(ref["product"]) != name:
                continue
            if "sku" in filters and (
                row.get("media", {}).get("context") == "comparison"
                or not catalog._equal("sku", ref["sku"], filters["sku"])
            ):
                continue
            product = ref["product"]
            if "product" in filters and not catalog._equal("product", filters["product"], product):
                continue
            matches.setdefault(product, {})[row["asset_id"]] = row
    if len(matches) != 1:
        return missing()
    product, found = matches.popitem()
    filters["product"] = product
    # Product and SKU were checked together on the same source, which may
    # differ from the primary owner of a shared schematic.
    other = {k: v for k, v in filters.items() if k not in {"product", "sku"}}
    rows = catalog.filter_assets(list(found.values()), other)
    if not rows:
        return missing()
    rows.sort(key=lambda r: (r.get("evidence_line", 0), r["asset_id"]))
    answer = {"outcome": "found", "results": rows, "resolved_filters": filters}
    if len(rows) > 1:
        editions = {
            (
                r["sha256"],
                r.get("version"),
                r.get("hardware_version"),
                r.get("locale"),
                r.get("distribution_notice"),
            )
            for r in rows
        }
        if len(editions) == 1:
            answer["distinct_originals"] = 1
        elif query.selection != "list":
            answer.update(outcome="ambiguous", clarification=catalog._clarify(rows))
    return answer
