"""Hard evidence requirements for measurements proposed by retrieval.

A relevance vote can bridge terminology, but cannot supply a missing quantity,
a unit conversion or an operating point from another row or column.
"""

from __future__ import annotations

import re
from decimal import Decimal

from . import lexical, literal, technical
from .parsers import _cells
from .parsers_facts import (
    _BUTTON_COUNT,
    _KEY_COUNT,
    _MIC_COUNT,
    _RUNNING,
    LABELS,
    QUESTIONS,
    fold,
    has_duration,
)

CURRENT_KEYS = {"current", "standby_current", "sleep_current", "mode_current", "read_current"}
_SOUND = re.compile(r"声压|sound pressure|\bspl\b", re.ASCII)
_PRECISION = re.compile(r"(?:测温|温度测量|温度).{0,5}(?:误差|精度|准确度)|temperature accuracy")
_DETECTION = re.compile(r"(?:探测|检测|感应).{0,8}(?:距离|多远)|detection (?:distance|range)")
_DIGITS = "零一二三四五六七八九"
_METRES = re.compile(
    rf"(?<![a-z0-9.{_DIGITS}两十百千])(\d+(?:\.\d+)?|半|两|[一二三四五六七八九]?十[一二三四五六七八九]?|"
    r"[一二三四五六七八九])\s*(毫米|厘米|公分|米|[cm]?m\b)",
    re.ASCII,
)
_CELSIUS = re.compile(
    r"(?<![\d.+±-])([+-]?\d+(?:\.\d+)?)(?:\s*(?:°\s*c|摄氏度)?\s*[~至–]\s*"
    r"([+-]?\d+(?:\.\d+)?))?\s*(?:°\s*c\b|摄氏度)",
    re.ASCII,
)


def _length(value):
    if "十" in value:
        tens, units = value.split("十")
        return _DIGITS.index(tens or "一") * 10 + _DIGITS.index(units or "零")
    if value in _DIGITS:
        return _DIGITS.index(value)
    return Decimal({"半": "0.5", "两": "2"}.get(value, value))


def _distances(text):
    scale = {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "公分": 10, "m": 1000, "米": 1000}
    return {_length(n) * scale[unit] for n, unit in _METRES.findall(text)}


def _temperatures(text):
    text = re.sub(r"(?:零下|−)\s*", "-", text)
    # An accuracy such as ±0.5 °C is not a temperature at which the part was tested.
    text = re.sub(r"±\s*\d+(?:\.\d+)?\s*(?:°\s*c|摄氏度)", " ", text)
    return [(Decimal(a), Decimal(b or a)) for a, b in _CELSIUS.findall(text)]


def supports_test_conditions(query, row, *, related_only=False):
    """Reject out-of-condition results, even when locally retrieved before a model vote.

    This is a veto only. A temperature range alone is not an accuracy, and
    neither a second citation nor a neighbouring paragraph can supply a test point.
    With related_only, select leads for manual review by the measured quantity
    alone. Such matches must never be promoted to evidence for the requested point.
    """
    text = fold(query)
    sound = _SOUND.search(text)
    accuracy = _PRECISION.search(text)
    detection = _DETECTION.search(text)
    if not (sound or accuracy or detection):
        return True
    distances = _distances(text) if sound else set()
    temperatures = _temperatures(text) if accuracy or detection else []
    if not distances and not temperatures:
        return True
    snippet = fold(row.get("snippet"))
    for part in re.split(r"[;\n。]|<br\s*/?>", snippet):
        if distances:
            if not (_SOUND.search(part) and re.search(r"\d\s*(?:db\b|分贝)", part, re.ASCII)):
                continue
            if not related_only and not (
                distances == _distances(part) and technical.points(text) <= technical.points(part)
            ):
                continue
        if temperatures:
            if accuracy and not (
                re.search("精度|误差|准确度|accuracy", part)
                and re.search(r"\d\s*(?:°\s*c|摄氏度)", part)
            ):
                continue
            if detection and not (re.search("探测|检测|感应|detection", part) and _METRES.search(part)):
                continue
            if related_only:
                return True
            # Do not treat the widest of distinct ambient and object ranges
            # as applicable to both. Keep such a row as a lead for review.
            measured = set(_temperatures(part))
            if len(measured) != 1:
                continue
            lo, hi = next(iter(measured))
            if not all(lo <= a <= b <= hi for a, b in temperatures):
                continue
        return True
    return False


