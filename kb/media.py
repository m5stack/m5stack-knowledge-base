"""Resolve attachments, API projects and page lookups within the caller's catalog."""

from __future__ import annotations

import re

from . import catalog

IMAGES = "product-images"
PDFS = "product-pdfs"
PROTOCOLS = "product-protocols"
DRAWINGS = "schematics"
MANUALS = "datasheets"
UIFLOW = "uiflow2-docs"
PRODUCTS = "products-docs"
PDF_COLLECTIONS = frozenset({PDFS, DRAWINGS, MANUALS})
_IMAGE_FORMATS = {"jpg", "jpeg", "gif", "webp", "png", "bmp"}
_FLAGS = re.IGNORECASE | re.ASCII
_PHOTO = re.compile(
    r"产品(?:主图|配图|附图|图片?|照(?:片)?)|实物(?:图片?|照(?:片)?)|外观(?:图片?|照(?:片)?)|"
    r"主图|展示图|相册|\b(?:product (?:images?|photos?)|gallery|photos?)\b",
    _FLAGS,
)
_PICTURE = re.compile(r"图片|配图|附图|照片|原图|图像|\bimages?\b", _FLAGS)
_ROLES = (
    ("gallery", _PHOTO),
    (
        "pinout",
        re.compile(
            r"(?:端口|引脚|管脚|脚位)(?:定义|映射|分布)?(?:图片?|图示)|\bpinout (?:images?|diagram)\b",
            _FLAGS,
        ),
    ),
    (
        "dimension",
        re.compile(
            r"(?:外形|产品|机械|结构)?尺寸(?:图片?|图纸)|\bdimension(?:al|s)? (?:drawings?|diagram)\b",
            _FLAGS,
        ),
    ),
    ("diagram", re.compile(r"接线图|连接图|\bwiring diagram\b", _FLAGS)),
    ("schematic", re.compile(r"原理图(?:片|预览图|附图|截图)|\bschematic image\b", _FLAGS)),
)
_PROCEDURE = re.compile(
    r"为什么|多[大少]|怎么(?:画|用|显示|连接|保存|生成)|如何(?:画|用|显示|连接|保存|生成)|教程|示例|分析|识别|图像处理|分辨率|是否|支持"
)
_PDF = re.compile(r"(?a:\bpdf\b)|\.pdf\b", _FLAGS)
_SCHEMATIC = re.compile(r"原理图|回路図|\bschematics?\b", _FLAGS)
_MANUAL = re.compile(r"手册|规格书|\b(?:data[ -]?sheets?|manuals?)\b", _FLAGS)
_PROTOCOL = re.compile(r"协议|寄存器|指令格式|\b(?:registers?|protocol|command format)\b", _FLAGS)
_UI = re.compile(r"\buiflow\s*2(?:\.0)?\b", _FLAGS)
_EXAMPLE = re.compile(
    r"示例(?:程序|代码|工程)?|例程|示范代码|工程文件|样例|\b(?:example|sample)s?\b", _FLAGS
)
_BLOCK = re.compile(r"积木|图形化|(?:\b|\.)(?:m5f2|blockly|blocks?)\b", _FLAGS)
_CODE = re.compile(r"(?:Micro)?Python|\.py\b|代码|源码", _FLAGS)
_PAGE = re.compile(r"第\s*([0-9]{1,4})\s*页|\bpage\s+([0-9]{1,4})\b", _FLAGS)
_LOCATION = re.compile(r"第几页|哪一?页|页码|\b(?:what|which) page\b", _FLAGS)
_ASK = re.compile(r"下载|给我|取回|发我|文件|工程|查找|列出|\b(?:download|files?|projects?)\b", _FLAGS)


def page_number(q):
    match = _PAGE.search(q)
    if match and (_PDF.search(q) or _SCHEMATIC.search(q) or _MANUAL.search(q)):
        return int(match[1] or match[2])
    return None


def page_request(q):
    return bool(_LOCATION.search(q)) or page_number(q) is not None


