"""Refresh the private, immutable PDF layout database after the daily queue."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from kb import originals, pdf_hints, review_policy
from kb.db import Store, canonical, digest
from ops import pdf_layout


def _hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _inputs(store, cache):
    records, groups = pdf_layout.inventory(store)
    if not groups:
        raise ValueError("Empty PDF inventory")
    decisions = store.pdf_review.decisions or {}
    hints = {}
    pages = {}
    for pair, media in groups.items():
        n = media["pages"]
        if type(n) is not int or n < 1:
            raise ValueError("Invalid PDF page count")
        pages[pair] = n
        sha, _ = pair
        if decisions.get(sha) == "approved" and sha not in hints:
            path = cache / (sha + ".json")
            if stamp := _stamp(path):
                if stamp[2] > pdf_hints.MAX_JSON:
                    raise ValueError("Oversize hint cache")
                hints[sha] = _hash(path)
    # Ignore scheduler metadata, unfinished uploads and unrelated cache files.
    fingerprint = digest(
        canonical(
            [1, pdf_layout.MODEL, review_policy._loaded(store), records, sorted(groups.items()), hints]
        )
    )
    counts = {
        "records": records,
        "files": len(groups),
        "pages": sum(pages.values()),
        "mineru_files": sum(sha in hints for sha, _ in groups),
        "rejected_hint_files": 0,
    }
    return fingerprint, pages, counts


def _verify(path, pages):
    _stamp(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Layout integrity failure")
        rows = db.execute(
            "SELECT sha, extraction, min(page), max(page), count(*) FROM layout GROUP BY sha, extraction"
        )
        if {(h, t): (lo, hi, n) for h, t, lo, hi, n in rows} != {
            k: (1, n, n) for k, n in pages.items()
        }:
            raise ValueError("Incomplete PDF layout")


def _unchanged(state, active, fingerprint):
    if not state.is_file() or state.is_symlink() or state.stat().st_size > 1024:
        return False
    try:
        saved = json.loads(state.read_bytes(), object_pairs_hook=pdf_hints._object)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(saved, dict)
        and saved.get("inputs") == fingerprint
        and saved.get("sha256") == _hash(active)
    )


def _sync(path):
    with path.open("rb") as f:
        os.fsync(f.fileno())


def _refresh(cache, active):
    state = Path(str(active) + ".refresh.json")
    before = _stamp(active)
    store = Store.from_env()
    inputs, pages, counts = _inputs(store, cache)
    if before and _unchanged(state, active, inputs):
        return {"state": "unchanged", **counts}
    with tempfile.TemporaryDirectory(dir=active.parent, prefix=".refresh-") as tmp:
        stage = Path(tmp) / "layout.sqlite"
        stats = pdf_layout.build(store, stage, cache)
        if any(stats[k] != v for k, v in counts.items()):
            raise ValueError("Rejected hints or incomplete layout")
        _verify(stage, pages)
        _sync(stage)
        manifest = Path(tmp) / "state.json"
        manifest.write_text(canonical({"inputs": inputs, "sha256": _hash(stage)}))
        _sync(manifest)
        if before:
            # Keep the active inode in place for readers until the final replace.
            previous = Path(tmp) / "previous.sqlite"
            shutil.copyfile(active, previous)
            _sync(previous)
        # Reload the review files as well as the database just before publishing.
        if _inputs(Store.from_env(), cache)[0] != inputs or _stamp(active) != before:
            raise ValueError("Inputs or active layout changed")
        if before:
            os.replace(previous, str(active) + ".previous")
            originals.sync_dir(active.parent)
        os.replace(stage, active)
        originals.sync_dir(active.parent)
        # A crash before this replace forces a fresh build on the next run.
        os.replace(manifest, state)
        originals.sync_dir(active.parent)
    return {"state": "published", **counts, "mineru_added_pages": stats["mineru_added_pages"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("active", type=Path)
    args = parser.parse_args(argv)
    mask = os.umask(0o077)
    try:
        with (args.cache / "daily.lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(json.dumps({"state": "busy"}))
                return
            print(json.dumps(_refresh(args.cache, args.active.absolute()), sort_keys=True))
    except (
        OSError,
        sqlite3.Error,
        HTTPException,
        ValueError,
        RuntimeError,
        TypeError,
        LookupError,
        AttributeError,
        OverflowError,
    ) as e:
        # Avoid leaking provider text, local paths, document names or hashes to the unit log.
        print(json.dumps({"state": "error", "error": type(e).__name__}))
        raise SystemExit(1) from None
    finally:
        os.umask(mask)


if __name__ == "__main__":
    # The four-level outline is intentional. Some manuals contain thousands
    # of deeper descendants and would flood the service journal with warnings.
    logging.getLogger("pypdfium2._helpers.document").setLevel(logging.ERROR)
    main()
