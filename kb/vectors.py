"""Rebuildable cache of title vectors, separate from both the originals and the FTS index."""

from __future__ import annotations

import hashlib
import json
import math
import platform
import sqlite3
import struct
import sys
import time
from collections import Counter
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from operator import mul

from fastapi import HTTPException

from . import knowledge, review_policy, titles
from .db import generation
from .models import (
    BATCH,
    DIMENSIONS,
    EMBEDDING,
    INPUT_VERSION,
    JUDGE,
    Runtime,
    Settings,
    Unavailable,
    model_slot,
    public_asset,
)
from .originals import ASSET, as_asset, verified_bytes

SIGNATURE = f"{EMBEDDING}/{DIMENSIONS}/{INPUT_VERSION}"
PACK = struct.Struct(f"<{DIMENSIONS}f")
# The measured Linux x86-64 build spends more time in hypot than in a dot
# product. Other runtimes can have a substantially faster native hypot.
_SQUARED_NORM_FIRST = (
    sys.platform == "linux" and sys.version_info[:2] == (3, 12) and platform.machine() == "x86_64"
)
_SCHEMA = """CREATE TABLE IF NOT EXISTS vectors(
    signature TEXT NOT NULL, text_hash TEXT NOT NULL, data BLOB NOT NULL,
    checksum TEXT NOT NULL, PRIMARY KEY(signature,text_hash)
) WITHOUT ROWID"""


def checksum(key, data):
    return hashlib.sha256((SIGNATURE + "/" + key).encode() + data).hexdigest()


def read_vector(row, *, cache=True):
    return _read(row, _decode if cache else _unpack)


def _read(row, decode):
    key, data, expected = row
    if not isinstance(data, bytes) or len(data) != PACK.size:
        return None
    if not isinstance(expected, str) or len(expected) != 64:
        return None
    return decode(key, data, expected)


def _unpack(key, data, expected):
    # Only cache a derived vector, never the requesting scope or a search.
    # Replacing either bytes or checksum forces validation again.
    if checksum(key, data) != expected:
        return None
    vector = PACK.unpack(data)
    # Binary32 squares fit exactly in binary64. The relative summation error
    # for 768 terms is below 1e-12, well inside the ~1e-4 gap to either squared
    # cutoff. Keep the original check for both edges and non-finite inputs.
    if _SQUARED_NORM_FIRST and 0.9999 < sum(map(mul, vector, vector)) < 1.0001:
        return vector
    if not 0.9999 < math.hypot(*vector) < 1.0001:
        return None
    return vector


_SMALL = 512
_decode = lru_cache(maxsize=_SMALL)(_unpack)


@lru_cache(maxsize=16_384)
def _checked_bytes(key, data, expected):
    # Reuse verified immutable payloads (at most 48 MiB), never a list of
    # accessible titles. A changed row must pass the original checks again.
    return data if _unpack(key, data, expected) is not None else None


class _Packed(Mapping):
    """Retain bytes during query encoding and decode just the row being scored."""

    def __init__(self, rows):
        self._rows = {r[0]: data for r in rows if (data := _read(r, _checked_bytes)) is not None}

    def __getitem__(self, key):
        return PACK.unpack(self._rows[key])

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


def _rows(root, keys):
    path = root / "title_vectors.sqlite"
    if not keys or not path.exists():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        yield from db.execute(
            """SELECT text_hash,data,checksum FROM vectors WHERE signature=?
               AND text_hash IN (SELECT value FROM json_each(?))""",
            (SIGNATURE, json.dumps(sorted(keys))),
        )


def stored(root, keys):
    return {r[0]: v for r in _rows(root, keys) if (v := read_vector(r)) is not None}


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
    return set(settings.collections).difference(
        {"internal-docs", "docs-center", "product-languages", "pdf-extractions", "embedded-handbook"}
    ) & {r[0] for r in db.execute("SELECT id FROM collections WHERE channel='sync'")}


