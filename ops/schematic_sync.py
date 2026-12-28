"""Prepare and publish revision-bound schematic descriptions without importing external originals."""

from __future__ import annotations

import argparse
import hashlib
import os
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import HTTPException

from kb import review_policy
from kb.db import Store, canonical, check, digest, now, transaction, uid
from kb.originals import ASSET, as_asset, blob_path, metadata, publish, stage, valid_blob
from ops.product_media import address
from ops.product_sync import SOURCES
from ops.schematic_source import (
    COLLECTION,
    FORMAT,
    PREFIX,
    SOURCE,
    drawing_role,
    drawings,
    load_bundle,
    prepare,
    render_page,
    scoped_skus,
)

PROCESSOR = "schematic-render-v1"
PILOT_SHA = "75ba954c0a80eb799a96ad3c1e2324920f4c387e3e6a22c770d28979c2b914f8"


def _inventory(store, db):
    products, protocols, existing = {}, {}, {}
    media = defaultdict(list)
    rows = db.execute(
        ASSET
        + """
        AND a.revision=d.current_revision
        AND d.collection IN ('products-docs','schematics','product-images','product-protocols','schematic-desc')
        AND (d.collection<>'product-images' OR json_extract(a.metadata,'$.media.role')='schematic')
        AND d.collection IN (SELECT id FROM collections WHERE channel='sync')
        ORDER BY d.path"""
    )
    for row in rows:
        a = store.serving_asset(as_asset(row))
        if a["collection"] == COLLECTION:
            check(a["path"] not in existing, 409, "Duplicate schematic description path")
            existing[a["path"]] = a
            continue
        if a["availability"] != "available" or not a.get("sha256"):
            continue
        if a.get("distribution_notice") and not (
            a["collection"] == "schematics" and a["distribution_notice"] == "intranet_only"
        ):
            continue
        if a["collection"] == "products-docs":
            if a.get("source") in SOURCES and a.get("locale") == "zh_CN" and a.get("role") == "guide":
                products[a["path"]] = a
            continue
        if a.get("source") != "product-media":
            continue
        if a["collection"] == "product-protocols":
            protocols[a["path"]] = a
            continue
        m = a.get("media") or {}
        if m.get("role") == "schematic" and not m.get("legacy"):
            media[a["sha256"]].append(a)
    return products, media, protocols, existing


def _read(store, item):
    path = blob_path(store, item["sha256"])
    check(
        valid_blob(path, item["sha256"], item["size_bytes"]), 409, "Verify missing or changed originals"
    )
    return path.read_text(encoding="utf-8-sig")


def _bind(store, db, p, asset, item, skus):
    link = address(item["source_url"], p["path"])
    if not link or not link["url"] or asset["media"]["link_sha256"] != digest(link["url"]):
        return
    if drawing_role(item) == "pdf":
        if asset["collection"] != "schematics" or item["pages"] != list(
            range(1, 1 + asset["media"]["pages"])
        ):
            return
    elif asset["collection"] != "product-images":
        return
    # A reused drawing must be the same original on a reviewed revision of
    # this same product page. Mere equality of the display name is insufficient.
    for ref in asset.get("drawing_sources") or [asset]:
        if (
            ref.get("product") != p["product"]
            or ref.get("sku") not in {p["sku"], *skus}
            or ref.get("evidence_path") != p["path"]
            or asset.get("evidence_collection") != "products-docs"
        ):
            continue
        if ref.get("evidence_sha256") == p["sha256"]:
            return "current"
        row = db.execute(
            """SELECT a.* FROM assets a WHERE doc_id=? AND sha256=?
                          AND availability='available' AND json_extract(metadata,'$.source_rev')=?""",
            (p["doc_id"], ref.get("evidence_sha256"), ref.get("evidence_source_rev")),
        ).fetchone()
        if row and item["source_url"] in drawings(_read(store, row), drawing_role(item)):
            return "same_original"
    return None


