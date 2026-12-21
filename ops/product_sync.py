"""Prepare, preview and apply an offline refresh of the two Chinese product sources.

The Git checkout is used only for 'prepare'. The approval digest binds the
candidate to the currently published documents and the two source snapshots.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field

from kb.access import Model, Short
from kb.db import Store, canonical, check, digest, now, transaction, uid
from kb.importer import read_git, read_local
from kb.originals import blob_path, publish, stage, valid_blob, validate_file
from ops.expand_products import CATALOG, PILOT_NAMES, SOURCE, _placeholder, _public_path, select
from ops.prepare_pilot import LIMIT, PRODUCT_SOURCE
from ops.signed_links import checked_public_text

COLLECTION = "products-docs"
SOURCES = (PRODUCT_SOURCE, SOURCE)
Revision = Annotated[str, Field(pattern="^(?:[a-f0-9]{40}|[a-f0-9]{64})$")]
Checksum = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class Page(Model):
    path: Short
    product: Short
    sku: Short
    series: Short
    sha256: Checksum


class Bundle(Model):
    format: Literal["products-v1"]
    target: Revision
    parents: list[Revision]
    catalog_sha256: Checksum
    pages: list[Page] = Field(min_length=1)
    skipped: dict[str, int]


def prepare(output: Path, docs: Path, target: str, parents=()):
    # Every input revision is explicit. A different branch or an older commit
    # must not silently replace the published catalog.
    parents = sorted(set(parents))
    for rev in [target, *parents]:
        check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", rev), 400, "Use complete Git revisions")
    for rev in parents:
        result = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "-C",
                str(docs),
                "merge-base",
                "--is-ancestor",
                rev,
                target,
            ],
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=60,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        )
        check(result.returncode == 0, 409, "Previous release is not an ancestor")
    catalog = read_git(docs, target, CATALOG, LIMIT)
    products = json.loads(catalog)["Products"]
    entries, skipped, _ = select(products, all_products=True, include_pilot=True)
    exclusions = Counter(r["reason"] for r in skipped)
    check(not exclusions["metadata_conflict"], 409, "Conflicting public product identities")
    # A second row that revokes publication of the same path takes precedence.
    withheld = set()
    for row in products:
        if row.get("public") is not True:
            try:
                withheld.add(_public_path(row.get("link") or ""))
            except ValueError:
                continue
    check(not any(x["path"] in withheld for x in entries), 409, "Conflicting publication flags")
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    pages = []

    def load(entry):
        return read_git(docs, target, entry["path"], LIMIT)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for entry, data in zip(entries, pool.map(load, entries)):
            path = entry["path"]
            validate_file(path, data, LIMIT)
            if _placeholder(checked_public_text(data.decode("utf-8-sig"))):
                exclusions["empty_or_placeholder"] += 1
                continue
            meta = entry["metadata"]
            page = Page(
                path=path,
                product=meta["product"],
                sku=meta["sku"],
                series=meta["series"],
                sha256=hashlib.sha256(data).hexdigest(),
            )
            dest = output / "pages" / path
            dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with dest.open("xb") as f:
                f.write(data)
            pages.append(page)
    bundle = Bundle(
        format="products-v1",
        target=target,
        parents=parents,
        pages=pages,
        catalog_sha256=hashlib.sha256(catalog).hexdigest(),
        skipped=dict(exclusions),
    )
    encoded = canonical(bundle.model_dump()) + "\n"
    (output / ".pending").write_text(encoded, encoding="utf-8")
    (output / ".pending").rename(output / "products.json")
    return {
        "target": target,
        "selected": len(pages),
        "skipped": bundle.skipped,
        "bundle_sha256": digest(encoded),
    }


def _bytes(folder, page, limit):
    data = read_local(folder / "pages", page.path, limit)
    check(hashlib.sha256(data).hexdigest() == page.sha256, 409, "Page digest mismatch")
    validate_file(page.path, data, limit)
    check(not _placeholder(checked_public_text(data.decode("utf-8-sig"))), 400, "Placeholder in bundle")
    return data


def _heads(db):
    heads = {}
    for source in SOURCES:
        row = db.execute(
            """SELECT id,source_rev,coverage,count FROM snapshots WHERE collection=? AND source=?
               ORDER BY rowid DESC LIMIT 1""",
            (COLLECTION, source),
        ).fetchone()
        if row:
            heads[source] = dict(row)
    return heads


def _state(db, bundle):
    heads = _heads(db)
    docs = db.execute(
        """SELECT d.path,d.doc_key,d.deleted_at,a.asset_id,a.revision,a.sha256,
                  a.size_bytes,a.metadata,a.availability
           FROM documents d JOIN assets a USING(doc_id)
           WHERE d.collection=? AND a.revision=d.current_revision ORDER BY d.path""",
        (COLLECTION,),
    )
    current = {r["path"]: dict(r) for r in docs}
    # A shared attachment can cite products retained from different releases.
    # UNION counts each current asset once per cited page and revision, even
    # when a drawing repeats its direct citation or a protocol is embedded twice.
    dependencies = Counter()
    for _, path, revision in db.execute(
        """WITH bindings(collection, field) AS (
               VALUES ('datasheets','$.product_sources'),
                      ('schematics','$.drawing_sources'),
                      ('product-protocols','$.protocol_sources')
           )
           SELECT asset_id, json_extract(metadata,'$.evidence_path'),
                  coalesce(json_extract(metadata,'$.evidence_source_rev'),
                           json_extract(metadata,'$.source_rev'))
           FROM documents JOIN assets USING(doc_id)
           WHERE deleted_at IS NULL AND revision=current_revision
             AND coalesce(json_extract(metadata,'$.evidence_collection'),'products-docs')='products-docs'
             AND json_extract(metadata,'$.evidence_path') IS NOT NULL
           UNION
           SELECT a.asset_id, json_extract(p.value,'$.evidence_path'),
                  coalesce(json_extract(p.value,'$.evidence_source_rev'),
                           json_extract(a.metadata,'$.source_rev'))
           FROM bindings b JOIN documents d ON d.collection=b.collection
           JOIN assets a USING(doc_id)
           JOIN json_each(a.metadata,b.field) p
           WHERE d.deleted_at IS NULL AND a.revision=d.current_revision"""
    ):
        dependencies[path, revision] += 1
    approval = digest(
        canonical(
            [
                bundle.model_dump(),
                heads,
                current,
                sorted((path, rev or "", n) for (path, rev), n in dependencies.items()),
            ]
        )
    )
    return heads, current, dependencies, approval


def _original_ok(store, record):
    sha = record["sha256"]
    return bool(sha) and valid_blob(blob_path(store, sha), sha, record["size_bytes"])


def _changes(store, bundle, heads, current, dependencies, approval):
    blocked = []
    for name, row in heads.items():
        if row["source_rev"] not in [bundle.target, *bundle.parents]:
            blocked.append({"reason": "unexpected_snapshot", "source": name})
    # A complete, non-empty catalog may put all products under one owner.
    # The other still needs a checkpoint, including after an approved removal.
    ownership = {name: [] for name in SOURCES}
    changes = []
    writes = {}
    for page in bundle.pages:
        path = page.path
        default = PRODUCT_SOURCE if page.series == "Core" or page.product in PILOT_NAMES else SOURCE
        old = current.get(path)
        meta = json.loads(old["metadata"]) if old else {}
        owner = meta.get("source", default)
        if old and (old["deleted_at"] or owner not in SOURCES or old["availability"] != "available"):
            reason = (
                "withdrawn"
                if old["deleted_at"]
                else "other_owner"
                if owner not in SOURCES
                else "unavailable"
            )
            blocked.append({"path": path, "reason": reason})
            continue
        # A healthy incoming bundle does not prove the retained bytes are
        # still present. Preview must remain read-only, even on corruption.
        if old and not _original_ok(store, old):
            blocked.append({"path": path, "reason": "original_needs_repair"})
            continue
        ownership[owner].append(path)
        values = dict(
            meta,
            path=path,
            source=owner,
            source_rev=bundle.target,
            role="guide",
            locale="zh_CN",
            product=page.product,
            sku=page.sku,
            series=page.series,
        )
        changed = [k for k in values if k != "source_rev" and values[k] != meta.get(k)]
        if old and old["sha256"] == page.sha256 and not changed:
            continue
        reason = "added" if not old else "content" if page.sha256 != old["sha256"] else "metadata"
        key = old["doc_key"] if old else "src-" + digest(canonical([owner, path]))
        prev = old["revision"] if old else 0
        writes[path] = (key, values, prev)
        changes.append(
            {
                "path": path,
                "action": reason,
                "revision": prev,
                "next_revision": prev + 1,
                "before": old["sha256"] if old else None,
                "after": page.sha256,
                "fields": {
                    k: [meta.get(k), values[k]] for k in changed if k in ("product", "sku", "series")
                },
                "citations_to_review": dependencies[(path, meta.get("source_rev"))] if old else 0,
            }
        )
    paths = {page.path for page in bundle.pages}
    for path, row in current.items():
        if (
            path not in paths
            and not row["deleted_at"]
            and json.loads(row["metadata"])["source"] in SOURCES
        ):
            blocked.append({"reason": "absent_from_public_snapshot", "path": path})
    report = {
        "target": bundle.target,
        "previous": {s: r["source_rev"] for s, r in heads.items()},
        "selected": len(paths),
        "source_counts": {name: len(owned) for name, owned in ownership.items()},
        "unchanged": sum(map(len, ownership.values())) - len(changes),
        "skipped": bundle.skipped,
        "counts": dict(Counter(c["action"] for c in changes)),
        "changes": changes,
        "blocked": blocked,
        "preview_sha256": approval if not blocked else None,
    }
    return report, writes, ownership


def refresh(store, folder, *, expected=None):
    """With no expected digest, preview without staging bytes or writing the manifest."""
    bundle = Bundle.model_validate_json(read_local(folder, "products.json", LIMIT))
    seen = set()
    for page in bundle.pages:
        path = page.path
        check(
            path.startswith("static/zh_CN/") and _public_path(path[6:]) == path and path not in seen,
            400,
            "Invalid or duplicate product path",
        )
        seen.add(path)
        _bytes(folder, page, store.max_bytes)
    with store.connect() as db:
        db.execute("BEGIN")
        state = _state(db, bundle)
        report, writes, ownership = _changes(store, bundle, *state)
    if expected is None:
        return report
    check(expected == report["preview_sha256"], 409, "Preview is blocked or no longer current")
    # Stage incoming bytes before acquiring the publication lock.
    blobs = {
        p.path: stage(store, p.path, _bytes(folder, p, store.max_bytes))
        for p in bundle.pages
        if p.path in writes
    }
    with store.connect() as db, transaction(db):
        heads, current, _, actual = _state(db, bundle)
        check(actual == expected, 409, "Products changed after preview")
        # Staging can race with a storage failure. Retain both the previous
        # revision for history and the staged object for the new revision.
        check(
            all(_original_ok(store, current[path]) for path in seen if path in current)
            and all(valid_blob(blob_path(store, b.sha256), b.sha256, b.size) for b in blobs.values()),
            409,
            "Originals changed during publication. Run kb verify",
        )
        for path, (key, values, prev) in writes.items():
            publish(db, COLLECTION, key, values, blobs[path], expected=prev)
        for name, paths in ownership.items():
            coverage = digest(canonical(sorted(paths)))
            old = heads.get(name)
            if (
                old
                and old["source_rev"] == bundle.target
                and old["coverage"] == coverage
                and not any(p in writes for p in paths)
            ):
                continue
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    uid("s"),
                    name,
                    COLLECTION,
                    bundle.target,
                    "directory",
                    coverage,
                    len(paths),
                    1,
                    now(),
                ),
            )
    return {**report, "published": len(writes)}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prepare")
    build.add_argument("output", type=Path)
    build.add_argument("docs", type=Path)
    build.add_argument("target")
    build.add_argument("--from-commit", action="append", default=[], dest="parents")
    commands.add_parser("preview").add_argument("bundle", type=Path)
    apply = commands.add_parser("apply")
    apply.add_argument("bundle", type=Path)
    apply.add_argument("--expect", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.output, args.docs, args.target, args.parents)
        else:
            result = refresh(Store.from_env(), args.bundle, expected=getattr(args, "expect", None))
        print(canonical(result))
        if result.get("blocked"):
            raise SystemExit(1)
    except HTTPException as exc:
        parser.error(exc.detail)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.error(f"Invalid bundle, missing source or incomplete Git history ({type(exc).__name__})")


if __name__ == "__main__":
    main()
