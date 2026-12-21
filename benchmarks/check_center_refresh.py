"""Replay two prepared documentation-center bundles in a fresh, disposable library.

Pass PREVIOUS and NEXT as directories containing center.json and pages/. Prepare
NEXT with --from-commit pointing at the PREVIOUS source revision. This benchmark
has no service, model or existing-library mode. It verifies the approved bytes,
including screened copies, without fetching links. Exit 1 means a failed
invariant, 2 means invalid input or a storage failure.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from kb import center, files, titles, worker
from kb.access import Policy, bootstrap, identify, issue
from kb.client.fetch_original import Parser
from kb.db import Store, canonical, digest, generation, transaction
from kb.guide_review import NOTICES
from kb.importer import read_local
from kb.originals import lookup, verified_bytes
from kb.parsers import PARSER_VERSION
from ops.center_source import COLLECTION, SOURCE, load_bundle
from ops.center_sync import refresh


class Mismatch(Exception):
    """Only constant check names can reach the aggregate report."""


def require(ok, name):
    if not ok:
        raise Mismatch(name)


def _unique(pages, paths):
    by_digest = defaultdict(list)
    for path in paths:
        p = pages[path]
        by_digest[(p.locale, p.sha256)].append(path)
    return {k: v[0] for k, v in by_digest.items() if len(v) == 1}


def _expect(before, after):
    """Independent of the publisher's plan, compare the two input manifests."""
    added = after.keys() - before.keys()
    removed = before.keys() - after.keys()
    old, new = _unique(before, removed), _unique(after, added)
    moves = {new[k]: old[k] for k in old.keys() & new.keys()}
    actions = {p: "withdrawn" for p in removed - set(moves.values())}
    for path, page in after.items():
        if path in added:
            actions[path] = "renamed" if path in moves else "added"
        elif before[path].sha256 != page.sha256:
            actions[path] = "content"
        elif before[path] != page:
            actions[path] = "metadata"
    return actions, moves


def _stamp(store):
    with store.connect() as db:
        return generation(db), tuple(
            db.execute("""SELECT (SELECT count(*) FROM snapshots),
            (SELECT count(*) FROM documents),(SELECT count(*) FROM assets),
            (SELECT count(*) FROM jobs),(SELECT count(*) FROM audit)""").fetchone()
        )


def _publish(store, folder, previous, bundle, old, actions, moves):
    before = _stamp(store)
    preview = refresh(store, folder)
    approval = preview["preview_sha256"]
    require(approval and not preview["blocked"] and _stamp(store) == before, "preview")
    changes = preview["changes"]
    require(
        preview["previous"] == previous
        and preview["target"] == bundle.target
        and preview["selected"] == len(bundle.pages)
        and preview["counts"] == Counter(actions.values())
        and len(changes) == len(actions)
        and {c["path"]: c["action"] for c in changes} == actions
        and {c["path"]: c["from"] for c in changes if "from" in c} == moves,
        "planned_changes",
    )
    pages = {p.path: p for p in bundle.pages}
    for change in changes:
        path = change["path"]
        prior = old.get(moves.get(path, path))
        revision = prior["revision"] if prior else 0
        require(
            change["revision"] == revision
            and change["before"] == (prior["sha256"] if prior else None)
            and change.get("next_revision") == (revision + 1 if path in pages else None)
            and change.get("after") == (pages[path].sha256 if path in pages else None),
            "planned_revision",
        )
    withdrawn = preview["counts"].get("withdrawn", 0)
    if withdrawn:
        try:
            refresh(store, folder, expected=approval)
        except HTTPException as exc:
            require(exc.status_code == 409 and _stamp(store) == before, "withdrawal_atomicity")
        else:
            raise Mismatch("unapproved_withdrawal")
    result = refresh(store, folder, expected=approval, allow_withdrawals=bool(withdrawn))
    writes = len(actions) - withdrawn
    require(
        all(result[k] == v for k, v in preview.items())
        and _stamp(store)[0].index == before[0].index
        and result["published"] == writes
        and result["withdrawn"] == withdrawn
        and result["unchanged"] == len(bundle.pages) - writes
        and result["snapshot_changed"] == (previous != bundle.target),
        "apply",
    )
    return writes


