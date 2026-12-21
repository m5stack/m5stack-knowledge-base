"""Paired local OCR and image retrieval on the same content-addressed gallery."""

from __future__ import annotations

import argparse
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import HTTPException

from kb import models
from kb.db import canonical
from ops.product_sync import Bundle

from .media_candidates import SERIES
from .media_samples import FIXTURE, load, sha
from .multimodal import dot, encode, key, metrics, rank


def read_text(data: bytes, digests: set[str]):
    """Require one revision-3 observation per distinct image, including empty results."""
    rows = {}
    for line in data.splitlines():
        item = json.loads(line)
        if (
            not isinstance(item, dict)
            or set(item) != {"sha256", "revision", "lines"}
            or item["revision"] != 3
            or item["sha256"] not in digests
            or item["sha256"] in rows
            or not isinstance(item["lines"], list)
            or not all(isinstance(t, str) for t in item["lines"])
        ):
            raise ValueError("Unexpected OCR observation")
        rows[item["sha256"]] = item["lines"]
    if not rows.keys() == digests:
        raise ValueError("Missing OCR observation")
    return rows


def norm(label):
    return re.sub("[^A-Z0-9]", "", unicodedata.normalize("NFKC", label).upper())


def terms(lines):
    # Never construct a code by combining separate observations.
    return {token for line in lines if len(token := norm(line)) >= 3}


def trigrams(lines):
    return {line[i : i + 3] for line in lines for i in range(len(line) - 2)}


def text_bank(covers):
    """Binary character trigrams with IDF from the reference covers alone."""
    counts = Counter(t for group in covers.values() for t in group)
    weights = {t: (1 + math.log((1 + len(covers)) / (1 + n))) ** 2 for t, n in counts.items()}

    def length(group):
        return math.sqrt(math.fsum(weights[t] for t in group))

    lengths = {p: length(group) for p, group in covers.items()}

    def score(query):
        known = query.intersection(weights)
        scale = length(known)
        return {
            p: math.fsum(weights[t] for t in known & group) / (scale * lengths[p])
            if scale and lengths[p]
            else 0.0
            for p, group in covers.items()
        }

    return score


def votes(scores, *, visual=False):
    """Use the last tied position and no contribution for absent text overlap."""
    order = sorted(scores.values(), reverse=True)
    weights = {value: 1 / (20 + pos) for pos, value in enumerate(order, 1)}
    return {k: weights[v] if visual or v > 0 else 0.0 for k, v in scores.items()}


def labels(catalog):
    # One normalized whole line. Retain every product that shares a label.
    lookup = defaultdict(set)
    for name, sku in catalog.items():
        if len(code := norm(sku or "")) >= 4 and re.search(r"\d", code):
            lookup[code].add(name)
        if len(title := norm(name)) >= 5:
            lookup[title].add(name)
    return lookup


def candidates(tokens, lookup):
    return {
        p
        for line in tokens
        for term in (line, line.removeprefix("SKU"), line.removeprefix("M5STACK"))
        for p in lookup.get(term, ())
    }


def compare(images, ocr, catalog, series):
    if not images.keys() == catalog.keys() == series.keys():
        raise ValueError("Mismatched reference products")
    lookup = labels(catalog)
    covers = {name: trigrams(terms(ocr[name, 0])) for name in images}
    search = text_bank(covers)
    groups, restricted = defaultdict(list), defaultdict(list)
    choices = Counter(correct=0, wrong=0, ambiguous=0, unknown=0)
    by_method = defaultdict(list)
    for name, views in images.items():
        if len(views) < 2:
            continue
        photo = {k: dot(views[1], v[0]) for k, v in images.items()}
        tokens = terms(ocr[name, 1])
        text = search(trigrams(tokens))
        clue = candidates(tokens, lookup)
        selected = len(clue) == 1
        if selected:
            choices["correct" if name in clue else "wrong"] += 1
        else:
            choices["ambiguous" if clue else "unknown"] += 1
        visual_vote, text_vote = votes(photo, visual=True), votes(text)
        fused = {k: visual_vote[k] + text_vote[k] for k in images}
        # An exact unique label gets one place. Never remove alternatives.
        preferred = {k: 2.0 if selected and k in clue else v for k, v in photo.items()}
        for method, scores in (
            ("image", photo),
            ("ocr", text),
            ("rrf", fused),
            ("label_then_image", preferred),
        ):
            by_method[method].append(rank(scores, {name}))
        position = by_method["image"][-1]
        groups["target_label_read" if name in clue else "target_label_not_read"].append(position)
        group = "ocr_tokens" if tokens else "no_ocr_tokens"
        groups[group].append(position)
        within = {k: v for k, v in photo.items() if series[k] == series[name]}
        restricted[group].append(rank(within, {name}))
    base = by_method["image"]
    return {
        "label_decisions": dict(choices),
        "by_query": {k: metrics(v) for k, v in groups.items()},
        "by_query_known_series": {k: metrics(v) for k, v in restricted.items()},
        "methods": {
            k: {
                **metrics(v),
                "gained_first": sum(i != 1 and j == 1 for i, j in zip(base, v, strict=True)),
                "lost_first": sum(i == 1 and j != 1 for i, j in zip(base, v, strict=True)),
            }
            for k, v in by_method.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("ocr", type=Path)
    parser.set_defaults(fetch=False, prepare_extras=None, extras=False)
    args = parser.parse_args()
    try:
        names, pictures, _ = load(args)
        data = args.ocr.read_bytes()
        rows = read_text(data, {sha(image) for _, image in pictures.values()})
        ocr = {ref: rows[sha(image)] for ref, (_, image) in pictures.items()}
        bundle = Bundle.model_validate_json((args.bundle / "products.json").read_bytes())
        vectors = encode(args.work, pictures.values(), set(), online=False)
        images = {
            name: [vectors[key(pictures[name, i])] for i in (0, 1) if (name, i) in pictures]
            for name in names
        }
        series = {p.product: p.series for p in bundle.pages}
        if sha(canonical(sorted(series.items())).encode()) != SERIES:
            raise ValueError("Catalog grouping changed")
        report = compare(images, ocr, {p.product: p.sku for p in bundle.pages}, series)
        report.update(
            model=models.EMBEDDING,
            dimensions=models.DIMENSIONS,
            gallery_sha256=FIXTURE["images_sha256"],
            ocr_sha256=sha(data),
            series_sha256=SERIES,
            unique_images=len(rows),
            ocr="Vision revision 3, accurate, en-US, no language correction",
        )
    except (HTTPException, OSError, KeyError, TypeError, ValueError):
        print(json.dumps({"error": "Check the reviewed gallery, vectors and local text observations"}))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
