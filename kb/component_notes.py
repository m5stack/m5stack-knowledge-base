"""Local, citation-only lookup of reviewed component tables and provenance notes."""

from __future__ import annotations

import re

from . import knowledge
from .parsers_facts import fold
from .query_syntax import EQUALITY

COLLECTION = "component-notes"
_SYMBOL = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", re.ASCII)
_SYMBOL_PAIR = re.compile(rf"{_SYMBOL.pattern}\s*/\s*(?={_SYMBOL.pattern})", re.ASCII)
_HEX = re.compile(r"\b0x[0-9a-f]{1,8}\b", re.ASCII)
_SOURCE = re.compile(
    r"工作簿|原件|原表|整理|来源|字节序|(?:固件|硬件|表格)版本|\b(?:word|docx|xlsx|provenance)\b",
    re.ASCII,
)
_PROVENANCE = re.compile(r"整理|出处|来源|原表|\b(?:word|docx|xlsx|provenance)\b", re.ASCII)
_MANUAL = re.compile(
    r"原理图|教程|数据手册|示例|代码|下载|服务|文档中心|\b(?:pdf|example|tutorial|datasheet)\b",
    re.ASCII,
)
_SHEET = re.compile(r"工作簿|(?:中|英)文表|原表|\bxlsx\b", re.ASCII)
_REGISTER = re.compile(r"寄存器|手势位|触控表|\bregisters?\b", re.ASCII)
_MODES = {
    "work": re.compile(r"普通模式|工作模式|\b(?:work|normal)\s+mode\b", re.ASCII),
    "factory": re.compile(r"工厂模式|\bfactory\s+mode\b", re.ASCII),
}
_ADDRESS = re.compile(r"^(0x[0-9a-f]{1,8})(?:\s*[~–-]\s*(0x[0-9a-f]{1,8}))?(?:\s*·\s*(.*))?$")


def _modes(text):
    return {name for name, pattern in _MODES.items() if pattern.search(text)}


def _named(row, q):
    subject = fold(row.get("subject"))
    return subject and re.search(r"(?<![\w.-])" + re.escape(subject) + r"(?![\w-]|\.\w)", q, re.ASCII)


def relevant(q):
    """Avoid examining a separate collection for ordinary product questions."""
    q = fold(q)
    return bool(
        _SOURCE.search(q)
        or _REGISTER.search(q)
        or _PROVENANCE.search(q)
        or _SYMBOL.search(q)
        or _HEX.search(q)
        or _modes(q)
    )


def _anonymous(q):
    """Ask for the part number before treating a mode or revision as evidence."""
    if _SHEET.search(q) and re.search(r"版本|修订|\bversion\b", q, re.ASCII):
        return True
    return bool(_HEX.search(q) and (_modes(q) or re.search(r"手势表|寄存器表", q)))


