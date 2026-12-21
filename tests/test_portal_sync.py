"""Replay the internal connector in a synthetic local store, including a public sibling."""

import json

import pytest
from fastapi import HTTPException

from kb import indexes, knowledge, worker
from kb.db import generation
from kb.originals import lookup, verified_bytes
from ops import center_sync, portal_sync
from ops.center_source import CATALOGS
from ops.portal_source import COLLECTION, prepare
from tests.test_portal_source import commit, repository


def _apply(store, folder, *, withdraw=False):
    preview = portal_sync.refresh(store, folder)
    assert not preview["blocked"]
    return portal_sync.refresh(
        store, folder, expected=preview["preview_sha256"], allow_withdrawals=withdraw
    )


def _rows(store, collection=COLLECTION):
    with store.connect() as db:
        return {
            r[0]: lookup(db, r[1])
            for r in db.execute(
                """SELECT path,asset_id FROM documents d JOIN assets a USING(doc_id)
            WHERE collection=? AND deleted_at IS NULL AND current_revision=revision""",
                (collection,),
            )
        }


def _stamp(store):
    with store.connect() as db:
        return (
            generation(db),
            [
                tuple(row)
                for row in db.execute(
                    "SELECT collection,source_rev,coverage FROM snapshots ORDER BY rowid"
                )
            ],
            db.execute("SELECT count(*) FROM jobs").fetchone()[0],
        )


@pytest.fixture
def revision(tmp_path):
    repo = repository(tmp_path)
    previous = None

    def build(entries):
        nonlocal previous
        rev = commit(repo, entries)
        folder = tmp_path / rev
        prepare(folder, repo, rev, previous)
        previous = rev
        return folder

    return build


def test_only_changed_pages_get_jobs_history_and_explicit_withdrawal(revision, store, admin):
    initial = revision(
        {
            "保持.md": "# 使用服务\n\n无需修改。",
            "修改.md": "# 安装教程\n\n步骤一",
            "旧目录/移动.md": "# 连接指南\n\n移动页面。",
            "移除.md": "# 停用页面\n\n已移除。",
        }
    )
    first = _stamp(store)
    assert portal_sync.refresh(store, initial)["counts"] == {"added": 4}
    assert _stamp(store) == first
    assert _apply(store, initial)["published"] == 4
    assert worker.run(store, once=True) == {"ready": 4}
    before = _rows(store)
    assert all(
        item["source_rev"] == initial.name
        and item["collection"] == item["source"] == item["repo"] == COLLECTION
        and item["path_in_repo"] == "doc/" + path
        for path, item in before.items()
    )
    second = revision(
        {
            "修改.md": "# 安装教程\n\n步骤二",
            "旧目录/移动.md": None,
            "新增目录/手册.md": "# 连接指南\n\n移动页面。",
            "新增目录/新页面.md": "# 配置示例\n\n密码：demo-451",
            "移除.md": None,
        }
    )
    stamp = _stamp(store)
    report = portal_sync.refresh(store, second)
    assert report["counts"] == {"content": 1, "renamed": 1, "added": 1, "withdrawn": 1}
    assert report["unchanged"] == report["redacted"] == 1
    with pytest.raises(HTTPException, match="withdrawals"):
        _apply(store, second)
    assert _stamp(store) == stamp
    applied = _apply(store, second, withdraw=True)
    assert applied["published"] == 3 and applied["withdrawn"] == 1
    assert worker.run(store, once=True) == {"ready": 3}
    after = _rows(store)
    assert after["保持.md"] == before["保持.md"]
    for old, new in (("修改.md", "修改.md"), ("旧目录/移动.md", "新增目录/手册.md")):
        assert after[new]["doc_id"] == before[old]["doc_id"]
        assert after[new]["revision"] == 2 and after[new]["source_rev"] == second.name
        assert after[new]["asset_id"] != before[old]["asset_id"]
    with store.connect() as db:
        assert lookup(db, before["移除.md"]["asset_id"]) is None
        assert (
            verified_bytes(store, db, lookup(db, before["修改.md"]["asset_id"]))
            .decode()
            .endswith("步骤一")
        )
        assert b"demo-451" not in verified_bytes(store, db, after["新增目录/新页面.md"])
    stamp = _stamp(store)
    assert stamp[1][-1] == (COLLECTION, second.name, report["coverage_sha256"])
    again = _apply(store, second)
    assert again["published"] == again["withdrawn"] == 0 and not again["snapshot_changed"]
    assert worker.run(store, once=True) == {} and _stamp(store) == stamp
    assert portal_sync.refresh(store, initial)["blocked"]
    with pytest.raises(HTTPException, match="stale"):
        portal_sync.refresh(store, second, expected=report["preview_sha256"])
    third = revision({})
    same = _apply(store, third)
    assert same["snapshot_changed"] and not same["published"]
    assert _rows(store) == after and worker.run(store, once=True) == {}
    assert _stamp(store)[1][-1][1] == third.name
    fourth = revision({"移除.md": "# 再次发布\n\n新页面。"})
    assert _apply(store, fourth)["published"] == 1
    assert _rows(store)["移除.md"]["doc_id"] != before["移除.md"]["doc_id"]


