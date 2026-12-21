"""Product bus protocols. Match an authorized document before looking for a field."""

from __future__ import annotations

import re

from . import catalog, knowledge
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_BUS = {
    "I2C": re.compile(r"\bi(?:2|i)c\b", _FLAGS),
    "UART": re.compile(r"\buart\b|串口", _FLAGS),
    "AT": re.compile(r"\bat(?=\s*(?:指令|命令|协议|command|protocol|\+))", _FLAGS),
    "ESP-NOW": re.compile(r"\besp[-_ ]?now\b", _FLAGS),
}
_PROTOCOL = re.compile(r"协议|寄存器|通信指令|\b(?:protocols?|registers?|command format)\b", _FLAGS)
_OTHER = re.compile(
    r"教程|服务|文档中心|知识库|示例|开发环境|原理图|数据手册|\.pdf\b|\b(?:mcp|uiflow\s*2|tutorials?|examples?)\b",
    _FLAGS,
)
_ADDRESS = re.compile(r"地址|\b(?:address(?:es)?|addr)\b", _FLAGS)
_REGISTER = re.compile(r"寄存器|\bregisters?\b", _FLAGS)
_HEX = re.compile(r"\b0x[a-f0-9]{1,8}\b", _FLAGS)
_BAUD = re.compile(r"波特率|\bbaud(?:\s*rate)?\b", _FLAGS)
_COMMON = re.compile(
    r"(?:数据|控制|通信|通讯)?协议|文档|文件|请问|的|中|查找|查看|怎么|如何|请|里的?|说明|是多少|是什么|"
    r"\b(?:a|the|what|which|is|are|in|for|of|on|it|its|does|do|using|protocols?|please|me|show|describe)\b",
    _FLAGS,
)


def _buses(text):
    return {name for name, pattern in _BUS.items() if pattern.search(text)}


def explicit(q):
    text = fold(q)
    return bool(
        _PROTOCOL.search(text)
        and (_buses(text) or _REGISTER.search(text) or _BAUD.search(text))
        and not _OTHER.search(text)
    )


def file_terms(q):
    """Strip request words only. Keep the bus, model and exact SKU visible to the matcher."""
    return re.sub(
        r"(?:数据|控制|通信|通讯)?协议|文档|文件|原件|把|给我|发我|下载|"
        r"\b(?:protocols?|markdown|documents?|files?|download|the|for|of|give|me|get)\b",
        " ",
        q,
        flags=_FLAGS,
    )


def _field(rest, buses):
    """Return matching text and a mandatory support predicate for common table fields."""
    if _BAUD.search(rest):
        return "串口 波特率 baud", lambda text: _BAUD.search(text) and re.search(r"\d{3,}", text)
    if _REGISTER.search(rest):
        if re.search(r"(?:地址|数据)(?:位数|长度|宽度)|\b(?:data|address) width\b", rest, _FLAGS):
            kind = "数据" if re.search("数据|data", rest, _FLAGS) else "地址"
            return "寄存器 " + kind + "宽度", lambda t: "寄存器" + kind in t and "宽度" in t
        return None
    if "I2C" in buses and _ADDRESS.search(rest):
        if re.search(r"可配置|范围|可设置|\brange\b", rest, _FLAGS):
            return "地址范围", lambda t: "地址" in t and "范围" in t
        if re.search(r"修改|设置|更改|更换|怎么改|写入|\b(?:change|set|modify|write)\b", rest, _FLAGS):
            return None

        def address(text):
            # A register *holding* an address (often 0xFF) is not the
            # address the bus controller must use to reach the device.
            if not text.startswith("|") and not re.match(
                r"^(?:默认\s*)?(?:7\s*位\s*)?i2c\s*(?:从机)?地址为", text
            ):
                return False
            label = text.strip(" |").partition("|")[0]
            width = re.search(r"(\d+)\s*(?:位|[ -]?bits?\b)", rest, _FLAGS)
            return (
                _ADDRESS.search(label)
                and not re.search("范围|寄存器|宽度", label)
                and (not text.startswith("|") or not _HEX.search(label))
                and _BUS["I2C"].search(label)
                and _HEX.search(text)
                and (
                    not width
                    or re.search(r"(?<!\d)" + width[1] + r"\s*(?:位|[ -]?bits?\b)", label, _FLAGS)
                )
            )

        return "I2C 默认 从机 地址", address
    return None