_COUNT_KEYS = {"key_count", "microphone_count", "command_count"}
_COUNT_ASK = re.compile(r"几[条枚颗只组根]|通道数(?!据|字)|(?:how many|number of)\b", re.ASCII)
_CURRENT_ASK = re.compile(
    r"电流(?!传感器|检测器|芯片|模块)|\bcurrent(?: draw|\s*(?:[?!.]|$)|\s+(?:in|at|of|under)\b)"
    r"|(?:多少|几)\s*(?:[微毫]?安(?!时)|[mμn]?a\b)",
    re.ASCII,
)
_UNIT = r"(?:[mμn]?a|[kmμ]?w|[微毫]?安(?:培)?|[微毫千]?瓦(?:特)?)"
_READING = re.compile(lexical._NUMBER + r"\s*(" + _UNIT + r")(?![a-z0-9]|时|\s*[·⋅]?\s*h\b)", re.ASCII)
_UNIT_HEADER = re.compile(r"(?:^|[\s(/])(" + _UNIT + r")\)?\s*$")
_STATES = (
    *technical.CURRENT_STATES.values(),
    r"负载|带载|\bload\b",
    r"空载|\bno[- ]load\b",
    r"满载|\bfull[- ]load\b",
    r"峰值|\bpeak\b",
    r"平均|\baverage\b",
    r"典型|\btypical\b",
    r"额定|\brated\b",
    r"最大(?!亮度|温度|电压|转速|速度)|上限|\bmax(?:imum)?\b(?! (?:brightness|voltage|speed))|[≤<]",
    r"最小|下限|\bmin(?:imum)?\b|[≥>]",
)
_COMPONENTS = {"display", "speaker", "microphone", "camera", "wifi", "bluetooth", "mcu", "soc"}


_CONDITION = re.compile(
    r"供电电压|输入电压|电源电压|工作电压|供电方式|测试条件|工况|档位|模式|状态|占空比|"
    r"\b(?:supply|input voltage|mode|state|setting|duty|pwm|vin|vcc)\b",
    re.ASCII,
)
_MEASUREMENT = re.compile(r"电流|功耗|功率|数量|个数|\b(?:current|power|count)\b", re.ASCII)
_SECTION_STATE = re.compile("|".join(_STATES), re.ASCII)
_STATE_HEADER = re.compile(r"(?:工作|运行)(?:模式|状态)|(?:operating|working) (?:mode|state)")
_SIDE = re.compile(
    r"(?:左右|两|双)(?:两)?[侧边](?:分别|各自|各)|每一?[侧边]|单[侧边]|\b(?:per|each) side\b",
    re.ASCII,
)


def _parts(value, count):
    # "、" can join two readings as well as two names.
    for part in lexical._measurements(value):
        if not count and len(_READING.findall(lexical._reading(part))) > 1:
            yield from re.split(r"[、，,]|(?<=\d)[ ]+and[ ]+", part)
        else:
            yield part


def _column(label, cell):
    """Only a single scalar inherits the printed unit of its own column."""
    unit = _UNIT_HEADER.search(label)
    if unit and re.fullmatch(lexical._NUMBER, cell):
        return cell + " " + unit[1]
    if re.fullmatch(lexical._NUMBER, cell) and (match := re.search(r"[( /](mv|v|%|db|rpm)\)?$", label)):
        return cell + " " + match[1]
    return cell


