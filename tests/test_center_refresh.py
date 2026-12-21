"""A tiny, local replay with real manifests, revisions, blobs and indexing jobs."""

import hashlib
import json
import socket

import pytest

from benchmarks import check_center_refresh as check
from ops.center_directory import DIRECTORIES, directory_aliases
from ops.center_source import CATALOGS, Bundle, Page
from tests.test_center_source import directories

FIRST, NEXT = "a" * 40, "b" * 40


def snapshot(tmp_path, revision, entries, *, parents=(), aliases=None, resources=None):
    folder = tmp_path / revision
    pages = []
    for name, body in sorted(entries.items()):
        locale, slug = name.split("/")
        path = f"{locale}/guide/{slug}.md"
        content = f"\ufeff# Sample guide\r\n\r\n{body}\r\n".encode()
        target = folder / "pages" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        pages.append(
            Page(
                path=path,
                title="Sample guide",
                sha256=hashlib.sha256(content).hexdigest(),
                original_sha256="c" * 64 if "[REDACTED]" in body else None,
                locale=locale,
                family="guide",
                role="guide",
                aliases=(aliases or {}).get(name, []),
                source_url=f"https://docs.m5stack.com/{path[:-3]}",
            )
        )
    for path, obj in (resources or {}).items():
        entry = DIRECTORIES[path]
        content = json.dumps(obj, indent=2).encode()
        target = folder / "pages" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        pages.append(
            Page(
                path=path,
                **entry._asdict(),
                sha256=hashlib.sha256(content).hexdigest(),
                aliases=directory_aliases(path, content),
                source_url=entry.url,
            )
        )
    bundle = Bundle(
        format="center-v1",
        target=revision,
        parents=list(parents),
        catalog_sha256={lang: "d" * 64 for lang in CATALOGS},
        pages=sorted(pages, key=lambda p: p.path),
        skipped={},
    )
    (folder / "center.json").write_text(bundle.model_dump_json())
    return folder


@pytest.fixture
def pair(tmp_path):
    keep = {"ja/keep": "設定を確認します。[REDACTED]", "en/labels": "Read this unchanged content."}
    source = snapshot(
        tmp_path,
        FIRST,
        {
            **keep,
            "zh_CN/change": "修改前的示例文档。",
            "en/old": "Move this page.",
            "en/retire": "Retire this page.",
        },
    )
    dest = snapshot(
        tmp_path,
        NEXT,
        {
            **keep,
            "zh_CN/change": "修改后的示例文档。",
            "en/moved": "Move this page.",
            "en/extra": "Publish this page.",
        },
        parents=[FIRST],
        aliases={"en/labels": ["Updated alias"]},
    )
    return source, dest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("the local replay must never use existing stores or the network")

    monkeypatch.setattr(check.Store, "from_env", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def test_isolated_replay(pair, tmp_path, monkeypatch, capsys):
    sentinel = tmp_path / "existing"
    sentinel.mkdir()
    monkeypatch.setenv("KB_HOME", str(sentinel))
    assert check.main(list(map(str, pair))) == 0
    assert not list(sentinel.iterdir())
    captured = capsys.readouterr()
    assert not captured.err
    assert all(
        s not in captured.out for s in (str(tmp_path), "guide", "Sample", "Updated alias", "kb_")
    )
    result = json.loads(captured.out)
    assert result["status"] == "passed"
    assert result["changes"] == {"added": 1, "content": 1, "metadata": 1, "renamed": 1, "withdrawn": 1}
    assert result["unchanged"] == 1
    assert result["withdrawal_refusal_checked"]
    assert result["verified_history"] == 3
    for name, folder in zip(("previous", "next"), pair, strict=True):
        data = result[name]
        assert data["source_rev"] == folder.name
        assert data["verified"] == 5
        assert data["screened"] == 1
        assert data["bytes"] == sum(p.stat().st_size for p in folder.rglob("*.md"))
    assert result["previous"]["indexed"] == 5
    assert result["next"]["indexed"] == result["next"]["published"] == 4
    assert result["repeat"] == {"published": 0, "indexed": 0, "snapshot_changed": False}


def test_reviewed_translations_keep_their_storage_and_serving_checks(tmp_path, monkeypatch):
    pages = {"ja/jumper": "A pin", "en/jumper": "B pin"}
    old = snapshot(tmp_path, FIRST, pages)
    new = snapshot(tmp_path, NEXT, {**pages, "ja/jumper": "B pin"}, parents=[FIRST])
    path = "ja/guide/jumper.md"
    old_sha = hashlib.sha256((old / "pages" / path).read_bytes()).hexdigest()
    current_sha = hashlib.sha256((new / "pages" / path).read_bytes()).hexdigest()
    policy = tmp_path / "review.json"
    policy.write_text(json.dumps({path: {old_sha: "wrong_product", current_sha: "approved"}}))
    monkeypatch.setenv("KB_GUIDE_REVIEW_FILE", str(policy))
    result = check.replay(old, new)
    assert result["previous"]["verified"] == result["next"]["verified"] == 2
    assert result["previous"]["held_for_review"] == 1
    assert result["previous"]["ready"] == 1 and result["next"]["ready"] == 2


def test_only_the_changed_download_listing_is_reindexed(tmp_path):
    resources = directories()
    old = snapshot(tmp_path, FIRST, {}, resources=resources)
    resources["json/download.json"]["resource"]["USB Driver"]["list"][0]["Link"] = (
        "https://example.invalid/v2.exe"
    )
    new = snapshot(tmp_path, NEXT, {}, resources=resources, parents=[FIRST])
    result = check.replay(old, new)
    assert result["changes"]["content"] == result["next"]["indexed"] == 1
    assert result["next"]["ready"] == 4
    assert result["unchanged"] == 3


def test_snapshot_without_page_changes(tmp_path):
    entries = {"en/alpha": "Keep all page revisions."}
    result = check.replay(
        snapshot(tmp_path, FIRST, entries), snapshot(tmp_path, NEXT, entries, parents=[FIRST])
    )
    assert result["unchanged"] == 1 and not any(result["changes"].values())
    assert result["next"]["source_rev"] == NEXT
    assert result["next"]["indexed"] == result["next"]["published"] == 0
    assert result["previous"]["coverage_sha256"] == result["next"]["coverage_sha256"]
    assert not result["withdrawal_refusal_checked"]


def test_ambiguous_or_translated_moves_need_explicit_withdrawals(tmp_path):
    old = {"en/one": "Common body", "en/two": "Common body", "en/demo": "Different body"}
    new = {"en/three": "Common body", "ja/demo": "Different body"}
    result = check.replay(
        snapshot(tmp_path, FIRST, old), snapshot(tmp_path, NEXT, new, parents=[FIRST])
    )
    assert result["changes"] == {"added": 2, "content": 0, "metadata": 0, "renamed": 0, "withdrawn": 3}
    assert result["withdrawal_refusal_checked"]
    assert result["verified_history"] == 0


def test_missing_parent_or_corrupt_page_stops_replay(pair, tmp_path, capsys):
    unrelated = snapshot(tmp_path, "c" * 40, {"en/unrelated": "Unrelated publication."})
    assert check.main([str(pair[0]), str(unrelated)]) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "failed", "check": "parent"}
    (pair[1] / "pages/en/guide/moved.md").write_bytes(b"corrupted")
    assert check.main(list(map(str, pair))) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "failed", "check": "source_or_store"}


