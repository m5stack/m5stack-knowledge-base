"""Find the files cited by a product's communications section.

Keep the product, the embedded document and its own attachments distinct.
An occurrence in a section supports discovery, never device compatibility.
"""

from __future__ import annotations

import re

from . import catalog, media
from .originals import verified_bytes
from .parsers import PARSER_VERSION

_FLAGS = re.ASCII | re.IGNORECASE
_TOPIC = re.compile(r"协议|寄存器|AT\s*指令集|\b(?:protocols?|registers?)\b", _FLAGS)
_PROSE = re.compile(
    r"如何|怎么|为什么|是什么|多少|什么|波特率|地址|教程|原理图|引脚图|文档中心|服务|"
    r"\b(?:how|what|baud|address|uiflow|mcp|tutorials?|examples?)\b",
    _FLAGS,
)
_PICTURE = re.compile(r"图(?:片)?|\b(?:images?|diagrams?|figures?)\b", _FLAGS)
_PDF = re.compile(r"\bpdfs?\b", _FLAGS)
_MD = re.compile(r"\bmarkdown\b", _FLAGS)
_ATTACHMENT = re.compile(r"附件|附档|手册|\b(?:attachments?|manuals?)\b", _FLAGS)
_LIST = re.compile(r"列出|所有|全部|清单|\b(?:list|all)\b", _FLAGS)
_OWNER = re.compile(
    r"^(?:请|帮我|给我|发我|把|下载|取回|列出|查看|查找|获取|查一下|找一下|"
    r"(?:please |list |download |get |show |me |the |all )|\s)+"
)
_BUS = re.compile(r"\b(?:i2c|uart|esp[- ]?now|at|rs-?485|can|spi|i2s|modbus)\b|串口", _FLAGS)
_VERSION = re.compile(r"(?<![a-z0-9])v[ ]?\d+(?:\.\d+)*(?![.a-z0-9])", _FLAGS)
_NESTED = re.compile(r"协议(?:文档|页|正文)|\bprotocol pages?\b", _FLAGS)
_REFERENCES = re.compile(
    r"协议(?:文档|页|正文).{0,8}(?:引用|所引|列出|链接)|协议页的?附件|"
    r"\b(?:cited|linked|referenced) (?:by|on|in) (?:the )?(?:\w+ )?protocol page\b",
    _FLAGS,
)
_DIRECT = re.compile(r"产品页|协议章(?:节)?|\bproduct pages?\b", _FLAGS)


def nested_request(q):
    """A product-page link cannot satisfy a reference inside another document."""
    return bool(_NESTED.search(q) or _REFERENCES.search(q))


def request(q):
    if (
        not _TOPIC.search(q)
        or _PROSE.search(q)
        or re.search(r"\.(?:pdf|png|jpeg|webp|gif|md)\b", q, _FLAGS)
    ):
        return None
    if _MD.search(q):
        return {media.PROTOCOLS}
    where = set()
    if _PDF.search(q):
        where.add(media.PDFS)
    if _PICTURE.search(q):
        where.add(media.IMAGES)
    if where:
        return where
    if _ATTACHMENT.search(q):
        return {media.PDFS} if "手册" in q else {media.PDFS, media.IMAGES}
    return None


def _target_owner(sources, rows, text):
    """Resolve the complete device label before filtering by files or chip titles.

    A shared protocol title can contain a hardware version too. A shorter
    owner must never consume that version as a qualifier on the protocol.
    """
    best = 0
    owners = set()
    for row in (*sources, *rows):
        if row.get("evidence_collection") == media.PROTOCOLS:
            continue
        for owner in row.get("protocol_sources") or (row,):
            pair = owner.get("product"), owner.get("sku")
            if not all(pair) or pair in owners:
                continue
            names = list(pair)
            if "所在产品页" in text:
                names.extend(s.strip() for s in pair[1].split("/"))
            for label in map(catalog._spelling, names):
                n = len(label)
                if n < best or not n or not text.startswith(label):
                    continue
                if re.match(r"[a-z0-9._+-]", text[n:]):
                    continue
                if n > best:
                    best = n
                    owners.clear()
                owners.add(pair)
    rest = text[best:].strip()
    if re.match(r"(?:v\s*\d|(?:pro|lite|plus|adv|mini|max)\b)", rest, _FLAGS):
        return set(), rest
    return owners, rest


def _owners(row, pairs, filters):
    """Only complete published pairs. Never cross-join a shared file's lists."""
    for owner in row.get("protocol_sources") or (row,):
        if (owner.get("product"), owner.get("sku")) not in pairs:
            continue
        if all(
            k not in filters or catalog._spelling(filters[k]) == catalog._spelling(owner[k])
            for k in ("product", "sku")
        ):
            yield owner


