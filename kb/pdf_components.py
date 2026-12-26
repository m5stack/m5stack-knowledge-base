"""Locate circuit sheets by complete printed net labels or pinned product facts."""

from __future__ import annotations

import re

from . import knowledge, media, pdf_layout, pdf_query
from .parsers import MAX_SNIPPET
from .parsers_facts import fold

_IC = re.compile(
    r"(?<![a-z0-9_.+-])[a-z]{2,12}-?\d{2,6}[a-z0-9]*(?:[-.][a-z0-9]+)*(?![a-z0-9_+-]|\.[a-z0-9])"
)
_AMP = re.compile(r"(?:音频|扬声器|喇叭)?功放|(?:audio|speaker) (?:power )?amplifier")
_USB = re.compile(r"usb\s*([1-4](?:\.\d+)?)\s*(?:主?控制(?:器|芯片)|(?:host )?controller)")
_CONDITIONAL = re.compile(
    r"选配|可选|版本|旧版|新版|替代|不支持|不含|未安装|未焊|未贴|已移除|或|/|"
    r"\b(?:v\d+[a-z]?|rev|optional|not|no|removed|or|nc|dnp)\b",
    re.ASCII,
)
# Query labels are intentionally narrower than the field classifier. For
# example a generic IMU row cannot establish a particular axis count.
_FUNCTION = {
    "imu": re.compile(
        r"imu|惯性传感器|运动传感器|姿态传感器|惯性测量单元|inertial (?:measurement unit|sensor)"
    ),
    "pmic": re.compile(r"pmic|pmu|电源管理(?:芯片|单元)?|power management(?: ic)?"),
    "rtc": re.compile(r"rtc|实时时钟|real[- ]time clock"),
    "magnetometer": re.compile(r"磁力计|磁罗盘|magnetometer"),
    "camera": re.compile(r"摄像头|图像传感器|camera|image sensor"),
    "microphone": re.compile(r"麦克风|咪头|mic|microphones?"),
    "audio_codec": re.compile(r"音频芯片|音频编解码(?:器|芯片)?|audio codec"),
    "amplifier": _AMP,
}


def _target(text):
    # Match the entire remaining request. Unresolved identifiers and extra
    # conditions are not optional merely because one component is familiar.
    term = " ".join(pdf_query.focus(fold(text)).split()).strip(" .,!？?")
    term = re.sub(r"(?:电路|芯片电路| circuit(?:ry)?| chip)$", "", term)
    if match := _USB.fullmatch(term):
        return "usb" + match[1]
    return next((k for k, label in _FUNCTION.items() if label.fullmatch(term)), None)


def _identifies(fact, target):
    name, value = fold(fact["attribute"]), fold(fact["value"])
    if target == "amplifier":
        return bool(
            _AMP.fullmatch(name.removeprefix("i2s ").removesuffix("芯片"))
            or (fact["key"] == "speaker" and _AMP.search(value))
        )
    if target.startswith("usb"):
        # A USB port or a supported protocol is not a controller. Only an
        # explicit controller entry can bind a USB generation to its chip.
        link = _USB.fullmatch(value) or _USB.fullmatch(name)
        version = target[3:]
        return bool(link and (link[1] == version or link[1].startswith(version + ".")))
    return fact["key"] == target or (target == "audio_codec" and _FUNCTION[target].fullmatch(name))


def _distinct_boards(rows):
    # Multiple board roles are fine. Do not choose between two editions
    # of a board or expand the search beyond published circuit diagrams.
    return (
        1 <= len(rows) <= 8
        and len({r.get("role") for r in rows}) == len(rows)
        and all(
            r["collection"] == media.DRAWINGS
            and r.get("source") == "product-media"
            and not r.get("source_review")
            and r.get("current_revision")
            and r.get("revision") == r["current_revision"]
            for r in rows
        )
    )


_MATRIX = re.compile(r"键盘矩阵|矩阵键盘|按键矩阵|(?:keyboard|keypad|key) matrix")
_CHIPS = ("74hc138", "74hct138", "74lvc138", "74ls138")
_DECODER = re.compile(r"(?:(" + "|".join(_CHIPS) + r")\s*)?(?:译码器|解码器|decoder)")
_LEFT = r"(?<![a-z0-9_.+-])"
_RIGHT = r"(?![a-z0-9_+]|[.-][a-z0-9])"
_PIN = re.compile(_LEFT + r"(?:a[0-2]|y[0-7]|vcc|gnd)" + _RIGHT)
_SWITCH = re.compile(_LEFT + r"((?:s|sw|k)[1-9]\d{0,3})\s+sw[-_](?:pb|push)" + _RIGHT)


