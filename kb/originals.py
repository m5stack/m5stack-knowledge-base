"""Publish an immutable original before advancing its manifest pointer."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import stat
import tempfile
import time
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictInt, TypeAdapter

from . import pdf_text
from .access import Collection, Identity, Model, Short, relative
from .center import CENTER, DIRECTORIES, HANDBOOK, LANGUAGE_NOTICES, LANGUAGES
from .db import Store, advance, audit, canonical, check, digest, now, transaction, uid
from .handbook import Provenance, claimed_manuals
from .handbook import validate as validate_handbook

Kind = Literal[
    "document", "schematic_pdf", "design_source", "source_code", "firmware", "datasheet", "image"
]
TEXT_TYPES = frozenset(
    [
        "md",
        "mdx",
        "txt",
        "csv",
        "rst",
        "json",
        "yaml",
        "yml",
        "c",
        "cc",
        "cpp",
        "cxx",
        "dart",
        "h",
        "hpp",
        "py",
        "m5f2",
        "js",
        "ts",
        "rs",
        "ino",
        "go",
        "java",
        "sh",
        "xml",
        "dxf",
        "kicad_pcb",
        "kicad_sch",
        "kicad_mod",
    ]
)
BINARY_TYPES = frozenset(
    [
        "pdf",
        "zip",
        "tar",
        "gz",
        "tgz",
        "7z",
        "bin",
        "uf2",
        "hex",
        "stl",
        "obj",
        "step",
        "stp",
        "iges",
        "x_t",
        "dwg",
        "brd",
        "sch",
        "pcbdoc",
        "schdoc",
        "prjpcb",
        "png",
        "jpg",
        "jpeg",
        "webp",
        "gif",
        "bmp",
        "docx",
        "xlsx",
        "pptx",
    ]
)
PARSED = {"md", "txt", "rst", "pdf"}


def indexable(collection, path, media=None):
    from .evidence_sources import CODE

    # This private backing store includes exact Markdown evidence. It must
    # never generate searchable product pages, including during restore.
    if collection == pdf_text.COLLECTION or (
        collection == "licenses" and path.startswith("public-code/")
    ):
        return False
    if media:
        return bool(media.get("text_sha256"))
    ext = extension(path)
    return (
        ext in PARSED
        or (collection in CODE and ext in {"c", "cc", "cpp", "dart", "h", "hpp", "py", "ino", "json"})
        or (collection == CENTER and path in DIRECTORIES)
        or (collection == "uiflow2-docs" and ext == "py")
    )


class LicenseRef(Model):
    """One pinned record in the independently granted licenses collection."""

    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SchematicSource(Model):
    """Sheet references in a derived description, never a download grant."""

    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    role: Literal["pdf", "image"]
    pages: list[StrictInt] = Field(min_length=1, max_length=pdf_text.MAX_PAGES)


class ProductSource(Model):
    """One product's explicit link to a shared component manual."""

    product: Short
    sku: Short
    evidence_path: str
    evidence_line: int = Field(ge=1, strict=True)
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_source_rev: Short | None = None


class LanguageProof(Model):
    """Location within a separately synchronized, non-searchable product page."""

    purpose: Literal["packaging_reference", "timing_diagram"]
    column: int = Field(ge=1, strict=True)
    line_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Media(Model):
    """Connector-only provenance for the bytes behind an inline link."""

    filename: Short
    role: Short
    link_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    language_proof: LanguageProof | None = None
    legacy: bool = False
    grouped: bool = False
    context: Literal["comparison", "illustrated_manual", "protocol_section"] | None = None
    validation: Short | None = None
    label: Short | None = None
    method: Literal["image", "text", "mixed", "ocr", "restricted", "empty", "unreadable"]
    width: int | None = Field(default=None, ge=1, strict=True)
    height: int | None = Field(default=None, ge=1, strict=True)
    pages: int | None = Field(default=None, ge=1, le=pdf_text.MAX_PAGES, strict=True)
    ocr_pages: list[int] = Field(default_factory=list, max_length=pdf_text.MAX_PAGES, strict=True)
    text_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def extraction(db, original, digest):
    return db.execute(
        """SELECT a.sha256,a.size_bytes,a.availability FROM assets a JOIN documents d USING(doc_id)
           JOIN collections c ON c.id=d.collection
           WHERE d.collection=? AND c.channel='sync' AND d.doc_key=? AND d.deleted_at IS NULL
             AND a.sha256=? AND a.availability='available'
             AND json_extract(a.metadata,'$.path')=? LIMIT 1""",
        (pdf_text.COLLECTION, "pdf-" + original, digest, original + ".json.gz"),
    ).fetchone()


