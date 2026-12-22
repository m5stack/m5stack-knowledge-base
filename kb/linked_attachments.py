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
        r"(?:标|机械|外形|模型)?尺寸(?:图纸?|图)?|(?:外形)?寸法図|\b(?:mechanical\s+)?dimensions?\b",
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
    _target("protocol", r"(?:通信|控制)?协议(?:附件)?|\bprotocols?\b", media.PDFS),
    _target("interface", r"通信手册", media.PDFS),
    _target("command", r"指令表", media.PDFS, media.MANUALS),
    _target("comparison", r"(?:系列)?(?:对比|比较)表", media.PDFS),
    _target(
        "sheet",
        r"(?:数据|芯片)?手册|芯片资料|规格书|データシート|マニュアル|\b(?:data[ -]?sheets?|manuals?)\b|(?=\bdescription linked from\b)",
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


_BUSES = {"i2c", "i2s", "rs485", "rs232", "spi", "uart", "can"}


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
            short = re.sub(r"^(?:unit|module(?:13\.2)?) ", "", model)
            if short == model or short not in text or len(short) < 4:
                continue
            # An interface by itself does not identify a board. Compound
            # words with a final acronym are eligible even without digits.
            if short in _BUSES or not (
                re.search(r"\d", short)
                or any(
                    re.search(r"[a-z][A-Z]{2,}", name.split()[-1])
                    for name in assets.labels.get(model, ())
                )
            ):
                continue
            if short not in assets.labels:
                labels.setdefault(short, set()).update(assets.labels.get(model, ()))
        hits = catalog._model_spans(text, labels)
    if len(hits) != 1:
        return None
    start, end, key = hits[0]
    if (
        len(labels[key]) != 1
        or catalog._WRONG_SERIES.search(text[:start])
        or identity.edition_marker(text[:start] + " " + text[end:])
    ):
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


def has_owner(assets, q):
    return bool(assets and _owner(assets, identity.normalized(catalog._query_text(q))))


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
    if target.family == "interface":
        return role == "manual" and re.search(
            r"(?:\b(?:spi|i2c|uart|rs485|can|protocol)\b|通信|协议)", _caption(row), _FLAGS
        )
    if target.family == "command":
        return role in {"component", "manual", "other"} and re.search(
            r"(?:\bcommand\b|指令表)", _caption(row), _FLAGS
        )
    if target.family == "comparison":
        return role == "other" and re.search(r"产品区别|比较|对比|\bcompared?\b", _caption(row))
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
    return re.sub(r"(?:\.pdf)+(?=\s|$)", "", catalog._spelling(text).replace("_", " "))


_DATASHEET = re.compile(r"数据手册|データシート|\bdata[ -]?sheet\b", _FLAGS)
_REGISTERS = re.compile(r"寄存器|レジスタ|\bregisters?\b", _FLAGS)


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
    rest = attachment_words.product_context(rest, catalog._spelling(filters["product"]))
    terms = attachment_words.qualifiers(rest, t)
    if terms is None:
        return None
    qualifiers = [term for term in terms if not _VERSION.fullmatch(term)]
    if not qualifiers and t.family == "sheet":
        return None
    rows = [r for r in visible if _accepts(t, r) and _supported(r, terms)]
    if t.family == "sheet" and _DATASHEET.search(rest) and not _REGISTERS.search(rest):
        # A separate register listing can bear exactly the same chip name.
        # Never use that narrower document as the requested datasheet.
        rows = [r for r in rows if _DATASHEET.search(_caption(r)) or not _REGISTERS.search(_caption(r))]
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
            t.family == "manual" and r.get("role") != "manual",
            r.get("evidence_line", 0),
            r["asset_id"],
        )
    )
    answer = {"results": rows, "resolved_filters": filters, "outcome": "found"}
    if len(rows) > 1:
        # Multiple links on the requested page may name the exact same
        # edition. Preserve every citation and never combine versions.
        editions = {
            (
                r["sha256"],
                r.get("version"),
                r.get("hardware_version"),
                r.get("locale"),
                r.get("distribution_notice"),
                r.get("media", {}).get("context"),
            )
            for r in rows
        }
        if (
            len(editions) == 1
            and rows[0]["sha256"]
            and (
                t.family == "tutorial"
                or t.family in {"manual", "sheet"}
                and len({catalog._spelling(r.get("media", {}).get("label") or "") for r in rows}) == 1
                and len({r.get("filename") for r in rows}) == 1
            )
        ):
            answer["distinct_originals"] = 1
        elif query.selection != "list":
            answer.update(outcome="ambiguous", clarification=_clarify(t, rows))
    return answer


def _clarify(t, rows):
    if t.family == "schematic":
        return "同一产品有多份电路图，请选择需要的板件或附件名称。"
    if t.family == "protocol":
        return "请核对固件对应的协议版本，再选择附件。"
    if t.family == "interface":
        return "请确认通信接口及需要的手册或协议版次。"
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


_LOCALES = {"中文": {"zh", "cn", "zh_cn"}, "英文": {"en", "en_us"}, "日文": {"ja", "jp", "ja_jp"}}


def _language(row, term):
    """Only use a dedicated language marker, never a substring of a part."""
    codes = _LOCALES[term]
    if locale := row.get("locale"):
        return locale.lower().replace("-", "_") in codes
    stem = row.get("filename", "").rsplit(".", 1)[0].lower()
    indicators = set(re.split(r"[-_ .]+", stem)) & {"cn", "zh", "en", "jp", "ja"}
    return bool(indicators) and indicators <= codes


def _supported(row, terms):
    label = _caption(row)
    for term in terms:
        if term in _LOCALES:
            if not _language(row, term):
                return False
            continue
        if term in _BUSES:
            # A bus is often appended to the product with a hyphen. A
            # part number ending in more digits is a different identifier.
            if not re.search(r"(?<![a-z0-9+/.])" + term + r"(?![a-z0-9+/.])", label, _FLAGS):
                return False
            continue
        term = term.replace("_", " ")
        # Chip names such as MAX232 and K210 resemble product variants
        # and SKUs. Only independent, exactly labelled chips qualify.
        if (_PART_CODE.fullmatch(term) or _MODEL_SUFFIX.fullmatch(term)) and not (
            any(c.isdigit() for c in term)
            and row.get("collection") == media.MANUALS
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
