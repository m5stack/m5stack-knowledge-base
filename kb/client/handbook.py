"""Public handbook fields shared by search, file discovery and fixed reads."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError

from ..access import Short
from .fetch_original import ID, SHA, Failure

COLLECTION = "embedded-handbook"
STATUSES = ("confirmed", "review", "unreviewed")
ROLES = {
    "doc": "procedure",
    "feature": "test",
    "chip": "chip",
    "page": "reference",
    "manual": "manual",
    "image": "illustration",
}
ManualStatus = Literal["new", "reference", "pending", "mismatch", "review"]
AttachmentRole = Literal["manual", "illustration"]
Identifier = Annotated[str, Field(pattern=f"^{ID.pattern}$")]
Digest = Annotated[str, Field(pattern=f"^{SHA.pattern}$")]
Positive = Annotated[int, Field(gt=0)]


class _Public(BaseModel, strict=True, extra="ignore"):
    """Only project known fields. Never forward links, source paths or raw bindings."""


class _Pin(_Public):
    doc_id: Identifier
    asset_id: Identifier
    revision: Positive
    sha256: Digest
    title: Short


class _Attachment(_Pin):
    collection: Literal["embedded-handbook", "datasheets", "product-pdfs", "schematics"]
    role: AttachmentRole
    attachment_role: AttachmentRole
    target_role: Literal["manual", "component", "protocol", "illustration"]
    source_rev: str | None = Field(
        default=None, pattern=r"^(?:[a-f0-9]{40}(?:[a-f0-9]{24})?|[1-9][0-9]{0,18})$"
    )
    size_bytes: Positive
    distribution_notice: Literal["intranet_only"] | None = None
    alias: bool
    truncated: bool


class _Manual(_Public):
    title: Short
    status: ManualStatus
    same_file: bool = False


class _CatalogMatch(_Public):
    collection: Literal["datasheets"]
    role: Literal["component"]
    doc_id: Identifier
    asset_id: Identifier
    revision: Positive
    sha256: Digest
    filename: Short
    source_rev: str = Field(pattern=r"^[a-f0-9]{40}$")
    size_bytes: Positive
    distribution_notice: Literal["intranet_only"] | None = None
    match: Literal["model", "filename"]
    review_required: bool
    pages: Positive | None = None


class _Details(_Public):
    key: str = Field(pattern=r"^(doc|feature|chip|page|manual|image)-[a-f0-9]{24}$")
    status: Literal["published", "confirmed", "review", "unreviewed"]
    revision: Positive
    code: Short | None = None
    scope: Short | None = None
    truncated: bool = False
    test_id: str | None = Field(default=None, pattern=r"^test-[a-f0-9]{24}$")
    seq: Positive | None = None
    important: bool | None = None
    attachments: list[_Attachment] = Field(default_factory=list, max_length=128)
    manuals: list[_Manual] = Field(default_factory=list, max_length=128)
    manual_status: ManualStatus | None = None
    catalog_matches: list[_CatalogMatch] = Field(default_factory=list, max_length=5)


class _Citation(_Pin):
    collection: Literal["embedded-handbook"]
    locale: Literal["zh_CN"]
    role: Short
    family: Short
    source_rev: Digest
    redacted: bool = False
    review_required: bool = False
    handbook: _Details


def fields(raw):
    try:
        row = _Citation.model_validate(raw)
    except ValidationError:
        raise Failure("invalid_response") from None
    info = row.handbook
    test = row.role == "test"
    point = info.test_id is not None
    if (
        ROLES[info.key.partition("-")[0]] != row.role
        or test != bool(info.code)
        or (test and info.status == "published")
        or (not test and (info.scope or info.status not in {"published", "review"}))
        or point != (info.seq is not None)
        or point != (info.important is not None)
        or (not test and point)
        or (info.truncated and row.role != "illustration")
        or ((info.status in {"review", "unreviewed"} or info.truncated) and not row.review_required)
    ):
        raise Failure("invalid_response")
    for file in info.attachments:
        # A handbook edition has a digest. Some older component and schematic
        # catalogs used a positive revision number before Git-backed imports.
        if file.collection == COLLECTION and not SHA.fullmatch(file.source_rev or ""):
            raise Failure("invalid_response")
        if (
            file.source_rev
            and len(file.source_rev) < 40
            and (file.collection not in {"datasheets", "schematics"} or int(file.source_rev) >= 2**63)
        ):
            raise Failure("invalid_response")
        if file.role != file.attachment_role or (
            file.collection == COLLECTION and file.target_role != file.role
        ):
            raise Failure("invalid_response")
        if file.attachment_role == "illustration":
            if file.collection != COLLECTION or file.alias:
                raise Failure("invalid_response")
        elif file.truncated or file.target_role == "illustration":
            raise Failure("invalid_response")
    statuses = {manual.status for manual in info.manuals}
    aggregate = (
        next(iter(statuses), None)
        if len(statuses) <= 1
        else ("new" if statuses == {"new", "reference"} else "review")
    )
    resolved = 0
    for manual in info.manuals:
        if manual.same_file:
            if not resolved or manual.status not in {"new", "reference"}:
                raise Failure("invalid_response")
        elif manual.status in {"new", "reference"}:
            resolved += 1
    pins = sum(f.attachment_role == "manual" for f in info.attachments)
    if info.manual_status != aggregate or resolved != pins:
        raise Failure("invalid_response")
    matches = info.catalog_matches
    if matches and (
        row.role != "chip"
        or row.redacted
        or info.status != "published"
        or aggregate not in (None, "pending")
        or info.attachments
        or len({m.sha256 for m in matches}) != len(matches)
        or len({m.asset_id for m in matches}) != len(matches)
        or any(
            not m.review_required
            or m.asset_id == row.asset_id
            or not m.filename.casefold().endswith(".pdf")
            or "/" in m.filename
            or "\\" in m.filename
            or (
                m.match == "filename"
                and m.filename.casefold() not in {x.title.casefold() for x in info.manuals}
            )
            for m in matches
        )
    ):
        raise Failure("invalid_response")
    return row.model_dump(exclude_unset=True, exclude_none=True)


def pin(cite):
    """Match the cited revision and test while rechecking attachment grants independently."""
    info = cite.get("handbook", {})
    return (
        cite.get("sha256"),
        cite.get("source_rev"),
        *(
            info.get(k)
            for k in ("key", "revision", "status", "code", "scope", "test_id", "seq", "important")
        ),
    )


def counts(raw):
    keys = ("total", *STATUSES, "important")
    if (
        not isinstance(raw, dict)
        or any(type(raw.get(k)) is not int or raw[k] < 0 for k in keys)
        or sum(raw[k] for k in STATUSES) != raw["total"]
        or raw["important"] > raw["total"]
    ):
        raise Failure("invalid_response")
    return {k: raw[k] for k in keys}