def _dependencies(store, db, proof, p, media, protocols, receipts=None):
    doc = proof["derived"]
    body = _read(store, p)
    sources = doc["schematic_assets"]
    urls = {i["source_url"] for i in sources}
    if drawings(body, drawing_role(sources[0])) != urls:
        return None, "drawing_urls_changed"
    line = next(i for i, text in enumerate(body.splitlines(), 1) if any(u in text for u in urls))
    drawings_used = []
    notices = {}
    skus = scoped_skus(doc, p["sku"])
    for item in sources:
        for candidate in media.get(item["sha256"], []):
            match = _bind(store, db, p, candidate, item, skus)
            if not match:
                continue
            check(
                valid_blob(
                    blob_path(store, candidate["sha256"]), candidate["sha256"], candidate["size_bytes"]
                ),
                409,
                "Drawing bytes changed. Verify originals first",
            )
            if receipts is not None:
                receipts.append(
                    {
                        **{k: candidate[k] for k in ("doc_id", "asset_id", "revision", "sha256")},
                        "role": drawing_role(item),
                        "pages": item["pages"],
                    }
                )
            drawings_used.append([item["sha256"], candidate["source_rev"], match])
            if candidate.get("distribution_notice"):
                notices["schematic_notice"] = candidate["distribution_notice"]
            break
        else:
            return None, "drawing_bytes_or_binding_unavailable"
    protocol_checks = {}
    for path, expected in proof["protocols"].items():
        r = protocols.get(path)
        if r and p["product"] in [r.get("product"), *r.get("related_products", [])]:
            _read(store, r)
            protocol_checks[path] = [
                r["sha256"],
                r["source_rev"],
                "current" if r["sha256"] == expected else "changed",
            ]
        else:
            protocol_checks[path] = [None, None, "missing"]
    return {
        "product": [p["sha256"], p["source_rev"], line],
        "artwork": drawings_used,
        "protocols": protocol_checks,
        **notices,
    }, None


def _plan(store, db, bundle, proofs, root, *, receipts=None):
    review_policy.require_loaded(store, db)
    products, media, protocols, existing = _inventory(store, db)
    writes = {}
    blocked = []
    warnings = []
    admitted = []
    counters = Counter()
    for path, (record, proof) in sorted(proofs.items()):
        page = proof["latest"]
        name = record["file"]
        doc = proof["derived"]
        p = products.get(path)
        if not p or any(p.get(k) != page[k] for k in ("product", "sku", "sha256")):
            warnings.append([name, "product_revision_mismatch"])
            continue
        dependencies, reason = _dependencies(
            store,
            db,
            proof,
            p,
            media,
            protocols,
            receipts.setdefault(name, []) if receipts is not None else None,
        )
        if reason:
            warnings.append([name, reason])
            continue
        for protocol, (_, _, status) in dependencies["protocols"].items():
            if status != "current":
                warnings.append([name, "protocol_" + status, protocol])
        content = render_page(proof)
        dest = PREFIX + "schematic/" + name
        old = existing.get(dest)
        if old and (
            old["source"] != SOURCE
            or old["product"] != p["product"]
            or old["availability"] != "available"
            or (old.get("role") != "schematic-description" and old["sha256"] != PILOT_SHA)
        ):
            blocked.append([name, "other_owner_or_unavailable"])
            continue
        if old:
            _read(store, old)
            if old.get("schematic_notice"):
                dependencies["schematic_notice"] = old["schematic_notice"]
        key = old["doc_key"] if old else "src-" + digest(canonical([SOURCE, dest]))
        skus = scoped_skus(doc, p["sku"])
        rev = digest(canonical([FORMAT, PROCESSOR, record["sha256"], dependencies]))
        attrs = {
            "path": dest,
            "product": p["product"],
            "sku": p["sku"],
            "locale": "zh_CN",
            "role": "schematic-description",
            "source": SOURCE,
            "source_rev": rev,
            "evidence_collection": "products-docs",
            "evidence_line": dependencies["product"][2],
            "evidence_path": path,
            "evidence_sha256": p["sha256"],
            "evidence_source_rev": p["source_rev"],
            "schematic_skus": skus,
            "schematic_sources": [
                {"sha256": a["sha256"], "pages": a["pages"], "role": drawing_role(a)}
                for a in doc["schematic_assets"]
            ],
        }
        if proof["eol"]:
            attrs["is_current"] = False
        if notice := dependencies.get("schematic_notice"):
            attrs["schematic_notice"] = notice
        attrs = metadata(COLLECTION, key, attrs)
        before = old["revision"] if old else 0
        sha = hashlib.sha256(content).hexdigest()
        admitted.append(
            {
                "file": name,
                "source_rev": rev,
                "proof_sha256": record["sha256"],
                "sha256": sha,
                "before": before,
                "dependencies": dependencies,
                "skus": skus,
                "eol": proof["eol"],
            }
        )
        counters["native" if proof["native"] else "markdown"] += 1
        counters["eol"] += bool(proof["eol"])
        counters["reused_artwork"] += sum(row[2] == "same_original" for row in dependencies["artwork"])
        if old and old["sha256"] == sha and all(old.get(k) == v for k, v in attrs.items()):
            counters["unchanged"] += 1
            continue
        writes[dest] = (key, attrs, before, content)
        counters["updated" if old else "added"] += 1
    active = {PREFIX + "schematic/" + r["file"] for r in admitted}
    # Missing or stale inputs must never cause an automatic deletion or an
    # unnoticed omission of an existing publication.
    for path in sorted(set(existing) - active):
        if existing[path]["source"] == SOURCE:
            blocked.append([path, "prior_publication_needs_review"])
    if not admitted:
        blocked.append(["bundle", "no_verified_candidate"])
    prior = [(k, a["asset_id"], a["revision"], a["sha256"]) for k, a in sorted(existing.items())]
    audit = {
        "bundle_sha256": root,
        "target": bundle["target"],
        "selected": len(admitted),
        "counts": dict(counters),
        "changes": sorted(writes),
        "blocked": blocked,
        "review": warnings,
        "records": admitted,
    }
    audit["preview_sha256"] = None if blocked else digest(canonical([audit, prior]))
    return audit, writes


