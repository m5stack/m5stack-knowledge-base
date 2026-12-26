"""End-to-end synchronization with actual Git, SQLite, job publication, HTTP and MCP."""

import hashlib
import json
import subprocess

import pytest
from fastapi import HTTPException

from kb import worker
from kb.db import generation, transaction
from ops import center_sync
from ops.center_source import CATALOGS, COLLECTION, prepare

A = "zh_CN/guide/alpha.md"
B = "en/guide/alpha.md"
C = "ja/guide/hello.md"
D = "zh_CN/guide/v2/new.md"
ZH = "# Entry One\n\n## 设置\n\n选择 DemoSetup，然后连接设备。\n"
EN = "# Entry Two\n\n## Setup\n\nFollow DemoSetup.\n"
JA = "# Entry Three\n\n## ガイド\n\n設定を確認します。\n"


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()

    def git(*args):
        return (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=repo,
            )
            .decode()
            .strip()
        )

    git("init", "--quiet")
    for name in CATALOGS.values():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"Products":[]}')
    previous = None

    def revision(changes):
        nonlocal previous
        for path, data in changes.items():
            target = repo / "static" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if data is None:
                target.unlink()
            else:
                target.write_text(data, encoding="utf-8")
        git("add", "static")
        git("commit", "--allow-empty", "--quiet", "-m", "revision")
        rev = git("rev-parse", "HEAD")
        folder = tmp_path / rev
        prepare(folder, repo, rev, [previous] if previous else [])
        previous = rev
        return folder

    return revision


def apply(store, folder, *, allow_withdrawals=False):
    report = center_sync.refresh(store, folder)
    assert not report["blocked"]
    return center_sync.refresh(
        store, folder, expected=report["preview_sha256"], allow_withdrawals=allow_withdrawals
    )


def data(store):
    with store.connect() as db:
        return {
            row["path"]: dict(row)
            for row in db.execute(
                """SELECT d.doc_id,d.path,a.asset_id,a.revision,a.sha256,a.metadata FROM documents d
               JOIN assets a USING(doc_id) WHERE d.collection=? AND d.current_revision=a.revision
               AND d.deleted_at IS NULL""",
                (COLLECTION,),
            )
        }


def state(store):
    with store.connect() as db:
        return (
            generation(db),
            tuple(db.execute("SELECT * FROM snapshots")),
            db.execute("SELECT count(*) FROM jobs").fetchone()[0],
        )


def test_snapshot_move_update_retire_reappear_and_replay(source, client, store, key):
    first = source({A: ZH, B: EN, C: JA})
    initially = state(store)
    report = center_sync.refresh(store, first)
    assert report["counts"] == {"added": 3}
    assert state(store) == initially
    assert not list((store.root / "sources").iterdir())
    assert apply(store, first)["published"] == 3
    assert worker.run(store, once=True) == {"ready": 3}
    old = data(store)
    stamp = state(store)
    replay = apply(store, first)
    assert replay["published"] == replay["withdrawn"] == 0 and not replay["snapshot_changed"]
    assert state(store) == stamp
    who = key(
        scopes=["files.read", "search", "text.read"],
        files_collections=[COLLECTION],
        search_collections=[COLLECTION],
        text_collections=[COLLECTION],
    )

    def original(row):
        return client.get("/api/v1/files/" + row["asset_id"] + "/original", headers=who)

    def text(row):
        return client.get(f"/api/v1/docs/{row['doc_id']}/revisions/{row['revision']}/text", headers=who)

    assert original(old[B]).content == EN.encode()
    second = source({A: None, D: ZH, B: None, C: JA + "update\n"})
    preview = center_sync.refresh(store, second)
    assert preview["counts"] == {"renamed": 1, "withdrawn": 1, "content": 1}
    with pytest.raises(HTTPException, match="withdrawals"):
        apply(store, second)
    assert state(store) == stamp
    done = apply(store, second, allow_withdrawals=True)
    assert (done["published"], done["withdrawn"]) == (2, 1)
    assert worker.run(store, once=True) == {"ready": 2}
    after = data(store)
    assert set(after) == {D, C} and after[D]["doc_id"] == old[A]["doc_id"] and after[D]["revision"] == 2
    assert after[C]["revision"] == 2 and original(after[C]).content == (JA + "update\n").encode()
    assert original(old[B]).status_code == text(old[B]).status_code == 404
    assert text(old[A]).json()["text"] == ZH and text(old[C]).json()["text"] == JA
    assert original(after[D]).content == ZH.encode()
    assert center_sync.refresh(store, first)["blocked"]
    with pytest.raises(HTTPException):
        center_sync.refresh(store, second, expected=preview["preview_sha256"], allow_withdrawals=True)
    # No-op changes in another tree advance the snapshot, never the page citation.
    third = source({})
    unchanged = apply(store, third)
    assert unchanged["snapshot_changed"] and unchanged["published"] == 0
    assert data(store) == after
    assert client.get("/api/v1/center", headers=who).json()["source_rev"] == third.name
    # A path may be reused after a move or upstream withdrawal. Old retired IDs stay private.
    fourth = source({B: EN + "new edition", A: "## Not the same page\n\nNew instructions\n"})
    assert apply(store, fourth)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    latest = data(store)
    assert (
        len(latest) == 4
        and latest[B]["doc_id"] != old[B]["doc_id"]
        and latest[A]["doc_id"] != old[A]["doc_id"]
    )
    assert original(old[B]).status_code == text(old[B]).status_code == 404
    assert original(latest[B]).content == (EN + "new edition").encode()


