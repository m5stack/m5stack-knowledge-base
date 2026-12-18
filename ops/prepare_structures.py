"""Prepare only reviewed, single-product binary STL originals from two pinned Git trees.

Run python -m ops.prepare_structures OUT DOCS HARDWARE with local Git repositories.
No checkout, network, LFS substitution or mesh conversion. The destination library
must already hold the pilot M5_Hardware/LICENSE at this exact hardware revision.
Keep this controlled import bundle private and provide the license with every copy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

from kb.importer import Source
from kb.originals import metadata

if __package__:
    from .expand_products import CATALOG, select
    from .prepare_pilot import DOCS, LIMIT, MECH, read_git
else:
    from expand_products import CATALOG, select
    from prepare_pilot import DOCS, LIMIT, MECH, read_git

SOURCE = "M5_Hardware product structures"
ROOT = "structures"
HOST = "https://github.com/m5stack/M5_Hardware/"
LICENSE = {
    "path": "M5_Hardware/LICENSE",
    "sha256": "44611d917bece311f5c8eeffce83d8bf9e9ca3f815d262f694ff4a7996af50ea",
}
# The tree pin includes modes, all product directories and any adjacent notices.
TREE_SHA = "06174e5257266a1dd60aa9043e45a2e771a4bd95909e741e13b4a9f543702592"
CATALOG_SHA = "fd3c8ad494666f1961c998f8e7a5d24c7accc02754fde411dd82bf86c69da3a6"
PLAN_SHA = "474bef71ffe46e0404036eecc7f5dd5bb7ee702a9d18e5e0c01d56c9e90a1907"
MAX_TOTAL = 100 * 1024**2
PUBLIC_PAGES = 661
CORE = {"Core", "Atom", "Stamp", "Stick", "E-Paper", "Cardputer"}
UNIT = {"传感器", "人机交互", "执行器", "无线通信", "音频单元", "驱动单元", "摄像头"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(test, message):
    if not test:
        raise ValueError(message)


def inventory(hardware):
    """Read names and object IDs without fetching missing promisor objects."""
    require(sha(read_git(hardware, MECH, "LICENSE", LIMIT)) == LICENSE["sha256"], "License mismatch")
    raw = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(hardware), "ls-tree", "-r", "-z", MECH],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    require(sha(raw) == TREE_SHA, "Unreviewed hardware tree")
    tree = {}
    for entry in raw.decode().removesuffix("\0").split("\0"):
        info, path = entry.split("\t", 1)
        mode, kind, oid = info.split()
        tree[path] = (mode, kind, oid)
    return tree


def candidate(page, raw):
    """A heading, SKU, folder, standalone viewer and complete filename must all agree."""
    meta = page["metadata"]
    product, sku, series = meta["product"], meta["sku"], meta["series"]
    text = raw.decode("utf-8-sig")
    lines = text.splitlines()
    require("StlItem" in text, "no_viewer")
    require(sku != "K128" and not product.startswith("CoreS3"), "pilot_family")
    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 +.\-]*", product)
        and not re.search(r"Kit|Proto|Grove to Grove|[- ]Ext$", product, re.IGNORECASE),
        "unsupported_model",
    )
    core = page["path"].startswith("static/zh_CN/core/") and series in CORE
    unit = (
        page["path"].startswith("static/zh_CN/unit/") and series in UNIT and product.startswith("Unit ")
    )
    require(core or unit, "unsupported_class")
    require(re.fullmatch((r"[KC]" if core else "U") + r"\d{3}(?:-[A-Za-z0-9]+)*", sku, re.ASCII), "sku")
    require(
        lines[:3] == [f"# {product}", "", f'<span class="product-sku">SKU:{sku}</span>']
        and text.count("product-sku") == 1,
        "header",
    )
    model = product.replace(" ", "_")
    folder = f"Products/{sku}_{model}/Structures"
    path = f"{folder}/{model}.stl"
    marker = "## 结构文件"
    require(
        text.count(marker) == text.count("StlItem") == 1
        and text.count("StlViewer") == text.count("M5_Hardware") == 2
        and marker in lines,
        "ambiguous_section",
    )
    i = lines.index(marker)
    prefix = "\n".join(lines[:i])
    require(
        "<!--" not in prefix
        and not re.search(r"(?m)^\s*~~~", prefix)
        and len(re.findall(r"(?m)^ *```", prefix)) % 2 == 0,
        "comment_or_example",
    )
    require(
        lines[i + 1 : i + 7]
        == [
            "",
            f"- [{product} 结构文件]({HOST}tree/master/{folder})",
            "",
            "<StlViewer>",
            f'  <StlItem src="{HOST}blob/master/{path}" />',
            "</StlViewer>",
        ],
        "mismatched_product_link",
    )
    return {
        "path": path,
        "metadata": {
            "product": product,
            "sku": sku,
            "series": series,
            "kind": "design_source",
            "role": "mechanical",
            "subject": product,
            "evidence_collection": "products-docs",
            "evidence_path": page["path"],
            "evidence_line": i + 6,
            "evidence_sha256": sha(raw),
            "evidence_source_rev": DOCS,
            "license_ref": LICENSE.copy(),
        },
    }


def review(pages, tree):
    names, skus, links, folders, blobs = (Counter() for _ in range(5))
    for page, raw in pages:
        info = page["metadata"]
        names[info["product"].casefold()] += 1
        skus.update(s.strip().casefold() for s in info["sku"].split("/"))
        # Include references from unsupported products, even URL-escaped spellings.
        text = unquote(raw.decode("utf-8-sig")).casefold()
        links.update(set(re.findall(r"products/[^/\s]+/structures\b", text)))
    for path, (_, _, oid) in tree.items():
        if structure := re.match(r"products/[^/]+/structures/", path.casefold()):
            folders[structure[0].removesuffix("/")] += 1
        blobs[oid] += 1
    chosen, excluded = [], Counter()
    for page, raw in pages:
        try:
            entry = candidate(page, raw)
            path, meta = entry["path"], entry["metadata"]
            folder = path.rsplit("/", 1)[0].casefold()
            require(names[meta["product"].casefold()] == skus[meta["sku"].casefold()] == 1, "shared_id")
            require(links[folder] == folders[folder] == 1, "shared_folder")
            require(path in tree and tree[path][:2] == ("100644", "blob"), "missing_or_wrong_mode")
            oid = tree[path][2]
            require(blobs[oid] == 1, "shared_geometry")
        except ValueError as error:
            excluded[str(error)] += 1
            continue
        chosen.append((entry, oid))
    return chosen, dict(sorted(excluded.items()))


def inspect_stl(data, oid):
    """Validate binary framing and bounding box. Do not infer units or printability."""
    require(not data.startswith(b"version https://git-lfs.github.com/spec/"), "Unexpected LFS pointer")
    require(len(data) >= 84, "Missing binary STL header")
    blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    require(blob == oid, "Git blob mismatch")
    count = struct.unpack_from("<I", data, 80)[0]
    require(count and len(data) == 84 + 50 * count, "Invalid STL length or triangle count")
    low, high = [math.inf] * 3, [-math.inf] * 3
    for record in struct.iter_unpack("<12fH", memoryview(data)[84:]):
        require(all(map(math.isfinite, record[:12])), "Non-finite STL coordinate or normal")
        for axis in range(3):
            vertices = record[3 + axis : 12 : 3]
            low[axis] = min(low[axis], *vertices)
            high[axis] = max(high[axis], *vertices)
    require(all(a < b for a, b in zip(low, high)), "Empty STL extent")
    return {
        "blob": blob,
        "sha256": sha(data),
        "size_bytes": len(data),
        "triangles": count,
        "bounds": [low, high],
    }


def render(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def bundle(docs: Path, hardware: Path):
    """Verify both source trees and all originals before creating an importable plan."""
    tree = inventory(hardware)
    catalog = read_git(docs, DOCS, CATALOG, LIMIT)
    require(sha(catalog) == CATALOG_SHA, "Unreviewed public catalog")
    selected, skipped, _ = select(
        json.loads(catalog)["Products"], all_products=True, include_pilot=True
    )
    require(len(selected) == PUBLIC_PAGES and not skipped, "Unexpected public product set")

    def load(page):
        return page, read_git(docs, DOCS, page["path"], LIMIT)

    with ThreadPoolExecutor(max_workers=6) as pool:
        chosen, excluded = review(list(pool.map(load, selected)), tree)

    source = {
        "source": SOURCE,
        "source_rev": MECH,
        "collection": "design-sources",
        "root": ROOT,
        "entries": [],
    }
    originals, accepted, geometries = {}, [], set()
    total = 0
    for entry, oid in chosen:
        path, info = entry["path"], entry["metadata"]
        metadata("design-sources", path, dict(info, path=path, source=SOURCE, source_rev=MECH))
        data = read_git(hardware, MECH, path, min(LIMIT, MAX_TOTAL - total))
        proof = inspect_stl(data, oid)
        # An exporter can stamp a different model name into an otherwise identical file.
        geometry = sha(memoryview(data)[80:])
        require(geometry not in geometries, "Identical STL triangle records")
        geometries.add(geometry)
        total += len(data)
        originals[path] = data
        source["entries"].append(dict(entry, sha256=proof["sha256"]))
        accepted.append(
            {
                "path": path,
                "line": info["evidence_line"],
                "page_sha256": info["evidence_sha256"],
                **proof,
            }
        )
    Source.model_validate(source)
    plan = render({"sources": [source]})
    require(sha(plan) == PLAN_SHA, "Unreviewed structure plan")
    summary = {
        "source_rev": MECH,
        "evidence_source_rev": DOCS,
        "plan_sha256": sha(plan),
        "public_pages": len(selected),
        "originals": len(accepted),
        "size_bytes": total,
        "triangles": sum(a["triangles"] for a in accepted),
        "excluded": excluded,
    }
    return plan, originals, summary, accepted


def prepare(out: Path, docs: Path, hardware: Path):
    if out.exists():
        raise FileExistsError("Choose an unused output directory")
    plan, originals, summary, accepted = bundle(docs, hardware)
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    for path, data in originals.items():
        dest = out / ROOT / path
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with dest.open("xb") as stream:
            stream.write(data)
    (out / "report.json").write_bytes(render({**summary, "accepted": accepted}))
    pending = out / ".plan.tmp"
    pending.write_bytes(plan)
    pending.rename(out / "plan.json")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New private directory outside the repositories")
    parser.add_argument("docs", type=Path, help="Local nuxt-m5-docs Git repository")
    parser.add_argument("hardware", type=Path, help="Local M5_Hardware Git repository")
    args = parser.parse_args()
    print(json.dumps(prepare(args.out, args.docs, args.hardware), ensure_ascii=False))
