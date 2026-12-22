"""Resolve a named product-page attachment from its visible, current caption.

A user may describe why they want a file or use its link text instead of
its basename. Never use a directory name, text snippets, or document
popularity as evidence of product ownership.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import attachment_words, catalog, dimensions, identity, media, protocol_files

_FLAGS = re.ASCII | re.IGNORECASE
_PACKAGE = re.compile(r"压缩包|驱动包|固件|\b(?:zip|bin|rar|7z|dmg|exe)\b", _FLAGS)


@dataclass(frozen=True)
class Target:
    family: str
    names: frozenset[str]
    kind: re.Pattern


def _target(family, pattern, *collections):
    return Target(family, frozenset(collections), re.compile(pattern, _FLAGS))


_DESIGNS = "design-sources"
_TARGETS = (
    _target("footprint", r"\bkicad\s*(?:的)?\s*(?:封装(?:库)?|footprint)", _DESIGNS),
    _target("schematic", r"(?:原理图|电路图|回路図|\b(?:circuit\s+)?schematics?\b)", media.DRAWINGS),
    _target(
        "dimension",
        r"(?:标|机械|外形|模型)?尺寸(?:图纸?|图)?|外形寸法図|\b(?:mechanical\s+)?dimensions?\b",
        media.PDFS,
    ),
    _target("pinout", r"\b(?:full\s+)?pin\s*(?:map|out)\b|引脚图", media.PDFS),
    _target("certificate", r"证书|认证书|\bcertificate\b", media.PDFS),
    _target("tutorial", r"\bquick[ -]?start\b|快速(?:指南|入门)", media.PDFS, media.MANUALS),
    _target(
        "manual",
        r"用户手册|使用手册|操作手册|使用说明书?|说明书|\buser(?:'s)? manual\b",
        media.PDFS,
        media.MANUALS,
    ),
    _target("protocol", r"协议(?:附件)?|\bprotocols?\b", media.PDFS),
    _target(
        "sheet",
        r"(?:数据|芯片)?手册|芯片资料|规格书|データシート|\b(?:data[ -]?sheets?|manuals?)\b",
        media.MANUALS,
        media.PDFS,
    ),
    _target("table", r"参考表|\breference table\b", media.PDFS),
)
# Reject instructions to skip parts and substitutions for missing editions.
_UNSAFE = re.compile(
    r"不含|不需要|不要|除外|排除|不用|别给|随便|旧版|历史|过期|换成|代替|"
    r"原理图(?:源文件|工程|说明)|\b(?:except|without|instead|not|previous|archived|history|source)\b",
    _FLAGS,
)


def target(query):
    q = query.q
    if (
        not attachment_words.requested(q)
        or query.include_history
        or query.evidence_collections
        and media.PRODUCTS not in query.evidence_collections
        or _UNSAFE.search(q)
        or media.page_request(q)
        or protocol_files.nested_request(q)
        or dimensions.file_part(q)
    ):
        return None
    # A question about an unknown firmware version can still ask for the
    # available protocol documents. Never infer which version is installed.
    if _PACKAGE.search(q.replace("看不到固件版本", "")):
        return None
    for t in _TARGETS:
        if t.kind.search(q):
            if t.family in {
                "dimension",
                "pinout",
                "table",
                "certificate",
                "tutorial",
            } and not re.search(r"\bpdf\b|证书", q, _FLAGS):
                return None
            return t
    return None


def _owner(assets, text):
    labels = catalog._labels(assets, text, mentions_only=True)
    for model in assets.owners:
        if "-" in model and (alias := model.replace("-", " ")) in text and alias not in assets.labels:
            labels.setdefault(alias, set()).update(assets.labels.get(model, ()))
    hits = catalog._model_spans(text, labels)
    if not hits:
        # Keep a complete version or model number even when a Unit name is
        # shortened. Never infer a model from a bare chip or partial SKU.
        for model in assets.owners:
            short = model.removeprefix("unit ")
            if short == model or short not in text or len(short) < 4 or not re.search(r"\d", short):
                continue
            if short not in assets.labels:
                labels.setdefault(short, set()).update(assets.labels.get(model, ()))
        hits = catalog._model_spans(text, labels)
    if len(hits) != 1:
        return None
    start, end, key = hits[0]
    if len(labels[key]) != 1 or catalog._WRONG_SERIES.search(text[:start]):
        return None
    # A suffix on the product that was not consumed by the visible
    # model must not turn into a coincidentally matching file revision.
    if re.match(r"\s*(?:v\d+|\d+\.\d+)", text[end:], _FLAGS):
        return None
    (name,) = labels[key]
    filters = {"product": name}
    if key in assets.skus:
        filters["sku"] = assets.skus[key]
    return filters, text[:start] + " " + text[end:]


def _accepts(target, row):
    role = row.get("role")
    if (
        not (row.get("evidence_collection") == media.PRODUCTS or row.get("product_sources"))
        or row.get("media", {}).get("legacy")
        or row.get("availability") != "available"
    ):
        return False
    if target.family == "footprint":
        return (
            row.get("kind") == "design_source" and role == "footprint" and row.get("ext") == "kicad_mod"
        )
    if row.get("source") != "product-media" or row.get("ext", "").lower() != "pdf":
        return False
    if target.family == "schematic":
        return row.get("kind") == "schematic_pdf" and role != "block_diagram"
    if target.family == "tutorial":
        return role in {"tutorial", "component"} and target.kind.search(_caption(row))
    if target.family == "manual":
        return role in {"manual", "component"} and target.kind.search(_caption(row))
    if target.family == "sheet":
        return role in {"manual", "component"}
    if target.family == "certificate" and _badge(row):
        return role == "other"
    if target.family in {"protocol", "table", "certificate"}:
        return role == "other" and target.kind.search(_caption(row))
    return role == target.family


def _badge(row):
    # A short certification link must itself be named in the question.
    label = catalog._spelling(row.get("media", {}).get("label") or "")
    return label if label in {"fcc", "rohs", "ce", "ptcrb"} else None


def _caption(r):
    # A basename can contain a different owner's SKU, a PCB revision,
    # or a date. Only the printed link and curated subject supply terms.
    text = " ".join(filter(None, (r.get("media", {}).get("label"), r.get("subject"))))
    return catalog._spelling(text).replace("_", " ")


def select(assets, query, t):
    # The view has already been restricted by the caller's file grants.
    if not assets:
        return None
    text = identity.normalized(catalog._query_text(query.q))
    owner = _owner(assets, text)
    if not owner:
        return None
    filters, rest = owner
    if "dual button" in catalog._spelling(filters["product"]):
        rest = rest.replace("双按钮", " ")
    if any(
        k in query.filters and not catalog._equal(k, query.filters[k], v) for k, v in filters.items()
    ):
        return None
    filters = {**query.filters, **filters}
    visible = catalog.filter_assets(assets, filters)
    terms = attachment_words.qualifiers(rest, t)
    if terms is None:
        return None
    qualifiers = [term for term in terms if not _VERSION.fullmatch(term)]
    if any(_MODEL_SUFFIX.fullmatch(term) for term in qualifiers):
        return None
    if not qualifiers and t.family == "sheet":
        return None
    rows = [r for r in visible if _accepts(t, r) and _supported(r, terms)]
    if t.family in {"manual", "tutorial"} and not qualifiers:
        # A chip manual is not a substitute for the product's own
        # instructions. A component needs a separately requested part.
        rows = [r for r in rows if r.get("role") != "component"]
    if t.family == "certificate":
        rows = [r for r in rows if not _badge(r) or _badge(r) in terms]
    if t.family == "dimension" and "本体" in rest:
        # A loose request for the body cannot select a part or settle a
        # reviewed measurement conflict. Require an unqualified product label.
        if len(rows) != 1 or dimensions.binding(rows[0]):
            return None
        label = catalog._spelling(rows[0].get("media", {}).get("label") or "")
        if not re.fullmatch(
            re.escape(catalog._spelling(filters["product"])) + r"\s*(?:模型)?尺寸(?:图)?\s*(?:pdf)?",
            label,
        ):
            return None
    if not rows:
        return None
    if (
        len(rows) == 1
        and t.family == "schematic"
        and not qualifiers
        and rows[0].get("role") in {"accessory", "base", "expansion", "adapter"}
        and not (
            rows[0].get("role") == "base"
            and "base" in catalog._spelling(filters["product"]).split()
            and rows[0].get("subject") == filters["product"]
        )
    ):
        # A standalone accessory label must not answer a request for its host.
        return None
    rows.sort(
        key=lambda r: (
            t.family == "sheet"
            and len(terms) == 1
            and catalog._spelling(r.get("subject") or "") != terms[0],
            r.get("evidence_line", 0),
            r["asset_id"],
        )
    )
    answer = {"results": rows, "resolved_filters": filters, "outcome": "found"}
    if len(rows) > 1:
        # Multiple links on the requested page may name the exact same
        # edition. Preserve every citation and never combine versions.
        editions = {
            (r["sha256"], r.get("version"), r.get("hardware_version"), r.get("distribution_notice"))
            for r in rows
        }
        if len(editions) == 1 and rows[0]["sha256"] and t.family == "tutorial":
            answer["distinct_originals"] = 1
        elif query.selection != "list":
            answer.update(outcome="ambiguous", clarification=_clarify(t, rows))
    return answer


def _clarify(t, rows):
    if t.family == "schematic":
        return "同一产品有多份电路图，请选择需要的板件或附件名称。"
    if t.family == "protocol":
        return "请核对固件对应的协议版本，再选择附件。"
    return catalog._clarify(rows)


_MODEL_SUFFIX = re.compile(
    r"(?:mini|pro|plus|ultra|lite|max|xl|se|s|hd|adv|nano|core|basic)\d*", _FLAGS
)
_VERSION = re.compile(r"v\d+(?:\.\d+)*|\d+\.\d+(?:\.\d+)*", _FLAGS)
_PART_CODE = re.compile(r"(?:[acdkmstu]\d{3}|(?:ai|dk)-?\d{3})(?:-[a-z0-9-]+)?", _FLAGS)
_EDITION = re.compile(
    r"(?:\b(?:manual|datasheet|protocol|guide)\b|手册|协议|规格书)[ -]*(v\d+(?:\.\d+)*)\b", _FLAGS
)


def _edition(row, term, label):
    # A version in prose never overrides structured document/hardware metadata.
    versions = [k for k in ("version", "hardware_version") if row.get(k)]
    if versions:
        return any(catalog._equal(k, row[k], term) for k in versions)
    # A printed manual edition can be more specific than the catalog.
    # It does not establish a particular hardware revision.
    return row.get("role") in {"component", "manual", "other"} and term in _EDITION.findall(label)


def _supported(row, terms):
    label = _caption(row)
    for term in terms:
        # A chip can have the shape of a device SKU. Only a separately
        # named chip with its own printed datasheet label qualifies.
        if _PART_CODE.fullmatch(term) and not (
            row.get("collection") == media.MANUALS
            and row.get("role") == "component"
            and catalog._fold(row.get("subject")) == term
            and catalog._word_spans(catalog._fold(row.get("media", {}).get("label")), [term])
        ):
            return False
        if _VERSION.fullmatch(term):
            if not _edition(row, term, label):
                return False
            continue
        if term.isascii():
            if not catalog._word_spans(label, [term]) and not (
                term in {"fcc", "ce", "ptcrb", "at"} and term in label.replace("-", " ").split()
            ):
                return False
        elif term not in label:
            return False
    return True
