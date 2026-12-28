"""Read component rows and signal relationships anchored to a cited sheet.

A description is a reading of the drawing, not a production BOM. Bind the
owner, edition, component role and reference before scoring a passage. The
source hashes cover the cited drawing; downloading it requires a separate
file grant. Neither the keyword list nor a pending review is a fact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import catalog, drawing_pdf, knowledge, parsers, schematic_pins
from .files import _evidence_page, by_collection
from .parsers_facts import fold

COLLECTION = "schematic-desc"
_FLAGS = re.ASCII | re.IGNORECASE
_REF = schematic_pins.REFERENCE
_SKU = re.compile(r"\b[ACMKSU]\d{3}(?:-[A-Z0-9]+)*\b", _FLAGS)
_VER = re.compile(r"\b(?:v|rev\.?|version)\s*\d+(?:\.\d+)*[a-z]?\b", _FLAGS)
_SOURCE = re.compile(r"图\s*([a-f0-9]{12})\s*/\s*第\s*(\d{1,4})\s*页")
_MARK = re.compile(r"\b(?:NC|DNP|DNI|DNE|NF|optional)\b|未装|未焊|可选|选配|预留|不装", _FLAGS)
_UNKNOWN = re.compile(r"未标|不详|未知|未给出|不确定|待确认|待核|推测|疑似|暂定|无法确认")
_DRAWING = re.compile(r"原理图|电路图|图[面中上]|\bschematic\b", _FLAGS)
_MODEL = re.compile(r"型号|料号|哪[个颗种款]|什么|\b(?:part|model|chip|component|which)\b", _FLAGS)
_RESISTOR = re.compile(
    r"上拉|下拉|分流|阻值|电阻|欧姆|\b(?:resistor|resistance|pull-?up|pull-?down)\b", _FLAGS
)
_ADDRESS = re.compile(r"地址|\b(?:addr|address)\b", _FLAGS)
_HEX = re.compile(r"\b0x[0-9a-f]{1,2}\b", _FLAGS)
_PIN = re.compile(
    r"引脚|管脚|接[到在]|数据线|\b(?:gpio\d*|pins?|pinout)\b|\b[a-z]+_[a-z0-9_]+\b", _FLAGS
)
_PORT = re.compile(r"(?<![a-z0-9])(?:g(?:pio)?\d+|p[a-z]\d+)(?![a-z0-9])", _FLAGS)
_PART = re.compile(r"\b[a-z]{2,}-?\d{2,}[a-z0-9]*(?:-[a-z0-9]+)*\b", _FLAGS)
_WIDTH = re.compile(r"\b([78])\s*[- ]?\s*(?:位|bits?)", _FLAGS)
_MEASURED = re.compile(r"实测|\bmeasured\b", _FLAGS)
_SKIP = re.compile(
    r"手册|寄存器|示例|教程|固件|代码|实际|带载|功耗|最大|最小|量程|精度|续航|兼容|如何使用|"
    r"\b(?:uiflow\w*|arduino|micropython|sdk|datasheet|register|example|firmware)\b",
    _FLAGS,
)
# Wording for the requested function and the corresponding role printed in
# a component table. A keyword elsewhere on the sheet cannot carry the role.
_ROLES = [
    ("microphone", r"麦克风|咪头|\b(?:mic|microphone)\b", r"麦克风|咪头|microphone"),
    ("imu", r"\bimu\b|惯性传感|惯性测量", r"\bimu\b|惯性传感|惯性测量|六轴"),
    ("magnetometer", r"磁力计|磁罗盘|magnetometer", r"磁力计|磁罗盘|magnetometer"),
    ("pmic", r"电源管理|\b(?:pmic|pmu)\b", r"电源管理|\b(?:pmic|pmu)\b"),
    ("soc", r"主控|\bsoc\b", r"主控|\bsoc\b|微控制器"),
    ("audio_codec", r"编解码|\bcodec\b", r"编解码|\bcodec\b"),
    ("amplifier", r"功放|功率放大", r"功放|功率放大|power amplifier"),
    ("opamp", r"运算放大|运放|op-?amp", r"运算放大|运放|op-?amp|缓冲"),
    ("decoder", r"译码|decoder", r"译码|decoder"),
    ("io_expander", r"(?:gpio|io)\s*扩展", r"(?:gpio|io)\s*扩展|expander"),
    ("transceiver", r"收发器|transceiver", r"收发器|transceiver"),
    ("flash", r"闪存|\bflash\b", r"闪存|flash"),
    ("adc", r"模数转换|\badc\b", r"模数转换|\badc\b"),
    ("light", r"光照传感|环境光", r"光照|环境光|light sensor"),
    ("joystick", r"摇杆|joystick", r"摇杆|joystick"),
    ("protection_diode", r"保护二极管|静电二极管|\besd diode\b", r"保护二极管|\besd diode\b"),
    ("mosfet", r"\bmos(?:fet)?\b", r"mosfet|mos\s*管"),
    ("boost", r"升压|boost", r"升压|boost"),
    ("regulator", r"稳压|\bldo\b", r"稳压|\bldo\b|降压"),
    ("mux", r"多路开关|多路复用|multiplexer", r"多路开关|多路复用|multiplexer"),
    ("power_mux", r"电源选择|电池.{0,6}切换", r"电源选择|usb.{0,20}vbat|power mux"),
]
_ROLES = [(k, re.compile(q, _FLAGS), re.compile(r, _FLAGS)) for k, q, r in _ROLES]
_DIRECT = {"microphone": "麦克风", "imu": "IMU", "pmic": "电源管理芯片", "soc": "主控"}


def is_designator(code):
    return bool(_REF.fullmatch(code) and not _SKU.fullmatch(code))


def _without_soc_suffix(q):
    # A controller family such as ESP32-C6 must not be read as capacitor C6.
    return re.sub(r"\besp32[-‐‑–_ ]?[cphs]\d+\b", " ", q, flags=_FLAGS)


def _requires_pin_proof(q):
    """A proposed connection needs a matching branch, unlike a general pinout query."""
    if not _PIN.search(q):
        return False
    wire = re.search(
        r"接(?:到|的|在|哪|至|是)|连(?:到|至)|数据线|哪个\s*(?:gpio|引脚|管脚)|"
        r"\b(?:connect(?:s|ed)?|wired|mapped|which\s+(?:gpio|pin))\b",
        q,
        _FLAGS,
    )
    named = re.search(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b", q, _FLAGS)
    return bool(
        wire
        and (_role(q)[0] or named or _PORT.search(q))
        or named
        and re.search(r"\bgpio\d*\b|接\s*(?:mcu|gpio)|哪[个一]?(?:引脚|管脚)", q, _FLAGS)
    )


def interested(q):
    """This is content intent. A bare request for a drawing is file intent."""
    if (
        len(q) > 420
        or _SKIP.search(q)
        or re.search(r"容量|电源电压|温度范围|工作温度|时钟频率|分辨率|规格参数|什么参数|供电电流", q)
        or re.search("仅(?:看|查|根据|用)产品页|不(?:需要|看|查)原理图", q)
    ):
        return False
    text = schematic_pins.query_text(_SKU.sub(" ", _without_soc_suffix(q)))
    # A generic PDF match cannot substantiate a measured value on a specific pin.
    if _MEASURED.search(q):
        return bool(_REF.search(text) and schematic_pins.has_number(text))
    return bool(
        _REF.search(text)
        or _RESISTOR.search(text)
        or _PIN.search(text)
        or schematic_pins.interested(text)
        or (_ADDRESS.search(text) and re.search(r"i[2i²]c", text, _FLAGS))
        or (_DRAWING.search(text) and re.search(r"什么|哪个|怎么|是否|一致|标注|连接|料号|型号", text))
        or (_MODEL.search(text) and any(rx.search(text) for _, rx, _ in _ROLES))
    )


def hardware(q):
    """Allow a physical connection or part to take priority over a command guess."""
    if re.search(
        r"协议|指令|命令|帧格式|时序|读写|写入|修改|配置|设置|寄存器|默认值|返回值|字节|"
        r"\b(?:registers?|commands?|protocol|set|get|read|write|configuration)\b",
        q,
        _FLAGS,
    ):
        return False
    q = schematic_pins.query_text(_without_soc_suffix(q))
    return bool(
        _DRAWING.search(q)
        or _RESISTOR.search(q)
        or schematic_pins.interested(q)
        and _REF.search(q)
        or _PIN.search(q)
        and re.search(r"接|引脚|管脚|连|\bpins?\b", q, _FLAGS)
        or _MODEL.search(q)
        and (_REF.search(q) or _role(q)[0])
    )


def part_request(q):
    """Only an explicit IC/part question can displace an existing source join."""
    return bool(
        interested(q)
        and hardware(q)
        and _MODEL.search(q)
        and (_REF.search(_SKU.sub(" ", q)) or _role(q)[0])
        and not re.search(
            r"排针|引脚|管脚|端口|接线|时序|如何|怎么|实现|\b(?:pins?|gpio\d*|header|port)\b", q, _FLAGS
        )
    )


def selected(store, db, body):
    """A named product with a live, visible description.

    EOL describes a discontinued product. Its current documentation remains
    applicable to a direct question about the full product name or exact SKU.
    Never promote historical aliases, families or partial model names.
    """
    sheets = by_collection(store, db, [COLLECTION], indexed=True)
    scoped = catalog.filter_assets(sheets, body.filters, True)
    names = catalog.names_in_query(scoped, body.q)
    if len(names) != 1 and not (body.filters.get("product") or body.filters.get("sku")):
        return None
    live = [
        a
        for a in scoped
        if a.get("schematic_sources")
        and a["availability"] == "available"
        and a["parse_status"] == "ready"
        and a["indexed_version"] == parsers.PARSER_VERSION
        and (not names or a["product"] in names)
    ]
    if len(live) != 1:
        return None
    doc = live[0]
    if doc.get("is_current") is False:
        labels = [doc["product"], *doc["schematic_skus"]]
        exact = {label.casefold() for label in labels}
        if not any(
            re.search(r"(?<![a-z0-9._+-])" + re.escape(label) + r"(?![a-z0-9._+-])", body.q, _FLAGS)
            for label in labels
        ) and not any(body.filters.get(k, "").casefold() in exact for k in ("product", "sku")):
            return None
    return doc


def _page_editions(asset):
    return {s for s in catalog._skus({"sku": asset["sku"]}) if "/" not in s and ":" not in s}


@dataclass(frozen=True)
class Row:
    first: int
    last: int
    heading: str
    snippet: str
    references: list
    ref: str = ""
    value: str = ""
    function: str = ""

    def passage(self, asset, score):
        hit = knowledge._passage(
            asset,
            {
                "line_start": self.first,
                "line_end": self.last,
                "heading": self.heading,
                "snippet": self.snippet,
                "page": None,
            },
            score,
            {},
        )
        cite = hit["citation"]
        cite.update(drawing_references=self.references, schematic_skus=asset["schematic_skus"])
        editions = asset["schematic_skus"]
        unlisted = _page_editions(asset) - set(editions)
        if unlisted:
            hit["sku"] = "/".join(editions)
            cite["edition_notice"] = (
                f"本图仅覆盖 {'、'.join(editions)}，无法据此确认 {'、'.join(sorted(unlisted))} 的装配或接线。"
            )
        if self.ref:
            cite["refdes"] = self.ref
        hit["evidence_scope"] = "schematic_description"
        hit["confidence"] = "confirmed"
        hit["review_required"] = True
        if asset.get("is_current") is False:
            cite["is_current"] = False
            cite["lifecycle_notice"] = "EOL"
        if _MARK.search(self.snippet):
            hit["assembly_notice"] = "check_population"
        return hit


def _references(line, sources):
    refs = []
    for prefix, page in _SOURCE.findall(line):
        source = sources.get(prefix)
        if not source or int(page) not in source["pages"]:
            return []
        ref = {"sha256": source["sha256"], "page": int(page), "role": source["role"]}
        if ref not in refs:
            refs.append(ref)
    return refs


def _rows(idx, asset):
    text = idx.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
        (asset["asset_id"], parsers.PARSER_VERSION),
    ).fetchone()
    if not text:
        return
    sources = {s["sha256"][:12]: s for s in asset["schematic_sources"]}
    group = title = ""
    start = 0
    lines = text[0].splitlines()
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if line.startswith("## "):
            group, title = line[3:], ""
            if group in {"参数与信号索引", "待确认事项", "原理图来源"}:
                break
        elif line.startswith("### "):
            start, title = n, line[4:]
        elif group == "主要器件" and line.startswith("|"):
            cells = parsers._cells(line)
            if len(cells) == 4 and (refs := _references(cells[3], sources)):
                yield Row(n, n, group, raw, refs, *cells[:3])
        elif title and line.startswith("- 证据：") and (refs := _references(line, sources)):
            # A signal sentence and the parameter list share a heading and
            # an evidence line. Never take names from a neighboring circuit.
            if n - start <= 14:
                chunk = "\n".join(lines[start - 1 : n])
                if len(chunk) <= 1600:
                    yield Row(start, n, title, chunk, refs)
            title = ""


def _bound(asset, q, filters):
    codes = {c.upper() for c in asset["schematic_skus"]}
    asked = {c.upper() for c in _SKU.findall(q)}
    if filters.get("sku"):
        asked.add(filters["sku"].upper())
    if not asked.issubset(codes):
        return None
    _, folded, spans = catalog._mentions([asset], q)
    text = catalog._without(folded, spans)
    if _VER.search(text) or _SKU.search(text):
        return None
    return schematic_pins.query_text(text)


def _role(text):
    return next(
        ((name, role) for name, question, role in _ROLES if question.search(text)), (None, None)
    )


def _literal(term, text):
    key = re.escape(term)
    if match := re.fullmatch(r"rs-?(232|422|485)", term, _FLAGS):
        key = "rs-?" + match[1]
    return re.search(r"(?<![a-z0-9])" + key + r"(?![a-z0-9])", text, _FLAGS)


_GENERAL = re.compile(
    r"M5STACK|I2C|IIC|MCU|GPIO|SKU|IO|SOC|MOS|MOSFET|ADC|PMIC|PMU|IMU|LDO|IC|USB|PDF|"
    r"THE|OF|AND|WHICH|WHAT|IS|DOES|ON|TO|FROM|IN|AT|FOR|AN|THIS|ARE|OR|USED|USES|CONNECTED|"
    r"MODEL|CHIP|COMPONENT|PART|SCHEMATIC|HARDWARE|NUMBER|PINS?|PINOUT|RESISTANCE|RESISTOR|"
    r"OHMS?|PULL-?(?:UP|DOWN)|ADDRESS|ADDR|DEFAULT|BITS?",
    _FLAGS,
)


def _labels(q, refs):
    # Preserve signal names, buses, part numbers and explicit markings.
    return {
        word.upper()
        for word in re.findall(r"\b[a-z][a-z0-9_-]+\b", q, _FLAGS)
        if word.upper() not in refs and not _GENERAL.fullmatch(word) and not _role(word)[0]
    }


def _pin_linked(row, terms, parts, q):
    # Keep the question's signal and its endpoint in the same clause. A
    # neighboring clock, disconnected interrupt or grid label is not a pin.
    targets = terms - parts - {"PDM", "I2S", "SPI", "UART"}
    if not row.ref:
        targets.update(_REF.findall(q))
    body = row.function if row.ref else row.snippet.partition("- 证据：")[0]
    for clause in re.split(r"[,，;；。\n]", body):
        if not _PORT.search(clause) or re.search("未连|未接|悬空|unconnected", clause, _FLAGS):
            continue
        if "数据线" in q and not re.search(
            r"数据|(?:^|[^a-z0-9])dat(?:a)?(?![a-z0-9])", clause, _FLAGS
        ):
            continue
        if all(_literal(t, clause) for t in targets):
            return True
    return False


def _resistor_linked(row, terms, refs, q):
    text = row.snippet
    if not re.search(r"\d(?:[kKmM]?Ω|[kK]|mR|R)\b|\d\s*k?Ω", text, _FLAGS):
        return False
    qualifiers = {w for w in ("上游", "下游", "上拉", "下拉", "分流", "终端") if w in q}
    if any(w not in text for w in qualifiers):
        return False
    # A single row may group equal-valued resistors on different nets.
    # Bind each requested location to its signal or upstream/downstream side.
    signals = terms | (qualifiers & {"上游", "下游"})
    locations = {v for v in refs if v.startswith("R")}
    if not (signals and locations):
        return True
    if len(set(re.findall(r"\bR\d+\b", text, _FLAGS))) <= 1:
        return True
    clauses = re.split(r"[,，;；。\n|]", text)
    return all(
        any(_literal(ref, clause) and _literal(signal, clause) for clause in clauses)
        for ref in locations
        for signal in signals
    )


def _matches(rows, q):
    refs = {s.upper() for s in _REF.findall(q)}
    board = re.search("底座|主板|扩展板|拓展板|小板", q)
    address = bool(_ADDRESS.search(q))
    resistor = bool(_RESISTOR.search(q))
    pin = not resistor and bool(_PIN.search(q))
    marked = bool(_MARK.search(q))
    role, pattern = _role(q)
    if pin and not re.search(r"引脚|管脚|数据线|\bgpio\b|\bpin\b", q, _FLAGS) and _MODEL.search(q):
        pin = False
    terms = _labels(q, refs)
    parts = {r.value.upper() for r in rows if r.ref} if pin else set()
    for row in rows:
        text = row.snippet
        if (
            board
            and board[0] not in text
            and not (board[0] == "底座" and re.search(r"base\b", text, _FLAGS))
        ):
            continue
        if terms and not all(_literal(t, text) for t in terms):
            continue
        if refs:
            bound = row.ref or text
            if not all(_literal(r, bound) for r in refs):
                continue
        if marked and not _MARK.search(text):
            continue
        if address:
            if not (_HEX.search(text) and re.search("地址|addr", text, _FLAGS)):
                continue
            if re.search(r"寄存器|地址范围|可配置|读地址|写地址", text):
                continue
            if (width := _WIDTH.search(q)) and not re.search(
                width[1] + r"[ -]?(?:位|bit)", text, _FLAGS
            ):
                continue
        elif resistor:
            if not _resistor_linked(row, terms, refs, q):
                continue
        elif pin:
            if not _pin_linked(row, terms, parts, q):
                continue
            if not (terms or refs or pattern or re.search(r"数据线|时钟|中断|加热", q)):
                continue
            if any(w in q and w not in text for w in ("加热", "中断", "时钟")):
                continue
            if pattern and not pattern.search(text):
                continue
        else:
            if not row.ref or not (refs or pattern or terms):
                continue
            if pattern and not pattern.search(row.function + " " + text.split("图 ")[-1]):
                continue
            if (
                pattern
                and role in _DIRECT
                and not marked
                and parsers._component(row.function) != _DIRECT[role]
            ):
                continue
            if role == "protection_diode" and not all(_literal(t, row.function) for t in terms):
                continue
            if not refs and pattern and not pattern.search(re.split(r"[,，。;；]", row.function)[0]):
                continue
            if not refs and not marked and _UNKNOWN.search(row.value):
                continue
            if not refs and re.search("提供参考|偏置电阻|匹配电阻|去耦电容", row.function):
                continue
        if _UNKNOWN.search(text) and not marked:
            continue
        score = 2 if row.ref else 1
        if pin or address:
            score = 1 if row.ref else 2
        if refs and row.ref:
            score += 3
        if terms and all(_literal(t, row.heading) for t in terms):
            score += 1
        if not row.ref and row.heading and re.search("系统结构|系统架构|总体|概述", row.heading):
            score -= 1
        yield score, row


def _component_list(rows, q, limit):
    """Join only independent part/role requests, never a claimed connection."""
    refs = [r.upper() for r in _REF.findall(q)]
    if len(refs) < 2 or not re.fullmatch(
        r"\s*#(?:\s*(?:和|与|及|、|,|以及|and)\s*#)+\s*的?\s*(?:作用|用途|功能|型号|料号)"
        r"\s*(?:分别)?\s*(?:是什么|是哪些|是什么型号)?\s*[？?。]?\s*",
        _REF.sub("#", q),
        _FLAGS,
    ):
        return None
    if len(refs) > limit or len(set(refs)) != len(refs):
        return []
    selected = []
    for ref in refs:
        matches = [row for row in rows if row.ref.upper() == ref]
        if len(matches) != 1:
            return []
        row = matches[0]
        if (
            not (row.function and row.value)
            or _UNKNOWN.search(row.snippet)
            or _MARK.search(row.snippet)
        ):
            return []
        selected.append(row)
    return selected


def _response(rows, limit, product, status="found"):
    result = {
        "outcome": status,
        "total": len(rows),
        "results": rows[:limit],
        "resolved_filters": {"product": product},
        "evidence_scope": "schematic_description",
        "review_required": True,
    }
    if status == "ambiguous":
        result["clarification"] = (
            rows[0]["citation"].get("edition_notice", "") + "请指定板件、版次或器件位号。"
        )
    return result


def lookup(db, idx, candidates, body):
    """Resolve only current, authorized, already filtered, unambiguous products."""
    docs = [a for a in candidates.values() if a.get("schematic_sources")]
    if len(docs) != 1:
        return None
    asset = docs[0]
    owner = asset["product"]
    if not (
        body.filters.get("product")
        or body.filters.get("sku")
        or catalog.names_in_query(docs, body.q) == [owner]
    ):
        return None
    missing = _response([], body.limit, owner, "insufficient_evidence")
    q = _bound(asset, body.q, body.filters)
    if q is None:
        return missing
    ref = _evidence_page(
        db,
        "products-docs",
        asset["evidence_path"],
        asset["evidence_source_rev"],
        asset["evidence_sha256"],
    )
    if (
        not ref
        or ref["product"] != owner
        or ref["sku"] != asset["sku"]
        or ref["parse_status"] != "ready"
        or ref["indexed_version"] != parsers.PARSER_VERSION
    ):
        return missing
    evidence = list(_rows(idx, asset))
    pins = schematic_pins.lookup(evidence, q, _MARK, _UNKNOWN, _role(q)[1])
    if pins is not None:
        if not pins:
            return missing
        hits = []
        for item, selected in pins:
            hit = item.row.passage(asset, 5)
            hit["citation"]["refdes"] = item.reference
            if selected:
                hit["pin_connections"] = [p.project() for p in selected]
            # An NC component can have explicitly wired pads. Do not equate
            # electrical NC on a pin with non-population of the whole device.
            if item.population or any(
                row.ref.upper() == item.reference and _MARK.search(row.value + " " + row.function)
                for row in evidence
            ):
                hit["assembly_notice"] = "check_population"
            else:
                hit.pop("assembly_notice", None)
            hits.append(hit)
        ambiguous = len(pins) > 1 or (
            hits[0]["citation"].get("edition_notice")
            and not (body.filters.get("sku") or _SKU.search(body.q))
        )
        return _response(hits, body.limit, owner, "ambiguous" if ambiguous else "found")
    components = _component_list(evidence, q, body.limit)
    if components is not None:
        if not components:
            return missing
        hits = [row.passage(asset, 5) for row in components]
        if any(hit["citation"].get("edition_notice") for hit in hits) and not (
            body.filters.get("sku") or _SKU.search(body.q)
        ):
            return _response(hits, body.limit, owner, "ambiguous")
        return _response(hits, body.limit, owner)
    matches = sorted(_matches(evidence, q), key=lambda m: -m[0])
    if not matches:
        if (
            _DRAWING.search(q)
            or _REF.search(_without_soc_suffix(q))
            or _MARK.search(q)
            or _requires_pin_proof(q)
            or _ADDRESS.search(q)
            and (_WIDTH.search(q) or _PART.search(q))
        ):
            return missing
        return None
    score, best = matches[0]
    rows = [r.passage(asset, s) for s, r in matches]
    status = "found"
    if _MARK.search(best.snippet) and not _MARK.search(q):
        status = "insufficient_evidence"
    if (
        _MARK.search(best.snippet)
        and rows[0]["citation"].get("edition_notice")
        and not (body.filters.get("sku") or _SKU.search(body.q))
    ):
        status = "ambiguous"
    if best.ref and any(
        s == score and r.ref == best.ref and r.value != best.value for s, r in matches[1:]
    ):
        status = "ambiguous"
    if (
        _ADDRESS.search(q)
        and len({int(v, 16) for _, r in matches for v in _HEX.findall(r.snippet)}) > 1
    ):
        status = "ambiguous"
    if status == "found":
        page = candidates.get(ref["asset_id"])
        linked, conflict = _counterparts(idx, candidates, page, asset, q, best)
        if linked:
            rows[1:1] = linked
        if conflict:
            status = "conflict"
        if proof := drawing_pdf.original_pair(idx, candidates, page, asset, best, q):
            rows.insert(1 + len(linked), proof)
    return _response(rows, body.limit, owner, status)


def _numbers(value):
    return {v.replace("-", "").upper() for v in _PART.findall(value)}


def _counterparts(idx, candidates, page, asset, q, best):
    same, conflict = _comparable(idx, candidates, page, asset, q, best)
    if same or not page:
        return same, conflict
    # Context can corroborate a drawing without establishing the precise
    # package suffix or revision. It cannot establish a conflict by itself.
    record = idx.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
        (page["asset_id"], parsers.PARSER_VERSION),
    ).fetchone()
    if not record:
        return [], False
    lines = record[0].splitlines()
    if match := _context(lines, asset, q, best):
        start, end, scope = match
        snippet = "\n".join(lines[start : end + 1])
        if len(snippet) <= 1600:
            row = {
                "line_start": start + 1,
                "line_end": end + 1,
                "heading": "",
                "snippet": snippet,
                "page": None,
            }
            hit = knowledge._passage(page, row, 1.0, {})
            hit.update(review_required=True, evidence_scope=scope)
            return [hit], False
    return [], False


def _same_pin(header, row, q, best):
    # Table orientation varies. The same column must map the requested
    # signal to the same pin stated in one clause of the description.
    if len(header) != len(row) or len(header) < 2:
        return False
    for left, right in zip(header[1:], row[1:], strict=True):
        for port, signal in ((left, right), (right, left)):
            if not _PORT.fullmatch(port) or not re.fullmatch("[a-z][a-z0-9_]+", signal, _FLAGS):
                continue
            if not _literal(signal, q) and not ("数据线" in q and signal.upper() in {"DAT", "DATA"}):
                continue
            normalized = re.sub(r"gpio(?=\d)", "G", port, flags=_FLAGS)
            for clause in re.split(r"[,，;；。\n]", best.snippet.partition("- 证据：")[0]):
                if _literal(signal, clause) and _literal(
                    normalized, re.sub(r"gpio(?=\d)", "G", clause, flags=_FLAGS)
                ):
                    return True
    return False


def _context(lines, asset, q, best):
    codes = set(asset["schematic_skus"])
    direction = bool(_PIN.search(q) and not _RESISTOR.search(q))
    value = best.value
    fallback = None
    for i, line in enumerate(lines):
        if not line.strip() or re.search(r"\]\(https?://|<img\b|<!--|\x60{3}", line, _FLAGS):
            continue
        tagged = {t.upper() for t in _SKU.findall(line)}
        if tagged and tagged.isdisjoint(codes):
            continue
        if _MARK.search(best.snippet):
            # A de-populated position may be documented by a revision entry.
            if (
                tagged & codes
                and re.search("移除|取消|不再使用", line)
                and _numbers(line) & _numbers(best.snippet)
            ):
                return i, i, "revision_note"
        elif _ADDRESS.search(q):
            # A pin table can annotate one chip with its I2C address.
            # It does not describe the external device address.
            targets = _PART.findall(q)
            if (
                targets
                and line.startswith("|")
                and all(_literal(t, line) for t in targets)
                and set(_HEX.findall(fold(line))) == set(_HEX.findall(fold(best.snippet)))
                and not re.search("寄存器|register", line, _FLAGS)
            ):
                return i, i, "component_address"
        elif direction:
            row = parsers.reference_cells(line)
            if not row:
                continue
            start = i
            while start and i - start < 10 and lines[start - 1].startswith("|"):
                start -= 1
            if start + 2 <= i and _same_pin(parsers.reference_cells(lines[start]), row, q, best):
                return start, i, "pin_mapping"
        elif _RESISTOR.search(q):
            values = re.findall(r"\d+(?:\.\d+)?\s*(?:[mk]?Ω|[mk]?R)(?![a-z0-9])", best.snippet, _FLAGS)
            if (
                re.search("分流|采样|取样", best.function)
                and re.search("采样电阻|分流电阻", line)
                and any(_literal(v, line) for v in values)
            ):
                return i, i, "resistor_value"
        elif re.fullmatch(r"[a-z0-9][a-z0-9-]{3,}", value, _FLAGS) and any(
            ch.isdigit() for ch in value
        ):
            if _literal(value, line) and not _MARK.search(line) and not _UNKNOWN.search(line):
                return i, i, "part_reference"
            # Only label a shorter designator as family context when the
            # page row names the same function or bus.
            pattern = _role(q)[1]
            buses = re.findall(r"\b(?:rs-?\d{3}|i2s|uart|spi)\b", q, _FLAGS)
            if (
                line.startswith("|")
                and pattern
                and (pattern.search(line) or any(_literal(t, line) for t in buses))
                and any(
                    len(p) >= 6 and re.fullmatch(re.escape(p) + r"[a-z]{1,4}", value, _FLAGS)
                    for p in _PART.findall(line)
                )
            ):
                fallback = i, i, "part_family"
    return fallback


def _comparable(idx, candidates, page, asset, q, best):
    """Only compare observations of the same field on the pinned product.

    A chip's internal I2C address and the board's external slave address are
    not interchangeable, even when both are on the same page. No conversion
    of an 8-bit read/write address to a 7-bit slave address is assumed.
    """
    if len(_page_editions(asset)) != 1:
        return [], False
    if _ADDRESS.search(q):
        targets = _PART.findall(q)
        observed = set(_HEX.findall(fold(best.snippet)))
        if len(observed) != 1 or _REF.search(q):
            return [], False
        width = _WIDTH.search(best.snippet)
        rows = []
        mismatch = False
        for item in candidates.values():
            if item["collection"] == "product-protocols":
                owners = item.get("protocol_sources") or [item]
                if not any(
                    all(
                        source.get(k) == asset.get(k)
                        for k in (
                            "product",
                            "sku",
                            "evidence_path",
                            "evidence_sha256",
                            "evidence_source_rev",
                        )
                    )
                    for source in owners
                ):
                    continue
            elif not page or item["asset_id"] != page["asset_id"]:
                continue
            for row in idx.execute(
                """SELECT * FROM chunks WHERE asset_id=? AND snippet LIKE '%0x%'
                   ORDER BY line_start,id""",
                (item["asset_id"],),
            ):
                text = fold(row["snippet"]).strip()
                if not all(_literal(key, text) for key in targets):
                    continue
                if not re.search(r"i[2i]c", text, _FLAGS) or re.search(
                    "寄存器|修改|设置|范围|可选|register", text
                ):
                    continue
                cells = parsers._cells(text)
                if len(cells) != 2 or not re.search("地址|addr|通信接口|通讯接口|通信方式", cells[0]):
                    continue
                values = set(_HEX.findall(cells[1]))
                found_width = _WIDTH.search(text)
                if len(values) != 1 or (
                    bool(width and width[1] == "8") != bool(found_width and found_width[1] == "8")
                ):
                    continue
                hit = knowledge._passage(item, row, 1.0, {})
                hit["review_required"] = True
                rows.append(hit)
                mismatch |= {int(v, 16) for v in observed} != {int(v, 16) for v in values}
                break
        return rows, mismatch
    if not page:
        return [], False
    role, _ = _role(q)
    if not role and best.ref:
        label = parsers._component(best.function)
        role = next((key for key, target in _DIRECT.items() if label == target), None)
    if role not in {"microphone", "imu", "soc", "pmic", "audio_codec", "magnetometer"} or not best.ref:
        return [], False
    expected = _numbers(best.value)
    if len(expected) != 1 or _MARK.search(best.snippet) or _PIN.search(q):
        return [], False
    facts, _ = knowledge._fact_results(idx, {page["asset_id"]: page}, [role], "")
    matches = []
    conflict = False
    for fact in facts:
        ids = _numbers(fact["value"])
        if len(ids) != 1 or fact.get("condition") or fact["origin"] != "spec":
            continue
        matches.append({**fact, "review_required": True})
        conflict |= expected != ids
    return matches, conflict
