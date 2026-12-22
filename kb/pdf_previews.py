"""Read verified, pre-rendered physical pages. No PDF renderer in the request path."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .page_image import MAX_FRAME, valid_frame
from .pdf_text import MAX_PAGES

MAX_MANIFEST = 32 * 1024**2
FORMAT = "m5kb-pdf-previews-v1"
RENDERER = "pdfium-5.15.2-rgb-lossless-v1"
Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
METHODS = frozenset({"text", "mixed", "ocr"})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def edge(pages: int) -> int:
    return 3072 if pages <= 3 else 2304


def serialize(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def checked_file(root: Path, name: str, limit: int) -> bytes:
    from .importer import read_local

    try:
        return read_local(root, name, limit)
    except HTTPException as exc:
        raise ValueError("Invalid PDF preview file") from exc


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Page(Record):
    sha256: Hash
    size_bytes: int = Field(ge=26, le=MAX_FRAME)
    width: int = Field(ge=1, le=3072)
    height: int = Field(ge=1, le=3072)

    def check(self, data: bytes):
        require(self.size_bytes == len(data) and self.sha256 == sha(data), "Invalid preview digest")
        require(valid_frame(data, self.width, self.height), "Unexpected PDF preview encoding")


class Document(Record):
    size_bytes: int = Field(ge=1, le=100 * 1024**2)
    pages: list[Page] = Field(min_length=1, max_length=MAX_PAGES)

    def check(self):
        limit = edge(len(self.pages))
        require(all(max(p.width, p.height) <= limit for p in self.pages), "Preview resolution exceeded")


class Manifest(Record):
    format: Literal[FORMAT]
    renderer: Literal[RENDERER]
    documents: dict[Hash, Document] = Field(min_length=1, max_length=20000)


def object_dir(root: Path, digest: str) -> Path:
    return root / "objects" / digest[:2] / digest


@dataclass(frozen=True)
class Library:
    root: Path
    index: Manifest

    @classmethod
    def load(cls, path: Path, expected: str) -> Library:
        require(path.is_absolute() and path.resolve() == path, "Invalid PDF preview path")
        raw = checked_file(path.parent, path.name, MAX_MANIFEST)
        require(sha(raw) == expected, "Preview manifest digest mismatch")
        data = json.loads(raw)
        require(serialize(data) == raw, "Noncanonical preview manifest")
        index = Manifest.model_validate(data)
        for doc in index.documents.values():
            doc.check()
        return cls(path.parent, index)

    @classmethod
    def from_env(cls) -> Library | None:
        file = os.environ.get("KB_PDF_PREVIEW_MANIFEST")
        expected = os.environ.get("KB_PDF_PREVIEW_SHA256")
        if not (file or expected):
            return None
        try:
            return cls.load(Path(file or ""), expected or "")
        except (OSError, ValueError, RuntimeError, OverflowError):
            # An optional rendition must never block access to approved originals.
            logging.getLogger(__name__).warning("PDF previews disabled: invalid manifest or pin")
            return None

    def frame(self, digest: str, number: int) -> tuple[Page, bytes]:
        doc = self.index.documents[digest]
        require(1 <= number <= len(doc.pages), "Unknown physical page")
        page = doc.pages[number - 1]
        path = object_dir(self.root, digest) / f"{number}.webp"
        data = checked_file(self.root, path.relative_to(self.root).as_posix(), page.size_bytes)
        page.check(data)
        return page, data


def metadata(store, asset):
    """Require a positive review and authorization of this specific source binding."""
    media = asset.get("media") or {}
    digest = asset.get("sha256")
    if (
        store.pdf_previews is None
        or asset.get("source") not in {"product-media", "embedded-handbook"}
        or asset.get("ext") != "pdf"
        or asset.get("availability") != "available"
        or asset.get("source_review")
        or asset.get("distribution_notice")
        or media.get("method") not in METHODS
        or not media.get("text_sha256")
        or not store.pdf_review.decisions
        or store.pdf_review.decisions.get(digest) != "approved"
        or not (doc := store.pdf_previews.index.documents.get(digest))
        or asset.get("size_bytes") != doc.size_bytes
        or media.get("pages") != len(doc.pages)
    ):
        return None
    count = len(doc.pages)
    return {"format": "webp", "pages": count, "max_edge": edge(count)}