def _component(asset):
    title = re.sub(r"^m5stack\s+", "", fold(asset.get("title", "")))
    return re.split(r"\b(?:i2c|uart|at|esp-now)\b|协议|控制", title, maxsplit=1, flags=_FLAGS)[
        0
    ].strip()


def _named(text, name):
    return bool(name and re.search(r"(?<![a-z0-9_.-])" + re.escape(name) + r"(?![a-z0-9_.-])", text))


def search(db, rows, body):
    filters = body.filters
    q = fold(body.q)
    names, _, rest = catalog.shared_target(rows, q)
    if len(names) > 1 and not re.search(r"和|与|及|、|对比|[,&]|\b(?:and|vs)\b", q, _FLAGS):
        # A chip can also be a standalone SKU. Only collapse host + chip
        # when one title names it and that very document cites both pages.
        pairs = [
            (a, _component(a))
            for a in rows
            if _named(q, _component(a))
            and _component(a) in {fold(name) for name in names}
            and set(names) <= {p["product"] for p in a.get("protocol_sources", ())}
        ]
        if len(pairs) == 1:
            row, chip = pairs[0]
            rows = [row]
            q = q.replace(chip, " ")
            names, _, rest = catalog.shared_target(rows, q)
    hints = catalog.resolve_query(rows, q)
    selected = {
        k: v for k, v in hints.items() if k in {"product", "sku", "version", "hardware_version"}
    }
    result = {
        "outcome": "insufficient_evidence",
        "results": [],
        "total": 0,
        "resolved_filters": {**selected, **filters},
    }
    if len(names) > 1 or names and not selected:
        return result
    if names:
        selected["product"] = names[0]
    # Never let a protocol for another device or a different bus stand in
    # for the named product. Shared bindings must match the same product/SKU.
    if not names and not filters.keys() & {"product", "sku", "path", "asset_id"}:
        return result
    candidates = catalog.filter_assets(rows, selected, True)
    buses = _buses(rest)
    if len(buses) > 1:
        return result
    if buses:
        candidates = [
            a for a in candidates if buses <= _buses(fold(a.get("title", "") + " " + a["filename"]))
        ]
    text = _COMMON.sub(" ", rest)
    for name in buses:
        text = _BUS[name].sub(" ", text)
    ids = _HEX.findall(text)
    narrowed = _HEX.sub(" ", text)
    narrowed = re.sub(r"\b\d+[ -]?bits?\b", " ", narrowed, flags=_FLAGS)
    if knowledge.UNRESOLVED_TARGET.search(rest):
        return result
    for code in knowledge.unbound_codes(narrowed, named=True):
        token = re.compile(r"(?<![a-z0-9_.-])" + re.escape(code) + r"(?![a-z0-9_.-])")
        candidates = [a for a in candidates if token.search(fold(a.get("title", "")))]
    if not candidates:
        return result
    if len(candidates) > 1:
        # A host can link several chips on the same bus. The component is
        # often identified by its own title, not by the host's catalog SKU.
        first = [a for a in candidates if _named(rest, _component(a))]
        if first:
            candidates = first
    if len(candidates) > 1:
        titles = "、".join(sorted({a.get("title", "") for a in candidates})[:4])
        return {
            **result,
            "outcome": "ambiguous",
            "clarification": f"有多份控制协议，请指定总线、硬件型号或文件路径。候选包括{titles}。",
        }
    spec = _field(rest, buses)
    if spec:
        text, check = spec
    elif ids:
        text, check = " ".join(ids), lambda _: True
    else:
        words = set(knowledge._tokens(text))
        if not words:
            text, check = "基本信息", lambda t: "基本信息" in t
        else:

            def check(text):
                return not words.isdisjoint(knowledge._tokens(text))

    def supports(row, _):
        snippet = fold(row["snippet"])
        return check(snippet) and set(ids).issubset(_HEX.findall(snippet))

    hits, total = knowledge._passages(
        db,
        {a["asset_id"]: a for a in candidates},
        text,
        body.limit,
        support=supports,
        preferred_literal=re.compile(r"默认|(?i:\bdefault\b)") if spec else None,
    )
    if hits:
        result.update(results=hits, outcome="found", total=total)
    return result