def _observations(row, *, count):
    """Pair a reading with its field and unambiguous row conditions only."""
    heading = row.get("heading") or ""
    # A shared title such as "工作和待机功耗" establishes neither state.
    if (
        _STATE_HEADER.fullmatch(lexical._reading(heading))
        or len(set(_SECTION_STATE.findall(lexical._reading(heading)))) > 1
    ):
        heading = ""
    snippet = row["snippet"]
    if not row.get("table_header"):
        for sentence in lexical._statements(snippet, quantitative=True):
            for part in re.split("[,，]", sentence) if count else _parts(sentence, count):
                yield heading, part
        return
    labels = [lexical._reading(x) for x in _cells(row["table_header"])]
    cells = _cells(snippet)
    if len(cells) != len(labels) or not cells:
        return
    # The first column can itself be a measured value. Never propagate
    # "工作电流 (mA) | 待机电流 (μA)" from one measurement to the other.
    shared = []
    for i, (label, cell) in enumerate(zip(labels, cells, strict=True)):
        value = _column(label, lexical._reading(cell))
        if _MEASUREMENT.search(label) or _READING.search(value) or _UNIT_HEADER.search(label):
            continue
        if i != 0 and not _CONDITION.search(label):
            continue
        if re.search(r"[,、;]|\s/\s", value) or len(technical.points(value)) > 1:
            continue
        # "Operating mode | Standby" names only standby. The column
        # heading must not also make it an active-current observation.
        shared.append((i, value if _STATE_HEADER.fullmatch(label) else label + " " + value))
    for column, cell in enumerate(cells):
        context = " ".join([*(s for i, s in shared if i != column), labels[column]])
        if not _SECTION_STATE.search(context):
            context = heading + " " + context
        for part in _parts(cell, count):
            yield context, _column(labels[column], part.strip())


def _unit(name):
    return lexical._SPOKEN_UNITS.get(name.removesuffix("培").removesuffix("特"), name)


_UNIT_NAMES = {
    "microamp": "μa",
    "milliamp": "ma",
    "amp": "a",
    "microwatt": "μw",
    "milliwatt": "mw",
    "watt": "w",
}
_DIMENSION = re.compile(
    r"\b(" + "|".join(_UNIT_NAMES) + r")(?:ere)?s?\b|"
    r"([微毫]安|[微毫千]瓦)(?!时)|(?<![a-z0-9_])([mμn]a|[mkμ]w)\b",
    re.ASCII,
)
_TEMPERATURE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*°\s*c\b", re.ASCII)
_EQUIPMENT = {
    "battery": r"电池|\bbattery\b",
    "host": r"主机|\bhost\b",
    "display": r"(?:dsi\s*接口)?\s*(?:屏幕|显示屏|屏|display|screen)",
}
_WITHOUT = re.compile(r"不包括|不包含|不含|不带|未装|不装|未安装|未接入|不接|无|\bwithout")
_WITH = re.compile(r"包括|包含|算上|含|带|装了|装上|装有|安装|接入|接$|\bwith\b")
_SWITCH = re.compile(r"开关\s*(?:处于|为)?\s*(打开|开启|接通|关掉|关闭|断开)")


def _units(query):
    units = {_unit(s) for s in lexical._SPOKEN.findall(query)}
    for name, word, unit in _DIMENSION.findall(query):
        units.add(_UNIT_NAMES[name] if name else _unit(word or unit))
    for match in lexical._LITERAL.finditer(query):
        if re.search(r"(?:多少|几|单位[是为]?|in|\()\s*$", query[: match.start()]):
            units.add(match[0])
    return units


def _configuration(text):
    """Distinguish the measured assembly from excluded parts and attachments."""
    result = set()
    for name, part in _EQUIPMENT.items():
        for m in re.finditer(part, text, re.ASCII):
            prefix = text[max(0, m.start() - 12) : m.start()].rstrip()
            # Keep each qualifier local to the named part.
            prefix = re.split(r"[,。;()、]", prefix)[-1]
            if _WITHOUT.search(prefix):
                result.add((name, False))
            elif _WITH.search(prefix):
                result.add((name, True))
    for m in _SWITCH.finditer(text):
        result.add(("switch", m[1] in ("打开", "开启", "接通")))
    return result


