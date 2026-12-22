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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from kb.db import Store, advance, audit, canonical, check, digest, now, transaction, uid
from kb.guide_review import NOTICES, allows_move
from kb.originals import (
    blob_path,
    metadata,
    publish,
    stage,
    valid_blob,
    validate_file,
)
from ops.center_source import COLLECTION, SOURCE, load_bundle, prepare, read_page


@dataclass(frozen=True)
class Publication:
    """Bind each reader to one collection. Never accept routing from a bundle."""

    collection: str
    source: str
    repo: str
    root: str
    name: str
    load: Callable
    read: Callable
    dependency: Callable | None = None
    attributes: Callable | None = None
    prepare_proofs: Callable | None = None


CENTER = Publication(COLLECTION, SOURCE, "nuxt-m5-docs", "static/", "center", load_bundle, read_page)


def _state(db, channel):
    info = db.execute(
        "SELECT channel,show_path FROM collections WHERE id=?", (channel.collection,)
    ).fetchone()
    check(not info or info["channel"] == "sync", 409, "Collection has a different owner")
    head = db.execute(
        """SELECT id, source, source_rev, coverage, count FROM snapshots
           WHERE collection=? ORDER BY rowid DESC LIMIT 1""",
        (channel.collection,),
    ).fetchone()
    check(not head or head["source"] == channel.source, 409, "Unexpected snapshot owner")
    current = {
        row["path"]: dict(row)
        for row in db.execute(
            """SELECT d.doc_id,d.path,d.doc_key,d.deleted_at,a.asset_id,a.revision,
                      a.metadata,a.sha256,a.size_bytes,a.availability
               FROM documents d JOIN assets a USING(doc_id)
               WHERE d.collection=? AND a.revision=d.current_revision ORDER BY d.path""",
            (channel.collection,),
        )
    }
    return dict(info) if info else None, dict(head) if head else None, current


def _metadata(page, target, channel):
    values = {
        "path": page.path,
        "source": channel.source,
        "source_rev": target,
        "kind": "document",
        "repo": channel.repo,
        "path_in_repo": channel.root + page.path,
        "title": page.title,
        "locale": page.locale,
        "family": page.family,
        "role": page.role,
        "aliases": page.aliases,
        "related_products": getattr(page, "related_products", []),
    }
    if page.original_sha256 is not None:
        values["original_sha256"] = page.original_sha256
    if channel.attributes:
        values.update(channel.attributes(page))
    if channel.collection == "product-languages":
        values.update(
            product=page.product,
            sku=page.sku,
            series=page.series,
            language_parent_sha256=page.zh_sha256,
        )
        if page.notices:
            values["language_notices"] = sorted(page.notices)
    return metadata(channel.collection, "check", values)


def _moves(incoming, missing):
    """Disallow heuristic renames. Ambiguous moves are explicit adds and withdrawals."""
    old = defaultdict(list)
    new = defaultdict(list)
    for path, row in missing.items():
        meta = json.loads(row["metadata"])
        old[(meta["locale"], row["sha256"], meta.get("original_sha256"))].append(path)
    for page in incoming:
        new[(page.locale, page.sha256, page.original_sha256)].append(page.path)
    return {
        paths[0]: old[key][0] for key, paths in new.items() if len(paths) == 1 and len(old[key]) == 1
    }


def _valid(store, row):
    return bool(row["sha256"]) and valid_blob(
        blob_path(store, row["sha256"]), row["sha256"], row["size_bytes"]
    )


def _plan(store, bundle, state, channel):
    _info, head, current = state
    blocked = []
    if head and head["source_rev"] not in (bundle.target, *bundle.parents):
        blocked.append({"reason": "unexpected_snapshot", "previous": head["source_rev"]})
    paths = {page.path for page in bundle.pages}
    missing = {}
    withheld = set()
    for path, row in current.items():
        if row["deleted_at"]:
            # Administrative holds reserve both the route and the same bytes
            # under a new name. Upstream removals have a private retired path.
            if not path.startswith(":withdrawn/"):
                withheld.add(row["sha256"])
            if path in paths:
                blocked.append({"reason": "withdrawn_by_admin", "path": path})
            continue
        if json.loads(row["metadata"]).get("source") != channel.source:
            blocked.append({"reason": "other_owner", "path": path})
        elif row["availability"] != "available" or not _valid(store, row):
            blocked.append({"reason": "original_needs_repair", "path": path})
        elif path not in paths:
            missing[path] = row
    moves = _moves([p for p in bundle.pages if p.path not in current], missing)
    reserved = {r["doc_key"]: r["doc_id"] for r in current.values()}
    writes = {}
    changes = []
    for page in bundle.pages:
        path = page.path
        old = missing.pop(moves[path]) if path in moves else current.get(path)
        if page.sha256 in withheld and (
            not old or (not old["deleted_at"] and old["sha256"] != page.sha256)
        ):
            blocked.append({"reason": "withdrawn_by_admin", "path": path})
        prev = old["revision"] if old else 0
        meta = _metadata(page, bundle.target, channel)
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
        review = None
        if action == "renamed" and channel.collection == COLLECTION:
            decisions = store.guide_review.decisions or {}
            origin = moves[path]
            if origin in decisions:
                prior = decisions[origin].get(page.sha256, "changed")
                destination = decisions.get(path, {}).get(page.sha256)
                review = {"previous": prior, "destination": destination}
                if not allows_move(prior, destination):
                    blocked.append({"reason": "review_moved_guide", "from": origin, "path": path})
        # The key is independent of the path, which can be reused after a move.
        key = old["doc_key"] if old else channel.name + "-" + digest(canonical([bundle.target, path]))
        # A source may return to the exact same snapshot after withdrawing
        # a file. Keep the old identity retired even on that second visit.
        if not old:
            while key in reserved:
                key = channel.name + "-" + digest(canonical([key, reserved[key]]))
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
                **({"move_review": review} if review else {}),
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
    reviews = []
    if channel.collection == COLLECTION and store.guide_review.decisions is not None:
        reviews = [
            {"path": p.path, "sha256": p.sha256, "reason": reason}
            for p in bundle.pages
            if (reason := store.guide_review.reason(p.path, p.sha256))
        ]
        if reviews:
            approval = digest(canonical([approval, reviews]))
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
    if reviews:
        report["held_for_review"] = [r for r in reviews if r["reason"] not in NOTICES]
        report["with_notices"] = [r for r in reviews if r["reason"] in NOTICES]
    return report, writes, missing