def _matrix_sheet(sheet, chip):
    # Check the physical extraction once: overlapping search excerpts can
    # repeat the same switch symbol. Two complete banks of independently
    # designated switches distinguish an array from a few control buttons.
    if len(set(_SWITCH.findall(sheet))) < 16:
        return False
    ic = re.compile(_LEFT + r"u[1-9]\d{0,3}\s+" + re.escape(chip) + _RIGHT)
    for match in ic.finditer(sheet):
        # A 3-to-8 decoder has three address inputs and eight outputs.
        # Require the complete set plus both supply labels near its symbol.
        start, stop = max(0, match.start() - MAX_SNIPPET), match.end() + MAX_SNIPPET
        nearby = {m[0] for m in _PIN.finditer(sheet, start, stop + 2) if m.end() <= stop}
        if len(nearby) == 3 + 8 + 2:
            return True
    return False


def matrix_pages(db, rows, text, limit, *, query):
    """Locate a keyboard array and its decoder without relying on a drawing title."""
    text = fold(text)
    if not (_MATRIX.search(text) and _DECODER.search(text)):
        return None
    labels = [
        " ".join(pdf_query.focus(part).split()).strip(" .,!？?。") for part in pdf_query.clauses(text)
    ]
    labels = [re.sub(r"(?:电路|芯片| circuit(?:ry)?| chip)$", "", name) for name in labels]
    if len(labels) != 2 or not _distinct_boards(rows):
        return [], 0
    matrix, decoder = labels if _MATRIX.fullmatch(labels[0]) else labels[::-1]
    if not _MATRIX.fullmatch(matrix) or not (named := _DECODER.fullmatch(decoder)):
        return [], 0
    product = rows[0].get("product")
    model = fold(product or "").removeprefix("m5stack ")
    if (
        not model
        or not re.search(_LEFT + re.escape(model) + _RIGHT, fold(query))
        or not pdf_query.LOCATION.search(query)
        or pdf_query.PAGE.search(query)
        or any(
            r.get("product") != product
            or r.get("kind") != "schematic_pdf"
            or r.get("role") == "block_diagram"
            for r in rows
        )
    ):
        return [], 0

    scope = {r["asset_id"]: r for r in rows}
    chips = (named[1],) if named[1] else _CHIPS
    part = re.compile(_LEFT + "(?:" + "|".join(chips) + ")" + _RIGHT)
    verified = {}

    def supported(row, _):
        if not row["page"] or not (match := part.search(fold(row["snippet"]))):
            return False
        key = row["asset_id"], row["page"], match[0]
        if key not in verified:
            page = knowledge.read_text(
                db, scope[row["asset_id"]], 0, pdf_layout.MAX_PAGE, page=row["page"]
            )
            verified[key] = bool(
                page and page["next_offset"] is None and _matrix_sheet(fold(page["text"]), match[0])
            )
        return verified[key]

    hits, count = knowledge._passages(db, scope, " ".join(chips), limit, support=supported, pages=True)
    for hit in hits:
        hit["review_required"] = True
    return hits, count


def _parent(rows, parents):
    if not _distinct_boards(rows):
        return None
    drawing = rows[0]
    fields = ("product", "sku", "evidence_path", "evidence_sha256", "evidence_source_rev")
    if not all(drawing.get(k) for k in fields):
        return None
    for r in rows:
        if (
            r.get("evidence_collection") != media.PRODUCTS
            or r.get("product_sources")
            or not r.get("evidence_line")
            or any(r.get(k) != drawing[k] for k in fields)
        ):
            return None
    matches = [
        p
        for p in parents
        if p["collection"] == media.PRODUCTS
        and p.get("current_revision")
        and not p.get("source_review")
        and p.get("revision") == p.get("current_revision")
        and p.get("product") == drawing["product"]
        and all(p.get(k) == drawing["evidence_" + k] for k in ("path", "sha256", "source_rev"))
    ]
    if len(matches) != 1:
        return None
    parent = matches[0]
    # Individual boards in a kit can have their own revision schemes.
    # Only a revision actually specified by their parent constrains them.
    if any(
        parent.get(k) and parent[k] != r.get(k) for r in rows for k in ("version", "hardware_version")
    ):
        return None
    # A linked drawing may explicitly narrow a grouped product page. Never
    # infer the reverse or expand a group into individual owner pairs.
    if parent.get("sku") != drawing["sku"] and drawing["sku"] not in {
        s.strip() for s in (parent.get("sku") or "").split("/")
    }:
        return None
    return parent


