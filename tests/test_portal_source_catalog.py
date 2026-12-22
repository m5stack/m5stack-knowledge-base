"""Synthetic navigation only. No catalog labels, links or documents from the site."""

import json

import pytest
from fastapi import HTTPException

from kb import worker
from ops import portal_catalog, portal_source, portal_sync
from tests.test_portal_source import commit, repository

A = "新组/alpha.md"
B = "beta.md"
PAGES = {A: "# LeafKit 入口\n\n操作步骤\n", B: "# OtherKit 手册\n\n操作步骤\n"}
MODULE = """
// Navigation is supplemental. Each topic row anchors an existing document.
export const topics = [
  ['Examples', 'icon', [
    ['first', '新组/alpha.md', '研究面板', '批注 记录 OtherKit LeafKit'],
    ['second', 'beta.md', 'OtherKit 手册'],
  ]],
];
export const tools = [
  {id: 'first', name: 'LeafSuite', text: '标记句子、整理段落', url: 'https://example.invalid/hidden',
   related:'second', config: 'NEVER_PUBLISH', extra: 'IGNORE_EXTRA'},
];
export const tasks = [
  {id: 'first', name: '整理资料', prompt: 'IGNORE_PROMPT; // not a comment'},
  {id: 'first', name: '生成摘录', prompt: "ignored prompt", details: 'IGNORE_DETAILS'},
];
export const notices = [{id:'first', name:'IGNORE_NOTICES', url:'https://example.invalid/notice'}];
"""


def catalog(repo, data):
    file = repo / "public/catalog.js"
    file.parent.mkdir(exist_ok=True)
    file.write_text(data, encoding="utf-8")


def prepare(tmp_path, repo, module=MODULE):
    catalog(repo, module)
    rev = commit(repo, PAGES)
    folder = tmp_path / rev
    report = portal_source.prepare(folder, repo, rev)
    bundle = portal_source.load_bundle(folder)
    return folder, report, {p.path: p for p in bundle.pages}


def test_optional_navigation_preserves_old_bundles_and_only_updates_metadata(tmp_path, store, admin):
    repo = repository(tmp_path)
    old = commit(repo, PAGES)
    initial = tmp_path / old
    absent = portal_source.prepare(initial, repo, old)
    assert absent["catalog"]["status"] == "absent" and absent["skipped"] == {}
    assert b"catalog_count" not in (initial / "portal.json").read_bytes()
    before = portal_source.load_bundle(initial)
    approval = portal_sync.refresh(store, initial)["preview_sha256"]
    portal_sync.refresh(store, initial, expected=approval)
    assert worker.run(store, once=True) == {"ready": 2}

    catalog(repo, MODULE)
    rev = commit(repo, {})
    # Changes outside the pinned Git tree must have no effect.
    catalog(repo, MODULE.replace("生成摘录", "Uncommitted"))
    folder = tmp_path / rev
    report = portal_source.prepare(folder, repo, rev, old)
    navigation = report["catalog"]
    assert navigation["status"] == "ok"
    for kind, n in (("topics", 2), ("tools", 1), ("tasks", 2)):
        assert navigation[kind] == {"matched": n, "total": n}
    assert navigation["enriched_pages"] == 1 and navigation["added_aliases"] > 0
    assert report["selected"] == len(before.pages) == 2
    pages = {p.path: p for p in portal_source.load_bundle(folder).pages}
    assert {"LeafSuite", "批注", "整理资料", "生成摘录", "研究面板", "标记句子、整理段落"} <= set(
        pages[A].aliases
    )
    assert "OtherKit" not in pages[A].aliases
    assert pages[B].catalog_count == 0
    assert len(pages[A].aliases) == len({v.casefold() for v in pages[A].aliases})
    for p in before.pages:
        page = pages[p.path]
        assert p.sha256 == page.sha256 and p.title == page.title
        assert portal_source.read_page(folder, page) == PAGES[p.path].encode()
    saved = (folder / "portal.json").read_text()
    assert all(
        term not in saved
        for term in ("IGNORE_", "NEVER_PUBLISH", "https://", "example.invalid", "Uncommitted")
    )
    assert not (folder / "public").exists() and not (folder / "pages/catalog.js").exists()
    assert "LeafSuite" not in json.dumps(report)
    preview = portal_sync.refresh(store, folder)
    assert preview["counts"] == {"metadata": 1} and preview["unchanged"] == 1
    assert preview["changes"][0]["fields"] == ["aliases"]
    portal_sync.refresh(store, folder, expected=preview["preview_sha256"])
    assert worker.run(store, once=True) == {"ready": 1}
    assert portal_sync.refresh(store, folder)["changes"] == []


def test_only_the_exact_unique_target_can_receive_a_label(tmp_path):
    repo = repository(tmp_path)
    module = """
    export const topics = [['g','i',[
      ['same','新组/alpha.md','Ambiguous A'],
      ['same','beta.md','Ambiguous B'],
      ['wrong','alpha.md','WrongName'],
      ['unsafe','../beta.md','EscapedName']
    ]]];
    export const tools=[{id:'same',name:'WrongTarget'}];
    export const tasks=[{id:'orphan',name:'WrongTask'}];
    """
    _, report, pages = prepare(tmp_path, repo, module)
    assert report["catalog"]["status"] == "unavailable"
    assert report["skipped"]["catalog_unmatched"] == 6
    assert len(pages) == 2 and all(p.catalog_count == 0 for p in pages.values())