def _withdraw(db, row, channel):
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
        channel.name + ".withdraw",
        200,
        collection=channel.collection,
        doc_id=row["doc_id"],
        revision=row["revision"],
    )
    advance(db, collection=channel.collection)


def refresh(store, folder, *, expected=None, allow_withdrawals=False, channel=CENTER):
    """Preview without writing. Apply only the reviewed immutable bytes and exact diff."""
    bundle = channel.load(folder)
    seen = set()
    for page in bundle.pages:
        check(page.path not in seen, 400, "Duplicate route")
        seen.add(page.path)
        validate_file(page.path, channel.read(folder, page), store.max_bytes)
    with store.connect() as db:
        db.execute("BEGIN")
        state = _state(db, channel)
        report, writes, missing = _plan(store, bundle, state, channel)
        if channel.dependency:
            upstream = channel.dependency(store, db, bundle)
            report["dependency_sha256"] = upstream
            if report["preview_sha256"]:
                report["preview_sha256"] = digest(canonical([report["preview_sha256"], upstream]))
    if expected is None:
        return report
    check(expected == report["preview_sha256"], 409, "Preview blocked, changed, or stale")
    check(not missing or allow_withdrawals, 409, "Review withdrawals and opt in explicitly")
    blobs = {}
    for page in bundle.pages:
        if page.path in writes:
            blob = stage(store, page.path, channel.read(folder, page))
            check(blob.sha256 == page.sha256, 409, "Staged content changed")
            blobs[page.path] = blob
    proofs = channel.prepare_proofs(store, folder, bundle) if channel.prepare_proofs else None
    with store.connect() as db, transaction(db):
        if channel.dependency:
            check(
                channel.dependency(store, db, bundle) == upstream,
                409,
                "Source dependency changed during staging",
            )
        check(_state(db, channel) == state, 409, "Documentation changed during staging")
        check(
            all(_valid(store, r) for r in state[2].values() if not r["deleted_at"])
            and all(valid_blob(blob_path(store, b.sha256), b.sha256, b.size) for b in blobs.values()),
            409,
            "Originals changed during staging",
        )
        if not state[0]:
            db.execute(
                "INSERT INTO collections(id,channel,show_path) VALUES(?,'sync',1)",
                (channel.collection,),
            )
        if proofs:
            proofs(db)
        for path, (key, values, revision) in writes.items():
            publish(db, channel.collection, key, values, blobs[path], expected=revision)
        for row in missing.values():
            _withdraw(db, row, channel)
        changed = bool(report["changes"]) or report["previous"] != bundle.target
        if changed:
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    uid("s"),
                    channel.source,
                    channel.collection,
                    bundle.target,
                    "directory",
                    report["coverage_sha256"],
                    len(seen),
                    1,
                    now(),
                ),
            )
            if not report["changes"]:
                advance(db, collection=channel.collection)
    return {
        **report,
        "published": len(writes),
        "withdrawn": len(missing),
        "snapshot_changed": changed,
    }


def command(description, builder, publisher, *, pinned=False):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=description)
    actions = parser.add_subparsers(dest="command", required=True)
    build = actions.add_parser("prepare")
    build.add_argument("output", type=Path)
    build.add_argument("docs", type=Path)
    build.add_argument("target")
    build.add_argument("--from-commit", action="append", dest="parents", default=[])
    preview = actions.add_parser("preview")
    apply = actions.add_parser("apply")
    for action in (preview, apply):
        action.add_argument("bundle", type=Path)
        if pinned:
            action.add_argument("--bundle-sha256", required=True)
    apply.add_argument("--expect", required=True)
    apply.add_argument("--allow-withdrawals", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = builder(args.output, args.docs, args.target, args.parents)
        else:
            result = publisher(
                Store.from_env(),
                args.bundle,
                expected=getattr(args, "expect", None),
                allow_withdrawals=getattr(args, "allow_withdrawals", False),
                **({"bundle_sha256": args.bundle_sha256} if pinned else {}),
            )
        print(canonical(result))
        if result.get("blocked"):
            raise SystemExit(1)
    except HTTPException as exc:
        parser.error(exc.detail)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, sqlite3.DatabaseError) as exc:
        parser.error(f"Cannot refresh documentation ({type(exc).__name__})")


def main():
    command(__doc__, prepare, refresh)


if __name__ == "__main__":
    main()
