"""Prepare explicitly reviewed public product links from a second language, offline."""

from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field

from kb.access import Model, relative
from kb.db import check, digest
from kb.importer import read_git, read_local
from ops import media_bundle, media_verify
from ops.center_safety import screen
from ops.center_source import _HIDDEN, _UNPUBLISHED, _reason
from ops.media_bundle import LANGUAGE, MANIFEST_LIMIT, NORMAL, Object, match, position
from ops.media_policy import REJECTED
from ops.product_media import HOSTS, _masked, dump, extract, sha
from ops.product_media_io import inspect_bytes
from ops.product_sync import CATALOG, Bundle, Checksum, Page, Revision
from ops.signed_links import checked_public_text

PAGE_LIMIT = 1024**2
FORMAT = "product-media-language-v1"
_SKU = re.compile(r"""(?i)<span\s+class=["']product-sku["']>\s*SKU\s*[:：]\s*([^<\r\n]+)</span>""")
# Reject ambiguous credentials and signatures even outside the selected link.
# Only playback and share parameters on reviewed public video embeds are expected.
_UNSAFE = re.compile(
    r"(?i)https?://[^/\s]+@|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"""|(?:token|secret|pass(?:word|wd)|(?:api|access)[_-]?key|authorization|密码|密钥|パスワード)["']?\s*[:=]"""
    r"|[?&](?!(?:aid|autoplay|bvid|isOutside|p|si)=)[^\s?&#=<>]{1,96}="
)
_RECEIPT = {
    "sha256",
    "pages",
    "encrypted",
    "copyable",
    "method",
    "ocr_pages",
    "text_sha256",
    "size_bytes",
}


class Link(Model):
    purpose: Literal["timing_diagram", "packaging_reference"]
    catalog_sha256: Checksum
    line_sha256: Checksum
    row: dict
    receipt: dict | None = None


class Supplement(Model):
    format: Literal["product-media-language-v1"]
    source_rev: Revision
    products_sha256: Checksum
    manifest_sha256: Checksum
    text_report_sha256: Checksum | None = None
    entries: list[Link] = Field(min_length=1, max_length=64)


def _owner(products, path):
    parts = relative(path).split("/", 2)
    check(
        len(parts) == 3
        and parts[0] == "static"
        and parts[1] in {"en", "ja"}
        and path.endswith(".md")
        and not any(c in path for c in "%?#")
        and not any(p.startswith((".", "_")) or _HIDDEN.search(p) for p in path.split("/")),
        400,
        "Not a localized product path",
    )
    peers = [p for p in products.pages if p.path == "static/zh_CN/" + parts[2]]
    check(len(peers) == 1 and "/" not in peers[0].sku, 409, "Expected one exact product and SKU")
    return parts[1], peers[0]


def _reference(products, path, line, column, series, raw, purpose):
    """Reparse the complete original. An isolated link can be commented out or in a code block."""
    locale, owner = _owner(products, path)
    text = checked_public_text(raw.decode("utf-8-sig"))
    decoded = unquote(html.unescape(text))
    check(
        _reason(text) == "product_page"
        and not _UNPUBLISHED.search(text.replace("<!--", "").replace("-->", ""))
        and not _UNSAFE.search(decoded)
        and screen(text) == text
        and screen(decoded) == decoded
        and "\0" not in text
        and [s.strip() for s in _SKU.findall(_masked(text))] == [owner.sku],
        409,
        "Expected a screened public product page with the exact SKU",
    )
    page = Page(path=path, sku=owner.sku, product=owner.product, series=series, sha256=sha(raw))
    refs = [r for r in extract(page, products.target, text) if position(r) == (path, line, column)]
    check(
        type(line) is int
        and type(column) is int
        and len(refs) == 1
        and refs[0]["status"] == "pending"
        and urlsplit(refs[0]["url"]).hostname in HOSTS,
        409,
        "Expected an exact public M5 attachment",
    )
    ref = refs[0]
    if purpose == "packaging_reference":
        check(
            locale == "en" and ref["kind"] == "image" and ref["role"] == "gallery",
            409,
            "Expected a reviewed English gallery photo",
        )
    else:
        check(
            purpose == "timing_diagram"
            and locale == "ja"
            and ref["kind"] == "pdf"
            and ref["role"] == "other"
            and re.search("タイミング図", ref["label"]),
            409,
            "Expected an explicitly labelled Japanese timing diagram",
        )
    return ref, digest(text.split("\n")[line - 1].removesuffix("\r"))


def _fetched(row, ref):
    match(row, ref)
    check(
        row["status"] == "ok"
        and isinstance(row["sha256"], str)
        and re.fullmatch("[a-f0-9]{64}", row["sha256"])
        and row["sha256"] not in REJECTED
        and type(row["size_bytes"]) is int
        and 0 < row["size_bytes"] <= NORMAL,
        409,
        "Unapproved localized object",
    )
    if ref["kind"] == "pdf":
        check(
            row["copyable"] is True and row["encrypted"] is False,
            409,
            "Review protected PDFs separately",
        )
        fields = ("pages", "copyable", "encrypted")
    else:
        check(
            row["mime"] in {"image/jpeg", "image/png", "image/webp"},
            409,
            "Expected an ordinary gallery still",
        )
        fields = ("width", "height")
    # Never propagate arbitrary context, labels, extra metadata or a redirect
    # URL from the supplied package. The re-parsed link is authoritative.
    return ref | {k: row[k] for k in ("sha256", "size_bytes", "status", "mime", *fields)}


def load_references(products, folder, pin, products_sha256):
    raw = read_local(folder, "supplement.json", MANIFEST_LIMIT)
    check(sha(raw) == pin, 409, "Review the language supplement digest")
    spec = Supplement.model_validate_json(raw)
    base = read_local(products, "products.json", MANIFEST_LIMIT)
    catalog = Bundle.model_validate_json(base)
    check(
        catalog.target == spec.source_rev and spec.products_sha256 == sha(base) == products_sha256,
        409,
        "Language supplement belongs to another product snapshot",
    )
    rows, pages, receipts = [], {}, {}
    urls, originals, positions = set(), set(), set()
    for link in spec.entries:
        row = link.row
        path, line, column = position(row)
        _owner(catalog, path)
        page = read_local(folder, "pages/" + path, PAGE_LIMIT)
        ref, line_sha = _reference(catalog, path, line, column, row["series"], page, link.purpose)
        signed = _fetched(row, ref)
        check(
            signed == row
            and link.line_sha256 == line_sha
            and position(row) not in positions
            and row["url"] not in urls
            and row["sha256"] not in originals,
            409,
            "Duplicate or changed localized attachment",
        )
        rows.append(
            dict(
                row,
                language_proof={
                    "purpose": link.purpose,
                    "column": column,
                    "line_sha256": line_sha,
                },
            )
        )
        positions.add(position(row))
        originals.add(row["sha256"])
        urls.add(row["url"])
        h = ref["page_sha256"]
        obj = Object(folder, "pages/" + path, h, len(page))
        check(pages.setdefault(h, obj) == obj, 409, "Duplicate localized source")
        if ref["kind"] == "pdf":
            receipt = link.receipt
            check(
                receipt
                and spec.text_report_sha256
                and set(receipt) == _RECEIPT
                and receipt["sha256"] == row["sha256"]
                and receipt["method"] in {"ocr", "text", "mixed"},
                409,
                "Expected a reviewed extraction of this PDF",
            )
            receipts[row["sha256"]] = receipt
        else:
            check(link.receipt is None, 409, "Unexpected gallery text")
    return rows, receipts, pages


def _put(root, path, data):
    target = root / relative(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        check(read_local(root, path, NORMAL) == data, 409, "Conflicting supplement object")
        return
    with target.open("xb") as stream:
        stream.write(data)


def _catalog_entry(items, path, owner):
    route = path.removeprefix("static").removesuffix(".md")
    names = [r for r in items if (r.get("link") or "").removesuffix(".md") == route]
    check(
        len(names) == 1
        and names[0].get("public") is True
        and names[0]["sku"] == owner.sku
        and names[0]["name"] == owner.product,
        409,
        "Catalog is not a unique public product match",
    )
    return names[0]


def _git_links(catalog, docs, choices):
    check(1 <= len(choices) <= 64, 400, "Select one to 64 reviewed positions")
    chinese = read_git(docs, catalog.target, CATALOG, MANIFEST_LIMIT)
    check(
        sha(chinese) == catalog.catalog_sha256,
        409,
        "Product catalog differs from the Git commit",
    )
    active = json.loads(chinese)["Products"]
    catalogs = {}
    for purpose, path, line, column in sorted(choices):
        locale, owner = _owner(catalog, path)
        _catalog_entry(active, owner.path, owner)
        check(
            sha(read_git(docs, catalog.target, owner.path, PAGE_LIMIT)) == owner.sha256,
            409,
            "Product page differs from the Git commit",
        )
        if locale not in catalogs:
            raw = read_git(
                docs, catalog.target, f"static/json/product_collection_{locale}.json", MANIFEST_LIMIT
            )
            catalogs[locale] = sha(raw), json.loads(raw)["Products"]
        catalog_sha, items = catalogs[locale]
        translated = _catalog_entry(items, path, owner)
        page = read_git(docs, catalog.target, path, PAGE_LIMIT)
        ref, line_sha = _reference(catalog, path, line, column, translated["series"], page, purpose)
        yield purpose, ref, page, line_sha, catalog_sha


def capture(products, docs, review, output, *, choices):
    """Bind separately reviewed URL/byte pairs. This operation never downloads a file."""
    catalog = Bundle.model_validate_json(read_local(products, "products.json", MANIFEST_LIMIT))
    expected = {tuple(row[:4]): row[4:] for row in choices}
    check(len(expected) == len(choices), 409, "Duplicate localized selection")
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    package = output / "package"
    package.mkdir(mode=0o700)
    entries, sources = [], []
    for purpose, ref, _, line_sha, catalog_sha in _git_links(catalog, docs, expected):
        location = (purpose, *position(ref))
        url_sha, h = expected[location]
        check(
            url_sha == digest(ref["url"]) and re.fullmatch("[0-9a-f]{64}", h) and h not in REJECTED,
            409,
            "Expected approved URL and original digests",
        )
        name = f"objects/{h[:2]}/{h}"
        body = read_local(review, name, NORMAL)
        check(sha(body) == h, 409, "Original digest mismatch")
        attrs = inspect_bytes(body, ref["kind"])
        row = _fetched(dict(ref, **attrs, status="ok", sha256=h, size_bytes=len(body)), ref)
        if ref["kind"] == "pdf":
            media_verify.pdf(body, row)
        _put(package, name, body)
        entries.append(row)
        sources.append([location, line_sha, catalog_sha, ref["page_sha256"], url_sha, h])
    provenance = dump(output, "sources.json", {"target": catalog.target, "entries": sources})
    pin = dump(
        package,
        "manifest.json",
        {
            "format": "product-media-v1",
            "source_rev": catalog.target,
            "products_sha256": provenance,
            "entries": entries,
        },
    )
    return {"manifest_sha256": pin, "target": catalog.target, "entries": len(entries)}


def prepare(products, docs, review, output, *, choices, manifest_sha256, text_sha256=None):
    """Freeze only explicitly selected positions. The Git repository is not needed at publication."""
    base = read_local(products, "products.json", MANIFEST_LIMIT)
    catalog = Bundle.model_validate_json(base)
    package, pin = media_bundle.manifest(review / "package")
    check(
        pin == manifest_sha256 and package["source_rev"] == catalog.target,
        409,
        "Expected a reviewed package at the product commit",
    )
    receipts = {}
    if text_sha256:
        raw = read_local(review, f"text/{pin}.json", MANIFEST_LIMIT)
        check(sha(raw) == text_sha256, 409, "Review the extraction report digest")
        report = json.loads(raw)
        receipts = {r["sha256"]: r for r in report["results"]}
        check(
            report["manifest_sha256"] == pin and len(receipts) == len(report["results"]),
            409,
            "Stale or duplicate extraction receipts",
        )
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    entries = []
    for purpose, ref, page, line_sha, catalog_sha in _git_links(catalog, docs, choices):
        candidates = [r for r in package["entries"] if position(r) == position(ref)]
        check(len(candidates) == 1, 409, "Expected one reviewed attachment at this position")
        row = _fetched(candidates[0], ref)
        h = row["sha256"]
        name = f"objects/{h[:2]}/{h}"
        _put(output, "pages/" + ref["path"], page)
        _put(output, name, Object(review, "package/" + name, h, row["size_bytes"]).read())
        receipt = None
        if ref["kind"] == "pdf":
            check(h in receipts, 409, "Missing reviewed PDF extraction")
            receipt = {k: receipts[h][k] for k in _RECEIPT}
            name = "text/" + name + ".json.gz"
            _put(
                output, name, Object(review, name, receipt["text_sha256"], receipt["size_bytes"]).read()
            )
        entries.append(
            Link(
                purpose=purpose,
                catalog_sha256=catalog_sha,
                line_sha256=line_sha,
                row=row,
                receipt=receipt,
            )
        )
    spec = Supplement(
        format=FORMAT,
        source_rev=catalog.target,
        products_sha256=sha(base),
        manifest_sha256=pin,
        text_report_sha256=text_sha256,
        entries=entries,
    )
    approved = dump(output, "supplement.json", spec.model_dump(exclude_none=True))
    rows, receipts, pages = load_references(products, output, approved, sha(base))
    _, _, _, stats, _ = media_bundle._verify_rows(
        None,
        catalog.target,
        {position(r): (LANGUAGE, r) for r in rows},
        {LANGUAGE: approved},
        {LANGUAGE: receipts},
        media_verify.image,
        output,
        pages,
    )
    return {
        "supplement_sha256": approved,
        "target": catalog.target,
        "proofs": len(pages),
        "summary": stats,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("products", "docs", "review", "output"):
        p.add_argument(name, type=Path)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest-sha256")
    mode.add_argument(
        "--capture", action="store_true", help="append :URL_SHA256:OBJECT_SHA256 to each position"
    )
    p.add_argument("--text-sha256")
    p.add_argument("--timing", action="append", default=[], metavar="PATH:LINE:COLUMN")
    p.add_argument("--packaging", action="append", default=[], metavar="PATH:LINE:COLUMN")
    args = p.parse_args()
    choices = []
    for purpose, locations in (
        ("timing_diagram", args.timing),
        ("packaging_reference", args.packaging),
    ):
        for value in locations:
            path, line, column, *pins = value.rsplit(":", 4 if args.capture else 2)
            choices.append((purpose, path, int(line), int(column), *pins))
    if args.capture:
        if args.text_sha256 or any(len(c) != 6 for c in choices):
            p.error(
                "Use a URL digest and original digest for each capture location, without extraction"
            )
        print(json.dumps(capture(args.products, args.docs, args.review, args.output, choices=choices)))
        return
    result = prepare(
        args.products,
        args.docs,
        args.review,
        args.output,
        choices=choices,
        manifest_sha256=args.manifest_sha256,
        text_sha256=args.text_sha256,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
