"""Hard evidence requirements for measurements proposed by semantic retrieval.

A relevance vote can bridge terminology, but cannot supply a missing quantity,
a unit conversion or an operating point from another row or column.
"""

from __future__ import annotations

import re

from . import lexical, technical
from .parsers import _cells
from .parsers_facts import _BUTTON_COUNT, _KEY_COUNT, _MIC_COUNT, QUESTIONS

CURRENT_KEYS = {"current", "standby_current", "sleep_current", "mode_current", "read_current"}
_COUNT_KEYS = {"key_count", "microphone_count", "command_count"}
_COUNT_ASK = re.compile(r"几[条枚颗只组根]|(?:how many|number of)\b", re.ASCII)
_CURRENT_ASK = re.compile(
    r"电流(?!传感器|检测器|芯片|模块)|\bcurrent(?: draw|\s*(?:[?!.]|$)|\s+(?:in|at|of|under)\b)"
    r"|(?:多少|几)\s*(?:[微毫]?安(?!时)|[mμn]?a\b)",
    re.ASCII,
)
_UNIT = r"(?:[mμn]?a|[kmμ]?w|[微毫]?安(?:培)?|[微毫千]?瓦(?:特)?)"
_READING = re.compile(lexical._NUMBER + r"\s*(" + _UNIT + r")(?![a-z0-9]|时|\s*[·⋅]?\s*h\b)", re.ASCII)
_UNIT_HEADER = re.compile(r"(?:^|[\s(/])(" + _UNIT + r")\)?\s*$")
_STATES = (
    r"工作(?!温度)|运行|\b(?:working|operating|active)\b",
    r"待机|\b(?:standby|idle)\b",
    r"休眠|睡眠|深睡|\bsleep\b",
    r"负载|带载|\bload\b",
    r"空载|\bno[- ]load\b",
    r"满载|\bfull[- ]load\b",
    r"峰值|\bpeak\b",
    r"平均|\baverage\b",
    r"典型|\btypical\b",
    r"额定|\brated\b",
    r"最大|上限|\bmax(?:imum)?\b|[≤<]",
    r"最小|下限|\bmin(?:imum)?\b|[≥>]",
)
_COMPONENTS = {"display", "speaker", "microphone", "camera", "wifi", "bluetooth", "mcu", "soc"}


def _observations(row, *, count):
    """Pair a value with its own column heading and row label only."""
    heading = row.get("heading") or ""
    snippet = row["snippet"]
    if not row.get("table_header"):
        for sentence in lexical._statements(snippet, quantitative=True):
            # A total on an adjacent device must not inherit a scope
            # from an earlier clause describing the user's task.
            for part in re.split("[,，]", sentence) if count else [sentence]:
                yield heading, part
        return
    labels = _cells(row["table_header"])
    cells = _cells(snippet)
    if len(cells) != len(labels) or len(cells) < 2:
        return
    for column, cell in enumerate(cells[1:], 1):
        context = " ".join((heading, labels[0], cells[0], labels[column]))
        unit = _UNIT_HEADER.search(lexical._reading(labels[column]))
        for part in lexical._measurements(cell):
            if unit and re.fullmatch(lexical._NUMBER, part.strip()):
                part += " " + unit[1]
            yield context, part


def _unit(name):
    return lexical._SPOKEN_UNITS.get(name.removesuffix("培").removesuffix("特"), name)


def _electric(query, current):
    units = {_unit(s) for s in lexical._SPOKEN.findall(query)}
    units.update(
        m[0]
        for m in lexical._LITERAL.finditer(query)
        if (len(m[0]) > 1 or re.search(r"(?:多少|几|单位[是为]?|in)\s*$", query[: m.start()]))
        and not re.search(r"\d\s*$", query[: m.start()])
    )
    if re.search(r"(?:多少|几|单位[是为]?)\s*(?:毫?安时|m?ah)", query):
        return lambda *_: False

    def matches(_context, value):
        found = {_unit(unit) for unit in _READING.findall(value)}
        if current:
            found = {u for u in found if u.endswith("a")}
        return bool(found) and units <= found

    return matches


