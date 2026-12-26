"""Build a new, page-local PDF layout index from a read-only manifest snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium

from kb import originals, pdf_hints, pdf_sections, pdf_text, review_policy
from kb.db import Store
from ops.pdf_mineru import MODEL

SCHEMA = """CREATE TABLE layout(
    sha TEXT, extraction TEXT, page INTEGER, digest TEXT, blocks TEXT,
    PRIMARY KEY(sha,extraction,page)
) WITHOUT ROWID"""


def inventory(store):
    groups = {}
    records = 0
    with store.connect() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        review_policy.require_loaded(store, db)
        for row in db.execute(
            originals.ASSET + "AND a.revision=d.current_revision AND d.path LIKE '%.pdf'"
        ):
            asset = store.serving_asset(originals.as_asset(row))
            media = asset.get("media")
            if asset["availability"] != "available" or asset["parse_status"] != "ready" or not media:
                continue
            if not media.get("text_sha256"):
                continue
            key = asset["sha256"], media["text_sha256"]
            previous = groups.setdefault(key, media)
            if any(previous.get(k) != media.get(k) for k in ("method", "pages", "ocr_pages")):
                raise ValueError("Conflicting PDF page metadata")
            records += 1
    return records, groups


def verified(store, digest):
    data = originals.blob_path(store, digest).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("PDF layout input digest mismatch")
    return data


def bookmarks(raw, count, stats):
    hints = defaultdict(list)
    try:
        with pdfium.PdfDocument(raw) as doc:
            if len(doc) != count:
                raise ValueError("PDF and extraction page counts differ")
            for item in doc.get_toc(max_depth=4):
                dest = item.get_dest()
                index = dest.get_index() if dest else None
                if index is None or not 0 <= index < count:
                    continue
                text = item.get_title().strip()
                if text and len(text) <= 256 and len(hints[index + 1]) < pdf_hints.MAX_PER_PAGE:
                    hints[index + 1].append(
                        {"text": text, "level": item.level + 1, "source": "bookmark"}
                    )
    except (pdfium.PdfiumError, UnicodeError):
        # A damaged outline does not invalidate an independently verified extraction.
        stats["bookmark_errors"] += 1
        return {}
    return hints


def suggestions(directory, sha, count, stats):
    path = directory / (sha + ".json")
    if not path.is_file():
        return {}
    try:
        if path.is_symlink() or path.stat().st_size > pdf_hints.MAX_JSON:
            raise ValueError("Invalid hint cache")
        cache = json.loads(path.read_bytes(), object_pairs_hook=pdf_hints._object)
        if (
            not isinstance(cache, dict)
            or cache.get("sha256") != sha
            or cache.get("model") != MODEL
            or type(cache.get("pages")) is not int
            or cache["pages"] != count
            or not isinstance(cache.get("hints"), dict)
        ):
            raise ValueError("Stale hint cache")
        hints = {}
        for key, items in cache["hints"].items():
            page = int(key)
            if (
                not 1 <= page <= count
                or str(page) != key
                or not isinstance(items, list)
                or len(items) > pdf_hints.MAX_PER_PAGE
            ):
                raise ValueError("Invalid hint page")
            for item in items:
                if (
                    not isinstance(item, dict)
                    or item.get("source") != "mineru"
                    or type(item.get("level")) is not int
                    or not 1 <= item["level"] <= 4
                    or not isinstance(item.get("text"), str)
                    or not 0 < len(item["text"]) <= 256
                ):
                    raise ValueError("Invalid hint")
            hints[page] = items
    except (ValueError, RecursionError):
        stats["rejected_hint_files"] += 1
        return {}
    stats["mineru_files"] += 1
    return hints


def layout(body, page, outline, extra, stats):
    # A publisher bookmark takes precedence when a model recognizes the
    # same printed label but infers a different nesting depth.
    native = {pdf_sections._key(h["text"]) for h in outline}
    hints = outline + [h for h in extra if pdf_sections._key(h["text"]) not in native]
    blocks = pdf_sections.segment([body], {1: hints})
    for block in blocks:
        block["page"] = page
    if hints:
        lines = [s.strip() for s in body.split("\n")]
        anchors = pdf_sections._anchors(lines, hints)
        # Only count a hint if the segmenter emitted that title at the matched line.
        printed = {b["first"] - 1: b["heading"] for b in blocks if b["kind"] == "paragraph"}
        used = {}
        for i, (width, level) in anchors.items():
            title = " ".join(lines[i : i + width])
            label = printed.get(i, "")
            if label == title or label.endswith(" › " + title):
                used[i] = (pdf_sections._key(title), level)
        for name, items in (("bookmark", outline), ("mineru", extra)):
            stats[name + "_candidates"] += len(items)
            keys = {(pdf_sections._key(h["text"]), h["level"]) for h in items}
            stats[name + "_anchored"] += len(keys.intersection(used.values()))
        if extra and used:
            before = {
                b["first"] - 1: b["heading"].split(" › ")[-1]
                for b in pdf_sections.segment([body], {1: outline})
                if b["kind"] == "paragraph"
            }
            if any(key != pdf_sections._key(before.get(i, "")) for i, (key, _) in used.items()):
                stats["mineru_added_pages"] += 1
    return blocks


def populate(store, db, directory):
    records, groups = inventory(store)
    stats = dict.fromkeys(
        (
            "pages",
            "heading_pages",
            "header_blocks",
            "bookmark_errors",
            "bookmark_candidates",
            "bookmark_anchored",
            "mineru_files",
            "rejected_hint_files",
            "mineru_candidates",
            "mineru_anchored",
            "mineru_added_pages",
        ),
        0,
    )
    kinds = Counter()
    db.execute(SCHEMA)
    for (sha, extraction), media in groups.items():
        pages = pdf_text.decode(verified(store, extraction), sha, media)
        outline = bookmarks(verified(store, sha), len(pages), stats)
        extra = {}
        if directory and (store.pdf_review.decisions or {}).get(sha) == "approved":
            extra = suggestions(directory, sha, len(pages), stats)
        for page, body in enumerate(pages, 1):
            blocks = layout(body, page, outline.get(page, []), extra.get(page, []), stats)
            db.execute(
                "INSERT INTO layout VALUES(?,?,?,?,?)",
                (
                    sha,
                    extraction,
                    page,
                    hashlib.sha256(body.encode()).hexdigest(),
                    json.dumps(blocks, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            stats["pages"] += 1
            stats["heading_pages"] += any(b["heading"] for b in blocks)
            stats["header_blocks"] += sum(bool(b["header"]) for b in blocks)
            kinds.update(b["kind"] for b in blocks)
    return {"records": records, "files": len(groups), **stats, "blocks": kinds}


def build(store, output, hints=None):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    if hints is not None and not hints.is_dir():
        raise NotADirectoryError(hints)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".pdf-layout-") as tmp:
        path = Path(tmp) / "index.sqlite"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db:
            with db:
                stats = populate(store, db, hints)
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("SELECT count(*) FROM layout").fetchone()[0] != stats["pages"]
            ):
                raise ValueError("Invalid PDF layout database")
        # A same-filesystem hard link publishes a complete file without clobbering a concurrent build.
        os.link(path, output)
        originals.sync_dir(output.parent)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--hints", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(Store.from_env(), args.output, args.hints), separators=(",", ":")))


if __name__ == "__main__":
    main()
