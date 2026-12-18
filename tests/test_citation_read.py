"""Verify the complete click/read path at a distant line on a superseded revision."""

import io
import json
import subprocess
import sys

import pytest

from benchmarks.replay_files import service
from kb.access import Policy, bootstrap, issue
from kb.client import read
from kb.db import Store, transaction
from kb.knowledge import _line_offset
from kb.originals import publish, stage
from kb.worker import run


def test_line_offset_handles_dense_unicode_and_terminal_newline():
    text = ("文🙂\n\n" * 690) + "z" * 2048 + "\n结尾"
    for sample in [text, text + "\n", "x\n", "\n\n"]:
        start = 0
        for row, segment in enumerate(sample.splitlines(keepends=True), 1):
            assert _line_offset(sample, row) == start
            start += len(segment)
        for invalid in [-2, 0, row + 1, row + 2]:
            with pytest.raises(ValueError):
                _line_offset(sample, invalid)


def test_query_pipe_cannot_silently_pick_a_conflict_or_override_a_citation(monkeypatch, capsys):
    citation = {"doc_id": "d_x", "asset_id": "a_x", "revision": 2, "line_start": 42}
    data = {"outcome": "found", "total": 2, "results": [{}, {"citation": citation}]}

    def parse(*args, **changes):
        raw = json.dumps({"content": {**data, **changes}}).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
        return read.parse(["--from-query", "2", *args])

    args = parse("--before", "2", "--mcp")
    assert (args.doc_id, args.asset_id, args.revision, args.line) == ("d_x", "a_x", 2, 42)
    assert args.before == 2 and args.mcp and not hasattr(args, "from_query")
    for outcome in ("conflict", "ambiguous", "insufficient_evidence", "error", "denied"):
        with pytest.raises(SystemExit, match="2"):
            parse(outcome=outcome)
    for case in ({"degraded": True}, {"total": 1}, {"results": [{}]}):
        with pytest.raises(SystemExit, match="2"):
            parse(**case)
    for arg in ("--asset-id", "--doc-id", "--revision", "--line", "--offset"):
        with pytest.raises(SystemExit, match="2"):
            parse(arg, "1")
    citation["revision"] = True
    with pytest.raises(SystemExit, match="2"):
        parse()
    assert "a_x" not in capsys.readouterr().err


@pytest.mark.parametrize("mcp", [False, True], ids=["http", "mcp"])
def test_read_at_cited_line(tmp_path, mcp):
    store = Store(tmp_path / "store")
    bootstrap(store)
    keys = []
    with store.connect() as db, transaction(db):
        for collection in ["products-docs", "progress"]:
            keys.append(
                issue(
                    db,
                    Policy(
                        name=collection,
                        scopes=["text.read", "search"],
                        text_collections=[collection],
                        search_collections=["progress"],
                    ),
                    actor="fixture",
                )["token"]
            )
    intro = ("起始内容" * 25 + "\n") * 1000
    old = intro + "前文\n\n原文🙂精确行\n下一行\n终行"
    revisions = []
    for index, content in enumerate([old, "全新版本\n"]):
        with store.connect() as db, transaction(db):
            revisions.append(
                publish(
                    db,
                    "products-docs",
                    "long",
                    {"path": "demo.md"},
                    stage(store, "demo.md", content.encode()),
                    expected=index,
                )
            )
        assert run(store, once=True) == {"ready": 1}
    first, second = revisions
    token_file = tmp_path / "token"
    with service(store, live=True) as svc:

        def invoke(*args, revision=1, pin=first, denied=False, error=None):
            token_file.write_text(keys[int(denied)])
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "kb.cli",
                    "read",
                    "--doc-id",
                    first["doc_id"],
                    "--revision",
                    str(revision),
                    "--asset-id",
                    pin["asset_id"],
                    *args,
                    *(["--mcp"] if mcp else []),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=12,
                env={"BASE_URL": str(svc.base_url), "KB_TOKEN_FILE": str(token_file)},
            )
            assert all(k not in result.stderr + result.stdout for k in keys)
            if error:
                assert result.returncode == 1 and result.stdout == ""
                assert json.loads(result.stderr) == {
                    "error": "tool_error" if mcp else "http_error",
                    "status": error,
                }
                return
            assert result.returncode == 0 and not result.stderr
            return json.loads(result.stdout)

        page = invoke("--line", "1003", "--before", "20", "--limit", "11")
        assert page["offset"] == len(intro)
        assert page["text"] == old[len(intro) : len(intro) + 11]
        assert page["citation"]["line_start"] == 1001
        assert page["citation"]["line_end"] == 1003
        following = invoke("--offset", str(page["next_offset"]))
        assert following["text"] == old[page["next_offset"] :]
        assert following["next_offset"] is None
        assert invoke("--line", "1002", "--limit", "1")["text"] == "\n"
        assert invoke("--line", "1003", "--limit", "1", "--before", "2")["text"] == "原"
        assert invoke("--line", "1005")["text"] == "终行"
        piped = subprocess.run(
            [sys.executable, "-m", "kb.cli", "read", "--from-query", "1", *(["--mcp"] if mcp else [])],
            check=True,
            env={"BASE_URL": str(svc.base_url), "KB_TOKEN_FILE": str(token_file)},
            input=json.dumps(
                {
                    "content": {
                        "outcome": "found",
                        "total": 1,
                        "results": [{"citation": {**first, "line_start": 1005}}],
                    }
                }
            ),
            capture_output=True,
            text=True,
            timeout=12,
        )
        assert json.loads(piped.stdout)["text"] == "终行"
        assert invoke("--line", "1", revision=2, pin=second)["text"] == "全新版本\n"
        invoke("--line", "1006", error=400)
        invoke("--line", "2", revision=2, pin=second, error=400)
        invoke("--line", "1", pin=second, error=409)
        invoke("--line", "1", pin=second, denied=True, error=404)
        url = f"/api/v1/docs/{first['doc_id']}/revisions/1/text"
        for params in [{"line": 2, "offset": 1}, {"before": 2}, {"line": 1, "before": 21}]:
            r = svc.get(url, params=params, headers={"Authorization": "Bearer " + keys[0]})
            assert r.status_code in (400, 422)