def _parse(store, actions):
    expected = {p for p, kind in actions.items() if kind != "withdrawn"}
    with store.connect() as db:
        pending = list(
            db.execute("""SELECT d.path,a.revision,d.current_revision,a.parse_status
            FROM jobs j JOIN assets a USING(asset_id) JOIN documents d USING(doc_id)
            WHERE j.status='pending' """)
        )
        require(
            len(pending) == len(expected)
            and {r[0] for r in pending} == expected
            and all(r[1] == r[2] and r[3] == "pending" for r in pending),
            "queued_paths",
        )
        previous = generation(db)
    outcomes = worker.run(store, once=True)
    require(outcomes == ({"ready": len(expected)} if expected else {}), "worker")
    with store.connect() as db:
        require(
            # One additional transaction removes the whole batch of retired IDs.
            generation(db).index == previous.index + len(expected) + ("withdrawn" in actions.values())
            and not db.execute("SELECT 1 FROM jobs WHERE status!='ready'").fetchone(),
            "index_generation",
        )
    return len(expected)


def _reader(store):
    policy = Policy(
        name="offline replay",
        scopes=["files.read", "search"],
        files_collections=[COLLECTION],
        search_collections=[COLLECTION],
    )
    with store.connect() as db, transaction(db):
        token = issue(db, policy, actor="local")["token"]
        return identify(db, token=token)


def _stored(store, db, served):
    """In the disposable replay, verify access denial and the retained bytes independently."""
    status = store.guide_review.reason(served["path"], served["sha256"])
    if not status or status in NOTICES:
        require(served.get("guide_notice") == status and not served.get("guide_review"), "notice")
        return served
    require(
        served.get("guide_review") == status
        and served.get("parse_status") == "skipped"
        and served.get("availability") == "reference_only",
        "held_revision",
    )
    try:
        verified_bytes(store, db, served)
    except HTTPException as exc:
        require(exc.status_code == 410, "held_status")
    else:
        raise Mismatch("held_visible")
    raw = lookup(db, served["asset_id"])
    require(raw and store.serving_asset(raw) == served, "held_source")
    return raw


def _verify(store, reader, folder, bundle, old, actions, moves):
    coverage = digest(canonical(sorted((p.path, p.sha256) for p in bundle.pages)))
    statuses = Counter(store.guide_review.reason(p.path, p.sha256) for p in bundle.pages)
    notices = sum(statuses[k] for k in NOTICES)
    held = len(bundle.pages) - statuses[None] - notices
    total = 0
    with store.connect() as db, store.connect(index=True) as idx:
        overview = center.overview(store, db, reader)
        require(
            overview["source_rev"] == bundle.target
            and overview["coverage_sha256"] == coverage
            and overview["total"] == overview["indexed"] + held == len(bundle.pages)
            and overview["held_for_review"] == held
            and overview["with_notices"] == notices
            and overview["redacted"] == sum(bool(p.original_sha256) for p in bundle.pages)
            and overview["facets"]
            == {k: Counter(getattr(p, k) for p in bundle.pages) for k in ("locale", "family", "role")},
            "published_snapshot",
        )
        rows = files.by_collection(store, db, reader.allowed("files.read"))
        current = {r["path"]: r for r in rows}
        require(
            len(rows) == len(current) == len(bundle.pages)
            and {p.path for p in bundle.pages} == current.keys(),
            "current_routes",
        )
        # A moved or edited page keeps its prior text. A withdrawal retains
        # the immutable blob but removes all derived entries for that document.
        assets = {r["asset_id"] for r in rows}
        assets.update(r["asset_id"] for path, r in old.items() if actions.get(path) != "withdrawn")
        require(
            {r[0] for r in idx.execute("SELECT asset_id FROM extracted")} == assets
            and titles.valid(idx, assets, exact=True),
            "indexed_assets",
        )
        passages = idx.execute("SELECT sum(num_chunks) FROM extracted").fetchone()[0]
        require(
            passages
            == idx.execute("SELECT count(*) FROM chunks").fetchone()[0]
            == idx.execute("SELECT count(*) FROM center_fts").fetchone()[0]
            and not idx.execute("SELECT 1 FROM chunks_fts LIMIT 1").fetchone(),
            "search_index",
        )
        old_ids = {r["doc_id"] for r in old.values()}
        for p in bundle.pages:
            item = current[p.path]
            prior = old.get(moves.get(p.path, p.path))
            if prior is None:
                require(item["doc_id"] not in old_ids and item["revision"] == 1, "new_identity")
            elif p.path in actions:
                require(
                    item["doc_id"] == prior["doc_id"]
                    and item["doc_key"] == prior["doc_key"]
                    and item["asset_id"] != prior["asset_id"]
                    and item["revision"] == prior["revision"] + 1,
                    "revision",
                )
            else:
                require(item == prior, "unchanged_revision")
            stored = (
                lookup(db, item["asset_id"])
                if item.get("guide_review") or item.get("guide_notice")
                else item
            )
            require(
                item["source"] == SOURCE
                and item["source_rev"] == (bundle.target if p.path in actions else prior["source_rev"])
                and item["path_in_repo"] == "static/" + p.path
                and all(stored.get(k) == v for k, v in p.model_dump(exclude={"source_url"}).items()),
                "page_metadata",
            )
            content = read_local(folder, "pages/" + p.path, store.max_bytes)
            asset = files.authorize_asset(store, db, reader, item["asset_id"])
            require(
                verified_bytes(store, db, _stored(store, db, asset)) == content
                and hashlib.sha256(content).hexdigest() == p.sha256,
                "current_bytes",
            )
            total += len(content)
            row = idx.execute(
                "SELECT parser,text FROM extracted WHERE asset_id=?", (item["asset_id"],)
            ).fetchone()
            normalized = content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            require(row and row[0] == PARSER_VERSION and row[1] == normalized, "indexed_text")
        for path, prior in old.items():
            if actions.get(path) == "withdrawn":
                require(
                    hashlib.sha256(verified_bytes(store, db, prior)).hexdigest() == prior["sha256"],
                    "withdrawn_blob",
                )
                try:
                    files.authorize_asset(store, db, reader, prior["asset_id"])
                except HTTPException as exc:
                    require(exc.status_code == 404, "withdrawn_status")
                else:
                    raise Mismatch("withdrawn_visible")
            elif path not in current or prior["asset_id"] != current[path]["asset_id"]:
                pinned = files.authorize_asset(store, db, reader, prior["asset_id"])
                require(
                    all(
                        pinned[k] == prior[k]
                        for k in ("path", "source_rev", "doc_id", "revision", "sha256")
                    )
                    and hashlib.sha256(
                        verified_bytes(store, db, _stored(store, db, pinned))
                    ).hexdigest()
                    == prior["sha256"],
                    "historical_revision",
                )
    return current, {
        "source_rev": bundle.target,
        "coverage_sha256": coverage,
        "verified": len(current),
        "ready": overview["indexed"],
        "held_for_review": held,
        "with_notices": notices,
        "bytes": total,
        "screened": overview["redacted"],
    }