def media_terms(q):
    """Return exact attachment constraints or None for a prose question."""
    example = (
        _UI.search(q) and _EXAMPLE.search(q) and (_ASK.search(q) or _BLOCK.search(q) or _CODE.search(q))
    )
    if (
        _PROCEDURE.search(q)
        and not (
            example
            and not re.search("怎么|如何|说明|操作|打开|运行|使用|烧录|教程|支持|上传|为什么", q)
        )
    ) or page_request(q):
        return None
    for role, pattern in _ROLES:
        if pattern.search(q):
            pdf = bool(_PDF.search(q))
            where = {PDFS} if pdf else {IMAGES}
            if not pdf and role in {"dimension", "pinout"} and not _PICTURE.search(q):
                where.add(PDFS)
            text = _PICTURE.sub(" ", pattern.sub(" ", q))
            return where, {"role": role}, text, not pdf
    if _PICTURE.search(q):
        return {IMAGES}, {}, _PICTURE.sub(" ", q), True
    if example:
        ext = "m5f2" if _BLOCK.search(q) else "py" if _CODE.search(q) else None
        text = _BLOCK.sub(" ", _CODE.sub(" ", _EXAMPLE.sub(" ", _UI.sub(" ", q))))
        text = re.sub(r"工程|文件|程序", " ", text)
        return (
            {UIFLOW},
            {"kind": "source_code", "role": "example", **({"ext": ext} if ext else {})},
            text,
            True,
        )
    if _PROTOCOL.search(q) and _ASK.search(q) and not _PDF.search(q):
        return {PROTOCOLS}, {}, re.sub("协议|文档|文件", " ", q), True
    return None


def files(allowed, raw, literal):
    q = raw.get("q", "")
    criteria = raw.get("filters", {})
    if not literal and (target := media_terms(q)):
        where, terms, text, many = target
        raw["q"] = text.strip()
        if not raw["q"] and not (criteria or terms):
            terms["kind"] = "image" if IMAGES in where else "document"
        if any(k in criteria and criteria[k] != v for k, v in terms.items()):
            return [], raw
        raw["filters"] = criteria | terms
        if many:
            raw.setdefault("selection", "list")
        return [k for k in allowed if k in where], raw
    if raw.get("collections") or criteria.keys() & {
        "asset_id",
        "path",
        "filename",
        "path_in_repo",
        "role",
        "family",
        "source",
    }:
        return allowed, raw
    kind = criteria.get("kind")
    ext = criteria.get("ext", "").lower() if isinstance(criteria.get("ext", ""), str) else ""
    # Unrelated images do not supply aliases to file-type requests.
    if (
        not literal
        and q
        and not (kind == "image" or ext in _IMAGE_FORMATS or _PICTURE.search(q))
        and (
            _MANUAL.search(q)
            or _SCHEMATIC.search(q)
            or _PDF.search(q)
            or kind
            or re.search(
                r"固件|结构|机械|源码|硬件|设计|封装|\.stl|\b(?:firmware|stl|cad|pcb|step)\b", q, _FLAGS
            )
        )
    ):
        allowed = [c for c in allowed if c != IMAGES]
    return allowed, raw


def same_original(result):
    """Identical manual downloads can have distinct product-page proofs.

    Keep every eligible proof and path in the result. Distinct editions,
    cross-product requests and unknown files still require clarification.
    """
    rows = result["results"]
    filters = result["resolved_filters"]
    if (
        not filters.get("filename")
        or len(rows) < 2
        or any(
            not r.get("media")
            or r.get("kind") != "datasheet"
            or r.get("availability") != "available"
            or not r.get("sha256")
            for r in rows
        )
    ):
        return
    if (
        len({(r["sha256"], r.get("role"), r.get("hardware_version"), r.get("version")) for r in rows})
        == 1
    ):
        result.update(outcome="found", distinct_originals=1)
        result.pop("clarification", None)


def text_scope(allowed, body, mode):
    """Keep ambient technical documents out of routine product field lookup."""
    q = body.q
    if body.collections or body.filters.keys() & {
        "asset_id",
        "path",
        "filename",
        "source",
        "subject",
        "family",
        "kind",
        "role",
        "ext",
        "path_in_repo",
    }:
        return allowed
    omit = {IMAGES}
    if mode == "facts" or not (
        _PDF.search(q)
        or _MANUAL.search(q)
        or _SCHEMATIC.search(q)
        or page_request(q)
        or _PROTOCOL.search(q)
    ):
        omit.add(PDFS)
    if not _PROTOCOL.search(q):
        omit.add(PROTOCOLS)
    return [a for a in allowed if a not in omit]


