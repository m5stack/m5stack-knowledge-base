"""Find printed command names within an already visible product protocol."""

from __future__ import annotations

import re

from . import catalog, knowledge, parsers, product_languages, protocols, titles
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_IDENTIFIER = re.compile(r"(?<![\w+])(?:at\+[a-z0-9_]+|[a-z]{2,12}_[a-z][a-z0-9_]+)\b", _FLAGS)
_WRITE = re.compile(r"\b(?:set|print|write)\s+[a-z]", _FLAGS)
_ACTION = re.compile(
    r"\b(?:set|get|read|write|print|start|stop|enable|disable|reset|clear)\s+[a-z]|"
    r"读取|获取|设置|写入|查询|开启|关闭|清空|播放|暂停|停止|切换|复位|校准|使能|禁用|识别",
    _FLAGS,
)
_MARKER = re.compile(
    r"(?:控制|通信)?(?:指令|命令)(?!词)(?:名称|代码|格式|字节串|码)?|\bcommands?\b", _FLAGS
)
_SKIP = re.compile(
    r"产品页|英文|日文|示例|手册|教程|固件(?!版本)|脚本|附件|源码|引脚|接线|链接|\.pdf\b|"
    r"\b(?:uiflow|micropython|arduino|sdk|example|sample|firmware(?!\s+version)|datasheet)\b",
    _FLAGS,
)
_TERM = re.compile(r"\b[a-z]{2,}\s+[a-z]{2,}\b|高字节|低字节|请求码|应答码|回复码|返回码", _FLAGS)
_SECTION = re.compile(
    r"^\s*的?\s*(?P<name>[a-z][a-z0-9 -]{0,32}?)\s*(?:表格?|组|章节?|小节)(?:中|里)?\s*[,、]?\s*",
    _FLAGS,
)
_QUESTION = re.compile(
    r"\s*[,、]?\s*(?:要(?:怎么|如何|写)|需要|可以|能(?:写|读|设|否)|是(?:什么|只|多少)|"
    r"为什么|如何|怎么|在哪|占(?:用|几|多)|会从|返回(?:什么|格式)|有什么区别)"
)
# Only match complete field names in command and register tables. A field
# repeated in a free-form parameter or example does not select a table.
_COLUMNS = {"指令名称", "指令名", "指令", "命令", "command", "function", "機能"}
_OPCODES = {"指令字节串", "命令码", "命令", "指令", "数据 1", "cmd", "command"}
_REGISTER = {"地址", "地址范围", "地址/地址范围", "寄存器地址", "address"}
_SUFFIX = re.compile(r"(?:\s*:\s*[a-z].*|\s+[xyn](?:\s*mm)?)$", _FLAGS)


_CODES = re.compile(
    r"(?P<subject>[\w -]{2,36}?)(?:的)?请求(?:码|代码)(?:和|与|及|、)"
    r"(?:回复|应答|响应|返回)(?:码|代码)(?:分别|各)?(?:是什么|是多少|为多少)?[?。]?"
)
_PAIR = re.compile(
    r"#{1,6}\s+(?:[\d.]+\s+)?(.+?)\s*\(0x[\da-f]+\)\s*(?:与|和|及|、)\s*"
    r"(?:回复|应答|响应|返回)\s*\(0x[\da-f]+\)",
    _FLAGS,
)
_ENDING = re.compile(
    r"(?:报文|指令|命令)?(?:末尾|最后一位)(?:有|带|加|包含)?(?:分号|;)"
    r"(?:(?:和|与)(?:没有|不带|不加)(?:分号|;)?)?(?:有什么区别|有区别吗|的作用是什么|有何区别)?[?。]?"
)


def _explanation(phrases):
    """Match an explicit request/reply pair or both sides of a terminator rule."""
    subjects = {m["subject"] for p in phrases if (m := _CODES.fullmatch(p))}
    if subjects:

        def pair(row, _):
            heading = _PAIR.fullmatch(fold(row["snippet"]).strip())
            return heading and _normalize(heading[1]) in subjects

        return pair
    if any(_ENDING.fullmatch(p) for p in phrases):

        def ending(row, _):
            # A semicolon in a payload or a sample cannot establish the rule.
            text = fold(row["snippet"])
            return (
                re.search(r"末尾(?:有|带|加)\s*;[^。\n]*?(?<!不)返回", text)
                and re.search(r"末尾(?:没有|不带|不加)\s*;[^。\n]*?不返回", text)
            ) or re.search(r"(?:最后一位|末尾)为\s*;[^。\n]*?(?<!不)返回[^。\n]*?否则不返回", text)

        return ending
    return None


