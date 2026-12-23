"""Recognize whole field names, never substrings of a longer request."""

from __future__ import annotations

import re
from decimal import Decimal

from . import lexical, technical
from .parsers import PARSER_VERSION, _cells
from .parsers import _unit as _value_unit
from .parsers_facts import (
    _BUTTON_COUNT,
    _KEY_COUNT,
    _MIC_COUNT,
    LABELS,
    QUESTIONS,
    field_key,
    fold,
    requested_keys,
)

_PREFIX = re.compile(
    r"^(?:(?:请问|麻烦|请|帮我|帮忙|查一下|查下|查询|告诉我|它|这个产品|这个型号|的)\s*)+"
)
_TAIL = re.compile(
    r"(?:具体)?(?:分别)?(?:是多少|是什么|有哪些|有多少|多少|如何|怎么样|是啥|是几|是多大|多大)$"
)
_FORMAT = re.compile(r"(?:的)?(?:具体)?(?:数值|参数值|参数|规格)$")
_EXPLICIT = re.compile(r"(?:多少|几|单位[是为]?)\s*([a-zμµ\u3400-\u9fff]{1,6})\s*[?!。]*$")
_METRIC = re.compile(
    r"(?:电流|电压)(?:检测|测量|测试|采样|的|时|输入|输出){0,4}(分辨率|误差|精度|纹波|量程|灵敏度|偏差)"
)
_LIMITS = (("最大", r"最大|最高|上限|[≤<]"), ("最小", r"最小|最低|下限|[≥>]"))
_COMPONENTS = lexical._TOPICS | {
    "flash",
    "ram",
    "psram",
    "sram",
    "keyboard",
    "audio_codec",
    "rtc",
    "magnetometer",
    "pmic",
}
_CJK = r"[\u3400-\u9fff]"
_SPACE = re.compile(rf"\s+(?={_CJK})|(?<={_CJK})\s+")
_QUALIFIED = technical._MEASURED | {
    "gas_accuracy",
    "bus_address",
    "mode_current",
    "distance_error",
    "startup_time",
    "sensitivity",
    "sleep_current",
    "read_current",
    "radio_distance",
}


def _name(text):
    # A separator inside an ASCII identifier can change its meaning.
    return _SPACE.sub("", " ".join(fold(text).split()))


def _asked_label(bare):
    if (match := _EXPLICIT.search(bare)) and (_unit(match[1]) or incompatible_current(bare)):
        # The requested unit will be checked against the selected value.
        bare = bare[: match.start()] + "多少"
    return _TAIL.sub("", bare).rstrip()


def _variants(query):
    text = fold(query).strip(" ,。?!")
    bare = _PREFIX.sub("", text)
    yield _name(text)
    yield _name(bare)
    asked = _asked_label(bare)
    if asked != bare:
        yield _name(asked)
        yield _name(_FORMAT.sub("", asked))


def _unit(token):
    unit = lexical._normalize(token)
    if unit in lexical._SPOKEN_UNITS:
        return lexical._SPOKEN_UNITS[unit]
    return unit if lexical._LITERAL.fullmatch(unit) else None


_CURRENT_REQUEST = re.compile(
    r"(?:(?:在|用)?(?P<dc>DC\s*)?(?P<volts>\d+(?:\.\d+)?)\s*(?:[vV]|伏特?)"
    r"(?:供电)?[时下]?[，,]?的?)?"
    r"(?P<state>工作|待机)(?:状态|模式)?(?:时(?:候)?|下)?的?"
    r"(?P<current>电流)?(?:是|有|为|需要|要|消耗|吃|用|耗)?"
    r"(?:(?:多少|多大|几)(?P<unit>电流|毫安|微安|安|[mμµu]?[aA])?)?"
)
_CURRENT_POINT = re.compile(
    r"(?:(?P<dc>DC\s*)?(?P<volts>\d+(?:\.\d+)?)\s*V\s*[@/]\s*)?"
    r"\d+(?:\.\d+)?\s*(?P<unit>[mμµu]?A)"
)
_STATE_READING = re.compile(r"(工作|待机)(?:状态|模式|电流|功耗)?\s*[:：]\s*(.+)")
_OTHER_STATE = re.compile(
    r"(?:工作|待机|满载|空载|(?:联网|入网|唤醒|启动|上电|收发)峰值|"
    r"[^:：/；;]{1,24}(?:状态|模式|电流|功耗|断电|休眠|发射|播放))"
    r"\s*(?:[（(][^()（）:：]{1,36}[）)])?\s*[:：]"
)