def test_withdrawal_prunes_all_retired_revisions_even_without_other_jobs(revision, store, admin):
    first = revision({"retired.md": "# 第一版\n\n撤稿。", "kept.md": "# 第一次\n\n保留历史。"})
    _apply(store, first)
    assert worker.run(store, once=True) == {"ready": 2}
    first_edition = _rows(store)
    _apply(store, revision({"retired.md": "# 第二版", "kept.md": "# 第二次"}))
    assert worker.run(store, once=True) == {"ready": 2}
    second_edition = _rows(store)
    _apply(store, revision({"retired.md": None}), withdraw=True)
    with store.connect() as db:
        before = generation(db)
        assert lookup(db, first_edition["retired.md"]["asset_id"]) is None
    for _ in range(2):
        assert worker.run(store, once=True) == {}
        with store.connect() as db, store.connect(index=True) as idx:
            expected = indexes.inventory(db)
            assert set(expected) == {x["kept.md"]["asset_id"] for x in (first_edition, second_edition)}
            indexes.validate(idx, expected, knowledge.PARSER_VERSION)
            assert generation(db).index == before.index + 1
            assert generation(db).catalog == before.catalog
            assert verified_bytes(store, db, first_edition["kept.md"]).decode().endswith("保留历史。")


def test_metadata_change_and_unapproved_candidate_drift(revision, store, admin):
    initial = revision({"一/指南.md": "# 操作手册\n\n第一篇。"})
    _apply(store, initial)
    worker.run(store, once=True)
    old = _rows(store)["一/指南.md"]
    second = revision({"二/指南.md": "# 操作手册\n\n另一篇。"})
    assert portal_sync.refresh(store, second)["counts"] == {"metadata": 1, "added": 1}
    result = _apply(store, second)
    assert result["published"] == 2
    new = _rows(store)["一/指南.md"]
    assert new["revision"] == 2 and new["doc_id"] == old["doc_id"]
    assert new["title"] != old["title"] and new["sha256"] == old["sha256"]
    blob = second / "pages/一/指南.md"
    blob.write_text("改变内容")
    with pytest.raises(HTTPException, match="digest mismatch"):
        portal_sync.refresh(store, second)
    manifest = json.loads((second / "portal.json").read_text())
    manifest["pages"] = manifest["pages"][:1]
    raw = manifest["pages"][0]["path"]
    if raw == "一/指南.md":
        blob.write_text("# 操作手册\n\n第一篇。")
    (second / "portal.json").write_text(json.dumps(manifest))
    blocked = portal_sync.refresh(store, second)
    assert blocked["preview_sha256"] is None
    assert {"reason": "snapshot_content_mismatch"} in blocked["blocked"]


