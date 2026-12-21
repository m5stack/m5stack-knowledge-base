"""Pinned PDF page boundaries, OCR and private extraction storage."""

import gzip
import hashlib
import json
import os

import pytest
from fastapi import HTTPException

from kb import originals, pdf_text
from kb.access import Policy, issue
from kb.db import transaction
from kb.indexes import build_index
from kb.originals import blob_path, publish, stage
from kb.recovery import backup, restore, verify
from kb.worker import reindex, run

URL = "/api/v1"
ORIGINAL = b"%PDF-1.7\n%fixture for offline text\n%%EOF\n"
DIGEST = hashlib.sha256(ORIGINAL).hexdigest()
PAGES = ["Cover\nHello", "", "Digital Pressure Sensor\nBMP280", ""]
META = {
    "source": "product-media",
    "source_rev": "f" * 40,
    "kind": "datasheet",
    "role": "component",
    "subject": "BMP280",
    "path": "parts/BMP280.pdf",
    "product": "Scout7",
    "sku": "K700",
    "evidence_path": "Scout7.md",
    "evidence_collection": "products-docs",
    "evidence_source_rev": "e" * 40,
    "evidence_line": 1,
    "evidence_sha256": "1" * 64,
}
BASE = {"filename": "BMP280.pdf", "role": "datasheet", "link_sha256": "a" * 64}


def pair(store, db, text, summary):
    db.execute("INSERT OR IGNORE INTO collections VALUES(?, 'sync', 0)", (pdf_text.COLLECTION,))
    name = DIGEST + ".json.gz"
    blob = stage(store, name, text)
    side = publish(
        db,
        pdf_text.COLLECTION,
        "pdf-" + DIGEST,
        {"path": name, "source": pdf_text.COLLECTION, "role": "pdf-text"},
        blob,
        expected=0,
    )
    media = {**BASE, **summary, "text_sha256": blob.sha256}
    pdf = publish(
        db,
        "datasheets",
        "part",
        {**META, "media": media},
        stage(store, META["path"], ORIGINAL),
        expected=0,
    )
    return pdf, side, blob


@pytest.fixture
def library(store, client, key):
    user = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=["datasheets"],
        text_collections=["datasheets"],
        search_collections=["datasheets"],
    )
    with store.connect() as db, transaction(db):
        pdf, side, blob = pair(store, db, *pdf_text.encode(DIGEST, PAGES, [3]))
    assert run(store, once=True) == {"ready": 1}
    return user, pdf, side, blob


def test_pdf_pages_through_unified_read_and_file_scopes(library, client, store):
    headers, pdf, side, _ = library
    ref = {k: pdf[k] for k in ("asset_id", "doc_id", "revision")}

    def read(**kw):
        return client.post(URL + "/search", headers=headers, json={"read": {**ref, **kw}})

    for i, body in enumerate(PAGES, 1):
        data = read(page=i).raise_for_status().json()["read"]
        assert data["text"] == body and data["next_offset"] is None
        cite = data["citation"]
        assert cite["page"] == cite["page_end"] == i
        assert cite["extraction"] == ("ocr" if i == 3 else "text")
        assert cite["filename"] == BASE["filename"] and cite["pages"] == 4
    one = read(page=3, limit=10).json()["read"]
    two = read(page=3, offset=one["next_offset"]).json()["read"]
    assert one["text"] + two["text"] == PAGES[2] and two["next_offset"] is None
    for kw in ({"page": 5}, {"page": 3, "line": 2}, {"page": 1, "before": 2}, {"page": 3, "offset": 1}):
        assert read(**kw).status_code in (400, 422)
    assert read(page=3, asset_id=side["asset_id"]).status_code == 409
    assert client.get(URL + "/files/" + side["asset_id"], headers=headers).status_code == 404
    detail = client.get(URL + "/files/" + pdf["asset_id"], headers=headers).json()
    assert detail["media"]["method"] == "mixed"
    assert "text_sha256" not in detail["media"] and "link_sha256" not in detail["media"]
    result = client.post(
        URL + "/search", headers=headers, json={"q": "Scout7 的 Sensor 在数据手册第几页"}
    )
    item = result.raise_for_status().json()["results"][0]
    assert item["citation"]["page"] == 3 and item["citation"]["extraction"] == "ocr"
    with store.connect() as db, transaction(db), pytest.raises(HTTPException):
        issue(
            db,
            Policy(name="private", scopes=["files.read"], files_collections=[pdf_text.COLLECTION]),
            actor="test",
        )


