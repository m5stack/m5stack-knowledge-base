"""Screen handbook and product PDFs offline. Never publish or approve a file."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from kb import handbook_source as source
from kb import manual_identity as identity
from kb.db import canonical
from kb.handbook_render import require
from ops.handbook_bundle import Manual, _read, _source_blob


def _cache(receipts, pin):
    require((receipts is None) == (pin is None), "unpaired_cache")
    if receipts is None:
        return {}
    raw = _read(receipts.parent, receipts.name, pin, maximum=256 * 1024**2)
    rows = source._json(raw)
    require(isinstance(rows, dict), "invalid_cache")
    for sha, row in rows.items():
        require(identity._checked(row)["sha256"] == sha, "wrong_cached_digest")
    return rows


def _locate(folders, sha):
    for root in folders:
        root = root.resolve(strict=True)
        for path in (root / sha[:2] / sha, root / sha):
            if path.exists():
                require(path.resolve() == path, "symlinked_original")
                return path
    raise ValueError("Missing approved comparison original")


def _screen(incoming, external, records):
    # Group complete ordered page sequences. This is linear in the number
    # of pages and can flag another export even when all names changed.
    signals = defaultdict(list)
    limited = []
    for sha, doc in records.items():
        for field in ("text_sha256", "pixels_sha256"):
            pages = [p[field] for p in doc["pages"]]
            if None in pages:
                limited.append({"sha256": sha, "missing": field})
                continue
            require(all(source._SHA.fullmatch(p) for p in pages), "invalid_page_digest")
            signals[(field, tuple(pages))].append(sha)
    groups = [
        {"field": field, "digests": sorted(group)}
        for (field, _), group in signals.items()
        if len(group) > 1
    ]
    return {
        "existing_bytes": sorted(incoming.keys() & external),
        "shared_bytes": {h: sorted(keys) for h, keys in incoming.items() if len(keys) > 1},
        "incoming": {h: sorted(keys) for h, keys in incoming.items()},
        "candidates": groups,
        "unavailable_signals": limited,
    }


def screen(
    folder: Path,
    output: Path,
    *,
    acquisition: str,
    inventory: Path,
    objects=(),
    receipts=None,
    receipts_sha256=None,
):
    """Reuse only independently pinned receipts for hashes in this exact inventory."""
    raw = _read(folder, "handbook.json", acquisition)
    snap = source._json(raw)
    require(snap["format"] == source.FORMAT, "unknown_acquisition")
    inventory_bytes = _read(inventory.parent, inventory.name)
    approved = source._json(inventory_bytes)
    require(
        isinstance(approved, list)
        and all(source._SHA.fullmatch(sha) for sha in approved)
        and len(approved) == len(set(approved)),
        "invalid_inventory",
    )
    require(not output.exists() and not output.is_symlink(), "output_exists")
    incoming, counts, keys = defaultdict(list), {}, set()
    for item in snap["manuals"]:
        m = Manual.model_validate({k: item[k] for k in Manual.model_fields})
        require(m.key not in keys, "duplicate_key")
        keys.add(m.key)
        if m.status == "ready":
            _source_blob(folder, item)
            incoming[m.sha256].append(m.key)
            require(counts.setdefault(m.sha256, m.pages) == m.pages, "inconsistent_pages")
    cached = _cache(receipts, receipts_sha256)
    external = set(approved)
    active = sorted(incoming.keys() | external)

    def inspect(sha):
        if sha in cached:
            require(
                sha not in incoming or "repeated_xref_tail" not in cached[sha]["warnings"],
                "catalog_only_receipt",
            )
            return cached[sha]
        path = (folder.resolve() / "blobs" / sha) if sha in incoming else _locate(objects, sha)
        return identity.fingerprint(path, sha, timeout=300, catalog=sha not in incoming)

    with ThreadPoolExecutor(max_workers=2) as pool:
        records = dict(zip(active, pool.map(inspect, active), strict=True))
    require(
        len({canonical(r["tools"]) for r in records.values()}) <= 1, "incompatible_inspection_tools"
    )
    require(all(records[h]["page_count"] == n for h, n in counts.items()), "page_count_mismatch")
    report = _screen(incoming, external, records)
    stats = {
        "external": len(external),
        "incoming": len(incoming),
        "source_references": sum(map(len, incoming.values())),
        "compared": len(records),
        "pages": sum(row["page_count"] for row in records.values()),
        "existing_bytes": len(report["existing_bytes"]),
        "shared_bytes": len(report["shared_bytes"]),
        "candidate_groups": len(report["candidates"]),
        "unavailable_signals": len(report["unavailable_signals"]),
        "repeated_xref_tail": sum("repeated_xref_tail" in row["warnings"] for row in records.values()),
    }
    data = canonical(records).encode()
    report.update(
        counts=stats,
        acquisition=acquisition,
        inventory_sha256=source.digest(inventory_bytes),
        receipts_sha256=source.digest(data),
    )
    review = canonical(report).encode()
    staging = Path(tempfile.mkdtemp(prefix=".manual-comparison-", dir=output.parent))
    try:
        source._put(staging / "receipts.json", data)
        source._put(staging / "review.json", review)
        require(not output.exists() and not output.is_symlink(), "output_exists")
        staging.rename(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {
        "counts": stats,
        "receipts_sha256": report["receipts_sha256"],
        "review_sha256": source.digest(review),
        "reused": len(records.keys() & cached.keys()),
    }


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--acquisition", required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--objects", type=Path, action="append", default=[])
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--receipts-sha256")
    try:
        result = screen(**vars(parser.parse_args(argv)))
    except (OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError) as exc:
        parser.exit(1, json.dumps({"error": type(exc).__name__, "stage": "manual_comparison"}) + "\n")
    print(canonical(result))


if __name__ == "__main__":
    main()