def requested(store, text, rows):
    q = fold(text)
    if not rows or _MANUAL.search(q):
        return None
    if any(
        _named(row, q)
        and (row.get("role") == "register_table" or _SOURCE.search(q) or _PROVENANCE.search(q))
        for row in rows
    ):
        return "exact"

    # Restrict implicit lookup to identifiers in the authorized text, never
    # a filename, a hidden source path or an unrestricted product catalog.
    symbols = set(_SYMBOL.findall(q))
    # 只放行两个完整寄存器符号之间的斜杠，路径仍不能触发隐式查询。
    if len(symbols) > 8 or re.search(r"[/\\.]", _SYMBOL_PAIR.sub(" ", q)):
        return None
    rest = _SYMBOL.sub(" ", _HEX.sub(" ", q))
    codes = [w for w in knowledge.unbound_codes(rest, named=True) if not re.fullmatch(r"bit\d+|i2c", w)]
    reference = not symbols and len(codes) == 1 and _PROVENANCE.search(q)
    if codes and not reference:
        return None
    role = "reference" if reference else "register_table"
    assets = {r["asset_id"]: r for r in rows if r.get("role") == role}
    if not assets:
        return None
    terms = []
    if not reference and not symbols:
        if _anonymous(q):
            return "clarify"
        if not _modes(q):
            return None
        # Require a specific, printed technical term alongside the mode.
        # Ordinary words like "enter factory mode" are not identifiers.
        terms = re.findall(r"\b(?:[A-Z]{4,}|[A-Z][a-z]{2,} [A-Z][a-z]{2,})\b", text, re.ASCII)
        terms = [t for t in terms if not _modes(fold(t))]
        if not terms or len(terms) > 4:
            return None
    with store.connect(index=True) as idx:
        if terms:

            def mode_term(row, _):
                sample = fold(row["snippet"])
                return _modes(q) & _modes(sample) and any(fold(t) in sample for t in terms)

            _, total = knowledge._passages(idx, assets, " ".join(terms), 1, support=mode_term)
            return "clarify" if total else None
        if reference:
            _, total = knowledge._passages(idx, assets, codes[0], 1, required=codes)
            return "reference" if total else None

        # Only a printed register name is a selector. A prose mention of
        # a symbol in another field must not divert an API query.
        missing = symbols.copy()

        def check(row, _):
            if field := _field(row["snippet"]):
                missing.discard(field[-1])
            return False

        knowledge._passages(idx, assets, " ".join(sorted(symbols)), 1, support=check)
        return "exact" if not missing else None


def _field(snippet):
    # The address must be in the register column. Default values, bit masks
    # and addresses mentioned only in switching instructions are not keys.
    cells = snippet.split("|", 3)
    if len(cells) != 4 or cells[0].strip():
        return None
    match = _ADDRESS.fullmatch(fold(cells[2]))
    if not match:
        return None
    lo, hi, name = match.groups()
    return _modes(fold(cells[1])), int(lo, 16), int(hi or lo, 16), name


# 加号和斜杠只在下一项有选择条件时分句，保留数值的正号和不完整的算式。
_SELECTOR = "|".join(rx.pattern for rx in (_SYMBOL, *_MODES.values()))
_CLAUSE = re.compile(
    rf"[,，、;；和与及]|\band\b|(?:/|(?<=\w)\+|\+(?!\d))(?=\s*(?:{_SELECTOR}))", re.ASCII
)
_INTEGER = re.compile(r"(?<![\w.+-])[+-]?(?:0x[0-9a-f]{1,8}|\d{1,10})(?!\w|\.\w)", re.ASCII)
_RADIX = re.compile(r"\s*\(\s*(十六进制|十进制|hex(?:adecimal)?|decimal)\s*\)")
_CONFIRMATION = re.compile(
    r"(?<=[0-9a-f)])(?:\s*,)?\s*(?:请问\s*,?\s*)?(?:是?(?:对|正确|没错)的?[吗么吧]|对不对|是?[吗呢吧]"
    r"|\b(?:is (?:that|this) )?(?:right|correct))\s*[?。!.]*$",
    re.ASCII,
)
_ASSIGN = re.compile(rf"\s*(?:{EQUALITY}|of)?\s*[:：=]?\s*", re.ASCII)
_ADDRESS_LABEL = re.compile(r"地址|\baddress\b", re.ASCII)
_VALUE_LABEL = re.compile(
    r"默认值?|缺省值?|初始值|复位值|值|\b(?:(?:default|reset|initial)(?:\s+value)?|value)\b", re.ASCII
)
# 只接受完整整数后可开始的语法单元。不要枚举运算符，未知符号、自然语言算式
# 和残缺表达式都不能命中数值前缀。数字本身也不是 + 或 / 后的新寄存器选择器。
_INTEGER_END = re.compile(
    r"\s*(?:[?。!]*\.?$|(?:的|且|with(?:\s+a)?\b)?\s*"
    rf"(?:{_ADDRESS_LABEL.pattern}|{_VALUE_LABEL.pattern}|{_SELECTOR}"
    rf"|{_REGISTER.pattern}|\bbit\d+\b|位|[吗呢]\s*[?。!]*$))",
    re.ASCII,
)
_FIELD_QUESTION = re.compile(
    r"\s*(?:(?:应(?:该)?)?[为是]?\s*(?:多少|什么|几|多大|如何)呢?)?\s*[?？。!]*"
)


