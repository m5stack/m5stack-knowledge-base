"""Add a reviewed page's complete drawing set. Never reconcile unrelated media here."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from fastapi import HTTPException

from kb import pdf_text
from kb.db import Store, canonical, check, digest, transaction
from kb.handbook import claimed_manuals
from kb.importer import read_local
from kb.originals import ASSET, Blob, as_asset, blob_path, metadata, publish, valid_blob
from ops import media_extract, product_media, product_media_io
from ops.media_bindings import DRAWING_EDITIONS, _key, _metadata
from ops.media_bundle import IMAGES, PRODUCTS, SOURCE, Object, verify_retired_drawing, verify_text
from ops.media_policy import REJECTED
from ops.media_sync import _stage, _state
from ops.product_sync import SOURCES


def inventory(products, paths):
    rev, h, pages = product_media.product_pages(products)
    entries = []
    for page, text in pages:
        if page.path not in paths:
            continue
        rows = [r for r in product_media.extract(page, rev, text) if r["role"] == "schematic"]
        check(rows and all(r["status"] == "pending" for r in rows), 409, "Check drawing links")
        if "/" in page.sku:
            binding = DRAWING_EDITIONS.get((page.path, page.sha256))
            check(binding and binding[0] in page.sku.split("/"), 409, "Review multi-SKU page")
        entries.extend(rows)
    check(paths and {r["path"] for r in entries} == set(paths), 409, "Missing product page")
    check(len({_key(r) for r in entries}) == len(entries), 409, "Duplicate drawing links")
    return {"format": product_media.FORMAT, "source_rev": rev, "products_sha256": h, "entries": entries}


def prepare(products, folder, paths):
    folder.mkdir(exist_ok=True, mode=0o700)
    data = inventory(products, paths)
    args = argparse.Namespace(out=folder, docs=None, gib=1, review_oversize=False, workers=2)
    batch = product_media_io.fetch(args, data)
    product_media_io.verify(folder, data, batch)
    check(all(r["status"] == "ok" for r in batch["entries"]), 409, "Incomplete downloads")
    target = folder / "drawing-manifest.json"
    media_extract.write(target, product_media.encoded(batch))
    check(
        not media_extract.run(folder, target, folder / "text", workers=1), 409, "PDF extraction failed"
    )
    return {"manifest_sha256": product_media.sha(target.read_bytes()), "files": len(data["entries"])}


def _read(products, folder, paths):
    original = inventory(products, paths)
    raw = read_local(folder, "drawing-manifest.json", product_media.LIMIT)
    batch = json.loads(raw)
    product_media_io.verify(folder, original, batch)
    sha = product_media.sha(raw)
    report = json.loads(read_local(folder, f"text/{sha}.json", product_media.LIMIT))
    check(
        report["version"] == media_extract.VERSION and report["manifest_sha256"] == sha,
        409,
        "Stale extraction",
    )
    receipts = {r["sha256"]: r for r in report["results"]}
    check(
        len(receipts) == len(report["results"])
        and set(receipts) == {r["sha256"] for r in batch["entries"] if r["kind"] == "pdf"},
        409,
        "Duplicate or missing receipts",
    )
    objects = {}
    for row in batch["entries"]:
        h = row["sha256"]
        check(row["status"] == "ok" and h not in REJECTED, 409, "Unreviewed drawing")
        objects[h] = Object(folder, f"objects/{h[:2]}/{h}", h, row["size_bytes"])
        row["part"] = "product-media"
        if row["kind"] == "pdf":
            row["extraction"] = verify_text(folder, receipts, row, objects)
        else:
            row["extraction"] = {"method": "image", "width": row["width"], "height": row["height"]}
    return batch["entries"], objects


def _plan(store, db, rows, objects):
    current, withdrawn, stamp = _state(db)
    pages = {
        a["path"]: a
        for a in map(
            as_asset,
            db.execute(ASSET + " AND d.collection=? AND a.revision=d.current_revision", (PRODUCTS,)),
        )
    }
    used = {(c, json.loads(a["metadata"])["path"]): k for (c, k), a in current.items()}
    withdrawn_ids = {(c, k) for c, k, *_ in withdrawn}
    blocked_paths = {(c, p) for c, _, p, *_ in withdrawn}
    writes, changes, historical = {}, [], {}
    claims = claimed_manuals(db)

    def add(c, key, m, h, action):
        ident = c, key
        m = metadata(c, key, m)
        path = c, m["path"]
        check(
            ident not in withdrawn_ids
            and path not in blocked_paths
            and used.setdefault(path, key) == key,
            409,
            "Reserved drawing identity",
        )
        old = current.get(ident)
        if old:
            check(
                old["availability"] == "available"
                and old["sha256"] == h
                and valid_blob(blob_path(store, h), h, old["size_bytes"]),
                409,
                "Existing original differs or needs repair. Use full sync",
            )
            prior = json.loads(old["metadata"])
            if prior == m:
                return
            check(
                action == "historical"
                and c != pdf_text.COLLECTION
                and prior.get("source") == SOURCE
                and prior.get("evidence_path") == m.get("evidence_path")
                and prior.get("sku") == m.get("sku")
                and not prior.get("drawing_sources"),
                409,
                "Requires full attachment review",
            )
        writes[ident] = (m, h, old["revision"] if old else None)
        changes.append(
            {"collection": c, "path": m["path"], "sha256": h, "action": action, "sku": m.get("sku")}
        )

    for row in rows:
        p = pages.get(row["path"])
        check(
            p
            and p.get("source") in SOURCES
            and p["availability"] == "available"
            and p["sha256"] == row["page_sha256"]
            and p.get("role") == "guide"
            and all(p.get(k) == row[k] for k in ("product", "sku", "series"))
            and valid_blob(blob_path(store, p["sha256"]), p["sha256"], p["size_bytes"]),
            409,
            "Publish and verify current product pages first",
        )
        row["page_revision"] = p["source_rev"]
        h = row["sha256"]
        check(h not in claims, 409, "Conflicting manual")
        if text := row["extraction"].get("text_sha256"):
            add(
                pdf_text.COLLECTION,
                "pdf-" + h,
                {"path": h + ".json.gz", "role": "pdf-text", "source": pdf_text.COLLECTION},
                text,
                "text",
            )
        if binding := DRAWING_EDITIONS.get((row["path"], row["page_sha256"])):
            row = row | {"sku": binding[0]}
        c, m = _metadata(row, [row])
        if binding:
            m.update(hardware_version=binding[1], version=binding[1])
        add(c, _key(row), m, h, "current")

    links = {r["path"] for r in rows}
    ids = {_key(r) for r in rows}
    for (c, key), old in current.items():
        if c not in (IMAGES, "schematics") or key in ids:
            continue
        m = json.loads(old["metadata"])
        media = m.get("media") or {}
        if (
            m.get("evidence_path") not in links
            or media.get("role") != "schematic"
            or media.get("legacy")
        ):
            continue
        check(
            m.get("source") == SOURCE
            and not m.get("drawing_sources")
            and m.get("evidence_collection") == PRODUCTS
            and not m.get("related_products")
            and m.get("product") == pages[m["evidence_path"]]["product"]
            and m.get("evidence_sha256") != pages[m["evidence_path"]]["sha256"],
            409,
            "Review retired or shared artwork",
        )
        verify_retired_drawing(
            store, db, m, {r["url"] for r in rows if r["path"] == m["evidence_path"]}
        )
        m["media"]["legacy"] = True
        h = old["sha256"]
        add(c, key, m, h, "historical")
        historical[h] = Blob(h, old["size_bytes"])
    preview = digest(canonical([stamp, changes, list(writes.values()), sorted(objects)]))
    return writes, historical, {"preview_sha256": preview, "files": len(rows), "changes": changes}


def refresh(store, products, folder, paths, *, expected=None):
    rows, objects = _read(products, folder, paths)
    with store.connect() as db:
        db.execute("BEGIN")
        writes, historical, report = _plan(store, db, rows, objects)
    if expected is None:
        return report
    check(expected == report["preview_sha256"], 409, "Review the drawing preview")
    staged = _stage(store, objects, {k: v for k, v in writes.items() if v[1] in objects}) | historical
    with store.connect() as db, transaction(db):
        check(_plan(store, db, rows, objects)[2] == report, 409, "Drawing state changed")
        for (c, key), (m, h, revision) in writes.items():
            db.execute(
                "INSERT OR IGNORE INTO collections VALUES(?,'sync',?)",
                (c, int(c != pdf_text.COLLECTION)),
            )
            check(valid_blob(blob_path(store, h), h, staged[h].size), 409, "Staged drawing changed")
            publish(db, c, key, m, staged[h], expected=revision)
    return {**report, "published": len(writes)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "preview", "apply"])
    parser.add_argument("products", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--page", action="append", required=True)
    parser.add_argument("--expect")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.products, args.folder, args.page)
        else:
            check(bool(args.expect) == (args.command == "apply"), 400, "Only apply requires --expect")
            result = refresh(
                Store.from_env(), args.products, args.folder, args.page, expected=args.expect
            )
        print(canonical(result))
    except HTTPException as exc:
        parser.error(exc.detail)


if __name__ == "__main__":
    main()
