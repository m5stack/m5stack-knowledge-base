"""Compare fresh check_originals reports for HTTP, MCP and optional restored copies.

Each input directory must contain matching http-<batch>.json and mcp-<batch>.json.
Only the --batch names listed on the command line are used. Inputs are local;
the summary omits paths, identifiers and content.
"""

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def distribution(samples):
    values = sorted(samples)
    if not values:
        return None
    if not all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in values):
        raise ValueError("Invalid timing")
    return {f"p{p}": values[math.ceil(len(values) * p / 100) - 1] for p in (50, 95, 99, 100)}


def combine(directory, protocol, batches):
    rows = {}
    downloads = []
    for batch in batches:
        sample = json.loads((directory / f"{protocol}-{batch}.json").read_text())
        if sample["protocol"] != protocol or not sample["rows"]:
            raise ValueError("Empty or mislabeled batch")
        count, size = 0, 0
        for pos, row in enumerate(sample["rows"], start=1):
            key = row["binding_sha256"]
            if (
                not _digest(key)
                or key in rows
                or type(row["input"]) is not int
                or row["input"] != pos
                or type(row["revision"]) is not int
                or row["revision"] < 1
                or not isinstance(row["collection"], str)
                or not row["collection"].strip()
                or ("source_binding_sha256" in row and not _digest(row["source_binding_sha256"]))
            ):
                raise ValueError("Invalid binding, repeated delivery or skipped input")
            if row["availability"] == "available":
                if (
                    not _digest(row["sha256"])
                    or type(row["size_bytes"]) is not int
                    or row["size_bytes"] < 0
                ):
                    raise ValueError("Invalid original file")
                count += 1
                size += row["size_bytes"]
                downloads.append(row)
            elif row["availability"] != "reference_only" or any(
                field in row for field in ("size_bytes", "sha256", "first_byte_ms")
            ):
                raise ValueError("Expected a reference without bytes")
            rows[key] = {
                k: v for k, v in row.items() if k not in {"first_byte_ms", "elapsed_ms", "input"}
            }
        if (count, size, len(sample["rows"]) - count) != (
            sample["downloads"],
            sample["verified_bytes"],
            sample["references"],
        ):
            raise ValueError("Batch totals disagree")
    summary = {
        "records": len(rows),
        "downloads": len(downloads),
        "references": len(rows) - len(downloads),
        "verified_bytes": sum(x["size_bytes"] for x in downloads),
        "unique_blobs": len({x["sha256"] for x in downloads}),
        "collections": dict(sorted(Counter(x["collection"] for x in rows.values()).items())),
        "first_byte_ms": distribution(x["first_byte_ms"] for x in downloads),
        "end_to_end_ms": distribution(x["elapsed_ms"] for x in downloads),
    }
    return rows, summary


def _by_source(rows):
    sources, revisions = {}, {}
    for row in rows.values():
        key = row.get("source_binding_sha256")
        if not key or key in sources:
            raise ValueError("Expected one delivery per source. Regenerate old reports.")
        sources[key] = {
            field: row.get(field) for field in ("collection", "availability", "size_bytes", "sha256")
        }
        revisions[key] = row["revision"]
    return sources, revisions


def compare(directories, batches, *, by_source=False):
    if not directories or not batches:
        raise ValueError("Expected reports and batch list")
    if by_source and len(directories) < 2:
        raise ValueError("Source comparison requires at least two reports")
    baseline = None
    first_revisions = None
    differences = []
    bindings = {}
    reports = []
    for directory in directories:
        report = {}
        pair = None
        for protocol in ("http", "mcp"):
            records, summary = combine(directory, protocol, batches)
            if pair is not None and pair != records:
                raise ValueError("HTTP and MCP disagree within a library")
            pair = records
            report[protocol] = summary
        rows = pair
        if by_source:
            rows, revisions = _by_source(rows)
            if first_revisions is None:
                first_revisions = revisions
            differences.append(sum(first_revisions.get(k) != v for k, v in revisions.items()))
        else:
            # The full binding already covers collection, source revision
            # and path. Keep existing strict receipts comparable.
            for key, row in rows.items():
                source = row.pop("source_binding_sha256", None)
                if source and bindings.setdefault(key, source) != source:
                    raise ValueError("Source binding changed for the same revision")
        if baseline is None:
            baseline = rows
        if baseline != rows:
            raise ValueError("Delivery sets, original identities, revisions or checksums disagree")
        reports.append(report)
    fingerprint = json.dumps(baseline, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(fingerprint).hexdigest()
    result = {"matched": True, "runs": reports}
    if by_source:
        return {
            "comparison": "sources",
            "source_manifest_sha256": digest,
            "revision_differences_from_first": differences,
            **result,
        }
    return {"manifest_sha256": digest, **result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--batch", action="append", required=True, dest="batches")
    parser.add_argument(
        "--by-source",
        action="store_true",
        help="Compare independent libraries by source revision, path and delivery, not for recovery",
    )
    args = parser.parse_args()
    print(json.dumps(compare(args.directories, args.batches, by_source=args.by_source), indent=2))
