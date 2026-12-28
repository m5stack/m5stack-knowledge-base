"""Preview or publish an offline verified attachment bundle under KB_HOME."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from kb import media_corrections, pdf_text
from kb.db import Store, canonical, check, digest, generation, now, transaction, uid
from kb.handbook import claimed_manuals
from kb.originals import ASSET, Blob, blob_path, publish, stage, valid_blob
from ops.media_bindings import COLLECTIONS, DRAWING_EDITIONS, MEDIA, plan
from ops.media_bundle import (
    IMAGES,
    PDFS,
    PRODUCTS,
    PROTOCOLS,
    SOURCE,
    Object,
    load,
    verify_retired_drawing,
)
from ops.media_policy import REJECTED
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
    # A withdrawn document still reserves both its identity and path.
    withdrawn = [
        tuple(row)
        for row in db.execute(
            """SELECT d.collection,d.doc_key,d.path,a.metadata,a.sha256 FROM documents d
               LEFT JOIN assets a ON d.collection='datasheets' AND a.doc_id=d.doc_id
               WHERE d.deleted_at IS NOT NULL
                 AND d.collection IN (SELECT value FROM json_each(?))
               ORDER BY d.collection,d.doc_key,a.revision""",
            (canonical(COLLECTIONS),),
        )
    ]
    stamp = digest(
        canonical(
            [
                generation(db).catalog,
                _heads(db),
                [dict(r) for r in current.values()],
                withdrawn,
                [known.get(k) for k in COLLECTIONS],
            ]
        )
    )
    return current, withdrawn, stamp


def _source_pages(meta):
    """A line can move, but losing a host page from a shared asset needs review."""
    sources = set()
    if meta.get("evidence_path"):
        sources.add((meta.get("evidence_collection", PRODUCTS), meta["evidence_path"]))
    for field in ("product_sources", "protocol_sources", "drawing_sources"):
        sources.update((PRODUCTS, item["evidence_path"]) for item in meta.get(field, []))
    return sources


def _manual_traces(meta, sha, *, retired=False):
    """A direct link and a shared link have different keys and archive paths.

    Require the same host page. Earlier pilot references may only provide
    a file name at that location. Such a match needs review, not publication.
    """
    media = meta.get("media") or {}
    link = media.get("link_sha256")
    for source in _source_pages(meta):
        if link:
            yield source, "link", link
        if sha:
            yield source, "bytes", sha
        if not retired or not link:
            name = media.get("filename") or meta["path"].rsplit("/", 1)[-1]
            yield source, "name", name.casefold()


def _protocol_parent(collection, before, values, records):
    """A direct reference may become a two-hop reference to the very same parent."""
    if (
        collection not in (IMAGES, PDFS)
        or before.get("evidence_collection") != PRODUCTS
        or values.get("evidence_collection") != PROTOCOLS
        or before.get("media", {}).get("context") != "protocol_section"
        or before["path"] != values["path"]
        or before["media"].get("link_sha256") != values.get("media", {}).get("link_sha256")
    ):
        return None
    link = (PROTOCOLS, "protocol-" + digest(values["evidence_path"]))
    page, sha = records.get(link, ({}, None))
    if (
        sha
        and sha == values["evidence_sha256"]
        and page.get("path") == values["evidence_path"]
        and page.get("evidence_collection") == PRODUCTS
        and page.get("sku") == values.get("sku") == before.get("sku")
        and page.get("product") == before.get("product")
        and page.get("evidence_path") == before.get("evidence_path")
    ):
        return page["evidence_path"]
    return None


def _changes(store, current, previous, withdrawn, records):
    writes = {}
    occupied = {(c, meta["path"]): k for (c, k), meta in previous.items()}
    retired_keys = {(c, key) for c, key, *_ in withdrawn}
    retired_paths = {(c, path) for c, _, path, *_ in withdrawn}
    # A manual withdrawal covers all its revisions, including any earlier
    # single-product source before the file became shared.
    retired_manuals = {
        trace
        for _, _, _, meta, sha in withdrawn
        if meta
        for trace in _manual_traces(json.loads(meta), sha, retired=True)
    }
    actions = Counter()
    changes = []
    blocked = []
    valid = {}
    for (collection, key), (values, h) in records.items():
        old = current.get((collection, key))
        path = values["path"]
        if (collection, key) in retired_keys or (collection, path) in retired_paths:
            blocked.append({"path": path, "reason": "withdrawn"})
            continue
        if (
            collection == "datasheets"
            and retired_manuals
            and not retired_manuals.isdisjoint(_manual_traces(values, h))
        ):
            blocked.append({"path": path, "reason": "review_withdrawn_source"})
            continue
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
            before = previous[collection, key]
            if (
                before.get("role") == "language-proof"
                and before.get("source_rev") == values.get("source_rev")
                and old["sha256"] != h
            ):
                blocked.append({"path": path, "reason": "review_changed_git_page"})
                continue
            if (
                before.get("role") == "language-proof" or before.get("media", {}).get("language_proof")
            ) and any(before.get(k) != values.get(k) for k in ("product", "sku")):
                blocked.append({"path": path, "reason": "review_changed_product"})
                continue
            owned = before["source"] in {SOURCE, pdf_text.COLLECTION}
            if not owned and not key.startswith("src-"):
                blocked.append({"path": path, "reason": "foreign_record"})
                continue
            if not h and old["sha256"]:
                blocked.append({"path": path, "reason": "review_withdrawal"})
                continue
            prior_sources = _source_pages(before)
            parent = None
            if before["source"] == SOURCE:
                removed = prior_sources - _source_pages(values)
                if removed and h and h == old["sha256"]:
                    parent = _protocol_parent(collection, before, values, records)
                    if parent:
                        removed.discard((PRODUCTS, parent))
                if removed:
                    blocked.extend(
                        {
                            "path": path,
                            "reason": "review_removed_source",
                            "source_collection": c,
                            "source_path": p,
                        }
                        for c, p in sorted(removed)
                    )
                    continue
                if (
                    old["sha256"] == h
                    and before.get("media", {}).get("text_sha256")
                    and not values.get("media", {}).get("text_sha256")
                ):
                    blocked.append({"path": path, "reason": "review_removed_text"})
                    continue
            action = (
                "withheld"
                if not h
                else (
                    "promoted" if not old["sha256"] else "metadata" if old["sha256"] == h else "content"
                )
            )
            # Keep pure snapshot advances in the counts, not in the operator's
            # list of changed file contents, citations and metadata.
            fields = sorted(k for k in before.keys() | values.keys() if before.get(k) != values.get(k))
            if action != "metadata" or fields != ["source_rev"]:
                added_sources = [
                    item
                    for item in values.get("product_sources", [])
                    if (PRODUCTS, item["evidence_path"]) not in prior_sources
                ]
                changes.append(
                    {
                        "collection": collection,
                        "path": path,
                        "action": action,
                        "previous_revision": old["revision"],
                        "previous_sha256": old["sha256"],
                        "sha256": h,
                        **({"protocol_parent": parent} if parent else {}),
                        "fields": fields,
                        **(
                            {"previous_path": before["path"], "new_product_sources": added_sources}
                            if added_sources
                            else {}
                        ),
                        **{k: values[k] for k in ("evidence_path", "evidence_line") if k in values},
                    }
                )
        else:
            action = "added"
        actions[action] += 1
        writes[(collection, key)] = (values, h, old["revision"] if old else 0)
    for k, obj in previous.items():
        if k not in records and obj["source"] == SOURCE:
            # A partial download or renamed link must never delete a known file.
            blocked.append({"path": obj["path"], "reason": "review_removed_link"})
    return writes, dict(actions), changes, blocked


def _retain_drawings(store, db, current, previous, records, rows, objects):
    """Carry an approved edition's own archived files, never a missing live link."""
    approved = {}
    for identity, (meta, _) in records.items():
        path = meta.get("evidence_path")
        edition = DRAWING_EDITIONS.get((path, meta.get("evidence_sha256")))
        if (
            edition
            and identity in previous
            and identity[0] in ("schematics", IMAGES)
            and meta.get("media", {}).get("role") == "schematic"
            and not meta["media"].get("legacy")
            and (meta.get("sku"), meta.get("hardware_version")) == edition
        ):
            approved[path] = meta["product"]
    if not approved:
        return
    urls = {
        path: {r["url"] for r in rows if r["path"] == path and r["part"] == "media"}
        for path in approved
    }

    def keep(identity, expected):
        old = current.get(identity)
        check(
            old
            and old["availability"] == "available"
            and expected
            and old["sha256"] == expected
            and expected not in REJECTED,
            409,
            "Check archived drawing or text",
        )
        if identity in records:
            check(records[identity][1] == expected, 409, "Conflicting archived text")
            return
        records[identity] = previous[identity], expected
        path = str(blob_path(store, expected).relative_to(store.root))
        objects.setdefault(expected, Object(store.root, path, expected, old["size_bytes"]))

    for identity, meta in previous.items():
        path = meta.get("evidence_path")
        info = meta.get("media", {})
        if (
            identity in records
            or identity[0] not in ("schematics", IMAGES)
            or not identity[1].startswith("link-")
            or not info.get("legacy")
            or info.get("role") != "schematic"
            or path not in approved
            or approved[path] != meta.get("product")
        ):
            continue
        verify_retired_drawing(store, db, meta, urls[path])
        h = current[identity]["sha256"]
        keep(identity, h)
        if text := info.get("text_sha256"):
            keep((pdf_text.COLLECTION, "pdf-" + h), text)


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


