"""Preview or publish an offline verified attachment bundle under KB_HOME."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from kb import pdf_text
from kb.db import Store, canonical, check, digest, generation, now, transaction, uid
from kb.originals import ASSET, Blob, blob_path, publish, stage, valid_blob
from ops.media_bindings import COLLECTIONS, plan
from ops.media_bundle import SOURCE, load
from ops.product_sync import _heads


def _state(db):
    known = {r[0]: r[1] for r in db.execute("SELECT id,channel FROM collections")}
    check(all(known.get(k, "sync") == "sync" for k in COLLECTIONS), 409, "Unexpected collection owner")
    state = db.execute(
        ASSET
        + """ AND d.collection IN (SELECT value FROM json_each(?))
                                 AND a.revision=d.current_revision ORDER BY d.collection,d.doc_key""",
        (canonical(COLLECTIONS),),
    )
    current = {(r["collection"], r["doc_key"]): r for r in state}
    stamp = digest(
        canonical(
            [
                generation(db).catalog,
                _heads(db),
                [dict(r) for r in current.values()],
                [known.get(k) for k in COLLECTIONS],
            ]
        )
    )
    return current, stamp


def _changes(store, current, records):
    writes = {}
    occupied = {(c, json.loads(a["metadata"])["path"]): k for (c, k), a in current.items()}
    actions = Counter()
    blocked = []
    valid = {}
    for (collection, key), (values, h) in records.items():
        old = current.get((collection, key))
        path = values["path"]
        if occupied.get((collection, path), key) != key:
            blocked.append({"path": path, "reason": "occupied_path"})
            continue
        if old:
            if old["sha256"]:
                sha, size = old["sha256"], old["size_bytes"]
                if (sha, size) not in valid:
                    valid[sha, size] = valid_blob(blob_path(store, sha), sha, size)
                if not valid[sha, size]:
                    blocked.append({"path": path, "reason": "repair_original"})
                    continue
            if (
                old["sha256"] == h
                and old["metadata"] == canonical(values)
                and old["availability"] == ("available" if h else "reference_only")
            ):
                actions["unchanged"] += 1
                continue
            if old["availability"] == "unavailable":
                blocked.append({"path": path, "reason": "repair_original"})
                continue
            owned = json.loads(old["metadata"])["source"] in {SOURCE, pdf_text.COLLECTION}
            if not owned and not key.startswith("src-"):
                blocked.append({"path": path, "reason": "foreign_record"})
                continue
            if not h and old["sha256"]:
                blocked.append({"path": path, "reason": "review_withdrawal"})
                continue
            action = (
                "withheld"
                if not h
                else (
                    "promoted" if not old["sha256"] else "metadata" if old["sha256"] == h else "content"
                )
            )
        else:
            action = "added"
        actions[action] += 1
        writes[(collection, key)] = (values, h, old["revision"] if old else 0)
    for k, old in current.items():
        obj = json.loads(old["metadata"])
        if k not in records and obj["source"] == SOURCE:
            # A partial download or renamed link must never delete a known file.
            blocked.append({"path": obj["path"], "reason": "review_removed_link"})
    return writes, dict(actions), blocked


def _stage(store, objects, writes):
    staged = {}
    for values, h, _ in writes.values():
        if not h or h in staged:
            continue
        obj = objects[h]
        if valid_blob(blob_path(store, h), h, obj.size):
            staged[h] = Blob(h, obj.size)
        else:
            staged[h] = stage(
                store,
                values["path"],
                obj.read(),
                product_pdf=bool(values.get("media")),
                large_gif=obj.large_gif,
            )
    return staged


def refresh(store, folder, *, expected=None):
    """The approval seals current pointers, source proofs and all new bytes."""
    with store.connect() as db:
        db.execute("BEGIN")
        current, stamp = _state(db)
        target, rows, objects, stats, rejected = load(store, db, folder)
        records = plan(store, db, folder, target, rows, objects, rejected)
        writes, actions, blocked = _changes(store, current, records)
    coverage = {
        k: digest(
            canonical(
                sorted(
                    (key, digest(canonical(meta)), h)
                    for (c, key), (meta, h) in records.items()
                    if c == k
                )
            )
        )
        for k in COLLECTIONS
    }
    groups = Counter(c for c, _ in records)
    proof = digest(canonical([stamp, target, stats, coverage, actions]))
    report = {
        "target": target,
        "coverage": coverage,
        "summary": stats,
        "collections": dict(groups),
        "counts": actions,
        "blocked": blocked,
        "preview_sha256": None if blocked else proof,
    }
    if expected is None:
        return report
    check(not blocked and expected == proof, 409, "Review the current media preview")
    staged = _stage(store, objects, writes)
    # Hash after the entire staging pass. Verification in stage() alone cannot
    # catch the removal of an earlier blob as a later one is being written.
    for h, obj in objects.items():
        check(valid_blob(blob_path(store, h), h, obj.size), 409, "Media changed during staging")
    with store.connect() as db, transaction(db):
        check(_state(db)[1] == stamp, 409, "Publication changed during staging")
        for c in COLLECTIONS:
            if groups.get(c):
                db.execute(
                    "INSERT OR IGNORE INTO collections VALUES(?, 'sync', ?)",
                    (c, int(c != pdf_text.COLLECTION)),
                )
        # Source pages and private extraction records precede dependent assets.
        for (collection, key), (values, h, revision) in writes.items():
            publish(db, collection, key, values, staged[h] if h else None, expected=revision)
        for c, n in groups.items():
            old = db.execute(
                "SELECT source_rev,coverage FROM snapshots WHERE source=? AND collection=? ORDER BY rowid DESC LIMIT 1",
                (SOURCE, c),
            ).fetchone()
            if old and tuple(old) == (target, coverage[c]):
                continue
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (uid("s"), SOURCE, c, target, "offline-media", coverage[c], n, 1, now()),
            )
    return {**report, "published": len(writes)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_subparsers(dest="action", required=True)
    mode.add_parser("preview").add_argument("bundle", type=Path)
    apply = mode.add_parser("apply")
    apply.add_argument("bundle", type=Path)
    apply.add_argument("--expect", required=True)
    args = p.parse_args()
    result = refresh(Store.from_env(), args.bundle, expected=getattr(args, "expect", None))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(bool(result["blocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
