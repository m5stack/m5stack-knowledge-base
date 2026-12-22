"""Product bus protocols. Match an authorized document before looking for a field."""

from __future__ import annotations

import re
from collections import defaultdict

from . import catalog, identity, knowledge, parsers, product_languages, titles
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_BUS = {
    "I2C": re.compile(r"\bi(?:2|i)c\b", _FLAGS),
    "UART": re.compile(r"\buart\b|串口", _FLAGS),
    "AT": re.compile(r"\bat(?=\s*(?:指令|命令|(?:控制)?协议|command|protocol|\+))", _FLAGS),
    "ESP-NOW": re.compile(r"\besp[-_ ]?now\b", _FLAGS),
    "CAN": re.compile(r"\bcan\b(?!\s+(?:i|we|you)\b)", _FLAGS),
    "SPI": re.compile(r"\bspi\b", _FLAGS),
    "RS485": re.compile(r"\brs-?485\b", _FLAGS),
    "I2S": re.compile(r"\bi2s\b", _FLAGS),
    "MODBUS": re.compile(r"\bmodbus\b", _FLAGS),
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
_TRANSFER = re.compile(
    r"\b(?:(?:can|may)\s+(?:i|we|you)\s+)?(?:read|write)(?:\s+(?:from|to))?\s+"
    r"(?=(?:the\s+)?registers?\s+0x[a-f0-9]+\b)",
    _FLAGS,
)
_COMMON = re.compile(
    r"(?:数据|控制|通信|通讯)?协议|文档|文件|原文|正文|请问|的|中|查找|查看|怎么|如何|请|里的?|说明|是多少|是什么|"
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


_INLINE = re.compile(r"(?:通[信讯]协议(?:原文|正文)?|(?:通[信讯])?帧格式)[。?？]?$")


def inline(q):
    """A request for the section itself, including inline tables and examples."""
    return bool(_INLINE.search(q.strip()) and not _OTHER.search(q) and not _buses(q))


def _in_product(db, rows, body):
    q = identity.normalized(body.q).strip(" 。?").casefold()
    for page in rows:
        if page["collection"] != "products-docs":
            continue
        for label in (page.get("sku"), page.get("product")):
            if not label or not q.startswith(name := identity.normalized(label).casefold()):
                continue
            rest = q[len(name) :].strip().removeprefix("的").strip()
            if not _INLINE.fullmatch(rest) and not rest.endswith("帧格式"):
                continue
            result = {
                "outcome": "insufficient_evidence",
                "results": [],
                "total": 0,
                "resolved_filters": body.filters,
            }
            if not _INLINE.fullmatch(rest) and re.match(r"[-+.0-9a-z]", q[len(name) :], _FLAGS):
                continue
            target = (
                re.sub(r"(?:控制)?的?(?:通[讯信])?帧格式$", "", rest).strip()
                if rest.endswith("帧格式")
                else ""
            )
            level = 0
            matches = []
            frame = rest.endswith("帧格式")
            original = db.execute(
                "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
                (page["asset_id"], parsers.PARSER_VERSION),
            ).fetchone()
            if not original:
                return result
            lines = original[0].splitlines()
            command_table = False
            # Stay inside an actual Markdown section. A sibling table with
            # the same channel name cannot define a protocol command.
            for row in db.execute(
                """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
                WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start,c.id""",
                (page["asset_id"], parsers.PARSER_VERSION),
            ):
                text = row["snippet"].strip()
                if title := re.match(r"^(#{1,6})\s+", text):
                    depth = len(title[1])
                    if row["heading"] in ("通讯协议", "通信协议"):
                        level = depth
                    elif depth <= level:
                        level = 0
                    command_table = False
                    # A heading and the first paragraph can share a chunk.
                    text = text.partition("\n")[2].strip()
                    if not text or row["line_start"] == row["line_end"]:
                        continue
                    row = dict(row, line_start=row["line_start"] + 1, snippet=text)
                number = row["line_start"]
                first_line = lines[number - 1].lstrip(" -*\t")
                if not level or first_line.startswith(("<", "![", "[")):
                    continue
                table = text.startswith("|")
                if not table:
                    command_table = False
                elif number < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}:?\s*\|", lines[number]):
                    command_table = bool(
                        re.search("指令|命令|协议对象|帧格式|command|frame", text, _FLAGS)
                    )
                    continue
                if frame:
                    if table and not command_table:
                        continue
                    if not (table and _HEX.search(text) or re.search("帧头|帧尾|数据帧|帧格式", text)):
                        continue
                if target:
                    first = text.strip("|").split("|", 1)[0].strip()
                    if not table or not first:
                        continue
                    command = identity.normalized(first).casefold()
                    if not target.endswith(command) or not _named(target, command):
                        continue
                    qualifier = target.removesuffix(command).strip()
                    heading = identity.normalized(row["heading"]).casefold()
                    if qualifier and not _named(heading, qualifier):
                        continue
                matches.append(knowledge._passage(page, row, 0, {}))
                if not target:
                    break
            if matches:
                if len(matches) > 1:
                    result.update(
                        outcome="ambiguous", clarification="多个通信帧使用该名称，请指定协议小节。"
                    )
                else:
                    result.update(outcome="found", total=1, results=matches)
                return result
            if rest.endswith("帧格式"):
                return result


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


_SERIES_PREFIX = re.compile(r"^(?:unit|module(?:\d+\.\d+)?|hat|base) +", _FLAGS)
_SIGNAL = re.compile(
    r"(?<![a-z0-9_.+-])(?:[a-z]{1,3}\d{1,2}|[a-z][a-z0-9]*_[a-z0-9_]+|0x[a-f0-9]{1,8})(?![a-z0-9_.+-])",
    _FLAGS,
)
_DEFAULT = re.compile(r"默认(?:取值|值)|\bdefault(?: value)?\b", _FLAGS)
_ACCESS = re.compile(r"(?:读写)?权限|\b(?:access|permissions?)\b", _FLAGS)
_CHANNEL = re.compile(r"([a-z]+[0-9]+)\s*(?:寄存器地址|地址|address)", _FLAGS)
_FIELDS = {
    "default": {"默认值", "默认取值", "默认", "default", "default value"},
    "access": {"权限", "读写权限", "access", "permissions"},
    "address": {"地址", "寄存器地址", "地址/地址范围", "地址/偏移", "address", "register address"},
}
_KEYS = {"功能", "名称", "字段", "参数", "通道", "name", "function", "field", "parameter", "channel"}


def _spelling(rows, q):
    """A shorthand needs both the complete bound product and the same protocol title."""
    phrases = identity._phrases(q)
    labels = defaultdict(set)
    for asset in rows:
        title = _component(asset)
        for product in [
            asset.get("product"),
            *(s["product"] for s in asset.get("protocol_sources", ())),
        ]:
            if not product or fold(product) != title:
                continue
            model = _SERIES_PREFIX.sub("", product)
            # A revision by itself does not turn a generic series word into a model.
            stem = re.split(r" +v\d", fold(model), maxsplit=1)[0]
            if len(re.findall("[a-z]", stem)) < 3 or not re.search(r"[a-z]\d|\d[a-z]", stem):
                continue
            for name in dict.fromkeys((product, model)):
                shape = identity._shape(name)
                if not shape:
                    continue
                for word, label in phrases.get(shape[0], ()):
                    # Accept spaces only at the word seams in the published spelling.
                    if (
                        label.replace(" ", "") == fold(name).replace(" ", "")
                        and identity._seams(label, identity._CUT) <= shape[1]
                    ):
                        labels[word].add(product)
    spans = catalog._word_spans(q, labels)
    if len(spans) != 1:
        return q, ()
    start, end, label = spans[0]
    if _COMMON.sub("", catalog._BRAND.sub("", q[:start])).strip(" ,:"):
        return q, ()
    choices = sorted(labels[label])
    if len(choices) != 1:
        return q, choices
    return q[:start] + fold(choices[0]) + q[end:], ()


def _field_rest(text):
    # A shortened model must never turn a stray version or another qualifier
    # into an FTS term, e.g. finding "2.0" in an unrelated row.
    rest = _HEX.sub(" ", text)
    for pattern in (_ADDRESS, _REGISTER, _BAUD):
        rest = pattern.sub(" ", rest)
    rest = re.sub(
        r"默认|从机|范围|\b(?:default|device|slave|range)\b|(?:7|8) *(?:位|bits?)",
        " ",
        rest,
        flags=_FLAGS,
    )
    return rest.strip(".,?: 。")


def _field_terms(text, asset):
    """Unconsumed model names, setting values and IDs must occur in the evidence."""
    part = _component(asset)
    if _named(text, part):
        text = text.replace(part, " ")
    if _BAUD.search(text):
        text = re.sub(r"\b(?:value|serial|port|speed|bps)\b", " ", text, flags=_FLAGS)
    if _REGISTER.search(text) and not _HEX.search(text):
        text = re.sub(r"\b(?:data|address) width\b", " ", text, flags=_FLAGS)
    text = _field_rest(_TRANSFER.sub("", text))
    return re.findall(r"[a-z0-9]+(?:[._+-][a-z0-9]+)*", text, _FLAGS)


def possible_column(q):
    """Require a register-shaped locator in addition to a requested property."""
    return bool(
        (_DEFAULT.search(q) or _ACCESS.search(q) or _ADDRESS.search(q))
        and _SIGNAL.search(q)
        and not _OTHER.search(q)
        and not re.search(r"邮件|邮箱|账号|用户|网络|仓库|网址|\b(?:ip|mac|url|email)\b", q, _FLAGS)
    )


def implied(rows, q):
    """Do not divert unrelated product questions or products without a protocol grant."""
    q = fold(q)
    names, _, rest = catalog.shared_target(rows, q)
    if not names:
        q, alternatives = _spelling(rows, q)
        if alternatives:
            return True
        names, _, rest = catalog.shared_target(rows, q)
    return bool(names and possible_column(rest))


def _request(text):
    if _BAUD.search(text) or re.search(r"位数|宽度|\bwidth\b", text, _FLAGS):
        return None
    # "Default I2C address" asks for the device address, not a table default.
    if _ADDRESS.search(text) and not (_SIGNAL.search(text) or _REGISTER.search(text)):
        return None
    if _DEFAULT.search(text):
        field, pattern = "default", _DEFAULT
    elif _ACCESS.search(text):
        field, pattern = "access", _ACCESS
    elif _ADDRESS.search(text):
        field, pattern = "address", _ADDRESS
    else:
        return None
    key = _REGISTER.sub(" ", pattern.sub(" ", text))
    return field, key.strip(" .:,?。")


def _labels(name, channel):
    yield name
    if channel:
        # An explicit wire is mandatory when supplied. If omitted, count
        # *all* matching rows before inspecting whether a default is defined.
        bare = re.sub(r"^[a-z][a-z0-9]*_[a-z0-9_]+ +", "", name)
        yield bare
        for label in (name, bare):
            if len(label) >= 4 and label.endswith("配置"):
                yield label[:-2]


def paired_registers(headers, cells):
    """Only repeated address/name groups have an unambiguous horizontal pairing."""
    return (
        4 <= len(headers) == len(cells) <= 12
        and len(headers) % 2 == 0
        and headers[:2] * (len(headers) // 2) == headers
        and headers[0] in {"地址", "address"}
        and headers[1] in {"字段", "名称", "field", "name"}
        and all(_HEX.fullmatch(v) for v in cells[::2])
        and all(cells[1::2])
    )


def _options(headers, cells, field, key):
    channels = [(m[1], i) for i, h in enumerate(headers) if (m := _CHANNEL.fullmatch(h))]
    key_names = [i for i, h in enumerate(headers) if h in _KEYS]
    target = [i for i, h in enumerate(headers) if h in _FIELDS[field]]
    addresses = [i for i, h in enumerate(headers) if h in _FIELDS["address"]]
    if not target and not (channels and field == "address"):
        return
    ids = _HEX.findall(key)
    spans = catalog._word_spans(key, {name for name, _ in channels})
    if len(spans) > 1 or len(ids) > 1:
        return
    if len(addresses) > 1 and not channels:
        # Never take the Cartesian product of repeated address columns.
        if field == "address" and paired_registers(headers, cells):
            label = " ".join(_HEX.sub(" ", key).split())
            for i in addresses:
                if ids and fold(cells[i]) != ids[0]:
                    continue
                if label == fold(cells[i + 1]):
                    yield i, i + 1
        return
    token = None
    if spans:
        start, end, token = spans[0]
        key = key[:start] + " " + key[end:]
    label = " ".join(_HEX.sub(" ", key).split())
    if label:
        key_names = [i for i in key_names if label in _labels(fold(cells[i]), bool(channels))]
        if len(key_names) != 1:
            return
    elif not ids and not spans:
        return
    if channels:
        addresses = [i for name, i in channels if token is None or name == token]
    elif not addresses and (ids or not key_names):
        return
    for idx in addresses or key_names:
        if ids and fold(cells[idx]) != ids[0]:
            continue
        if field == "address" and channels:
            target = [idx]
        for column in target:
            yield column, idx if channels or ids else key_names[0]


def table_rows(db, asset):
    """Walk the bindings first, then use the (asset_id, line_start) indexes."""
    rows = db.execute(
        """
       SELECT t.line,t.header_line,c.snippet,h.snippet,c.heading
       FROM table_headers t CROSS JOIN chunks c CROSS JOIN chunks h
       WHERE t.asset_id=? AND c.asset_id=t.asset_id AND c.line_start=t.line AND c.line_end=t.line
       AND h.asset_id=t.asset_id AND h.line_start=t.header_line AND h.line_end=t.header_line
       AND h.heading=c.heading AND t.line>=t.header_line+2
       AND NOT EXISTS (SELECT 1 FROM chunks x WHERE x.asset_id=t.asset_id
                       AND x.line_start IN (t.line,t.header_line) AND x.id NOT IN (c.id,h.id))
       ORDER BY t.line
    """,
        (asset["asset_id"],),
    )
    blocked = None
    for row in rows:
        # A second divider without a blank line is indexed as a data row.
        # Nothing after it can borrow the first table's column labels.
        if row[1] == blocked:
            continue
        if (cells := parsers.reference_cells(row[2])) and all(
            parsers._DIVIDER.fullmatch(c) for c in cells
        ):
            blocked = row[1]
            continue
        yield row


def _column(db, asset, result, field, key, *, lines=None):
    """Read complete, parser-bound header/row pairs from this revision only."""
    hit = None
    for n, h, text, header, _ in table_rows(db, asset):
        if lines is not None and n not in lines:
            continue
        if len(header) > 140 or len(text) > parsers.MAX_SNIPPET:
            continue
        names = parsers._cells(header)
        cells = parsers._cells(text)
        if len(names) != len(cells):
            continue
        for target, selector in _options(list(map(fold, names)), cells, field, key):
            if hit is not None:
                return {
                    **result,
                    "outcome": "ambiguous",
                    "clarification": "有多个匹配项，请指定完整的寄存器名称、引脚、通道或地址。",
                }
            hit = n, h, header, names, cells, target, selector
    if not hit:
        return result
    n, h, header, names, cells, target, selector = hit
    if (
        not titles.public_text(header)
        or not cells[selector].strip("-–— /\\")
        or not cells[target].strip("-–— /\\")
        or fold(cells[target]) in {"n/a", "无", "未定义", "运行时", "固件固有", "runtime", "varies"}
    ):
        return result
    hits, _ = knowledge._passages(
        db,
        {asset["asset_id"]: asset},
        key,
        1,
        support=lambda row, _: row["line_start"] == row["line_end"] == n,
    )
    if hits:
        row = hits[0]
        row["citation"].update(column=target + 1, header_line=h)
        row["table_header"] = header
        row["table_cell"] = {
            "header": names[target],
            "value": cells[target],
            "selector": {"column": selector + 1, "header": names[selector], "value": cells[selector]},
        }
        result.update(outcome="found", results=hits, total=1)
    return result


def search(db, rows, body):
    if inline(body.q):
        if result := _in_product(db, rows, body):
            return result
        rows = [row for row in rows if row["collection"] == "product-protocols"]
    filters = body.filters
    q = fold(body.q)
    names, _, rest = catalog.shared_target(rows, q)
    abbreviated = False
    alternatives = ()
    if not names:
        original = q
        q, alternatives = _spelling(rows, q)
        abbreviated = q != original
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
    if alternatives:
        return {
            **result,
            "outcome": "ambiguous",
            "clarification": "多个型号匹配该简称，请提供产品全称或 SKU。",
        }
    if len(names) > 1 or names and not selected:
        return result
    if names:
        selected["product"] = names[0]
    if any(
        catalog._spelling(selected[k]) != catalog._spelling(filters[k])
        for k in selected.keys() & filters.keys()
    ):
        return {**result, "resolved_filters": filters}
    # Never let a protocol for another device or a different bus stand in
    # for the named product. Shared bindings must match the same product/SKU.
    if not names and not filters.keys() & {"product", "sku", "path", "asset_id"}:
        return result
    candidates = catalog.filter_assets(rows, {**selected, **filters}, True)
    buses = _buses(rest)
    if len(buses) > 1:
        return result
    if buses:
        candidates = [
            a for a in candidates if buses <= _buses(fold(a.get("title", "") + " " + a["filename"]))
        ]
    text = rest
    for name in buses:
        text = _BUS[name].sub(" ", text)
    text = _COMMON.sub(" ", text)
    ids = _HEX.findall(text)
    narrowed = _HEX.sub(" ", text)
    narrowed = re.sub(r"\b\d+[ -]?bits?\b", " ", narrowed, flags=_FLAGS)
    if knowledge.UNRESOLVED_TARGET.search(rest) or re.search(
        r"[\u4e00-\u9fff]版(?!本号)|\b(?:old|new|legacy|latest)\s+(?:versions?|revisions?|firmware)\b",
        rest,
        _FLAGS,
    ):
        return result
    column = _request(text)
    if column:
        # A host may have several chips on one bus. Consume a proven chip
        # label before interpreting register-like identifiers as table keys.
        titled = [a for a in candidates if _named(rest, _component(a))]
        if len(titled) == 1:
            candidates = titled
            column = _request(text.replace(_component(titled[0]), " "))
    # The table branch consumes every remaining key, including the channel
    # identifier. No such identifier is allowed to trigger ordinary FTS.
    unbound = () if column else knowledge.unbound_codes(narrowed, named=True)
    for code in unbound:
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
    # A linked AT or UART file may not have a register map at all.
    # Only narrow on the printed column, never on a populated value.
    if len(candidates) > 1 and column and column[0] == "address" and _SIGNAL.search(column[1]):

        def has_address(asset):
            return any(
                any(
                    fold(label) in _FIELDS["address"] or _CHANNEL.fullmatch(fold(label))
                    for label in parsers.reference_cells(header)
                )
                for _, _, _, header, _ in table_rows(db, asset)
            )

        maps = [a for a in candidates if has_address(a)]
        if len(maps) == 1:
            candidates = maps
    if len(candidates) > 1:
        titles = "、".join(sorted({a.get("title", "") for a in candidates})[:4])
        return {
            **result,
            "outcome": "ambiguous",
            "clarification": f"有多份控制协议，请指定总线、硬件型号或文件路径。候选包括{titles}。",
        }
    if column:
        return _column(db, candidates[0], result, *column)
    spec = _field(rest, buses)
    if abbreviated and text.strip(".,?: 。") and (not (spec or ids) or _field_rest(text)):
        return result
    required = ()
    if spec or ids or _REGISTER.search(text) or body.include_history:
        required = _field_terms(text, candidates[0])
    words = set()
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

    preferred = re.compile(r"默认|(?i:\bdefault\b)") if spec else None
    if not (spec or ids) and (label := text.strip(" .:,?。")):
        # An explicitly requested section takes priority over rows sharing
        # fragments of its heading, while keeping register IDs on their own path.
        preferred = re.compile(r"^#{1,6}\s+(?:[0-9.]+\s+)?" + re.escape(label) + r"\s*$", _FLAGS)

    def supports(row, _):
        snippet = fold(row["snippet"])
        return (
            check(snippet)
            and set(ids).issubset(_HEX.findall(snippet))
            and all(_named(snippet, term) for term in required)
        )

    hits, total = knowledge._passages(
        db,
        {a["asset_id"]: a for a in candidates},
        text,
        body.limit,
        support=supports,
        preferred_literal=preferred,
    )
    if not (spec or ids or words) and (not hits or hits[0]["snippet"].strip().startswith("#")):
        # Older protocol documents describe the interface under a numbered
        # heading. Prefer their first real interface row over a bare title.
        row = db.execute(
            """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
            WHERE c.asset_id=? AND e.parser=? AND
             (c.heading LIKE '%基本信息' OR c.heading LIKE '%硬件接口' OR c.heading LIKE '%串口设置')
            ORDER BY c.line_start,c.id""",
            (candidates[0]["asset_id"], parsers.PARSER_VERSION),
        )
        for section in row:
            if not re.fullmatch(r"(?:\d+[.、]?\s*)?(?:基本信息|硬件接口|串口设置)", section["heading"]):
                continue
            text = section["snippet"].strip()
            if text.startswith(("#", "<", "![", "---")) or re.match(
                r"^\|\s*(?:项目|参数|设备|名称|类型)\s*\|", text
            ):
                continue
            if hits:
                # Keep an existing citation anchored to the requested heading.
                # Extend it only through a nearby row of that same section.
                first = hits[0]
                start = first["citation"]["line_start"]
                end = section["line_end"]
                if first["heading"] == section["heading"] and 0 < end - start <= 8:
                    source = db.execute(
                        "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
                        (candidates[0]["asset_id"], parsers.PARSER_VERSION),
                    ).fetchone()
                    lines = source[0].splitlines()[start - 1 : end]
                    if not any(
                        line.lstrip().startswith(("#", "<", "![", "~~~", "```")) for line in lines[1:]
                    ):
                        snippet = "\n".join(parsers._plain(line) for line in lines)
                        if len(snippet) <= 800:
                            first["snippet"] = snippet
                            first["citation"]["line_end"] = end
            else:
                hits, total = [knowledge._passage(candidates[0], section, 0, {})], 1
            break
    if hits:
        result.update(results=hits, outcome="found", total=total)
        product_languages.protocol_command(db, result, supports)
    return result