@pytest.mark.parametrize(
    "module",
    [
        "export const topics = loadRemote();",
        "export const topics = [computeUnknown()];",
        "export const topics = {nodes:[]};",
        "export const topics = [[unknown]];",
        'const note = "export const topics = [];";',
        "export const topics = [\x60auto \x24{notLiteral()}\x60];",
        "/* no navigation */",
        "<html>new layout</html>",
        "x" * (256 * 1024 + 1),
    ],
    ids=[
        "call",
        "expression",
        "shape",
        "name",
        "inert_string",
        "template",
        "missing",
        "html",
        "oversize",
    ],
)
def test_unsupported_catalog_never_replaces_or_blocks_markdown(tmp_path, module):
    _, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["selected"] == 2 and len(pages) == 2
    assert report["catalog"]["status"] == "unavailable"
    assert report["skipped"]["catalog_unparsed"] >= 1
    assert not any(p.catalog_count for p in pages.values())


def test_partial_changes_are_reported_even_when_other_sections_parse(tmp_path):
    module = MODULE.replace("export const tools =", "export const tools = unavailable ||")
    _, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["catalog"]["status"] == "partial" and report["skipped"]["catalog_unparsed"] == 1
    assert "整理资料" in pages[A].aliases and "LeafSuite" not in pages[A].aliases


def test_unsafe_fields_are_omitted_and_rechecked_on_read(tmp_path):
    module = (
        MODULE.replace("批注 记录 OtherKit LeafKit", "token=SampleValue77")
        .replace("研究面板", "https://test.invalid/s/hidden")
        .replace("LeafSuite", "USER=sample9")
        .replace("标记句子、整理段落", "连接端口 12345")
        .replace("整理资料", "IGNORE_PROMPT")
        .replace("生成摘录", "过长" * 40)
    )
    folder, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["skipped"]["catalog_filtered"] >= 6
    assert all(p.catalog_count == 0 for p in pages.values())
    manifest = (folder / "portal.json").read_text()
    for term in ("SampleValue77", "test.invalid", "sample9", "12345", "IGNORE", "过长"):
        assert term not in manifest
    for value in ("https://test.invalid", "password=sample", "配置", "x" * 80):
        forged = pages[A].model_copy(update={"aliases": [*pages[A].aliases, value], "catalog_count": 1})
        with pytest.raises(HTTPException, match="metadata"):
            portal_source.read_page(folder, forged)


def test_narrow_alias_budget_prioritizes_tasks_and_bounds_duplicates(tmp_path):
    module = MODULE.replace(
        "批注 记录 OtherKit LeafKit", " ".join(["Tag", "TAG", *(f"kw{i}" for i in range(32))])
    )
    _, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["skipped"]["catalog_limited"] == 1
    assert pages[A].catalog_count == portal_catalog.MAX_ADDED
    assert {"整理资料", "生成摘录", "LeafSuite", "Tag"} <= set(pages[A].aliases)
    assert "TAG" not in pages[A].aliases


@pytest.mark.parametrize(
    ("tags", "visible"),
    [
        ("记录 " * 170 + "摘录", True),
        ("记录 " * 170 + "摘录文", False),
        ("记录 " * 90 + "摘录 密码=SampleValue77", False),
        ("记录 " * 90 + "摘录 https://example.invalid", False),
    ],
)
def test_long_navigation_tags_are_screened_before_splitting(tmp_path, tags, visible):
    module = MODULE.replace("批注 记录 OtherKit LeafKit", tags)
    folder, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert ("记录" in pages[A].aliases) is visible
    assert ("摘录" in pages[A].aliases) is visible
    assert pages[A].catalog_count <= portal_catalog.MAX_ADDED
    if not visible:
        assert report["skipped"]["catalog_filtered"] >= 1
    assert "SampleValue77" not in (folder / "portal.json").read_text()


def test_symlink_catalog_is_not_followed(tmp_path):
    repo = repository(tmp_path)
    file = repo / "public/catalog.js"
    file.parent.mkdir()
    (repo / "outside.txt").write_text(MODULE)
    file.symlink_to("../outside.txt")
    rev = commit(repo, PAGES)
    summary = portal_source.prepare(tmp_path / rev, repo, rev)
    assert summary["catalog"]["status"] == "unavailable"
    assert summary["selected"] == 2 and summary["catalog"]["added_aliases"] == 0


def test_catalog_without_a_new_markdown_entry_reports_unlisted_document(tmp_path):
    module = MODULE.replace("['second', 'beta.md', 'OtherKit 手册'],", "")
    _, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["catalog"]["status"] == "partial"
    assert report["skipped"]["catalog_unlisted"] == 1
    assert pages[B].catalog_count == 0


def test_bad_rows_and_duplicate_declarations_cannot_overwrite_known_links(tmp_path):
    module = MODULE.replace("['second', 'beta.md', 'OtherKit 手册'],", "['second', 'beta.md'],")
    module += "export const tasks = [{id: 'first', name: 'WrongTarget'}];"
    _, report, pages = prepare(tmp_path, repository(tmp_path), module)
    assert report["catalog"]["status"] == "partial"
    assert report["skipped"]["catalog_invalid"] == 1
    assert report["skipped"]["catalog_unparsed"] == 1
    assert "WrongTarget" not in pages[A].aliases and "整理资料" not in pages[A].aliases
    assert "LeafSuite" in pages[A].aliases
