"""Read-only dashboard aggregates. Only traffic.rows decides which requests qualify."""

from __future__ import annotations

import json
import math
import re
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from . import traffic
from .db import check, now

DATABASES = ("manifest", "index", "title_vectors", "model_usage", "pending-audit")
# Never expose upload names, staff material or arbitrary newly configured sources.
PUBLIC_SOURCES = {
    "products-docs",
    "product-languages",
    "docs-center",
    "uiflow2-docs",
    "product-images",
    "product-pdfs",
    "product-protocols",
    "schematics",
    "datasheets",
}
PRIVATE = re.compile(
    r"kb_[\w-]{7,}|[0-9a-f]{32,}|\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:[0-9a-f]{0,4}:){2,}|://|^/|\\",
    re.IGNORECASE,
)


def database_bytes(root):
    """On-disk database and WAL sizes, excluding source blobs and transient shared memory."""
    total = 0
    for name in DATABASES:
        for suffix in (".sqlite", ".sqlite-wal"):
            try:
                total += (root / (name + suffix)).stat().st_size
            except FileNotFoundError:
                continue  # Optional database or WAL checkpointed during the scan.
            except OSError:
                return None
    return total


def _storage(db, root, first, today):
    size = database_bytes(root)
    baseline = db.execute(
        "SELECT v FROM settings WHERE k>=? AND k<? ORDER BY k LIMIT 1",
        ("usage:size:" + first.isoformat(), "usage:size:" + today.isoformat()),
    ).fetchone()
    growth = size - int(baseline[0]) if size is not None and baseline else None
    try:
        disk = shutil.disk_usage(root)
    except OSError:
        disk = None
    return {
        "database_bytes": size,
        "disk_total": disk.total if disk else None,
        "disk_free": disk.free if disk else None,
        "last_sync": db.execute("SELECT max(created_at) FROM snapshots WHERE complete=1").fetchone()[0],
        "growth_bytes": growth,
    }


def _label(value):
    if not isinstance(value, str) or not value.strip() or PRIVATE.search(value.strip()):
        return None
    text = " ".join(value.split())
    return text if len(text) <= 64 else text[:63] + "…"


def _leaders(counts, names=None):
    rows = []
    for key, count in counts.items():
        name = _label(names.get(key) if names is not None else key)
        if name:
            rows.append({"name": name, "count": count})
    return sorted(rows, key=lambda item: (-item["count"], item["name"]))[:5]


def _materials(db, refs):
    """Only a concrete visit or the first search match can contribute to a product."""
    docs, originals, products = Counter(), Counter(), Counter()
    titles, filenames = {}, {}
    # When only a document was recorded, use its current title. Batch both forms
    # of lookup without issuing a separate statement for each visited record.
    ids = json.dumps(list(refs))
    records = db.execute(
        """WITH refs AS (
            SELECT value AS ref, value AS asset_id FROM json_each(?)
            UNION ALL
            SELECT d.doc_id,a.asset_id FROM documents d JOIN assets a USING(doc_id)
            WHERE d.doc_id IN (SELECT value FROM json_each(?)) AND a.revision=d.current_revision
        )
        SELECT r.ref,a.asset_id,a.doc_id,json_extract(a.metadata,'$.title'),
               json_extract(a.metadata,'$.product'),json_extract(a.metadata,'$.path')
        FROM refs r JOIN assets a USING(asset_id) JOIN documents d USING(doc_id)
        JOIN collections c ON c.id=d.collection
        WHERE d.deleted_at IS NULL AND c.channel='sync' AND d.collection IN (SELECT value FROM json_each(?))
        ORDER BY a.revision""",
        (ids, ids, json.dumps(sorted(PUBLIC_SOURCES))),
    )
    for ref, asset, doc, title, product, path in records:
        item = refs[ref]
        if product:
            products[product] += item["requests"] + item["matches"]
        if not item["requests"]:
            continue  # A search match is not a document visit.
        docs[doc] += item["requests"]
        filename = (path or "").rsplit("/", 1)[-1]
        titles[doc] = title or product or filename
        if item["originals"]:
            originals[asset] += item["originals"]
            filenames[asset] = filename or titles[doc]
    return {
        "documents": _leaders(docs, titles),
        "products": _leaders(products),
        "originals": _leaders(originals, filenames),
    }