def _electric(query, current, units):
    if re.search(r"(?:多少|几|单位[是为]?)\s*(?:毫?安时|m?ah)", query):
        return lambda *_: False
    configuration = _configuration(query)
    only = re.search(r"仅|单独|只测|only|alone", query)
    temperatures = set(_TEMPERATURE.findall(query))

    def matches(context, value):
        found = {_unit(unit) for unit in _READING.findall(value)}
        if current:
            found = {u for u in found if u.endswith("a")}
        if not found or not units <= found:
            return False
        evidence = context + " " + value
        measured = _configuration(evidence)
        if only and (
            re.search(r"整机|全机|whole device", evidence)
            or (measured - {("switch", True), ("switch", False)})
        ):
            return False
        return (
            configuration <= measured
            and temperatures <= set(_TEMPERATURE.findall(evidence))
            and technical.operating_matches(query, evidence)
        )

    return matches


_COUNTED = (
    re.compile(r"灯珠|发光二极管|\bleds?\b", re.ASCII),
    re.compile(r"按键|按钮|键位|\b(?:keys?|buttons?)\b", re.ASCII),
    re.compile(r"通道|\bchannels?\b", re.ASCII),
    re.compile(r"引脚|针脚|\bpins?\b", re.ASCII),
    re.compile(r"继电器|\brelays?\b", re.ASCII),
)
_NUMBERED = r"(?:\d+|一|二|两|三|四|五|六|七|八|九|十|双|单|one|two|three|four|dual|single)"
_PIECE = r"[个组路条台档级件枚只颗种根]"
_TOTAL = re.compile(r"数量|个数|键数|接口数|通道数|\b(?:count|quantity)\b", re.ASCII)


def _subject(query):
    # A relay channel and a sampling channel can each have a printed
    # count on the same page. Keep an explicit compound noun intact.
    counted = lexical.count_noun(query)
    if counted and counted.endswith("通道") and counted != "通道":
        return re.compile(re.escape(counted))
    noun = lexical._PER.sub("", query)
    noun = re.split(r"[,;]", noun)[-1]
    noun = re.sub(r"(?:多少|几)\s*[个条种路台组根颗枚只档级]|数量|个数|how many|number of", "", noun)
    noun = re.sub(r"一共|总共|总计|带有|配备|有|是什么|是多少|支持|的|请问", "", noun)
    noun = re.sub(r"\s+(?:are|is|do|does|can|on|in|for)\b.*", "", noun).strip()
    noun = lexical._MODE.sub("", lexical._COUNT_MODE.sub("", noun)).strip(" ?。!")
    if not noun:
        return None
    for pattern in _COUNTED:
        if pattern.fullmatch(noun) or pattern.search(noun) and not lexical._CONNECTOR.search(query):
            return pattern
    if re.fullmatch("[a-z]+s?", noun):
        return re.compile(r"\b" + re.escape(noun.removesuffix("s")) + r"s?\b", re.ASCII)
    return re.compile(re.escape(noun))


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
        subject = _subject(query)

    # A paired request needs a printed count at *each* named direction.
    if re.search(r"输入(?:与|和|、|及)输出|输出(?:与|和|、|及)输入", query):

        def both(context, value):
            return ("gpio" not in query or "gpio" in context + value) and all(
                re.search(lexical._INTEGER + r"\s*[个路]\s*" + side, value)
                or re.search(side + r"\s*\d+\s*[个路]", value)
                for side in ("输入", "输出")
            )

        return both

    def matches(context, value):
        if "microphone_count" in keys and _MIC_COUNT.search(value):
            return True
        if "key_count" in keys and (_KEY_COUNT.search(value) or _BUTTON_COUNT.search(value)):
            return True
        if not subject or not subject.search(context + " " + value):
            return False
        if "gpio" in query and "gpio" not in context + value:
            return False
        # Bind an explicit count to the noun, not just anywhere in the
        # same sentence (e.g. one connector with four pins).
        for hit in subject.finditer(value):
            if re.search(
                r"(?<![a-z0-9_./+-])" + _NUMBERED + r"\s*(?:" + _PIECE + r"|[x×])?\s*$",
                value[: hit.start()],
            ):
                return True
            if re.match(r"\s*(?:[x×]|\\?\*)\s*\d+\b", value[hit.end() :], re.ASCII):
                return True
        if not subject.search(context):
            return False
        # A labelled total may be followed by a dimension or a breakdown,
        # e.g. "64 颗 (8x8 矩阵)". The first number must itself be a count.
        if _TOTAL.search(context) and re.match(
            r"^\s*\d+\s*(?:" + _PIECE + r"|键|通道|搜索通道|$)", value
        ):
            return True
        return bool(
            lexical._MULTIPLE.search(value)
            # A standalone component model such as X820 is not a
            # labelled multiplicity. "microphone x 2" was checked above.
            or (lexical._POSTFIX.search(value) and not re.fullmatch(r"x\d+", value))
            or re.fullmatch(r"\s*\d+\s*" + _PIECE + r"\s*", value)
            or re.search(r"每侧\s*(?:配备|带有|有)?\s*" + _NUMBERED + r"\s*" + _PIECE, value)
        )

    return matches


