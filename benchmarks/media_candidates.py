"""Offline photo shortlist diagnostic. Requires the existing multimodal cache."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from fastapi import HTTPException

from kb import models
from kb.db import canonical
from ops.product_sync import Bundle

from .media_samples import FIXTURE, load, picture_type, sha
from .multimodal import dot, encode, key, metrics, rank

SERIES = "b9747879229295dc29333bb6a23e661b1da4d8f987a363f70b02eae88ffdf136"


def accepts(scores, gap):
    """Abstain on a tie, a lone candidate or a small lead over the runner-up."""
    if len(scores) < 2:
        return False
    first, second = sorted(scores.values(), reverse=True)[:2]
    return first >= 0.8 and first > second and first - second >= gap


def compare(images, series, *, samples=None):
    if set(images) != set(series) or any(len(v) not in (1, 2) for v in images.values()):
        raise ValueError("Expected one or two views for each labeled product")
    sizes = Counter(series.values())
    policies = {gap: Counter(correct=0, wrong=0, absent_accepted=0) for gap in (0, 0.05, 0.1)}
    trials = []
    ids = {name: i for i, name in enumerate(images)}
    for name, views in images.items():
        if len(views) != 2:
            continue
        scores = {k: dot(views[1], pair[0]) for k, pair in images.items()}
        local = {k: v for k, v in scores.items() if series[k] == series[name]}
        position = rank(scores, {name})
        trials.append((position, rank(local, {name}), sizes[series[name]]))
        if samples is not None:
            # A sixth item keeps five after withholding the true match. Place
            # the answer last on ties, as in the aggregate rank calculation.
            def top(s, answer=name):
                order = sorted(s, key=lambda k: (-s[k], k == answer, ids[k]))
                return [[ids[k], s[k]] for k in order[:6]]

            samples.append(
                {
                    "id": ids[name],
                    "ranks": list(trials[-1][:2]),
                    "banks": [top(scores), top(local)],
                }
            )
        absent = {k: v for k, v in scores.items() if k != name}
        for gap, counts in policies.items():
            if accepts(scores, gap):
                counts["correct" if position == 1 else "wrong"] += 1
            counts["absent_accepted"] += int(accepts(absent, gap))
    return {
        "products": len(images),
        "series": len(sizes),
        "all": metrics([r for r, _, _ in trials]),
        "known_series": metrics([r for _, r, _ in trials]),
        "series_with_at_least_ten_products": {
            "unfiltered": metrics([r for r, _, size in trials if size >= 10]),
            "filtered": metrics([r for _, r, size in trials if size >= 10]),
        },
        "global_min_cosine": 0.8,
        "global_by_min_gap": {str(gap): dict(c) for gap, c in policies.items()},
    }


def export_review(destination, names, bundle, pictures, samples):
    """Export only pinned public photos and scores. Never copy the vector cache."""
    project = Path(__file__).resolve().parents[1]
    destination = destination.absolute()
    if destination.resolve().is_relative_to(project) or destination.is_symlink():
        raise ValueError("Review must be outside the repository")
    if destination.exists():
        raise FileExistsError(destination)
    pages = {page.product: page for page in bundle.pages}
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        folder = Path(tmp) / "review"
        assets = folder / "assets"
        assets.mkdir(mode=0o700, parents=True)
        shutil.copyfile(project / "kb/static/logo.svg", assets / "logo.svg")
        products = []
        for name in names:
            page = pages[name]
            product = {"name": name, "series": page.series, "sku": page.sku}
            for i, kind in enumerate(("cover", "query")):
                if (name, i) not in pictures:
                    continue
                mime, data = pictures[name, i]
                if picture_type(data) != mime:
                    raise ValueError("Unexpected photo")
                filename = sha(data) + "." + mime.split("/")[1]
                (assets / filename).write_bytes(data)
                product[kind] = filename
            products.append(product)
        data = json.dumps({"products": products, "samples": samples}, separators=(",", ":"))
        # The template has a single script. JSON strings cannot close it or
        # inject HTML, and the content policy pins its exact inline bytes.
        html = Path(__file__).with_name("photo_review.html").read_text(encoding="utf-8")
        html = html.replace("__REVIEW_DATA__", data.replace("<", r"\u003c"))
        script = html.split("<script>", 1)[1].split("</script>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        (folder / "index.html").write_bytes(html.replace("__SCRIPT_HASH__", digest, 1).encode())
        folder.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--review", type=Path, help="Export a new offline gallery outside the repo")
    parser.set_defaults(fetch=False, prepare_extras=None, extras=False)
    args = parser.parse_args()
    try:
        names, pictures, _ = load(args)
        bundle = Bundle.model_validate_json((args.bundle / "products.json").read_bytes())
        series = {page.product: page.series for page in bundle.pages}
        if sha(canonical(sorted(series.items())).encode()) != SERIES:
            raise ValueError("Catalog grouping changed")
        vectors = encode(args.work, pictures.values(), set(), online=False)
        images = {
            name: [vectors[key(pictures[name, i])] for i in (0, 1) if (name, i) in pictures]
            for name in names
        }
        samples = [] if args.review else None
        report = compare(images, series, samples=samples)
        if args.review:
            export_review(args.review, names, bundle, pictures, samples)
    except (HTTPException, OSError, KeyError, TypeError, ValueError):
        print(json.dumps({"error": "Check the catalog, offline cache and unused output path"}))
        return 2
    report.update(
        model=models.EMBEDDING,
        dimensions=models.DIMENSIONS,
        gallery_sha256=FIXTURE["images_sha256"],
        series_sha256=SERIES,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
