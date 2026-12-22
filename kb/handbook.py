"""Serving a reviewed, local-only copy of the embedded development handbook."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .access import Model, Short
from .center import HANDBOOK
from .db import check

Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Token = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,150}$")]
Key = Annotated[str, Field(pattern=r"^(doc|feature|chip|page|manual|image)-[0-9a-f]{24}$")]
Positive = Annotated[int, Field(ge=1, le=2**31 - 1, strict=True)]
Status = Literal["confirmed", "review", "unreviewed"]
Role = Literal["procedure", "test", "chip", "reference", "manual", "illustration"]
ROLES = {
    "doc": "procedure",
    "feature": "test",
    "chip": "chip",
    "page": "reference",
    "manual": "manual",
    "image": "illustration",
}
PDF_COLLECTIONS = frozenset({"product-pdfs", "datasheets", "schematics"})
MANUAL_ROLES = ("manual", "component", "protocol")


class Criteria(Model):
    """Filters on one source test at a time, never on arbitrary product facts."""

    status: Status | None = None
    important: bool | None = Field(default=None, strict=True)


class TestPoint(Model):
    test_id: str = Field(pattern=r"^test-[0-9a-f]{24}$")
    seq: Positive
    anchor: Token
    revision: Positive
    important: bool = Field(strict=True)
    line_start: Positive
    line_end: Positive


class Binding(Model):
    """A reference is separate from its target. Never copy credentials or remote URLs."""

    key: str = Field(pattern=r"^(manual|image)-[0-9a-f]{24}$")
    title: Short
    action: Literal["reference", "new", "pending", "mismatch", "review"]
    source_sha256: Hash | None = None
    sha256: Hash | None = None

    @model_validator(mode="after")
    def pinned(self):
        if self.action in {"new", "reference"}:
            if not self.source_sha256 or not self.sha256:
                raise ValueError("Expected both attachment digests")
            if self.action == "new" and self.source_sha256 != self.sha256:
                raise ValueError("An original must match its source")
        elif self.source_sha256 or self.sha256:
            raise ValueError("An unresolved reference cannot target an original")
        if self.key.startswith("image-") and (
            self.action not in {"new", "reference"} or self.source_sha256 != self.sha256
        ):
            raise ValueError("Images must match the approved bytes")
        return self


class Provenance(Model):
    key: Key
    route: str = Field(pattern=r"^/(?:[a-zA-Z0-9_-]+/)*$", max_length=512)
    anchor: Token | None = None
    status: Literal["published", "confirmed", "review", "unreviewed"]
    revision: Positive
    code: Short | None = None
    scope: Short | None = None
    truncated: bool = Field(default=False, strict=True)
    tests: list[TestPoint] = Field(default_factory=list, max_length=512)
    bindings: list[Binding] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def consistency(self):
        kind = self.key.partition("-")[0]
        if kind == "feature":
            if not self.tests or self.status == "published" or not self.code:
                raise ValueError("Incomplete test group")
        elif self.tests or self.code or self.scope or self.status not in ("review", "published"):
            raise ValueError("Unexpected test fields")
        if kind in {"image", "manual"} and self.bindings:
            raise ValueError("A binary cannot own other assets")
        if self.truncated and kind != "image":
            raise ValueError("Unexpected image warning")
        for field in ("test_id", "anchor"):
            if len({getattr(t, field) for t in self.tests}) != len(self.tests):
                raise ValueError("Duplicate test")
        previous = 0
        for t in self.tests:
            if t.line_start <= previous or t.line_end != t.line_start + 2 + int(t.important):
                raise ValueError("Invalid or overlapping test span")
            previous = t.line_end
        if len({x.key for x in self.bindings}) != len(self.bindings):
            raise ValueError("Duplicate attachment binding")
        return self


def validate(collection, m):
    info = m.handbook
    check(
        collection == m.source == m.repo == HANDBOOK
        and info
        and m.role == ROLES[info.key.partition("-")[0]]
        and m.title
        and m.locale == "zh_CN"
        and m.family
        and re.fullmatch(r"[0-9a-f]{64}", m.source_rev or "")
        and m.path_in_repo == m.path
        and not (
            m.sku
            or m.product
            or m.related_products
            or m.evidence_path
            or m.evidence_collection
            or m.evidence_sha256
            or m.author_id
            or m.source_review
            or m.product_sources
            or m.drawing_sources
            or m.protocol_sources
            or m.commit
        ),
        400,
        "Expected reviewed handbook metadata",
    )
    media = m.media
    if m.role not in ("manual", "illustration"):
        check(
            not media and m.kind == "document" and m.path == f"{m.role}/{info.key}.md",
            400,
            "Expected a handbook page",
        )
        return
    check(
        media
        and media.role == m.role
        and m.path == f"{m.role}/{info.key}/{media.filename}"
        and re.fullmatch(r"[\w.-]{1,196}", media.filename, re.ASCII)
        and not (
            media.language_proof
            or media.context
            or media.grouped
            or media.legacy
            or media.ocr_pages
            or m.original_sha256
        ),
        400,
        "Unexpected handbook attachment",
    )
    if m.role == "illustration":
        ok = (
            m.kind == "image"
            and media.method == "image"
            and media.width
            and media.height
            and not media.pages
            and not media.text_sha256
            and m.path.endswith(".png")
        )
    else:
        ok = (
            m.kind == "datasheet"
            and media.method in {"text", "empty", "restricted"}
            and media.pages
            and not media.width
            and not media.height
            and m.path.lower().endswith(".pdf")
            and bool(media.text_sha256) == (media.method == "text")
        )
    check(ok, 400, "Unexpected handbook media")


def counts(rows):
    totals = Counter(total=0, confirmed=0, review=0, unreviewed=0, important=0)
    for row in rows:
        info = row.get("handbook") or {}
        if points := info.get("tests"):
            totals[info["status"]] += len(points)
            totals["total"] += len(points)
            totals["important"] += sum(p["important"] for p in points)
    return dict(totals)


def _url(info, anchor):
    from .handbook_source import _origin

    try:
        origin = _origin(os.getenv("KB_HANDBOOK_ORIGIN", ""))
    except ValueError:
        return None
    return origin + info["route"] + ("#" + anchor if anchor else "")


def claimed_manuals(db, sha=None):
    """Protect current originals and recognized re-exports from a later PDF import.

    External targets are deliberately absent. Updating their own metadata
    must remain possible while handbook pages still link to them.
    """
    query = """SELECT a.sha256, a.metadata
               FROM documents d JOIN assets a
               ON d.doc_id=a.doc_id AND a.revision=d.current_revision
               JOIN collections c ON d.collection=c.id
               WHERE d.collection=? AND c.channel='sync' AND d.deleted_at IS NULL"""
    params = [HANDBOOK]
    if sha is not None:
        # Use the substring only as a prefilter on canonical stored metadata.
        query += " AND (a.sha256=? OR instr(a.metadata,?)>0)"
        params.extend([sha, sha])
    claims = {}
    for digest, metadata in db.execute(query, params):
        row = json.loads(metadata)
        if row.get("role") == "manual" and digest:
            claims[digest] = "handbook_original"
        for link in (row.get("handbook") or {}).get("bindings", ()):
            if (
                link["key"].startswith("manual-")
                and link["action"] == "reference"
                and link["source_sha256"] != link["sha256"]
            ):
                claims[link["source_sha256"]] = "handbook_reexport"
    return claims


def target_rows(db, sha):
    from .originals import ASSET, as_asset

    for row in db.execute(
        ASSET
        + """
        AND a.sha256=? AND a.revision=d.current_revision AND a.availability='available'
        AND d.collection IN (SELECT id FROM collections WHERE channel='sync')
        ORDER BY d.collection,d.doc_key""",
        (sha,),
    ):
        if row["collection"] in PDF_COLLECTIONS or row["collection"] == HANDBOOK:
            yield as_asset(row)


def _attachment(store, db, user, binding):
    from .originals import blob_path

    allowed = user.allowed("files.read")
    if not (allowed and binding.get("sha256")):
        return
    image = binding["key"].startswith("image-")
    for raw in target_rows(db, binding["sha256"]):
        if raw["collection"] not in allowed or raw["ext"] != ("png" if image else "pdf"):
            continue
        if (
            raw["collection"] == HANDBOOK
            and binding["action"] == "new"
            and raw["handbook"]["key"] != binding["key"]
        ):
            continue
        candidate = store.serving_asset(raw)
        roles = ("illustration",) if image else MANUAL_ROLES
        if candidate["availability"] != "available" or candidate.get("role") not in roles:
            continue
        path = blob_path(store, candidate["sha256"])
        try:
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != candidate["size_bytes"]
            ):
                continue
        except OSError:
            continue
        pinned = {
            k: candidate[k]
            for k in (
                "collection",
                "doc_id",
                "asset_id",
                "revision",
                "sha256",
                "size_bytes",
                "source_rev",
                "distribution_notice",
            )
            if k in candidate
        }
        return dict(
            pinned,
            title=candidate.get("title") or candidate["filename"],
            target_role=candidate["role"],
            role="illustration" if image else "manual",
            attachment_role="illustration" if image else "manual",
            alias=binding["sha256"] != binding["source_sha256"],
            truncated=bool(candidate.get("handbook", {}).get("truncated")),
        )


def details(store, db, user, asset, *, show_path, point=None):
    """Expose a single test and its source status. Resolve every file grant independently."""
    info = asset["handbook"]
    public = {
        k: info[k] for k in ("key", "status", "revision", "code", "scope", "truncated") if k in info
    }
    fields = {k: asset[k] for k in ("role", "title", "family", "locale")}
    fields["handbook"] = public
    anchor = info.get("anchor")
    if point:
        anchor = point["anchor"]
        public.update({k: point[k] for k in ("test_id", "seq", "important", "revision")})
    if info["status"] in ("review", "unreviewed") or info.get("truncated"):
        fields["review_required"] = True
    if asset.get("original_sha256"):
        fields["redacted"] = True
    elif show_path and (url := _url(info, anchor)):
        fields["source_url"] = url
    files = []
    seen = set()
    manuals = []
    for binding in info["bindings"]:
        target = _attachment(store, db, user, binding)
        duplicate = target and target["sha256"] in seen
        if target and not duplicate:
            files.append(target)
            seen.add(target["sha256"])
        if binding["key"].startswith("manual-"):
            status = binding["action"]
            if binding.get("sha256") and not target:
                status = "review"
            entry = {"title": binding["title"], "status": status}
            if duplicate:
                entry["same_file"] = True
            manuals.append(entry)
    if files:
        public["attachments"] = files
    if manuals:
        public["manuals"] = manuals
        statuses = {m["status"] for m in manuals}
        public["manual_status"] = (
            next(iter(statuses))
            if len(statuses) == 1
            else ("new" if statuses == {"new", "reference"} else "review")
        )
    return fields