@pytest.mark.parametrize(
    "q",
    [
        "请查看 Scout7 数据手册第 3 页",
        "BMP280.pdf 第3页",
        "Please open BMP280.pdf page 3",
        "K700 的 BMP280 数据手册 第3页",
    ],
)
def test_request_physical_page_needs_a_document(library, client, q):
    user, pdf, *_ = library
    answer = client.post(URL + "/search", headers=user, json={"q": q}).raise_for_status().json()
    assert answer["outcome"] == "found" and len(answer["results"]) == 1
    hit = answer["results"][0]
    cite = hit["citation"]
    assert cite["page"] == 3 and cite["extraction"] == "ocr"
    assert cite["asset_id"] == pdf["asset_id"] and "Sensor" in hit["snippet"]


@pytest.mark.parametrize(
    "q",
    [
        "第 3 页 PDF",
        "K999 数据手册第3页",
        "Scout7 K999 数据手册第3页",
        "X-BMP280.pdf 第3页",
        "private/BMP280.pdf 第3页",
        "Scout7 未公开.pdf 第3页",
        "BMP280.pdf 和 unknown.pdf 第3页",
        "BMP280.pdf 第0页",
        "BMP280.pdf 第5页",
        "Scout7 原理图第3页",
        "Scout7 用户手册第3页",
    ],
)
def test_page_never_substitutes_another_original(library, client, q):
    answer = client.post(URL + "/search", headers=library[0], json={"q": q}).raise_for_status().json()
    assert answer["outcome"] == "insufficient_evidence" and not answer["results"]


def test_multiple_manuals_with_identical_page_numbers(library, client, store):
    user, *_ = library
    raw = ORIGINAL.replace(b"fixture", b"another")
    digest = hashlib.sha256(raw).hexdigest()
    text, summary = pdf_text.encode(digest, PAGES, [3])
    with store.connect() as db, transaction(db):
        name = digest + ".json.gz"
        blob = stage(store, name, text)
        publish(
            db,
            pdf_text.COLLECTION,
            "pdf-" + digest,
            {"path": name, "source": pdf_text.COLLECTION, "role": "pdf-text"},
            blob,
            expected=0,
        )
        media = {**BASE, **summary, "text_sha256": blob.sha256, "filename": "Another.pdf"}
        publish(
            db,
            "datasheets",
            "another",
            {**META, "subject": "Another", "path": "parts/Another.pdf", "media": media},
            stage(store, "Another.pdf", raw),
            expected=0,
        )
    assert run(store, once=True) == {"ready": 1}
    answer = client.post(URL + "/search", headers=user, json={"q": "Scout7 数据手册第3页"})
    result = answer.raise_for_status().json()
    assert result["outcome"] == "ambiguous" and not result["results"]
    assert result["clarification"]


def test_extraction_cannot_cross_original_or_page_boundary():
    blob, summary = pdf_text.encode(DIGEST, PAGES, [3])
    assert pdf_text.decode(blob, DIGEST, summary) == PAGES
    for wrong in ({"pages": 5}, {"method": "text"}, {"ocr_pages": [1]}):
        with pytest.raises(ValueError):
            pdf_text.decode(blob, DIGEST, {**summary, **wrong})
    with pytest.raises(ValueError):
        pdf_text.decode(blob, "b" * 64, summary)
    for payload in (blob[:-1], b"data", gzip.compress(b"[]"), gzip.compress(b"\xff")):
        with pytest.raises(ValueError):
            pdf_text.decode(payload, DIGEST, summary)
    for numbers in ([0], [2], [5], [1, 1], [True], [3, 1]):
        with pytest.raises(ValueError):
            pdf_text.encode(DIGEST, PAGES, numbers)


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="POSIX descriptor semantics")
def test_short_lived_proof_only_for_immutable_index_sources(library, store, monkeypatch):
    _, pdf, *_ = library
    path = blob_path(store, DIGEST)
    clock = [1.0]
    real, calls = hashlib.file_digest, []

    def trace(stream, algorithm):
        calls.append(algorithm)
        return real(stream, algorithm)

    class Clock:
        @staticmethod
        def monotonic():
            return clock[0]

    monkeypatch.setattr(originals, "time", Clock)
    monkeypatch.setattr(originals.hashlib, "file_digest", trace)
    monkeypatch.setattr(originals, "_PROOF_LIMIT", 2)
    with store.connect() as db:
        item = originals.lookup(db, pdf["asset_id"])
        for now in (1, 2, 15, 16, 17):
            clock[0] = now
            originals.verify_index_source(store, db, item)
        assert len(calls) == 2  # hits do not refresh the lifetime
        path.chmod(0o600)
        for _ in range(2):
            originals.verify_index_source(store, db, item)
        assert len(calls) == 4
        for _ in range(4):
            fresh = path.with_suffix(".new")
            fresh.write_bytes(ORIGINAL)
            fresh.chmod(0o400)
            fresh.replace(path)
            originals.verify_index_source(store, db, item)
        assert len(calls) == 8 and len(store.catalog["pdf_proofs"]) == 2
        with pytest.raises(HTTPException) as blocked:
            originals.verify_index_source(store, db, {**item, "availability": "unavailable"})
        assert blocked.value.status_code == 410


