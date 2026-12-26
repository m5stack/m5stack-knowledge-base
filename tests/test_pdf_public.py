"""Offline public-link checks deliberately avoid live sources."""

import hashlib
from types import SimpleNamespace

import pytest

from ops import pdf_mineru, pdf_public

LINK = "https://static-cdn.m5stack.com/resource/docs/demo/ABC.pdf"


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


@pytest.fixture
def proof(tmp_path, monkeypatch):
    def save(s, name):
        h = sha(s)
        (tmp_path / h).write_text(s)
        return {
            "evidence_path": name,
            "evidence_source_rev": "a" * 40,
            "evidence_sha256": h,
            "evidence_line": 2,
        }

    def lookup(db, origin, path, rev, h, historical=False):
        if rev == "a" * 40 and (tmp_path / h).is_file():
            return {"size_bytes": (tmp_path / h).stat().st_size}

    monkeypatch.setattr(pdf_public.originals, "blob_path", lambda store, h: tmp_path / h)
    monkeypatch.setattr(pdf_public.files, "_evidence_page", lookup)
    doc = save(f"# Widget\n[file]({LINK})\n", "static/zh_CN/unit/Widget.md")
    media = {"method": "text", "pages": 1, "link_sha256": sha(LINK)}
    return save, doc, media


def test_exact_source_and_link_digest_required(proof, tmp_path):
    _, doc, media = proof
    item = doc | {"media": media, "evidence_collection": "products-docs"}
    assert pdf_public.linked(None, None, item)
    for patch in (
        {"evidence_line": 1},
        {"evidence_source_rev": "new"},
        {"evidence_collection": "internal-docs"},
        {"media": {**media, "link_sha256": sha(LINK + "v2")}},
        {"evidence_sha256": "0" * 64},
    ):
        assert not pdf_public.linked(None, None, item | patch)
    (tmp_path / doc["evidence_sha256"]).write_text(f"# Widget\n[file]({LINK})\nextra")
    assert not pdf_public.linked(None, None, item)


@pytest.mark.parametrize("refs", ["drawing_sources", "product_sources"])
def test_public_shared_attachments_require_a_real_link(proof, refs):
    save, doc, media = proof
    hidden = save(f"# Widget\n<!-- [hidden]({LINK}) -->", "a.md")
    item = {"media": media, refs: [hidden]}
    assert not pdf_public.linked(None, None, item)
    assert pdf_public.linked(None, None, item | {refs: [hidden, doc]})


def test_no_export_without_an_authenticated_parent(proof, monkeypatch):
    _, doc, media = proof
    asset = {**doc, "evidence_collection": "product-protocols", "media": media}
    monkeypatch.setattr(pdf_public, "_embedded", lambda *_: False)
    assert not pdf_public.linked(None, None, asset)
    monkeypatch.setattr(pdf_public, "_embedded", lambda *_: True)
    assert pdf_public.linked(None, None, asset)


def test_public_large_document_and_review_stop(proof):
    _, doc, media = proof
    h = "b" * 64
    store = SimpleNamespace(max_bytes=500, pdf_review=SimpleNamespace(decisions={h: "approved"}))
    a = {
        **doc,
        "sha256": h,
        "source": "product-media",
        "ext": "pdf",
        "collection": "schematics",
        "evidence_collection": "products-docs",
        "media": {**media, "pages": 1436},
        "size_bytes": 170,
        "parse_status": "ready",
        "availability": "available",
    }
    assert pdf_mineru._public(store, None, [{"sha256": None}, a]) == a
    for patch in (
        {"source": "embedded-handbook"},
        {"distribution_notice": "intranet_only"},
        {"media": {**a["media"], "method": "restricted"}},
    ):
        assert not pdf_mineru._public(store, None, [a, a | patch])
    store.pdf_review.decisions[h] = "intranet_only"
    assert not pdf_mineru._public(store, None, [a])