def incompatible_current(text):
    """An ampere-hour request attached to current is not a second battery question."""
    if "电流" not in text:
        return False
    return re.fullmatch(
        r"(?:工作|待机|休眠|额定|最大|峰值)?(?:模式|状态)?(?:下|时)?的?电流"
        r"(?:是|有|为|用|需要)?(?:多少|几)?\s*(?:毫安时|安时|m?ah)",
        _PREFIX.sub("", _SPACE.sub("", fold(text).strip(" 。,?!"))),
    )


def _state_segment(value, state):
    """Keep a complete reading up to the next separately named operating state."""
    if value.count(state) != 1:
        return None
    segments = iter(technical._segments(value))
    in_other_state = False
    for raw in segments:
        part = raw.strip()
        if state not in part:
            if not in_other_state and not _OTHER_STATE.match(part):
                return None
            in_other_state = True
            continue
        point = _STATE_READING.fullmatch(part)
        if not point or point[1] != state:
            return None
        # A voltage, temperature or other bare continuation may refine
        # the requested state. An explicit sibling starts its own group.
        following = next(segments, None)
        if following is not None and not _OTHER_STATE.match(following.strip()):
            return None
        return point
    return None


def current_request(rest, keys):
    """Allow only a named state, optionally with one voltage and an output unit."""
    if len(rest) > 160 or not ("工作" in rest or "待机" in rest):
        return None
    text = _PREFIX.sub("", _SPACE.sub("", rest.strip(" 。，,?？!！")))
    ask = _CURRENT_REQUEST.fullmatch(text)
    if not ask or not (ask["current"] or ask["unit"]):
        return None
    key = "current" if ask["state"] == "工作" else "standby_current"
    if not keys or keys == [key]:
        return key, ask
    return None


def power_reading(db, rows, key, ask):
    """Find an explicit ampere reading under a power label. Never derive it from watts."""
    state = ask["state"]
    options = []
    for row in rows:
        label = row["attribute"]
        if label == state + "功耗" or label in {"功耗", "功耗测试"} and state in row["value"]:
            options.append(row)
        elif (
            row["key"] == key
            or label == "电流"
            or (
                state in label + (row["condition"] or "") + row["value"]
                and ("电流" in label or technical._CURRENT.search(row["value"]))
            )
        ):
            return None
    if len(options) != 1:
        return None
    (row,) = options
    if row["origin"] != "spec" or row["condition"]:
        return None
    # The parser can infer V from the leading voltage of a pair. Only
    # reinterpret that inferred unit, never a separate declared units column.
    cite = row["citation"]
    header = db.execute(
        "SELECT snippet FROM chunks WHERE asset_id=? AND line_start=? AND line_end=line_start",
        (cite["asset_id"], cite["header_line"]),
    ).fetchone()
    if not header or len(_cells(header[0])) != 2:
        return None
    value = segment = row["value"]
    if row["attribute"] != state + "功耗":
        part = _state_segment(value, state)
        if not part:
            return None
        segment, value = part[0], part[2]
    point = _CURRENT_POINT.fullmatch(value)
    if not point or (ask["dc"] and not point["dc"]):
        return None
    if ask["volts"] and (not point["volts"] or Decimal(ask["volts"]) != Decimal(point["volts"])):
        return None
    if ask["unit"] not in (None, "电流") and _unit(ask["unit"]) != _unit(point["unit"]):
        return None
    row.update(matched_key=key, unit=point["unit"])
    if segment != row["value"]:
        row["matched_condition"] = segment
    return row


def component_measures(q, keys):
    """Bind physical quantities to the component in each clause of a question."""
    topics = _COMPONENTS.intersection(keys)
    if not topics:
        return {}
    grouped = {}
    pending = set()
    for part in re.split(r"[、，,；;和与及&]|(?a:\band\b)", lexical._normalize(q)):
        names = {name for name in topics if QUESTIONS[name].search(part)}
        if not names:
            pending.clear()
            continue
        # A bare coordinated noun can share the following measurement.
        # A qualified noun such as "Flash 容量" has its own meaning.
        rest = part
        for name in sorted(names):
            rest = QUESTIONS[name].sub(" ", rest)
        rest = _PREFIX.sub("", rest.strip()).rstrip(" ?。!")
        if not rest:
            pending.update(names)
            continue
        rest = re.sub(r"(?:分别|各自)?(?:是什么|如何)$", "", rest).strip()
        units = lexical._requirements(rest)[0]
        if units:
            for name in names | pending:
                grouped.setdefault(name, []).append((rest, units))
        pending.clear()
    return grouped


