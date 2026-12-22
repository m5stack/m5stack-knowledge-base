"""Authoritative manifest. Original bytes and the search database live separately."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, NamedTuple

from fastapi import HTTPException

from . import media_corrections
from .guide_review import GuideReview
from .pdf_previews import Library
from .pdf_review import Review

if TYPE_CHECKING:
    from .models import Runtime


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def uid(kind: str) -> str:
    return kind + "_" + secrets.token_hex(16)


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def check(condition, code: int, message: str):
    if not condition:
        raise HTTPException(code, message)


SCHEMA = """
CREATE TABLE settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE collections(
    id TEXT PRIMARY KEY, channel TEXT NOT NULL CHECK(channel IN ('sync','upload','rules')),
    show_path INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE api_keys(
    id TEXT PRIMARY KEY, prefix TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
    policy TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL,
    expires_at TEXT, revoked_at TEXT
);
CREATE TABLE sessions(
    digest TEXT PRIMARY KEY, key_id TEXT NOT NULL REFERENCES api_keys(id),
    version INTEGER NOT NULL, expires_at TEXT NOT NULL
);
CREATE TABLE documents(
    doc_id TEXT PRIMARY KEY, collection TEXT NOT NULL REFERENCES collections(id),
    doc_key TEXT NOT NULL, path TEXT NOT NULL, current_revision INTEGER NOT NULL,
    deleted_at TEXT, UNIQUE(collection,doc_key), UNIQUE(collection,path)
);
CREATE TABLE assets(
    asset_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    revision INTEGER NOT NULL, metadata TEXT NOT NULL, sha256 TEXT, size_bytes INTEGER,
    availability TEXT NOT NULL CHECK(availability IN ('available','reference_only','unavailable')),
    parse_status TEXT NOT NULL, created_at TEXT NOT NULL, indexed_version TEXT,
    UNIQUE(doc_id,revision)
);
CREATE INDEX asset_blob ON assets(sha256);
CREATE TABLE jobs(
    job_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    actor TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    error TEXT, claim TEXT
);
CREATE INDEX job_queue ON jobs(status,created_at);
CREATE INDEX job_asset ON jobs(asset_id);
CREATE TABLE snapshots(
    id TEXT PRIMARY KEY, source TEXT NOT NULL, collection TEXT NOT NULL REFERENCES collections(id),
    source_rev TEXT NOT NULL, connector TEXT NOT NULL, coverage TEXT NOT NULL,
    count INTEGER NOT NULL, complete INTEGER NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE audit(
    id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, result INTEGER NOT NULL, collection TEXT, doc_id TEXT, revision INTEGER,
    asset_id TEXT, job_id TEXT, size_bytes INTEGER, query_hash TEXT
);
CREATE TABLE incidents(
    sha256 TEXT PRIMARY KEY, detected_at TEXT NOT NULL, resolved_at TEXT
);
"""
INITIAL = {
    "products-docs": "sync",
    "schematics": "sync",
    "schematic-desc": "sync",
    "design-sources": "sync",
    "firmware": "sync",
    "datasheets": "sync",
    "uiflow2-docs": "sync",
    "progress": "upload",
    "daily-reports": "upload",
    "rules": "rules",
}


def busy(exc):
    """Match primary and extended SQLite lock codes without parsing messages."""
    return isinstance(exc, sqlite3.DatabaseError) and getattr(exc, "sqlite_errorcode", 0) & 0xFF in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


@dataclass(frozen=True)
class Store:
    root: Path
    max_bytes: int = 64 * 1024**2
    # Metadata only. Never retain identities, links, query rankings, snippets or file bytes.
    catalog: dict = field(default_factory=dict, repr=False, compare=False)
    catalog_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    models: Runtime | None = field(default=None, repr=False, compare=False)
    pdf_review: Review = field(default_factory=Review.from_env, repr=False, compare=False)
    guide_review: GuideReview = field(default_factory=GuideReview.from_env, repr=False, compare=False)
    pdf_previews: Library | None = field(default_factory=Library.from_env, repr=False, compare=False)

    def serving_asset(self, asset):
        """Use one policy view for discovery, indexing eligibility and direct access."""
        return media_corrections.project(self.guide_review.project(self.pdf_review.project(asset)))

    @classmethod
    def from_env(cls):
        return cls(
            Path(os.getenv("KB_HOME", ".kb")).expanduser().resolve(),
            int(os.getenv("KB_MAX_BYTES", "67108864")),
        )

    @contextmanager
    def connect(self, *, index=False, create=False):
        path = self.root / ("index.sqlite" if index else "manifest.sqlite")
        db = sqlite3.connect(
            path.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
            uri=True,
            isolation_level=None,
            timeout=15.0,
        )
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if create:
                db.execute("PRAGMA journal_mode=WAL")
            yield db
        finally:
            db.close()

    def migrate(self):
        check(
            not any((self.root / name).exists() for name in ("snapshot.sqlite", "backup.json")),
            409,
            "KB_HOME is a backup. Restore to an unused directory first",
        )
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in ("sources", "staging"):
            (self.root / name).mkdir(mode=0o700, exist_ok=True)
        with self.connect(create=True) as db, transaction(db):
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise RuntimeError("Manifest requires a newer application")
            if version == 0:
                for sql in SCHEMA.split(";"):
                    if sql.strip():
                        db.execute(sql)
                db.executemany("INSERT INTO collections(id,channel) VALUES(?,?)", INITIAL.items())
                db.executemany(
                    "INSERT INTO settings VALUES(?,?)",
                    [
                        ("catalog_generation", "0"),
                        ("index_generation", "0"),
                        ("cursor_secret", secrets.token_hex(32)),
                    ],
                )
                db.execute("PRAGMA user_version=1")


def setting(db, name):
    return db.execute("SELECT v FROM settings WHERE k=?", (name,)).fetchone()[0]


def advance(db, name="catalog_generation", *, collection=None):
    """Optionally identify a change confined to exactly one collection.

    Unscoped and older writers still invalidate the complete catalog.
    Both counters must be written in the transaction that changed the rows.
    """
    if collection is not None and not db.in_transaction:
        raise RuntimeError("Collection change outside transaction")
    changed = db.execute("UPDATE settings SET v=v+1 WHERE k=?", (name,))
    if collection is not None and changed.rowcount == 1:
        db.execute(
            """INSERT INTO settings(k,v) VALUES(?,1)
            ON CONFLICT(k) DO UPDATE SET v=v+1""",
            ("touch:" + collection,),
        )


class Generation(NamedTuple):
    catalog: int
    index: int


def generation(db):
    row = db.execute("""SELECT
        (SELECT v FROM settings WHERE k='catalog_generation'),
        (SELECT v FROM settings WHERE k='index_generation')""").fetchone()
    return Generation(int(row[0]), int(row[1]))


def _settle(db, last, used_index):
    # Workers publish one revision per commit. If two complete reads have
    # already raced commits, wait for a quiet interval before the last try.
    # No transaction, lock, delayed write or extra search/model attempt here.
    for _ in range(4):
        sleep(0.025)
        current = generation(db)
        if current.catalog == last.catalog and (not used_index or current.index == last.index):
            break
        last = current


def consistent_read(operation):
    """Retry only a changing read view. Never retry writes, 409s or obsolete cursors."""

    @wraps(operation)
    def perform(store, db, user, *args, **kwargs):
        for attempt in range(3):
            before = generation(db)
            result = operation(store, db, user, *args, **kwargs, snapshot=before)
            after = generation(db)
            user.recheck(db)
            # Direct catalog selection and download do not depend on the worker.
            used_index = "index_generation" in result or "trace" in result
            if before.catalog == after.catalog and (not used_index or before.index == after.index):
                return result
            if attempt == 1:
                _settle(db, after, used_index)
                user.recheck(db)
        raise HTTPException(409, "Results changed, repeat query")

    return perform


AUDIT_INSERT = """INSERT INTO audit(timestamp,actor,action,result,collection,doc_id,revision,
                   asset_id,job_id,size_bytes,query_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)"""


def audit_values(actor: str, action: str, result: int, **data):
    fields = ("collection", "doc_id", "revision", "asset_id", "job_id", "size_bytes", "query_hash")
    return (now(), actor, action, result, *(data.get(k) for k in fields))


def audit(db, actor: str, action: str, result: int, **data):
    db.execute(AUDIT_INSERT, audit_values(actor, action, result, **data))
