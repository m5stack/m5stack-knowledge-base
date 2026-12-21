"""Rebuildable cache of title vectors, separate from both the originals and the FTS index."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from operator import mul

from . import knowledge, titles
from .db import generation
from .models import BATCH, DIMENSIONS, EMBEDDING, INPUT_VERSION, JUDGE, Runtime, Settings, Unavailable
from .originals import ASSET, as_asset, verified_bytes

SIGNATURE = f"{EMBEDDING}/{DIMENSIONS}/{INPUT_VERSION}"
PACK = struct.Struct(f"<{DIMENSIONS}f")
_SCHEMA = """CREATE TABLE IF NOT EXISTS vectors(
    signature TEXT NOT NULL, text_hash TEXT NOT NULL, data BLOB NOT NULL,
    checksum TEXT NOT NULL, PRIMARY KEY(signature,text_hash)
) WITHOUT ROWID"""


def checksum(key, data):
    return hashlib.sha256((SIGNATURE + "/" + key).encode() + data).hexdigest()


def read_vector(row):
    key, data, expected = row
    if not isinstance(data, bytes) or len(data) != PACK.size:
        return None
    if not isinstance(expected, str) or len(expected) != 64:
        return None
    return _decode(key, data, expected)


@lru_cache(maxsize=512)
def _decode(key, data, expected):
    # Only cache a derived vector, never the requesting scope or a search.
    # Replacing either bytes or checksum forces validation again.
    if checksum(key, data) != expected:
        return None
    vector = PACK.unpack(data)
    if not 0.9999 < math.hypot(*vector) < 1.0001:
        return None
    return vector


def stored(root, keys):
    path = root / "title_vectors.sqlite"
    if not keys or not path.exists():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        rows = db.execute(
            """SELECT text_hash,data,checksum FROM vectors WHERE signature=?
               AND text_hash IN (SELECT value FROM json_each(?))""",
            (SIGNATURE, json.dumps(sorted(keys))),
        )
        return {r[0]: v for r in rows if (v := read_vector(r)) is not None}


def put(root, pairs):
    with closing(sqlite3.connect(root / "title_vectors.sqlite", timeout=2)) as db, db:
        db.execute(_SCHEMA)
        db.executemany(
            "INSERT OR REPLACE INTO vectors VALUES (?,?,?,?)",
            [
                (SIGNATURE, key, data, checksum(key, data))
                for key, v in pairs
                if (data := PACK.pack(*v))
            ],
        )


def allowed_sources(db, settings):
    return set(settings.collections) & {
        r[0] for r in db.execute("SELECT id FROM collections WHERE channel='sync'")
    }


def eligible(a, allowed):
    return (
        a["collection"] in allowed
        and a["revision"] == a["current_revision"]
        and a["availability"] == "available"
        and a["parse_status"] == "ready"
        and a["indexed_version"] == knowledge.PARSER_VERSION
    )


@dataclass(frozen=True)
class Anchor:
    sid: str
    kind: str
    line: int
    label: str
    key: str


def anchors(idx, sids):
    """Restrict postings before either similarity or statistics are calculated."""
    if not sids:
        return
    rows = idx.execute(
        """SELECT asset_id,kind,line,label,text_hash FROM titles JOIN extracted USING(asset_id)
        WHERE parser=? AND asset_id IN (SELECT value FROM json_each(?)) AND source!='fallback'
        ORDER BY asset_id,kind,line,label""",
        (knowledge.PARSER_VERSION, json.dumps(sorted(sids))),
    )
    for row in rows:
        anchor = Anchor(*row)
        if anchor.key != titles.hash_label(anchor.label):
            raise Unavailable("invalid_title")
        if titles.public_text(anchor.label):
            yield anchor


def scan(store, db, settings, *, verify=False):
    allowed = allowed_sources(db, settings)
    start = generation(db)
    records = {}
    if allowed:
        for r in db.execute(
            ASSET + " AND revision=current_revision AND collection IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(allowed)),),
        ):
            asset = as_asset(r)
            if eligible(asset, allowed):
                if verify:
                    verified_bytes(store, db, asset)
                records[r["asset_id"]] = asset
    names = {}
    counts = Counter()
    if records:
        with store.connect(index=True) as idx:
            if verify and not titles.valid(idx, records):
                raise Unavailable("invalid_title")
            for node in anchors(idx, records):
                counts[node.kind] += 1
                names[node.key] = node.label
    if generation(db) != start:
        raise Unavailable("catalog_changed")
    have = stored(store.root, names)
    pending = {k: v for k, v in names.items() if k not in have}
    return (
        start,
        pending,
        {
            "documents": counts["document"],
            "sections": counts["section"],
            "fields": counts["field"],
            "unique": len(names),
            "embedded": len(have),
            "pending": len(pending),
        },
    )


def status(store, runtime):
    settings = runtime.settings
    output = {
        "enabled": settings.enabled,
        "collections": sorted(settings.collections),
        "embedding": {"model": EMBEDDING, "enabled": settings.embedding, "dimensions": DIMENSIONS},
        "judge": {"model": JUDGE, "enabled": settings.judge},
        "titles": dict.fromkeys(
            ["documents", "sections", "fields", "unique", "embedded", "pending"], 0
        ),
        "usage": {},
        "state": "disabled",
    }
    try:
        output["usage"] = runtime.usage.today()
        with store.connect() as db:
            _, _, output["titles"] = scan(store, db, settings)
        if settings.enabled:
            settings.authorization()
            output["state"] = (
                "warming" if settings.embedding and output["titles"]["pending"] else "ready"
            )
            if runtime.cooling("systemone") or runtime.cooling("embeddings"):
                output["state"] = "degraded"
    except (Unavailable, sqlite3.Error, OSError):
        output["state"] = "degraded"
    return output


def refresh(store, runtime, *, max_batches=None):
    """Recheck eligibility before every bounded upload. Resume from completed batches."""
    settings = runtime.settings
    if not settings.embedding or not settings.enabled:
        raise Unavailable("disabled")
    with store.connect() as db:
        start, pending, counts = scan(store, db, settings, verify=True)

        def check_source():
            if start != generation(db):
                raise Unavailable("catalog_changed")

        keys = sorted(pending)
        count = 0
        for n in range(0, len(keys), BATCH):
            if max_batches is not None and count >= max_batches:
                break
            batch = keys[n : n + BATCH]
            check_source()
            values = runtime.encode([pending[key] for key in batch], before_send=check_source)
            # A changed or removed document never obtains a stale title binding.
            check_source()
            put(store.root, zip(batch, values, strict=True))
            counts["pending"] -= len(batch)
            counts["embedded"] += len(batch)
            count += 1
        return {**counts, "batches": count}


def maintain(store):
    """Process only changed titles; never couple original ingest or local parsing to a provider."""
    rt = Runtime(store.root, Settings.from_env())
    if not rt.settings.enabled or not rt.settings.embedding:
        rt.close()
        return
    last = None
    try:
        while True:
            try:
                with store.connect() as db:
                    seen = generation(db)
                if seen != last:
                    report = refresh(store, rt, max_batches=8)
                    if not report["pending"]:
                        last = seen
                    print(json.dumps(report), flush=True)
            except (Unavailable, sqlite3.Error, OSError):
                print("Title encoding paused; local retrieval remains available.", flush=True)
            time.sleep(30)
    finally:
        rt.close()


def lookup(root, nodes):
    """Read and validate only the requested title vectors, before encoding a query."""
    return stored(root, {a.key for a in nodes})


def similarity(root, nodes, query, *, lookup=None):
    # Even a preloaded mapping cannot expand the authorized node set.
    keys = {a.key for a in nodes}
    vectors = stored(root, keys) if lookup is None else lookup
    return {
        k: max(-1.0, min(1.0, sum(map(mul, query, vector))))
        for k, vector in vectors.items()
        if k in keys
    }