def register_definition(text):
    """A register symbol qualified by its mode and columns is not a board property."""
    q = fold(text)
    return bool(
        _SYMBOL.search(q)
        and (
            _REGISTER.search(q) or (_modes(q) and (_ADDRESS_LABEL.search(q) or _VALUE_LABEL.search(q)))
        )
    )


def _integer(text):
    # 十进制允许前导零，不能交给 int(..., 0) 推断进制。
    return int(text, 16 if "0x" in text else 10)


def _conditions(q):
    # 先识别句末确认语，避免逗号把“对吗”切成一个新的赋值子句。保留整个数值表达式待校验。
    q = _CONFIRMATION.sub("", q)
    # 模式可以向后沿用，地址、默认值和符号只约束所在子句。
    modes = set()
    conditions = []
    value_context = False
    for clause in _CLAUSE.split(q):
        explicit_modes = _modes(clause)
        modes = explicit_modes or modes
        names = set(_SYMBOL.findall(clause))
        if names or explicit_modes:
            value_context = False
        addresses, defaults = set(), set()
        explicit_address = False
        start = 0
        for match in _INTEGER.finditer(clause):
            # 先确定列，再验证连接词。地址或默认值赋值失败不能退回裸数字或仅按符号查找。
            prefix = clause[start : match.start()]
            address = _ADDRESS_LABEL.search(prefix)
            if label := address or _VALUE_LABEL.search(prefix):
                if not _ASSIGN.fullmatch(prefix[label.end() :]):
                    return None
                target = addresses if address else defaults
                explicit_address |= bool(address)
            elif prefix.rstrip().endswith("="):
                target = defaults
            elif value_context:
                # 斜杠或加号也可能出现在值表达式内，不能凭分隔符推断新的地址。
                return None
            elif "0x" not in match[0]:
                # 只有明确标为地址或默认值的十进制数才是条件，避免把位号当成地址。
                # 但上一地址后的“和 3”不能成为被忽略的第二个操作数。
                if conditions and not (names or explicit_modes or prefix.strip()):
                    return None
                continue
            else:
                target = addresses
            value_context = target is defaults
            target.add(_integer(match[0]))
            start = match.end()
            if radix := _RADIX.match(clause, start):
                if ("0x" in match[0]) != (radix[1] in {"十六进制", "hex", "hexadecimal"}):
                    return None
                start = radix.end()
            if not _INTEGER_END.match(clause, start):
                return None
        tail = clause[start:]
        if "=" in tail:
            return None
        if value_context and not defaults and tail.strip():
            # 斜杠、加号后的未知操作数不能让前半个表达式单独命中。
            return None
        if label := _ADDRESS_LABEL.search(tail) or _VALUE_LABEL.search(tail):
            # 保留只询问该列的问法，不能忽略格式错误的赋值后仅按符号命中。
            if not _FIELD_QUESTION.fullmatch(tail[label.end() :]):
                return None
            value_context = True
        if not (names or addresses or defaults):
            continue
        if len(modes) > 1 or len(names) > 1 or len(addresses) > 1 or len(defaults) > 1:
            return None
        # 逗号后的“地址……”或“默认值……”补充同一符号，不能成为独立命中。
        if not names and conditions and (defaults or explicit_address):
            previous, symbol, location, value = conditions[-1]
            if modes != previous or (addresses and location) or (defaults and value):
                return None
            conditions[-1] = previous, symbol, location | addresses, value | defaults
            continue
        if defaults and not (names or addresses):
            return None
        conditions.append((modes, names, addresses, defaults))
    return conditions


