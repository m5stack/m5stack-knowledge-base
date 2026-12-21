"""Preview and publish a fixed Git revision of the public UIFlow2 guide and examples."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
from collections import Counter
from pathlib import Path

from fastapi import HTTPException

from kb.db import Store, advance, canonical, check, digest, now, transaction, uid
from kb.originals import blob_path, metadata, publish, stage, valid_blob, validate_file
from ops import uiflow_navigation as nav
from ops.center_sync import Publication, _valid, _withdraw
from ops.expand_uiflow import BASE, NOTICES, PAGES, REVISION
from ops.uiflow_source import (
    COLLECTION,
    REPO,
    SOURCE,
    load_bundle,
    prepare,
    read_blob,
    read_page,
    summary,
)

CHANNEL = Publication(COLLECTION, SOURCE, REPO, "", "uiflow", load_bundle, read_page)
_PILOT_IMU = "e95ffc6642b3c787f90a00e064659249394b99da3f47290292bf92a2c475aea0"
_LEGACY = {
    f"{BASE}/{name}.md": ("M5Stack UIFlow2 hardware API", REVISION, sha)
    for name, (_, sha) in PAGES.items()
}
_LEGACY.update(
    {
        f"{BASE}/usbhost.md": (
            "M5Stack UIFlow2 generated USB Host reference",
            PAGES["usbhost"][1],
            PAGES["usbhost"][1],
        ),
        f"{BASE}/imu.md": ("M5Stack " + COLLECTION, _PILOT_IMU, _PILOT_IMU),
    }
)


def _notice_path(commit, name):
    return f"UIFlow2/{commit}/{name}"


def _state(db):
    info = dict(
        db.execute("SELECT id,channel FROM collections WHERE id IN (?, 'licenses')", (COLLECTION,))
    )
    check(all(channel == "sync" for channel in info.values()), 409, "Unexpected collection owner")
    head = db.execute(
        """SELECT id,source,source_rev,coverage,count FROM snapshots
                         WHERE collection=? ORDER BY rowid DESC LIMIT 1""",
        (COLLECTION,),
    ).fetchone()
    pages, notices = {}, {}
    for row in db.execute(
        """SELECT d.collection,d.doc_id,d.path,d.doc_key,d.deleted_at,a.asset_id,a.revision,
                  a.metadata,a.sha256,a.size_bytes,a.availability
           FROM documents d JOIN assets a USING(doc_id)
           WHERE a.revision=d.current_revision
             AND (d.collection=? OR (d.collection='licenses' AND d.path GLOB 'UIFlow2/*'))
           ORDER BY d.path""",
        (COLLECTION,),
    ):
        (pages if row["collection"] == COLLECTION else notices)[row["path"]] = dict(row)
    links = dict(db.execute("SELECT k,v FROM settings WHERE k GLOB ?", (nav.PREFIX + "*",)))
    return info, dict(head) if head else None, pages, notices, links


def _meta(page, commit):
    values = {
        "path": page.path,
        "source": page.source,
        "source_rev": commit,
        "kind": "source_code" if page.path.endswith((".py", ".m5f2")) else "document",
        "repo": REPO,
        "commit": commit,
        "path_in_repo": page.input_path,
        "title": "UIFlow2 · " + page.family + " · " + page.title,
        "product": "UIFlow2",
        "subject": page.subject,
        "locale": page.locale,
        "family": page.family,
        "role": page.role,
        "license_ref": {"path": _notice_path(commit, "LICENSE"), "sha256": NOTICES["LICENSE"][1]},
    }
    return metadata(COLLECTION, "check", values)


def _notices(commit):
    for name, (source, sha) in NOTICES.items():
        path = _notice_path(commit, name)
        values = metadata(
            "licenses",
            "check",
            {
                "path": path,
                "role": "license",
                "subject": "UIFlow2",
                "locale": "en",
                "source": SOURCE,
                "source_rev": commit,
                "repo": REPO,
                "commit": commit,
                "path_in_repo": source,
            },
        )
        yield path, sha, values


def _valid_notice(store, row, sha, values):
    return (
        row
        and not row["deleted_at"]
        and row["availability"] == "available"
        and row["sha256"] == sha
        and json.loads(row["metadata"]) == values
        and _valid(store, row)
    )


def _plan(store, bundle, state):
    _, head, current, notices, links = state
    blocked, changes = [], []
    writes, missing, new_notices = {}, {}, {}
    coverage = digest(canonical([page.model_dump(mode="json") for page in bundle.pages]))
    previous = None
    if head:
        if head["source"] == SOURCE:
            previous = head["source_rev"]
            if previous == bundle.target and head["coverage"] != coverage:
                blocked.append({"reason": "snapshot_content_mismatch"})
        elif (head["source"], head["source_rev"]) in {(name, rev) for name, rev, _ in _LEGACY.values()}:
            previous = REVISION
        else:
            blocked.append({"reason": "unexpected_snapshot_owner"})
    if previous and previous not in (bundle.target, *bundle.parents):
        blocked.append({"reason": "unexpected_snapshot", "previous": previous})

    paths = {page.path for page in bundle.pages}
    withheld, required_notices = set(), set()
    for path, row in current.items():
        if row["deleted_at"]:
            if not path.startswith(":withdrawn/"):
                withheld.add(row["sha256"])
            if path in paths:
                blocked.append({"reason": "withdrawn_by_admin", "path": path})
            continue
        meta = json.loads(row["metadata"])
        legacy = _LEGACY.get(path) == (meta.get("source"), meta.get("source_rev"), row["sha256"])
        if legacy:
            if head and head["source"] == SOURCE:
                blocked.append({"reason": "unexpected_pilot", "path": path})
        elif (
            meta.get("repo") == REPO
            and meta.get("source", "").startswith(SOURCE + " / ")
            and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", meta.get("source_rev", ""))
        ):
            required_notices.add(meta["source_rev"])
        else:
            blocked.append({"reason": "other_owner", "path": path})
        if row["availability"] != "available" or not _valid(store, row):
            blocked.append({"reason": "original_needs_repair", "path": path})
        if path not in paths:
            missing[path] = row

    for commit in sorted(required_notices):
        for path, sha, values in _notices(commit):
            if not _valid_notice(store, notices.get(path), sha, values):
                blocked.append({"reason": "notice_needs_repair", "path": path})
    for page in bundle.pages:
        path = page.path
        old = current.get(path)
        if page.sha256 in withheld and (not old or old["sha256"] != page.sha256):
            blocked.append({"reason": "withdrawn_by_admin", "path": path})
        before = json.loads(old["metadata"]) if old else {}
        # Keep the previous immutable publication and its *own* original
        # commit/notice when only unrelated upstream files changed.
        if (
            old
            and old["sha256"] == page.sha256
            and before.get("source_rev") in required_notices
            and before == _meta(page, before["source_rev"])
        ):
            continue
        prev = old["revision"] if old else 0
        key = old["doc_key"] if old else "uiflow-" + digest(canonical([bundle.target, path]))
        values = _meta(page, bundle.target)
        writes[path] = (key, values, prev, page.sha256)
        action = "added" if not old else ("content" if old["sha256"] != page.sha256 else "metadata")
        changes.append(
            {
                "path": path,
                "action": action,
                "revision": prev,
                "next_revision": prev + 1,
                "before": old["sha256"] if old else None,
                "after": page.sha256,
                "input_path": page.input_path,
                "redacted": page.redacted,
            }
        )
    for path, row in missing.items():
        changes.append(
            {"path": path, "action": "withdrawn", "before": row["sha256"], "revision": row["revision"]}
        )
    if writes:
        for path, sha, values in _notices(bundle.target):
            row = notices.get(path)
            if not row:
                new_notices[path] = ("uiflow-notice-" + digest(path), values, 0, sha)
            elif not _valid_notice(store, row, sha, values):
                blocked.append({"reason": "notice_conflict", "path": path})

    # The same reviewed commit can gain or drop navigation without revising its files.
    map_changed = bool(links or bundle.topic_examples) and (
        bool(changes or blocked)
        or not head
        or previous != bundle.target
        or not bundle.topic_examples
        or nav.bindings(bundle, current, head["id"]) != links
    )
    totals = summary(bundle)
    approval = digest(
        canonical([totals["bundle_sha256"], state if links else state[:4], changes, new_notices])
    )
    report = {
        **totals,
        "previous": previous,
        "coverage_sha256": coverage,
        "blocked": blocked,
        "new_notices": sorted(new_notices),
        "topic_examples_changed": map_changed,
        "unchanged": len(paths) - len(writes),
        "counts": dict(Counter(c["action"] for c in changes)),
        "changes": changes,
        "preview_sha256": approval if not blocked else None,
    }
    return report, writes, missing, new_notices


def refresh(store, folder, *, expected=None, allow_withdrawals=False):
    bundle = load_bundle(folder)
    for name, sha in bundle.notices.items():
        validate_file(name, read_blob(folder, sha), store.max_bytes)
    for page in bundle.pages:
        validate_file(page.path, read_page(folder, page), store.max_bytes)
    with store.connect() as db:
        db.execute("BEGIN")
        state = _state(db)
        report, writes, missing, new_notices = _plan(store, bundle, state)
    if expected is None:
        return report
    check(expected == report["preview_sha256"], 409, "Preview blocked, changed, or stale")
    check(not missing or allow_withdrawals, 409, "Review withdrawals and opt in explicitly")

    blobs = {}
    for path, (_, _, _, sha) in [*new_notices.items(), *writes.items()]:
        if sha not in blobs:
            blob = stage(store, path, read_blob(folder, sha))
            check(blob.sha256 == sha, 409, "Staged source mismatch")
            blobs[sha] = blob
    with store.connect() as db, transaction(db):
        check(_state(db) == state, 409, "UIFlow2 data changed during staging")
        check(
            all(_valid(store, row) for row in state[2].values() if not row["deleted_at"])
            and all(
                _valid(store, row)
                for row in state[3].values()
                if not row["deleted_at"] and json.loads(row["metadata"]).get("source") == SOURCE
            )
            and all(
                valid_blob(blob_path(store, blob.sha256), blob.sha256, blob.size)
                for blob in blobs.values()
            ),
            409,
            "Originals changed during staging",
        )
        for collection, entries in (("licenses", new_notices), (COLLECTION, writes)):
            if collection not in state[0]:
                db.execute(
                    "INSERT INTO collections(id,channel,show_path) VALUES(?,'sync',?)",
                    (collection, int(collection == COLLECTION)),
                )
            for key, values, prev, sha in entries.values():
                publish(db, collection, key, values, blobs[sha], expected=prev)
        for row in missing.values():
            _withdraw(db, row, CHANNEL)
        changed = (
            bool(report["changes"])
            or report["previous"] != bundle.target
            or report["topic_examples_changed"]
        )
        if changed:
            snapshot = uid("s")
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    snapshot,
                    SOURCE,
                    COLLECTION,
                    bundle.target,
                    "directory",
                    report["coverage_sha256"],
                    len(bundle.pages),
                    1,
                    now(),
                ),
            )
            if report["topic_examples_changed"]:
                db.execute("DELETE FROM settings WHERE k GLOB ?", (nav.PREFIX + "*",))
                if bundle.topic_examples:
                    links = nav.bindings(bundle, _state(db)[2], snapshot)
                    db.executemany("INSERT INTO settings(k,v) VALUES(?,?)", links.items())
            if not report["changes"]:
                advance(db, collection=COLLECTION)
    return {**report, "published": len(writes), "withdrawn": len(missing), "snapshot_changed": changed}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    build = actions.add_parser("prepare")
    build.add_argument("output", type=Path)
    build.add_argument("repo", type=Path)
    build.add_argument("target")
    build.add_argument("--from-commit", action="append", dest="parents", default=[])
    build.add_argument("--topic-examples", action="store_true", help="Pin RST-to-example navigation")
    actions.add_parser("preview").add_argument("bundle", type=Path)
    apply = actions.add_parser("apply")
    apply.add_argument("bundle", type=Path)
    apply.add_argument("--expect", required=True)
    apply.add_argument("--allow-withdrawals", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(
                args.output, args.repo, args.target, args.parents, topic_examples=args.topic_examples
            )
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
        parser.error(f"Cannot refresh UIFlow2 ({type(exc).__name__})")


if __name__ == "__main__":
    main()
