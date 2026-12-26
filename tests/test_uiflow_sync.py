"""Pinned Git, source screening, publication guards and two reader protocols."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

from benchmarks import check_uiflow_sync
from kb import worker
from kb.client.fetch_original import metadata, original
from kb.db import canonical, generation, transaction
from kb.originals import publish, stage
from kb.recovery import verify
from ops import uiflow_source as source
from ops import uiflow_sync as sync
from ops.uiflow_text import localized, qualify, render_rst, safe_example, screened

RST = "docs/source/hardware/probe.rst"
MD = source.EN + "hardware/probe.md"
ZH = source.ZH + "hardware/probe.md"
PYTHON = "examples/hardware/probe/probe_example.py"
PROJECT = "examples/hardware/probe/probe_example.m5f2"
API = """Probe
=====

Read the probe.

.. class:: Probe()

.. method:: readInt()

    Read one integer.

.. literalinclude:: ../../../examples/hardware/probe/probe_example.py
"""
PO = """#: ../../source/hardware/probe.rst:999
msgid "Read one integer."
msgstr "读取一个整数。"

#: ../../source/hardware/probe.rst:8
#, fuzzy
msgid "Read the probe."
msgstr "过时的模糊译文"

#: ../../source/hardware/probe.rst:10
msgid "Read one integer. Old."
msgstr "过时的长句"
"""


def _project(block="<block/>", board="example"):
    return json.dumps({"type": board, "version": "2", "components": [], "blockly": block})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()

    def git(*args):
        return (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Example",
                    "-c",
                    "user.email=example@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=root,
            )
            .decode()
            .strip()
        )

    git("init", "--quiet")
    for name, (path, _) in source.NOTICES.items():
        notice = root / path
        notice.parent.mkdir(parents=True, exist_ok=True)
        notice.write_text("Synthetic notice for " + name)
        monkeypatch.setitem(
            source.NOTICES, name, (path, hashlib.sha256(notice.read_bytes()).hexdigest())
        )

    def commit(files):
        for path, content in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                target.unlink()
            elif isinstance(content, Path):
                target.symlink_to(content)
            else:
                target.write_text(content, encoding="utf-8")
        git("add", "--all")
        git("commit", "--quiet", "--allow-empty", "-m", "fixture")
        return git("rev-parse", "HEAD")

    return root, commit


def _state(store):
    with store.connect() as db:
        return generation(db), [
            db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in ("documents", "assets", "jobs", "snapshots")
        ]


def _apply(store, folder, **kwargs):
    report = sync.refresh(store, folder)
    assert not report["blocked"]
    return sync.refresh(store, folder, expected=report["preview_sha256"], **kwargs)


def _rows(store):
    with store.connect() as db:
        return sync._state(db)[2]


def test_release_is_pinned_replayable_and_readable(repo, store, tmp_path, client, key):
    root, commit = repo
    example = "from hardware import Probe\nprint(Probe().readInt())\n"
    sha = commit(
        {
            RST: API,
            source.PO + "hardware/probe.po": PO,
            PYTHON: example,
            PROJECT: _project(),
            "examples/software/demo/probe_example.py": example,
            "tests/hardware/not_a_sample.py": example,
            "docs/source/contribute/template.rst": API,
            "docs/source/unit/private.rst": API,
            "docs/source/module/empty.rst": "Unused\n======\n\nComing Soon\n",
            "docs/source/hat/incomplete.rst": "Unpublished\n===========\n",
            source.BOARDS: '{"boards":[]}',
            source.SKILL + "/hardware/probe.md": "# Outdated guide\n\nOlder content\n",
        }
    )
    (root / RST).write_text("Worktree only")
    (root / "examples/hardware/untracked.py").write_text("not_in_git")
    folder = tmp_path / "bundle"
    result = source.prepare(folder, root, sha)
    assert result["bundle_sha256"] == hashlib.sha256((folder / "uiflow.json").read_bytes()).hexdigest()
    assert source.prepare(tmp_path / "replay", root, sha) == result
    bundle = source.load_bundle(folder)
    pages = {p.path: p for p in bundle.pages}
    assert set(pages) == {
        MD,
        ZH,
        PYTHON,
        PROJECT,
        source.EN + "quick-reference/board-capabilities.json",
    }
    assert bundle.duplicates == {"examples/software/demo/probe_example.py": PYTHON}
    assert (
        pages[MD].input_path == RST
        and pages[MD].input_sha256 == hashlib.sha256(API.encode()).hexdigest()
    )
    assert pages[ZH].translation_sha256 == hashlib.sha256(PO.encode()).hexdigest()
    en = source.read_page(folder, pages[MD]).decode().splitlines()
    zh = source.read_page(folder, pages[ZH]).decode().splitlines()
    assert len(en) == len(zh) == len(API.splitlines())
    assert en[7] == "### `Probe.readInt()`" and PYTHON in en[11]
    assert zh[9] == "读取一个整数。" and "过时" not in "".join(zh)
    initial = _state(store)
    preview = sync.refresh(store, folder)
    assert not preview["blocked"] and preview["counts"] == {"added": 5}
    assert _state(store) == initial and not list((store.root / "sources").iterdir())
    assert _apply(store, folder)["published"] == 5
    assert worker.run(store, once=True) == {"ready": 5}
    assert verify(store)["indexed_revisions"] == 5
    state = _state(store)
    with pytest.raises(HTTPException, match="stale"):
        sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert not _apply(store, folder)["snapshot_changed"]
    assert _state(store) == state
    rows = _rows(store)
    client.headers.update(
        key(
            scopes=["search", "files.read", "text.read"],
            search_collections=[source.COLLECTION],
            files_collections=[source.COLLECTION, "licenses"],
            text_collections=[source.COLLECTION],
        )
    )
    for mcp in (False, True):
        check = check_uiflow_sync.evaluate(
            client, folder, mcp=mcp, expected_sha256=result["bundle_sha256"]
        )
        assert check["available"] == check["passed"] == 1
        assert check["cases"][0]["line"] == 8
        q = {"q": "UIFlow2 Probe.readInt", "limit": 1}
        found = (
            metadata(client, True, "search", q)
            if mcp
            else client.post("/api/v1/search", json=q).raise_for_status().json()
        )
        cite = found["results"][0]["citation"]
        assert cite["asset_id"] == rows[MD]["asset_id"] and cite["line_start"] == 8
        assert cite["sha256"] == pages[MD].sha256 and cite["source_rev"] == sha
        for path, row in rows.items():
            info = original(client, mcp, row["asset_id"], row["sha256"])
            assert info["license_file"]["source_rev"] == sha
            assert info["role"] == pages[path].role and info["locale"] == pages[path].locale
            assert info["path_in_repo"] == pages[path].input_path
            data = client.get(info["links"]["original"]).raise_for_status().content
            assert data == source.read_page(folder, pages[path])
            if path.endswith((".md", ".py")):
                body = {"mode": "read", "read": {k: row[k] for k in ("asset_id", "doc_id", "revision")}}
                reply = (
                    metadata(client, True, "search", body)
                    if mcp
                    else client.post("/api/v1/search", json=body).raise_for_status().json()
                )
                assert data.decode() in str(reply.get("text", reply.get("read", {}).get("text", "")))
    assert rows[PROJECT]["availability"] == "available"


def test_advance_withdrawals_and_admin_holds(repo, store, tmp_path, admin):
    root, commit = repo
    first, second, third = [tmp_path / x for x in ("a", "b", "c")]
    v1 = commit({RST: API, PYTHON: "print(1)\n", PROJECT: _project()})
    source.prepare(first, root, v1)
    _apply(store, first)
    v2 = commit({RST: API + "\nNew content.\n", PYTHON: None})
    source.prepare(second, root, v2, [v1])
    rows = _rows(store)
    before = _state(store)
    with pytest.raises(HTTPException, match="withdrawals"):
        _apply(store, second)
    assert before == _state(store)
    done = _apply(store, second, allow_withdrawals=True)
    assert done["counts"] == {"content": 1, "withdrawn": 1}
    after = _rows(store)
    assert rows[PROJECT] == after[PROJECT]
    assert rows[MD]["doc_id"] == after[MD]["doc_id"] and after[MD]["revision"] == 2
    assert PYTHON not in after and any(p.startswith(":withdrawn/") for p in after)
    assert sync.refresh(store, first)["blocked"][0]["reason"] == "unexpected_snapshot"
    with pytest.raises(HTTPException, match="ancestor"):
        source.prepare(tmp_path / "backwards", root, v1, [v2])
    v3 = commit({})
    source.prepare(third, root, v3, [v2])
    change = _apply(store, third)
    assert change["snapshot_changed"] and not change["published"]
    assert _rows(store) == after
    with store.connect() as db, transaction(db):
        db.execute("UPDATE documents SET deleted_at='held' WHERE doc_id=?", (after[PROJECT]["doc_id"],))
    report = sync.refresh(store, third)
    assert not report["preview_sha256"] and report["blocked"][0]["reason"] == "withdrawn_by_admin"
    fresh = tmp_path / "fourth"
    v4 = commit({PROJECT: None, "examples/unit/test/replacement.m5f2": _project()})
    source.prepare(fresh, root, v4, [v3])
    assert sync.refresh(store, fresh)["blocked"][0]["reason"] == "withdrawn_by_admin"


def test_refuse_unreviewed_drift_and_other_owners(repo, store, tmp_path, admin):
    root, commit = repo
    sha = commit({RST: API})
    folder = tmp_path / "bundle"
    source.prepare(folder, root, sha)
    original_state = _state(store)
    with pytest.raises(HTTPException, match="revision"):
        source.prepare(tmp_path / "head", root, "HEAD")
    with pytest.raises(HTTPException, match="outside"):
        source.prepare(root / "output", root, sha)
    manifest = folder / "uiflow.json"
    payload = json.loads(manifest.read_text())
    page = payload["pages"][0]
    page["path"] = "../escape"
    manifest.write_text(canonical(payload) + "\n")
    with pytest.raises(ValueError, match="route"):
        sync.refresh(store, folder)
    page["path"] = MD
    manifest.write_text(canonical(payload) + "\n")
    content = folder / "blobs" / page["sha256"]
    saved = content.read_bytes()
    content.write_bytes(b"corrupt")
    with pytest.raises(HTTPException, match="digest"):
        sync.refresh(store, folder)
    content.unlink()
    content.symlink_to(root / RST)
    with pytest.raises(OSError):
        sync.refresh(store, folder)
    content.unlink()
    content.write_bytes(saved)
    assert _state(store) == original_state
    with store.connect() as db, transaction(db):
        publish(
            db,
            source.COLLECTION,
            "external",
            {"path": MD, "source": "different"},
            stage(store, MD, saved),
        )
    report = sync.refresh(store, folder)
    assert report["blocked"][0]["reason"] == "other_owner"
    assert not report["preview_sha256"]


def test_reject_changed_notices_symlinks_and_lfs(repo, tmp_path):
    root, commit = repo
    rev = commit({RST: API, "examples/unit/demo/reference.py": Path("../../weird.py")})
    with pytest.raises(HTTPException, match="regular Git file"):
        source.prepare(tmp_path / "bad", root, rev)
    rev = commit(
        {
            "examples/unit/demo/reference.py": None,
            "docs/source/hardware/lfs.rst": "version https://git-lfs.github.com/spec/v1\n",
        }
    )
    with pytest.raises(HTTPException, match="LFS"):
        source.prepare(tmp_path / "bad", root, rev)
    rev = commit({"docs/source/hardware/lfs.rst": None, "LICENSE": "new terms"})
    with pytest.raises(HTTPException, match="notices"):
        source.prepare(tmp_path / "bad", root, rev)
    assert not (tmp_path / "bad").exists()


def test_document_screening_preserves_lines_and_never_rewrites_executable_bytes(repo, tmp_path):
    root, commit = repo
    value = "synthetic" + "-value"
    inline = "password = " + repr(value)
    private = ".".join(map(str, (10, 0, 0, 77)))
    block = '<value name="PASSWORD"><field name="TEXT">' + value + "</field></value>"
    rev = commit(
        {
            RST: API + "\nExample::\n\n    " + inline + "\n    " + private + "\n",
            PYTHON: inline,
            PROJECT: _project(block),
        }
    )
    out = tmp_path / "screen"
    result = source.prepare(out, root, rev)
    assert result["selected"] == result["redacted"] == 1
    assert result["skipped"]["held_py"] == result["skipped"]["held_m5f2"] == 1
    page = source.load_bundle(out).pages[0]
    text = source.read_page(out, page).decode()
    assert text.count("[REDACTED]") == 2 and value not in text and private not in text
    assert PYTHON not in text and page.input_sha256 != page.sha256
    assert screened(text) == text
    assert all(value.encode() not in f.read_bytes() for f in (out / "blobs").iterdir())
    assert not safe_example(PROJECT, _project("<!DOCTYPE x><block/>"))
    assert not safe_example(PROJECT, _project("<block>"))
    assert not safe_example("examples/m5ui/arc/cores3_demo.m5f2", _project(board="core2"))
    assert not safe_example(PYTHON, "not valid python(")


def test_unrendered_autodoc_preserves_authored_example_without_claiming_members(repo, tmp_path):
    root, commit = repo
    rst = f"""Probe Unit