@dataclass
class _Day:
    requests: int = 0
    searches: int = 0
    originals: int = 0
    keys: set = field(default_factory=set)
    visitors: set = field(default_factory=set)
    guest: bool = False

    def observe(self, row):
        self.requests += 1
        self.searches += row["kind"] == "search"
        self.originals += row["kind"] == "original"
        if row["actor"] == "lan-reader":
            self.guest = True
            if row.get("visitor"):
                self.visitors.add(row["visitor"])
        else:
            self.keys.add(row["actor"])

    def export(self, day):
        return {
            "day": day.isoformat(),
            "requests": self.requests,
            "searches": self.searches,
            "originals": self.originals,
            "keys": len(self.keys),
            "visitors": len(self.visitors) if self.visitors or not self.guest else None,
        }


def _latency(samples):
    # Nearest-rank percentiles return an observed value even for a single sample.
    samples.sort()
    n = len(samples)
    return {
        "samples": n,
        "mean_ms": round(sum(samples) / n, 2) if n else None,
        "p95_ms": samples[math.ceil(n * 0.95) - 1] if n else None,
        "p99_ms": samples[math.ceil(n * 0.99) - 1] if n else None,
    }


def _midnight(day):
    return (
        datetime.combine(day, time.min, traffic.ZONE).astimezone(UTC).isoformat(timespec="milliseconds")
    )


def report(store, days):
    check(type(days) is int and days in (1, 7, 30), 400, "Expected 1, 7 or 30 days")
    today = datetime.fromisoformat(now()).astimezone(traffic.ZONE).date()
    first = today - timedelta(days=days - 1)
    daily = {first + timedelta(days=i): _Day() for i in range(days)}
    since, until = _midnight(first), _midnight(today + timedelta(days=1))
    retrieval = {"samples": 0, "empty": 0, "local": 0, "embedding": 0, "judge": 0, "routed": 0}
    meter = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    errors = reads = 0
    samples = []
    keys, gaps = Counter(), Counter()
    refs = defaultdict(Counter)
    with store.connect() as db:
        db.execute("BEGIN")
        coverage = traffic.coverage(db)
        for row in traffic.rows(db, since, until):
            day = datetime.fromisoformat(row["timestamp"]).astimezone(traffic.ZONE).date()
            daily[day].observe(row)
            reads += row["kind"] == "read"
            errors += row["result"] >= 400
            if usage := row.get("meter"):
                for field_name in meter:
                    meter[field_name] += usage.get(field_name, 0)
            elapsed = row.get("elapsed_ms")
            if type(elapsed) in (int, float) and elapsed >= 0 and math.isfinite(elapsed):
                samples.append(elapsed)
            if not 200 <= row["result"] < 300:
                continue
            if row["actor"] != "lan-reader":
                keys[row["actor"]] += 1
            if row["kind"] == "search":
                hits = row.get("hits")
                empty = type(hits) is int and hits == 0
                retrieval["samples"] += type(hits) is int and hits >= 0
                retrieval["empty"] += empty
                if row.get("route"):
                    retrieval["routed"] += 1
                    retrieval["local"] += (
                        row["route"] == "local" and not row.get("embedding") and not row.get("judge")
                    )
                    retrieval["embedding"] += bool(row.get("embedding"))
                    retrieval["judge"] += bool(row.get("judge"))
                if empty or row.get("outcome") in {"not_found", "insufficient_evidence"}:
                    gaps[row.get("topic") or "未分类"] += 1
                if match := row.get("match_asset"):
                    refs[match]["matches"] += 1
            elif row["kind"] in {"read", "files", "original"} and (
                ref := row["asset_id"] or row["doc_id"]
            ):
                refs[ref]["requests"] += 1
                refs[ref]["originals"] += row["kind"] == "original"

        names = dict(
            db.execute(
                """SELECT id,json_extract(policy,'$.name') FROM api_keys
                   WHERE id IN (SELECT value FROM json_each(?))""",
                (json.dumps(list(keys)),),
            )
        )
        leaders = _materials(db, refs)
        storage = _storage(db, store.root, first, today)

    series = [bucket.export(day) for day, bucket in daily.items()]
    visitors = sum(len(bucket.visitors) for bucket in daily.values())
    return {
        "days": days,
        "coverage": coverage,
        "storage": storage,
        "summary": {
            "requests": sum(row["requests"] for row in series),
            "searches": sum(row["searches"] for row in series),
            "originals": sum(row["originals"] for row in series),
            "reads": reads,
            "errors": errors,
            "visitors": visitors if visitors or not any(b.guest for b in daily.values()) else None,
            "keys": len(set().union(*(bucket.keys for bucket in daily.values()))),
        },
        "daily": series,
        "meter": meter if samples else None,
        "latency": _latency(samples),
        "retrieval": retrieval,
        "leaders": {**leaders, "keys": _leaders(keys, names), "gaps": _leaders(gaps)},
    }
