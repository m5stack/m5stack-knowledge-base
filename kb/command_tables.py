"""Find printed command names within an already visible product protocol."""

from __future__ import annotations

import re

from . import catalog, knowledge, parsers, product_languages, protocols, titles
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_IDENTIFIER = re.compile(
    r"(?<![\w+])(?:at\+[a-z0-9_]+|[a-z][a-z0-9]{1,23}_[a-z0-9][a-z0-9_]*)\b", _FLAGS
)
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
    r"(?:命令|指令)(?:列表|清单|一览|有哪些|总数|数量|有(?:多少|几)条)|(?:多少|几)条(?:命令|指令)|"
    r"\b(?:uiflow|micropython|arduino|sdk|example|sample|firmware(?!\s+version)|datasheet|guides?)\b",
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
_OPCODES = {"指令字节串", "命令码", "命令", "指令", "数据 1", "cmd", "command", "コマンド"}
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


def _explanation(phrases, pairs):
    """Match an explicit request/reply pair or both sides of a terminator rule."""
    subjects = {m["subject"] for p in phrases if (m := _CODES.fullmatch(p))}
    if subjects:

        def pair(row, _):
            text = fold(row["snippet"]).strip()
            # A heading-shaped line in a fenced example has no such heading.
            heading = _PAIR.fullmatch(text)
            if (
                heading
                and text.lstrip("#").strip() == fold(row["heading"])
                and _normalize(heading[1]) in subjects
            ):
                pairs.add(tuple(protocols._HEX.findall(text)))
                return True
            return False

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


_DECLARED = re.compile(
    r'(寄存器|指令|命令|\bregisters?\b|\bcommands?\b)(?=\s+[\w“"]|[a-z]|设置|查询|读取|上传|下载|[?。]?$)',
    re.IGNORECASE,
)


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


_INTRO = re.compile(
    r"^(?:\s*(?:请问|帮我|查找|查一下|的|听到|what is\b|show\b|look up\b|the\b))+", _FLAGS
)
_PROTOCOL = re.compile(r"(?:控制|通讯|通信)?协议|\bprotocols?\b", _FLAGS)


def _contexts(rest, buses):
    """Only a leading transport can be removed, never one inside a label."""
    text = _INTRO.sub("", rest).strip()
    for bus in sorted(buses):
        if match := protocols._BUS[bus].match(text):
            tail = text[match.end() :].lstrip()
            if not tail.startswith("+"):  # Do not split AT+COMMAND.
                yield bus, _INTRO.sub("", _PROTOCOL.sub(" ", tail)).strip()
    yield None, _INTRO.sub("", _PROTOCOL.sub(" ", text)).strip()


def _phrases(rest, buses):
    """A bus can be the host transport or a literal part of the requested command."""
    variants = {text for _, text in _contexts(rest, buses)}
    variants.add(rest.strip())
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
        if subject != t:
            # A second model, command or condition is not question punctuation.
            tail = t[len(subject) :].lstrip(" ,、")
            for bus in buses:
                tail = protocols._BUS[bus].sub(" ", tail)
            if not re.search(r"[a-z0-9_]|别的|其他|另一|旧版|新版", tail, _FLAGS):
                phrases.add(_normalize(subject))
    return phrases - {""}


def _qualifiers(rest):
    """Keep the requested time unit and AT operation on the selected row."""
    if unit := re.search(r"(?:多少|几)([毫微纳]?秒|分钟|小时)", rest):
        yield re.compile(r"(?<![毫微纳])" + unit[1])
    if not re.search(r"\bat\+", rest, _FLAGS):
        return
    if m := re.search(r"(?:可以|能否|能)(设置?|查询|读取?)([\u3400-\u9fff]*?)吗?[?。]?$", rest):
        yield re.compile({"设": "设置", "读": "读取"}.get(m[1], m[1]))
        if m[2] and not m[2].startswith(("多少", "几", "什么", "哪些", "当前参数")):
            yield re.compile(m[2])