def refresh(store, folder, *, expected=None):
    bundle, proofs, root = load_bundle(folder)
    with store.connect() as db:
        db.execute("BEGIN")
        report, writes = _plan(store, db, bundle, proofs, root)
    if expected is None:
        return report
    check(expected and expected == report["preview_sha256"], 409, "Blocked or stale schematic preview")
    staged = {path: stage(store, path, values[3]) for path, values in writes.items()}
    with store.connect() as db, transaction(db):
        actual, _ = _plan(store, db, bundle, proofs, root)
        check(actual["preview_sha256"] == expected, 409, "Schematic dependencies changed after preview")
        for path, (key, values, before, _) in writes.items():
            blob = staged[path]
            check(
                valid_blob(blob_path(store, blob.sha256), blob.sha256, blob.size),
                409,
                "Changed staged bytes",
            )
            publish(db, COLLECTION, key, values, blob, expected=before)
        if writes:
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    uid("s"),
                    SOURCE,
                    COLLECTION,
                    root,
                    "directory",
                    digest(canonical(report["records"])),
                    report["selected"],
                    1,
                    now(),
                ),
            )
    return {**report, "published": len(writes)}


def verify(store, folder, *, repair=None):
    """Compare the actual serving projection and indexed rows against the approved batch."""
    from contextlib import nullcontext

    from kb import parsers, worker
    from kb.originals import serving_asset
    from kb.schematic_evidence import _rows

    bundle, proofs, root = load_bundle(folder)
    indexed, missing = [], []
    with (
        store.connect() as db,
        store.connect(index=True) as idx,
        transaction(db) if repair is not None else nullcontext(),
    ):
        if repair is None:
            db.execute("BEGIN")
        idx.execute("BEGIN")
        receipts = {}
        report, writes = _plan(store, db, bundle, proofs, root, receipts=receipts)
        check(not report["blocked"] and not writes, 409, "Reconcile source documents before indexing")
        existing = _inventory(store, db)[-1]
        expected = {record["file"]: proof["derived"] for record, proof in proofs.values()}
        for entry in report["records"]:
            name = entry["file"]
            item = serving_asset(store, db, existing[PREFIX + "schematic/" + name])
            check(item["availability"] == "available", 409, "Review an unavailable source")
            sid = item["asset_id"]
            doc = expected[name]
            required = len(doc["components"]) + sum(
                f["confidence"] == "confirmed" for f in doc["facts"]
            )
            row = idx.execute(
                "SELECT text,num_chunks FROM extracted WHERE asset_id=? AND parser=?",
                (sid, parsers.PARSER_VERSION),
            ).fetchone()
            chunks = idx.execute("SELECT count(*) FROM chunks WHERE asset_id=?", (sid,)).fetchone()[0]
            searchable = idx.execute(
                "SELECT count(*) FROM chunks c JOIN chunks_fts f ON f.rowid=c.id WHERE c.asset_id=?",
                (sid,),
            ).fetchone()[0]
            actual = sum(1 for _ in _rows(idx, item))
            verified = bool(
                item["parse_status"] == "ready"
                and item.get("indexed_version") == parsers.PARSER_VERSION
                and row
                and digest(row["text"]) == entry["sha256"]
                and row["num_chunks"] == chunks == searchable
                and chunks > 0
                and actual == required
            )
            indexed.append(
                {
                    "file": name,
                    "drawings": receipts[name],
                    "protocols": entry["dependencies"]["protocols"],
                    "doc_id": item["doc_id"],
                    "asset_id": sid,
                    "revision": item["revision"],
                    "sha256": entry["sha256"],
                    "chunks": chunks,
                    "searchable": searchable,
                    "expected": required,
                    "rows": actual,
                    "verified": verified,
                }
            )
            if not verified:
                missing.append(item["doc_id"])
        seal = digest(canonical([report["preview_sha256"], indexed]))
        if repair is not None:
            check(repair == seal, 409, "Index inventory changed")
            if missing:
                orphan = idx.execute(
                    "SELECT 1 FROM chunks_fts f WHERE NOT EXISTS "
                    "(SELECT 1 FROM chunks c WHERE c.id=f.rowid) LIMIT 1"
                ).fetchone()
                check(not orphan, 409, "Orphan search rows. Rebuild the local index first")
            for doc_id in missing:
                item = next(a for a in existing.values() if a["doc_id"] == doc_id)
                check(item["parse_status"] not in {"pending", "processing"}, 409, "Pending index jobs")
                check(worker.reindex(db, "local", COLLECTION, doc_id) == 1, 409, "Changed repair scope")
    return {
        "parser": parsers.PARSER_VERSION,
        "processor": PROCESSOR,
        "format": FORMAT,
        "candidates": len(proofs),
        "skipped": len(proofs) - len(indexed),
        "review": report["review"],
        "documents": len(indexed),
        "missing": missing,
        "verified": len(indexed) - len(missing),
        "rows": sum(item["rows"] for item in indexed),
        "chunks": sum(item["chunks"] for item in indexed),
        "inventory_sha256": seal,
        "records": indexed,
        "requeued": len(missing) if repair is not None else 0,
    }


