"""Read explicit pin maps from one cited fact at a time.

A connector's population mark is independent of its electrical connections.
In particular, neither a nearby component, the evidence locator, nor another
pin in the same block is evidence for a proposed connection.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .parsers_facts import fold

if TYPE_CHECKING:
    from .schematic_evidence import Row


_FLAGS = re.ASCII | re.IGNORECASE
# Keep three-digit M/S codes for the SKU matcher. A controller suffix (-S3)
# or a version number is not a switch reference.
REFERENCE = re.compile(
    r"(?<!esp32[-‐‑–_ ])\b(?:(?:U|UE|IC|R|C|Q|D|J|K|L|X|SW|FB|LED|MK|CN|JP|TP|P|F|LCD|CTP|USB)\d{1,3}"
    r"|(?<![-.])[MS]\d{1,2}(?!-[a-z]))\b",
    _FLAGS,
)
_PIN = re.compile(
    r"引脚|管脚|针脚|脚位|脚号|几(?:号)?脚|哪(?:个|一|几|号)?脚|\bpins?\d*\b(?!\.\d)|\bpinout\b", _FLAGS
)
_LIST = r"\d{1,4}(?:\s*(?:[,、/和与及&]|以及|and)\s*第?\s*\d{1,4})*"
_NUMBERED = re.compile(
    rf"(?:(?:\bpins?|引脚|管脚|针脚|脚号|脚)\s*#?\s*({_LIST})(?![a-z0-9]|\.\d)"
    rf"|(?<![a-z0-9.])第?\s*({_LIST})\s*(?:号|个)?\s*(?:脚|引脚|管脚|针脚|针))",
    _FLAGS,
)
_TERMS = re.compile(
    r"(?<![a-z0-9_])(?:[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*[+-]?|[+-]?\d+(?:\.\d+)?v\d*)(?![a-z0-9_])",
    _FLAGS,
)
_STOP = re.compile(
    r"THE|OF|AND|WHICH|WHAT|IS|ARE|AT|TO|FOR|AN|THIS|ON|ITS|WHERE|FROM|PIN|PINS|PINOUT|"
    r"CONNECTED|CONNECTS|CONNECT|WIRE|WIRED|MAPPED|MAP|SIGNAL|NET|NUMBER|NUMBERS|SCHEMATIC|"
    r"DRAWING|RESPECTIVELY|DOES|GO|GPIO|MCU",
    _FLAGS,
)
_ASSIGN = re.compile(r"pin([1-9]\d{0,3})(_name)?", _FLAGS)
_UNKNOWN = re.compile(
    r"^(?:null|true|false|n/?a|tbd|unknown|[-?]+)$|未标|未知|待核|待确认|不确定|暂定", _FLAGS
)
_NC = re.compile(r"\bNC\b|\bN\.C\b\.?|未(?:连[接通]?|接)|悬空|unconnected|not connected", _FLAGS)
_POPULATION_QUESTION = re.compile(
    r"实装|贴装|量产|是否装|实际装|装配|是否焊|装了|焊了|\b(?:populated|fitted|installed)\b", _FLAGS
)
_UNSUPPORTED = re.compile(
    r"实测|电流|电压|功率|驱动能力|上拉|下拉|分流|"
    r"电阻|有效电平|高电平|低电平|复用功能|\b(?:voltage|current|resistor|measured)\b",
    _FLAGS,
)
# Pin queries allow 1/2/3 and explicit lists. A partial parse of an unsupported
# range (or a different unexplained number) must never produce a positive hit.
_ORPHAN_NUMBER = re.compile(r"(?<![a-z0-9_])\d+(?![a-z0-9_])", _FLAGS)

_BOARD = re.compile(r"底座|主板|扩展板|拓展板|小板")
_WIRE = re.compile(
    r"接到|连接|接哪|接什么|接的|接至|接在|对应|网络|\b(?:connects?|connected|net)\b", _FLAGS
)


_ORDINAL = re.compile(r"第([一二三四五六七八九十]{1,3})(?=\s*(?:个|号)?(?:脚|引脚|管脚|针))")


def _ordinal(m):
    # Only explicit ordinals, leaving "哪一脚" untouched.
    digits = "零一二三四五六七八九"
    first, separator, last = m[1].partition("十")
    if separator and len(first) <= 1 and len(last) <= 1 and last != "十":
        return "第" + str(10 * digits.index(first or "一") + digits.index(last or "零"))
    if len(first) == 1 and not separator:
        return "第" + str(digits.index(first))
    return m[0]


# S and M also occur in model families, brands, threads and lens mounts.
# Admit these short tokens as designators only with local electrical context.
_SHORT = re.compile(r"(?<![-.])\b[MS]\d{1,2}\b(?!-[a-z])", _FLAGS)
_FOLLOWING = re.compile(
    r"\s*(?:[.-]\d+\b|(?:上的?|的|是|有|是什么|是什么样的)?\s*"
    r"(?:第|哪|几|\d+\s*(?:号)?脚|引脚|管脚|针脚|脚位|脚号|"
    r"型号|料号|位号|芯片|开关|主控|按键|器件|NC\b|电源|焊盘|"
    r"(?:rx|tx|gpio\d*|pins?\d*|pinout|part|model|connected)\b|"
    r"[a-z]+[a-z0-9_+-]*_[a-z0-9_]+|接(?:的|在|什么|哪|到)|"
    r"是\s*[a-z]+[a-z0-9_-]*\d+[a-z0-9_-]*\b))",
    _FLAGS,
)
_PRECEDING = re.compile(
    r"(?:位号|图中|器件|开关|按键|主控|引脚|管脚|脚|\bpins?\s+(?:on|of)|\bref)\s*$", _FLAGS
)


def query_text(q):
    def keep(m):
        before, after = q[: m.start()], q[m.end() :]
        if re.match(r"\s*(?:、|和|与|/|及|,|以及|and\b)\s*[a-z]+\d+\b", after, _FLAGS):
            return m[0]
        if re.match(r"\s*的?\s*(?:作用|功能|用途)", after) and re.search(
            r"\b[a-z]+\d+\s*(?:、|和|与|及|,|以及|and)\s*$", before, _FLAGS
        ):
            return m[0]
        if _FOLLOWING.match(after) or _PRECEDING.search(before):
            return m[0]
        if not after.strip(" ?？。，") and re.search(r"原理图|schematic", before, _FLAGS):
            return m[0]
        return " "

    # A reverse lookup must never lose its owner and match another device.
    text = q if interested(q) else _SHORT.sub(keep, q)
    # A count ("6 个引脚") has no ordinal. Preserve "第 6 个引脚".
    return re.sub(
        rf"(?:第\s*{_LIST}|\d+)\s*个(?=\s*(?:引脚|针脚|管脚|脚))",
        lambda m: m[0] if m[0].startswith("第") else " ",
        text,
    )


def has_number(q):
    return bool(_NUMBERED.search(_ORDINAL.sub(_ordinal, _separate_pins(fold(q)))))


def interested(q):
    return bool(_NUMBERED.search(q) or _PIN.search(q) or _ORDINAL.search(q))


@dataclass(frozen=True)
class Pin:
    number: int
    value: str
    name: str = ""

    def accepts(self, label):
        if label == "NC":
            return bool(_NC.fullmatch(self.value))
        if _NC.search(self.value) or re.search(
            r"unused|不接|不用|未使用|可选|未用", self.value, _FLAGS
        ):
            return False
        # No normalization of units, voltages, version suffixes, or GPIO numbers.
        # Preserve the complete value and all qualifications in the returned quote.
        return (
            label == self.name.upper()
            or label == self.value.upper()
            or bool(
                re.search(
                    r"(?<![a-z0-9_.+-])" + re.escape(label) + r"(?![a-z0-9_.+-])", self.value, _FLAGS
                )
            )
        )

    def project(self):
        result = {"pin": self.number, "value": self.value}
        if self.name:
            result["name"] = self.name
        return result


@dataclass(frozen=True)
class Map:
    row: Row
    reference: str
    pins: tuple[Pin, ...]
    population: bool


def _record(row):
    if row.ref or "- 参数与网络：" not in row.snippet:
        return None
    statement, _, attrs = row.snippet.partition("- 参数与网络：")
    attrs = attrs.partition("\n")[0].strip()
    if not (attrs.startswith("`") and attrs.endswith("`")):
        return None
    fields = {}
    for field in attrs[1:-1].split("`；`"):
        key, sep, value = field.partition("=")
        if not sep or key in fields or "`" in key + value:
            return None
        fields[key] = value
    # Explicit reference is preferred. Existing documents also identify
    # a single owner at the start of the title or the first sentence.
    ref = fields.get("reference", "").upper()
    if ref and not REFERENCE.fullmatch(ref):
        return None
    heading, _, body = statement.partition("\n")
    for part in (heading.removeprefix("### "), body.strip()):
        first = REFERENCE.match(part)
        if not first:
            continue
        if ref and first[0].upper() != ref:
            return None
        if re.match(r"\s*(?:/|、|和|与|,|，)\s*[A-Z]+\d+\b", part[first.end() :], _FLAGS):
            return None
        ref = first[0].upper()
    if not ref:
        return None
    return ref, fields, statement


def _read(row, mark):
    record = _record(row)
    if not record:
        return None
    ref, fields, statement = record
    pins = []
    for key, value in fields.items():
        m = _ASSIGN.fullmatch(key)
        if not m or m[2] or not key.islower():
            continue
        name = fields.get(key + "_name", "")
        if not value.strip() or _UNKNOWN.search(value) or _UNKNOWN.search(name):
            continue
        pins.append(Pin(int(m[1]), value, name))
    if not pins:
        return None
    # A typed map must agree with explicit assignments printed in the same
    # statement. Do not interpret lists of nets by position.
    for number, label in re.findall(r"\bpin(\d+)\s*=\s*([-.+a-z0-9_]+)", statement, _FLAGS):
        if any(p.number == int(number) and not p.accepts(label.upper()) for p in pins):
            return None
    marked = bool(
        mark.search(fields.get("assembly", ""))
        or re.search(
            r"/NC\b|(?:器件|接口|连接器)(?:位号)?(?:上|处)?(?:标注|标为|标记为)\s*\bNC\b|\b(?:DNP|DNI|DNE)\b|未贴装|不装配",
            statement,
            _FLAGS,
        )
    )
    return Map(row, ref, tuple(sorted(pins, key=lambda p: p.number)), marked)


def _signals(text):
    # Keep IN as an IC terminal name, but exclude the English preposition.
    text = re.sub(r"\bin\s+the\b", " ", text, flags=_FLAGS)
    labels = [s.upper() for s in _TERMS.findall(text) if not _STOP.fullmatch(s)]
    if re.search("未连接|未接|悬空|空脚|未连通", text):
        labels.append("NC")
    if "接地" in text:
        labels.append("GND")
    return labels


def _select(pins, numbers, labels):
    if numbers:
        named = {p.number: p for p in pins}
        if any(n not in named for n in numbers):
            return ()
        selected = tuple(named[n] for n in numbers)
        if not labels:
            return selected
        if len(selected) == 1:
            ok = all(selected[0].accepts(label) for label in labels)
        elif len(labels) == 1:
            ok = all(p.accepts(labels[0]) for p in selected)
        else:
            ok = len(selected) == len(labels) and all(
                p.accepts(label) for p, label in zip(selected, labels, strict=True)
            )
        return selected if ok else ()
    if not labels:
        return pins
    selected = []
    for label in labels:
        related = [p for p in pins if p.accepts(label)]
        if not related:
            return ()
        selected.extend(related)
    return tuple(dict.fromkeys(selected))


def _separate_pins(q):
    # Normalize J4.2 or J4-2 without changing named destinations such as U2.VOUT.
    return re.sub(
        r"\b([a-z]+\d+)[.-](\d{1,4})\b",
        lambda m: f"{m[1]} pin{m[2]}" if REFERENCE.fullmatch(m[1]) else m[0],
        q,
        flags=_FLAGS,
    )


# A typed electrical attribute can answer a question about the corresponding
# terminal or network, but cannot establish a pin number or measured value.
_FIELDS = {
    "输入": "input",
    "输出": "output",
    "供电": "supply",
    "使能": "enable",
    "时钟": "clock",
    "复位": "reset",
    "中断": "interrupt",
    "片选": "chip_select",
    "反馈": "feedback",
    "保护网络": "protected_nets",
}
_FIELD = re.compile("|".join(_FIELDS))


def _terminals(rows, refs, text, labels, mark, unknown, role):
    keys = [_FIELDS[v] for v in _FIELD.findall(text)]
    if not keys or not refs or not re.search(r"网络|信号|接到|接在|接的|接哪|接什么|连接", text):
        return None
    if len(set(refs)) != 1 or len(keys) != 1 or len(labels) > 1:
        return []
    result = []
    board = _BOARD.search(text)
    for row in rows:
        if board and board[0] not in row.snippet or role and not role.search(row.snippet):
            continue
        if unknown.search(row.snippet) or mark.search(row.snippet):
            continue
        record = _record(row)
        if not record:
            continue
        ref, fields, _ = record
        # Do not infer an owner from the first chip mentioned in a narrative
        # spanning several regulators, connectors, or sensor interfaces.
        if ref != refs[0] or "reference" not in fields:
            continue
        value = fields.get(keys[0])
        if value and not _UNKNOWN.search(value):
            result.append((Map(row, ref, (), False), value.upper()))
    if labels and not any(labels[0] == v for _, v in result):
        return []
    return [(item, ()) for item, _ in result]


def lookup(rows, q, mark, unknown, role):
    """None preserves general retrieval. An empty answer blocks a weaker guess."""
    q = _ORDINAL.sub(_ordinal, _separate_pins(fold(q)))
    numbered = list(_NUMBERED.finditer(q))
    # Keep a destination like U2.VOUT intact, not a second connector.
    owners = [m for m in REFERENCE.finditer(q) if not re.match(r"\.[a-z]", q[m.end() :], _FLAGS)]
    refs = [m[0].upper() for m in owners]
    if refs and _POPULATION_QUESTION.search(q):
        return []
    if not (numbered or _PIN.search(q) or refs and _WIRE.search(q)):
        return None
    remaining = q
    for m in reversed(owners):
        remaining = remaining[: m.start()] + " " + remaining[m.end() :]
    remaining = _NUMBERED.sub(" ", remaining)
    numbers = [int(n) for m in numbered for n in re.findall(r"\d+", m[0])]
    labels = _signals(remaining)
    if not (refs or numbers or labels):
        return None
    gpio = bool(re.search(r"\bgpio\b", q, _FLAGS))
    if not numbered and not _PIN.search(q) and not _UNSUPPORTED.search(q):
        fields = _terminals(rows, refs, q, labels, mark, unknown, role)
        if fields is not None:
            return fields
        if not labels and not gpio:
            return [] if _ORPHAN_NUMBER.search(remaining) else None
    strict = bool(numbers or refs)
    if _UNSUPPORTED.search(q) and not numbers:
        return None
    if (
        len(set(refs)) > 1
        or len(set(numbers)) != len(numbers)
        or _UNSUPPORTED.search(q)
        or _ORPHAN_NUMBER.search(_TERMS.sub("", remaining))
    ):
        return [] if strict else None
    maps = [item for r in rows if not unknown.search(r.snippet) and (item := _read(r, mark))]
    if not maps and not numbers:
        return [] if refs and ("NC" in labels or _PIN.search(q) and "IN" in labels) else None
    board = _BOARD.search(q)
    eligible = []
    for item in maps:
        if refs and item.reference != refs[0]:
            continue
        if board and board[0] not in item.row.snippet:
            continue
        if role and not role.search(item.row.snippet):
            continue
        if not refs and numbers and not labels:
            continue
        eligible.append(item)
    results = []
    for item in eligible:
        pins = _select(item.pins, numbers, labels)
        if gpio:
            ports = tuple(
                p for p in pins if re.search(r"\bg(?:pio)?\d+\b", p.value + " " + p.name, _FLAGS)
            )
            if (numbers or labels) and len(ports) != len(pins):
                continue
            pins = ports
        if pins:
            results.append((item, pins))
    if not results:
        return [] if strict else None
    # A proposed signal must not select just the convenient side of a
    # contradictory second drawing. The caller reports multiple maps as ambiguous.
    chosen = {(m.reference, p.number): p for m, pins in results for p in pins}
    included = {m.row.first for m, _ in results}
    for other in eligible:
        if other.row.first not in included:
            inconsistent = tuple(
                p for p in other.pins if chosen.get((other.reference, p.number), p) != p
            )
            if inconsistent:
                results.append((other, inconsistent))
    return results