def test_manual_withdrawal_cannot_be_undone_by_same_path_or_identical_move(
    revision, store, client, admin
):
    text = "# 示例入口\n\n演示内容"
    first = revision({"a.md": text, "b.md": "# 保持\n\n不变"})
    _apply(store, first)
    old = _rows(store)["a.md"]
    deleted = client.delete("/api/v1/admin/docs/" + old["doc_id"], headers={**admin, "If-Match": '"1"'})
    assert deleted.status_code == 200
    assert portal_sync.refresh(store, first)["preview_sha256"] is None
    second = revision({"a.md": None, "renamed.md": text})
    blocked = portal_sync.refresh(store, second)
    assert blocked["preview_sha256"] is None
    assert {"reason": "withdrawn_by_admin", "path": "renamed.md"} in blocked["blocked"]


def test_separate_collections_even_for_identical_paths(tmp_path, store, admin):
    repo = repository(tmp_path)
    for name in CATALOGS.values():
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('{"Products":[]}')
    path = "zh_CN/guide/setup.md"
    shared = repo / "static" / path
    shared.parent.mkdir(parents=True)
    shared.write_text("# Product Guide\n\nPublic setup instructions.")
    rev = commit(repo, {path: "# 内部指南\n\n实验步骤"})
    center = tmp_path / "public"
    internal = tmp_path / "private"
    center_sync.prepare(center, repo, rev)
    prepare(internal, repo, rev)
    pin = center_sync.refresh(store, center)["preview_sha256"]
    center_sync.refresh(store, center, expected=pin)
    public = _rows(store, center_sync.COLLECTION)
    with pytest.raises(OSError):
        center_sync.refresh(store, internal)
    with pytest.raises(OSError):
        portal_sync.refresh(store, center)
    with pytest.raises(HTTPException):
        portal_sync.refresh(store, internal, expected=pin)
    _apply(store, internal)
    private = _rows(store)
    assert public == _rows(store, center_sync.COLLECTION)
    assert public[path]["doc_id"] != private[path]["doc_id"]
    assert public[path]["sha256"] != private[path]["sha256"]
    assert private[path]["path_in_repo"] == "doc/" + path
    assert len(_stamp(store)[1]) == 2
    with store.connect() as db:
        assert (
            db.execute("SELECT channel FROM collections WHERE id=?", (COLLECTION,)).fetchone()[0]
            == "sync"
        )


def test_cli_workflow_on_an_isolated_store(tmp_path, store, admin, capsys, monkeypatch):
    root = repository(tmp_path)
    monkeypatch.setenv("KB_HOME", str(store.root))

    def command(*args, expected=0):
        assert portal_sync.main(list(map(str, args))) == expected
        output = capsys.readouterr()
        assert not output.err and "unit-1024" not in output.out
        return json.loads(output.out)

    rev = commit(root, {"a.md": "# 入门\n\npassword=unit-1024"})
    first = tmp_path / "candidate"
    assert command("prepare", first, root, rev)["screened"] == 1
    approval = command("preview", first)["preview_sha256"]
    assert command("apply", first, "--expect", approval)["published"] == 1
    rev2 = commit(root, {"b.md": "# 新增\n\n操作"})
    second = tmp_path / "next"
    assert command("prepare", second, root, rev2, "--previous", rev)["selected"] == 2
    assert command("apply", second, "--expect", approval, expected=2)["status"] == 409
    assert command("preview", second)["counts"] == {"added": 1}


def test_same_screened_bytes_do_not_prove_a_rename(revision, store, admin):
    first = revision({"a.md": "# 配置\n\n口令：sample-one", "b.md": "# 指南\n\n访问入口。"})
    _apply(store, first)
    second = revision({"a.md": None, "moved.md": "# 配置\n\n口令：sample-two"})
    review = portal_sync.refresh(store, second)
    # The raw documents differ even though both copies have the same marker.
    assert review["counts"] == {"added": 1, "withdrawn": 1}
    assert review["changes"][0]["after"] == review["changes"][1]["before"]
    with pytest.raises(HTTPException, match="withdrawals"):
        _apply(store, second)
