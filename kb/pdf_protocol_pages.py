"""Bind full controller protocol titles to page-local command evidence."""

from __future__ import annotations

import re

from . import pdf_query, pdf_topics
from .parsers_facts import fold

# Only the explicitly published product title is eligible. Never derive
# a controller alias from an attachment path, a partial name or a SKU.
_CONTROLLER = (
    r"(?:m5stack\s+)?(?P<model>(?:unit|module(?:\d+\.\d+)?|hat|base)\s+"
    r"[a-z0-9][a-z0-9.+_-]*(?:\s+[a-z0-9][a-z0-9.+_-]*)*?)"
)
_TITLE = re.compile(
    _CONTROLLER + r"\s+(?P<bus>uart|串口|i2c|spi|at)\s*"
    r"(?:(?:控制|指令|命令|通[讯信])?协议|(?:(?:command|control)\s+)?protocol)"
)
_ASK = re.compile(
    r"^(?:请问\s*)?(?:(?:使用|用|在)\s*)?" + _CONTROLLER + r"\s*(?:的|使用|用|通过)?\s*(?P<request>"
    r"串口|(?<![a-z0-9_.+-])(?:uart|spi|i2c|at(?=\+)))"
)
_BUS_PREFIX = re.compile(r"(?:串口|uart|i2c|spi)\s*(?:(?:控制|通[信讯])?协议|控制)")
_CONFLICT = re.compile(r"\.pdf\b|原理图|数据手册|版本|版次|\bv\d+(?:\.\d+)*[a-z]?\b", re.ASCII)
_GET = re.compile(r"(?:获取|读取|查询)\s*([a-z][a-z0-9_]{1,31})\s*(值|数据|状态|参数|地址)")
_REPLY = re.compile(r"(?:返回|应答|响应|回复)(?:包|数据|帧|参数)")
_TRACK = re.compile(r"([上下])一[首曲]")
_CODE = r"(?:0x)?[0-9a-f]{2,4}"
_AT = re.compile(
    r"(at\+[a-z0-9_]{1,48})\s*(发布|订阅|发送|接收|查询|设置)\s*(消息|主题|数据|状态|参数)"
)
_FILLER = re.compile(
    r"(?:[\s，。！？、,.?!]|的|在|里|中|需要|想要|查看|看|指令|命令|对应|手册|和|与|及|以及)*"
)


def _plan(text):
    """Translate only recognized operations. All remaining qualifiers must bind."""
    rest = pdf_query.LOCATION.sub(" ", text)
    if command := _AT.match(rest):
        code, action, obj = command.groups()
        rest = rest[command.end() :]
        if not re.search("示例|举例|例子", rest):
            return None
        rest = re.sub("示例|举例|例子", " ", rest)
        # Require the outbound command itself, not another command's example
        # or just a mention of the opcode in the table of contents.
        probes = [
            re.compile(
                r"(?:发送|示例)\s*:?\s*" + pdf_query.literal(code).pattern + r"\s*=\s*(?=[^\s=?])"
            ),
            re.compile(action + r"(?:[a-z0-9_-]{1,24})?" + obj),
        ]
        terms = [code, action, obj, "发送", "示例"]
    elif prefix := _BUS_PREFIX.match(rest):
        rest = rest[prefix.end() :]
        if field := _GET.search(rest):
            name, kind = field.groups()
            rest = _GET.sub(" ", rest, count=1)
            target = pdf_query.literal(name).pattern + kind
            probes = [re.compile(r"(?:获取|读取|查询)" + target)]
            terms = [name, kind, "获取", "读取", "查询"]
            if _REPLY.search(rest):
                rest = _REPLY.sub(" ", rest, count=1)
                probes.append(re.compile(_REPLY.pattern + r"\s*:?\s*" + target))
                terms.extend(["返回", "应答", "响应", "回复"])
        elif (actions := _TRACK.findall(rest)) and "控制码" in rest:
            rest = _TRACK.sub(" ", rest).replace("切歌", " ").replace("控制码", " ")
            terms = [a + "一" + suffix for a in actions for suffix in ("曲", "首")]
            probes = [
                re.compile(a + rf"一[曲首]\s*(?:\(\s*{_CODE}\s*\)|:\s*{_CODE}(?![a-z0-9_.+-]))")
                for a in dict.fromkeys(actions)
            ]
        else:
            return None
    else:
        return None
    if _FILLER.fullmatch(rest):
        return terms, probes
    return None


def bind(rows, q):
    """Recognize one named controller and bus before any board drawing matches."""
    text = fold(q)
    if (
        not pdf_query.LOCATION.search(text)
        or pdf_query.PAGE.search(text)
        or _CONFLICT.search(text)
        or not (match := _ASK.match(text))
    ):
        return None
    request = text[match.start("request") :]
    if not _plan(request):
        return None
    model = match["model"]
    bus = match["request"].replace("串口", "uart")
    originals = {}
    identities = set()
    for row in rows:
        if row.get("role") != "protocol" or not row.get("path", "").lower().endswith(".pdf"):
            continue
        title = _TITLE.fullmatch(fold(row.get("product")))
        if title and title["model"] == model and title["bus"].replace("串口", "uart") == bus:
            identities.add(
                (row["product"], row.get("sku"), row.get("version"), row.get("hardware_version"))
            )
            originals.setdefault(row.get("sha256") or row["asset_id"], row)
    if not originals:
        return None
    bound = list(originals.values())
    selected = {"product": bound[0]["product"], "role": "protocol"}
    if len(identities) != 1 or len(bound) > 16:
        return [], request, selected
    return bound, request, selected


def locate(db, rows, text, phrases, limit):
    """Apply all command, reply and quoted conditions before limiting physical pages."""
    from . import knowledge

    if len(phrases) > 14 or not (plan := _plan(text)):
        return [], 0
    terms, probes = plan
    probes = [*(pdf_query.literal(p) for p in phrases), *probes]
    query = " ".join([*terms, *phrases])
    hits, total = knowledge._printed_pages(
        db,
        {r["asset_id"]: r for r in rows},
        query,
        probes,
        limit,
        packets=pdf_query.exact_packets(phrases),
        prefer_row=pdf_topics.priority(terms),
    )
    for hit in hits:
        hit["review_required"] = True
    return hits, total