_DECLARED = re.compile(r'(寄存器|指令|命令|\bregisters?|\bcommands?)\s+[\w“"]', re.IGNORECASE)


def declared_label(q):
    """A file-like term may be the literal name of a field or command."""
    return _DECLARED.search(q) is not None


def _other(q):
    return bool(protocols._OTHER.search(q) or _SKIP.search(q))


def possible(q):
    """Avoid probing every protocol on plain product and file searches."""
    return bool(
        (
            _IDENTIFIER.search(q)
            or _ACTION.search(q)
            or _MARKER.search(q)
            or _TERM.search(q)
            or protocols._REGISTER.search(q)
        )
        and (not _other(q) or _DECLARED.search(q))
    )


def _normalize(text):
    text = fold(text).strip(" '\"「」“”‘’?\x60。")
    return re.sub(r"(?<![a-z0-9])\s+|\s+(?![a-z0-9])", "", re.sub(r"\s+", " ", text))


def _phrases(rest, buses):
    """A bus can be the host transport or a literal part of the requested command."""
    text = re.sub(r"(?:控制|通讯|通信)?协议|\bprotocols?\b", " ", rest, flags=_FLAGS)
    text = re.sub(
        r"^(?:\s*(?:请问|帮我|查找|查一下|的|听到|what is\b|show\b|look up\b|the\b))+", "", text
    )
    text = text.strip()
    variants = {text, rest.strip()}
    # Only remove a leading transport. Removing a bus from the middle of
    # a label could turn "Set I2C Address" into the unrelated "Set Address".
    for bus in sorted(buses - {"AT"}):
        if match := protocols._BUS[bus].match(text):
            variants.add(text[match.end() :].lstrip().removeprefix("的"))
    # A marker can also be part of a printed label, e.g. "System Command".
    for source in tuple(variants):
        for marker in (_MARKER, protocols._REGISTER):
            if marker.search(source):
                label = marker.sub(" ", source, count=1).strip()
                variants.add(label)
                if label.startswith("的"):
                    variants.add(label[1:])
    phrases = set()
    for t in variants:
        phrases.add(_normalize(t))
        subject = _QUESTION.split(t, maxsplit=1)[0]
        if subject != t and not knowledge.unbound_codes(t[len(subject) :], named=True):
            phrases.add(_normalize(subject))
    return phrases - {""}


def _labels(header, snippet):
    if not parsers.reference_shape(header, snippet):
        return
    headers = [fold(s) for s in parsers.reference_cells(header)]
    register = bool(_REGISTER.intersection(headers))
    command = bool(_OPCODES.intersection(headers))
    cells = parsers.reference_cells(snippet)
    for label, value in zip(headers, cells, strict=True):
        key = label in _COLUMNS or (label in {"功能", "名称"} and command)
        if not key and not (register and label in {"名称", "字段", "说明", "name", "field"}):
            continue
        name = _normalize(value)
        if len(name) < 3 or not re.search(r"[a-z\u3400-\u9fff]", name):
            continue
        yield name
        if key:
            yield _SUFFIX.sub("", name)
            if name.startswith("at+") and (m := _IDENTIFIER.match(name)):
                yield m[0]
                # A named parameter must belong to the very same AT row.
                if headers.count("功能") == 1:
                    action = _normalize(cells[headers.index("功能")])
                    yield m[0] + re.sub(r"^(?:设置|查询|读取)", "", action)
        elif "(" in name and name.endswith(")"):
            yield name.partition("(")[0].strip()


def _rows(db, asset, phrases, foreign, section, declared):
    for line, _, text, header, heading in protocols.table_rows(db, asset):
        if section and re.sub(r"^[\d.]+\s+", "", fold(heading)) != section:
            continue
        headers = list(map(fold, parsers.reference_cells(header)))
        if declared is not None and bool(_REGISTER.intersection(headers)) != declared:
            continue
        cells = parsers.reference_cells(text)
        paired = protocols.paired_registers(headers, cells)
        labels = map(fold, cells[1::2]) if paired else _labels(header, text)
        for name in labels:
            if name not in phrases or not foreign <= protocols._buses(name):
                continue
            if titles.public_text(header):
                yield line, name if paired else None
            break