def test_reject_incorrect_preview_even_if_counts_match(pair, monkeypatch):
    actual = check.refresh

    def reordered(*args, **kwargs):
        result = actual(*args, **kwargs)
        if result["previous"] == FIRST and not kwargs:
            a, b = result["changes"][:2]
            a["path"], b["path"] = b["path"], a["path"]
        return result

    monkeypatch.setattr(check, "refresh", reordered)
    with pytest.raises(check.Mismatch, match="planned_changes"):
        check.replay(*pair)


def test_reject_unnecessary_reindex_on_repeat(pair, monkeypatch):
    run = check.worker.run

    def unexpected(*args, **kwargs):
        return run(*args, **kwargs) or {"ready": 1}

    monkeypatch.setattr(check.worker, "run", unexpected)
    with pytest.raises(check.Mismatch, match="worker"):
        check.replay(*pair)


def test_reject_residual_text_even_if_the_generation_advanced(pair, monkeypatch):
    from kb.db import advance

    def leave_text(db, index):
        if db.execute("SELECT 1 FROM documents WHERE deleted_at IS NOT NULL").fetchone():
            advance(db, "index_generation")

    monkeypatch.setattr(check.worker, "prune_withdrawn", leave_text)
    with pytest.raises(check.Mismatch, match="indexed_assets"):
        check.replay(*pair)


def test_reject_mistagged_previous_revision(pair, monkeypatch):
    authorize = check.files.authorize_asset

    def incorrect(*args, **kwargs):
        item = authorize(*args, **kwargs)
        if item["revision"] != item["current_revision"]:
            return {**item, "source_rev": NEXT}
        return item

    monkeypatch.setattr(check.files, "authorize_asset", incorrect)
    with pytest.raises(check.Mismatch, match="historical_revision"):
        check.replay(*pair)


def test_reject_missing_search_rows_even_if_jobs_are_ready(pair, monkeypatch):
    worker = check.worker.run

    def corrupt(store, **kwargs):
        result = worker(store, **kwargs)
        with store.connect(index=True) as db:
            db.execute("DELETE FROM center_fts")
        return result

    monkeypatch.setattr(check.worker, "run", corrupt)
    with pytest.raises(check.Mismatch, match="search_index"):
        check.replay(*pair)


def test_argument_errors_never_echo_input(pair, capsys):
    with pytest.raises(SystemExit) as error:
        check.main([*map(str, pair), "--service", "sensitive argument"])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert "sensitive" not in output.err and str(pair[0]) not in output.err
