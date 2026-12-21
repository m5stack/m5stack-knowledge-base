"""Read approved public media and compare text, image, audio, PDF and video retrieval.

No credential is read unless --online is explicit. Does not load, read or
modify a service database. Publish only the aggregate report and source locks.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import operator
import os
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import httpx
from fastapi import HTTPException
from pypdf import PdfReader

from kb import models

from .media_samples import FIXTURE, directory, load, read, sha

MODEL = "models/" + models.EMBEDDING
NATIVE = "https://aihubmix.com/gemini/v1beta/" + MODEL + ":embedContent"


def parts(part):
    return part[1] if part[0] == "joint" else (part,)


def key(part):
    digest = hashlib.sha256((MODEL + str(models.DIMENSIONS)).encode())
    for mime, data in parts(part):
        digest.update(mime.encode())
        digest.update(hashlib.sha256(data if isinstance(data, bytes) else data.encode()).digest())
    return digest.hexdigest()


def content(part):
    mime, data = part
    return (
        {"text": data}
        if mime == "text"
        else {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode("ascii")}}
    )


def native(client, credential, part):
    body = {
        "model": MODEL,
        "content": {"parts": [content(p) for p in parts(part)]},
        "outputDimensionality": models.DIMENSIONS,
    }
    reply = client.post(NATIVE, headers={"x-goog-api-key": credential[7:]}, json=body)
    reply.raise_for_status()
    return models.unit_vector(reply.json()["embedding"]["values"])


def save(cache, k, vector):
    with tempfile.NamedTemporaryFile(mode="w", dir=cache, delete=False) as out:
        json.dump({"v": vector}, out)
    Path(out.name).replace(cache / (k + ".json"))


def encode(root, materials, titles, online):
    cache = directory(root / "embs")
    inputs = {key(part): part for part in materials}
    todo = {k: v for k, v in inputs.items() if not (cache / (k + ".json")).exists()}
    if todo and not online:
        raise ValueError(f"Missing {len(todo)} cached vectors. --online allows paid model calls.")
    if todo:
        secret = models.Settings(key_file=Path(os.environ["KB_MODEL_KEY_FILE"])).authorization()
        labels = sorted({s for m, s in todo.values() if m == "text" and s in titles})
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=35) as client:
            for offset in range(0, len(labels), models.BATCH):
                batch = labels[offset : offset + models.BATCH]
                reply = client.post(
                    models.PROVIDER + "embeddings",
                    headers={"Authorization": secret},
                    json={"input": batch, "model": models.EMBEDDING, "dimensions": models.DIMENSIONS},
                )
                reply.raise_for_status()
                for label, vector in zip(batch, models.vectors(reply.json(), len(batch)), strict=True):
                    k = key(("text", label))
                    save(cache, k, vector)
                    del todo[k]
            for k, part in todo.items():
                vector = native(client, secret, part)
                save(cache, k, vector)
                time.sleep(0.6)
    return {k: models.unit_vector(json.loads(read(cache / (k + ".json"), 65536))["v"]) for k in inputs}


def dot(left, right):
    return sum(map(operator.mul, left, right))


def rank(scores, valid):
    """Rank distinct products. Ties use the worst rank of the highest valid score."""
    best = max(scores[name] for name in valid)
    return 1 + sum(score >= best for name, score in scores.items() if name not in valid)


def metrics(ranks):
    return {
        "n": len(ranks),
        "first": ranks.count(1),
        "top3": sum(r <= 3 for r in ranks),
        "top5": sum(r <= 5 for r in ranks),
        "mrr": round(statistics.mean(1 / r for r in ranks), 5) if ranks else None,
    }


def match(query, bank):
    # A product's two views never take two places in a shortlist.
    return {name: max(dot(query, vec) for vec in group) for name, group in bank.items()}


def compare(queries, bank, correct):
    return metrics([rank(match(q, bank), valid) for q, valid in zip(queries, correct, strict=True)])


def single(entries):
    return {k: [v] for k, v in entries.items()}


def cross_view(groups, hashes):
    """Query second views against the complete first-view gallery, and conversely."""
    duplicate = Counter(hashes.values())
    result = {}
    for index, direction in enumerate(("first_to_second", "second_to_first")):
        gallery = single({k: v[1 - index] for k, v in groups.items() if len(v) > 1 - index})
        rows = []
        for name, pair in groups.items():
            if len(pair) == 2:
                position = rank(match(pair[index], gallery), {name})
                unique = all(duplicate[hashes[name, j]] == 1 for j in (0, 1))
                rows.append((position, unique))
        result[direction] = {
            "gallery": len(gallery),
            "all": metrics([r for r, _ in rows]),
            "unique": metrics([r for r, unique in rows if unique]),
        }
    return result


def open_set(groups, focus):
    """Use the identical opposite-view gallery for known and withheld queries."""
    hits = []
    for i, name in enumerate(focus):
        for view in (0, 1):
            scores = {k: dot(groups[name][view], groups[k][1 - view]) for k in focus[:36]}
            hits.append((max(scores.values()), i < 36, i < 36 and rank(scores, {name}) == 1))
    return {
        str(threshold): {
            "known_correct": sum(ok and s >= threshold for s, known, ok in hits),
            "known_wrong": sum(known and not ok and s >= threshold for s, known, ok in hits),
            "unknown_accepted": sum(not known and s >= threshold for s, known, ok in hits),
        }
        for threshold in (0.7, 0.8, 0.9)
    }


def second_view(images, normal, brand, combined):
    """Same queries for all five strategies. Remove the answer to test rejection."""
    banks = {
        "first": {k: v[0] for k, v in images.items()},
        "title": normal,
        "brand": brand,
        "joint": combined,
    }
    trials = {k: [] for k in [*banks, "mean"]}
    for product, group in images.items():
        if len(group) < 2:
            continue
        scores = {
            label: {k: dot(group[1], v) for k, v in gallery.items()} for label, gallery in banks.items()
        }
        # Fixed weights. No fitting and no label-based correction.
        scores["mean"] = {k: (scores["first"][k] + scores["brand"][k]) / 2 for k in images}
        for label, row in scores.items():
            pos = rank(row, {product})
            closest_other = max(v for k, v in row.items() if k != product)
            trials[label].append((pos, row[product], closest_other))
    return {
        label: {
            **metrics([pos for pos, _, _ in rows]),
            "threshold": {
                str(t): {
                    "known_correct": sum(pos == 1 and target >= t for pos, target, other in rows),
                    "known_wrong": sum(pos > 1 and other >= t for pos, target, other in rows),
                    "without_target_accepted": sum(other >= t for _, _, other in rows),
                }
                for t in (0.7, 0.8, 0.9)
            },
        }
        for label, rows in trials.items()
    }


def measure(names, pictures, extras, root, online=False, joint=False):
    focus = FIXTURE["focus"]
    questions = [x["text"] for x in FIXTURE["appearance"]]
    accepted = [set(x["accept"]) for x in FIXTURE["appearance"]]
    titles = set(names.values()) | {"M5Stack " + x for x in names.values()}
    texts = set(questions) | titles
    if extras:
        texts.update(x[k] for x in FIXTURE["drawing"] for k in ("part", "topic"))
    pairs = {
        name: ("joint", (("text", "M5Stack " + title), pictures[name, 0]))
        for name, title in names.items()
        if joint
    }
    vectors = encode(
        root,
        [*pictures.values(), *pairs.values(), *extras.values(), *(("text", s) for s in sorted(texts))],
        titles,
        online,
    )

    def text(s):
        return vectors[key(("text", s))]

    images = {
        name: [vectors[key(pictures[name, i])] for i in (0, 1) if (name, i) in pictures]
        for name in names
    }
    hashes = {k: sha(v[1]) for k, v in pictures.items()}
    report = {
        "model": models.EMBEDDING,
        "dimensions": models.DIMENSIONS,
        "products": len(names),
        "pictures": len(pictures),
        "unique_pictures": len(set(hashes.values())),
        "gallery_sha256": FIXTURE["images_sha256"],
        "cross_view": cross_view(images, hashes),
        "open_set_36": open_set(images, focus),
    }
    normal = {n: text(t) for n, t in names.items()}
    brand = {n: text("M5Stack " + t) for n, t in names.items()}
    descriptions = [text(q) for q in questions]
    for group in (focus[:36], focus, sorted(names)):
        subset = {n: images[n] for n in group}
        label = str(len(group))
        if len(group) == 72:
            report["cross_view_72"] = cross_view(
                subset, {p: h for p, h in hashes.items() if p[0] in subset}
            )
        report["description_to_images_" + label] = compare(descriptions, subset, accepted)
        report["description_to_titles_" + label] = compare(
            descriptions, single({n: normal[n] for n in group}), accepted
        )
    # Score each dot product once in both directions. The second view is
    # an independent test of image→name, but a second candidate for name→image.
    for label, labels in (("title", normal), ("brand", brand)):
        ranks = []
        matches = {n: {} for n in names}
        sample = []
        for product, group in images.items():
            for photo in group:
                scores = {n: dot(photo, v) for n, v in labels.items()}
                position = rank(scores, {product})
                ranks.append(position)
                if product in focus:
                    sample.append(position)
                for n, score in scores.items():
                    matches[n][product] = max(score, matches[n].get(product, -2))
        report["images_to_" + label] = metrics(ranks)
        report["images72_to_" + label] = metrics(sample)
        report[label + "_to_images"] = metrics([rank(scores, {n}) for n, scores in matches.items()])
    if extras:
        evaluate_extras(
            report, extras, vectors, images, focus, normal, brand, questions, accepted, text
        )
    if pairs:
        combined = {name: vectors[key(p)] for name, p in pairs.items()}
        report["second_view_661"] = second_view(images, normal, brand, combined)
        report["description_to_joint"] = compare(descriptions, single(combined), accepted)
        for kind in ("voice", "video"):
            queries = {n: vectors[key(p)] for (k, n), p in extras.items() if k == kind}
            if queries:
                targets = accepted if kind == "voice" else [{n} for n in queries]
                report[kind + "_to_joint"] = compare(queries.values(), single(combined), targets)
    return report


def evaluate_extras(report, extras, vectors, images, focus, normal, brand, questions, accepted, text):
    def bank(kind):
        return {n: [vectors[key(x)]] for (k, n), x in extras.items() if k == kind}

    voice = [group[0] for group in bank("voice").values()]
    movies = bank("video")
    video_queries = [group[0] for group in movies.values()]
    targets = [{n} for n in movies]
    report["voice_to_phrase"] = compare(
        voice, single({q: text(q) for q in questions}), [{q} for q in questions]
    )
    for group in (focus, sorted(images)):
        subset = {n: images[n] for n in group}
        report[f"voice_to_images_{len(group)}"] = compare(voice, subset, accepted)
        report[f"video_to_images_{len(group)}"] = compare(video_queries, subset, targets)
    for label, labels in (("title", normal), ("brand", brand)):
        report["voice_to_" + label] = compare(voice, single(labels), accepted)
        report["video_to_" + label] = compare(video_queries, single(labels), targets)
        report[label + "_to_video"] = compare([labels[n] for n in movies], movies, targets)
    targets = [{i} for i in range(len(FIXTURE["drawing"]))]
    for cue in ("part", "topic"):
        qs = [text(row[cue]) for row in FIXTURE["drawing"]]
        for kind in ("pdf", "raster"):
            report[cue + "_to_" + kind] = compare(qs, bank(kind), targets)
    report["pdf_to_raster"] = compare([x[0] for x in bank("pdf").values()], bank("raster"), targets)
    pages = [
        PdfReader(io.BytesIO(extras["pdf", i][1])).pages[0].extract_text() for i in range(len(targets))
    ]
    report["part_unique_text_match"] = sum(
        [j for j, page in enumerate(pages) if row["part"] in page] == [i]
        for i, row in enumerate(FIXTURE["drawing"])
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Pinned product-sync directory")
    parser.add_argument("work", type=Path, help="Private cache outside the repository")
    parser.add_argument("--fetch", action="store_true", help="Fetch missing public media")
    parser.add_argument(
        "--joint", action="store_true", help="Also compare joint title + picture inputs"
    )
    parser.add_argument(
        "--extras", action="store_true", help="Include approved clips, TTS and diagrams"
    )
    parser.add_argument(
        "--prepare-extras", type=Path, help="Directory with the two pinned schematic PDFs"
    )
    parser.add_argument(
        "--online", action="store_true", help="Send approved samples to the model (paid)"
    )
    args = parser.parse_args()
    args.extras = bool(args.extras or args.prepare_extras)
    try:
        names, images, extras = load(args)
        result = measure(names, images, extras, args.work, args.online, args.joint)
    except (
        httpx.HTTPError,
        HTTPException,
        models.Unavailable,
        KeyError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(
            f"Benchmark unavailable ({type(exc).__name__}). Verify the fixture, cache and opt-in flags."
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