def validator(ctx, *, state=None):
    """Compile the request once, then check each cited observation independently."""
    if ctx.get("procedure"):
        return None
    keys = set(ctx["keys"])
    query = _SIDE.sub("每侧", lexical._reading(ctx["rest"].strip()))
    if not state and keys & {
        "peak_duration",
        "camera_angle",
        "weighing_resolution",
        "dark_current",
        "temperature_accuracy",
    }:
        # An unrelated current, mass, camera model or delay elsewhere on the
        # page must not turn a missing typed measurement into a semantic hit.
        # Use the same label, unit and level checks as the local fact reader.
        def measured(row):
            if len(keys) != 1 or _optional(row):
                return False
            for line in row["snippet"].splitlines():
                cells = _cells(line) if "|" in line else re.split("[:：]", line, maxsplit=1)
                if len(cells) != 2:
                    continue
                item = {"attribute": cells[0], "value": cells[1]}
                if technical.label_key(item, keys, ctx["rest"]) and not item.get("_ask_condition"):
                    return True
            return False

        return measured
    if "runtime" in keys:
        return None
    units = _units(query)
    electric = any(u.endswith(("a", "w")) for u in units)
    # A separately requested count cannot change the dimension of the
    # current we are verifying, even when its clause appears first.
    count = (
        not state
        and not electric
        and bool(keys & _COUNT_KEYS or lexical.asks_count(query) or _COUNT_ASK.search(query))
    )
    if count:
        matches = _quantity(query, keys)
    else:
        # "电流传感器" may activate a prefix-based current key while the
        # request is for the sensor model, not for a measured current.
        current = bool(
            any(u.endswith("a") for u in units)
            or _CURRENT_ASK.search(query)
            or keys & CURRENT_KEYS
            and not re.search(r"电流(?:传感器|检测器|芯片|模块)", query)
        )
        if not current and not electric and not re.search(r"(?<![低高])功耗|power consumption", query):
            return None
        matches = _electric(query, current, units)
    conditions = [re.compile(s, re.ASCII) for s in _STATES if re.search(s, query, re.ASCII)]
    state_label = re.compile(technical.CURRENT_STATES[state], re.ASCII) if state else None
    other_states = [
        re.compile(rx, re.ASCII)
        for key, rx in technical.CURRENT_STATES.items()
        if state and key != state
    ]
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
        # A long table can have hundreds of rows in other modes. Reject
        # obvious misses before parsing the individual cells. A label hit
        # still requires a matching reading in its own observation.
        if state_label and not state_label.search(
            fold(" ".join(row.get(k) or "" for k in ("heading", "table_header", "snippet")))
        ):
            return False
        for label, part in _observations(row, count=count):
            context = _SIDE.sub("每侧", lexical._reading(label))
            value = _SIDE.sub("每侧", lexical._reading(part))
            if not matches(context, value):
                continue
            evidence = context + " " + value
            if (
                all(pattern.search(evidence) for pattern in conditions)
                and not any(pattern.search(evidence) for pattern in other_states)
                and identifiers <= lexical._parts(evidence)
                and points <= technical.points(evidence)
                and ports <= technical.ports(evidence)
                and percentages <= technical._percentages(evidence)
                and all(lexical.in_count_scope(evidence, terms, ()) for terms in scopes)
            ):
                return True
        return False

    return supports


