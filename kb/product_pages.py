"""Current product-page evidence, separate from physical file compatibility."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import catalog, identity, knowledge
from .parsers import PARSER_VERSION

_CODE = r"[a-z]{1,3}-?\d{2,4}(?:-[a-z0-9]+)*"
_FLAGS = re.IGNORECASE | re.ASCII
_SKU = re.compile(_CODE, _FLAGS)
_HEADER = re.compile(
    r"""<span\s+class=["']product-sku["']>\s*SKU\s*[:：]\s*("""
    + _CODE
    + r"(?:\s*/\s*"
    + _CODE
    + r")*)\s*</span>",
    _FLAGS,
)
_INTRO = re.compile(
    r"^(?:能否|能不能|请问|请|帮我|给我|简单|简要|麻烦|我想了解|想了解|想知道|\s)*"
    r"(?:(?:介绍|说明|讲讲|了解)(?:一下|下)?\s*|(?:please\s+)?(?:describe|introduce|what(?:'s| is))\s+)"
    r"(?P<subject>.+?)(?:\s+(?:used for|for|used to do))?$",
    _FLAGS,
)
_END = re.compile(
    r"(?:\s*的)?\s*(?:产品(?:简介|介绍|描述|用途)|简介|介绍(?:一下)?|有什么(?:用(?:处|途)?|作用)|"
    r"(?:主要)?(?:用途|作用|功能)(?:是什么|是啥|有哪些)?|(?:主要)?是(?:一款)?(?:什么|啥)(?:产品|设备|东西)?|"
    r"是(?:个)?(?:用来|拿来|主要)?(?:做什么|干什么|干嘛|做啥|干啥)的?|有啥用|能做什么|能干嘛|"
    r"(?:は|って)何(?:ですか|に使うの|に使いますか)?|\s+(?:overview|description|purpose))$",
    _FLAGS,
)
_SCENES = re.compile(
    r"(?:\s*的)?\s*(?:(?:常见|主要|典型)?(?:应用场景|使用场景|适用场景)(?:是什么|有哪些)?|"
    r"(?:可以|能|适合|一般)?(?:用在|用于|适用于)(?:哪些|什么|哪种|什么样的)场景|"
    r"\s+(?:use cases?|applications?))$",
    _FLAGS,
)
_DESCRIPTION = ("描述", "产品描述", "产品介绍", "简介", "概述", "Overview", "Description")
_APPLICATIONS = ("应用场景", "应用", "使用场景", "Applications", "Use cases")


@dataclass(frozen=True)
class Request:
    subject: str
    scene: bool


def request(q):
    """Only complete introductory questions. Preserve unknown suffixes and constraints."""
    q = identity.normalized(q).strip(" \t\n?。！!")
    if not q:
        return None
    for pattern in (_SCENES, _END):
        if m := pattern.search(q):
            subject = re.sub(
                r"^(?:请问|我想知道|想了解|麻烦介绍一下|请介绍一下)\s*", "", q[: m.start()]
            ).strip()
            if subject:
                return Request(subject, pattern is _SCENES)
    if m := _INTRO.fullmatch(q):
        return Request(m["subject"].strip(), False)


def _headers(db, pages, code):
    """FTS is only a locator. Verify the whole code on the source's own heading."""
    rows = db.execute(
        """SELECT DISTINCT c.asset_id, substr(e.text,1,2048)
             FROM chunks_fts CROSS JOIN chunks c ON c.id=chunks_fts.rowid
             JOIN extracted e USING(asset_id)
            WHERE chunks_fts MATCH ? AND c.line_start<=8 AND e.parser=?
              AND c.asset_id IN (SELECT value FROM json_each(?))""",
        ('body:"' + code + '"', PARSER_VERSION, knowledge._ids(pages)),
    )
    for sid, text in rows:
        page = pages[sid]
        lines = text.splitlines()[:8]
        marks = [(n, m) for n, line in enumerate(lines, 1) if (m := _HEADER.fullmatch(line.strip()))]
        if len(marks) != 1:
            continue
        line, match = marks[0]
        before = [l.strip() for l in lines[: line - 1] if l.strip()]
        if len(before) != 1 or not before[0].startswith("# "):
            continue
        codes = tuple(re.split(r"\s*/\s*", match[1]))
        printed = {c.casefold() for c in codes}
        registered = {k.casefold() for k in catalog._skus(page) if _SKU.fullmatch(k)}
        if (
            registered
            and registered <= printed
            and code.casefold() in printed
            and len(codes) == len(printed)
        ):
            yield page, codes, line, match[1]


def named(pages, phrase):
    names, text, spans = catalog._mentions(pages, phrase)
    other = catalog._BRAND.sub(" ", catalog._without(text, spans)).strip()
    if other or len(spans) != 1:
        return []
    return [a for a in pages if a.get("product") in names]


def _section(db, page, headings):
    rows = db.execute(
        """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
        WHERE c.asset_id=? AND e.parser=? AND c.heading IN (SELECT value FROM json_each(?))
        ORDER BY c.line_start,c.id""",
        (page["asset_id"], PARSER_VERSION, knowledge._ids(headings)),
    )
    for row in rows:
        text = row["snippet"].strip()
        if text.startswith(("#", "|", "<", "![", "http")) or not re.search(
            r"[a-zA-Z0-9\u3400-\u9fff]", text
        ):
            continue
        return knowledge._passage(page, row, 0, {})


def lookup(db, pages, target, body):
    marked = {}
    if _SKU.fullmatch(target.subject):
        marked = {
            a["asset_id"]: (a, codes, n, label)
            for a, codes, n, label in _headers(db, pages, target.subject)
        }
    hits = [m[0] for m in marked.values()] if marked else named(list(pages.values()), target.subject)
    if not hits:
        return
    rows = []
    details = []
    for page in hits:
        row = _section(db, page, _APPLICATIONS if target.scene else _DESCRIPTION)
        if target.scene and not row:
            row = _section(db, page, _DESCRIPTION)
            if row:
                row["review_required"] = True
        if not row:
            continue
        rows.append(row)
        if match := marked.get(page["asset_id"]):
            _, codes, line, label = match
            if len(codes) > 1:
                row.update(review_required=True, match_scope="product_page", page_skus=list(codes))
                details.append(
                    knowledge._passage(
                        page,
                        {
                            "heading": page["product"],
                            "snippet": "SKU:" + label,
                            "line_start": line,
                            "line_end": line,
                            "page": None,
                        },
                        0,
                        {},
                    )
                )
    if not rows:
        return
    response = {
        "outcome": "found" if len(hits) == 1 else "ambiguous",
        "total": len(rows),
        "results": rows[: body.limit],
        "resolved_filters": body.filters,
    }
    if len(hits) > 1:
        response["clarification"] = "多页匹配该名称或 SKU，请核对完整产品名。"
    if details:
        response["identification"] = details[: body.limit]
    return response
