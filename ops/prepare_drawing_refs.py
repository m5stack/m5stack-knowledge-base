"""Prepare schematic references from the pinned public Chinese product pages.

Run python -m ops.prepare_drawing_refs OUT DOCS with an unused output directory
and a local nuxt-m5-docs Git clone. Inspect report.json before importing plan.json.
No URLs are fetched. The page and filename attest a reference only, never the
existence, contents, licensing or current hardware applicability of a PDF.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from kb.importer import Source
from kb.originals import Metadata

if __package__:
    from .expand_products import CATALOG, _placeholder, select
    from .prepare_pilot import LIMIT, read_git
else:
    from expand_products import CATALOG, _placeholder, select
    from prepare_pilot import LIMIT, read_git

# The supported headings, URL layout and product classes were reviewed at this commit only.
DOCS = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
EXPECTED = 661
SOURCE = "M5Stack product page schematic references"
HOST = "https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com/"
PDF = re.compile(re.escape(HOST) + r"[0-9]+/([A-Za-z0-9][A-Za-z0-9_.-]*\.pdf)")
VERSION = re.compile(r"[_ -](v[0-9]+(?:\.[0-9]+){1,2})$", re.IGNORECASE)
# Keep the product class in the identity. Unit X and Hat X cannot borrow each other's links.
MODULES = {
    "unit": ("U", ("Unit ",)),
    "module": ("M", ("Module ", "Module13.2 ")),
    "chain": ("U", ("Chain ",)),
    "hat": ("U", ("Hat ",)),
    "stamp": ("S", ("Stamp ", "Stamp-")),
    "core": ("S", ("Stamp ", "Stamp-")),
}
CORE_SERIES = {"Core", "Stick", "E-Paper", "Atom", "Stamp"}


class Excluded(Exception):
    """A review reason, without carrying the untrusted link or document body."""


def require(condition, reason):
    if not condition:
        raise Excluded(reason)


def identity(name):
    # Preserve numerical ratings, decimals and suffixes. 4-20mA must not match 420mA.
    name = re.sub(r"(?<=[0-9])[ _-]+(?=[0-9])", "/", name)
    return re.sub(r"[ _-]", "", name).casefold()


def drawing_version(filename, name, sku):
    """Match an entire filename, not the longest known substring in an unknown model."""
    stem = filename.removesuffix(".pdf")
    stem = re.sub(r"^" + re.escape(sku) + r"[_-]", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"^(?:sch|sche|schematic)[_-]+", "", stem, flags=re.IGNORECASE)
    stem = re.sub(
        r"(?:_20[0-9]{6})?(?:[_-]20[0-9]{2}[_-][0-9]{2}[_-][0-9]{2}(?:_[0-9]{2}_[0-9]{2}_[0-9]{2})?)?$",
        "",
        stem,
    )
    marker = r"[_-](?:sch|sche|schematic)(?:[_-](?:main|pdf))?$"
    stem = re.sub(marker, "", stem, flags=re.IGNORECASE)
    revision = VERSION.search(stem)
    version = revision[1].lower() if revision else None
    if revision:
        stem = re.sub(marker, "", stem[: revision.start()], flags=re.IGNORECASE)
    if explicit := VERSION.search(name):
        require(explicit[1].lower() == version, "conflicting_or_missing_version")
        name = name[: explicit.start()]
    if suffix := re.search(r"-V([0-9]+)$", sku):
        require(
            explicit and suffix[1] == version[1:].replace(".", ""),
            "conflicting_or_missing_version",
        )
    model = identity(name)
    require(identity(stem) in {model, "m5" + model}, "filename_model_mismatch")
    return version


def section(lines):
    starts = [i for i, line in enumerate(lines) if line.strip() == "## 原理图"]
    require(starts, "no_schematic_section")
    require(len(starts) == 1, "multiple_sections")
    start = starts[0]
    # A fenced example or commented-out block cannot attest a public link.
    fence = None
    for line in lines[:start]:
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
        elif match := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = match[1]
    prefix = "\n".join(lines[:start])
    require(
        lines[start] == "## 原理图" and not fence and prefix.rfind("<!--") <= prefix.rfind("-->"),
        "hidden_section",
    )
    body = []
    for no, line in enumerate(lines[start + 1 :], start + 2):
        if re.match(r"^#{1,2}\s+", line):
            break
        if line.strip():
            body.append((no, line))
    links = [(no, line) for no, line in body if "](" in line]
    require(links, "no_explicit_link")
    require(len(links) == 1, "multiple_links")
    no, line = links[0]
    link = re.fullmatch(r"- \[([^\]]+)\]\(([^\s()]+)\)", line)
    require(link and body[0] == links[0], "unsupported_link_structure")
    previews = [line for _, line in body[1:]]
    if previews[:1] == ["<SchViewer>"] and previews[-1:] == ["</SchViewer>"]:
        previews = previews[1:-1]
    return no, link[1], link[2], previews


def candidate(page, text):
    info = page["metadata"]
    name, sku, series = info["product"], info["sku"], info["series"]
    path = page["path"]
    root = path.split("/")[2]
    title = identity(name).removeprefix("m5")
    require(
        not title.startswith("cores3")
        and title not in {"basedin", "dinbase"}
        and not sku.startswith("K128"),
        "pilot_family",
    )
    require(not _placeholder(text), "placeholder")
    lines = text.splitlines()
    number, label, url, previews = section(lines)
    if root == "core" and series in CORE_SERIES and sku.startswith(("K", "C")):
        role = "mainboard"
    elif root == "chain" and name.startswith("Chain ") and sku.startswith("C"):
        require(
            re.search(
                r"\n## 描述\s+\*\*" + re.escape(name) + r"\*\*[^\n]*可编程.{0,8}(?:主控|开发板)", text
            ),
            "unsupported_product_class",
        )
        role = "mainboard"
    else:
        require(
            root in MODULES and sku.startswith(MODULES[root][0]) and name.startswith(MODULES[root][1]),
            "unsupported_product_class",
        )
        role = "module"
    require(
        not re.search(
            r"\b(?:base|kit|for|adapter|breakout|addon|dock|mount|compatible)\b", name, re.IGNORECASE
        ),
        "accessory_or_kit",
    )
    require(re.fullmatch(r"[A-Z][0-9]{3}(?:-[A-Za-z0-9]+)*", sku), "not_single_sku")
    require(
        [x for x in lines if x.startswith("# ")] == ["# " + name]
        and lines[0] == "# " + name
        and len(lines) > 2
        and not lines[1].strip()
        and re.fullmatch(r'<span class="product-sku">SKU: ?' + re.escape(sku) + r"</span>", lines[2])
        and text.count("product-sku") == 1,
        "page_identity_mismatch",
    )
    require(re.fullmatch(re.escape(name) + r" *原理图 *PDF", label), "link_label_mismatch")
    match = PDF.fullmatch(url)
    require(match and ".." not in match[1], "unsupported_pdf_url")
    filename = match[1]
    version = drawing_version(filename, name, sku)
    # The adjacent preview must identify the same drawing, including its directory and revision.
    image = re.compile(
        r'<img src="'
        + re.escape(url[:-4])
        + r'(?:(?:_sch|_page)?_[0-9]{1,3})?\.png"(?: width="100%")?>'
    )
    require(previews and all(image.fullmatch(x) for x in previews), "preview_or_section_mismatch")
    meta = {
        "kind": "schematic_pdf",
        "role": role,
        "subject": name,
        "product": name,
        "sku": sku,
        "series": series,
        "evidence_collection": "products-docs",
        "evidence_path": path,
        "evidence_line": number,
    }
    if version:
        meta["version"] = version
    target = sku + "/" + filename
    Metadata(path=target, **meta)
    return {"path": target, "metadata": meta, "reference_only": True}, hashlib.sha256(
        url.encode()
    ).hexdigest()


def review(pages):
    """Look for shared names across all public pages, even those outside the supported classes."""
    names, skus, files = Counter(), Counter(), Counter()
    for page, text, _ in pages:
        names[identity(page["metadata"]["product"]).removeprefix("m5")] += 1
        skus.update(x.strip().casefold() for x in page["metadata"]["sku"].split("/"))
        files.update(
            {x.casefold() for x in re.findall(r"/([A-Za-z0-9_.-]+\.pdf)\b", text, re.IGNORECASE)}
        )

    accepted, skipped, entries = [], [], []
    for page, text, sha in pages:
        info = page["metadata"]
        row = {"path": page["path"], "product": info["product"], "sku": info["sku"]}
        try:
            item, link_hash = candidate(page, text)
            model = identity(row["product"]).removeprefix("m5")
            require(
                names[model] == 1 and skus[row["sku"].casefold()] == 1,
                "shared_identity",
            )
            if version := item["metadata"].get("version"):
                require(not names[model + version], "versioned_sibling")
            require(files[Path(item["path"]).name.casefold()] == 1, "shared_pdf")
        except Excluded as e:
            skipped.append({**row, "reason": str(e)})
            continue
        # Pin the exact Git bytes, including a possible BOM or CRLF, not normalized text.
        item["metadata"]["evidence_sha256"] = sha
        entries.append(item)
        accepted.append(
            {
                **row,
                "line": item["metadata"]["evidence_line"],
                "page_sha256": sha,
                "url_sha256": link_hash,
                "filename": Path(item["path"]).name,
            }
        )
    return entries, accepted, skipped


def prepare(out: Path, docs: Path):
    if out.exists():
        raise FileExistsError("Choose an unused output directory")
    catalog = read_git(docs, DOCS, CATALOG, LIMIT)
    products = json.loads(catalog)["Products"]
    chosen, skipped, _ = select(products, all_products=True, include_pilot=True)
    if len(chosen) != EXPECTED or skipped:
        raise ValueError("Unexpected pinned public product catalog")

    def read(page):
        data = read_git(docs, DOCS, page["path"], LIMIT)
        return page, data.decode("utf-8-sig"), hashlib.sha256(data).hexdigest()

    with ThreadPoolExecutor(max_workers=6) as pool:
        entries, accepted, excluded = review(list(pool.map(read, chosen)))
    source = {
        "source": SOURCE,
        "source_rev": DOCS,
        "collection": "schematics",
        "connector": "references",
        "entries": entries,
    }
    if entries:
        Source.model_validate(source)
    summary = {
        "source_rev": DOCS,
        "catalog_sha256": hashlib.sha256(catalog).hexdigest(),
        "public_pages": len(chosen),
        "reference_only": len(entries),
        "series": dict(sorted(Counter(x["metadata"]["series"] for x in entries).items())),
        "excluded": dict(sorted(Counter(x["reason"] for x in excluded).items())),
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {**summary, "accepted": accepted, "skipped": excluded}
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    pending = out / ".plan.tmp"
    plan = {"sources": [source] if entries else []}
    pending.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.rename(out / "plan.json")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New output directory outside either repository")
    parser.add_argument("docs", type=Path, help="Local nuxt-m5-docs Git repository")
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.out, args.docs), ensure_ascii=False))
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))
