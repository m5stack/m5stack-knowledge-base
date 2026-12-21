"""Publish one complete, reviewed documentation-center tree from a pinned Git snapshot.

Prepare on the source host. Preview and apply on the knowledge server. Only
changed pages get a revision. Identical unique moves retain document identity.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import HTTPException

from kb.db import Store, advance, audit, canonical, check, digest, now, transaction, uid
from kb.originals import (
    blob_path,
    metadata,
    publish,
    stage,
    valid_blob,
    validate_file,
)
from ops.center_source import COLLECTION, SOURCE, load_bundle, prepare, read_page


def _state(db):
    info = db.execute("SELECT channel,show_path FROM collections WHERE id=?", (COLLECTION,)).fetchone()
    check(not info or info["channel"] == "sync", 409, "Collection has a different owner")
    head = db.execute(
        """SELECT id, source, source_rev, coverage, count FROM snapshots
           WHERE collection=? ORDER BY rowid DESC LIMIT 1""",
        (COLLECTION,),
    ).fetchone()
    check(not head or head["source"] == SOURCE, 409, "Unexpected snapshot owner")
    current = {
        row["path"]: dict(row)
        for row in db.execute(
            """SELECT d.doc_id,d.path,d.doc_key,d.deleted_at,a.asset_id,a.revision,
                      a.metadata,a.sha256,a.size_bytes,a.availability
               FROM documents d JOIN assets a USING(doc_id)
               WHERE d.collection=? AND a.revision=d.current_revision ORDER BY d.path""",
            (COLLECTION,),
        )
    }
    return dict(info) if info else None, dict(head) if head else None, current


def _metadata(page, target):
    values = {
        "path": page.path,
        "source": SOURCE,
        "source_rev": target,
        "kind": "document",
        "repo": "nuxt-m5-docs",
        "path_in_repo": "static/" + page.path,
        "title": page.title,
        "locale": page.locale,
        "family": page.family,
        "role": page.role,
        "aliases": page.aliases,
        "related_products": page.related_products,
    }
    if page.original_sha256 is not None:
        values["original_sha256"] = page.original_sha256
    return metadata(COLLECTION, "check", values)


def _moves(incoming, missing):
    """Disallow heuristic renames. Ambiguous moves are explicit adds and withdrawals."""
    old = defaultdict(list)
    new = defaultdict(list)
    for path, row in missing.items():
        old[(path.split("/", 1)[0], row["sha256"])].append(path)
    for page in incoming:
        new[(page.locale, page.sha256)].append(page.path)
    return {
        paths[0]: old[key][0] for key, paths in new.items() if len(paths) == 1 and len(old[key]) == 1
    }


def _valid(store, row):
    return bool(row["sha256"]) and valid_blob(
        blob_path(store, row["sha256"]), row["sha256"], row["size_bytes"]
    )


def _plan(store, bundle, state):
    _info, head, current = state
    blocked = []
    if head and head["source_rev"] not in (bundle.target, *bundle.parents):
        blocked.append({"reason": "unexpected_snapshot", "previous": head["source_rev"]})
    paths = {page.path for page in bundle.pages}
    missing = {}
    for path, row in current.items():
        if row["deleted_at"]:
            if path in paths:
                blocked.append({"reason": "withdrawn_by_admin", "path": path})
            continue
        if json.loads(row["metadata"]).get("source") != SOURCE:
            blocked.append({"reason": "other_owner", "path": path})
        elif row["availability"] != "available" or not _valid(store, row):
            blocked.append({"reason": "original_needs_repair", "path": path})
        elif path not in paths:
            missing[path] = row
    moves = _moves([p for p in bundle.pages if p.path not in current], missing)
    writes = {}
    changes = []
    for page in bundle.pages:
        path = page.path
        old = missing.pop(moves[path]) if path in moves else current.get(path)
        prev = old["revision"] if old else 0
        meta = _metadata(page, bundle.target)
        before = json.loads(old["metadata"]) if old else {}
        fields = sorted(
            k for k in before.keys() | meta.keys() if k != "source_rev" and before.get(k) != meta.get(k)
        )
        if not old:
            action = "added"
        elif path in moves:
            action = "renamed"
        elif page.sha256 != old["sha256"]:
            action = "content"
        elif fields:
            action = "metadata"
        else:
            continue
        # The key is independent of the path, which can be reused after a move.
        key = old["doc_key"] if old else "center-" + digest(canonical([bundle.target, path]))
        writes[path] = (key, meta, prev)
        changes.append(
            {
                "path": path,
                "action": action,
                "revision": prev,
                "next_revision": prev + 1,
                "before": old["sha256"] if old else None,
                "after": page.sha256,
                **({"from": moves[path]} if path in moves else {}),
                **({"fields": fields} if old and fields else {}),
            }
        )
    for path, row in missing.items():
        changes.append(
            {"path": path, "action": "withdrawn", "revision": row["revision"], "before": row["sha256"]}
        )
    # The same Git revision cannot silently change its page set or content.
    coverage = digest(canonical(sorted((p.path, p.sha256) for p in bundle.pages)))
    if head and head["source_rev"] == bundle.target and head["coverage"] != coverage:
        blocked.append({"reason": "snapshot_content_mismatch"})
    approval = digest(canonical([bundle.model_dump(mode="json"), state, changes]))
    report = {
        "target": bundle.target,
        "previous": head["source_rev"] if head else None,
        "selected": len(paths),
        "skipped": bundle.skipped,
        "unchanged": len(paths) - len(writes),
        "counts": dict(Counter(change["action"] for change in changes)),
        "locales": dict(Counter(p.locale for p in bundle.pages)),
        "roles": dict(Counter(p.role for p in bundle.pages)),
        "redacted": sum(p.original_sha256 is not None for p in bundle.pages),
        "coverage_sha256": coverage,
        "changes": changes,
        "blocked": blocked,
        "preview_sha256": approval if not blocked else None,
    }
    return report, writes, missing


def _withdraw(db, row):
    # Source withdrawals release the *route* for future editions but never
    # restore access to the retired doc_id or any of its earlier assets.
    # This namespace cannot be imported as a public documentation path.
    db.execute(
        "UPDATE documents SET deleted_at=?,path=? WHERE doc_id=? AND deleted_at IS NULL",
        (now(), ":withdrawn/" + row["doc_id"], row["doc_id"]),
    )
    db.execute(
        """UPDATE jobs SET status='superseded',updated_at=?,claim=NULL
           WHERE asset_id IN (SELECT asset_id FROM assets WHERE doc_id=?)
             AND status IN ('pending','processing')""",
        (now(), row["doc_id"]),
    )
    audit(
        db,
        "local",
        "center.withdraw",
        200,
        collection=COLLECTION,
        doc_id=row["doc_id"],
        revision=row["revision"],
    )
    advance(db)


def refresh(store, folder, *, expected=None, allow_withdrawals=False):
    """Preview without writing. Apply only the reviewed immutable bytes and exact diff."""
    bundle = load_bundle(folder)
    seen = set()
    for page in bundle.pages:
        check(page.path not in seen, 400, "Duplicate route")
        seen.add(page.path)
        validate_file(page.path, read_page(folder, page), store.max_bytes)
    with store.connect() as db:
        db.execute("BEGIN")
        state = _state(db)
        report, writes, missing = _plan(store, bundle, state)
    if expected is None:
        return report
    check(expected == report["preview_sha256"], 409, "Preview blocked, changed, or stale")
    check(not missing or allow_withdrawals, 409, "Review withdrawals and opt in explicitly")
    blobs = {}
    for page in bundle.pages:
        if page.path in writes:
            blob = stage(store, page.path, read_page(folder, page))
            check(blob.sha256 == page.sha256, 409, "Staged content changed")
            blobs[page.path] = blob
    with store.connect() as db, transaction(db):
        check(_state(db) == state, 409, "Documentation changed during staging")
        check(
            all(_valid(store, r) for r in state[2].values() if not r["deleted_at"])
            and all(valid_blob(blob_path(store, b.sha256), b.sha256, b.size) for b in blobs.values()),
            409,
            "Originals changed during staging",
        )
        if not state[0]:
            db.execute(
                "INSERT INTO collections(id,channel,show_path) VALUES(?,'sync',1)", (COLLECTION,)
            )
        for path, (key, values, revision) in writes.items():
            publish(db, COLLECTION, key, values, blobs[path], expected=revision)
        for row in missing.values():
            _withdraw(db, row)
        changed = bool(report["changes"]) or report["previous"] != bundle.target
        if changed:
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    uid("s"),
                    SOURCE,
                    COLLECTION,
                    bundle.target,
                    "directory",
                    report["coverage_sha256"],
                    len(seen),
                    1,
                    now(),
                ),
            )
            if not report["changes"]:
                advance(db)
    return {
        **report,
        "published": len(writes),
        "withdrawn": len(missing),
        "snapshot_changed": changed,
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    build = actions.add_parser("prepare")
    build.add_argument("output", type=Path)
    build.add_argument("docs", type=Path)
    build.add_argument("target")
    build.add_argument("--from-commit", action="append", dest="parents", default=[])
    actions.add_parser("preview").add_argument("bundle", type=Path)
    apply = actions.add_parser("apply")
    apply.add_argument("bundle", type=Path)
    apply.add_argument("--expect", required=True)
    apply.add_argument("--allow-withdrawals", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.output, args.docs, args.target, args.parents)
        else:
            result = refresh(
                Store.from_env(),
                args.bundle,
                expected=getattr(args, "expect", None),
                allow_withdrawals=getattr(args, "allow_withdrawals", False),
            )
        print(canonical(result))
        if result.get("blocked"):
            raise SystemExit(1)
    except HTTPException as exc:
        parser.error(exc.detail)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, sqlite3.DatabaseError) as exc:
        parser.error(f"Cannot refresh documentation ({type(exc).__name__})")


if __name__ == "__main__":
    main()
