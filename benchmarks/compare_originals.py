"""Compare fresh check_originals reports for HTTP, MCP and optional restored copies.

Each input directory must contain matching http-<batch>.json and mcp-<batch>.json.
Only the --batch names listed on the command line are used. Inputs are local;
the summary omits paths, identifiers and content.
"""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path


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
            if key in rows or len(bytes.fromhex(key)) != 32 or row["input"] != pos:
                raise ValueError("Invalid binding, repeated delivery or skipped input")
            if row["availability"] == "available":
                if len(bytes.fromhex(row["sha256"])) != 32 or row["size_bytes"] < 0:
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


def compare(directories, batches):
    if not directories or not batches:
        raise ValueError("Expected reports and batch list")
    baseline = None
    reports = []
    for directory in directories:
        report = {}
        for protocol in ("http", "mcp"):
            rows, summary = combine(directory, protocol, batches)
            if baseline is None:
                baseline = rows
            if baseline != rows:
                raise ValueError("Delivery sets, original identities, revisions or checksums disagree")
            report[protocol] = summary
        reports.append(report)
    fingerprint = json.dumps(baseline, sort_keys=True, separators=(",", ":")).encode()
    return {
        "matched": True,
        "manifest_sha256": hashlib.sha256(fingerprint).hexdigest(),
        "runs": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--batch", action="append", required=True, dest="batches")
    args = parser.parse_args()
    print(json.dumps(compare(args.directories, args.batches), indent=2))