_JOIN = re.compile(r"各|分别|以及|[与和、]|\band\b", re.ASCII)
_EXTRA = (
    (r"噪[音声]|\bnoise\b", r"db(?:a|\(a\))?|分贝"),
    (r"转速|\brpm\b", r"rpm|转/分"),
)


def _companion(query, subject, unit):
    quantity = re.compile(lexical._NUMBER + r"\s*(?:" + unit + r")(?![a-z])")
    levels = technical._percentages(query)
    identifiers = {p for p in lexical._parts(query) if any(c.isdigit() for c in p)}

    def supports(row):
        for label, part in _observations(row, count=False):
            if not quantity.search(lexical._reading(part)):
                continue
            evidence = lexical._reading(label + " " + part)
            if (
                re.search(subject, evidence, re.ASCII)
                and levels <= technical._percentages(evidence)
                and identifiers <= lexical._parts(evidence)
            ):
                return True
        return False

    return supports


def missing_fields(ctx, result):
    """A component qualifier describes one reading, not two separate requests."""
    coverage = result.get("coverage", {})
    keys = set(ctx["keys"])
    if len(keys) < 2 or len(coverage.get("members", ())) != 1:
        return set()
    query = lexical._reading(ctx["rest"])
    if not _JOIN.search(query) and (
        (len(keys & CURRENT_KEYS) == 1 and keys - CURRENT_KEYS <= _COMPONENTS)
        or (keys == {"wifi", "bluetooth"} and "无线连接" in query)
    ):
        return set()
    return set(coverage.get("missing_attributes", {}).get(coverage["members"][0], ()))


_OPTIONAL = re.compile(
    r"外接|外置|外部|扩展|选配|另购|可选|不支持|不包含|不含|"
    r"\b(?:external|optional|expandable|expansion|unsupported|not included)\b",
    re.IGNORECASE | re.ASCII,
)


def _optional(row):
    # An add-on's capacity is not the specification of the primary board.
    return any(_OPTIONAL.search(row.get(k) or "") for k in ("heading", "table_header", "snippet"))


def _battery(key, query):
    def supports(row):
        if _optional(row):
            return False
        # A charging interval and a distinct mention of battery life in the
        # next clause cannot jointly establish runtime.
        for part in re.split("[，,。；;\n]", row["snippet"]):
            if key == "runtime":
                if (
                    _RUNNING.search(part)
                    and any(has_duration(cell) for cell in part.split("|"))
                    and technical.supports_runtime(query, part)
                ):
                    return True
            elif LABELS[key].search(part) and technical.has_capacity({"value": part}):
                return True
        return False

    return supports


_BYTES = re.compile(r"\d+(?:\.\d+)?\s*[kKMGT]i?B")
_MEMORY = {"flash", "psram", "sram", "ram"}
_FIELDS = re.compile(r"[|,，、。；;+\n]|\s+/\s+|\band\b|以及|[和与及]", re.IGNORECASE | re.ASCII)


