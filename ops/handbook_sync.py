"""Preview or atomically publish an operator-approved handbook update."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from dataclasses import replace
from functools import partial
from pathlib import Path

from fastapi import HTTPException

from kb import handbook, pdf_text
from kb.center import HANDBOOK
from kb.db import Store, canonical, check, digest
from kb.manual_review import load_decisions, resolve
from kb.originals import blob_path, publish, stage, valid_blob
from ops import center_sync
from ops.handbook_bundle import load_bundle, prepare, read_page, read_text


def inventory(store, db):
    """An external manual is reusable only under its own current serving decision."""
    decisions = store.pdf_review.decisions or {}
    rows = db.execute(
        """SELECT DISTINCT a.sha256 FROM assets a
        JOIN documents d USING(doc_id) JOIN collections c ON d.collection=c.id
        WHERE c.channel='sync' AND d.collection IN (SELECT value FROM json_each(?))
        AND d.deleted_at IS NULL AND d.current_revision=a.revision
        AND a.availability='available' AND lower(d.path) LIKE '%.pdf'
        AND json_extract(a.metadata,'$.role') IN (SELECT value FROM json_each(?))""",
        (canonical(sorted(handbook.PDF_COLLECTIONS)), canonical(handbook.MANUAL_ROLES)),
    )
    return {r[0] for r in rows if decisions.get(r[0]) in {"approved", "intranet_only"}}


def _verify_originals(store, db, manuals, approvals):
    decisions = store.pdf_review.decisions or {}
    existing = inventory(store, db)
    result = resolve([m.model_dump() for m in manuals], approvals, existing)
    # A byte-identical drawing, blocked PDF or other non-manual cannot
    # silently become a second downloadable manual in another collection.
    incoming = sorted({v["sha256"] for v in result.values() if v["action"] == "new"})
    if incoming:
        conflict = db.execute(
            """SELECT 1 FROM assets a JOIN documents d USING(doc_id)
            JOIN collections c ON d.collection=c.id
            WHERE c.channel='sync' AND d.collection<>? AND d.deleted_at IS NULL
            AND d.current_revision=a.revision AND a.sha256 IN (SELECT value FROM json_each(?))
            AND lower(d.path) LIKE '%.pdf' LIMIT 1""",
            (HANDBOOK, canonical(incoming)),
        ).fetchone()
        check(not conflict, 409, "Existing PDF requires a compatible manual review")
    origins = {}
    for key, row in result.items():
        check(row["action"] != "review", 409, "Manual requires a new review")
        sha = row["sha256"]
        if not sha:
            continue
        mode = decisions.get(sha)
        check(mode in {"approved", "intranet_only"}, 409, "Approve the exact PDF bytes first")
        if row["action"] == "new" or row["owner_key"]:
            origins[key] = [sha, mode, row["owner_key"]]
            continue
        candidates = [
            store.serving_asset(a)
            for a in handbook.target_rows(db, sha)
            if a["collection"] in handbook.PDF_COLLECTIONS
            and a.get("ext") == "pdf"
            and a.get("role") in handbook.MANUAL_ROLES
        ]
        live = [a for a in candidates if a["availability"] == "available"]
        check(
            live and valid_blob(blob_path(store, sha), sha, live[0]["size_bytes"]),
            409,
            "Referenced manual unavailable",
        )
        origins[key] = [sha, mode, sorted(a["asset_id"] for a in live)]
    return result, origins


def _companion(db, original):
    return db.execute(
        """SELECT a.*, d.deleted_at FROM assets a JOIN documents d USING(doc_id)
           WHERE d.collection=? AND d.doc_key=? AND a.revision=d.current_revision""",
        (pdf_text.COLLECTION, "pdf-" + original),
    ).fetchone()


def _dependency(store, db, bundle, *, decisions, pin):
    check(pin == bundle.approvals, 409, "Review receipt changed")
    plans, origins = _verify_originals(store, db, bundle.manuals, decisions)
    evidence = {}
    for page in bundle.pages:
        for binding in page.handbook.bindings:
            if not binding.key.startswith("manual-"):
                continue
            plan = plans[binding.key]
            check(
                binding.action == plan["action"]
                and (binding.sha256 or "") == plan["sha256"]
                and (binding.source_sha256 or "") == plan["source_sha256"],
                409,
                "Rebuild the handbook against the current reviewed originals",
            )
        if page.role != "manual":
            continue
        plan = plans[page.handbook.key]
        check(
            plan["action"] == "new" and plan["sha256"] == page.sha256, 409, "Duplicate handbook manual"
        )
        manual = next(m for m in bundle.manuals if m.key == page.handbook.key)
        check(
            page.size == manual.bytes and page.media.pages == manual.pages, 409, "PDF evidence changed"
        )
        if expected := page.media.text_sha256:
            row = _companion(db, page.sha256)
            if row is not None:
                check(
                    not row["deleted_at"]
                    and row["sha256"] == expected
                    and row["availability"] == "available"
                    and valid_blob(blob_path(store, expected), expected, row["size_bytes"]),
                    409,
                    "Missing or changed extraction proof",
                )
            evidence[page.sha256] = row["asset_id"] if row else None
    return digest(canonical([origins, evidence]))


def _proofs(store, folder, bundle):
    """Stage before taking the write lock. Recheck and publish inside the page transaction."""
    proofs = {}
    for page in bundle.pages:
        if page.media and page.media.text_sha256:
            raw = read_text(folder, page)
            name = page.sha256 + ".json.gz"
            blob = stage(store, name, raw)
            check(blob.sha256 == page.media.text_sha256, 409, "Staged PDF text changed")
            proofs[page.sha256] = blob

    def attach(db):
        if not proofs:
            return
        db.execute(
            "INSERT OR IGNORE INTO collections(id,channel,show_path) VALUES(?,'sync',0)",
            (pdf_text.COLLECTION,),
        )
        policy = db.execute(
            "SELECT channel,show_path FROM collections WHERE id=?", (pdf_text.COLLECTION,)
        ).fetchone()
        check(tuple(policy) == ("sync", 0), 409, "Expected private PDF evidence storage")
        for sha, blob in proofs.items():
            check(
                valid_blob(blob_path(store, blob.sha256), blob.sha256, blob.size),
                409,
                "Changed staged proof",
            )
            if _companion(db, sha):
                continue
            publish(
                db,
                pdf_text.COLLECTION,
                "pdf-" + sha,
                {"path": sha + ".json.gz", "role": "pdf-text", "source": pdf_text.COLLECTION},
                blob,
                create=True,
            )

    return attach


def _attributes(page):
    extra = {"kind": page.kind, "handbook": page.handbook.model_dump(exclude_none=True)}
    if page.media:
        extra["media"] = page.media.model_dump(exclude_none=True)
    return extra


CHANNEL = center_sync.Publication(
    HANDBOOK,
    HANDBOOK,
    HANDBOOK,
    "",
    "handbook",
    load_bundle,
    read_page,
    attributes=_attributes,
    prepare_proofs=_proofs,
)


def refresh(
    store, folder, *, approvals: Path, approval_sha256: str, expected=None, allow_withdrawals=False
):
    decisions = load_decisions(approvals.read_bytes(), approval_sha256)
    channel = replace(
        CHANNEL, dependency=partial(_dependency, decisions=decisions, pin=approval_sha256)
    )
    return center_sync.refresh(
        store, folder, expected=expected, allow_withdrawals=allow_withdrawals, channel=channel
    )


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("inventory", allow_abbrev=False)
    for name in ("prepare", "preview", "apply"):
        p = actions.add_parser(name, allow_abbrev=False)
        p.add_argument("--approvals", type=Path, required=True)
        p.add_argument("--approval-sha256", required=True)
        if name == "prepare":
            p.add_argument("source", type=Path)
            p.add_argument("output", type=Path)
            p.add_argument("--acquisition", required=True)
            p.add_argument("--images", type=Path, required=True)
            p.add_argument("--image-sha256", required=True)
            p.add_argument(
                "--notes", type=Path, help="Reviewed summaries of a signed-off source package"
            )
            p.add_argument("--notes-sha256")
            p.add_argument("--inventory", type=Path, required=True)
            p.add_argument("--previous")
        else:
            p.add_argument("folder", type=Path)
            if name == "apply":
                p.add_argument("--expect", required=True)
                p.add_argument("--allow-withdrawals", action="store_true")
    args = vars(parser.parse_args(argv))
    action = args.pop("command")
    try:
        if action == "inventory":
            store = Store.from_env()
            with store.connect() as db:
                result = sorted(inventory(store, db))
        elif action == "prepare":
            args["existing"] = set(json.loads(args.pop("inventory").read_bytes()))
            result = prepare(**args)
        else:
            result = refresh(Store.from_env(), expected=args.pop("expect", None), **args)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, KeyError, IndexError, TypeError, sqlite3.Error, HTTPException) as exc:
        # No source excerpts or internal path names in a shared command transcript.
        parser.exit(1, json.dumps({"error": type(exc).__name__, "stage": action}) + "\n")


if __name__ == "__main__":
    main()
