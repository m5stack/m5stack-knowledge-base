"""Materialize only protocol Markdown embedded by verified public products."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from pathlib import Path

from kb.importer import read_git, read_local
from kb.originals import validate_file
from ops.product_media import _clean, _masked, dump, encoded, product_pages, sha
from ops.product_sync import LIMIT, Page, _placeholder
from ops.signed_links import checked_public_text

FORMAT = "products-protocol-v1"
_PREVIEW = re.compile(r"<MarkdownPreview(?=\s)[^<>]{1,2048}>")
_SRC = re.compile(r"""\ssrc\s*=\s*(["'])([^"']+)\1""")
_PATH = re.compile(
    r"/zh_CN/protocol/[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_-]{0,31})?(?:\.md)?"
)


def links(text):
    """The Vue component appends .md. Ignore code examples and never follow arbitrary embeds."""
    for tag in _PREVIEW.finditer(_masked(text)):
        attrs = list(_SRC.finditer(tag[0]))
        if len(attrs) != 1 or not _PATH.fullmatch(attrs[0][2]):
            continue
        path = "static" + attrs[0][2].removesuffix(".md") + ".md"
        offset = tag.start() + attrs[0].start(2)
        yield path, text.count("\n", 0, offset) + 1, offset - text.rfind("\n", 0, offset)


def _collect(products, load):
    revision, digest, parents = product_pages(products)
    refs = []
    cited_by = defaultdict(list)
    for page, source in parents:
        for path, line, column in links(source):
            cited_by[path].append(page.sku)
            refs.append(
                {
                    "source_rev": revision,
                    "path": page.path,
                    "page_sha256": page.sha256,
                    "line": line,
                    "column": column,
                    "product": page.product,
                    "series": page.series,
                    "sku": page.sku,
                    "protocol_path": path,
                }
            )
    texts = {}
    records = {}
    for path in sorted(cited_by):
        raw = load(revision, path)
        validate_file(path, raw, LIMIT)
        text = checked_public_text(raw.decode("utf-8-sig"))
        if _placeholder(text):
            raise ValueError("Placeholder protocol needs review")
        title = re.search(r"^#[ \t]+([^\r\n]+)", _masked(text), re.MULTILINE)
        label = _clean(title[1]) if title else ""
        # Keep the original SKU text. A citation does not imply hardware compatibility.
        page = Page(
            path=path,
            sha256=sha(raw),
            product=label or path.split("protocol/")[1].removesuffix(".md"),
            series="Protocol",
            sku=" / ".join(dict.fromkeys(cited_by[path])),
        )
        records[path] = page
        texts[path] = raw
    for row in refs:
        row["protocol_sha256"] = records[row["protocol_path"]].sha256
    data = {
        "format": FORMAT,
        "target": revision,
        "products_sha256": digest,
        "pages": [p.model_dump() for p in records.values()],
        "references": refs,
    }
    return data, texts


def protocol_pages(bundle, products):
    """Check all source bindings again rather than trusting a serialized list of paths."""
    raw = read_local(bundle, "products.json", LIMIT)
    data, texts = _collect(products, lambda _rev, path: read_local(bundle / "pages", path, LIMIT))
    if raw != encoded(data):
        raise ValueError("Protocol supplement disagrees with products or content")
    pages = [(Page.model_validate(p), texts[p["path"]].decode("utf-8-sig")) for p in data["pages"]]
    return data["target"], sha(raw), pages


def prepare(products, docs, out):
    data, texts = _collect(products, lambda rev, path: read_git(docs, rev, path, LIMIT))
    out.mkdir(mode=0o700, exist_ok=False)
    for path, raw in texts.items():
        dest = out / "pages" / path
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(raw)
    digest = dump(out, "products.json", data)
    return {
        "source_rev": data["target"],
        "protocol_sha256": digest,
        "products_sha256": data["products_sha256"],
        "pages": len(texts),
        "references": len(data["references"]),
        "bytes": sum(map(len, texts.values())),
    }


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("products", "docs", "out"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    print(json.dumps(prepare(args.products, args.docs, args.out)))


if __name__ == "__main__":
    main()
