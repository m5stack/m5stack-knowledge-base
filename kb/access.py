"""Explicit, independent scopes for metadata, excerpts, text, uploads and management."""

from __future__ import annotations

import json
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from . import pdf_text
from .db import Store, audit, canonical, check, digest, now, transaction, uid

Scope = Literal["search", "files.read", "text.read", "write", "admin.read", "admin.write"]
Collection = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}$")]
Short = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f]+$")]
# Old pilot manifests can be restored, but their generated answers are retired.
RETIRED = "support-guides"
READ = {
    "files.read": "files_collections",
    "search": "search_collections",
    "text.read": "text_collections",
}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False, allow_inf_nan=False)


def relative(path: str, *, root=False) -> str:
    path = unicodedata.normalize("NFC", path)
    if not path and root:
        return ""
    if (
        len(path.encode()) > 1000
        or re.search(r"[\\:\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", path)
        or any(p in {"", ".", ".."} or p.strip() != p or len(p.encode()) > 255 for p in path.split("/"))
    ):
        raise ValueError("invalid relative path")
    return path


class DocumentGrant(Model):
    collection: Collection
    doc_key: Short


class PrefixGrant(Model):
    collection: Collection
    prefix: Short

    @field_validator("prefix")
    @classmethod
    def normalize(cls, v):
        return relative(v.removesuffix("/")) + "/"


class Policy(Model):
    name: Short
    scopes: list[Scope]
    search_collections: list[Collection] = []
    files_collections: list[Collection] = []
    text_collections: list[Collection] = []
    write_collections: list[Collection] = []
    write_docs: list[DocumentGrant] = []
    write_prefixes: list[PrefixGrant] = []
    write_implies_read: Literal[False] = False
    expires_at: AwareDatetime | None = None

    def collections(self):
        return set(
            self.search_collections
            + self.files_collections
            + self.text_collections
            + self.write_collections
            + [g.collection for g in self.write_docs + self.write_prefixes]
        )


@dataclass(frozen=True)
class Identity:
    id: str
    version: int
    policy: Policy
    session_hash: str | None = None

    def require(self, scope: str):
        check(scope in self.policy.scopes, 403, "Scope required: " + scope)

    def allowed(self, scope: str) -> set[str]:
        return (
            set(getattr(self.policy, READ[scope])) - {pdf_text.COLLECTION, RETIRED}
            if scope in self.policy.scopes
            else set()
        )

    def restrict(self, scope: str, requested=None, filters=None):
        self.require(scope)
        allowed = self.allowed(scope)
        if requested is None:
            return sorted(allowed - {"daily-reports"})
        check(set(requested) <= allowed, 403, "Collection outside grant")
        if "daily-reports" in requested:
            filters = filters or {}
            check(
                filters.get("author") and isinstance(filters.get("doc_date"), str),
                400,
                "daily-reports requires author ID and an absolute doc_date",
            )
        return sorted(set(requested))

    def can_write(self, collection, key, path):
        p = self.policy
        return (
            collection != RETIRED
            and "write" in p.scopes
            and (
                collection in p.write_collections
                or any(g.collection == collection and g.doc_key == key for g in p.write_docs)
                or any(
                    g.collection == collection and path.startswith(g.prefix) for g in p.write_prefixes
                )
            )
        )

    def recheck(self, db):
        row = db.execute(
            """SELECT 1 FROM api_keys WHERE id=? AND version=? AND revoked_at IS NULL
                         AND (expires_at IS NULL OR expires_at>?)""",
            (self.id, self.version, now()),
        ).fetchone()
        if self.session_hash:
            row = (
                row
                and db.execute(
                    "SELECT 1 FROM sessions WHERE digest=? AND expires_at>?", (self.session_hash, now())
                ).fetchone()
            )
        check(row, 401, "Identity no longer active")


def issue(db, policy: Policy, *, actor: str) -> dict:
    collections = {r[0] for r in db.execute("SELECT id FROM collections")}
    check(
        policy.collections() <= collections - {pdf_text.COLLECTION, RETIRED}, 400, "Unknown collection"
    )
    expiry = (
        policy.expires_at.astimezone(UTC).isoformat(timespec="milliseconds")
        if policy.expires_at
        else None
    )
    check(not expiry or expiry > now(), 400, "Expiry must be in the future")
    raw = "kb_" + secrets.token_urlsafe(36)
    key_id = uid("k")
    policy_json = policy.model_dump(mode="json")
    db.execute(
        "INSERT INTO api_keys VALUES (?,?,?,?,1,?,?,NULL)",
        (key_id, raw[:10], digest(raw), canonical(policy_json), now(), expiry),
    )
    audit(db, actor, "key.issue:" + key_id, 201)
    return dict(policy_json, id=key_id, token=raw, prefix=raw[:10])


def bootstrap(store: Store, *, deliver=None):
    store.migrate()
    with store.connect() as db, transaction(db):
        check(
            not db.execute("SELECT 1 FROM settings WHERE k='initialized'").fetchone()
            and not db.execute("SELECT 1 FROM api_keys LIMIT 1").fetchone(),
            409,
            "Already initialized",
        )
        db.execute("INSERT INTO settings VALUES('initialized','1')")
        issued = issue(
            db, Policy(name="bootstrap", scopes=["admin.read", "admin.write"]), actor="local"
        )
        if deliver is not None:
            deliver(issued["token"])
        return issued


def identify(db, *, token=None, session=None) -> Identity:
    row = None
    session_hash = None
    if token:
        row = db.execute("SELECT * FROM api_keys WHERE digest=?", (digest(token),)).fetchone()
    elif session:
        session_hash = digest(session)
        row = db.execute(
            """SELECT k.* FROM sessions s JOIN api_keys k
                         ON k.id=s.key_id AND k.version=s.version WHERE s.digest=? AND s.expires_at>?""",
            (session_hash, now()),
        ).fetchone()
    check(
        row and not row["revoked_at"] and (not row["expires_at"] or row["expires_at"] > now()),
        401,
        "Valid identity required",
    )
    return Identity(row["id"], row["version"], Policy(**json.loads(row["policy"])), session_hash)


def login(db, identity: Identity):
    identity.recheck(db)
    raw = secrets.token_urlsafe(36)
    expiry = (datetime.now(UTC) + timedelta(hours=8)).isoformat(timespec="milliseconds")
    db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
    db.execute(
        "INSERT INTO sessions VALUES(?,?,?,?)", (digest(raw), identity.id, identity.version, expiry)
    )
    return raw


def revoke(db, actor, key_id, *, rotate=False):
    row = db.execute("SELECT * FROM api_keys WHERE id=? AND revoked_at IS NULL", (key_id,)).fetchone()
    check(row, 404, "No active key")
    db.execute("UPDATE api_keys SET revoked_at=?, version=version+1 WHERE id=?", (now(), key_id))
    db.execute("DELETE FROM sessions WHERE key_id=?", (key_id,))
    audit(db, actor, "key.revoke:" + key_id, 200)
    if rotate:
        return issue(db, Policy(**json.loads(row["policy"])), actor=actor)
    return {"id": key_id, "status": "revoked"}