def eligible(a, allowed):
    return (
        a["collection"] in allowed
        and public_asset(a)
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
    records = set()
    if allowed:
        for r in db.execute(
            ASSET + " AND revision=current_revision AND collection IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(allowed)),),
        ):
            asset = store.serving_asset(as_asset(r))
            if eligible(asset, allowed):
                if verify:
                    verified_bytes(store, db, asset)
                records.add(r["asset_id"])
    names = {}
    counts = Counter()
    if records:
        with store.connect(index=True) as idx:
            # Validate and enumerate the same read snapshot. SQLite can
            # return malformed types from a damaged derived database.
            idx.execute("BEGIN")
            try:
                if not titles.valid(idx, records):
                    raise Unavailable("invalid_title")
                for node in anchors(idx, records):
                    counts[node.kind] += 1
                    names[node.key] = node.label
            except (TypeError, ValueError, AttributeError):
                raise Unavailable("invalid_title") from None
    # A full scan needs only the missing labels. Keep one decoded vector at
    # a time and leave the hot interactive cache undisturbed.
    unique = len(names)
    for row in _rows(store.root, names):
        if read_vector(row, cache=False) is not None:
            names.pop(row[0])
    if generation(db) != start:
        raise Unavailable("catalog_changed")
    pending = names
    return (
        start,
        pending,
        {
            "documents": counts["document"],
            "sections": counts["section"],
            "fields": counts["field"],
            "unique": unique,
            "embedded": unique - len(pending),
            "pending": len(pending),
        },
    )


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not info.st_size and path.name.endswith("-wal"):
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _revision(store, db):
    """Observe derived-file damage or replacement even without a manifest update."""

    def files(name):
        return _stamp(store.root / name), _stamp(store.root / (name + "-wal"))

    return generation(db), files("index.sqlite"), files("title_vectors.sqlite")


def _counts(store, runtime):
    # Cache only this runtime's aggregate counts. Neither authentication nor
    # decisions to send titles ever consult this cache.
    with runtime.title_status_lock, store.connect() as db:
        version = _revision(store, db)
        cached = runtime.title_status
        if cached and cached[0] == version:
            if cached[1] is None:
                raise Unavailable("invalid_title")
            return cached[1].copy()
        try:
            _, _, counts = scan(store, db, runtime.settings)
        except Unavailable as exc:
            if str(exc) == "invalid_title":
                runtime.title_status = (version, None)
            raise
        current = _revision(store, db)
        if current[:2] != version[:2]:
            raise Unavailable("catalog_changed")
        # A batch completing during status is normal. The vector read was
        # consistent, but don't reuse that count for the following request.
        if current == version:
            runtime.title_status = (version, counts.copy())
        return counts


def status(store, runtime):
    settings = runtime.settings
    output = {
        "enabled": settings.enabled,
        "gateway": runtime.gateway() if settings.enabled else None,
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
        output["titles"] = _counts(store, runtime)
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
    with model_slot(store.root, "title-refresh"), store.connect() as db:
        start, pending, counts = scan(store, db, settings, verify=True)
        # A worker may outlive its launch configuration. Verify after taking
        # the catalog generation, then guard every outgoing batch with it.
        review_policy.require(store)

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
                    seen = _revision(store, db)
                if seen != last:
                    report = refresh(store, rt, max_batches=8)
                    if not report["pending"]:
                        # Changes to the cache during a rebuild are normal.
                        # Keep the starting catalog stamp so a concurrent
                        # source update schedules another pass.
                        with store.connect() as db:
                            _, _, cache = _revision(store, db)
                        last = (*seen[:2], cache)
                    print(json.dumps(report), flush=True)
            except (Unavailable, sqlite3.Error, OSError, HTTPException):
                print("Title encoding paused; local retrieval remains available.", flush=True)
            time.sleep(30)
    finally:
        rt.close()


def lookup(root, nodes):
    """Read and validate only the requested title vectors, before encoding a query."""
    return _lookup(root, {a.key for a in nodes})


def _lookup(root, keys):
    if len(keys) <= _SMALL:
        return stored(root, keys)
    return _Packed(_rows(root, keys))


def similarity(root, nodes, query, *, lookup=None):
    # Even a preloaded mapping cannot expand the authorized node set.
    keys = {a.key for a in nodes}
    vectors = _lookup(root, keys) if lookup is None else lookup
    return {k: max(-1.0, min(1.0, sum(map(mul, query, vectors[k])))) for k in vectors if k in keys}