_COUNTED = {
    "key_count": {"key_count", "keyboard", "buttons"},
    "microphone_count": {"microphone", "audio_codec"},
    "command_count": {"command_count"},
}
_NEXT_QUESTION = r"\band\b(?=\s+(?:what|how)\b)"


def _count_query(q, keys, key):
    # A standby current mentioned alongside a key count does not qualify
    # that count. Preserve introductory conditions that name no property.
    if len(keys) == 1:
        return q
    cues = {
        k: technical.TERMS[k][0]
        if k in technical.TERMS
        else QUESTIONS.get("microphone" if k == "microphone_count" else k)
        for k in keys
    }
    if re.search(_NEXT_QUESTION, q, re.ASCII | re.IGNORECASE):
        # Start at each interrogative so an introductory "at 5 V" stays
        # shared. A bare "and" may coordinate nouns under one condition.
        q = re.sub(r"(?ai:\b(what|how)\b)", r",\1", q)
    parts = re.split("[、，,;；和与及]", q)
    return " ".join(
        part
        for part in parts
        if (cues[key] and cues[key].search(part))
        or not any(c and c.search(part) for c in cues.values())
    )


def _count_supported(item, text, keys):
    if lexical.asks_count(text) and (
        not keys
        or (len(keys) == 1 and not set(keys) & _COUNTED.keys() and lexical._CONNECTOR.search(text))
    ):
        # A raw label can name the denominator ("per slot") or a component
        # attached to a port. Neither supplies the number of connectors.
        return lexical._fact_support(item, text, *lexical._requirements(text)) and not item.pop(
            "_ask_condition", False
        )
    name = item.get("matched_key", item["key"])
    key = next((k for k in keys if name in _COUNTED.get(k, ())), None)
    if key:
        text = _count_query(text, keys, key)
    elif not lexical._COUNT_FIELD.search(item["attribute"]):
        return True
    scopes, points = lexical.count_scopes(text)
    scoped = any(scopes) or bool(points)
    if key and _unit(item.get("unit") or ""):
        # A leading test voltage can supply the parser's unit hint. Retain
        # it in the verbatim reading, never as the unit of the count.
        if item["unit"] != _value_unit(item["value"]):
            return False
        item["unit"] = None
    # Qualifier and quantity must belong to the same original observation.
    label = lexical._normalize(item["attribute"] + " " + (item.get("condition") or ""))
    parts = re.split(r"[,，;；。、\n]|\s+/\s+", item["value"])
    require_integer = name in {"key_count", "command_count"} and re.search(r"\d", item["value"])
    if not scoped and not require_integer and len(parts) == 1:
        return True
    matched = set()
    supported = set()
    for part in parts:
        evidence = label + " " + lexical._reading(part)
        if key == "microphone_count":
            amount = _MIC_COUNT.search(part)
        elif key == "key_count":
            amount = _KEY_COUNT.search(part) or _BUTTON_COUNT.search(part)
            if name == "key_count" and not amount:
                amount = lexical._COUNT_VALUE.search(lexical._reading(part))
        else:
            amount = lexical._COUNT_VALUE.search(lexical._reading(part))
        if amount:
            for i, terms in enumerate(scopes):
                if lexical.in_count_scope(evidence, terms, points):
                    matched.add(part.strip())
                    supported.add(i)
    if len(matched) > 1 and len(scopes) == 1:
        # Multiple observations may be legitimate alternatives. Do not
        # promote the first number or assign parts of a total to every group.
        named = [lexical.count_scopes(lexical._reading(part)) for part in matched]
        if any(any(groups) or levels for groups, levels in named):
            item["_ask_condition"] = "count"
    if scoped and len(parts) > 1 and len(matched) == 1:
        item["matched_condition"] = matched.pop()
    return (not scoped and not require_integer) or len(supported) == len(scopes)