def _quantity(query, keys):
    # A bare integer needs a count label. Part numbers, bits, dimensions,
    # protocol versions and baud rates are never multiplicities.
    if "microphone_count" in keys:
        subject = QUESTIONS["microphone"]
    elif "key_count" in keys:
        subject = re.compile(r"按键|键位|键盘|\bkeys?\b", re.ASCII)
    elif "command_count" in keys:
        subject = re.compile("命令|指令|词库")
    else:
        noun = lexical._PER.sub("", query)
        noun = re.sub(
            r"(?:多少|几)\s*[个条种路台组根颗枚只档级]|数量|个数|how many|number of", "", noun
        )
        noun = re.sub(r"一共|总共|总计|带有|配备|有|是什么|是多少|支持|的|请问", "", noun)
        noun = lexical._MODE.sub("", lexical._COUNT_MODE.sub("", noun)).strip(" ?。!")
        subject = re.compile(re.escape(noun)) if noun else None

    connector = lexical._CONNECTOR.search(query)

    def matches(context, value):
        if "microphone_count" in keys and _MIC_COUNT.search(value):
            return True
        if "key_count" in keys and (_KEY_COUNT.search(value) or _BUTTON_COUNT.search(value)):
            return True
        if not subject or not subject.search(context + " " + value):
            return False
        # Digits in a field name (a bus standard, for example) cannot
        # also be its multiplicity. Preserve the noun for classifiers.
        if subject.search(value):
            amount = subject.sub("接口" if connector else "项目", value)
            if lexical._printed_total(amount, connector):
                return True
        elif (
            lexical._MULTIPLE.search(value)
            or lexical._POSTFIX.search(value)
            or re.fullmatch(r"\s*\d+\s*[个组路条台档级件枚只颗]\s*", value)
        ):
            return True
        return bool(
            re.search(r"数量|个数|键数|接口数|通道数|\b(?:count|quantity)\b", context, re.ASCII)
            and re.fullmatch(r"\s*\d+\s*", value)
        )

    return matches


def validator(ctx):
    """Compile the request once, then check each cited observation independently."""
    if ctx.get("procedure"):
        return None
    keys = set(ctx["keys"])
    query = lexical._reading(ctx["rest"].strip())
    if "runtime" in keys:
        return None
    count = bool(keys & _COUNT_KEYS or lexical.asks_count(query) or _COUNT_ASK.search(query))
    if count:
        matches = _quantity(query, keys)
    else:
        # "电流传感器" may activate a prefix-based current key while the
        # request is for the sensor model, not for a measured current.
        current = bool(
            _CURRENT_ASK.search(query)
            or keys & CURRENT_KEYS
            and not re.search(r"电流(?:传感器|检测器|芯片|模块)", query)
        )
        if not current and not re.search(r"(?<![低高])功耗|power consumption", query):
            return None
        matches = _electric(query, current)
    conditions = [re.compile(s, re.ASCII) for s in _STATES if re.search(s, query, re.ASCII)]
    # A component used to identify a product can be on a separately
    # verified first-hop description. A named part on a scoped request
    # must be supported on the actual reading.
    if ctx["scoped"]:
        conditions.extend(QUESTIONS[key] for key in keys & _COMPONENTS)
    identifiers = {p for p in lexical._parts(query) if any(c.isdigit() for c in p)}
    points = technical.points(query)
    ports = technical.ports(query)
    percentages = technical._percentages(query)
    scopes, _ = lexical.count_scopes(query)
    # Named operating states already have bilingual predicates above.
    for terms in scopes:
        terms.difference_update({term for term in terms if any(p.fullmatch(term) for p in conditions)})

    def supports(row):
        for label, part in _observations(row, count=count):
            context, value = lexical._reading(label), lexical._reading(part)
            if not matches(context, value):
                continue
            evidence = context + " " + value
            if (
                all(pattern.search(evidence) for pattern in conditions)
                and identifiers <= lexical._parts(evidence)
                and points <= technical.points(evidence)
                and ports <= technical.ports(evidence)
                and percentages <= technical._percentages(evidence)
                and all(lexical.in_count_scope(evidence, terms, ()) for terms in scopes)
            ):
                return True
        return False

    return supports
