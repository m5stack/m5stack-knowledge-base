"""Per-link dimension reviews. A shared file hash never certifies a different product."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

SCOPES = frozenset({"numeric_conflict", "component_only", "scope_conflict", "measurement_endpoints"})
MEDIA = frozenset({"product-images", "product-pdfs"})
_PARTS = {
    "module": ("主控模组", r"主控(?:模组|模块|板)?"),
    "wall": ("挂墙底座", r"WALL(?:\s*/\s*1515)?|1515|(?:挂墙|壁挂|墙装)(?:底座|支座)?|底座"),
    "brick": ("积木适配件", r"BRICK|(?:积木|乐高|LEGO)(?:适配件|转接件)?"),
    "clip": ("表带固定夹座", r"(?:表带)?(?:固定)?夹座|表带夹"),
    "host": ("主机", r"主机|带屏主机"),
    "controller": ("控制器", r"控制器|控制板"),
    "disc": ("圆盘部件", r"圆盘(?:部件)?"),
    "bracket": ("支架", r"(?:直角)?支架"),
    "motor": ("电机部件", r"电机(?:部件)?|马达"),
    "body": ("本体", r"本体|机身"),
}
# Restrict part selection to the phrase adjacent to the requested dimensions.
_PART = re.compile(
    "(?:"
    + "|".join(f"(?P<{key}>{pat})" for key, (_, pat) in _PARTS.items())
    + r")\s*的?\s*(?=(?:(?:PDF|PNG|JPE?G)\s*)?(?:外形|产品|机械|结构|模型)?尺寸|长宽高)",
    re.IGNORECASE | re.ASCII,
)
_HEADER = [
    "sku",
    "page",
    "page_sha256",
    "line",
    "link_sha256",
    "collection",
    "sha256",
    "spec_line",
    "scope",
    "part",
    "note",
]


@dataclass(frozen=True)
class Review:
    sku: str
    page: str
    page_sha256: str
    line: int
    link_sha256: str
    collection: str
    sha256: str
    spec_line: int
    scope: str
    part: str
    note: str


def _reviews():
    pages, bindings = {}, {}
    with Path(__file__).with_name("dimension_reviews.tsv").open(encoding="utf-8") as stream:
        reader = csv.reader(stream, delimiter="\t")
        if next(reader) != _HEADER:
            raise ValueError("Unknown dimension review schema")
        for values in reader:
            row = dict(zip(_HEADER, values, strict=True))
            review = Review(**(row | {"line": int(row["line"]), "spec_line": int(row["spec_line"])}))
            key = (review.sku, review.page, review.page_sha256)
            ref = (*key, review.line, review.link_sha256, review.collection, review.sha256)
            if (
                not all(
                    re.fullmatch("[a-f0-9]{64}", digest)
                    for digest in (review.page_sha256, review.link_sha256, review.sha256)
                )
                or not review.sku
                or not review.page
                or review.line < 1
                or review.spec_line < 0
                or not 1 <= len(review.note) <= 180
                or not review.note.isprintable()
                or review.collection not in MEDIA
                or review.scope not in SCOPES
                or (review.part != "-" and review.part not in _PARTS)
                or ref in bindings
            ):
                raise ValueError("Invalid dimension review")
            pages.setdefault(key, []).append(review)
            bindings[ref] = review
    return pages, bindings


_PAGES, _BINDINGS = _reviews()
# Never peel a generic word such as 电机 or 底座 off an unrelated model name.
_OWNERS = re.compile(
    r"(?<![a-z0-9_-])(?:"
    + "|".join(re.escape(r.sku) for r in _BINDINGS.values() if r.part != "-")
    + r"|(?:Unit\s*)?(?:Roller(?:CAN|485)(?:-Lite)?|[AD]CSSR)|"
    r"Stick(?:C-Plus2?)?\s*Watch\s*Kit|Stick\s*Watch\s*Accessory\s*Kit|"
    r"Cardputer\s*Accessory\s*Kit)(?![a-z0-9_-])",
    re.IGNORECASE | re.ASCII,
)


def binding(row):
    if (
        row.get("source") != "product-media"
        or row.get("role") != "dimension"
        or row.get("evidence_collection", "products-docs") != "products-docs"
        or row.get("availability") != "available"
        or row.get("distribution_notice")
        or not (media := row.get("media"))
        or media.get("role") != "dimension"
    ):
        return None
    return _BINDINGS.get(
        (
            row.get("sku"),
            row.get("evidence_path"),
            row.get("evidence_sha256"),
            row.get("evidence_line"),
            media.get("link_sha256"),
            row.get("collection"),
            row.get("sha256"),
        )
    )


def part(q):
    if match := _PART.search(q):
        return match.lastgroup
    return None


def file_part(q):
    if _OWNERS.search(q):
        return _PART.search(q)
    return None


def file_notice(store, asset, item):
    from .originals import blob_path, valid_blob

    if not (review := binding(asset)) or item.get("availability") != "available":
        return
    if not valid_blob(blob_path(store, review.sha256), review.sha256, asset["size_bytes"]):
        item.update(dimension_scope="unconfirmed", dimension_note="无法核对原图，请勿用作尺寸依据。")
        return
    if review.part != "-":
        caption = _PARTS[review.part][0] + "尺寸图"
        item["title"] = f"{asset['product']} · {caption}"
        item["media"]["reviewed_caption"] = caption
    if not item.get("source_citation"):
        # An image-only reader may see its subject but not any source-page values.
        item.update(
            dimension_scope="unconfirmed",
            dimension_note="请先核对产品规格和图中部件，不能按此图确定整机尺寸。",
        )
        return
    item.update(dimension_scope=review.scope, dimension_note=review.note)


def _drawing(store, db, asset, review):
    from .originals import ASSET, as_asset, blob_path, valid_blob

    for raw in db.execute(
        ASSET
        + " AND a.sha256=? AND d.collection=? AND a.revision=d.current_revision AND a.availability='available'",
        (review.sha256, review.collection),
    ):
        row = store.serving_asset(as_asset(raw))
        if binding(row) != review or row.get("evidence_source_rev") != asset.get("source_rev"):
            continue
        if not valid_blob(blob_path(store, review.sha256), review.sha256, row["size_bytes"]):
            continue
        pin = {
            k: row[k]
            for k in (
                "collection",
                "asset_id",
                "doc_id",
                "revision",
                "source_rev",
                "size_bytes",
                "sha256",
            )
        }
        return dict(pin, line=review.line)
    return None


def _page(asset):
    return _PAGES.get((asset.get("sku"), asset.get("path"), asset.get("sha256")))


def lookup(idx, candidates, body):
    """A named part needs its own citation, not a package or product size as a fact."""
    from . import knowledge

    if body.attribute or body.include_history or not re.search("尺寸|长宽高|长度|厚度", body.q):
        return None
    query = re.sub(r"^(?:请问|请查|查一下|看看)\s*", "", body.q.strip()).rstrip("?？。 ")
    choices = []
    for asset in candidates.values():
        if asset["collection"] != "products-docs" or not (pages := _page(asset)):
            continue
        names = (asset["sku"], asset["product"], asset["product"].removeprefix("Unit "))
        name = next((n for n in names if n and query.casefold().startswith(n.casefold())), None)
        if not name:
            continue
        rest = query[len(name) :].strip().removeprefix("的").strip()
        target = _PART.match(rest)
        if target and re.fullmatch(
            r"(?:外形|机械|结构|模型)?(?:尺寸|长宽高)(?:是?多少|多大|是多少毫米)?", rest[target.end() :]
        ):
            matches = [r for r in pages if r.part == target.lastgroup]
            if matches:
                selected = min(matches, key=lambda r: (r.collection != "product-images", r.line))
                choices.append((asset, selected.line, selected.part))
        elif re.fullmatch(r"(?:产品)?(?:长度|厚度)(?:是?多少|是多少毫米)?", rest) and any(
            r.scope == "numeric_conflict" and r.spec_line for r in pages
        ):
            choices.append((asset, next(r.spec_line for r in pages if r.spec_line), ""))
    if len(choices) != 1:
        return None
    asset, line, tag = choices[0]
    page = knowledge.read_text(idx, asset, 0, 2000, line=line)
    if not page or not (snippet := page["text"].partition("\n")[0].strip()):
        return None
    label = _PARTS[tag][0] + "尺寸图" if tag else "产品尺寸"
    row = {
        "type": "passage",
        "heading": label,
        "product": asset["product"],
        "sku": asset["sku"],
        "snippet": snippet,
        "review_required": True,
        "citation": knowledge._citation(asset, line, line),
    }
    return {
        "outcome": "found",
        "total": 1,
        "results": [row],
        "resolved_filters": dict(body.filters, sku=asset["sku"]),
    }


def annotate(store, db, user, citation, asset, question="", *, focus=None):
    """Link only a permitted, current illustration to its *own* specification or source line."""
    if asset["collection"] in MEDIA:
        if binding(asset):
            # A text-only PDF citation cannot authorize its product table.
            citation.update(
                dimension_scope="unconfirmed", dimension_note="请对照产品规格核实图中的部件和测量端点。"
            )
        return
    if asset["collection"] != "products-docs":
        return
    pages = _page(asset)
    if not pages:
        return
    start, end = citation.get("line_start", 0), citation.get("line_end", 0)
    if not start or not end:
        return
    # A read may include context before/after the selected part. Never let
    # the first neighbouring link replace the exact one the reader opened.
    if focus and start <= focus <= end:
        start = end = focus
    ordered = [r for r in pages if start <= r.line <= end or start <= r.spec_line <= end]
    if (subject := part(question)) and (matches := [r for r in ordered if r.part == subject]):
        ordered = matches
    elif start != end and len({r.part for r in ordered}) > 1:
        return
    if not ordered:
        return
    # A stale pointer or a denied collection must never reveal values from the drawing.
    citation.update(
        dimension_scope="unconfirmed",
        dimension_note="请核对规格所指的部件和测量端点。不能据此确定整机装配尺寸。",
    )
    if asset.get("revision") != asset.get("current_revision") or "products-docs" not in user.allowed(
        "text.read"
    ):
        return
    allowed = user.allowed("files.read")
    # The same measurement may have an image and a PDF. Do not substitute
    # another part just because the preferred drawing was removed or blocked.
    preferred = min(ordered, key=lambda r: r.line)
    for review in sorted(ordered, key=lambda r: (r.collection != "product-images", r.line)):
        if (review.part, review.scope) != (preferred.part, preferred.scope):
            continue
        if review.collection in allowed and (pin := _drawing(store, db, asset, review)):
            citation.update(
                dimension_scope=review.scope, dimension_note=review.note, dimension_drawing=pin
            )
            return