def reading_filter(q, keys):
    """Enforce explicit output units and the type of measurement on typed facts too."""
    if not q:
        return None
    count_query = (
        _PREFIX.sub("", lexical._normalize(q))
        if set(keys) & _COUNTED.keys()
        or lexical._COUNT_FIELD.search(q)
        or (not keys and lexical.asks_count(q))
        or lexical._CONNECTOR.search(q)
        else ""
    )
    if "supply" in keys:
        return (lambda item: _count_supported(item, count_query, keys)) if count_query else None
    metric = len(keys) <= 1 and _METRIC.search(q)
    suffix = len(keys) <= 1 and _EXPLICIT.search(fold(q))
    unit = suffix and _unit(suffix[1])
    # A test voltage in a V / mA pair cannot supply the current's unit.
    if (
        suffix
        and keys
        and keys[0] in technical.CURRENT_STATES
        and (incompatible_current(q) or (unit and unit not in {"a", "ma", "μa", "na"}))
    ):
        return lambda item: False
    qualified = len(keys) == 1 and keys[0] in {"voltage", "current", "standby_current", "sleep_current"}
    limits = [rx for bound, rx in _LIMITS if qualified and bound in q]
    # Component aliases choose a topic, not a physical quantity. Apply the
    # same dimensional check to facts even when a schematic shares the scope
    # and the single-page refinement cannot run.
    measures = component_measures(q, keys)
    if not (metric or unit or limits or measures or count_query):
        return None
    allowed = ()
    if unit:
        allowed = [unit] + [k for k, v in lexical._SPOKEN_UNITS.items() if v == unit]
    required = (
        re.compile(lexical._NUMBER + r"\s*(?:" + "|".join(map(re.escape, allowed)) + r")(?![a-z])")
        if unit
        else None
    )

    def supports(item):
        if count_query and not _count_supported(item, count_query, keys):
            return False
        actual = item.get("matched_condition") or item["value"]
        evidence = item["attribute"] + " " + actual + " " + (item["condition"] or "")
        # The general electrical value cannot answer questions about its
        # resolution, error, or other separate test result.
        if metric and metric[1] not in evidence:
            return False
        if not all(
            re.search(rx, evidence) or re.search(r"\d.{0,5}[~–至].{0,5}\d", actual) for rx in limits
        ):
            return False
        value = lexical._reading(actual + " " + (item["unit"] or ""))
        name = item.get("matched_key", item["key"])
        if name == "mcu" and "mcu" not in keys and "soc" in keys:
            name = "soc"
        for topic, units in measures.get(name, ()):
            if not lexical._technical(
                topic, lexical._normalize(item["attribute"]) + " " + value, units, exact_label=True
            ):
                return False
        return not required or bool(required.search(value))

    return supports


def _candidates(rest):
    names = list(dict.fromkeys(name for name in _variants(rest) if len(name) >= 2))
    yield from names
    # Prefer the label as typed before eliding an internal possessive.
    for name in names:
        if name.count("的") == 1 and re.search(rf"(?<=\S)的(?={_CJK})", name):
            yield name.replace("的", "")


def _electrical_load(table, part):
    """A named load rating may be electrical. Never reinterpret it as a mass."""
    name = _name(part)
    rows = table.get(name, ())
    if len(rows) != 1 or not name.endswith("负载能力"):
        return False
    text = rows[0]["value"]
    if re.search(
        r"承重|重量|负重|\d\s*(?:[km]?g\b|克|千克|公斤|牛顿|N\b)", text, re.IGNORECASE | re.ASCII
    ):
        return False
    return bool(
        re.search(
            r"(?<![a-z0-9_.])\d+(?:\.\d+)?\s*(?:[mμµu]?A\b|[mk]?W\b|VA\b|[毫千]?瓦|[毫微]?安培)",
            text,
            re.IGNORECASE | re.ASCII,
        )
    )


