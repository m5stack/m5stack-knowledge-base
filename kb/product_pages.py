"""Current product-page evidence, separate from physical file compatibility."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import catalog, editions, identity, knowledge, packaging, technical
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
    r"(?:(?:the )?(?:purpose|function|role) of )?(?:the )?"
    r"(?P<subject>.+?)(?:\s+(?:(?:used|designed|intended) for|for|used to do))?$",
    _FLAGS,
)
_END = re.compile(
    r"(?:\s*的)?\s*(?:产品(?:简介|介绍|描述|用途)|简介|介绍(?:一下)?|有什么(?:用(?:处|途)?|作用)|"
    r"(?:主要)?(?:用途|作用|功能)(?:是什么|是啥|有哪些)?|(?:主要)?是(?:一款)?(?:什么|啥)(?:产品|设备|东西)?|"
    r"(?:是(?:个)?|能|可以)(?:用来|拿来|主要)?(?:做什么|干什么|干嘛|做啥|干啥)用?的?|"
    r"主要有什么(?:用途|用处|作用)|有啥用|"
    r"(?:は|って)何(?:ですか|に使うの|に使いますか)?|\s+(?:overview|description|purpose))$",
    _FLAGS,
)
_PURPOSE = re.compile(r"what does (?:the )?(.+?) do|what can i use (?:the )?(.+?) for", _FLAGS)
# Only a complete component name and a complete owner are admissible.
# Quantity, compatibility and code questions stay on their original paths.
_ID = r"(?=[a-z0-9-]{3,36}\b)(?=[a-z-]+\d{2})[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
_PART = rf"(?P<part>{_ID})"
_PART_BUS = re.compile(
    rf"(?:请问\s*)?(?:板?上|里(?:面)?|中|内|板载)的?\s*{_PART}\s*(?:芯片)?的?\s*"
    rf"(?P<bus>{technical._BUS.pattern}|esp[-_ ]?now\b)\s*",
    _FLAGS,
)
_PART_ADDRESS = re.compile(r"(?:通[信讯])?\s*(?:从机)?地址(?:是多少|是什么|是啥|多少)?\s*[?。!]*")
_PART_LABEL = re.compile(
    r"mcu|主控(?:芯片)?|(?:音频)?(?:编解码器|编解码芯片)|(?:i/?o\s*[拓扩]展|电源管理|时钟)芯片|"
    r"(?:温湿度|温度|光照|气压)?传感器|imu|rtc",
    _FLAGS,
)
_ROLE = [
    re.compile(pattern, _FLAGS)
    for pattern in (
        r"(?:请问\s*)?(?P<owner>.+?)\s*(?:(?:板?上|里(?:面)?|中|内)的?|的|通过)\s*"
        + _PART
        + r"\s*(?:芯片|传感器)?(?:是(?:用来)?(?:做什么|干嘛|干什么|测什么)用?的?|"
        r"(?:的)?(?:作用|用途|功能)是什么|有什么(?:用(?:途)?|作用|功能)|是什么用途|"
        r"负责(?:什么|哪些操作|检测哪些数据)|实现什么功能)",
        r"(?:what (?:does|is|role does|function does|tasks does|purpose does)|"
        r"(?:which|what) (?:quantities|properties) does) (?:the )?"
        r"(?:(?:purpose|role|function) of (?:the )?)?"
        + _PART
        + r"(?: chip| sensor)?(?: do| (?:used )?for| play| provide| handle| measure)?"
        r" (?:in|on) (?:the )?(?P<owner>.+?)(?: do| measure)?",
    )
]
# Keep the recipient and the proposed power source separate. A picture request,
# output, voltage, specific connection or operating condition is not this question.
_SOURCE_REQUEST = [
    re.compile(pattern, _FLAGS)
    for pattern in (
        (
            r"(?:请问\s*)?(?:如何|怎么|能否|可以)?给\s*(?P<owner>.+?)\s*"
            r"(?:使用|用|通过)\s*(?P<medium>.+?)\s*供电吗?"
        ),
        (
            r"(?:请问\s*)?(?:如何|怎么|能否|可以)?(?:使用|用|通过)\s*(?P<medium>.+?)\s*"
            r"给\s*(?P<owner>.+?)\s*供电吗?"
        ),
        (
            r"(?:how (?:can|do|should) i|can i) power (?:the )?(?P<owner>.+?) "
            r"(?:from|with|using|via|over) (?:an? |the )?(?P<medium>.+?)"
        ),
    )
]
# The right side is deliberately broader. A possible synonym disables the
# absence check, but never counts as evidence that a source can power a board.
_SOURCE_TERMS = [
    (re.compile(name, _FLAGS), re.compile(hint, _FLAGS))
    for name, hint in (
        (r"usb(?:[ -]?(?:type[ -]?)?c)?|type[ -]?c", r"usb|type[ -]?[abc]\b|vbus|通用串行"),
        (r"grove", r"grove|hy2|4p"),
        (r"poe|power over ethernet|以太网", r"poe|ethernet|802\.3|rj-?45|以太网|网线|网络供电"),
        (
            r"电池(?:组)?|battery(?: pack)?|batteries",
            r"电池|电芯|充电|锂电|锂离子|锂聚合物|batt|lith|cell|li[- ]?(?:ion|po)|\bbat\b",
        ),
        (
            r"太阳能(?:板|电池板)?|(?:solar|photovoltaic) (?:panel|cell)",
            r"太阳能|光伏|太陽電|太阳电|solar|photovoltaic|\bpv\b",
        ),
    )
]
# A component name on a product page can describe the previous generation.
# Only explicit, directional replacements invalidate the current premise.
_REPLACED = re.compile(
    rf"\s*(?:替换为|更换为|(?:was |has been )?replaced by (?:the )?)\s*({_ID})\b", _FLAGS
)
_REPLACED_CN = re.compile(rf"\s*(?:已|已经)?被\s*({_ID})\s*(?:替换|取代)", _FLAGS)
_REPLACES = re.compile(r"\breplaces\s+(?:the\s+)?$", _FLAGS)
_WITH = re.compile(rf"\s+with\s+(?:the\s+)?({_ID})\b", _FLAGS)
_HYPOTHETICAL = re.compile(
    r"可(?:以|选)?(?:把|将)?\s*$|如(?:果|需)|若|假设|无需|不(?:再)?(?:把|将)|未将|"
    r"\b(?:if|unless|might|could|can|optional|not|never)\b",
    _FLAGS,
)
_SUCCESSOR = re.compile(rf"\b({_ID})\s*是\s*$", _FLAGS)
_PREDECESSOR = re.compile(r"\s*(?:[\u3400-\u9fff]{0,8}(?:传感器|芯片|模组))?的(?:升级版|替代品)")
_NEGATIVE = re.compile(
    r"没有|[不未][再使安装用采配搭含是支具]|并非|替[换代]|改[为用]|旧[款版]|升级|前代|上一代|"
    r"移除|拆除|取消|仅供|可选|选配|外接|可搭配|预留|[\[<]|~~|"
    r"\b(?:not|optional|without|removed|formerly|replaced|external|unsupported|previous)\b",
    _FLAGS,
)
# Stop before another part, listed alternative or object of the component.
_BREAK = re.compile(
    r"[,、]|和|与|及|搭配|连接|接入|支持|另配|\b(?:and|or|with|but)\b|"
    r"(?<![\w-])[a-z][a-z-]*\d[\w-]*",
    _FLAGS,
)
_FUNCTION = re.compile(
    r"传感器|控制器|收发器|编解码|驱动|计时|放大|管理|转换|处理器|隔离|监控|测量|采集|拓展|"
    r"主控|控制芯片|充电芯片|地磁计|负责|功放|用于|用作|接收|发射|"
    r"\b(?:rtc|sensor|driver|controller|amplifier|converter|used for)\b",
    _FLAGS,
)
_MEASURE = re.compile(r"检测|测什么|传感器|\b(?:measure|sensor)\b", _FLAGS)
_SENSOR = re.compile(
    r"(?:温|湿|压|浓度|流|距离|光|角|速度|姿态|磁|氧|心率|气体).{0,8}传感器|"
    r"(?:检测|监测|测量|采集).{2}|\bmeasures? \w{2}",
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
    part: str = ""
    measurement: bool = False
    power_source: tuple[str, str] | None = None


def request(q):
    """Keep unrecognized qualifiers and edition suffixes in the question."""
    q = identity.normalized(q).strip(" \t\n?。！!")
    if not q:
        return None
    if len(q) <= 256:
        for pattern in _SOURCE_REQUEST:
            if (m := pattern.fullmatch(q)) and any(
                name.fullmatch(m["medium"]) for name, _ in _SOURCE_TERMS
            ):
                # A check on an already selected product search is not a
                # product overview. Keep the whole query for guide routing.
                return Request(q, False, power_source=(m["owner"].strip(), m["medium"]))
        for pattern in _ROLE:
            if (
                (m := pattern.fullmatch(q))
                and not technical.interface_word(m["part"])
                and not re.fullmatch(r"(?:gpio|pin|io|uart)\d+", m["part"], _FLAGS)
            ):
                return Request(
                    m["owner"].strip(), False, part=m["part"], measurement=bool(_MEASURE.search(q))
                )
        if m := _PURPOSE.fullmatch(q):
            return Request(m[1] or m[2], False)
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


def _page_codes(db, page):
    codes = {c.upper() for c in catalog._skus(page) if _SKU.fullmatch(c)}
    data = db.execute(
        "SELECT substr(text,1,2048) FROM extracted WHERE asset_id=? AND parser=?",
        (page["asset_id"], PARSER_VERSION),
    ).fetchone()
    mark = _printed_header(page, data[0]) if data else None
    if mark:
        codes.update(c.upper() for c in mark[0])
    return codes, bool(mark)


def sku_conflict(db, candidates, body):
    """在普通片段检索前核对共享页的型号，避免把未登记的同页型号当作正文关键词。"""
    if not (sku := body.filters.get("sku")):
        return False
    other = set(editions.codes(identity.normalized(body.q))).difference(
        editions.codes(identity.normalized(sku))
    )
    # 芯片编号也可能符合 SKU 词形，必须由授权范围内的目录或页头确认。
    return bool(other) and any(
        not other.isdisjoint(_page_codes(db, page)[0])
        for page in candidates.values()
        if page["collection"] == "products-docs"
    )


def sku_mismatch(body):
    return {
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
        "resolved_filters": body.filters,
        "clarification": "问题中的型号与指定的 SKU 不一致，请核对后再查。",
    }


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
                cache[sid] = _page_codes(db, page)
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


def _shared_page(db, page):
    if len(catalog._skus(page)) > 1:
        return True
    data = db.execute(
        "SELECT substr(text,1,2048) FROM extracted WHERE asset_id=? AND parser=?",
        (page["asset_id"], PARSER_VERSION),
    ).fetchone()
    mark = _printed_header(page, data[0]) if data else None
    return bool(mark and len(mark[0]) > 1)


def _part_evidence(text, target):
    """Keep a literal component and an explanation together in the source description."""
    literal = re.compile(r"(?<![\w./+-])" + re.escape(target.part) + r"(?![\w/+-]|\.\w)", _FLAGS)
    need = _SENSOR if target.measurement else _FUNCTION
    supported = False
    for sentence in re.split(r"[。!?;\n]|\.\s", identity.normalized(text)):
        for label in literal.finditer(sentence):
            before = sentence[: label.start()]
            after = sentence[label.end() :]
            newer = _REPLACED.match(after) or _REPLACED_CN.match(after)
            if not newer and _REPLACES.search(before):
                newer = _WITH.match(after)
            if not newer and _PREDECESSOR.match(after):
                newer = _SUCCESSOR.search(before)
            if newer and newer[1].casefold() != target.part.casefold():
                if _HYPOTHETICAL.search(before[-48:]):
                    continue
                return "replaced"
            if _NEGATIVE.search(sentence):
                continue
            left = _BREAK.split(before)[-1][-20:].strip()
            right = _BREAK.split(after, 1)[0][:28].strip()
            if "兼容" in left or "兼容" in right:
                continue
            # An immediate verb can continue the description across a comma.
            if (
                (continuation := re.match(r"\s*(?:芯片)?\s*,\s*(?:提供|用于|负责)([^,]{2,32})", after))
                and not re.search(r"\b[a-z][a-z-]*\d", continuation[1], _FLAGS)
                and need.search(continuation[1])
            ):
                supported = True
                continue
            role = need.search(left)
            if need.search(right) or (
                role and re.fullmatch(r"(?:芯片|器|模组)?(?:采用)?", left[role.end() :].strip())
            ):
                supported = True
    return "supported" if supported else None


def _paragraphs(db, page, headings):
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
        yield knowledge._passage(page, row, 0, {})


def packed_item(db, page, target):
    source = db.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=? AND length(text)<=131072",
        (page["asset_id"], PARSER_VERSION),
    ).fetchone()
    if (
        source
        and (row := packaging.packing_line(source[0], target))
        # A quoted or fenced heading is not an actual package section.
        and db.execute(
            """SELECT 1 FROM chunks WHERE asset_id=? AND heading=?
            AND ? BETWEEN line_start AND line_end AND instr(snippet,?)>0""",
            (page["asset_id"], row["heading"], row["line_start"], row["snippet"]),
        ).fetchone()
    ):
        return knowledge._passage(page, row, 0, {})


def onboard_part(text):
    if target := _PART_BUS.match(text.strip()):
        return target["part"].casefold()


def requested_address_chip(text, unknown):
    """Only a complete, explicitly onboard part may bind an unresolved code."""
    text = text.strip()
    if (
        (target := _PART_BUS.match(text))
        and target["bus"].casefold() in {"i2c", "iic"}
        and _PART_ADDRESS.fullmatch(text[target.end() :])
        and unknown == [target["part"].casefold()]
    ):
        return unknown[0]


def part_bus_terms(text):
    """A chip name alone cannot establish its bus, pinout or address."""
    if target := _PART_BUS.match(text.strip()):
        return [target["bus"].casefold(), *re.findall(r"地址|引脚|速率|频率|寄存器", text)]
    return []


def chip_address_fact(rows, part):
    # One specification cell must name this part, the bus and the address.
    # A second observation, even one with another format, needs review.
    token = re.compile(rf"(?<![\w.+/-]){re.escape(part)}(?![\w.+/-])", _FLAGS)
    options = [row for row in rows if token.search(row["snippet"])]
    if len(options) != 1:
        return
    (row,) = options
    if (
        row["origin"] == "spec"
        and not (row["unit"] or row["condition"])
        and _PART_LABEL.fullmatch(row["attribute"])
        and re.fullmatch(
            rf"{re.escape(part)}(?:\s*,\s*|\s+)i(?:2|i)c\s*(?:通[信讯])?\s*"
            r"(?:@|(?:从机)?地址\s*:?)\s*0x[0-9a-f]{1,2}",
            knowledge.fold(row["value"]),
            _FLAGS,
        )
    ):
        return {**row, "matched_key": "bus_address"}


def _component(db, page, target, filters):
    # Later lines can explicitly retire the component described in the introduction.
    first = None
    for row in _paragraphs(db, page, _DESCRIPTION):
        if status := _part_evidence(row["snippet"], target):
            row["review_required"] = True
            if status == "replaced":
                return {
                    "results": [],
                    "total": 0,
                    "outcome": "insufficient_evidence",
                    "resolved_filters": filters,
                    "identification": [row],
                    "clarification": "描述中存在器件更替，不能据此确认所查器件用于该版本。请核对原文。",
                }
            if first is None:
                first = row
    if first:
        return {"results": [first], "total": 1, "outcome": "found", "resolved_filters": filters}


_RATING = r"(?:dc\s*)?\d+(?:\.\d+)?\s*v(?:\s*@\s*\d+(?:\.\d+)?\s*m?a)?"
_INPUT_OPTION = re.compile(
    rf"(?:{_RATING}\s*)?(usb(?:[ -]type[ -]?c)?|grove|poe|电池)"
    rf"(?:\s*(?:供电(?:接口)?|输入))?(?:\s*{_RATING})?",
    _FLAGS,
)


def _listed_input(question, medium, value):
    """Identify a named input. Never select a rating, wiring step or operating condition."""
    if not re.match(r"^(?:can i power |(?:请问\s*)?(?:能否|可以))", question, _FLAGS):
        return False
    if re.search(
        r"不|未|禁|勿|仅|需|另购|设置|模式|切换|输出|取决于|备用|选配|条件|充电|"
        r"\b(?:not|output|only|without|optional|rtc|requires?|needs?|when|if|unless|mode)\b",
        value,
        _FLAGS,
    ):
        return False
    wanted = medium.casefold()
    if wanted == "battery":
        wanted = "电池"
    if wanted not in {"usb", "grove", "poe", "电池"}:
        return False
    for option in re.split(r"[,、;/]", identity.normalized(value).casefold()):
        item = _INPUT_OPTION.fullmatch(re.sub(r"[():]", " ", option).strip())
        if item and (item[1] == wanted or (wanted == "usb" and item[1].startswith("usb"))):
            return True
    return False


def _source_evidence(db, page, medium, question, filters):
    """Use a sole, current input specification. A mention elsewhere cannot prove support."""
    entries = db.execute(
        """SELECT c.*,e.text,f.condition,f.value FROM facts f JOIN extracted e USING(asset_id)
        JOIN chunks c ON c.asset_id=f.asset_id AND c.line_start=f.line AND c.line_end=f.line
        WHERE f.asset_id=? AND e.parser=? AND f.origin='spec' AND length(e.text)<=131072
        AND f.attribute IN ('供电方式','供电接口','电源供电方式','输入电源','电源输入') LIMIT 2""",
        (page["asset_id"], PARSER_VERSION),
    ).fetchall()
    if len(entries) != 1 or entries[0]["condition"]:
        return
    row = entries[0]
    context = knowledge._passage(page, row, 0, {})
    context["review_required"] = True
    if _listed_input(question, medium, row["value"]):
        return {"results": [context], "total": 1, "outcome": "found", "resolved_filters": filters}
    hint = next((pattern for name, pattern in _SOURCE_TERMS if name.fullmatch(medium)), None)
    if not hint or hint.search(identity.normalized(row["text"])):
        return
    return {
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
        "resolved_filters": filters,
        "identification": [context],
        "clarification": "当前产品页没有确认所问的供电来源。请核对原表，不要从额定电压推断接线方式。",
    }


def _section(db, page, headings):
    return next(_paragraphs(db, page, headings), None)


def lookup(db, pages, target, body):
    if target.power_source:
        owner, medium = target.power_source
        hits = named(list(pages.values()), owner)
        if len(hits) != 1 or _shared_page(db, hits[0]) or named(list(pages.values()), medium):
            return
        return _source_evidence(db, hits[0], medium, target.subject, body.filters)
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
        if (sku := body.filters.get("sku")) and target.subject.upper() not in editions.codes(
            identity.normalized(sku)
        ):
            return sku_mismatch(body)
        marked = {
            a["asset_id"]: (a, codes, n, label)
            for a, codes, n, label in _headers(db, pages, target.subject)
        }
    hits = [m[0] for m in marked.values()] if marked else named(list(pages.values()), target.subject)
    if not hits:
        return
    if target.part:
        if len(hits) != 1 or _shared_page(db, hits[0]) or named(list(pages.values()), target.part):
            return
        return _component(db, hits[0], target, body.filters)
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