def replay(previous: Path, next_folder: Path):
    first, second = load_bundle(previous), load_bundle(next_folder)
    require(first.target != second.target and first.target in second.parents, "parent")
    before = {p.path: p for p in first.pages}
    after = {p.path: p for p in second.pages}
    actions, moves = _expect(before, after)
    with TemporaryDirectory(prefix="center-refresh-") as tmp:
        # Pass the store explicitly everywhere. Do not read or replace KB_HOME.
        store = Store(Path(tmp).resolve() / "library")
        bootstrap(store)
        initial = {path: "added" for path in before}
        _publish(store, previous, None, first, {}, initial, {})
        initial_ready = _parse(store, initial)
        reader = _reader(store)
        old, source = _verify(store, reader, previous, first, {}, initial, {})
        published = _publish(store, next_folder, first.target, second, old, actions, moves)
        indexed = _parse(store, actions)
        _, target = _verify(store, reader, next_folder, second, old, actions, moves)
        stamp = _stamp(store)
        require(
            stamp[1][:4]
            == (
                2,
                len(before) + sum(a == "added" for a in actions.values()),
                len(before) + published,
                len(before) + published,
            ),
            "history_counts",
        )
        repeated = _publish(store, next_folder, second.target, second, {}, {}, {})
        reindexed = _parse(store, {})
        require(_stamp(store) == stamp and repeated == reindexed == 0, "repeat")
    totals = Counter(actions.values())
    return {
        "status": "passed",
        "previous": source | {"indexed": initial_ready},
        "next": target | {"indexed": indexed, "published": published},
        "changes": {
            action: totals[action]
            for action in ("added", "content", "metadata", "renamed", "withdrawn")
        },
        "unchanged": len(after) - published,
        "verified_history": published - totals["added"],
        "withdrawal_refusal_checked": bool(totals["withdrawn"]),
        "repeat": {"published": repeated, "indexed": reindexed, "snapshot_changed": False},
    }


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("previous", type=Path)
    parser.add_argument("next", type=Path)
    args = parser.parse_args(argv)
    try:
        result = replay(args.previous, args.next)
    except Mismatch as exc:
        print(json.dumps({"status": "failed", "check": str(exc)}))
        return 1
    except (OSError, ValueError, LookupError, TypeError, RuntimeError, sqlite3.Error, HTTPException):
        print(json.dumps({"status": "failed", "check": "source_or_store"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