def _compound_key(db, scope, rest, keys):
    """Retain a whole printed compound, without reinterpreting it as one of its parts."""
    if not set(keys) <= {"sensitivity", "snr", "gas_accuracy"}:
        return None
    text = _TAIL.sub("", _PREFIX.sub("", fold(rest).strip(" ,。?!")))
    name = _name(text)
    wave = "灵敏度" in name and name.endswith(("波长", "波长典型值"))
    pair = "灵敏度" in name and name.endswith(("/信噪比", "与信噪比"))
    mixture = "gas_accuracy" in keys and "eco2" in name and re.search(r"与|和|/|、", name)
    if not (wave or pair or mixture):
        return None
    table = _labels(db, scope)
    if len(rows := table.get(name, ())) != 1 or _name(rows[0]["key"]) != name:
        return None
    # Only a literal, untyped heading. A peak wavelength is not a dB
    # reading and equivalent CO2 is not a direct CO2 measurement.
    value = fold(rows[0]["value"])
    if wave and not re.search(r"\d\s*(?:nm|μm|纳米|微米)", value):
        return None
    if pair and len(re.findall(r"\d\s*db", value)) < 2:
        return None
    if mixture and (
        "eco2" not in value
        or not set(re.findall(r"[a-z][a-z0-9]+", name)) <= set(re.findall(r"[a-z][a-z0-9]+", value))
    ):
        return None
    return _resolve(table, [name])


def _description(table, text, keys):
    """A request for the entire printed entry, without a quantity, unit or state."""
    bare = _PREFIX.sub("", fold(text).strip(" ,。?!"))
    match = re.fullmatch(r"(.+?)(?:是什么|是啥|有哪些)", bare)
    if not match:
        return None
    label = _name(match[1])
    entries = table.get(label, ())
    if len(entries) != 1 or _name(entries[0]["key"]) != label or entries[0]["condition"]:
        return None
    row = entries[0]
    value = fold(row["value"])
    if keys == ["connector"]:
        # A cable's gender and length may identify an option in the left
        # column. Only quote a printed per-piece mass; don't infer connector
        # specifications, or treat the length in the heading as a reading.
        if re.fullmatch(
            r"[\u3400-\u9fff]{2,16}线(?:材)?\d+(?:\.\d+)?\s*(?:[cm]?m|[厘毫]?米)", label
        ) and re.fullmatch(r"\d+(?:\.\d+)?\s*(?:[km]?g|[千毫]?克)\s*/\s*(?:pcs?|件|条|根|个)", value):
            return row["key"]
    elif (
        not keys
        and not row["unit"]
        and (lexical.resolution_grade(label, value) or lexical.count_options(label, row["value"]))
    ):
        # Preserve the original cell. A grade does not establish an exact
        # magnitude, and a list of capacities does not select a single state.
        return row["key"]
    return None


# These are whole requests for power input *methods*. Keep the full title in
# place so "which ports supply power to X" cannot become "which ports can X
# supply power to" after the product label is removed.
_INPUT_METHOD = re.compile(
    r"@的?(?:供电|取电)(?:方式|途径|接口)(?:都)?(?:是什么|有哪些|有哪几种)|"
    r"@(?:支持|有)?(?:哪些|什么|哪几种)(?:供电|取电)(?:方式|途径|接口)|"
    r"@(?:能|可以)?(?:从|由|通过|用)(?:哪些|什么|哪个)(?:接口|口|端口|方式)(?:供电|取电)|"
    r"@是?从哪里取电的?|给@供电(?:要|需要)用?什么接口|(?:如何|怎么|怎样)给@供电|"
    r"how (?:can|do|should) i (?:power|supply power to) @|how (?:can @ be|is @) powered|"
    r"where does @ (?:get|draw) (?:its )?power(?: from)?|"
    r"(?:what|which) power (?:sources?|inputs?|(?:input |supply )?options) "
    r"(?:does @ (?:support|accept)|are available for @)|"
    r"what are (?:the )?power (?:input |supply )?options (?:on|for) @|"
    r"(?:what|which) power (?:input )?(?:connectors?|ports?) are listed for @|"
    r"(?:what|which) (?:connectors?|ports?) "
    r"(?:(?:can )?(?:supply|supplies|provide|provides) power to|is used to power) @"
)
_POWER_PORT = re.compile(
    r"(?:扩展|[a-z][a-z0-9-]+)\s*(?:接口|端口)|焊盘|电源座|\b(?:usb|type[ ‐-]?c|grove|[a-z0-9]+-bus)\b",
    re.ASCII,
)


