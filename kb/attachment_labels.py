"""Match an explicit interface label on a product page, without claiming compatibility."""

from __future__ import annotations

import hashlib
import re
import stat
from typing import NamedTuple

from . import catalog, media
from .linked_attachments import _owner
from .originals import blob_path

_FLAGS = re.ASCII | re.IGNORECASE
_LABEL = r"(?P<bus>i[2²]c|i[2²]s|uart|usb|spi|rs[- ]?485|rs[- ]?232|can)"
_OWNER = r"(?P<owner>.{1,150}?)"
_REQUESTS = [
    re.compile(form, _FLAGS)
    for form in (
        (
            rf"(?:请)?(?:给我|找一下|发我|求|要|列出)?\s*{_OWNER}\s*(?:的)?(?:产品)?页(?:面)?[上中]?\s*"
            rf"(?:标题|图注|标签)(?:中)?(?:包含|含有|含|标有|写着)\s*{_LABEL}\s*(?:的)?\s*(?P<kind>.{{1,25}})"
        ),
        (
            rf"(?:(?:please|can you|could you)\s+)?(?:(?:send|find|get|list|show|share|download)\s+)?"
            rf"(?:me\s+)?(?:the\s+)?(?P<kind>.{{1,26}}?)\s+label(?:l)?ed\s+{_LABEL}\s+"
            rf"(?:on|from)\s+(?:the\s+)?{_OWNER}\s+(?:product\s+)?page"
        ),
        (
            rf"{_OWNER}\s*の(?:製品)?ページにある\s*{_LABEL}\s*(?:表記|と表記された)の?"
            r"\s*(?P<kind>.{1,24}?)(?:をください|を下さい|をお願いします)?"
        ),
    )
]
_TYPES = [
    (media.PDFS, r"(?:(?:通信)?协议|通信仕様(?:書)?|protocol)(?:の)?(?:\s*pdf)?"),
    (media.MANUALS, r"(?:数据手册|芯片手册|データシート|data[- ]?sheet)(?:\s*pdf)?"),
    (media.DRAWINGS, r"(?:原理图|电路图|回路図|schematic)(?:\s*pdf)?"),
    (media.IMAGES, r"插图|附图|配图|图片|画像|挿絵|illustration|image|picture"),
]


def _matches(row, collection, bus):
    info = row.get("media") or {}
    if (
        row.get("collection") != collection
        or row.get("source") != "product-media"
        or row.get("availability") != "available"
        or not row.get("sha256")
        or not (row.get("evidence_collection") == media.PRODUCTS or row.get("product_sources"))
        or info.get("legacy")
        or info.get("language_proof")
    ):
        return False
    role = row.get("role")
    if collection == media.IMAGES:
        if row.get("kind") != "image" or role != "illustration":
            return False
    elif row.get("ext") != "pdf":
        return False
    elif collection == media.PDFS:
        if info.get("context") != "protocol_section" or role not in {"manual", "protocol", "other"}:
            return False
    elif collection == media.MANUALS:
        if role != "component":
            return False
    elif row.get("kind") != "schematic_pdf" or role == "block_diagram":
        return False
    # Match the actual label. Do not borrow a bus from the question's owner,
    # the asset's path, its subject, an adjacent link or a different page.
    text = catalog._spelling(info.get("label") or "")
    text = re.sub(r"\.(?:png|jpg|jpeg|webp|gif|pdf)$", "", text)
    token = bus.replace("rs", "rs[- ]?")
    return bool(re.search(r"(?<![a-z0-9+/.])" + token + r"(?![a-z0-9+/.])", text))


def bound_label(store, row, cite):
    """A shared original may have a different printed title on every host page."""
    if not cite or cite["collection"] != media.PRODUCTS:
        return False
    if not (row.get("product_sources") or row.get("drawing_sources")):
        return True
    try:
        path = blob_path(store, cite["sha256"])
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 4 * 1024 * 1024:
            return False
        with path.open("rb") as f:
            raw = f.read(info.st_size + 1)
        if hashlib.sha256(raw).hexdigest() != cite["sha256"]:
            return False
        line = cite["line_start"]
        lines = raw.decode("utf-8-sig").splitlines()
        if not 1 <= line <= len(lines):
            return False
        # The first binding supplied the catalog label. Require one link
        # only and its whole caption on the authorized page's own line.
        titles = re.findall(r"\[([^\[\]]+)\]\(", lines[line - 1])
        return titles == [row["media"]["label"]]
    except (OSError, ValueError):
        return False


class Label(NamedTuple):
    collection: str
    owner: str
    bus: str

    def select(self, assets, query, *, verified=None):
        filters = catalog._validate(query.filters)
        missing = {"outcome": "not_found", "resolved_filters": filters, "results": []}
        if (
            query.include_history
            or query.collections
            and self.collection not in query.collections
            or query.evidence_collections
            and media.PRODUCTS not in query.evidence_collections
            or not assets
        ):
            return missing
        owner = _owner(assets, self.owner)
        if not owner or owner[1].strip():
            return missing
        scope, _ = owner
        if any(k in filters and not catalog._equal(k, filters[k], v) for k, v in scope.items()):
            return missing
        filters = {**filters, **scope}
        rows = [
            row
            for row in catalog.filter_assets(assets, filters)
            if _matches(row, self.collection, self.bus) and (verified is None or verified(row, filters))
        ]
        if not rows:
            return missing
        rows.sort(key=lambda r: (r.get("evidence_line", 0), r["asset_id"]))
        result = {
            "outcome": "found",
            "results": rows,
            "resolved_filters": filters,
            "match_scope": "attachment_label",
            "review_required": True,
        }
        if len(rows) > 1 and query.selection != "list":
            result.update(outcome="ambiguous", clarification="多个附件含有该标记，请确认文件和版次。")
        return result


def request(q):
    if not q or len(q) > 300 or not re.search(r"页|ページ|page", q, _FLAGS):
        return None
    text = catalog._spelling(q).rstrip(" ?。.")
    for form in _REQUESTS:
        if m := form.fullmatch(text):
            for col, pattern in _TYPES:
                if re.fullmatch(pattern, m["kind"]):
                    return Label(col, m["owner"].strip(), re.sub("[- ]", "", m["bus"]))
    return None
