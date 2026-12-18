"""Prepare an additive product-only plan from the same Git snapshot as the pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from kb.access import relative
from kb.originals import Metadata

if __package__:
    from .prepare_pilot import DOCS, LIMIT, read_git
else:
    from prepare_pilot import DOCS, LIMIT, read_git

CATALOG = "static/json/product_collection_cn.json"
SOURCE = "M5Stack additional product documentation"
PILOT_NAMES = {"CoreInk", "StickS3", "Cardputer", "Unit CamS3"}
# Only roots attested by the frozen product catalog. No recursive scans, tutorial
# roots, generated supplements, external links, or paths from a working tree.
PRODUCT_ROOTS = {
    "1515",
    "accessory",
    "addon",
    "ai_hardware",
    "app",
    "atom",
    "base",
    "cap",
    "chain",
    "core",
    "coreink",
    "faces",
    "hat",
    "iot",
    "module",
    "stamp",
    "stamplc",
    "tab5",
    "tool",
    "unit",
}
PRODUCT_FILES = {"CardputerZero", "Cardputer_for_UNO_Q", "StackChan"}


def _public_path(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name.startswith("/zh_CN/")
        or any(x in name for x in ("?", "#", "%", "\\"))
    ):
        raise ValueError("Not a product path")
    short = relative(name.removeprefix("/zh_CN/").removesuffix(".md"))
    if short not in PRODUCT_FILES and (
        "/" not in short or short.partition("/")[0] not in PRODUCT_ROOTS
    ):
        raise ValueError("Not a product root")
    return f"static/zh_CN/{short}.md"


def _selector(path: str) -> str:
    value = path.removeprefix("static/zh_CN/").removeprefix("/zh_CN/").removesuffix("/")
    value = relative(value.removesuffix(".md"))
    if value not in PRODUCT_FILES and value.partition("/")[0] not in PRODUCT_ROOTS:
        raise ValueError("Select a catalog product root or path")
    return value


def _placeholder(text: str) -> bool:
    """Exclude whole-document placeholders, never a 'coming soon' feature in a real page."""
    marker = re.compile(r"^(?:coming[\s_-]*soon|敬请期待|即将推出)$", re.IGNORECASE)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r'<span\s+class="product-sku">[^<]*</span>', "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:img|PictureViewer)\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"!\[[^]\n]*\]\([^)\n]*\)", "", text)
    for line in text.splitlines():
        cleaned = line.strip(" \t#>*_~.-!！。…\x60")
        if not cleaned or marker.fullmatch(cleaned) or line.lstrip().startswith("#"):
            continue
        return False
    return True


def select(products: list[dict], *, paths=(), series=(), all_products=False, include_pilot=False):
    """Return only unique catalog paths with consistent public metadata."""
    if all_products and (paths or series):
        raise ValueError("Use --all alone")
    if not (all_products or paths or series):
        paths = ("unit",)
    selected_paths = sorted({_selector(p) for p in paths})
    selected_series = sorted(set(series))
    available_series = {p.get("series") for p in products if p.get("public") is True}
    if not set(selected_series) <= available_series:
        raise ValueError("Unknown public series")

    groups = defaultdict(list)
    skipped = []
    for row, product in enumerate(products, 1):
        if product.get("public") is not True:
            skipped.append({"row": row, "reason": "not_public"})
            continue
        try:
            path = _public_path(product.get("link") or "")
        except ValueError:
            skipped.append({"row": row, "reason": "outside_product_paths"})
            continue
        groups[path].append(product)

    chosen = []
    for path, versions in sorted(groups.items()):
        short = path.removeprefix("static/zh_CN/").removesuffix(".md")
        p = versions[0]
        if not include_pilot and any(
            x["series"] == "Core" or x["name"] in PILOT_NAMES for x in versions
        ):
            reason = "in_pilot"
        elif len({(x["name"], x["sku"], x["series"]) for x in versions}) > 1:
            reason = "metadata_conflict"
        elif selected_paths and not any(
            short == v or short.startswith(v + "/") for v in selected_paths
        ):
            reason = "outside_path_filter"
        elif selected_series and p["series"] not in selected_series:
            reason = "outside_series_filter"
        else:
            reason = None
            metadata = {
                "product": p["name"],
                "sku": p["sku"],
                "series": p["series"],
                "locale": "zh_CN",
                "role": "guide",
            }
            Metadata(path=path, **metadata)
            chosen.append({"path": path, "metadata": metadata})
        if reason:
            skipped.append({"path": path, "reason": reason})
        skipped.extend({"path": path, "reason": "duplicate_path"} for _ in versions[1:])
    scope = {"paths": selected_paths, "series": selected_series, "all": all_products}
    return chosen, skipped, scope


def prepare(out: Path, docs: Path, *, paths=(), series=(), all_products=False):
    """Publish the plan only after every selected immutable Git object was read."""
    catalog = read_git(docs, DOCS, CATALOG, LIMIT)
    products = json.loads(catalog)["Products"]
    candidates, skipped, scope = select(products, paths=paths, series=series, all_products=all_products)
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    entries = []
    bytes_total = 0

    def load(entry):
        return read_git(docs, DOCS, entry["path"], LIMIT)

    with ThreadPoolExecutor(max_workers=4) as readers:
        for entry, content in zip(candidates, readers.map(load, candidates)):
            path = entry["path"]
            if _placeholder(content.decode("utf-8-sig")):
                skipped.append({"path": path, "reason": "empty_or_placeholder"})
                continue
            destination = out / "pages" / path
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with destination.open("xb") as target:
                target.write(content)
            entries.append({**entry, "sha256": hashlib.sha256(content).hexdigest()})
            bytes_total += len(content)

    summary = {
        "source_rev": DOCS,
        "catalog_sha256": hashlib.sha256(catalog).hexdigest(),
        "selection": scope,
        "catalog_count": len(products),
        "included": len(entries),
        "size_bytes": bytes_total,
        "skipped": dict(sorted(Counter(x["reason"] for x in skipped).items())),
    }
    (out / "report.json").write_text(
        json.dumps({**summary, "skipped_rows": skipped}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    source = {
        "collection": "products-docs",
        "source": SOURCE,
        "connector": "directory",
        "source_rev": DOCS,
        "root": "pages",
        "entries": entries,
    }
    plan = {"sources": [source] if entries else []}
    pending = out / ".plan.tmp"
    pending.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.rename(out / "plan.json")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New directory outside the public source tree")
    parser.add_argument(
        "docs", type=Path, help="Local nuxt-m5-docs Git clone containing the pinned commit"
    )
    parser.add_argument("--all", action="store_true", help="All remaining catalog products")
    parser.add_argument(
        "--path",
        "--path-prefix",
        action="append",
        default=[],
        help="Public path or directory, e.g. unit or /zh_CN/unit/Unit_DoF6 (repeatable)",
    )
    parser.add_argument(
        "--series",
        action="append",
        default=[],
        help="Exact series, intersected with --path when present (repeatable)",
    )
    args = parser.parse_args()
    try:
        report = prepare(
            args.out, args.docs, paths=args.path, series=args.series, all_products=args.all
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False))
