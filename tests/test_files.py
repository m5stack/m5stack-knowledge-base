import concurrent.futures
import hashlib
import json

import pytest

from kb.importer import Source, sync
from kb.originals import blob_path

BASE = "/api/v1"
DOC = BASE + "/collections/progress/docs/status"
FIND = BASE + "/files/search"


def asset_url(receipt):
    return f"{BASE}/files/{receipt['asset_id']}/original"


def test_conditional_publish_rollback_and_delete(client, key, admin):
    author = key(scopes=["write"], write_docs=[{"collection": "progress", "doc_key": "status"}])
    reader = key(scopes=["files.read"], files_collections=["progress"])
    body = {"markdown": "original", "metadata": {"product": "King"}}
    assert client.put(DOC + "x", headers=author, json=body).status_code == 403
    one = client.put(DOC, headers=author, json=body).json()
    assert one["revision"] == 1
    assert (
        client.get(BASE + "/jobs/" + one["job_id"], headers=author).json()["parse_status"] == "pending"
    )
    assert client.get(asset_url(one), headers=author).status_code == 403
    assert client.get(asset_url(one), headers=admin).status_code == 403
    assert client.put(DOC, headers=author, json=body).status_code == 428
    headers = {**author, "If-Match": '"1"'}
    assert client.put(DOC, headers=headers, json={**body, "expected_revision": 2}).status_code == 400
    assert client.put(DOC, headers=headers, json=body).json()["status"] == "unchanged"

    def competing_write(content):
        return client.put(DOC, headers=headers, json={"markdown": content})

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(competing_write, ["Monday", "Tuesday"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    two = next(r.json() for r in responses if r.status_code == 200)
    assert two["revision"] == 2 and two["asset_id"] != one["asset_id"]
    assert client.get(asset_url(two), headers=reader).content in (b"Monday", b"Tuesday")
    assert client.get(asset_url(one), headers=reader).content == b"original"
    action = f"{BASE}/admin/docs/{one['doc_id']}"
    three = client.post(
        action + "/rollback", headers=admin, json={"expected_revision": 2, "revision": 1}
    ).json()
    assert (
        three["revision"] == 3 and client.get(asset_url(three), headers=reader).content == b"original"
    )
    assert client.delete(action, headers=admin).status_code == 428
    assert client.delete(action, headers={**admin, "If-Match": '"2"'}).status_code == 409
    assert client.delete(action, headers={**admin, "If-Match": '"3"'}).status_code == 200
    for r in (one, two, three):
        assert client.get(asset_url(r), headers=reader).status_code == 404
    assert (
        client.post(FIND, headers=reader, json={"q": "King", "include_history": True}).json()["results"]
        == []
    )
    assert client.put(DOC, headers=author, json=body).status_code == 409


def test_uploads_and_integrity(client, key, store):
    editor = key(
        scopes=["files.read", "write"], files_collections=["progress"], write_collections=["progress"]
    )
    writer = key(scopes=["write"], write_prefixes=[{"collection": "progress", "prefix": "team/"}])
    data = b"one"

    def upload(name, path, identity=editor):
        return client.post(
            BASE + "/collections/progress/files",
            headers=identity,
            files={"file": (name, data)},
            data={"metadata": json.dumps({"path": path})},
        )

    assert upload("f.md", "team/../f.md").status_code == 400
    assert upload("f.md", "bad/f.md", writer).status_code == 403
    assert upload("f.pdf", "f.pdf").status_code == 415
    assert upload("f.exe", "f.exe").status_code == 415
    first = upload("f.md", "team/f.md", writer)
    assert first.status_code == 202
    other = upload("f.md", "other/f.md").json()
    assert upload("f.md", "team/f.md").status_code == 409
    assert first.json()["asset_id"] != other["asset_id"]
    sha = hashlib.sha256(data).hexdigest()
    assert len(list((store.root / "sources").glob("*/*"))) == 1
    assert client.get(asset_url(other), headers=editor).headers["X-Content-SHA256"] == sha
    q = {"filters": {"filename": "f.md"}, "limit": 1}
    page = client.post(FIND, headers=editor, json=q).json()
    assert page["outcome"] == "ambiguous" and page["total"] == 2 and "links" not in page["results"][0]
    next_q = {**q, "cursor": page["next_cursor"]}
    assert client.post(FIND, headers=editor, json=next_q).json()["next_cursor"] is None
    assert client.post(FIND, headers=editor, json={**next_q, "limit": 2}).status_code == 409
    assert (
        client.post(
            FIND, headers=key(scopes=["files.read"], files_collections=["progress"]), json=next_q
        ).status_code
        == 409
    )
    blob = blob_path(store, sha)
    blob.chmod(0o600)
    blob.write_bytes(b"two")
    assert client.get(asset_url(other), headers=editor).status_code == 503
    assert client.get(asset_url(first.json()), headers=editor).status_code == 410
    assert client.post(FIND, headers=editor, json=next_q).status_code == 409
    page = client.post(FIND, headers=editor, json={**q, "selection": "list"}).json()
    assert page["results"][0]["availability"] == "unavailable" and "links" not in page["results"][0]


def test_scan_atomic_no_inferred_delete(client, store, key, tmp_path):
    reader = key(scopes=["files.read"], files_collections=["products-docs"])
    policy = {"collection": "products-docs", "source": "allowlist", "source_rev": "one", "root": "."}
    one = Source(**policy, entries=[{"path": "one.md"}])
    (tmp_path / "one.md").write_text("one")
    assert sync(store, one, tmp_path)["changed"] == 1
    assert sync(store, one, tmp_path)["changed"] == 0
    (tmp_path / "one.md").write_text("changed")
    both = Source(**policy, entries=[{"path": "one.md"}, {"path": "two.md"}])
    with pytest.raises(FileNotFoundError):
        sync(store, both, tmp_path)
    (tmp_path / "two.md").symlink_to("one.md")
    with pytest.raises(OSError):
        sync(store, both, tmp_path)
    row = client.post(FIND, headers=reader, json={"q": "one.md"}).json()["results"][0]
    assert row["revision"] == 1 and client.get(asset_url(row), headers=reader).content == b"one"


def test_reports(client, key):
    user = key(
        scopes=["files.read", "write"],
        files_collections=["daily-reports"],
        write_collections=["daily-reports"],
    )
    meta = {"author_id": "example", "report_date": "2026-12-15"}
    url = BASE + "/collections/daily-reports/docs/report:example:2026-12-15"
    assert client.put(url, headers=user, json={"markdown": "one", "metadata": meta}).status_code == 200
    assert client.post(FIND, headers=user, json={"q": "example"}).json()["results"] == []
    request = {
        "collections": ["daily-reports"],
        "filters": {"author": "example", "doc_date": "2026-12-15"},
    }
    assert client.post(FIND, headers=user, json=request).json()["total"] == 1
    assert client.get(BASE + "/files?collection=daily-reports", headers=user).status_code == 400
    del request["filters"]["doc_date"]
    assert client.post(FIND, headers=user, json=request).status_code == 400


def test_same_revision_replay_cannot_override_newer_import(store, admin, tmp_path):
    from fastapi import HTTPException

    page = tmp_path / "one.md"

    def load(rev, expected, text):
        page.write_text(text)
        source = Source(
            collection="products-docs",
            source="scan",
            source_rev=rev,
            expected_snapshot=expected,
            root=".",
            entries=[{"path": page.name}],
        )
        return sync(store, source, tmp_path)

    first = load("one", None, "initial")["snapshot"]
    second = load("two", first, "release")["snapshot"]
    assert load("two", first, "release")["snapshot"] == second
    third = load("two", second, "correction")["snapshot"]
    with pytest.raises(HTTPException, match="expected_snapshot"):
        load("two", first, "release")
    assert load("two", second, "correction")["snapshot"] == third
    with store.connect() as db:
        assert db.execute("SELECT current_revision FROM documents").fetchone()[0] == 3
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 3


@pytest.mark.parametrize("damage", ["missing", "digest", "length", "previous"])
def test_import_rechecks_originals_before_commit(store, admin, tmp_path, monkeypatch, damage):
    from fastapi import HTTPException

    from kb import importer

    source = Source(
        collection="products-docs",
        source="demo",
        source_rev="one",
        root=".",
        entries=[{"path": "guide.md"}],
    )
    page = tmp_path / "guide.md"
    page.write_bytes(b"old")
    snapshot = sync(store, source, tmp_path)["snapshot"]
    page.write_bytes(b"new")
    stage = importer.stage

    def tamper(*args):
        blob = stage(*args)
        sha = hashlib.sha256(b"old").hexdigest() if damage == "previous" else blob.sha256
        target = blob_path(store, sha)
        target.unlink()
        if damage in ("digest", "length"):
            target.write_bytes(b"bad" if damage == "digest" else b"new!")
        return blob

    monkeypatch.setattr(importer, "stage", tamper)
    with pytest.raises(HTTPException, match="Originals changed") as blocked:
        sync(store, source, tmp_path)
    assert blocked.value.status_code == 409
    with store.connect() as db:
        assert [row[0] for row in db.execute("SELECT id FROM snapshots")] == [snapshot]
        assert [row[0] for row in db.execute("SELECT revision FROM assets")] == [1]


def test_read_local_closes_directory_descriptors(tmp_path, monkeypatch):
    import os

    from fastapi import HTTPException

    from kb.importer import read_local

    (tmp_path / "directory").mkdir()
    opened = set()
    original_open, original_close = os.open, os.close

    def track(*args, **kwargs):
        fd = original_open(*args, **kwargs)
        opened.add(fd)
        return fd

    def release(fd):
        original_close(fd)
        opened.discard(fd)

    monkeypatch.setattr(os, "open", track)
    monkeypatch.setattr(os, "close", release)
    for _ in range(10):
        with pytest.raises(HTTPException, match="regular file"):
            read_local(tmp_path, "directory", 100)
        assert not opened
