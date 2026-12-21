"""Use part numbers printed in product specifications to locate circuit sheets."""

from __future__ import annotations

import re

from . import knowledge, media, pdf_query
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


def _parent(rows, parents):
    if not 1 <= len(rows) <= 8:
        return None
    drawing = rows[0]
    # Multiple board roles are fine. Do not choose between two versions
    # of a board, or project the facts onto an accessory or a sibling SKU.
    if len({r.get("role") for r in rows}) != len(rows):
        return None
    fields = ("product", "sku", "evidence_path", "evidence_sha256", "evidence_source_rev")
    if not all(drawing.get(k) for k in fields):
        return None
    for r in rows:
        if (
            r["collection"] != media.DRAWINGS
            or r.get("source") != "product-media"
            or r.get("evidence_collection") != media.PRODUCTS
            or r.get("product_sources")
            or r.get("source_review")
            or not r.get("evidence_line")
            or not r.get("current_revision")
            or r.get("revision") != r.get("current_revision")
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
    """Return a drawing and an independently citable product row, or no match."""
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
