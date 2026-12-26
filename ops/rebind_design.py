"""Move reviewed design citations to a new revision of the same product page."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from urllib.parse import quote

from fastapi import HTTPException

from kb.db import Store, canonical, check, digest, transaction
from kb.originals import ASSET, Blob, blob_path, notices, publish, source_notice, valid_blob

from .prepare_pilot import LIMIT

DESIGN = "design-sources"
HOST = "https://github.com/m5stack/M5_Hardware/blob/master/"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _section(text, meta, sku):
    """Use exact paths, visible section headings and the full surrounding instructions."""
    lines = text.splitlines()
    require(
        lines[:3] == [f"# {meta['product']}", "", f'<span class="product-sku">SKU:{sku}</span>']
        and text.count("product-sku") == 1
        and meta["sku"] in [item.strip() for item in sku.split("/")],
        "wrong model or SKU",
    )
    urls = {HOST + meta["path"], HOST + quote(meta["path"])}
    require(sum(text.count(u) for u in urls) == 1, "missing or repeated hardware link")
    url = next(u for u in urls if u in text)
    index = next(i for i, line in enumerate(lines) if url in line)
    heading = "## 结构文件" if meta["role"] == "mechanical" else "## PCB"
    require(lines.count(heading) == 1, "ambiguous section")
    start = lines.index(heading)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    prefix = "\n".join(lines[:index])
    require(
        start < index < end
        and "<!--" not in prefix
        and not re.search(r"(?m)^\s*~~~", prefix)
        and len(re.findall(r"(?m)^ *```", prefix)) % 2 == 0,
        "unverified link context",
    )
    if meta["role"] == "mechanical":
        require(lines[index].strip() == f'<StlItem src="{url}" />', "changed viewer")
    else:
        link = re.fullmatch(r"- \[([^\[\]]+)\]\(" + re.escape(url) + r"\)", lines[index])
        require(link, "changed PCB link")
        # Normalize only the display label. The path and all context must be identical.
        lines[index] = f"- [{link[1].casefold()}]({url})"
    return index + 1, lines[start:end]


def _lines(store, record, meta):
    sha = record["sha256"]
    size = record["size_bytes"]
    require(
        record["availability"] == "available" and sha and 0 < size <= LIMIT,
        "unavailable page",
    )
    path = blob_path(store, sha)
    require(valid_blob(path, sha, size), "unverified page")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == sha, "page changed")
    page = json.loads(record["metadata"])
    require(
        page["product"] == meta["product"] and page["path"] == meta["evidence_path"], "page identity"
    )
    return _section(raw.decode("utf-8-sig"), meta, page["sku"])


def _candidate(store, db, asset, meta, page):
    old = db.execute(
        ASSET
        + """ AND a.doc_id=? AND a.sha256=? AND a.revision<d.current_revision
          AND json_extract(a.metadata,'$.source_rev')=? ORDER BY a.revision DESC LIMIT 1""",
        (page["doc_id"], meta["evidence_sha256"], meta["evidence_source_rev"]),
    ).fetchone()
    require(old, "missing original citation")
    line, section = _lines(store, old, meta)
    require(line == meta["evidence_line"], "invalid original line")
    current, context = _lines(store, page, meta)
    require(context == section, "changed instructions")
    require(asset["availability"] == "available" and meta.get("license_ref"), "unavailable design")
    records = [asset]
    for _, role, ref, revision in notices(meta):
        notice = source_notice(db, role, ref, revision)
        require(notice, "missing notice")
        records.append(notice)
    for entry in records:
        sha = entry["sha256"]
        require(valid_blob(blob_path(store, sha), sha, entry["size_bytes"]), "unverified bytes")
    return current


def _plan(store, db):
    blocked, changes, writes, pins = [], [], [], []
    checked = 0
    for asset in db.execute(
        ASSET + " AND a.revision=d.current_revision AND d.collection=? ORDER BY d.path", (DESIGN,)
    ):
        meta = json.loads(asset["metadata"])
        if meta.get("evidence_collection") != "products-docs" or meta.get("role") not in {
            "mechanical",
            "template",
            "footprint",
        }:
            continue
        checked += 1
        page = db.execute(
            ASSET
            + """ AND a.revision=d.current_revision AND d.collection='products-docs'
         AND d.path=? AND a.parse_status='ready' AND a.availability='available'""",
            (meta["evidence_path"],),
        ).fetchone()
        try:
            require(page, "current product page not ready")
            rev = json.loads(page["metadata"])["source_rev"]
            pins.append((asset["asset_id"], page["asset_id"], rev, page["sha256"]))
            if (rev, page["sha256"]) == (meta["evidence_source_rev"], meta["evidence_sha256"]):
                continue
            line = _candidate(store, db, asset, meta, page)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            blocked.append(
                {
                    "path": meta["path"],
                    "reason": str(exc) if type(exc) is ValueError else "verification failed",
                }
            )
            continue
        changes.append(
            {
                "path": meta["path"],
                "sku": meta["sku"],
                "from_line": meta["evidence_line"],
                "to_line": line,
                "from_rev": meta["evidence_source_rev"],
                "to_rev": rev,
                "sha256": asset["sha256"],
            }
        )
        values = dict(meta, evidence_line=line, evidence_source_rev=rev, evidence_sha256=page["sha256"])
        writes.append((asset, values))
    preview = None if blocked else digest(canonical([pins, changes]))
    return {
        "checked": checked,
        "changes": changes,
        "blocked": blocked,
        "preview_sha256": preview,
    }, writes


def refresh(store, *, expected=None):
    with store.connect() as db:
        if expected is None:
            db.execute("BEGIN")
            return _plan(store, db)[0]
        with transaction(db):
            report, writes = _plan(store, db)
            check(
                expected and expected == report["preview_sha256"],
                409,
                "Review the current preview first",
            )
            for asset, values in writes:
                publish(
                    db,
                    DESIGN,
                    asset["doc_key"],
                    values,
                    Blob(asset["sha256"], asset["size_bytes"]),
                    expected=asset["revision"],
                )
            return {**report, "published": len(writes)}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    args = parser.parse_args()
    try:
        report = refresh(Store.from_env(), expected=args.apply)
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        parser.error("Could not verify design citations. Review the inventory and rerun preview")
    print(canonical(report))
    return int(bool(report["blocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