def locate(db, rows, parents, text, limit):
    """Match a sheet. Attach the product row when it supplies a part number."""
    signals = _signals(db, rows, text, limit)
    if signals[0]:
        return signals
    target = _target(text)
    if not target or not (parent := _parent(rows, parents)):
        return [], 0, []
    facts, _ = knowledge._fact_results(db, {parent["asset_id"]: parent}, [], "")
    parts = {}
    for fact in facts:
        if fact["origin"] != "spec" or not _identifies(fact, target):
            continue
        label = fold(fact["snippet"])
        if fact.get("condition") or _CONDITIONAL.search(label):
            return [], 0, []
        # A part number in a label with a missing value is not a positive
        # statement. A part-as-key USB controller entry is explicit both ways.
        value = fold(fact["value"])
        if target.startswith("usb") and _USB.fullmatch(value):
            value = fold(fact["attribute"])
            if not _IC.fullmatch(value):
                continue
        numbers = set(_IC.findall(value))
        if len(numbers) > 1:
            return [], 0, []
        if numbers:
            parts[numbers.pop()] = fact
    if len(parts) != 1:
        return [], 0, []
    # Exact literal matching preserves order suffixes. The associated fact
    # cannot itself supply, replace or fabricate a sheet number.
    hits, count = knowledge._page_evidence(
        db, {a["asset_id"]: a for a in rows}, "", limit, bound=True, phrases=tuple(parts)
    )
    for hit in hits:
        hit["review_required"] = True
    return hits, count, list(parts.values()) if hits else []


# A net label is a cue for finding a sheet, not a part number or a claim
# about behavior. Match conventional, complete names in the page body.
_NETS = (
    (
        r"天线|antenna",
        "ant antenna " + " ".join(f"ant{n}" for n in range(1, 10)),
        r"antenna|ant\d{1,2}|(?:wifi|bt|gps|gnss)_ant|ant_(?:rf|in|out)",
    ),
    (r"闪存|flash(?: memory)?", "flash", r"flash_(?:cs[0-3]?|clk|io[0-7]|[dq]|mosi|miso|wp|hold|vcc)"),
    (
        r"麦克风|咪头|microphones?",
        "mic mic1p mic1n mic2p mic2n microphone",
        r"microphone|mic(?:[1-9]?[np]|_(?:bias|in|vdd|n|p)|[1-9])?",
    ),
    (
        r"耳机|headphones?|earphones?",
        "hp headphone earphone hpl hpr",
        r"headphones?|earphones?|hp_(?:det|out[lr]?|[lr])|hp[lr]",
    ),
    (r"扬声器|喇叭|speakers?", "spk speaker", r"speaker|spk(?:_(?:vo[pmn]|en|[lprn]))?"),
    (r"音频|audio", "audio", r"audio(?:_(?:v|vdd|clk|in|out))?"),
)


def _signals(db, rows, text, limit):
    """Find every requested signal on the same sheet. Never combine boards."""
    if not _distinct_boards(rows):
        return [], 0, []
    labels = []
    for clause in pdf_query.clauses(fold(text)):
        term = " ".join(pdf_query.focus(clause).split()).strip(" .,!？?")
        term = re.sub(r"^(?:找|板载|onboard )|(?:接法|接线|电路| circuit(?:ry)?)$", "", term)
        if term.endswith("音频") and term != "音频":
            labels.append("音频")
            term = term.removesuffix("音频")
        labels.append(term)
    if len(labels) > 4:
        return [], 0, []
    tokens = []
    required = []
    for name in dict.fromkeys(labels):
        for concept, hints, pattern in _NETS:
            if re.fullmatch(concept, name):
                tokens.append(hints)
                required.append(
                    re.compile(r"(?<![a-z0-9_.+-])(?:" + pattern + r")(?![a-z0-9_+]|[.-][a-z0-9])")
                )
                break
        else:
            return [], 0, []
    hits, count = knowledge._printed_pages(
        db, {a["asset_id"]: a for a in rows}, " ".join(tokens), required, limit
    )
    for hit in hits:
        hit["review_required"] = True
    return hits, count, []
