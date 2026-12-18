"""Recognize whole field names, never substrings of a longer request."""

from __future__ import annotations

import re

from . import lexical, technical
from .parsers import PARSER_VERSION
from .parsers_facts import QUESTIONS, fold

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


def _variants(query):
    text = fold(query).strip(" ,。?!")
    bare = _PREFIX.sub("", text)
    yield _name(text)
    yield _name(bare)
    if (match := _EXPLICIT.search(bare)) and _unit(match[1]):
        # The requested unit will be checked against the selected value.
        bare = bare[: match.start()] + "多少"
    asked = _TAIL.sub("", bare).rstrip()
    if asked != bare:
        yield _name(asked)
        yield _name(_FORMAT.sub("", asked))


def _unit(token):
    unit = lexical._normalize(token)
    if unit in lexical._SPOKEN_UNITS:
        return lexical._SPOKEN_UNITS[unit]
    return unit if lexical._LITERAL.fullmatch(unit) else None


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


def reading_filter(q, keys):
    """Enforce explicit output units and the type of measurement on typed facts too."""
    if not q or "supply" in keys:
        return None
    metric = len(keys) <= 1 and _METRIC.search(q)
    suffix = len(keys) <= 1 and _EXPLICIT.search(fold(q))
    unit = suffix and _unit(suffix[1])
    qualified = len(keys) == 1 and keys[0] in {"voltage", "current", "standby_current", "sleep_current"}
    limits = [rx for bound, rx in _LIMITS if qualified and bound in q]
    # Component aliases choose a topic, not a physical quantity. Apply the
    # same dimensional check to facts even when a schematic shares the scope
    # and the single-page refinement cannot run.
    measures = component_measures(q, keys)
    if not (metric or unit or limits or measures):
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


def key(db, scope, rest, keys):
    """Resolve a single literal field on one authorized page, with no extra conditions.

    A printed field can describe a material or a component without containing
    digits, even when a user appends 是多少. A quantity, unit, version, or
    mode outside the field prevents this shortcut. Reuse the usual resolver
    for conflicting observations, ambiguous conditions and measured quantities.
    """
    if len(scope) != 1 or not rest.strip() or len(rest) > 160 or technical.tare(rest):
        return None
    sid, asset = next(iter(scope.items()))
    if asset["collection"] != "products-docs" or not asset.get("product"):
        return None
    if set(keys) & _QUALIFIED:
        return None
    wanted = dict.fromkeys(_candidates(rest))
    if not wanted:
        return None
    rows = db.execute(
        """SELECT f.attribute,f.key,f.value,f.unit FROM facts f JOIN extracted e USING(asset_id)
           WHERE f.asset_id=? AND e.parser=? AND f.origin='spec' LIMIT ?""",
        (sid, PARSER_VERSION, lexical._MAX_FACTS + 1),
    ).fetchall()
    if len(rows) > lexical._MAX_FACTS:
        return None
    table = {}
    for row in rows:
        label = _name(row["attribute"])
        if label in wanted:
            table.setdefault(label, []).append(row)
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
        if not all(unit.search(value) for unit in units):
            return None
        parts = list(lexical._measurements(row["value"]))
        if len(parts) > 1 and lexical._switch_states(parts, "") is not None:
            return None
        return row["key"]
    return None