def _memory(key):
    """A printed capacity must belong to its own column or explicitly labelled phrase."""
    label = LABELS[key]
    # Require a complete phrase in either order. An ambiguous "Flash 8 MB
    # PSRAM" must never use the same number in both directions.
    pair = re.compile(
        rf"(?i:{label.pattern})\s*[:：=为]?\s*{_BYTES.pattern}"
        rf"|(?:内置|板载)?\s*{_BYTES.pattern}\s*(?i:(?:of\s+)?(?:{label.pattern}))"
    )

    def supports(row):
        if _optional(row):
            return False
        if row.get("table_header"):
            headers, values = _cells(row["table_header"]), _cells(row["snippet"])
            if len(headers) == len(values) and any(
                label.fullmatch(h) and _BYTES.fullmatch(v) for h, v in zip(headers, values, strict=True)
            ):
                return True
        return any(pair.fullmatch(p.strip()) for p in _FIELDS.split(row["snippet"]))

    return supports


def _field_check(ctx, key):
    if key in {"runtime", "battery_capacity"}:
        return _battery(key, ctx["rest"])
    if key in _MEMORY:
        return _memory(key)
    if key not in _COUNT_KEYS:
        return None
    # Keep shared scopes and units, but do not require the voltage of a
    # separate current reading in a printed count.
    part = literal._count_query(ctx["rest"], ctx["keys"], key)
    if not part or any(u.endswith(("a", "w")) for u in _units(lexical._reading(part))):
        return None
    return validator({**ctx, "rest": part, "keys": [key]})


def _current_components(keys, query):
    # A processor requested in a separate clause does not qualify a
    # current. Preserve named components attached to the measurement.
    parts = [
        part
        for part in _FIELDS.split(query)
        if _CURRENT_ASK.search(part)
        or any(re.search(mode, part, re.ASCII) for mode in technical.CURRENT_STATES.values())
    ]
    return [
        key for key in keys if key in _COMPONENTS and any(QUESTIONS[key].search(part) for part in parts)
    ]


def requirements(ctx, *, missing=frozenset()):
    """Separate coordinated readings: each needs its own corroborating observation."""
    # Compile a predicate per gap, independent of fields already proved
    # locally. One unknown field still blocks promotion of the whole answer.
    checks = []
    primary = None
    if missing:
        fields = missing.difference(technical.CURRENT_STATES)
        checks = [_field_check(ctx, key) for key in ctx["keys"] if key in fields]
        if len(checks) != len(fields) or not all(checks):
            return []
        missing = missing.difference(fields)
        if not missing:
            return checks
    else:
        primary = validator(ctx)
        if not primary:
            return []
    query = lexical._reading(ctx["rest"])
    states = technical.paired_currents(query)
    if not (missing or states) and (not _JOIN.search(query) or not _CURRENT_ASK.search(query)):
        return [primary]
    modes = {
        key: rx
        for key, rx in technical.CURRENT_STATES.items()
        if key in states or not states and re.search(rx, query, re.ASCII)
    }
    # A whole-passage score cannot identify which of several fields it
    # supports. Bridge only gaps that have an explicit per-field predicate.
    if not missing.issubset(modes):
        return []
    if len(modes) > 1 or missing:
        components = _current_components(ctx["keys"], query) if missing else []
        for key, mode in modes.items():
            if missing and key not in missing:
                continue
            single = query
            for other in modes.values():
                if other != mode:
                    single = re.sub(other, "", single, flags=re.ASCII)
            keys = [key, *components] if missing else ctx["keys"]
            check = validator({**ctx, "rest": single, "keys": keys}, state=key)
            if not check:
                return [] if missing else [primary]
            checks.append(check)
    else:
        checks.append(primary)
    for subject, unit in _EXTRA:
        if re.search(subject, query, re.ASCII):
            checks.append(_companion(query, subject, unit))
    return checks