==========

.. sku: U999

Read the probe.

.. literalinclude:: ../../../{PYTHON}

.. autoclass:: unit.probe.Probe
    :members:
    :exclude-members: scan
"""
    rev = commit({RST: rst, PYTHON: "print('probe')\n"})
    folder = tmp_path / "partial"
    result = source.prepare(folder, root, rev)
    assert result["skipped"]["missing_autodoc_members"] == 1
    page = next(p for p in source.load_bundle(folder).pages if p.path == MD)
    lines = source.read_page(folder, page).decode().splitlines()
    assert PYTHON in lines[7] and "members unavailable" in lines[9]
    assert "scan" not in "".join(lines)


def test_dynamic_api_and_only_missing_declarations_are_retained(repo, tmp_path):
    root, commit = repo
    rst = """Gauge
=====

.. autoclass:: demo.Gauge

    .. py:method:: read()

        Read the probe.

    .. py:method:: reset()

        Clear the reading.
"""
    md = "# Gauge\n\n## `Gauge`\n\n### `read()`\n\nRead the probe.\n"
    rev = commit({"docs/source/m5ui/gauge.rst": rst})
    with pytest.raises(HTTPException, match="pre-rendered"):
        source.prepare(tmp_path / "bad", root, rev)
    rev = commit({source.SKILL + "/m5ui/gauge.md": md})
    out = tmp_path / "ok"
    source.prepare(out, root, rev)
    pages = {p.path: source.read_page(out, p).decode() for p in source.load_bundle(out).pages}
    assert pages[source.EN + "m5ui/gauge.md"] == qualify(md)
    extra = pages[source.EN + "m5ui/gauge.additional.md"]
    assert "Gauge.reset()" in extra and "Gauge.read" not in extra
    assert len(extra.splitlines()) == len(rst.splitlines())
    assert "Gauge.read()" in qualify(md)
    assert "Gauge.private" not in qualify(md + "```\n### `private()`\n```\n")


def test_table_alignment_ignores_untrusted_directives_and_fuzzy_rows():
    text = """Port
