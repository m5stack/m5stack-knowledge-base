"""Check verbatim, unambiguous file titles within each pre-filtered language.

Run python -m benchmarks.check_center_titles BUNDLE_DIRECTORY. Only reads the
prepared center.json. This measures metadata lookup, not free-form search,
passage recall, API authorization, or external download availability.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from kb.center_search import rank_files
from ops import center_source


def check(assets):
    counts = Counter(a["title"] for a in assets)
    cases = first = top_five = missing = 0
    for asset in assets:
        if counts[asset["title"]] != 1:
            continue
        cases += 1
        results = rank_files(assets, asset["title"])
        rank = next((i for i, item in enumerate(results, 1) if item is asset), None)
        first += rank == 1
        top_five += rank is not None and rank <= 5
        missing += rank is None
    return {
        "pages": len(assets),
        "ambiguous_pages_excluded": len(assets) - cases,
        "unique_titles": cases,
        "top1": first,
        "top5": top_five,
        "not_retrieved": missing,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    try:
        bundle = center_source.load_bundle(args.bundle)
    except ValueError:
        parser.error("Invalid center.json")
    locales = {}
    for locale in ("zh_CN", "en", "ja"):
        assets = [
            dict(page.model_dump(), collection=center_source.COLLECTION, asset_id=str(i))
            for i, page in enumerate(bundle.pages)
            if page.locale == locale
        ]
        locales[locale] = check(assets)
    passed = all(m["unique_titles"] and m["unique_titles"] == m["top1"] for m in locales.values())
    result = {
        "target": bundle.target,
        "scope": "locale_filtered_verbatim_unique_titles_metadata_only",
        "multi_excluded": sum(p.locale == "multi" for p in bundle.pages),
        "locales": locales,
        "total": {k: sum(m[k] for m in locales.values()) for k in locales["en"]},
        "passed": passed,
    }
    print(json.dumps(result, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
