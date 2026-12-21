"""Read-only page access, migration and integrity checks for revision-scoped PDF offsets."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing

import pytest
from fastapi import HTTPException

from kb import cli, indexes, knowledge, pdf_index, pdf_text
from kb.db import generation, transaction
from kb.originals import blob_path
from kb.recovery import backup, checksum, restore, verify
from kb.worker import run
from tests.test_knowledge import _pdf, add
from tests.test_product_pdf import DIGEST, pair

PAGES = ["", "A\n☀️ 📐测量\n", "", "é夹雪⋯\n" * 3300, "\n", "Z", ""]


@pytest.fixture
def published(store, admin):
    with store.connect() as db, transaction(db):
        asset, _, _ = pair(store, db, *pdf_text.encode(DIGEST, PAGES, [2]))
    assert run(store, once=True) == {"ready": 1}
    return {**asset, "collection": "datasheets"}


def remove_offsets(db):
    db.execute("DROP TRIGGER IF EXISTS invalidate_pdf_pages")
    db.execute("DROP TRIGGER IF EXISTS replace_pdf_pages")
    db.execute("DROP TABLE pdf_page_index")


def page(db, item, number, offset=0, limit=16000):
    return knowledge.read_text(db, item, offset, limit, page=number)


@pytest.mark.parametrize("starts", ["null", "[]", "[false]", "[2]", "[1,1]", "[1,3]", "[1,"])
def test_invalid_physical_line_boundaries_are_never_addressable(starts):
    with pytest.raises(sqlite3.DatabaseError):
        list(pdf_index.positions("a", "v", "one\ntwo", starts))


def test_unicode_offsets_blank_and_continued_pages_match_legacy_reader(published, store):
    with store.connect(index=True) as idx, closing(sqlite3.connect(":memory:")) as old:
        idx.backup(old)
        remove_offsets(old)
        idx.execute("PRAGMA query_only=ON")
        trace = []
        idx.set_trace_callback(trace.append)
        for number, expected in enumerate(PAGES, 1):
            first = page(idx, published, number)
            assert first["text"] == expected[:16000]
            assert first["total"] == len("\n".join(PAGES))
            assert first["page_end_offset"] == first["offset"] + len(expected)
            assert first["citation"]["page"] == first["citation"]["page_end"] == number
            assert first == page(old, published, number)
            for offset in (
                first["offset"],
                first["page_end_offset"],
                first["offset"] + len(expected) // 2,
            ):
                for width in (1, 8, 16000):
                    assert page(idx, published, number, offset, width) == page(
                        old, published, number, offset, width
                    )
            if first["next_offset"] is not None:
                rest = page(idx, published, number, first["next_offset"])
                assert first["text"] + rest["text"] == expected and rest["next_offset"] is None
            assert not idx.in_transaction
        assert not any("SELECT text,page_starts FROM extracted" in s for s in trace)
        for position in ({"line": 2, "before": 1}, {}, {"line": 10}):
            assert knowledge.read_text(idx, published, 0, 200, **position) == knowledge.read_text(
                old, published, 0, 200, **position
            )
        for number, offset in ((0, 0), (False, 0), (8, 0), (4, 1), (7, 999999)):
            for db in (old, idx):
                with pytest.raises(ValueError):
                    page(db, published, number, offset)


def test_old_library_has_no_mandatory_rebuild_and_can_backfill_twice(
    published, store, monkeypatch, capsys
):
    with store.connect() as db, store.connect(index=True) as idx:
        before = generation(db)
        remove_offsets(idx)
        idx.execute("PRAGMA query_only=ON")
        assert page(idx, published, 2)["text"] == PAGES[1]
        assert not pdf_index.present(idx)
    assert run(store, once=True) == {}
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) == 0
        assert page(idx, published, 2)["text"] == PAGES[1]
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setattr(sys, "argv", ["kb", "backfill-pdf-pages"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == {"documents": 1, "pages": len(PAGES), "updated": 1}
    monkeypatch.setattr(indexes, "parse_source", lambda *args: pytest.fail("unexpected reparse"))
    assert indexes.backfill_pdf_pages(store) == {"documents": 1, "pages": len(PAGES), "updated": 0}
    with store.connect() as db, store.connect(index=True) as idx:
        assert before == generation(db)
        assert pdf_index.validated_count(idx, complete=True) == len(PAGES)


def test_missing_entry_falls_back_and_verified_source_repairs_partial_map(published, store):
    with store.connect(index=True) as idx:
        idx.execute("DELETE FROM pdf_page_index WHERE page=2")
        assert page(idx, published, 2)["text"] == PAGES[1]
        assert pdf_index.validated_count(idx) is None
    with pytest.raises(HTTPException, match="Invalid PDF page index"):
        verify(store)
    assert indexes.backfill_pdf_pages(store)["updated"] == 1
    assert verify(store)["indexed_revisions"] == 1


@pytest.mark.parametrize(
    "change",
    [
        "char_start=char_start+1",
        "byte_start=0",
        "byte_count=byte_count-1",
        "first_line=first_line+1",
        "total_chars=total_chars+1",
        "total_bytes=total_bytes+1",
        "seal=(SELECT seal FROM pdf_page_index WHERE page=3)",
    ],
)
def test_wrong_byte_range_or_citation_never_reaches_reader(
    published, store, client, admin, key, change
):
    reader = key(scopes=["text.read"], text_collections=["datasheets"])
    with store.connect(index=True) as idx:
        idx.execute(f"UPDATE pdf_page_index SET {change} WHERE page=2")
        with pytest.raises(sqlite3.DatabaseError, match="Invalid PDF page index"):
            page(idx, published, 2)
        assert not idx.in_transaction
    path = f"/api/v1/docs/{published['doc_id']}/revisions/1/text"
    assert client.get(path, params={"page": 2}, headers=admin).status_code == 403
    response = client.get(path, params={"page": 2}, headers=reader)
    assert response.status_code == 503 and "测量" not in response.text
    assert indexes.backfill_pdf_pages(store)["updated"] == 1
    repaired = client.get(path, params={"page": 2}, headers=reader).raise_for_status().json()
    assert repaired["text"] == PAGES[1] and repaired["citation"]["extraction"] == "ocr"


def test_changed_extraction_is_not_resealed_and_even_later_offsets_are_invalid(published, store):
    with store.connect(index=True) as idx:
        idx.execute("UPDATE extracted SET text=replace(text,'测','量')")
        with pytest.raises(sqlite3.DatabaseError):
            page(idx, published, 6)
        assert pdf_index.validated_count(idx) is None
    with pytest.raises(HTTPException, match="Changed PDF extraction"):
        indexes.backfill_pdf_pages(store)
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) is None


def test_same_size_cell_damage_is_detected_without_an_update_trigger(published, store):
    with store.connect(index=True) as idx:
        rid = idx.execute("SELECT rowid FROM extracted").fetchone()[0]
        with idx.blobopen("extracted", "text", rid) as blob:
            blob.seek(1)
            blob.write(b"B")
        assert idx.execute("SELECT length(seal) FROM pdf_page_index WHERE page=2").fetchone()[0] == 32
        with pytest.raises(sqlite3.DatabaseError, match="Invalid PDF page index"):
            page(idx, published, 2)
        assert pdf_index.validated_count(idx) is None


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE extracted SET page_starts='[1,2,3]'",
        "INSERT OR REPLACE INTO extracted SELECT asset_id,parser,text,'[]',num_chunks,token_count FROM extracted",
    ],
)
def test_replaced_line_table_cannot_inherit_an_old_page(published, store, sql):
    with store.connect(index=True) as idx:
        idx.execute(sql)
        with pytest.raises(sqlite3.DatabaseError):
            page(idx, published, 2)
        assert pdf_index.validated_count(idx) is None


def test_byte_read_and_lookup_share_a_snapshot_during_republication(tmp_path):
    path = tmp_path / "index.sqlite"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        knowledge.init_index(writer)
        with transaction(writer):
            record = add(writer, _pdf(["before", "end"]), path="manual.pdf")

        class Republish(sqlite3.Connection):
            replace = True

            def blobopen(self, *args, **kwargs):
                if self.replace:
                    self.replace = False
                    with transaction(writer):
                        add(writer, _pdf(["after", "more"]), path="manual.pdf")
                return super().blobopen(*args, **kwargs)

        with closing(sqlite3.connect(path, factory=Republish)) as reader:
            reader.execute("PRAGMA query_only=ON")
            assert page(reader, record, 1)["text"] == "before"
            assert page(reader, record, 1)["text"] == "after"


def test_revalidation_before_commit_rejects_a_concurrent_replacement(published, store, monkeypatch):
    with store.connect(index=True) as idx:
        remove_offsets(idx)
    parse = indexes.parse_source

    def racing(*args):
        value = parse(*args)
        with store.connect(index=True) as idx:
            idx.execute("UPDATE extracted SET text=text||'changed'")
        return value

    monkeypatch.setattr(indexes, "parse_source", racing)
    with pytest.raises(HTTPException, match="PDF extraction changed"):
        indexes.backfill_pdf_pages(store)
    with store.connect(index=True) as idx:
        assert idx.execute("SELECT count(*) FROM pdf_page_index").fetchone()[0] == 0


def test_source_edited_during_parse_cannot_reuse_the_original_proof(published, store, monkeypatch):
    with store.connect(index=True) as idx:
        remove_offsets(idx)
    parse = indexes.parse_source

    def changed(*args):
        value = parse(*args)
        with store.connect() as db, transaction(db):
            db.execute("UPDATE assets SET sha256=? WHERE asset_id=?", ("a" * 64, published["asset_id"]))
        return value

    monkeypatch.setattr(indexes, "parse_source", changed)
    with pytest.raises(HTTPException, match="PDF extraction changed"):
        indexes.backfill_pdf_pages(store)
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) == 0


def test_withdrawal_during_backfill_cannot_publish_new_offsets(
    published, store, client, admin, monkeypatch
):
    with store.connect(index=True) as idx:
        remove_offsets(idx)
    parse = indexes.parse_source

    def withdraw(*args):
        value = parse(*args)
        client.delete(
            "/api/v1/admin/docs/" + published["doc_id"], headers={**admin, "If-Match": '"1"'}
        ).raise_for_status()
        return value

    monkeypatch.setattr(indexes, "parse_source", withdraw)
    with pytest.raises(HTTPException, match="PDF extraction changed"):
        indexes.backfill_pdf_pages(store)
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) == 0
    assert indexes.backfill_pdf_pages(store)["documents"] == 0


def test_backfill_rechecks_original_before_repair(published, store):
    with store.connect(index=True) as idx:
        remove_offsets(idx)
    blob_path(store, DIGEST).unlink()
    with pytest.raises(HTTPException, match="Original verification failed"):
        indexes.backfill_pdf_pages(store)
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) == 0


def test_publication_and_discard_follow_the_callers_transaction():
    with closing(sqlite3.connect(":memory:")) as db:
        knowledge.init_index(db)
        with transaction(db):
            record = add(db, _pdf(["left", "", "right"]), path="manual.pdf")
        assert pdf_index.validated_count(db) == 3
        with pytest.raises(RuntimeError), transaction(db):
            add(db, _pdf(["changed"]), path="manual.pdf")
            assert page(db, record, 1)["text"] == "changed"
            assert db.in_transaction
            raise RuntimeError("rollback")
        assert page(db, record, 3)["text"] == "right"
        assert pdf_index.validated_count(db) == 3
        with transaction(db):
            knowledge.discard(db, record["asset_id"])
        assert pdf_index.validated_count(db) == 0 and page(db, record, 1) is None


def test_switch_legacy_rollback_restore_and_withdrawal(published, store, client, admin, tmp_path):
    staged, previous = tmp_path / "candidate", tmp_path / "before"
    assert indexes.build_index(store, staged)["pdf_pages"] == len(PAGES)
    with store.connect(index=True) as idx:
        remove_offsets(idx)
    indexes.switch_index(store, staged, previous=previous)
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx, complete=True) == len(PAGES)
    # A genuinely older bundle has no offset schema and no count in its report.
    path = previous / "index.sqlite"
    with closing(sqlite3.connect(path)) as old:
        remove_offsets(old)
        old.commit()
    report = json.loads((previous / "index.json").read_text())
    del report["pdf_pages"]
    report["index_sha256"] = checksum(path)
    (previous / "index.json").write_text(json.dumps(report))
    indexes.switch_index(store, previous)
    with store.connect(index=True) as idx:
        assert not pdf_index.present(idx)
        assert page(idx, published, 6)["text"] == "Z"
    backup(store, tmp_path / "backup")
    restore(store, tmp_path / "backup", tmp_path / "copy")
    with type(store)(tmp_path / "copy").connect(index=True) as restored:
        assert pdf_index.validated_count(restored, complete=True) == len(PAGES)
        assert page(restored, published, 6)["text"] == "Z"
    assert indexes.backfill_pdf_pages(store)["updated"] == 1
    client.delete(
        "/api/v1/admin/docs/" + published["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    assert run(store, once=True) == {}
    with store.connect(index=True) as idx:
        assert pdf_index.validated_count(idx) == 0 and page(idx, published, 1) is None
    assert indexes.backfill_pdf_pages(store)["documents"] == 0


@pytest.mark.parametrize(
    "change", ["DELETE FROM pdf_page_index", "UPDATE pdf_page_index SET first_line=2"]
)
def test_switch_checks_offsets_even_if_the_database_digest_was_updated(
    published, store, tmp_path, change
):
    staged = tmp_path / "candidate"
    indexes.build_index(store, staged)
    path = staged / "index.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(change)
        conn.commit()
    meta = staged / "index.json"
    report = json.loads(meta.read_text())
    report["index_sha256"] = checksum(path)
    meta.write_text(json.dumps(report))
    with pytest.raises(HTTPException, match="PDF page index"):
        indexes.switch_index(store, staged)
    assert verify(store)["indexed_revisions"] == 1