def lookup(store, assets, body):
    """A command name must be printed on the selected product, bus and revision."""
    q = fold(body.q)
    names, _, rest = catalog.shared_target(assets, q)
    if len(names) > 1 and (_IDENTIFIER.search(rest) or _WRITE.search(rest)) and not _other(q):
        return {
            "resolved_filters": body.filters,
            "results": [],
            "total": 0,
            "outcome": "ambiguous",
            "clarification": "问题中出现多个型号，请分别指定需要查阅的设备和协议。",
        }
    if len(names) != 1 or not possible(rest) or knowledge.UNRESOLVED_TARGET.search(rest):
        return None
    hints = catalog.resolve_query(assets, q)
    selected = {k: hints[k] for k in ("product", "sku", "version", "hardware_version") if k in hints}
    if not selected:
        return None
    section = None
    if m := _SECTION.match(rest):
        section = m["name"].strip()
        rest = rest[m.end() :]
    buses = protocols._buses(rest)
    marker = _DECLARED.search(rest)
    declared = bool(protocols._REGISTER.fullmatch(marker[1])) if marker else None
    if any(
        catalog._spelling(selected[k]) != catalog._spelling(body.filters[k])
        for k in selected.keys() & body.filters.keys()
    ):
        return None
    candidates = catalog.filter_assets(assets, {**selected, **body.filters})
    # A mistyped opcode or an explicit command request must not fall back to
    # a product description just because the description mentions this bus.
    phrases = _phrases(rest, buses)
    strict = bool(
        _IDENTIFIER.search(rest)
        or _MARKER.search(rest)
        or any(_CODES.fullmatch(p) for p in phrases)
        or _WRITE.search(rest)
    )
    empty = {
        "resolved_filters": {**selected, **body.filters},
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
    }
    if protocols.explicit(q) or protocols.possible_column(rest) or _other(q):
        # An explicit protocol question already has an evidence-only route for
        # registers, addressing and other fields outside of command tables.
        strict = False
    if declared is True and _WRITE.search(rest):
        strict = True
    if not phrases or not candidates:
        return empty if strict else None
    with store.connect(index=True) as db:
        if not section and (explain := _explanation(phrases)):
            scope = {
                a["asset_id"]: a
                for a in candidates
                if buses <= protocols._buses(fold(a.get("title", "") + " " + a["filename"]))
            }
            if len(scope) != 1:
                return empty
            hits, total = knowledge._passages(
                db, scope, rest, body.limit, support=explain, prefer_row=lambda r: (r["line_start"],)
            )
            if not hits:
                return empty
            for hit in hits:
                product_languages._table_context(db, hit)
            return {**empty, "outcome": "found", "total": total, "results": hits}
        matches = {}
        for asset in candidates:
            host = protocols._buses(fold(asset.get("title", "") + " " + asset["filename"]))
            foreign = buses - host
            labels = _phrases(rest, buses & host) if foreign else phrases
            matches[asset["asset_id"]] = dict(_rows(db, asset, labels, foreign, section, declared))
        found = {a["asset_id"]: a for a in candidates if matches[a["asset_id"]]}
        if not found:
            return empty if strict else None
        if len(found) > 1:
            return {
                **empty,
                "outcome": "ambiguous",
                "clarification": "多份控制协议含有同名指令，请指定总线或硬件型号。",
            }
        sid = next(iter(found))

        paired = [name for name in matches[sid].values() if name]
        if paired:
            if len(matches[sid]) != 1:
                return {**empty, "outcome": "ambiguous", "clarification": "请指定寄存器名称和地址。"}
            return protocols._column(db, found[sid], empty, "address", paired[0])

        def supports(row, _):
            return row["line_start"] in matches[sid]

        # Prefer the first definition over an abbreviated acknowledgement table.
        hits, total = knowledge._passages(
            db, found, rest, body.limit, support=supports, prefer_row=lambda r: (r["line_start"],)
        )
        if not hits:
            return empty
        for hit in hits:
            product_languages._table_context(db, hit)
            if "table_header" not in hit or "table_skus" in hit:
                return empty
        result = {**empty, "outcome": "found", "total": total, "results": hits}
        product_languages.protocol_command(db, result, supports)
        return result
