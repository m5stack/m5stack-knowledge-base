"""Recheck a reviewed PDF's public provenance before sending bytes off site."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from kb import files, originals, pdf_text
from ops import product_media, product_media_protocol


def _source(store, db, ref, origin, historical=False):
    path = ref.get("evidence_path")
    rev = ref.get("evidence_source_rev")
    sha = ref.get("evidence_sha256")
    if not (path and rev and sha and type(ref.get("evidence_line")) is int):
        return
    if origin == pdf_text.COLLECTION:
        if not ref.get("media", {}).get("language_proof"):
            return
        row = originals.language_page(db, ref)
    else:
        row = files._evidence_page(db, origin, path, rev, sha, historical=historical)
    if not row:
        return
    blob = originals.blob_path(store, sha)
    if not originals.valid_blob(blob, sha, row["size_bytes"]):
        return
    raw = blob.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        return
    return raw.decode("utf-8-sig")


def _embedded(store, db, ref):
    """Require a public product page actually embedding the cited protocol."""
    row = db.execute(
        originals.ASSET
        + """AND a.revision=d.current_revision AND d.collection='product-protocols'
        AND d.path=? AND a.sha256=?""",
        (ref["evidence_path"], ref["evidence_sha256"]),
    ).fetchone()
    if not row:
        return False
    protocol = originals.as_asset(row)
    for parent in protocol.get("protocol_sources") or [protocol]:
        source = _source(store, db, parent, "products-docs")
        if source and any(
            path == ref["evidence_path"] and line == parent["evidence_line"]
            for path, line, _ in product_media_protocol.links(source)
        ):
            return True
    return False


def linked(store, db, asset):
    """A current binding must point at the very same normalized public link.

    Shared drawings and datasheets can cite several product pages. Only the
    explicitly imported legacy links may consult superseded source revisions.
    """
    media = asset["media"]
    for ref in asset.get("product_sources") or asset.get("drawing_sources") or [asset]:
        origin = ref.get("evidence_collection", "products-docs")
        if origin not in ("products-docs", "product-protocols", pdf_text.COLLECTION):
            continue
        source = _source(store, db, ref, origin, historical=media.get("legacy") is True)
        if not source or (origin == "product-protocols" and not _embedded(store, db, ref)):
            continue
        page = SimpleNamespace(
            path=ref["evidence_path"], sha256=ref["evidence_sha256"], product="", sku="", series=""
        )
        for link in product_media.extract(page, ref["evidence_source_rev"], source):
            if (
                link["line"] == ref["evidence_line"]
                and link["kind"] == "pdf"
                and link["status"] == "pending"
                and hashlib.sha256(link["url"].encode()).hexdigest() == media.get("link_sha256")
            ):
                return True
    return False