def _supply_method(table, question, asset):
    """Keep all the alternatives and their own ratings in a single printed row."""
    owner = _name(asset.get("product"))
    text = _PREFIX.sub("", _name(question).strip(" ?!.。"))
    if not owner or text.count(owner) != 1 or "/" in (asset.get("sku") or ""):
        return
    request = text.replace(owner, "@").replace("the @", "@")
    if not _INPUT_METHOD.fullmatch(request):
        return
    fields = table.keys() & {"供电方式", "供电接口", "电源供电方式", "输入电源", "电源输入"}
    if len(fields) != 1:
        return
    label = next(iter(fields))
    if len(rows := table[label]) != 1 or rows[0]["condition"] or _name(rows[0]["key"]) != label:
        return
    value = fold(rows[0]["value"])
    if re.search(
        r"未|禁|不|勿|暂无|无电池|输出|待定|参见|另见|取决于|\b(?:not|without|output)\b", value
    ):
        return
    # A voltage alone cannot identify a source. A battery is a source,
    # but does not name a connector.
    if not _POWER_PORT.search(value) and (
        re.search(r"口|\b(?:ports?|connectors?)\b", request)
        or not re.search(r"电池|电源适配器|\bpoe\b", value, re.ASCII)
    ):
        return
    return _resolve(table, [label])


def key(db, scope, rest, keys, *, question=""):
    """Resolve a single literal field on one authorized page, with no extra conditions.

    A printed field can describe a material or a component without containing
    digits, even when a user appends 是多少. A quantity, unit, version, or
    mode outside the field prevents this shortcut. Reuse the usual resolver
    for conflicting observations, ambiguous conditions and measured quantities.
    """
    if len(scope) != 1 or not rest.strip() or len(rest) > 160 or technical.tare(rest):
        return None
    if set(keys) == {"payload"}:
        # Only strip a neutral question ending. In particular retain any
        # explicit quantity or required unit so it cannot match the label.
        label = _TAIL.sub("", _PREFIX.sub("", fold(rest).strip(" ,。?!")))
        table = _labels(db, scope)
        return _resolve(table, [_name(label)]) if _electrical_load(table, label) else None
    if keys == ["connector"]:
        return _description(_labels(db, scope), rest, keys)
    if set(keys) & _QUALIFIED:
        return _compound_key(db, scope, rest, keys)
    wanted = dict.fromkeys(_candidates(rest))
    if not wanted:
        return None
    table = _labels(db, scope)
    # An unqualified range has no intrinsic unit. Only specialize it when
    # the page has a unique range label, then require the normal mass check.
    if not keys and re.fullmatch(
        r"(?:的\s*)?(?:测量范围|量程)(?:是多少|多大)?|(?:what is the )?measurement range(?: of(?: the)?)?",
        fold(rest).strip(" ?。!"),
    ):
        ranges = [label for label in table if re.search(r"范围|量程|range", label)]
        if len(ranges) == 1 and technical.TERMS["weighing_capacity"][1].fullmatch(ranges[0]):
            return "weighing_capacity"
    if not keys and (described := _description(table, rest, keys)):
        return described
    if not keys and question and len(question) <= 200 and not wanted.keys() & table.keys():
        if supplied := _supply_method(table, question, next(iter(scope.values()))):
            return supplied
        # Product names are removed during scoping. Some printed labels
        # repeat the name. Only restore it if the entire label is present.
        owner = fold(next(iter(scope.values())).get("product"))
        text = _TAIL.sub("", _PREFIX.sub("", fold(question).strip(" ,。?!")))
        if owner and text.startswith(owner):
            label = re.sub(r"^" + re.escape(owner) + r"\s*的\s*", "", text, count=1)
            if label.startswith(owner):
                wanted[_name(label)] = None
    return _resolve(table, wanted)


def _labels(db, scope):
    sid, asset = next(iter(scope.items()))
    if asset["collection"] != "products-docs" or not asset.get("product"):
        return {}
    rows = db.execute(
        """SELECT f.attribute,f.key,f.value,f.unit,f.condition FROM facts f JOIN extracted e USING(asset_id)
           WHERE f.asset_id=? AND e.parser=? AND f.origin='spec' LIMIT ?""",
        (sid, PARSER_VERSION, lexical._MAX_FACTS + 1),
    ).fetchall()
    if len(rows) > lexical._MAX_FACTS:
        return {}
    table = {}
    for row in rows:
        label = _name(row["attribute"])
        key = field_key(row["key"], label)
        if key != row["key"]:
            row = {**row, "key": key}
        table.setdefault(label, []).append(row)
    return table