def test_preview_rejects_same_revision_drift_and_corrupt_inputs(source, store, admin):
    folder = source({A: ZH})
    preview = center_sync.refresh(store, folder)
    page = folder / "pages" / A
    page.write_text("changed")
    with pytest.raises((HTTPException, ValueError)):
        center_sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert not data(store)
    page.write_text(ZH)
    apply(store, folder)
    before = state(store)
    altered = ZH + "new"
    page.write_text(altered)
    payload = json.loads((folder / "center.json").read_text())
    payload["pages"][0]["sha256"] = hashlib.sha256(altered.encode()).hexdigest()
    (folder / "center.json").write_text(json.dumps(payload))
    assert "snapshot_content_mismatch" in [
        v["reason"] for v in center_sync.refresh(store, folder)["blocked"]
    ]
    assert state(store) == before


def test_manual_withdrawal_is_never_automatically_undone(source, client, admin, store):
    a = source({A: ZH, C: JA})
    apply(store, a)
    before = data(store)[A]
    response = client.delete(
        "/api/v1/admin/docs/" + before["doc_id"], headers={**admin, "If-Match": '"1"'}
    )
    assert response.status_code == 200
    report = center_sync.refresh(store, source({A: ZH + "update"}))
    assert report["preview_sha256"] is None
    assert {"path": A, "reason": "withdrawn_by_admin"} in report["blocked"]


def test_staging_race_cannot_partially_publish(source, store, admin, monkeypatch):
    folder = source({A: ZH, B: EN})
    apply(store, folder)
    old = data(store)
    next_snapshot = source({A: ZH + "changed", C: JA})
    pin = center_sync.refresh(store, next_snapshot)["preview_sha256"]
    stage = center_sync.stage

    def raced(*args):
        blob = stage(*args)
        with store.connect() as db, transaction(db):
            db.execute("UPDATE collections SET show_path=0 WHERE id=?", (COLLECTION,))
        return blob

    monkeypatch.setattr(center_sync, "stage", raced)
    with pytest.raises(HTTPException, match="during staging"):
        center_sync.refresh(store, next_snapshot, expected=pin)
    assert data(store) == old


def test_duplicate_moves_are_not_guessed(source, admin, store):
    apply(store, source({A: ZH, D: ZH}))
    folder = source({A: None, D: None, "zh_CN/guide/beta.md": ZH})
    assert center_sync.refresh(store, folder)["counts"] == {"withdrawn": 2, "added": 1}


def test_exact_graphics_method_offers_only_a_reviewable_declaration(source, client, store, key):
    path = "zh_CN/arduino/m5gfx/m5gfx_image.md"
    page = """# 图像绘制

### drawBmpFile

```cpp
void drawBmpFile(T &fs, const char *path)
```

### drawBmp

```cpp
bool drawBmp(const uint8_t *data, uint32_t len)
```
"""
    folder = source({path: page, A: page.replace("bool", "int")})
    apply(store, folder)
    worker.run(store, once=True)

    def lookup(q, allowed=COLLECTION, **options):
        headers = key(scopes=["search"], search_collections=[allowed, "uiflow2-docs"])
        body = {"q": q, "retrieval": "local", **options}
        return client.post("/api/v1/search", json=body, headers=headers).raise_for_status().json()

    for query, name in (
        ("M5GFX drawBmp 参数", "drawBmp"),
        ("M5GFX drawBmpFile 从文件读取", "drawBmpFile"),
    ):
        answer = lookup(query)
        assert answer["outcome"] == "insufficient_evidence" and answer["review_required"]
        (row,) = answer["results"]
        assert row["heading"] == name and name + "(" in row["snippet"]
        assert row["citation"]["source_rev"] == folder.name and "links" not in row["citation"]
        assert row["review_required"] and not row["snippet"].startswith("int ")
        assert not lookup(query, "products-docs")["results"]
        assert not lookup(query, filters={"family": "unit"})["results"]
    # Preserve existing hits and respect explicit collection routing.
    scoped = lookup("M5GFX drawBmp 参数", collections=[COLLECTION])
    assert scoped["outcome"] == "found" and scoped["results"]
    assert scoped["retrieval"]["reason"] == "docs_center"
    for query in ("UIFlow2 M5GFX drawBmp 参数", "M5GFX drawBmpExtra 参数", "other.drawBmp 参数"):
        assert lookup(query)["retrieval"]["reason"] != "m5gfx_declarations"