@pytest.mark.parametrize("damage", ["same_size", "replaced", "symlink", "missing", "directory"])
def test_changed_pdf_fails_after_successful_read(library, store, client, damage):
    user, pdf, *_ = library
    read = {"read": {**{k: pdf[k] for k in ("asset_id", "doc_id", "revision")}, "page": 3}}
    assert client.post(URL + "/search", headers=user, json=read).status_code == 200
    path = blob_path(store, DIGEST)
    info = path.stat()
    if damage == "same_size":
        path.chmod(0o600)
        path.write_bytes(b"?" * info.st_size)
        path.chmod(0o400)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    else:
        saved = path.with_suffix(".saved")
        path.rename(saved)
        if damage == "replaced":
            path.write_bytes(b"?" * info.st_size)
            path.chmod(0o400)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        elif damage == "symlink":
            path.symlink_to(saved)
        elif damage == "directory":
            path.mkdir()
    result = client.post(URL + "/search", headers=user, json=read)
    assert result.status_code == 503 and "BMP280" not in result.text
    with store.connect() as db:
        assert originals.lookup(db, pdf["asset_id"])["availability"] == "unavailable"
        assert db.execute("SELECT count(*) FROM incidents WHERE resolved_at IS NULL").fetchone()[0] == 1


def test_original_bytes_cannot_be_served_from_a_proof(library, client, store, monkeypatch):
    user, pdf, *_ = library
    with store.connect() as db:
        originals.verify_index_source(store, db, originals.lookup(db, pdf["asset_id"]))
    calls = []
    digest = hashlib.sha256

    def trace(data=b"", **kw):
        if data == ORIGINAL:
            calls.append(len(data))
        return digest(data, **kw)

    monkeypatch.setattr(originals.hashlib, "sha256", trace)
    for _ in range(2):
        assert (
            client.get(URL + "/files/" + pdf["asset_id"] + "/original", headers=user).content
            == ORIGINAL
        )
    assert len(calls) >= 2


def test_restored_extraction_preserves_offsets(library, store, tmp_path):
    assert build_index(store, tmp_path / "candidate")["indexed_revisions"] == 1
    backup(store, tmp_path / "backup")
    restore(store, tmp_path / "backup", tmp_path / "copy")
    clone = type(store)(tmp_path / "copy")
    assert verify(clone)["indexed_revisions"] == 1
    with clone.connect(index=True) as idx:
        row = idx.execute("SELECT * FROM extracted").fetchone()
        assert json.loads(row["page_starts"]) == [1, 3, 4, 6]
        assert row["text"] == "\n".join(PAGES)
        assert idx.execute("SELECT count(*) FROM pdf_fts").fetchone()[0] == 2
        assert idx.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 0


def test_corrupt_extraction_is_not_reparsed_as_an_ordinary_upload(library, store):
    _, pdf, _, blob = library
    blob_path(store, blob.sha256).unlink()
    with store.connect() as db, transaction(db):
        assert reindex(db, "test", doc_id=pdf["doc_id"]) == 1
    assert run(store, once=True) == {"failed": 1}
    with pytest.raises(HTTPException):
        verify(store)


def test_restricted_original_stays_downloadable_without_parse_job(store, client, key):
    user = key(
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=["datasheets"],
    )
    media = {**BASE, "method": "restricted", "pages": 4}
    with store.connect() as db, transaction(db):
        pdf = publish(
            db,
            "datasheets",
            "part",
            {**META, "media": media},
            stage(store, META["path"], ORIGINAL),
            expected=0,
        )
        assert reindex(db, "test") == 0
    assert not run(store, once=True)
    assert client.get(URL + "/files/" + pdf["asset_id"] + "/original", headers=user).content == ORIGINAL
    assert (
        client.get(f"{URL}/docs/{pdf['doc_id']}/revisions/1/text?page=1", headers=user).status_code
        == 409
    )


def test_only_verified_product_pdf_may_use_utf8_signature(store, admin):
    raw = b"\xef\xbb\xbf" + ORIGINAL
    with pytest.raises(HTTPException):
        stage(store, "upload.pdf", raw)
    with pytest.raises(HTTPException):
        stage(store, "bad.pdf", b"other" + raw, product_pdf=True)
    obj = stage(store, "legacy.pdf", raw, product_pdf=True)
    assert blob_path(store, obj.sha256).read_bytes() == raw