def _proof(pages, owner):
    ref = pages.get(owner.get("evidence_path"))
    if (
        ref
        and ref.get("availability") == "available"
        and ref.get("parse_status") == "ready"
        and ref.get("indexed_version") == PARSER_VERSION
        and owner.get("evidence_line")
        and ref.get("source_rev") == owner.get("evidence_source_rev")
        and ref.get("sha256") == owner.get("evidence_sha256")
        and ref.get("product") == owner["product"]
        and owner["sku"] in catalog._skus(ref)
    ):
        return ref


def _context(store, db, page, source):
    """Use only the nearest heading and adjacent unlinked, short caption."""
    lines = verified_bytes(store, db, page).decode("utf-8-sig").splitlines()
    previous = lines[: source["evidence_line"] - 1]
    heading = next(
        (line.lstrip("# ").strip() for line in reversed(previous) if re.match(r"^#{1,6}\s+", line)), ""
    )
    caption = next((line.strip(" -*\t") for line in reversed(previous) if line.strip()), "")
    if len(caption) > 64 or any(c in caption for c in "<[]>|#"):
        caption = ""
    return heading, caption


def _plain(s):
    s = catalog._spelling(s).replace("_", " ").replace("串口", "uart").replace("rs-485", "rs485")
    s = re.sub(r"\s+series(?=[_ ]at\b)", " ", s, flags=_FLAGS)
    s = re.sub(r"\b(?:communication +)?protocols?\b", "协议", s, flags=_FLAGS)
    s = re.sub(r"(?:通信|通讯|控制)协议", "协议", s)
    s = re.sub(r"\bcommand +manual\b|指令手册", "命令手册", s, flags=_FLAGS)
    return "".join(s.split())


def _target(text):
    text = _LIST.sub(" ", text)
    text = re.sub(
        r"所在产品页|产品页|章节|协议页|协议文档|协议正文|引用的?|内置固件|里的?|中的?|附图|附件|图片?|文件|原件|的|版协议",
        lambda m: "协议" if m[0] == "版协议" else " ",
        text,
    )
    text = re.sub(
        r"\b(?:markdown|images?|attachments?|pdfs?|files?|diagrams?|figures?)\b",
        " ",
        text,
        flags=_FLAGS,
    )
    return text.strip(" ?？。")


def _other_owner(parent, owner, label, specific):
    """Retain withdrawn labels as exclusions only. Never infer a new binding."""
    pairs = parent.get("_published_owners") or [
        (p["product"], p["sku"]) for p in parent.get("protocol_sources", ())
    ]
    if not pairs:
        return False
    # Protect overlapping labels such as T1 / T1-V11 and Tool / Tool v1.1.
    text = catalog._spelling(label).replace("_", " ")
    for index, field in ((1, "sku"), (0, "product")):
        if field == "product" and not specific and not re.search("专用|仅限|only", text):
            continue
        names = sorted({catalog._spelling(p[index]) for p in pairs}, key=len, reverse=True)
        pattern = r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, names)) + r")(?![a-z0-9])"
        mentioned = set(re.findall(pattern, text, _FLAGS))
        if mentioned and catalog._spelling(owner[field]) not in mentioned:
            return True
    return False


