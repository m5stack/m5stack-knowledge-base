"""Atomic layout refresh using the synthetic PDF and disposable manifest."""

import fcntl
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from kb import pdf_layout as serving
from ops import pdf_layout_refresh as refresh

pytest_plugins = ("tests.test_pdf_layout_build",)


@pytest.fixture
def job(source, tmp_path, monkeypatch, capsys):
    store, sha, extraction, hints = source
    active = tmp_path / "live.sqlite"
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({sha: "approved"}))
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setenv("KB_PDF_REVIEW_FILE", str(policy))
    monkeypatch.setenv("KB_PDF_LAYOUT", str(active))

    def run(*, fail=False):
        args = [str(hints), str(active)]
        if fail:
            with pytest.raises(SystemExit) as stopped:
                refresh.main(args)
            assert stopped.value.code == 1
        else:
            refresh.main(args)
        logs = capsys.readouterr()
        assert not logs.err and str(tmp_path) not in logs.out
        assert sha not in logs.out and extraction not in logs.out
        assert not list(tmp_path.glob(".refresh-*"))
        data = json.loads(logs.out)
        assert (data["state"] == "error") == fail
        return data

    return SimpleNamespace(
        store=store,
        sha=sha,
        hints=hints,
        hint=hints / (sha + ".json"),
        active=active,
        state=tmp_path / "live.sqlite.refresh.json",
        previous=tmp_path / "live.sqlite.previous",
        policy=policy,
        run=run,
    )


def test_existing_database_without_state_rebuilt_and_served_atomically(job, monkeypatch):
    refresh.pdf_layout.build(job.store, job.active)
    original = job.active.read_bytes()
    with serving._open() as reader:
        old = reader.execute("SELECT blocks FROM layout WHERE page=3").fetchone()
        data = job.run()
        assert reader.execute("SELECT blocks FROM layout WHERE page=3").fetchone() == old
    with serving._open() as reader:
        assert reader.execute("SELECT blocks FROM layout WHERE page=3").fetchone() != old
    assert data["state"] == "published" and data["pages"] == 3
    assert data["mineru_files"] == 1 and data["mineru_added_pages"] == 1
    assert job.previous.read_bytes() == original
    for path in (job.active, job.previous, job.state, job.hints / "daily.lock"):
        assert path.is_file() and not path.stat().st_mode & 0o077
    (job.hints / "daily-status.json").write_text('{"success_files": 2}')
    (job.hints / ("f" * 64 + ".json")).write_text('{"unrelated": 1}')
    monkeypatch.setattr(refresh.pdf_layout, "build", lambda *_: pytest.fail("Already current"))
    assert job.run()["state"] == "unchanged"


def test_cache_removed_then_restored_retains_only_last_previous(job):
    assert job.run()["state"] == "published"
    assert not job.previous.exists()
    first = job.active.read_bytes()
    hint = job.hint.read_bytes()
    job.hint.unlink()
    assert job.run()["mineru_files"] == 0 and job.previous.read_bytes() == first
    second = job.active.read_bytes()
    assert first != second
    job.hint.write_bytes(hint)
    assert job.run()["mineru_files"] == 1 and job.previous.read_bytes() == second
    assert job.run()["state"] == "unchanged"


@pytest.mark.parametrize("change", ["review", "inventory", "state", "active"])
def test_changed_inputs_or_stale_output_hash_cannot_skip(job, change):
    job.run()
    if change == "review":
        job.policy.write_text(json.dumps({job.sha: "intranet_only"}))
    elif change == "inventory":
        with job.store.connect() as db:
            db.execute("UPDATE assets SET parse_status='pending' WHERE doc_id='B'")
    elif change == "state":
        job.state.write_bytes(b"{")
    else:
        with closing(sqlite3.connect(job.active)) as db, db:
            db.execute("DELETE FROM layout WHERE page=2")
    data = job.run()
    assert data["state"] == "published" and data["pages"] == 3
    assert data["mineru_files"] == (change != "review")
    assert data["records"] == (1 if change == "inventory" else 2)
    assert job.run()["state"] == "unchanged"


@pytest.mark.parametrize("failure", ["rejected", "symlink", "empty"])
def test_bad_inputs_keep_previous_outputs(job, failure):
    job.run()
    original, state = job.active.read_bytes(), job.state.read_bytes()
    if failure == "rejected":
        job.hint.write_text(json.dumps({**json.loads(job.hint.read_text()), "model": "wrong"}))
    elif failure == "symlink":
        job.hint.unlink()
        job.hint.symlink_to(job.policy)
    else:
        job.policy.write_text(json.dumps({job.sha: "source_only"}))
    assert job.run(fail=True)["error"] == "ValueError"
    assert not job.previous.exists()
    assert job.active.read_bytes() == original and job.state.read_bytes() == state


@pytest.mark.parametrize(
    "change", ["inventory", "review", "hint", "active", "corrupt", "missing", "stats"]
)
def test_mid_build_changes_and_invalid_output_abort_publication(job, monkeypatch, change):
    job.run()
    original, state = job.active.read_bytes(), job.state.read_bytes()
    hint = job.hint.read_bytes()
    job.hint.unlink()
    real = refresh.pdf_layout.build

    def raced(store, path, cache):
        stats = real(store, path, cache)
        if change == "inventory":
            with store.connect() as db:
                db.execute("UPDATE assets SET parse_status='pending' WHERE doc_id='B'")
        elif change == "review":
            job.policy.write_text(json.dumps({job.sha: "intranet_only"}))
        elif change == "hint":
            job.hint.write_bytes(hint)
        elif change == "active":
            job.active.write_bytes(b"other publisher")
        elif change == "corrupt":
            path.write_bytes(b"broken")
        elif change == "missing":
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE layout SET page=4 WHERE page=2")
        else:
            stats["records"] -= 1
        return stats

    monkeypatch.setattr(refresh.pdf_layout, "build", raced)
    job.run(fail=True)
    assert job.active.read_bytes() == (b"other publisher" if change == "active" else original)
    assert job.state.read_bytes() == state and not job.previous.exists()


def test_crash_after_publication_before_state_forces_revalidation(job, monkeypatch):
    job.run()
    original, state = job.active.read_bytes(), job.state.read_bytes()
    job.hint.unlink()
    replace = refresh.os.replace

    def fail_manifest(src, dest):
        if dest == job.state:
            raise OSError(str(job.state))
        replace(src, dest)

    with monkeypatch.context() as m:
        m.setattr(refresh.os, "replace", fail_manifest)
        job.run(fail=True)
    assert job.active.read_bytes() != original and job.previous.read_bytes() == original
    assert job.state.read_bytes() == state
    assert job.run()["state"] == "published"
    assert job.run()["state"] == "unchanged"


def test_daily_lock_held_prevents_races(job):
    with (job.hints / "daily.lock").open("ab") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert job.run()["state"] == "busy"
    assert not job.active.exists() and not job.state.exists()
