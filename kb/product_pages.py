"""Current product-page evidence, separate from physical file compatibility."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import catalog, editions, identity, knowledge
from .parsers import PARSER_VERSION

_CODE = editions.CODE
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
    editions: tuple[str, ...] = ()
    possible_name: str = ""


def request(q):
    """Keep unrecognized qualifiers and edition suffixes in the question."""
    q = identity.normalized(q).strip(" \t\n?。！!")
    if not q:
        return None
    for pattern in (_SCENES, _END):
        if m := pattern.search(q):
            subject = re.sub(
                r"^(?:请问|我想知道|想了解|麻烦介绍一下|请介绍一下)\s*", "", q[: m.start()]
            ).strip()
            if subject:
                # "X320 是什么" asks for the product. "X320 预装的是什么"
                # asks for the contents of a particular edition.
                if pattern is _END and (labels := editions.question(subject)):
                    return Request(q, False, labels, subject)
                return Request(subject, pattern is _SCENES)
    if labels := editions.question(q):
        return Request(q, False, labels)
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
        if header := _printed_header(page, text):
            codes, line, raw = header
            if code.casefold() in {c.casefold() for c in codes}:
                yield page, codes, line, raw


def _printed_header(page, text):
    lines = text.split("\n")[:8]
    marks = [(n, m) for n, line in enumerate(lines, 1) if (m := _HEADER.fullmatch(line.strip()))]
    if len(marks) != 1:
        return
    line, match = marks[0]
    before = [l.strip() for l in lines[: line - 1] if l.strip()]
    if len(before) != 1 or not before[0].startswith("# "):
        return
    codes = tuple(re.split(r"\s*/\s*", match[1]))
    printed = {c.casefold() for c in codes}
    registered = {k.casefold() for k in catalog._skus(page) if _SKU.fullmatch(k)}
    if registered and registered <= printed and len(codes) == len(printed):
        return codes, line, lines[line - 1]


def constrain_facts(db, candidates, body, result):
    """A page match cannot turn a sibling's cell into a typed fact.

    This applies to explicit facts, filters and follow-up component lookups,
    including when the catalog predates the full printed list of SKUs.
    """
    requested = set(editions.codes(identity.normalized(body.q)))
    if key := body.filters.get("sku"):
        requested.update(editions.codes(key))
    if not requested:
        return False
    keep = []
    cache = {}
    for row in result["results"]:
        sid = row["citation"]["asset_id"]
        page = candidates[sid]
        if row["type"] == "fact" and page["collection"] == "products-docs":
            if sid not in cache:
                codes = {c.upper() for c in catalog._skus(page) if _SKU.fullmatch(c)}
                data = db.execute(
                    "SELECT substr(text,1,2048) FROM extracted WHERE asset_id=? AND parser=?",
                    (sid, PARSER_VERSION),
                ).fetchone()
                mark = _printed_header(page, data[0]) if data else None
                if mark:
                    codes.update(c.upper() for c in mark[0])
                cache[sid] = codes, bool(mark)
            codes, has_header = cache[sid]
            if len(codes) > 1 and (members := codes.intersection(requested)):
                printed = set(editions.codes(identity.normalized(row["snippet"])))
                # A manually registered common spec may have several approved
                # aliases and no edition header. Preserve its unqualified value.
                if not has_header and codes.isdisjoint(printed):
                    keep.append(row)
                    continue
                if len(members) != 1 or codes.intersection(printed) != members:
                    continue
                selected = next(iter(members))
                row.update(
                    match_scope="sku", matched_skus=[selected], selected_sku=selected, sku=selected
                )
        keep.append(row)
    if len(keep) == len(result["results"]):
        return False
    result.update(
        outcome="insufficient_evidence",
        results=keep,
        total=len(keep),
        clarification="同一产品页包含多个型号，现有字段未能确认所查型号。请核对对应版本的原文。",
    )
    # Coverage calculated before scoping no longer describes the answer.
    result.pop("coverage", None)
    return True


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
    # A complete title can itself contain a device number and a feature
    # such as RAM. Prefer its declared name over interpreting the words as
    # separate model constraints. A partial title must still pass below.
    if target.possible_name and named(list(pages.values()), target.possible_name):
        target = Request(target.possible_name, False)
    if target.editions:
        for code in target.editions:
            for page, codes, _, _ in _headers(db, pages, code):
                marked[page["asset_id"]] = (page, codes)
        if len(marked) > 1 and any(len(v[1]) > 1 for v in marked.values()):
            return {
                "results": [],
                "total": 0,
                "outcome": "ambiguous",
                "resolved_filters": body.filters,
                "clarification": "所查型号涉及多个产品页。请分别核对完整型号。",
            }
        if len(marked) != 1:
            return
        page, codes = next(iter(marked.values()))
        if len(codes) < 2:
            return
        targets = {c.upper() for c in codes}.intersection(target.editions)
        return editions.evidence(db, page, codes, target.subject, targets, body)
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
                row.update(
                    review_required=True,
                    match_scope="product_page",
                    page_skus=list(codes),
                    requested_sku=target.subject,
                    page_header_line=line,
                )
                details.append(
                    knowledge._passage(
                        page,
                        {
                            "heading": page["product"],
                            "snippet": label,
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
    if details and len(hits) == 1:
        details[0]["review_required"] = True
        response["identification"] = details
    return response