def _matches(store, db, row, parent, page, owner, rest):
    """Resolve qualifiers locally. Never drop an unknown module, version or bus."""
    markdown = row["collection"] == media.PROTOCOLS
    embedded = parent is not None
    if _NESTED.search(rest) and not embedded:
        return False
    if _DIRECT.search(rest) and embedded:
        return False
    firmware = "内置固件" in rest
    requested = {_plain(bus) for bus in _BUS.findall(rest)}
    versions = {_plain(v) for v in _VERSION.findall(rest)}
    if firmware and (embedded or markdown):
        return False
    if not embedded and not markdown:
        if row.get("media", {}).get("context") != "protocol_section" and not firmware:
            return False
        if row.get("evidence_collection") != media.PRODUCTS:
            return False
    phrases = []
    if embedded or markdown:
        protocol = parent or row
        title = protocol.get("title", "")
        stem = protocol["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        phrases = [title, stem]
        listed = {_plain(bus) for bus in _BUS.findall(title + " " + stem)}
        if not requested <= listed:
            return False
    if not markdown:
        label = row.get("media", {}).get("label") or ""
        phrases.append(label)
        mentioned = {_plain(bus) for bus in _BUS.findall(label.replace("_", " "))}
        # A request for the references *on* a given bus page includes
        # all links on that page. A request for the protocol itself
        # must not return a clearly different bus or a sibling product.
        if embedded and not _REFERENCES.search(rest):
            if requested and mentioned and not requested <= mentioned:
                return False
            if _other_owner(parent, owner, label, bool(requested or versions)):
                return False
            labeled = {_plain(v) for v in _VERSION.findall(label.replace("_", " "))}
            if versions and labeled and not versions <= labeled:
                return False
        if not embedded and row["collection"] != media.IMAGES and not requested <= mentioned:
            return False
    target = _plain(_target(rest))
    qualifier = target.removeprefix("协议").removesuffix("协议")
    diagram = not qualifier and re.search(r"协议图(?!片)", rest)
    if firmware or (
        not embedded and not markdown and (diagram or qualifier) and row["collection"] == media.IMAGES
    ):
        heading, caption = _context(store, db, page, owner)
        if firmware and heading != "内置固件":
            return False
        phrases.extend([heading, caption])
        if not requested <= {_plain(bus) for phrase in phrases for bus in _BUS.findall(phrase)}:
            return False
    if diagram and not any(re.search("协议图|时序|寄存器|帧格式|数据帧", phrase) for phrase in phrases):
        return False
    if versions and not versions <= {_plain(v) for phrase in phrases for v in _VERSION.findall(phrase)}:
        return False
    if not qualifier:
        return True
    # A bus alone qualifies the parent protocol, not the device.
    if (embedded or markdown) and any(_plain(bus) == qualifier for bus in _BUS.findall(rest)):
        return True
    if (
        "协议" in target
        and not target.startswith("协议")
        and not (embedded or markdown)
        and row["collection"] == media.PDFS
    ):
        return any(target in _plain(phrase) for phrase in phrases)
    return any(qualifier in _plain(phrase) for phrase in phrases)


def select(store, db, assets, sources, query, *, citation):
    criteria = catalog._validate(query.filters)
    filters = {k: v for k, v in criteria.items() if k not in {"sku", "product"}}
    items = catalog.filter_assets(
        assets.protocol_records if assets else [], filters, query.include_history
    )
    parents = media.protocol_parents(items, sources, images=True)
    pages = {r["path"]: r for r in sources if r["collection"] == media.PRODUCTS}
    text = _OWNER.sub("", catalog._spelling(query.q))
    targets, rest = _target_owner(
        [*sources, *parents.values()], assets.protocol_records if assets else (), text
    )
    # A whole-page request may include a narrower, explicitly published file.
    # Never turn its sibling's code into an equivalent spelling.
    for page in pages.values():
        if (page.get("product"), page.get("sku")) in targets and "/" in (page.get("sku") or ""):
            targets.update((page["product"], sku) for sku in catalog._skus(page))
    rows = []
    pairs = set()
    for row in items:
        parent = parents.get(row["asset_id"])
        if row.get("evidence_collection") == media.PROTOCOLS and not parent:
            continue
        if parent and (
            parent.get("availability") != "available"
            or parent.get("parse_status") != "ready"
            or parent.get("indexed_version") != PARSER_VERSION
            or not row.get("evidence_line")
        ):
            continue
        for owner in _owners(parent or row, targets, criteria):
            page = _proof(pages, owner)
            if row["collection"] == media.PROTOCOLS:
                if query.evidence_collections and media.PRODUCTS not in query.evidence_collections:
                    continue
            elif not page:
                continue
            if not _matches(store, db, row, parent, page, owner, rest):
                continue
            match = dict(row, review_required=True, match_scope="protocol_section")
            if parent:
                # Only include the product requested, even if the embedded
                # document is used by other products. The first citation on
                # the attachment must still lead to its own protocol line.
                match["protocol_origin"] = {
                    "product": owner["product"],
                    "sku": page["sku"],
                    "citation": citation(
                        page, media.PRODUCTS, page["source_rev"], owner["evidence_line"]
                    ),
                }
            rows.append(match)
            pairs.add((owner["product"], owner["sku"]))
            break
    if len(pairs) == 1:
        product, sku = next(iter(pairs))
        criteria = dict(criteria, product=product, sku=sku)
    result = {"resolved_filters": criteria, "results": rows, "outcome": "not_found"}
    if rows:
        several = query.selection == "list" or (query.selection is None and _LIST.search(query.q))
        result.update(review_required=True, match_scope="protocol_section", outcome="found")
        if len(rows) > 1 and (not several or len(pairs) > 1):
            result.update(
                outcome="ambiguous",
                clarification="通信协议中引用了多份资料。请按产品、模块、总线或附件名确认，也可以列出全部引用。",
            )
    return result