def _labels(header, snippet):
    if not parsers.reference_shape(header, snippet):
        return
    headers = [fold(s) for s in parsers.reference_cells(header)]
    register = bool(_REGISTER.intersection(headers))
    command = bool(_OPCODES.intersection(headers))
    cells = parsers.reference_cells(snippet)
    if any(
        label in _OPCODES and not value.strip("-–— /")
        for label, value in zip(headers, cells, strict=True)
    ):
        return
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


_TRAILING_OPCODE = re.compile(r"\s+(0x[a-f0-9]{1,8})\s*[?.。]?$", _FLAGS)


def _rows(db, asset, phrases, foreign, section, declared, *, qualified=None):
    for line, _, text, header, heading in protocols.table_rows(db, asset):
        if section and re.sub(r"^[\d.]+\s+", "", fold(heading)) != section:
            continue
        headers = list(map(fold, parsers.reference_cells(header)))
        if declared is not None and bool(_REGISTER.intersection(headers)) != declared:
            continue
        cells = parsers.reference_cells(text)
        paired = protocols.paired_registers(headers, cells)
        labels = map(fold, cells[1::2]) if paired else _labels(header, text)
        accepted = phrases
        if qualified and not paired and not _REGISTER.intersection(headers):
            # The entire printed opcode must match. A parameter, substring of
            # a packet or value in a neighbouring register is not a command.
            code, names = qualified
            columns = [i for i, h in enumerate(headers) if h in _OPCODES and h != "数据 1"]
            if len(columns) == 1 and len(cells) == len(headers) and fold(cells[columns[0]]) == code:
                accepted = phrases | names
        for name in labels:
            if name not in accepted or not foreign <= protocols._buses(name):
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
    buses = protocols._buses(rest)
    for transport, context in _contexts(rest, buses):
        if m := _SECTION.match(context):
            section = m["name"].strip()
            rest = context[m.end() :]
            break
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
    action = protocols._TRANSFER.sub("", rest)
    strict = bool(
        _IDENTIFIER.search(rest)
        or _MARKER.search(rest)
        or any(_CODES.fullmatch(p) for p in phrases)
        or _WRITE.search(action)
        or (
            declared is True
            and not (
                protocols._HEX.search(rest) or protocols._field(rest, buses) or protocols._request(rest)
            )
        )
        or section
        or (protocols.explicit(q) and _ACTION.search(action))
    )
    empty = {
        "resolved_filters": {**selected, **body.filters},
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
    }
    # A column lookup verifies the whole key. General protocol search, on
    # the other hand, may rank by a single shared word or an address alone.
    if not section and protocols.possible_column(rest) and protocols._request(rest):
        strict = False
    if not phrases or not candidates:
        return empty if strict else None
    with store.connect(index=True) as db:
        pairs = set()
        if not section and (explain := _explanation(phrases, pairs)):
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
            if len(pairs) > 1:
                return {
                    **empty,
                    "outcome": "ambiguous",
                    "clarification": "多条请求和回复使用同名功能，请指定协议小节。",
                }
            for hit in hits:
                product_languages._table_context(db, hit)
            return {**empty, "outcome": "found", "total": total, "results": hits}
        matches = {}
        trailing = _TRAILING_OPCODE.search(rest)
        for asset in candidates:
            host = protocols._buses(fold(asset.get("title", "") + " " + asset["filename"]))
            # The transport before a section is mandatory even if its name
            # also occurs inside the command (e.g. "Set I2C Address").
            if section and transport and transport not in host:
                continue
            foreign = buses - host
            labels = _phrases(rest, buses & host) if foreign else phrases
            qualified = None
            if trailing:
                head = rest[: trailing.start()]
                qualified = (trailing[1], _phrases(head, buses & host))
            matches[asset["asset_id"]] = dict(
                _rows(db, asset, labels, foreign, section, declared, qualified=qualified)
            )
        found = {a["asset_id"]: a for a in candidates if matches.get(a["asset_id"])}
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
            return protocols._column(db, found[sid], empty, "address", paired[0], lines=matches[sid])

        qualifiers = tuple(_qualifiers(rest))

        def supports(row, _):
            return row["line_start"] in matches[sid] and all(
                pattern.search(row["snippet"]) for pattern in qualifiers
            )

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
        product_languages.protocol_command(db, result, supports, aliases=True)
        return result
