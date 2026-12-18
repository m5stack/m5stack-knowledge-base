"""The acceptance runner itself must fail on mismatches and keep reports safe."""

import hashlib
import json
import re

from benchmarks.replay_files import FIXTURE, Replay, run


def check_report(report):
    assert report["synthetic"] is True
    assert report["fixture_sha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    serialized = json.dumps(report)
    assert not re.search(r"(?:[adkj]_[0-9a-f]{32}|Bearer |kb_[a-zA-Z0-9_-]{20,}|https?://)", serialized)
    for result in report["protocols"].values():
        assert result["cases_passed"] == len(result["cases"]) == 18
        assert len([r for r in result["cases"] if r["status"] == 403]) == 2
        assert {p["id"] for p in result["probes"] if p["passed"]} == {
            "all_originals",
            "browse",
            "pagination",
            "colloquial",
            "boundaries",
            "revoke",
        }
        assert set(result["originals"]) == {"a01", "a02", "a03", "a04", "a05", "a06", "a07", "a10"}
        assert len({item["sha256"] for item in result["originals"].values()}) == 8
        assert result["downloads"] >= 8
        assert result["download_bytes"] >= sum(
            item["size_bytes"] for item in result["originals"].values()
        )
        assert result["passed"]
    assert report["passed"]


def test_http_replay_is_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_HOME", str(tmp_path))
    report = run(live=True, http_only=True)
    assert report["transport"] == "loopback"
    assert set(report["protocols"]) == {"http"}
    check_report(report)
    assert list(tmp_path.iterdir()) == []


def test_wrong_digest_is_reported_and_untrusted_data_redacted(monkeypatch):
    call = Replay.call

    def wrong_digest(self, tool, args, *rest):
        status, body = call(self, tool, args, *rest)
        if tool == "find_files" and "results" in body and body["results"]:
            body["results"][0]["sha256"] = "untrusted-test-data"
        return status, body

    monkeypatch.setattr(Replay, "call", wrong_digest)
    report = run(http_only=True)
    result = report["protocols"]["http"]
    assert not report["passed"]
    assert result["cases_passed"] < 18
    assert result["cases"][0]["difference"] == "digest"
    assert "untrusted-test-data" not in json.dumps(report)


def test_http_and_mcp_share_selection_and_downloads():
    report = run()
    check_report(report)
    http, mcp = (report["protocols"][name] for name in ("http", "mcp"))
    for metric in ("cases", "probes", "originals", "downloads", "download_bytes"):
        assert http[metric] == mcp[metric]
