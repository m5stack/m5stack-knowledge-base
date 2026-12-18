"""Portable replay tests plus the real Git integration when the pinned objects exist."""

import hashlib
import json
from pathlib import Path

import pytest

from benchmarks import check_history as history
from kb import importer


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    # Never direct a retry to the process's normal credentials, service or state.
    outside = tmp_path / "unrelated"
    monkeypatch.setenv("KB_HOME", str(outside))
    monkeypatch.setenv("KB_TOKEN_FILE", str(outside / "unused"))
    monkeypatch.setenv("BASE_URL", "https://unused.invalid")
    monkeypatch.setenv("KB_REQUESTS_PER_MINUTE", "6000")
    yield tmp_path
    assert not outside.exists()


def check_report(report):
    assert report["passed"] is True, report
    assert report["transport"] == "loopback"
    assert report["protocols"] == ["http", "mcp"]
    assert report["paired_checks"] >= 100
    assert [e["step"] for e in report["events"]] == [
        "initial",
        "content_update",
        "metadata_only",
        "rollback",
    ]
    assert [e["revision"] for e in report["events"]] == [1, 2, 3, 4]
    assert [e["sku"] for e in report["events"]] == [None, None, "K128", None]
    assert [e["older_pins_verified"] for e in report["events"]] == [0, 1, 2, 3]
    assert all(e["pending_hits"] == 0 for e in report["events"])
    assert report["reindex_consistent"]
    assert report["unique_blobs"] == 2
    assert report["recovered_revisions"] == report["withdrawn_revisions"] == 4
    assert report["resurrected_revisions"] == 0
    encoded = json.dumps(report)
    for private in (
        "http://",
        "https://",
        "Bearer ",
        "kb_",
        "doc_id",
        "asset_id",
        "snapshot",
        "snippet",
        "secret-marker",
    ):
        assert private not in encoded


def test_real_history_when_pinned_git_objects_present(isolated, docs_repository):
    if not docs_repository.is_dir():
        pytest.skip("Local nuxt-m5-docs Git repository unavailable")
    report = history.run(docs_repository)
    if report.get("failure") == "local_history_unavailable":
        pytest.skip("Local checkout lacks the pinned Git objects")
    check_report(report)
    assert report["connector"] == "git"
    assert report["after"]["commit"] == "e830c604d4ee559671055d51969cf223fb280722"
    assert report["before"]["commit"] == "f220c37bf1bf00fcd0df225e50c2d9c97c3baaed"
    assert [e["line"] for e in report["events"]] == [82, 83, 83, 82]
    assert [e["weight"] for e in report["events"]] == ["72.7g", "78.2g", "78.2g", "72.7g"]


@pytest.fixture
def synthetic(isolated, monkeypatch):
    # CI without the docs checkout still tests real publication, worker, REST,
    # MCP, rollback and recovery. Only the read-only Git object store is stubbed.
    originals = {}
    calls = []
    for label, commit, value, header in (
        ("BEFORE", "a" * 40, "41.2g", "# CoreS3\n"),
        ("AFTER", "b" * 40, "39.8g", "# CoreS3\n\n"),
    ):
        prefix = header + "## 规格参数\n| 规格 | 参数 |\n| --- | --- |\n"
        text = prefix + "| 产品重量 | " + value + " |\n\n" + ("secret-marker 中文\n" * 1100)
        raw = text.encode()
        cell = history.SourceCell(
            commit, hashlib.sha256(raw).hexdigest(), prefix.count("\n") + 1, value
        )
        monkeypatch.setattr(history, label, cell)
        originals[commit] = raw

    def read_git(root, commit, path, limit):
        assert Path(root) == isolated and path == history.PATH
        assert len(originals[commit]) < limit
        calls.append(commit)
        return originals[commit]

    monkeypatch.setattr(importer, "read_git", read_git)
    monkeypatch.setattr(history, "sources", lambda _: originals)
    return isolated, calls


def test_offline_history_and_fresh_store(synthetic):
    docs, calls = synthetic
    result = history.run(docs)
    check_report(result)
    assert [e["weight"] for e in result["events"]] == ["41.2g", "39.8g", "39.8g", "41.2g"]
    assert calls == [history.BEFORE.commit] * 2 + [history.AFTER.commit] * 4
    assert not list(docs.iterdir())


def test_catches_stale_fact_without_echoing_response(synthetic, monkeypatch):
    docs, _ = synthetic
    call = history.Replay.both

    def stale(self, name, args, status=200):
        result = call(self, name, args, status)
        if name == "facts" and len(self.pins) == 2 and result["index_status"].get("pending"):
            result.update(results=[{"value": "secret-marker"}], total=1)
        return result

    monkeypatch.setattr(history.Replay, "both", stale)
    report = history.run(docs)
    assert not report["passed"] and report["phase"] == "content_update"
    assert report["failure"] == "stale_fact"
    assert "secret-marker" not in json.dumps(report)


def test_no_checkout_never_falls_back_to_worktree_or_existing_service(isolated, capsys):
    private = isolated / "secret-marker"
    report = history.run(private)
    assert not report["passed"] and report["phase"] == "git_preflight"
    assert report["failure"] == "local_history_unavailable"
    assert report["paired_checks"] == 0
    capture = capsys.readouterr()
    assert "secret-marker" not in capture.out + capture.err + json.dumps(report)
    assert not private.exists()


def test_private_exception_redacted(isolated, monkeypatch):
    def broken(_):
        raise OSError("secret-marker")

    monkeypatch.setattr(history, "sources", broken)
    report = history.run(isolated)
    assert not report["passed"] and report["failure"] == "execution_error"
    assert "secret-marker" not in json.dumps(report)
