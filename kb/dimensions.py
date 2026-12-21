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
    "wall": ("挂墙底座", r"(?:WALL(?:\s*/\s*1515)?|1515|挂墙|壁挂|墙装)\s*(?:底座|支座)?"),
    "brick": ("积木适配件", r"(?:BRICK|积木|乐高|LEGO)\s*(?:底座|适配件|转接件)?"),
    "clip": ("表带固定夹座", r"(?:表带)?(?:固定)?夹座|表带夹"),
    "host": ("主机", r"主机|带屏主机"),
    "controller": ("控制器", r"控制器|控制板"),
    "disc": ("圆盘部件", r"圆盘(?:部件)?"),
    "bracket": ("支架", r"(?:直角)?支架"),
    "motor": ("电机部件", r"电机(?:部件)?|马达"),
    "body": ("本体", r"本体|机身"),
    "base": ("底座", r"底座"),
    "relay": ("继电器本体", r"继电器(?:本体)?"),
}
# Restrict part selection to the phrase adjacent to the requested dimensions.
_PART = re.compile(
    "(?:"
    + "|".join(f"(?P<{key}>{pat})" for key, (_, pat) in _PARTS.items())
    + r")\s*的?\s*(?=(?:(?:PDF|PNG|JPE?G)\s*)?(?:外形|产品|机械|结构|模型|安装)?"
    r"(?:尺寸|长宽高|长度|宽度|高度|厚度|直径|有?多[大长宽高厚]))",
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


def part_match(tag, label):
    return label in {"wall", "brick"} if tag == "base" else tag == label


def multiple_bases(row):
    """An unavailable drawing does not resolve a part ambiguity on its page."""
    review = binding(row)
    if not review:
        return False
    pages = _PAGES.get((review.sku, review.page, review.page_sha256), ())
    return {"wall", "brick"} <= {r.part for r in pages}


def current_file(store, db, user, asset):
    """Verify both sides before using a reviewed subject to select a file."""
    from .files import _citation, _evidence_page
    from .originals import blob_path, valid_blob

    if (
        not (review := binding(asset))
        or asset.get("revision") != asset.get("current_revision")
        or "products-docs" not in user.allowed("text.read")
        or asset["collection"] not in user.allowed("files.read")
    ):
        return None
    rev = asset.get("evidence_source_rev")
    source = _evidence_page(db, "products-docs", review.page, rev, review.page_sha256)
    if (
        not _citation(source, "products-docs", rev, review.line)
        or source["sku"] != review.sku
        or source["product"] != asset.get("product")
        or not valid_blob(
            blob_path(store, review.page_sha256), review.page_sha256, source["size_bytes"]
        )
        or not valid_blob(blob_path(store, review.sha256), review.sha256, asset["size_bytes"])
    ):
        return None
    return review


def file_notice(store, db, user, asset, item):
    if not binding(asset) or item.get("availability") != "available":
        return
    if not item.get("source_citation") or not (review := current_file(store, db, user, asset)):
        message = (
            "历史版本，请按当前产品页重新核对尺寸。"
            if asset.get("revision") != asset.get("current_revision")
            else "无法同时核对图纸与对应产品页，请勿用作尺寸依据。"
        )
        item.update(dimension_scope="unconfirmed", dimension_note=message)
        return
    if review.part != "-":
        caption = _PARTS[review.part][0] + "尺寸图"
        item["title"] = f"{asset['product']} · {caption}"
        item["media"]["reviewed_caption"] = caption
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


def part_fact(asset, body):
    """A product's specification cannot fill gaps in a part-specific query."""
    if asset["collection"] != "products-docs" or not _PART.search(body.q + " " + body.attribute):
        return False
    # A revision change invalidates annotations, not the distinction between
    # an accessory and the assembled product.
    return any(r.sku == asset.get("sku") and r.part != "-" for r in _BINDINGS.values())


def lookup(store, db, user, idx, candidates, body):
    """A named part needs its own citation, not a package or product size as a fact."""
    from . import knowledge

    if (
        body.attribute
        or body.include_history
        or not re.search("尺寸|长宽高|长度|宽度|高度|厚度|直径|多[大长宽高厚]", body.q)
    ):
        return None
    query = re.sub(
        r"^(?:(?:请问|请给我|请查|查一下|看看|能否告诉我|能告诉我|告诉我|我想知道|帮我查)\s*)+",
        "",
        body.q.strip(),
    ).rstrip("?？。 ")
    choices = []
    for asset in candidates.values():
        if asset["collection"] != "products-docs" or not (pages := _page(asset)):
            continue
        names = (asset["sku"], asset["product"], asset["product"].removeprefix("Unit "))
        name = next((n for n in names if n and query.casefold().startswith(n.casefold())), None)
        if not name and body.filters.get("sku") == asset["sku"] and _PART.match(query):
            name = ""
        if name is None:
            continue
        rest = query[len(name) :].strip().removeprefix("的").strip()
        if (
            not re.match(r"[-_.a-z0-9+]", rest, re.IGNORECASE | re.ASCII)
            and re.search("和|与|或|以及|还是|、|除了|不要|不是|排除", rest)
            and _PART.search(rest)
        ):
            return {
                "outcome": "ambiguous",
                "results": [],
                "total": 0,
                "resolved_filters": body.filters,
                "clarification": "涉及多个部件或排除条件，请一次说明一个要核对的部件。",
            }
        target = _PART.match(rest)
        if target and re.fullmatch(
            r"(?:外形|产品|机械|结构|模型|安装)?(?:(?:尺寸|长宽高|长度|宽度|高度|厚度|直径)"
            r"(?:(?:大概|约)?(?:是?多少(?:毫米|mm)?|有?多[大长宽高厚]))?|有?多[大长宽高厚])吗?",
            re.sub(r"\s+", "", rest[target.end() :]).lower(),
        ):
            matches = [r for r in pages if part_match(target.lastgroup, r.part)]
            if matches or any(r.part not in {"-", "body"} for r in pages):
                choices.append((asset, matches, target.lastgroup))
        elif re.fullmatch(r"(?:产品)?(?:长度|厚度)(?:是?多少|是多少毫米)?", rest) and any(
            r.scope == "numeric_conflict" and r.spec_line for r in pages
        ):
            choices.append((asset, next(r.spec_line for r in pages if r.spec_line), ""))
    if len(choices) != 1:
        return None
    asset, source, tag = choices[0]
    resolved = dict(body.filters, sku=asset["sku"])
    if tag:
        missing = {
            "outcome": "insufficient_evidence",
            "results": [],
            "total": 0,
            "resolved_filters": resolved,
        }
        if not source or "products-docs" not in user.allowed("text.read"):
            return missing
        if tag == "base" and len({r.part for r in source}) > 1:
            return {
                **missing,
                "outcome": "ambiguous",
                "clarification": "请说明要查挂墙底座，还是积木适配件。",
            }
        allowed = user.allowed("files.read")
        for option in sorted(source, key=lambda r: (r.collection != "product-images", r.line)):
            if option.collection in allowed and _drawing(store, db, asset, option):
                line, tag = option.line, option.part
                break
        else:
            return missing
    else:
        line = source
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
        "resolved_filters": resolved,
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
    elif subject and any(r.part != "-" for r in ordered):
        citation.update(
            dimension_scope="unconfirmed",
            dimension_note="无法确认指定部件的尺寸。请核对部件名称与原图。",
        )
        return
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