def _reuse(store, records, current, previous, target):
    """Seal identities of byte-identical, already checked links to unchanged pages."""
    retained = []
    for key, (meta, sha) in records.items():
        old = current.get(key)
        media = meta.get("media") or {}
        if (
            key[0] not in MEDIA
            or not media
            or media.get("legacy")
            or media.get("language_proof")
            or meta.get("source") != SOURCE
            or meta.get("source_rev") != target
            or not sha
            or not old
            or old["sha256"] != sha
            or old["availability"] != "available"
            or old["parse_status"] not in ("ready", "skipped")
            or (store.pdf_review.decisions or {}).get(sha) == "source_only"
            or media_corrections.model_conflict(dict(meta, collection=key[0], sha256=sha))
        ):
            continue
        before = previous[key]
        rev = before.get("source_rev")
        if not rev or rev == target or canonical({**before, "source_rev": target}) != canonical(meta):
            continue
        records[key] = before, sha
        retained.append([key[0], old["doc_id"], old["asset_id"], old["revision"], sha, rev])
    return {"count": len(retained), "sha256": digest(canonical([target, sorted(retained)]))}


def refresh(
    store,
    folder,
    *,
    expected=None,
    image_workers=1,
    supplement=None,
    supplement_sha256=None,
    reuse_unchanged=False,
):
    """The approval seals current pointers, source proofs and all new bytes."""
    check(
        (supplement is None) == (supplement_sha256 is None),
        400,
        "Supply both the language supplement and its reviewed SHA-256",
    )
    extra = (supplement, supplement_sha256) if supplement is not None else None
    with store.connect() as db:
        db.execute("BEGIN")
        current, withdrawn, stamp = _state(db)
        target, rows, objects, stats, rejected = load(
            store, db, folder, image_workers=image_workers, supplement=extra
        )
        previous = {key: json.loads(a["metadata"]) for key, a in current.items()}
        records = plan(
            store,
            db,
            folder,
            target,
            rows,
            objects,
            rejected,
            previous=previous,
            retired={(c, key) for c, key, *_ in withdrawn},
        )
        _retain_drawings(store, db, current, previous, records, rows, objects)
        retained = _reuse(store, records, current, previous, target) if reuse_unchanged else None
        writes, actions, changes, blocked = _changes(store, current, previous, withdrawn, records)
        claims = claimed_manuals(db)
        blocked.extend(
            {"path": meta["path"], "reason": claims[h]}
            for meta, h in records.values()
            if h in claims and meta["path"].lower().endswith(".pdf")
        )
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
    proof = digest(canonical([stamp, target, stats, coverage, actions, changes, retained]))
    report = {
        "target": target,
        "coverage": coverage,
        "summary": stats,
        "collections": dict(groups),
        "counts": actions,
        "changes": changes,
        "blocked": blocked,
        "preview_sha256": None if blocked else proof,
        **({"retained": retained} if retained is not None else {}),
    }
    if expected is None:
        return report
    check(not blocked and expected == proof, 409, "Review the current media preview")
    staged = _stage(store, objects, writes)
    # Hash after the entire staging pass. Verification in stage() alone cannot
    # catch the removal of an earlier blob as a later one is being written.
    for h, obj in objects.items():
        check(valid_blob(blob_path(store, h), h, obj.size), 409, "Media changed during staging")
    # A replacement must not strand the previous revision without its bytes.
    retained = {
        (old["sha256"], old["size_bytes"])
        for key in writes
        if (old := current.get(key)) and old["sha256"] and old["sha256"] not in objects
    }
    for h, size in retained:
        check(valid_blob(blob_path(store, h), h, size), 409, "Previous original changed during staging")
    with store.connect() as db, transaction(db):
        _, _, after = _state(db)
        check(after == stamp, 409, "Publication changed during staging")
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
    preview = mode.add_parser("preview")
    apply = mode.add_parser("apply")
    for command in (preview, apply):
        command.add_argument("bundle", type=Path)
        command.add_argument("--image-workers", type=int, choices=(1, 2), default=1)
        command.add_argument("--supplement", type=Path)
        command.add_argument("--supplement-sha256")
        command.add_argument(
            "--reuse-unchanged",
            action="store_true",
            help="Keep a verified attachment revision if only its snapshot commit changed.",
        )
    apply.add_argument("--expect", required=True)
    args = p.parse_args()
    result = refresh(
        Store.from_env(),
        args.bundle,
        expected=getattr(args, "expect", None),
        image_workers=args.image_workers,
        supplement=args.supplement,
        supplement_sha256=args.supplement_sha256,
        reuse_unchanged=args.reuse_unchanged,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(bool(result["blocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
