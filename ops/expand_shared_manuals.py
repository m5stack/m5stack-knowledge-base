"""Build a separate offline plan for reviewed, shared component PDF links.

    python -m ops.expand_shared_manuals OUT DOCS

One entry per exact, unambiguous URL. Every included product has its own
specification and link in the pinned Markdown page. There is no default
product, default citation, inferred hardware version or downloadable PDF.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import HTTPException

if __package__:
    from . import expand_manual_references as base
else:
    import expand_manual_references as base

SOURCE = "M5Stack shared component references"
# Complete shared plan and all 51 independently checked source bindings.
REVIEW_SHA = "18390dad14e96a18ee72825890d72fdb50e87b211dff04758ad2f1cef990579d"


def _unambiguous(link, part):
    """Every use, even an excluded product, must identify just this part."""
    if not link.heading or not link.plain:
        return False
    if (base._model(link) or "").casefold() == part.casefold():
        return True
    # Descriptive labels are consistency checks only. They cannot add a product.
    name = re.escape(part)
    return bool(
        re.fullmatch(rf"(?:datasheet\s*-\s*{name}|{name}\s*\([a-z ]+ chip\))", link.label, base._FLAGS)
    )


def _tagged(page, name):
    # The older image naming convention used e.g. an underscore before a
    # version component. Retain every SKU character and require a boundary.
    end = len(page.sku)
    if name[:end].replace("_", "-").casefold() != page.sku.casefold():
        return False
    tail = name[end:]
    return tail in {"-package.jpg", "-weight.jpg"} or tail.startswith(
        ("_", "-" + page.product.replace(" ", "-") + "-")
    )


def _image(link, covers):
    """Return a product image line and whether it also anchors the PDF folder."""
    page = link.page
    cover = base._location(page.cover)
    if not cover or covers[cover[1].parent] != 1:
        return None
    images = list(base._images(page))
    owner = cover[1].parent
    # Legacy images use both official static hosts at the same full path.
    visible = next(
        (
            i
            for i, (h, fp) in images
            if fp.parent == owner
            and (
                str(owner).startswith("/resource/docs/products/")
                or (h == cover[0] and _tagged(page, fp.name))
            )
        ),
        None,
    )
    if not visible:
        return None
    host, pdf = base._location(link.url)
    folder = str(pdf.parent)
    if re.fullmatch(r"/\d+", folder):
        for number, (image_host, path) in images:
            if (image_host, path.parent) == (host, pdf.parent) and _tagged(page, path.name):
                return number, True
        return visible, False
    # A general category directory is allowed only if a verified product in
    # the group belongs to that exact category. Never truncate model suffixes.
    if section := re.fullmatch(r"/resource/docs/datasheet/([a-z]+)", folder):
        return visible, str(owner.parent) == "/resource/docs/products/" + section[1]
    if line := base._anchor(link):
        return line, True
    # Older product slugs may repeat the category or omit the M5 brand.
    # Require a full catalog title match in addition to the image folder.
    match = re.fullmatch(r"/resource/docs/datasheet/([a-z]+)/([^/]+)", folder)
    if match and str(owner.parent) == "/resource/docs/products/" + match[1]:
        slug = match[2].casefold()
        image_name = owner.name.casefold()
        if page.product.casefold() == slug and (
            image_name == "m5" + slug or slug == match[1] + " " + image_name
        ):
            return visible, True
    return visible, False


def select_shared(pages, reserved):
    singles, groups, stats = base.screen(pages, reserved)
    covers = Counter(loc[1].parent for p in pages if (loc := base._location(p.cover)))
    uses = defaultdict(list)
    for page in pages:
        for link in base._links(page):
            uses[link.url].append(link)
    excluded = {r.subject.casefold() for r in singles}
    entries = []
    proofs = []
    for url, rows in groups.items():
        if len(rows) < 2:
            continue
        part = rows[0][2]
        if part.casefold() in excluded or not all(_unambiguous(l, part) for l in uses[url]):
            continue
        if len({l.page.product for l in uses[url]}) != len(uses[url]):
            continue
        verified = []
        for link, spec, subject in sorted(rows, key=lambda r: r[0].page.product.casefold()):
            if match := _image(link, covers):
                line, anchor = match
                verified.append((base.Lead(link, subject, spec, line), anchor))
        if len(verified) < 2 or not any(anchor for _, anchor in verified):
            continue
        sources = [lead.source() for lead, _ in verified]
        entries.append(
            {
                "path": f"shared/{part}/{rows[0][0].filename}",
                "reference_only": True,
                "metadata": {
                    "kind": "datasheet",
                    "role": "component",
                    "subject": part,
                    "related_products": [item["product"] for item in sources],
                    "product_sources": sources,
                },
            }
        )
        proofs.extend({**lead.proof(), "directory_anchor": anchor} for lead, anchor in verified)
    summary = {
        "pages": stats["pages"],
        "reserved": stats["reserved"],
        "single_urls_excluded": len(singles),
        "shared_candidates": len(groups),
        "shared_skipped": len(groups) - len(entries),
        "product_bindings": len(proofs),
        "products": len({item["product"] for item in proofs}),
    }
    return entries, proofs, summary


def prepare(out: Path, docs: Path):
    entries, proofs, summary = select_shared(*base.load_pages(docs))
    return base.write(out, SOURCE, entries, summary, proofs, REVIEW_SHA)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("docs", type=Path)
    try:
        print(json.dumps(prepare(**vars(parser.parse_args())), ensure_ascii=False))
    except (OSError, HTTPException, ValueError, subprocess.SubprocessError):
        parser.error("Check the reviewed snapshot, product source support and fresh destination")
