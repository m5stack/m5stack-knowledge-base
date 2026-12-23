import json
import sqlite3

import pytest
from fastapi import HTTPException

from kb import knowledge, pdf_index
from kb.db import generation, transaction
from kb.indexes import build_index, switch_index
from kb.originals import publish, stage
from kb.recovery import checksum, verify
from kb.worker import run
from tests.test_knowledge import _pdf

URL = "/api/v1"
DOC = URL + "/collections/progress/docs/"


@pytest.fixture
def editor(key):
    return key(
        scopes=["write", "files.read", "text.read", "search"],
        write_collections=["progress"],
        search_collections=["progress"],
        files_collections=["progress"],
        text_collections=["progress"],
    )


def edit(client, user, name, value, revision=0):
    return (
        client.put(
            DOC + name,
            headers=user,
            json={"markdown": value, "expected_revision": revision},
        )
        .raise_for_status()
        .json()
    )


def read(client, user, item):
    url = f"{URL}/docs/{item['doc_id']}/revisions/{item['revision']}/text"
    return client.get(url, headers=user)


def search(client, user, q):
    return client.post(URL + "/search", headers=user, json={"q": q}).raise_for_status().json()


def test_swap_history_and_rollback_preserve_live_authority(
    store, client, key, admin, editor, tmp_path, monkeypatch
):
    old = key(scopes=["search"], search_collections=["progress"])
    actor = client.get(URL + "/me", headers=old).json()["id"]
    first = edit(client, editor, "story", "snowflake")
    gone = edit(client, editor, "withdrawn", "willdisappear")
    assert run(store, once=True) == {"ready": 2}
    second = edit(client, editor, "story", "sundial", 1)
    assert run(store, once=True) == {"ready": 1}
    client.delete(
        URL + "/admin/docs/" + gone["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    base_version = knowledge.PARSER_VERSION
    candidate, previous = tmp_path / "staged", tmp_path / "saved"
    with store.connect() as db:
        before = generation(db)
    with monkeypatch.context() as patch:
        patch.setattr(knowledge, "PARSER_VERSION", "next")
        report = build_index(store, candidate)
        assert report["indexed_revisions"] == 2
        assert not (candidate / "manifest.sqlite").exists()
        client.post(URL + f"/admin/keys/{actor}/revoke", headers=admin).raise_for_status()
        promoted = switch_index(store, candidate, previous=previous)
        assert promoted["index_generation"] == before.index + 1
        assert verify(store)["catalog_generation"] == before.catalog
        assert read(client, editor, first).json()["text"] == "snowflake"
        assert read(client, editor, second).json()["text"] == "sundial"
        assert search(client, editor, "snowflake")["total"] == 0
        after = search(client, editor, "sundial")["results"][0]["citation"]
        assert after["parser_version"] == "next" and after["asset_id"] == second["asset_id"]
        for bundle in [previous, candidate]:
            assert {p.name for p in bundle.iterdir()} == {"index.json", "index.sqlite"}
            conn = sqlite3.connect((bundle / "index.sqlite").as_uri() + "?immutable=1", uri=True)
            try:
                rows = set(conn.execute("SELECT asset_id FROM extracted"))
                assert rows == {(first["asset_id"],), (second["asset_id"],)}
            finally:
                conn.close()
        with pytest.raises(HTTPException):
            switch_index(store, previous)
        switch_index(store, previous, parser=base_version)
    assert verify(store)["indexed_revisions"] == 2
    assert read(client, editor, first).json()["text"] == "snowflake"
    assert read(client, editor, gone).status_code == 404
    assert client.get(URL + "/me", headers=old).status_code == 401
    assert search(client, editor, "willdisappear")["total"] == 0


def test_replays_work_during_parse_and_rejects_late_changes(
    store, client, editor, admin, tmp_path, monkeypatch
):
    gone = edit(client, editor, "first", "different")
    run(store, once=True)
    original = knowledge.parse

    def concurrent(asset, data):
        monkeypatch.setattr(knowledge, "parse", original)
        edit(client, editor, "second", "readyduringbuild")
        run(store, once=True)
        client.delete(
            URL + "/admin/docs/" + gone["doc_id"], headers={**admin, "If-Match": '"1"'}
        ).raise_for_status()
        return original(asset, data)

    monkeypatch.setattr(knowledge, "parse", concurrent)
    candidate = tmp_path / "new"
    assert build_index(store, candidate)["passes"] == 2
    switch_index(store, candidate)
    assert read(client, editor, gone).status_code == 404
    assert search(client, editor, "readyduringbuild")["total"] == 1
    edit(client, editor, "third", "tooquick")
    run(store, once=True)
    with pytest.raises(HTTPException, match="Ready revisions changed"):
        switch_index(store, candidate)
    assert search(client, editor, "tooquick")["total"] == 1


def test_staging_failure_or_damaged_index_never_replaces_live_data(
    store, client, editor, tmp_path, monkeypatch
):
    entry = edit(client, editor, "page", "useful")
    run(store, once=True)
    dest = tmp_path / "bundle"
    with monkeypatch.context() as patch:

        def fail(*args):
            raise ValueError("source text")

        patch.setattr(knowledge, "parse", fail)
        with pytest.raises(ValueError, match="Previously indexed"):
            build_index(store, dest)
        assert not dest.exists()
    assert read(client, editor, entry).json()["text"] == "useful"
    build_index(store, dest)
    with pytest.raises(HTTPException):
        switch_index(store, dest, previous=dest)
    with pytest.raises(HTTPException):
        build_index(store, dest)
    with (dest / "index.sqlite").open("ab") as out:
        out.write(b"unexpected")
    with pytest.raises(HTTPException, match="Invalid index digest"):
        switch_index(store, dest)
    assert verify(store)["indexed_revisions"] == 1
    assert search(client, editor, "useful")["total"] == 1


def test_invalid_citations_and_missing_entries_are_rejected(store, editor, client, tmp_path):
    edit(client, editor, "page", "useful")
    run(store, once=True)
    for name, sql in (
        ("empty", "DELETE FROM extracted"),
        ("line", "UPDATE chunks SET line_start = 0"),
        ("end", "UPDATE chunks SET line_end = 9999"),
        ("page", "UPDATE chunks SET page = 3"),
        ("missing", "DELETE FROM chunks_fts"),
    ):
        dest = tmp_path / name
        build_index(store, dest)
        db = sqlite3.connect(dest / "index.sqlite")
        try:
            db.execute(sql)
            db.commit()
        finally:
            db.close()
        file = dest / "index.json"
        report = json.loads(file.read_text())
        report["index_sha256"] = checksum(dest / "index.sqlite")
        file.write_text(json.dumps(report))
        with pytest.raises(HTTPException):
            switch_index(store, dest)
        assert search(client, editor, "useful")["total"] == 1


def test_queued_work_survives_an_index_switch(store, editor, client, tmp_path):
    edit(client, editor, "old", "subzero")
    run(store, once=True)
    dest = tmp_path / "staged"
    build_index(store, dest)
    pending = edit(client, editor, "new", "summer")
    switch_index(store, dest)
    assert read(client, editor, pending).status_code == 409
    assert run(store, once=True) == {"ready": 1}
    assert search(client, editor, "summer")["total"] == 1
    assert search(client, editor, "subzero")["total"] == 1


@pytest.mark.parametrize(
    "damage,reason",
    [
        ("DELETE FROM chunks_fts", "Incomplete full-text"),
        ("DROP TABLE chunks_fts", "Missing full-text"),
        ("UPDATE extracted SET num_chunks=num_chunks+1", "Invalid index citations"),
        ("UPDATE chunks SET line_end=10000", "Invalid index citations"),
        ("UPDATE facts SET header_line=line", "Invalid index citations"),
        ("INSERT INTO center_fts(rowid) SELECT id FROM chunks", "Incomplete full-text"),
    ],
)
def test_live_verify_detects_incomplete_ready_index(store, client, editor, damage, reason):
    edit(
        client, editor, "story", "# Scout7\n## 规格参数\n|规格|参数|\n|--|--|\n|Flash|8 MB|\n\nSundial"
    )
    assert run(store, once=True) == {"ready": 1}
    assert verify(store)["indexed_revisions"] == 1
    assert search(client, editor, "Sundial")["total"] == 1
    with store.connect(index=True) as idx:
        assert idx.execute(damage).rowcount != 0
    if damage.startswith("DELETE"):
        assert search(client, editor, "Sundial")["total"] == 0
    with pytest.raises(HTTPException, match=reason) as failure:
        verify(store)
    assert failure.value.status_code == 409


def test_live_verify_ignores_retired_rows_but_checks_ready_history(store, client, editor, admin):
    old = edit(client, editor, "story", "First")
    gone = edit(client, editor, "gone", "Withdrawn")
    run(store, once=True)
    edit(client, editor, "story", "Second", revision=1)
    run(store, once=True)
    client.delete(
        URL + "/admin/docs/" + gone["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    with store.connect(index=True) as idx:
        assert idx.execute(
            "UPDATE chunks SET line_start=0 WHERE asset_id=?", (gone["asset_id"],)
        ).rowcount
        assert verify(store)["indexed_revisions"] == 2
        idx.execute(
            "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)",
            (old["asset_id"],),
        )
    with pytest.raises(HTTPException, match="Incomplete full-text"):
        verify(store)


def test_live_verify_checks_manifest_parser_stamp(store, client, editor):
    edit(client, editor, "story", "Sundial")
    assert run(store, once=True) == {"ready": 1}
    with store.connect() as db:
        db.execute("UPDATE assets SET indexed_version=NULL")
    with pytest.raises(HTTPException, match="Stale index version"):
        verify(store)


@pytest.mark.parametrize("revision", [1, 2])
def test_live_pdf_verify_scopes_pages_to_ready_history(store, client, admin, revision):
    def add(name, previous=0):
        path = name + ".pdf"
        data = _pdf([name, f"page revision {previous + 1}"])
        with store.connect() as db, transaction(db):
            return publish(
                db, "products-docs", name, {"path": path}, stage(store, path, data), expected=previous
            )

    old, gone = add("live"), add("retired")
    assert run(store, once=True) == {"ready": 2}
    current = add("live", 1)
    assert run(store, once=True) == {"ready": 1}
    client.delete(
        URL + "/admin/docs/" + gone["doc_id"], headers={**admin, "If-Match": '"1"'}
    ).raise_for_status()
    assert verify(store)["indexed_revisions"] == 2
    with store.connect(index=True) as idx:
        delete = "DELETE FROM pdf_page_index WHERE asset_id=? AND page=2"
        assert idx.execute(delete, (gone["asset_id"],)).rowcount == 1
        assert verify(store)["indexed_revisions"] == 2
        assert pdf_index.validated_count(idx, complete=True) is None
        target = old if revision == 1 else current
        assert idx.execute(delete, (target["asset_id"],)).rowcount == 1
    with pytest.raises(HTTPException, match="Invalid PDF page index") as error:
        verify(store)
    assert error.value.status_code == 409