def _default(idx, row):
    # 只认同行且由表头标明的默认值列，避免误取掩码、示例值等。
    header = idx.execute(
        """SELECT c.snippet FROM table_headers t JOIN chunks c
        ON c.asset_id=t.asset_id AND c.line_start=t.header_line AND c.line_end=t.header_line
        WHERE t.asset_id=? AND t.line=? LIMIT 2""",
        (row["asset_id"], row["line_start"]),
    ).fetchall()
    if len(header) != 1:
        return None
    cells = row["snippet"].split("|")
    for i, key in enumerate(header[0][0].split("|")):
        if fold(key) in {
            "默认值",
            "缺省值",
            "初始值",
            "复位值",
            "default",
            "default value",
            "reset value",
            "initial value",
        } and i < len(cells):
            value = fold(cells[i])
            if _INTEGER.fullmatch(value):
                return _integer(value)
    return None


def search(idx, assets, body, *, route):
    answer = {"outcome": "not_found", "results": [], "total": 0, "resolved_filters": body.filters}
    q = fold(body.q)
    named = {k: a for k, a in assets.items() if _named(a, q)}
    if len({fold(a.get("subject")) for a in named.values()}) > 1:
        return answer
    if route == "reference":
        assets = {k: a for k, a in assets.items() if a.get("role") == "reference"}
    if named:
        assets = named
        q = fold(knowledge._without_models(q, assets.values()))
    symbols, modes = set(_SYMBOL.findall(q)), _modes(q)
    conditions = _conditions(q)
    if conditions is None or len(conditions) > 8:
        return answer
    addresses = {a for _, _, group, _ in conditions for a in group}
    by_address = bool(addresses)
    rest = _SYMBOL.sub(" ", _HEX.sub(" ", q))
    other = [x for x in knowledge.unbound_codes(rest, named=True) if not re.fullmatch(r"bit\d+|i2c", x)]
    if route != "reference" and (
        route == "clarify" or symbols or by_address or modes or _REGISTER.search(q)
    ):
        assets = {k: a for k, a in assets.items() if a.get("role") == "register_table"}
    if not assets or (other and (symbols or by_address)):
        return answer

    seen = set()
    matched = set()
    fields = set()

    def supports(row, _):
        if symbols or by_address:
            field = _field(row["snippet"])
            if not field:
                return False
            scope, lo, hi, label = field
            matches = {
                i
                for i, (required, names, group, defaults) in enumerate(conditions)
                if (not names or label in names)
                and (not required or required <= scope)
                and all(lo <= address <= hi for address in group)
                and (not defaults or _default(idx, row) in defaults)
            }
            if not matches:
                return False
            matched.update(matches)
            fields.add((lo, hi, label))
            seen.update((row["asset_id"], mode) for mode in (scope or {""}))
            return True
        return not modes or bool(modes & _modes(fold(row["heading"] + " " + row["snippet"])))

    # Include the mode headings so a range entry can also be found when
    # the requested address lies strictly between the two printed endpoints.
    terms = q + (" mode" if by_address else "")
    found, count = knowledge._passages(
        idx, assets, terms, body.limit, required=other, support=supports, only_first=not terms.strip()
    )
    if not found or len(matched) != len(conditions):
        return answer
    for row in found:
        row["review_required"] = True
    answer.update(outcome="found", results=found, total=count)
    if route == "clarify":
        answer.update(
            outcome="ambiguous",
            clarification="请补充芯片型号或指定对照表。以下仅是可能相关的原文，不能据此确定适用器件。",
        )
    elif by_address and len(addresses) == 1 and len(fields) > 1 and len(seen) == 1:
        answer.update(
            outcome="ambiguous",
            clarification="原表中多条定义覆盖这个地址。请核对符号、保留范围与修订记录。",
        )
    elif len({k for k, _ in seen}) > 1 or (len(seen) > 1 and not modes):
        answer.update(
            outcome="ambiguous",
            clarification="不同芯片或工作模式下可能有同名寄存器或相同地址。请补充芯片和模式，再核对原表。",
        )
    return answer
