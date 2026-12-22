"""Redacted reading instructions are local inputs to the existing preview and publish path."""

import json

import pytest
from fastapi import HTTPException

from kb import worker
from kb.center import public_details
from kb.db import digest
from kb.originals import verified_bytes
from ops import portal_notes, portal_source, portal_sync
from ops.center_safety import MARKER, screen_internal
from tests.test_portal_source import commit, repository
from tests.test_portal_sync import _apply, _rows

PATH = "工具/示例.md"
VALUE = "sk-" + "Az04" * 8
RAW = f'# 示例\n\n请复制配置。\n\napi_key = "{VALUE}"\n尾注。\n'
SAFE = screen_internal(RAW)
ADVICE = "向管理员申请权限，在本机配置。"


def entry(first=3, last=5, text=ADVICE):
    return {"first": first, "last": last, "text": text}


def sample(**kw):
    return {"path": PATH, "screened_sha256": digest(SAFE), "changes": [entry()], **kw}


def plan(tmp_path, *pages):
    file = tmp_path / "private.json"
    file.write_text(json.dumps({"format": "portal-notes-v1", "pages": list(pages)}))
    return file


def test_private_changes_bound_to_screened_text_across_revisions(tmp_path, store, admin, monkeypatch):
    repo = repository(tmp_path)
    rev = commit(repo, {PATH: RAW, "文档.md": "# 参考文档\n\n联络指定联系人。\n"})
    rules = plan(tmp_path, sample())
    original = tmp_path / "default"
    assert "annotated" not in portal_source.prepare(original, repo, rev)
    assert (original / "pages" / PATH).read_text() == SAFE
    folder = tmp_path / "candidate"
    info = portal_source.prepare(folder, repo, rev, reading_notes=rules)
    assert info["annotated"] == info["screened"] == 1
    assert (repo / "doc" / PATH).read_bytes() == RAW.encode()
    bundle = portal_source.load_bundle(folder)
    page = next(p for p in bundle.pages if p.path == PATH)
    text = portal_source.read_page(folder, page).decode()
    assert page.original_sha256 == digest(RAW) and page.sha256 == digest(text)
    assert text.startswith("# 示例\n") and text.endswith(ADVICE + "\n尾注。\n")
    assert portal_notes.NOTICE in text and MARKER in text and "请复制" not in text
    assert VALUE not in text and VALUE not in (folder / "portal.json").read_text()
    assert PATH not in str(info) and ADVICE not in (folder / "portal.json").read_text()
    assert _apply(store, folder)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    asset = _rows(store)[PATH]
    monkeypatch.setenv("KB_PORTAL_ORIGIN", "https://docs.example.invalid")
    details = public_details(asset, show_path=True)
    assert details["redacted"] and "source_url" not in details
    with store.connect() as db:
        assert verified_bytes(store, db, asset) == text.encode()
    assert portal_sync.refresh(store, original)["blocked"] == [{"reason": "snapshot_content_mismatch"}]
    # A masked value changed, its template is identical. Bind its new provenance without
    # losing the instructions, and never reuse the raw digest as a content locator.
    updated = commit(repo, {PATH: RAW.replace(VALUE, VALUE + "2")})
    second = tmp_path / "next"
    portal_source.prepare(second, repo, updated, rev, reading_notes=rules)
    report = portal_sync.refresh(store, second)
    assert report["counts"] == {"metadata": 1}
    assert report["changes"][0]["fields"] == ["original_sha256"]
    assert _apply(store, second)["published"] == 1
    assert worker.run(store, once=True) == {"ready": 1}
    assert _rows(store)[PATH]["original_sha256"] != asset["original_sha256"]
    with store.connect() as db:
        assert verified_bytes(store, db, asset) == text.encode()
    changed = commit(repo, {PATH: RAW.replace("尾注", "新尾注")})
    with pytest.raises(HTTPException, match="Recheck"):
        portal_source.prepare(tmp_path / "drift", repo, changed, updated, reading_notes=rules)
    assert not (tmp_path / "drift" / "portal.json").exists()


@pytest.mark.parametrize(
    "pages",
    [
        [],
        [sample(), sample()],
        [sample(path="../other.md")],
        [sample(path="失效.md")],
        [sample(screened_sha256=digest(RAW))],
        [sample(changes=[])],
        [sample(changes=[entry(1, 1)])],
        [sample(changes=[entry(True, 5)])],
        [sample(changes=[entry("3", 5)])],
        [sample(changes=[entry(4, 3)])],
        [sample(changes=[entry(3, 8)])],
        [sample(changes=[entry(), entry(5, 6)])],
        [sample(changes=[entry(4, 4), entry(3, 3)])],
        [sample(changes=[entry(text=" ")])],
        [sample(changes=[entry(text="x\r# 改标题")])],
        [sample(changes=[entry(text="x\n# 改标题")])],
        [sample(changes=[entry(text="api_key = " + VALUE)])],
        [sample(changes=[entry(text=VALUE)])],
        [sample(changes=[entry(text="x\0y")])],
        [sample(extra_key=VALUE)],
    ],
)
def test_invalid_notes_never_published_or_echoed(tmp_path, capsys, pages):
    repo = repository(tmp_path)
    rev = commit(repo, {PATH: RAW})
    path = plan(tmp_path, *pages)
    output = tmp_path / "out"
    assert portal_sync.main(["prepare", str(output), str(repo), rev, "--reading-notes", str(path)]) == 2
    capture = capsys.readouterr()
    assert VALUE not in capture.out + capture.err and PATH not in capture.out + capture.err
    assert not (output / "portal.json").exists()


def test_notes_reject_aliases_duplicate_fields_and_invalid_documents(tmp_path):
    path = plan(tmp_path, sample())
    alias = tmp_path / "alias.json"
    alias.symlink_to(path)
    with pytest.raises(OSError):
        portal_notes.load(alias)
    path.write_text('{"format":"ignore",' + path.read_text()[1:])
    with pytest.raises(HTTPException, match="Duplicate"):
        portal_notes.load(path)
    with pytest.raises(HTTPException, match="heading"):
        portal_notes.Notes(**sample(screened_sha256=digest("no heading"))).apply("no heading")


def test_explicit_privacy_correction_marks_a_manual_copy_and_keeps_links_private(tmp_path, capsys):
    repo = repository(tmp_path)
    raw = "# 示例\n\n请联系具体联系人。\n\n审批流程。\n"
    rev = commit(repo, {PATH: raw})
    note = sample(screened_sha256=digest(raw), changes=[entry(3, 3), entry(5, 5, "复查权限。")])
    rules = plan(tmp_path, note)
    folder = tmp_path / "out"
    assert (
        portal_sync.main(["prepare", str(folder), str(repo), rev, "--reading-notes", str(rules)]) == 0
    )
    assert json.loads(capsys.readouterr().out)["annotated"] == 1
    page = portal_source.load_bundle(folder).pages[0]
    text = portal_source.read_page(folder, page).decode()
    assert page.original_sha256 == digest(raw) and MARKER in text and "具体联系人" not in text
    assert ADVICE in text and text.endswith("复查权限。\n")