def language_page(db, item, *, historical=False):
    """Publication requires the current proof. Old bookmarks retain their own pinned revision."""
    return db.execute(
        """SELECT a.sha256,a.size_bytes,json_extract(a.metadata,'$.locale') locale
           FROM assets a JOIN documents d USING(doc_id) JOIN collections c ON c.id=d.collection
           WHERE d.collection=? AND c.channel='sync' AND d.doc_key=? AND d.path=?
             AND d.deleted_at IS NULL AND (a.revision=d.current_revision OR ?)
             AND a.sha256=? AND a.availability='available'
             AND json_extract(a.metadata,'$.role')='language-proof'
             AND json_extract(a.metadata,'$.source')='product-media'
             AND json_extract(a.metadata,'$.source_rev')=?
             AND json_extract(a.metadata,'$.product')=? AND json_extract(a.metadata,'$.sku')=?""",
        (
            pdf_text.COLLECTION,
            "language-" + digest(item["evidence_path"]),
            item["evidence_path"],
            historical,
            item["evidence_sha256"],
            item["evidence_source_rev"],
            item["product"],
            item["sku"],
        ),
    ).fetchone()


class Metadata(Model):
    path: str
    title: Short | None = None
    kind: Kind = "document"
    media: Media | None = None
    handbook: Provenance | None = None
    source_review: Short | None = None
    drawing_sources: list[ProductSource] | None = Field(default=None, min_length=2, max_length=100)
    schematic_sources: list[SchematicSource] | None = Field(default=None, min_length=1, max_length=100)
    schematic_skus: list[Short] | None = Field(default=None, min_length=1, max_length=100)
    schematic_notice: Literal["intranet_only"] | None = None
    role: Short | None = None
    subject: Short | None = None
    product: Short | None = None
    sku: Short | None = None
    series: Short | None = None
    family: Short | None = None
    is_current: bool | None = None
    aliases: list[Short] = Field(default_factory=list, max_length=50)
    related_products: list[Short] = Field(default_factory=list, max_length=100)
    hardware_version: Short | None = None
    version: Short | None = None
    locale: Short | None = None
    author_id: Short | None = None
    doc_date: date | None = None
    report_date: date | None = None
    repo: Short | None = None
    commit: str | None = Field(default=None, pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")
    path_in_repo: str | None = None
    source: Short = "upload"
    source_rev: Short | None = None
    original_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    language_notices: list[Short] | None = Field(default=None, min_length=1, max_length=16)
    language_parent_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    evidence_collection: Collection | None = None
    evidence_line: int | None = Field(default=None, ge=1)
    evidence_path: str | None = None
    evidence_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    evidence_source_rev: Short | None = None
    license_ref: LicenseRef | None = None
    attribution_ref: LicenseRef | None = None
    protocol_sources: list[ProductSource] | None = Field(default=None, min_length=2, max_length=100)
    product_sources: list[ProductSource] | None = Field(default=None, min_length=2, max_length=100)


def _shared_manual(collection, m):
    """Require a one-to-one mapping before any product or SKU can select a link."""
    check(
        collection == "datasheets"
        and m.kind == "datasheet"
        and m.role == "component"
        and m.subject
        and m.subject.strip() == m.subject
        and m.source_rev
        and not (m.product or m.sku or m.aliases)
        and not (m.evidence_path or m.evidence_line or m.evidence_sha256 or m.evidence_collection),
        400,
        "Expected one shared manual without a default product or citation",
    )
    names, codes, paths = set(), set(), set()
    for source in m.product_sources:
        source.evidence_path = relative(source.evidence_path)
        for text, seen in ((source.product, names), (source.sku, codes), (source.evidence_path, paths)):
            key = " ".join(unicodedata.normalize("NFKC", text).casefold().replace("‐", "-").split())
            check(
                key and text == text.strip() and key not in seen,
                400,
                "Duplicate or invalid product source",
            )
            seen.add(key)
        check("/" not in source.sku, 400, "Expected one SKU for each product source")
        check(not source.evidence_source_rev or m.media, 400, "Unexpected source revision")
    check(
        names.isdisjoint(codes)
        and sorted(m.related_products) == sorted(source.product for source in m.product_sources),
        400,
        "Shared manual products do not match their sources",
    )


def metadata(collection, key, values):
    if collection == "daily-reports":
        when = values.get("report_date")
        check(
            isinstance(when, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", when),
            400,
            "Use YYYY-MM-DD for report_date",
        )
    m = Metadata.model_validate(values)
    m.path = relative(m.path)
    if (
        m.schematic_sources
        or m.schematic_skus
        or m.schematic_notice
        or m.role == "schematic-description"
    ):
        from .catalog import _skus

        sources = m.schematic_sources or []
        skus = m.schematic_skus or []
        check(
            collection == "schematic-desc"
            and m.role == "schematic-description"
            and m.source == "M5Stack schematic-desc"
            and m.kind == "document"
            and m.path.endswith(".md")
            and m.product
            and m.sku
            and m.evidence_collection == "products-docs"
            and m.evidence_source_rev
            and m.evidence_sha256
            and skus
            and len(set(skus)) == len(skus)
            and set(skus) <= {s for s in _skus({"sku": m.sku}) if "/" not in s and ":" not in s}
            and sources
            and (not m.schematic_notice or any(s.role == "pdf" for s in sources))
            and len({s.sha256[:12] for s in sources}) == len(sources)
            and all(
                s.pages == sorted(set(s.pages))
                and all(0 < p <= pdf_text.MAX_PAGES for p in s.pages)
                and (s.role != "image" or s.pages == [1])
                for s in sources
            ),
            400,
            "Expected pinned product, explicit drawing editions and unambiguous sheet references",
        )
    if m.original_sha256:
        check(
            collection in {CENTER, "internal-docs", LANGUAGES, HANDBOOK} and m.source == collection,
            400,
            "Only documentation copies can be redacted",
        )
    if (
        collection == LANGUAGES
        or m.source == LANGUAGES
        or m.language_notices
        or m.language_parent_sha256
        or m.role == "product_reference"
    ):
        notices = m.language_notices or []
        check(
            collection == m.source == LANGUAGES
            and m.repo == "nuxt-m5-docs"
            and m.kind == "document"
            and m.role == "product_reference"
            and m.family == "product"
            and m.locale in {"en", "ja"}
            and m.path.startswith(m.locale + "/")
            and m.path.endswith(".md")
            and m.path_in_repo == "static/" + m.path
            and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", m.source_rev or "")
            and m.product
            and m.series
            and m.sku
            and m.title
            and not (m.subject or m.media or m.evidence_path or m.author_id)
            and len(set(notices)) == len(notices)
            and set(notices) <= LANGUAGE_NOTICES
            and ("redacted" in notices) == bool(m.original_sha256),
            400,
            "Expected a localized product reference",
        )
    if collection == "internal-docs" or m.source == "internal-docs":
        check(
            collection == m.source == m.repo == "internal-docs"
            and m.kind == "document"
            and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", m.source_rev or "")
            and m.path.lower().endswith(".md")
            and not any(c in m.path for c in "?#%")
            and m.path_in_repo == "doc/" + m.path
            and m.locale == "zh_CN"
            and m.role in {"service", "tutorial", "reference", "guide", "example"}
            and m.title
            and m.family == (m.path.partition("/")[0] if "/" in m.path else "综合")
            and not (m.product or m.subject or m.sku or m.related_products),
            400,
            "Expected an internal documentation record",
        )
    if collection == CENTER:
        directory = DIRECTORIES.get(m.path)
        check(
            m.kind == "document"
            and m.source == "docs-center"
            and m.source_rev
            and (
                ((m.locale, m.family) == directory[:2])
                if directory
                else (
                    m.path.endswith(".md")
                    and m.locale in {"zh_CN", "en", "ja"}
                    and m.path.startswith(m.locale + "/")
                )
            )
            and m.path_in_repo == "static/" + m.path
            and m.role in {"service", "tutorial", "reference", "guide", "example"}
            and m.title
            and m.family
            and not (m.product or m.subject or m.sku),
            400,
            "Expected a localized documentation center record",
        )
    if m.path_in_repo:
        m.path_in_repo = relative(m.path_in_repo)
    if m.evidence_path:
        m.evidence_path = relative(m.evidence_path)
    if m.evidence_sha256:
        check(
            m.evidence_path and m.source_rev and m.evidence_line,
            400,
            "A source digest requires a path, line and revision",
        )
    if m.evidence_source_rev is not None:
        check(
            m.evidence_collection
            and m.evidence_sha256
            and m.evidence_source_rev.strip() == m.evidence_source_rev
            and not m.product_sources,
            400,
            "A separate evidence revision requires a pinned page in a named collection",
        )
        if m.kind == "design_source" and m.evidence_collection == "products-docs":
            check(m.product and m.sku, 400, "Expected the product name and SKU of the cited page")
    if m.license_ref:
        m.license_ref.path = relative(m.license_ref.path)
        check(
            collection != "licenses" and m.source_rev and m.role != "license",
            400,
            "A license reference requires an original with a source revision",
        )
    if m.attribution_ref:
        m.attribution_ref.path = relative(m.attribution_ref.path)
        check(
            m.license_ref is not None and m.attribution_ref.path != m.license_ref.path,
            400,
            "Attribution requires a separate license",
        )
    if m.product_sources:
        _shared_manual(collection, m)
    if m.source_review:
        check(
            collection == "datasheets"
            and m.kind == "datasheet"
            and m.source == "product-media"
            and m.evidence_sha256
            and not m.media
            and m.evidence_source_rev
            and m.source_review in {"mislabeled_report", "marked_nonpublic", "model_conflict"},
            400,
            "Expected an unverified supplier reference",
        )
    if m.drawing_sources:
        check(
            collection == "schematics"
            and m.kind == "schematic_pdf"
            and m.role == "base"
            and m.source == "product-media"
            and m.media
            and m.evidence_sha256
            and m.product
            and not (m.protocol_sources or m.product_sources)
            and {m.product, *m.related_products} == {s.product for s in m.drawing_sources}
            and len(m.drawing_sources) == len(set(m.related_products)) + 1,
            400,
            "Expected distinct drawing sources",
        )
        for s in m.drawing_sources:
            s.evidence_path = relative(s.evidence_path)
            check(s.evidence_source_rev, 400, "Expected a drawing source revision")
            if s.product == m.product:
                check(
                    all(
                        getattr(s, k) == getattr(m, k)
                        for k in (
                            "evidence_source_rev",
                            "evidence_path",
                            "evidence_line",
                            "evidence_sha256",
                        )
                    ),
                    400,
                    "Primary drawing citation mismatch",
                )
    if m.protocol_sources:
        check(
            collection == "product-protocols"
            and m.source == "product-media"
            and m.role == "protocol"
            and m.path.startswith("static/zh_CN/protocol/")
            and m.path.endswith(".md")
            and not (m.product_sources or m.evidence_path or m.sku or m.product)
            and set(m.related_products) == {p.product for p in m.protocol_sources},
            400,
            "Expected a protocol with pinned product pages",
        )
        for p in m.protocol_sources:
            p.evidence_path = relative(p.evidence_path)
            check(p.evidence_source_rev, 400, "Expected a protocol source revision")
    if collection == "daily-reports":
        check(
            m.report_date
            and m.author_id
            and m.author_id.strip() == m.author_id
            and key == f"report:{m.author_id}:{m.report_date}",
            400,
            "Use report:<author_id>:<report_date> and matching fields",
        )
        m.doc_date = m.report_date
    expected = {
        "schematics": "schematic_pdf",
        "schematic-desc": "document",
        "design-sources": "design_source",
        "firmware": "firmware",
        "datasheets": "datasheet",
        "products-docs": "document",
    }
    if collection.startswith("code:"):
        check(
            m.kind == "source_code" and m.repo == collection[5:] and m.commit and m.path_in_repo,
            400,
            "A code snapshot requires its repository, commit and path",
        )
    check(m.kind == expected.get(collection, m.kind), 400, "Incorrect collection for file type")
    ext = extension(m.path)
    if collection == pdf_text.COLLECTION and m.role == "language-proof":
        check(
            key == "language-" + digest(m.path)
            and m.kind == "document"
            and m.source == "product-media"
            and m.repo == "nuxt-m5-docs"
            and m.locale in {"en", "ja"}
            and m.path == m.path_in_repo
            and m.path.startswith(f"static/{m.locale}/")
            and ext == "md"
            and m.commit
            and m.commit == m.source_rev
            and m.product
            and m.sku
            and not m.media,
            400,
            "Invalid language evidence",
        )
    elif collection == pdf_text.COLLECTION:
        check(
            re.fullmatch(r"pdf-[0-9a-f]{64}", key)
            and m.path == key[4:] + ".json.gz"
            and m.source == pdf_text.COLLECTION
            and m.kind == "document"
            and m.role == "pdf-text",
            400,
            "Invalid extraction identity",
        )
    if collection == HANDBOOK or m.source == HANDBOOK or m.handbook:
        validate_handbook(collection, m)
    elif media := m.media:
        if media.language_proof or m.evidence_collection == pdf_text.COLLECTION:
            check(
                media.language_proof
                and m.evidence_collection == pdf_text.COLLECTION
                and m.evidence_source_rev == m.source_rev
                and m.product
                and m.sku
                and not (m.product_sources or m.drawing_sources or media.legacy or media.grouped)
                and (
                    (
                        media.language_proof.purpose == "packaging_reference"
                        and collection == "product-images"
                        and m.role == media.role == "gallery"
                    )
                    or (
                        media.language_proof.purpose == "timing_diagram"
                        and collection == "product-pdfs"
                        and m.role == media.role == "other"
                    )
                ),
                400,
                "Invalid localized attachment",
            )
        if media.context:
            expected_role = "illustration" if media.context == "comparison" else "manual"
            check(
                m.role == media.role == expected_role
                and (media.method == "image" or media.context == "protocol_section")
                and collection in {"product-images", "product-pdfs"},
                400,
                "Inconsistent product media context",
            )
        check(
            (m.evidence_sha256 and m.evidence_source_rev or m.product_sources)
            and m.source == "product-media"
            and "/" not in media.filename
            and "\\" not in media.filename,
            400,
            "A media file requires a source page",
        )
        if media.method == "image":
            check(
                collection == "product-images"
                and m.kind == "image"
                and ext in {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
                and media.width
                and media.height
                and not media.pages
                and not media.ocr_pages
                and not media.text_sha256,
                400,
                "Invalid image metadata",
            )
        else:
            check(
                collection in {"product-pdfs", "schematics", "datasheets"}
                and ext == "pdf"
                and media.pages
                and not media.width
                and not media.height
                and bool(media.text_sha256) == (media.method in {"text", "ocr", "mixed"})
                and bool(media.ocr_pages) == (media.method in {"ocr", "mixed"})
                and media.ocr_pages == sorted(set(media.ocr_pages))
                and all(1 <= n <= media.pages for n in media.ocr_pages),
                400,
                "Invalid PDF metadata",
            )
    if m.kind == "image":
        check(
            m.media and m.media.method == "image",
            400,
            "Expected a verified image from a media connector. Use document for ordinary uploads.",
        )
    if m.kind == "schematic_pdf":
        check(ext == "pdf", 415, "Expected PDF")
    if m.kind == "source_code":
        check(
            ext in TEXT_TYPES or ext in {"zip", "gz", "tar", "tgz", "7z"},
            415,
            "Expected source or archive",
        )
    if m.kind == "firmware":
        check(ext in {"bin", "uf2", "hex", "zip"}, 415, "Expected firmware")
    if m.kind == "design_source":
        check(ext not in {"bin", "pdf", "txt", "md"}, 415, "Expected design file")
    return m.model_dump(mode="json", exclude_none=True)


def extension(path):
    name = path.rsplit("/", 1)[-1]
    if name.lower() in ("license", "readme", "makefile", "cmakelists.txt"):
        return "txt"
    return Path(name).suffix.lstrip(".").lower()


def _invalid_constant(_):
    raise ValueError("Non-JSON number")


def validate_file(path, data, max_bytes, *, product_pdf=False):
    check(len(data) <= max_bytes, 413, "File too large")
    ext = extension(path)
    check(ext in TEXT_TYPES | BINARY_TYPES, 415, "Unsupported format")
    if ext in TEXT_TYPES:
        try:
            check(b"\0" not in data, 415, "Expected text")
            data.decode("utf-8")
        except UnicodeDecodeError:
            check(False, 415, "Expected UTF-8")
    else:
        check(bool(data), 415, "Empty binary")
    if ext == "bmp":
        check(data.startswith(b"BM") and len(data) >= 26, 415, "Invalid bitmap")
    if ext == "gif":
        check(data[:6] in {b"GIF87a", b"GIF89a"}, 415, "Invalid GIF")
    if ext == "m5f2":
        # A block project is an opaque original. Never execute its contents
        # or treat the entire JSON workspace as a documentation paragraph.
        try:
            project = json.loads(data.decode("utf-8-sig"), parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            check(False, 415, "Invalid UIFlow2 project")
        check(
            isinstance(project, dict)
            and isinstance(project.get("type"), str)
            and isinstance(project.get("version"), str)
            and isinstance(project.get("components"), list),
            415,
            "Expected a UIFlow2 project",
        )
    if ext == "pdf":
        header = data.startswith(b"%PDF-") or (product_pdf and data.startswith(b"\xef\xbb\xbf%PDF-"))
        check(
            header and (b"%%EOF" in data[-4096:] or (product_pdf and pdf_text.reviewed_tail(data))),
            415,
            "Invalid PDF",
        )
    if ext in {"docx", "pptx", "xlsx", "zip"}:
        check(data[:4] in (b"PK\x03\x04", b"PK\x05\x06"), 415, "Invalid archive header")
    if ext in {"gz", "tgz"}:
        check(data.startswith(b"\x1f\x8b"), 415, "Invalid gzip header")


@dataclass(frozen=True)
class Blob:
    sha256: str
    size: int


def blob_path(store, sha256):
    if not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise ValueError("Invalid digest")
    return store.root / "sources" / sha256[:2] / sha256


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage(store: Store, path: str, data: bytes, *, product_pdf=False, large_gif=False) -> Blob:
    maximum = 100 * 1024**2 if large_gif and extension(path) == "gif" else store.max_bytes
    validate_file(path, data, maximum, product_pdf=product_pdf)
    sha = hashlib.sha256(data).hexdigest()
    target = blob_path(store, sha)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    sync_dir(target.parent.parent)
    with tempfile.NamedTemporaryFile(dir=store.root / "staging") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
        os.fchmod(out.fileno(), 0o400)
        try:
            os.link(out.name, target)
        except FileExistsError:
            pass
        sync_dir(target.parent)
    check(valid_blob(target, sha, len(data)), 503, "Original failed verification")
    return Blob(sha, len(data))


def valid_blob(path, sha, size):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == sha
    except OSError:
        return False


def unavailable(store, db, sha, size):
    """Record object failure and invalidate all bindings in one manifest commit."""
    with nullcontext() if db.in_transaction else transaction(db):
        # An operator may already have repaired the object while this reader
        # waited for the catalog lock. Do not undo the repair.
        if valid_blob(blob_path(store, sha), sha, size):
            return
        db.execute(
            """INSERT INTO incidents VALUES(?,?,NULL) ON CONFLICT(sha256)
                   DO UPDATE SET detected_at=excluded.detected_at,resolved_at=NULL
                   WHERE resolved_at IS NOT NULL""",
            (sha, now()),
        )
        if db.execute(
            "UPDATE assets SET availability='unavailable' WHERE sha256=? AND availability='available'",
            (sha,),
        ).rowcount:
            advance(db)
            audit(db, "local", "original.unavailable", 503, size_bytes=size)


def verified_bytes(store, db, asset):
    check(asset["availability"] == "available", 410, "Original not available")
    sha = asset["sha256"]
    path = blob_path(store, sha)
    data = None
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size == asset["size_bytes"]:
            data = path.read_bytes()
    except OSError:
        pass
    if data is None or hashlib.sha256(data).hexdigest() != sha:
        unavailable(store, db, sha, asset["size_bytes"])
        check(False, 503, "Original verification failed")
    return data


_PROOF_TTL = 15.0
_PROOF_LIMIT = 256


def _signature(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _verify_pdf(store, path, sha, size):
    """Check a fresh descriptor on every request, even on a recent digest match."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return False
        signature = _signature(info)
        cacheable = stat.S_IMODE(info.st_mode) == 0o400
        started = time.monotonic()
        key = (sha, signature)
        hit = False
        if cacheable:
            with store.catalog_lock:
                hit = store.catalog.get("pdf_proofs", {}).get(key, 0) > started
        if not hit and hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            return False
        if signature != _signature(os.fstat(stream.fileno())) or signature != _signature(path.lstat()):
            return False
    if cacheable and not hit:
        with store.catalog_lock:
            proofs = store.catalog.setdefault("pdf_proofs", {})
            proofs[key] = started + _PROOF_TTL
            if len(proofs) > _PROOF_LIMIT:
                del proofs[next(iter(proofs))]
    return True


def verify_index_source(store, db, asset):
    """Check availability before returning derived text. Never used to deliver original bytes."""
    if not (
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and asset.get("media", {}).get("text_sha256")
        and asset["path"].lower().endswith(".pdf")
    ):
        verified_bytes(store, db, asset)
        return
    check(asset["availability"] == "available", 410, "Original not available")
    sha, size = asset["sha256"], asset["size_bytes"]
    try:
        if _verify_pdf(store, blob_path(store, sha), sha, size):
            return
    except OSError:
        pass
    unavailable(store, db, sha, size)
    check(False, 503, "Original verification failed")


ASSET = """SELECT a.*,d.doc_key,d.collection,d.current_revision
           FROM assets a JOIN documents d USING(doc_id) WHERE d.deleted_at IS NULL """


def as_asset(row):
    if not row:
        return None
    item = dict(row)
    item.update(json.loads(item.pop("metadata")))
    item["filename"] = item["path"].rsplit("/", 1)[-1]
    item["ext"] = extension(item["path"])
    # This field is part of the public document metadata contract. Some
    # Python / host MIME registries omit .md or report it as plain text.
    item["mime"] = (
        "text/markdown"
        if item["ext"] == "md"
        else mimetypes.guess_type(item["filename"])[0] or "application/octet-stream"
    )
    return item


def _sheet_bindings(store, db, digests):
    """One indexed query for the whole catalog, no per-sheet manifest walk."""
    bindings = {}
    if digests:
        # Fix SQLite's join order. Starting at the collection index instead
        # would scan the image library even for a single referenced hash.
        rows = db.execute(
            """SELECT a.*,d.doc_key,d.collection,d.current_revision
               FROM json_each(?) pins CROSS JOIN assets a ON a.sha256=pins.value
               CROSS JOIN documents d USING(doc_id)
               WHERE d.deleted_at IS NULL AND d.collection IN ('products-docs','schematics','product-images')
                 AND a.revision=d.current_revision AND a.availability='available'
                 AND EXISTS (SELECT 1 FROM collections WHERE id=d.collection AND channel='sync')""",
            (canonical(sorted(digests)),),
        )
        for row in rows:
            item = store.serving_asset(as_asset(row))
            if item["availability"] == "available":
                bindings.setdefault(item["sha256"], []).append(item)
    return bindings


def _bound_artwork(store, db, item, source, *, bindings=None):
    collection = "schematics" if source["role"] == "pdf" else "product-images"
    if bindings is None:
        bindings = _sheet_bindings(store, db, {source["sha256"]})
    for drawing in bindings.get(source["sha256"], ()):
        media = drawing.get("media") or {}
        if (
            drawing["collection"] != collection
            or drawing.get("source") != "product-media"
            or drawing.get("evidence_collection") != "products-docs"
            or media.get("role") != "schematic"
            or media.get("legacy")
            or (media.get("pages") or 1) < max(source["pages"])
            or drawing.get("distribution_notice")
            and drawing.get("distribution_notice") != item.get("distribution_notice")
        ):
            continue
        if any(
            owner.get("product") == item["product"]
            and owner.get("sku") in {item["sku"], *item["schematic_skus"]}
            and owner.get("evidence_path") == item["evidence_path"]
            for owner in drawing.get("drawing_sources") or [drawing]
        ):
            return drawing
    return None


def _digests(item):
    yield item["evidence_sha256"]
    for source in item["schematic_sources"]:
        yield source["sha256"]


def serving_descriptions(store, db, items):
    hashes = {sha for item in items if item.get("schematic_sources") for sha in _digests(item)}
    bindings = _sheet_bindings(store, db, hashes)
    return [serving_asset(store, db, item, bindings=bindings) for item in items]


def serving_asset(store, db, item, *, verify=False, bindings=None):
    """Apply serving policy to the entire description and its pinned inputs.

    A search or read grant on the description is independent of the drawing
    grant. Resolve only its availability here, never return a parent's path,
    file ID or URL. A replaced or withdrawn source invalidates the whole text,
    including direct access by a previously known description revision.
    """
    item = store.serving_asset(item)
    if not item.get("schematic_sources") or item["availability"] != "available":
        return item
    unavailable = dict(item, availability="reference_only", parse_status="skipped")
    if bindings is None:
        bindings = _sheet_bindings(store, db, set(_digests(item)))
    if not any(
        p["collection"] == "products-docs"
        and p["path"] == item["evidence_path"]
        and p.get("source_rev") == item["evidence_source_rev"]
        and p.get("product") == item["product"]
        and p.get("sku") == item["sku"]
        for p in bindings.get(item["evidence_sha256"], ())
    ):
        return unavailable
    for source in item["schematic_sources"]:
        drawing = _bound_artwork(store, db, item, source, bindings=bindings)
        if not drawing:
            return unavailable
        if verify:
            verify_index_source(store, db, drawing)
    return item


def code_head(db, collection):
    row = db.execute("SELECT v FROM settings WHERE k=?", ("head:" + collection,)).fetchone()
    return row[0] if row else None


def lookup(db, asset_id):
    item = as_asset(db.execute(ASSET + "AND asset_id=?", (asset_id,)).fetchone())
    if item and item["collection"].startswith("code:"):
        # As in by_collection(), the stored flag predates any later release switch.
        head = code_head(db, item["collection"])
        if head is not None:
            item["is_current"] = item["commit"] == head
    return item


def current(db, collection, key):
    return db.execute(
        ASSET + "AND collection=? AND doc_key=? AND revision=current_revision", (collection, key)
    ).fetchone()


def queue(db, asset_id, actor, status):
    job_id = uid("j")
    timestamp = now()
    db.execute(
        "INSERT INTO jobs VALUES(?,?,?,?,?,?,NULL,NULL)",
        (job_id, asset_id, actor, status, timestamp, timestamp),
    )
    return job_id


def check_revision(before, expected, create):
    if before:
        check(not create, 409, "Existing document")
        check(expected is not None, 428, "Expected revision required")
        check(expected == before["revision"], 409, "Revision conflict")
    else:
        check(expected in (None, 0), 409, "Revision conflict")


def document_key(key):
    key = TypeAdapter(Short).validate_python(key)
    check(
        key.strip() == key and key not in {".", ".."} and "/" not in key and "\\" not in key,
        400,
        "Invalid business key",
    )
    return key


def notices(values):
    """Upstream terms belong to the source commit. Generated credits have their own digest."""
    if ref := values.get("license_ref"):
        yield "license", "license", ref, values["source_rev"]
    if ref := values.get("attribution_ref"):
        yield "attribution", "generated_attribution", ref, ref["sha256"]


def source_notice(db, role, ref, revision):
    """Resolve only the exact current file. Do not reuse an older or differently typed notice."""
    return db.execute(
        """SELECT a.asset_id,a.revision,a.sha256,a.size_bytes
           FROM documents d JOIN assets a USING(doc_id)
           JOIN collections c ON c.id=d.collection
           WHERE d.collection='licenses' AND c.channel='sync' AND d.path=? AND d.deleted_at IS NULL
             AND a.revision=d.current_revision AND a.availability='available' AND a.sha256=?
             AND json_extract(a.metadata,'$.source_rev')=? AND json_extract(a.metadata,'$.role')=?""",
        (ref["path"], ref["sha256"], revision, role),
    ).fetchone()


def publish(
    db,
    collection,
    key,
    values,
    blob: Blob | None,
    *,
    identity: Identity | None = None,
    expected=None,
    create=False,
    rollback=False,
    rule=False,
    force=False,
):
    """Must run under BEGIN IMMEDIATE. A missing blob denotes an explicit offline reference."""
    assert db.in_transaction
    key = document_key(key)
    policy = db.execute("SELECT channel FROM collections WHERE id=?", (collection,)).fetchone()
    check(policy, 403, "Unknown or forbidden collection")
    check(
        not any(
            values.get(field)
            for field in (
                "media",
                "handbook",
                "source_review",
                "drawing_sources",
                "schematic_sources",
                "schematic_skus",
                "schematic_notice",
                "evidence_sha256",
                "language_parent_sha256",
                "protocol_sources",
                "product_sources",
                "evidence_source_rev",
                "license_ref",
                "attribution_ref",
            )
        )
        or policy["channel"] == "sync",
        400,
        "Source fields reserved for connectors",
    )
    if collection == "rules" or rule:
        check(
            collection == "rules"
            and policy["channel"] == "rules"
            and (rule or rollback)
            and identity
            and blob,
            403,
            "Use the rule publication endpoint",
        )
    check(
        not values.get("source_review") or not blob, 400, "Unverified references cannot include bytes"
    )
    before = current(db, collection, key)
    old = json.loads(before["metadata"]) if before else {}
    actor = identity.id if identity else "local"
    if identity:
        identity.recheck(db)
        if rollback or rule:
            identity.require("admin.write")
        else:
            check(policy["channel"] == "upload", 403, "Read-only source")
            if before:
                check(identity.can_write(collection, key, old["path"]), 403, "Outside write grant")
            check(
                identity.can_write(collection, key, relative(values.get("path", old.get("path", "")))),
                403,
                "Outside write grant",
            )
    elif not rollback:
        check(policy["channel"] == "sync", 403, "Wrong source channel")
    check_revision(before, expected, create)
    values = metadata(collection, key, values)
    if (
        collection != HANDBOOK
        and policy["channel"] == "sync"
        and blob
        and extension(values["path"]) == "pdf"
    ):
        check(
            blob.sha256 not in claimed_manuals(db, blob.sha256),
            409,
            "Resolve existing handbook PDF ownership before publication",
        )
    for name, role, ref, revision in notices(values):
        check(
            source_notice(db, role, ref, revision),
            409,
            f"Missing {name} for this source revision",
        )
    if media := values.get("media"):
        check(blob, 400, "Missing media original")
        if media.get("language_proof"):
            check(language_page(db, values), 409, "Missing language evidence")
        if digest := media.get("text_sha256"):
            check(extraction(db, blob.sha256, digest), 409, "Missing verified PDF extraction")
    meta = canonical(values)
    sha = blob.sha256 if blob else None
    if before and not force and before["sha256"] == sha and before["metadata"] == meta:
        return {
            "status": "unchanged",
            "doc_id": before["doc_id"],
            "asset_id": before["asset_id"],
            "revision": before["revision"],
        }
    occupied = db.execute(
        "SELECT doc_id FROM documents WHERE collection=? AND (path=? OR doc_key=?)",
        (collection, values["path"], key),
    ).fetchall()
    check(
        not occupied or (before and all(x[0] == before["doc_id"] for x in occupied)),
        409,
        "Path or key reserved",
    )
    doc_id = before["doc_id"] if before else uid("d")
    revision = before["revision"] + 1 if before else 1
    if before:
        db.execute(
            "UPDATE documents SET path=?,current_revision=? WHERE doc_id=?",
            (values["path"], revision, doc_id),
        )
    else:
        db.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?,NULL)",
            (doc_id, collection, key, values["path"], revision),
        )
    asset_id = uid("a")
    status = (
        "pending" if blob and indexable(collection, values["path"], values.get("media")) else "skipped"
    )
    db.execute(
        "INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?,NULL)",
        (
            asset_id,
            doc_id,
            revision,
            meta,
            sha,
            blob.size if blob else None,
            "available" if blob else "reference_only",
            status,
            now(),
        ),
    )
    job = queue(db, asset_id, actor, status)
    advance(db, collection=collection)
    receipt = {
        "status": "published",
        "doc_id": doc_id,
        "asset_id": asset_id,
        "revision": revision,
        "job_id": job,
    }
    audit(
        db,
        actor,
        "rollback" if rollback else "publish",
        200,
        collection=collection,
        size_bytes=blob.size if blob else None,
        **receipt,
    )
    return receipt