def main(argv=None):
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = ap.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prepare")
    for arg in ("output", "docs", "descriptions"):
        build.add_argument(arg, type=Path)
    for arg in ("--products", "--eol"):
        build.add_argument(arg, required=True, type=Path)
    build.add_argument("--facts", action="append", default=[], type=Path)
    build.add_argument("--supplement", type=Path)
    verify_cmd = commands.add_parser("verify")
    verify_cmd.add_argument("folder", type=Path)
    verify_cmd.add_argument("--repair", metavar="INVENTORY_SHA256")
    for command in ("preview", "apply"):
        sub = commands.add_parser(command)
        sub.add_argument("folder", type=Path)
        if command == "apply":
            sub.add_argument("--expect", required=True)
    args = ap.parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare(
                args.output,
                args.docs,
                args.descriptions,
                args.products,
                args.eol,
                args.facts,
                args.supplement,
            )
        elif args.command == "verify":
            result = verify(Store.from_env(), args.folder, repair=args.repair)
        else:
            result = refresh(Store.from_env(), args.folder, expected=getattr(args, "expect", None))
        print(canonical(result))
        if result.get("blocked") or result.get("missing") and not result.get("requeued"):
            raise SystemExit(1)
    except HTTPException as exc:
        ap.error(exc.detail)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        ap.error(f"Missing source or invalid package ({type(exc).__name__})")


if __name__ == "__main__":
    main()