====

.. raw:: html

    <script>unwanted()</script>

.. include:: ../outside.txt
.. literalinclude:: https://example.invalid/file.py

.. list-table::
   :header-rows: 1

   * - Board
     - SCL
     - SDA
   * - Demo
     - 1
     - 2
"""
    tables = {}
    rendered = render_rst(RST, text, tables)
    assert not any(s in rendered for s in ("unwanted", "outside", "https"))
    translation, n = localized(rendered, '#: x:4\nmsgid "Board"\nmsgstr "主机"\n', tables)
    assert n == 1
    assert translation.splitlines()[16] == "- 主机: Demo | SCL: 1 | SDA: 2"
    assert len(translation.splitlines()) == len(text.splitlines())


def test_approved_release_rejects_same_commit_rewrite_and_missing_notice(repo, store, tmp_path, admin):
    root, commit = repo
    sha = commit({RST: API})
    folder = tmp_path / "bundle"
    source.prepare(folder, root, sha)
    _apply(store, folder)
    current = _state(store)
    manifest = folder / "uiflow.json"
    initial = manifest.read_bytes()
    info = json.loads(initial)
    page = info["pages"][0]
    new = (folder / "blobs" / page["sha256"]).read_bytes() + b"\nAltered.\n"
    page["sha256"] = hashlib.sha256(new).hexdigest()
    (folder / "blobs" / page["sha256"]).write_bytes(new)
    manifest.write_text(canonical(info) + "\n")
    assert sync.refresh(store, folder)["blocked"][0]["reason"] == "snapshot_content_mismatch"
    assert _state(store) == current
    manifest.write_bytes(initial)
    with store.connect() as db, transaction(db):
        db.execute("UPDATE documents SET deleted_at='hold' WHERE collection='licenses'")
    report = sync.refresh(store, folder)
    assert not report["preview_sha256"]
    assert {item["reason"] for item in report["blocked"]} == {"notice_needs_repair"}


def test_publish_cannot_race_the_preview(repo, store, tmp_path, admin, monkeypatch):
    root, commit = repo
    sha = commit({RST: API})
    folder = tmp_path / "bundle"
    source.prepare(folder, root, sha)
    preview = sync.refresh(store, folder)

    def conflicting_stage(store, path, data):
        monkeypatch.setattr(sync, "stage", stage)
        with store.connect() as db, transaction(db):
            publish(
                db,
                source.COLLECTION,
                "other",
                {"path": "manual.md"},
                stage(store, "manual.md", b"# Manual\n"),
            )
        return stage(store, path, data)

    monkeypatch.setattr(sync, "stage", conflicting_stage)
    with pytest.raises(HTTPException, match="changed during staging"):
        sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert set(_rows(store)) == {"manual.md"}


def test_compound_api_leads_are_scoped_and_incomplete(repo, store, tmp_path, client, key):
    from kb.uiflow_declarations import requested

    root, commit = repo
    probe = API.replace("Probe", "Speaker").replace("readInt", "tone")
    rev = commit({"docs/source/hardware/speaker.rst": probe})
    out = tmp_path / "api"
    source.prepare(out, root, rev)
    _apply(store, out)
    worker.run(store, once=True)
    q = "UIFlow2 在陌生板子上 Speaker.tone(440) 和 Mic.record() 能同时用吗"
    assert requested(q) == [("speaker", "tone"), ("mic", "record")]
    for other in [
        "UIFlow2 device.Speaker.tone()",
        "UIFlow2 otherSpeaker.tone()",
        "UIFlow2 Speaker.tone.cpp",
        "UIFlow2.1 Speaker.tone()",
        "UIFlow2 不要 Speaker.tone()",
        "Arduino Speaker.tone()",
    ]:
        assert not requested(other)

    def lookup(allowed, **options):
        headers = key(scopes=["search"], search_collections=[allowed])
        body = {"q": q, "retrieval": "local", **options}
        return client.post("/api/v1/search", json=body, headers=headers).raise_for_status().json()

    result = lookup(source.COLLECTION)
    assert result["outcome"] == "insufficient_evidence" and result["review_required"]
    (row,) = result["results"]
    assert row["heading"] == "Speaker.tone()" and row["review_required"]
    assert row["citation"]["source_rev"] == rev and "links" not in row["citation"]
    assert not lookup("products-docs")["results"]
    assert not lookup(source.COLLECTION, filters={"family": "unit"})["results"]


def test_startup_query_is_content_even_when_files_are_readable(repo, store, tmp_path, client, key):
    root, commit = repo
    startup = """Startup and REPL
================

The default UiFlow2 ``boot.py`` reads ``boot_option`` from saved settings.
It controls the automatic execution of ``/flash/main.py``.
"""
    rev = commit({RST: API, "docs/source/get-started/startup.rst": startup})
    out = tmp_path / "startup"
    source.prepare(out, root, rev)
    _apply(store, out)
    worker.run(store, once=True)

    def lookup(q, allowed=source.COLLECTION, **options):
        headers = key(
            scopes=["search", "files.read"],
            search_collections=[allowed],
            files_collections=[source.COLLECTION],
        )
        body = {"q": q, "retrieval": "local", **options}
        return client.post("/api/v1/search", json=body, headers=headers).raise_for_status().json()

    query = "UIFlow2 main.py 自启动"
    answer = lookup(query)
    assert "files" not in answer
    assert any(
        "boot_option" in row["snippet"] and row["citation"]["source_rev"] == rev
        for row in answer["results"]
    )
    assert "files" in lookup(query, mode="files")
    assert "files" in lookup(query + " 源文件下载")
    assert "files" in lookup(query, allowed="products-docs")