def names_printed_field(db, page, text):
    """Check routing only. Fact extraction and conflict checks stay with the normal resolver."""
    if not text.strip() or len(text) > 200:
        return False
    table = _labels(db, {page["asset_id"]: page})
    if not table:
        return False
    if any(label in table for label in _variants(text)):
        return True
    # Accept only complete clauses that all name columns on this same page.
    parts = _QUESTION_BREAK.split(fold(text).strip(" ,。?!"))
    if len(parts) == 1:
        parts = _JOIN.split(parts[0])
    return 2 <= len(parts) <= 4 and all(
        any(label in table for label in _variants(part)) for part in parts
    )


def _resolve(table, wanted):
    for label in wanted:
        if label not in table:
            continue
        if len(table[label]) != 1:
            return None
        (row,) = table[label]
        # In a named field, the head noun determines the dimension. E.g.
        # 功率检测芯片 asks for a chip, not its power rating in watts.
        attribute = lexical._normalize(row["attribute"])
        units, _ = lexical._requirements(attribute)
        # The label can supply the subject of a compound, never its number.
        value = (
            re.sub(r"\d", "", attribute)
            + " "
            + lexical._reading(row["value"] + " " + (row["unit"] or ""))
        )
        # 波特率 names the unit itself. Accept a bare positive integer in
        # that column only, without changing the printed value or its unit.
        bare_baud = (
            len(units) == 1
            and attribute.endswith("波特率")
            and not row["unit"]
            and re.fullmatch(r"[1-9][0-9]*", row["value"].strip())
        )
        # Pulse widths and servo deadbands can be printed as durations.
        # This exception applies only to a time reading in that column.
        # A specific unit in the question still passes through reading_filter.
        timed_width = (
            len(units) == 1
            and attribute.endswith(("脉冲宽度", "死区宽度"))
            and re.fullmatch(
                lexical._NUMBER + r"\s*(?:[mμn]?s|[毫微纳]?秒)",
                lexical._reading(row["value"] + " " + (row["unit"] or "")).strip(),
            )
        )
        # Image transfer can be specified as a frame rate, whereas a bus
        # transfer or an explicit bit rate still requires the data rate.
        frames = len(units) == 1 and lexical.frame_rate(
            attribute, lexical._reading(row["value"] + " " + (row["unit"] or ""))
        )
        if not (bare_baud or timed_width or frames) and not all(unit.search(value) for unit in units):
            return None
        parts = list(lexical._measurements(row["value"]))
        # A list of mode names (有源… / 无源…) is itself the requested
        # answer. Keep the state checks for any alternative readings.
        modes = attribute.endswith("模式") and all(re.fullmatch(r"[\u3400-\u9fff]+", p) for p in parts)
        if not modes and len(parts) > 1 and lexical._switch_states(parts, "") is not None:
            return None
        return row["key"]
    return None


_JOIN = re.compile(r"\s*(?:和|以及|及|与|、|&|\band\b)\s*", re.ASCII)
_PLAIN_NAME = re.compile(r"[\u3400-\u9fff]{2,24}")
_ENGLISH_NAME = re.compile(r"[a-z]+(?: [a-z]+){0,3}")
_QUESTION_BREAK = re.compile(r"[,;。?]+\s*(?:and\b)?|" + _NEXT_QUESTION, re.ASCII)
_QUESTION_START = re.compile(r"^(?:what(?:['’]s| is| are)|(?:what|how) about)\s+(?:the\s+)?")


def _questions(text):
    """Require an independent interrogative in each clause, not a shared qualifier."""
    clauses = _QUESTION_BREAK.split(text)
    if not 2 <= len(clauses) <= 4:
        return []
    parts = []
    for clause in clauses:
        bare = _PREFIX.sub("", clause.strip())
        # Keep the unit-bearing question for the usual per-field reading filter.
        query = _QUESTION_START.sub("", bare).removesuffix("呢").rstrip()
        if parts and bare.endswith("呢"):
            query = re.sub(r"^(?:那|还有)\s*", "", query)
        label = _asked_label(query)
        if not label or label == bare:
            return []
        if current := current_request(query, []):
            # Only this strict grammar may remove an operating point from
            # a label. The original question still has to match the reading.
            label = current[1]["state"] + "电流"
        parts.append((label, query))
    return parts


