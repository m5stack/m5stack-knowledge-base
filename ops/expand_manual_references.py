"""Generate reviewed, single-product PDF leads from a local immutable Git snapshot.

    python -m ops.expand_manual_references OUT DOCS

Only the product catalog and Markdown blobs are read. Images and manuals are
not fetched or verified. The plan contains references only. A change to the
frozen review requires a new inspection of the affected public source lines.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from fastapi import HTTPException

from kb.importer import Source, read_git
from kb.originals import metadata
from kb.parsers import parse

if __package__:
    from .expand_products import CATALOG, _placeholder, select
    from .prepare_pilot import DOCS, LIMIT, PAGE
else:
    from expand_products import CATALOG, _placeholder, select
    from prepare_pilot import DOCS, LIMIT, PAGE

SOURCE = "M5Stack single-product component references"
CATALOG_SHA = "fd3c8ad494666f1961c998f8e7a5d24c7accc02754fde411dd82bf86c69da3a6"
PILOT_SHA = "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046"
# Covers the complete additive plan and the page, heading, specification,
# image-path and link proofs for the 21 individually checked references.
REVIEW_SHA = "bb25703c550e609eb873d117e2180bbca334931bb039a9eeacdec2a4ddfe5f87"
_FLAGS = re.ASCII | re.IGNORECASE
_LINK = re.compile(r"(?<!!)\[([^]\n]+)\]\((https?://[^)\n]+)\)")
_HOSTS = {
    "static-cdn.m5stack.com",
    "m5stack-doc.oss-cn-shenzhen.aliyuncs.com",
    "m5stack.oss-cn-shenzhen.aliyuncs.com",
}
_LABEL = re.compile(r"([a-z][a-z0-9]*(?:-[a-z0-9]+)*?)(?:[ \t-]+(?:datasheet|数据手册))?", _FLAGS)
_SUFFIX = (
    r"(?:[ _-](?:datasheet|technical_reference_manual|spec|product_specification|cn_datasheet))?"
    r"(?:[_-]v[0-9]+(?:\.[0-9]+)+(?:_[0-9]+)?)?(?:[_-](?:en|cn))?\.pdf"
)


def _sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


@dataclass(frozen=True)
class Page:
    product: str
    sku: str
    path: str
    cover: str
    data: bytes = field(repr=False)

    @property
    def lines(self):
        return self.data.decode("utf-8-sig").splitlines()


@dataclass(frozen=True)
class Link:
    page: Page
    line: int
    heading: int
    plain: bool
    label: str
    url: str

    @property
    def filename(self):
        return unquote(urlsplit(self.url).path.rsplit("/", 1)[-1])


@dataclass(frozen=True)
class Lead:
    link: Link
    subject: str
    spec: int
    image: int

    def source(self):
        page = self.link.page
        return {
            "product": page.product,
            "sku": page.sku,
            "evidence_path": page.path,
            "evidence_line": self.link.line,
            "evidence_sha256": _sha(page.data),
        }

    def proof(self):
        lines = self.link.page.lines
        return {
            **self.source(),
            "subject": self.subject,
            "filename": self.link.filename,
            "url_sha256": _sha(self.link.url),
            "heading_line": self.link.heading,
            "link_line_sha256": _sha(lines[self.link.line - 1]),
            "spec_line": self.spec,
            "spec_line_sha256": _sha(lines[self.spec - 1]),
            "image_line": self.image,
            "image_line_sha256": _sha(lines[self.image - 1]),
        }


def _location(url):
    if not re.fullmatch(r"https://[a-z0-9.-]+/(?:[A-Za-z0-9._/ -]|%20)+", url):
        return None
    parsed = urlsplit(url)
    path = unquote(parsed.path)
    if parsed.netloc not in _HOSTS or any(x in {"", ".", ".."} for x in path.split("/")[1:]):
        return None
    return parsed.netloc, PurePosixPath(path)


def _visible(lines):
    """Do not activate a heading, link or image inside a comment or code fence."""
    comment = False
    fence = ""
    for number, line in enumerate(lines, 1):
        if comment or "<!--" in line:
            comment = "-->" not in line
        elif fence:
            if line.strip().startswith(fence):
                fence = ""
        elif marker := re.match(r"^\s*(\x60{3,}|~{3,})", line):
            fence = marker[1]
        else:
            yield number, line


def _links(page):
    heading = 0
    for line, text in _visible(page.lines):
        if text.startswith("#"):
            heading = line if text == "## 数据手册" else 0
        for match in _LINK.finditer(text):
            if unquote(urlsplit(match[2]).path).lower().endswith(".pdf"):
                yield Link(page, line, heading, text == "- " + match[0], match[1], match[2])


def _model(link):
    if not link.heading or not link.plain or any(ch.isspace() for ch in link.url):
        return None
    match = _LABEL.fullmatch(link.label)
    if not match or not _location(link.url):
        return None
    part = match[1]
    if not (4 <= len(part) <= 32 and re.search(r"\d", part)) or re.search(
        r"data|user|manual|register|sheet|series|spec|xx", part, _FLAGS
    ):
        return None
    if re.fullmatch(re.escape(part) + _SUFFIX, link.filename, _FLAGS):
        return part
    return None


def _spec(page, part):
    whole = re.compile(r"(?<![a-z0-9+_./-])" + re.escape(part) + r"(?![a-z0-9+_./-])", _FLAGS)
    asset = {"collection": "products-docs", "product": page.product, "path": page.path}
    lines = set()
    in_specs = False
    for number, line in _visible(page.lines):
        if line.startswith("#"):
            in_specs = line == "## 规格参数"
        if in_specs:
            lines.add(number)
    for fact in parse(asset, page.data).facts:
        if fact.line not in lines or fact.origin != "spec" or fact.product != page.product:
            continue
        if not whole.search(fact.value):
            continue
        if re.search(r"兼容|可选|版本|地址|功耗|工作模式|通[讯信](?:协议|接口)", fact.attribute):
            continue
        if re.search(r"可能|选配|可选|替代|替换|外接|兼容|版本|对比|不同|或|待定|支持扩展", fact.value):
            continue
        return fact.line
    return None


def _images(page):
    inside = False
    for number, line in _visible(page.lines):
        if line == "<PictureViewer>":
            inside = True
        if not inside:
            continue
        if line == "</PictureViewer>":
            break
        if (
            (match := re.fullmatch(r'<img src="([^"]+)">', line))
            and (loc := _location(match[1]))
            and loc[1].suffix.lower() in {".jpg", ".png", ".jpeg", ".webp"}
        ):
            yield number, loc


def _anchor(link):
    """Verify visible image *paths*, never infer ownership from a part or SKU prefix."""
    page = link.page
    cover = _location(page.cover)
    images = list(_images(page))
    if not cover or not any(
        (host, path.parent) == (cover[0], cover[1].parent) for _, (host, path) in images
    ):
        return None
    host, file = _location(link.url)
    if re.fullmatch(r"/\d+", str(file.parent)):
        for number, (image_host, path) in images:
            if (image_host, path.parent) == (host, file.parent) and (
                path.name.startswith(page.sku + "_") or path.name == page.sku + "-package.jpg"
            ):
                return number
    # Older M5Stack storage uses a separate static CDN for images and a
    # product directory which may repeat the exact SKU before the slug.
    group = re.fullmatch(r"/resource/docs/(?:products|datasheet)/([^/]+)/([^/]+)", str(file.parent))
    if group and host == "m5stack.oss-cn-shenzhen.aliyuncs.com":
        slug = group[2].removeprefix(page.sku + " ")
        folder = PurePosixPath("/resource/docs/products", group[1], slug)
        if folder == cover[1].parent:
            return next(n for n, (h, p) in images if (h, p.parent) == (cover[0], folder))
    return None


def _bound(page, skus):
    return (
        page.lines[0] == "# " + page.product
        and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", page.sku, _FLAGS)
        and skus[page.sku.casefold()] == 1
        and [line for _, line in _visible(page.lines) if 'class="product-sku"' in line]
        == [f'<span class="product-sku">SKU:{page.sku}</span>']
    )


def _same(part, label):
    label = re.sub(r"^datasheet\s*[-_:]?\s*|\s*[-_:]\s*datasheet$", "", label, flags=_FLAGS)
    return re.search(r"(?<![a-z0-9+_.-])" + re.escape(part) + r"(?![a-z0-9+_.-])", label, _FLAGS)


def screen(pages, reserved):
    """Reject alternative URLs globally, including links on ineligible pages."""
    skus = Counter(s.casefold() for p in pages for s in p.sku.removeprefix("SKU:").split("/"))
    covers = Counter(c[1].parent for p in pages if (c := _location(p.cover)))
    links = [link for p in pages for link in _links(p)]
    labels = {(_model(row) or row.label).casefold() for row in reserved}
    excluded = {row.url for row in reserved}
    matches = defaultdict(list)
    for link in links:
        part = _model(link)
        if not part or part.casefold() in labels or link.url in excluded or link.page.path == PAGE:
            continue
        if _bound(link.page, skus) and (spec := _spec(link.page, part)):
            matches[part.casefold()].append((link, spec, part))

    singles = []
    shared = {}
    text = "\n".join(p.data.decode("utf-8-sig") for p in pages)
    for part, group in matches.items():
        file = re.compile(re.escape(part) + _SUFFIX, _FLAGS)
        urls = {l.url for l in links if _same(part, l.label) or file.fullmatch(l.filename)}
        if len(urls) != 1:
            continue
        url = next(iter(urls))
        uses = [l for l in links if l.url == url]
        if any(not _same(part, l.label) for l in uses) or text.count(url) != len(uses):
            continue
        if len(uses) > 1:
            shared[url] = group
            continue
        link, spec, name = group[0]
        cover = _location(link.page.cover)
        if cover and covers[cover[1].parent] == 1 and (image := _anchor(link)):
            singles.append(Lead(link, name, spec, image))
    summary = {
        "pages": len(pages),
        "manual_pdf_links": sum(bool(l.heading) for l in links),
        "reserved": len(reserved),
        "shared_urls_excluded": len(shared),
        "shared_bindings_excluded": sum(map(len, shared.values())),
        "shared_products_excluded": len({l.page.product for g in shared.values() for l, _, _ in g}),
    }
    return singles, shared, summary


def load_pages(docs):
    raw = read_git(docs, DOCS, CATALOG, LIMIT)
    if _sha(raw) != CATALOG_SHA:
        raise ValueError("Catalog digest mismatch")
    products = json.loads(raw)["Products"]
    entries, skipped, _ = select(products, all_products=True, include_pilot=True)
    if skipped or len(entries) != 661:
        raise ValueError("Unexpected public product cohort")
    covers = {p["name"]: p["cover"] for p in products}
    if len(covers) != len(entries):
        raise ValueError("Duplicate product title")

    def read(entry):
        path = entry["path"]
        data = read_git(docs, DOCS, path, LIMIT)
        if _placeholder(data.decode("utf-8-sig")):
            raise ValueError("Unexpected placeholder")
        meta = entry["metadata"]
        return Page(meta["product"], meta["sku"], path, covers[meta["product"]], data)

    with ThreadPoolExecutor(max_workers=4) as workers:
        pages = list(workers.map(read, entries))
    pilot = next(p for p in pages if p.path == PAGE)
    reserved = [r for r in _links(pilot) if 312 <= r.line <= 322]
    if _sha(pilot.data) != PILOT_SHA or len(reserved) != 11:
        raise ValueError("Baseline references changed")
    return pages, reserved


def scan(docs):
    return screen(*load_pages(docs))


def write(out, source, entries, summary, proofs, expected):
    body = {
        "source": source,
        "collection": "datasheets",
        "connector": "references",
        "source_rev": DOCS,
        "entries": entries,
    }
    plan = {"sources": [body]}
    lock = _sha(json.dumps([plan, proofs], sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    if lock != expected:
        raise ValueError("Reference review mismatch")
    parsed = Source.model_validate(body)
    for e in parsed.entries:
        metadata("datasheets", e.path, dict(e.metadata, path=e.path, source=source, source_rev=DOCS))
    summary = {
        **summary,
        "catalog_sha256": CATALOG_SHA,
        "source_rev": DOCS,
        "review_sha256": lock,
        "reference_only": len(entries),
        "source": source,
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in (("report.json", {**summary, "proofs": proofs}), ("plan.json", plan)):
        with (out / name).open("x", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return summary


def prepare(out: Path, docs: Path):
    leads, _, summary = scan(docs)
    entries = []
    for lead in leads:
        entries.append(
            {
                "path": f"by-product/{lead.link.page.sku}/{lead.link.filename}",
                "reference_only": True,
                "metadata": {
                    **lead.source(),
                    "subject": lead.subject,
                    "role": "component",
                    "kind": "datasheet",
                    "evidence_collection": "products-docs",
                },
            }
        )
    summary["products"] = len({r.link.page.product for r in leads})
    return write(out, SOURCE, entries, summary, [r.proof() for r in leads], REVIEW_SHA)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("docs", type=Path)
    try:
        print(json.dumps(prepare(**vars(parser.parse_args())), ensure_ascii=False))
    except (OSError, HTTPException, ValueError, subprocess.SubprocessError):
        parser.error("Check the fixed local docs revision, evidence bindings and fresh destination")