def pdf_candidates(assets, q):
    """Bind a drawing or named manual before considering words printed inside it."""
    rows = [a for a in assets if a.get("path", "").lower().endswith(".pdf")]
    text = q
    selected = {}
    exact = {
        a["filename"].casefold()
        for a in rows
        if a.get("filename") and a["filename"].casefold() in q.casefold()
    }
    if exact:
        longest = max(exact, key=len)
        if not re.search(r"(?<![a-z0-9._+-])" + re.escape(longest) + r"(?![a-z0-9._+-])", q, _FLAGS):
            return [], q, {}
        selected["filename"] = longest
        text = re.sub(re.escape(longest), " ", text, flags=_FLAGS)
    if _SCHEMATIC.search(text):
        selected["kind"] = "schematic_pdf"
    elif _MANUAL.search(text) and "使用手册" not in text and "开发手册" not in text:
        selected["kind"] = "datasheet"
    rows = catalog.filter_assets(rows, selected, True)
    if not rows:
        return [], text, selected
    products, _, rest = catalog.shared_target(rows, text)
    if products:
        if len(products) != 1:
            return [], text, selected
        hints = catalog.resolve_query(rows, text)
        selected["product"] = products[0]
        for field in ("sku", "version", "hardware_version"):
            if field in hints:
                selected[field] = hints[field]
        rows = catalog.filter_assets(rows, selected, True)
        text = rest
    if rows and not _SCHEMATIC.search(q):
        parts = [
            {
                **r,
                "product": r["subject"],
                "sku": None,
                "product_sources": None,
                "related_products": [],
                "aliases": [],
            }
            for r in rows
            if r["collection"] == MANUALS and r.get("subject")
        ]
        names, _, strip = catalog.shared_target(parts, text)
        if len(names) == 1:
            rows = [r for r in rows if r.get("subject") == names[0]]
            selected["subject"] = names[0]
            text = strip
    role = None
    if _SCHEMATIC.search(q):
        if re.search("主机|主板|mainboard", q, _FLAGS):
            role = "mainboard"
        elif re.search("底座|base", q, _FLAGS) and not products:
            role = "base"
    if role:
        rows = [r for r in rows if r.get("role") == role]
        selected["role"] = role
        text = re.sub("主机|主板|底座|mainboard|base", " ", text, flags=_FLAGS)
    # Several products may point at the same bytes. Return one evidence copy.
    seen = set()
    unique = []
    for row in sorted(rows, key=lambda r: (r["path"], r["asset_id"])):
        identity = row.get("sha256") or row["asset_id"]
        if identity not in seen:
            seen.add(identity)
            unique.append(row)
    return unique, text, selected


def page_hits(db, assets, request, limit):
    from . import knowledge

    q = request["q"]
    rows, text, selected = pdf_candidates(assets, q)
    n = page_number(q)
    hits = []
    count = 0
    if n is not None and n > 0:
        for a in rows:
            row = db.execute(
                "SELECT * FROM chunks WHERE asset_id=? AND page=? ORDER BY id LIMIT 1",
                (a["asset_id"], n),
            ).fetchone()
            if not row:
                continue
            count += 1
            if len(hits) < limit:
                hits.append(
                    {
                        "type": "passage",
                        "product": a.get("product"),
                        "sku": a.get("sku"),
                        "score": 1.0,
                        "snippet": row["snippet"],
                        "heading": row["heading"],
                        "citation": knowledge._citation(a, row["line_start"], row["line_end"], n),
                    }
                )
    elif n is None and rows:
        hits, count = knowledge._page_evidence(db, {a["asset_id"]: a for a in rows}, text, limit)
    return {
        "outcome": "found" if hits else "insufficient_evidence",
        "results": hits,
        "total": count,
        "resolved_filters": {**request.get("filters", {}), **selected},
    }