def _parts(text, table):
    """Keep conjunctions within a printed compound such as 电源及通信总线隔离芯片."""
    joins = list(_JOIN.finditer(text))
    if len(joins) > 6:
        return []
    parts = []
    while joins:
        if _name(text) in table:
            break
        split = next((j for j in reversed(joins) if _name(text[: j.start()]) in table), joins[0])
        parts.append(text[: split.start()])
        text = text[split.end() :]
        joins = list(_JOIN.finditer(text))
    return [*parts, text]


def coordinated(db, scope, rest, keys, unknown):
    """Bind whole, independently printed labels on the same authorized page.

    A familiar word inside a label (电池 in 电池接口) cannot stand in for
    the field. Keep the normal resolver for shared nouns, aliases, qualifiers
    and conflict checking. Never infer a missing value from the other label.
    """
    if len(scope) != 1 or len(rest) > 200:
        return None
    text = _PREFIX.sub("", fold(rest).strip(" ,。?!"))
    pairs = _questions(text)
    independent = bool(pairs)
    if not independent and (not _JOIN.search(text) or technical.paired_currents(text)):
        return None
    text = re.sub(r"^what are (?:the )?", "", text)
    explicit = bool(re.search(r"分别(?:是什么|是多少|有哪些)$", text))
    table = _labels(db, scope)
    if not table:
        return None
    if not independent:
        parts = _parts(_TAIL.sub("", text).strip(), table)
        if not 2 <= len(parts) <= 4 or any(not p or _EXPLICIT.search(p) for p in parts):
            return None
        pairs = [(part, part) for part in parts]
    found, missing = {}, []
    printed_terms = set()
    for part, query in pairs:
        terms = technical.properties(part, requested_keys(part, ""))
        candidates = list(_candidates(part))
        alias = LABELS.get(terms[0]) if independent and len(terms) == 1 and not unknown else None
        canonical = terms[0] if alias and alias.fullmatch(part) and terms[0] != "display" else None
        if canonical:
            # Retain a complete translated name such as "battery capacity"
            # but never match "battery connector" through the word "battery".
            # Display labels admit arbitrary prefixes, including model names.
            candidates.extend(k for k, rows in table.items() if rows[0]["key"] == canonical)
        if name := _resolve(table, candidates):
            # Always run the normal per-field qualification checks for
            # operating points, sensitivity, addresses and similar quantities.
            qualified = {
                term
                for term in terms
                if term in technical.TERMS and technical.TERMS[term][1].fullmatch(part)
            }
            electrical = set(terms) == {"payload"} and _electrical_load(table, part)
            if qualified and not electrical:
                if len(qualified) != 1:
                    return None
                (name,) = qualified
            elif not electrical and set(terms) & _QUALIFIED:
                return None
            if name in found and not (independent and found[name] == query):
                return None
            found[name] = query
            printed_terms.update(terms)
        elif independent and any(len(table.get(c, ())) > 1 for c in candidates):
            # Conflicting observations still belong to the normal resolver.
            return None
        elif not unknown and (
            (explicit and not terms and _PLAIN_NAME.fullmatch(part))
            or (independent and (_PLAIN_NAME.fullmatch(part) or _ENGLISH_NAME.fullmatch(part)))
        ):
            # An explicit list can include a field with no usable observation.
            # Do not try to look it up again via a looser substring match.
            missing.append(canonical or part)
        else:
            return None
    if not found:
        # A printed label can fail its unit check (e.g. the frequency
        # column only lists band names). Do not let the empty-key
        # fallback treat that same row as an answer to both questions.
        if independent and not keys and any(_name(part) in table for part in missing):
            return {}, missing
        return None
    # A nested keyword in a fully matched label does not request a third
    # value (e.g. the battery capacity inside "battery connector"). Preserve
    # the fallback for terms that only exist across a clause boundary.
    if not independent and missing and not set(keys).issubset(printed_terms.union(found)):
        return None
    if not independent and not missing and not unknown and set(found) == set(keys):
        return None
    if (
        independent
        and missing
        and set(found).union(missing) == set(keys)
        and not any(rows[0]["key"] in missing for rows in table.values())
        and not any(_EXPLICIT.search(q) for _, q in pairs)
    ):
        # Preserve recovery for absent typed fields. A printed reading that
        # failed validation must not be retried through its broader keyword.
        return None
    return found, missing
