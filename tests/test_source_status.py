import json
import os
import subprocess

import pytest

from ops import source_status as status


def git(repo, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            env={"PATH": os.environ["PATH"], "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"},
            stderr=subprocess.DEVNULL,
        )
        .decode()
        .strip()
    )


def commit(repo, *files):
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as out:
            out.write("synthetic-prose\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "snapshot")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def test_separate_receipts_and_tutorial_only(repo, capsys):
    first = commit(repo, "static/zh_CN/core/One.md")
    second = commit(repo, "static/zh_CN/core/One.md")
    target = commit(repo, "static/ja/guide/One.md")
    checks = [
        ("products-docs", first),
        ("products-docs", second),
        ("product-languages", second),
        ("product-media", second),
        ("docs-center", second),
    ]
    argv = [arg for source, prior in checks for arg in ("--check", source, str(repo), prior, target)]
    assert status.main(argv) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["not_checked"] == ["internal-docs", "uiflow2-docs"]
    assert [row["hits"] for row in result["checks"]] == [{"M": 1}, {}, {}, {}, {"A": 1}]
    assert result["checks"][0]["categories"] == {"product_cn": 1, "tutorial": 1}
    assert result["checks"][1]["status"] == "no_input_diff"
    assert status.main(["--check", "products-docs", str(repo), second, target]) == 0


def test_moves_across_inputs_and_removed_tree(repo):
    prior = commit(repo, "static/zh_CN/unit/A.md", "static/zh_CN/unit/B.md")
    (repo / "static/zh_CN/unit/A.md").rename(repo / "static/zh_CN/intro.md")
    (repo / "static/zh_CN/unit/B.md").unlink()
    target = commit(repo)
    for source in ["products-docs", "product-languages", "product-media"]:
        assert status.check(source, repo, prior, target)["hits"] == {"D": 2}
    assert status.check("docs-center", repo, prior, target)["hits"] == {"A": 1}
    (repo / "static/zh_CN/intro.md").unlink()
    gone = commit(repo, "README.md")
    row = status.check("docs-center", repo, target, gone)
    assert row["reason"] == "target_root_missing" and row["hits"] == {"D": 1}
    assert row["status"] == "unverified"


@pytest.mark.parametrize(
    ("path", "sources"),
    [
        ("static/json/product_collection_cn.json", status.DOCS),
        (
            "static/json/product_collection_en.json",
            ("product-media", "product-languages", "docs-center"),
        ),
        ("static/zh_CN/StackChan.md", ("products-docs", "product-media", "product-languages")),
        ("static/ja/core/One.md", ("product-languages", "product-media")),
        ("static/en/hat/b.md", ("product-languages", "product-media")),
        ("static/zh_CN/protocol/Bus.md", ("docs-center", "product-media")),
        ("static/zh_CN/shared/diagram.PDF", ("product-media",)),
        ("static/zh_CN/shared/board.png", ("product-media",)),
        ("static/zh_CN/intro/Guide.md", ("docs-center",)),
        ("static/json/start_page_en.json", ("docs-center",)),
        ("static/json/download.json", ("docs-center",)),
        ("libs/static-cache.js", ("docs-center",)),
    ],
)
def test_document_inputs(path, sources):
    assert set(status.INPUTS[status._category("docs-center", path)]) == set(sources)


def test_portal_catalog_only_and_untrusted_environment(repo, monkeypatch):
    prior = commit(repo, "doc/folder/page.MD")
    target = commit(repo, "public/catalog.js")
    changed = commit(repo, "doc/folder/page.MD")
    (repo / "doc/folder/cache.md").write_text("unpublished")
    git(repo, "add", "-A")
    (repo / "doc/folder/page.MD").unlink()
    monkeypatch.setenv("GIT_DIR", str(repo / "missing"))
    monkeypatch.setenv("GIT_TRACE", str(repo / "unwanted-trace"))
    before = {p: p.stat().st_mtime_ns for p in repo.rglob("*") if p.is_file()}
    assert status.check("internal-docs", repo, prior, target)["categories"] == {"portal_navigation": 1}
    assert status.check("internal-docs", repo, target, changed)["hits"] == {"M": 1}
    same = status.check("internal-docs", repo, changed, changed)
    assert same["categories"] == {} and same["same_commit"]
    assert {p: p.stat().st_mtime_ns for p in repo.rglob("*") if p.is_file()} == before


def test_uiflow_examples_translations_boards_skill_and_notices(repo):
    prior = commit(repo, "docs/source/hardware/example.rst")
    target = commit(
        repo,
        "docs/source/hardware/example.rst",
        "docs/locales/zh_CN/LC_MESSAGES/hardware/example.po",
        "docs/source/quick-reference/board-capabilities.json",
        "tools/knowledge-base/uiflow2-coder/docs/hardware/example.md",
        "tools/knowledge-base/uiflow2-coder/docs/COPYRIGHT.md",
        "LICENSE",
        "examples/controllers/board/sample.py",
        "examples/unit/device/demo.m5f2",
        "examples/controllers/corep4x/README.md",
        "ports/board/runtime.c",
    )
    row = status.check("uiflow2-docs", repo, prior, target)
    assert row["categories"] == {
        "uiflow_notice": 2,
        "uiflow_page": 4,
        "uiflow_example": 3,
        "outside": 1,
    }
    assert row["hits"] == {"A": 8, "M": 1}
    extra = commit(repo, "examples/new_family/board/sample.py")
    unclassified = status.check("uiflow2-docs", repo, target, extra)
    assert unclassified["status"] == "review" and unclassified["categories"] == {"unknown": 1}


def test_refs_history_unknown_source_and_redaction(repo, capsys):
    prior = commit(repo, "doc/synthetic-private.md")
    target = commit(repo, "doc/synthetic-private.md")
    git(repo, "tag", "-a", "annotated", "-m", "tag")
    tag = git(repo, "rev-parse", "annotated")
    for bad in (target[:12], "HEAD", "d" * 40, tag, "synthetic-private"):
        assert status.check("internal-docs", repo, prior, bad)["status"] == "unverified"
    sibling = git(repo, "commit-tree", target + "^{tree}", "-p", prior, "-m", "other")
    assert status.check("internal-docs", repo, sibling, target)["reason"] == "not_ancestor"
    for bad in (tag, "d" * 40, git(repo, "rev-parse", "HEAD^{tree}")):
        assert status.check("internal-docs", repo, prior, bad)["reason"] == "commit_missing_or_invalid"
    assert status.check("internal-docs", repo, target, prior)["reason"] == "not_ancestor"
    assert status.check("docs-center", repo, prior, target)["reason"] == "published_root_missing"
    assert (
        status.check("internal-docs", repo / "doc", prior, target)["reason"]
        == "repository_root_required"
    )
    args = [
        "--check",
        "internal-docs",
        str(repo),
        prior,
        target,
        "--check",
        "synthetic-private",
        str(repo),
        prior,
        target,
        "--check",
        "internal-docs",
        str(repo / "synthetic-private"),
        prior,
        target,
    ]
    assert status.main(args) == 2
    with pytest.raises(SystemExit) as exc:
        status.main([*args, "--synthetic-private"])
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert [c["status"] for c in json.loads(out)["checks"]] == ["review", "unverified", "unverified"]
    for value in [prior, target, str(repo), "synthetic-private", "synthetic-prose"]:
        assert value not in out + err


def test_shallow_and_grafted_history(repo):
    prior = commit(repo, "doc/page.md")
    target = commit(repo, "doc/page.md")
    shallow = repo / ".git/shallow"
    shallow.write_text(prior + "\n")
    assert status.check("internal-docs", repo, prior, target)["reason"] == "shallow_history"
    shallow.unlink()
    (repo / ".git/info/grafts").write_text(target + "\n")
    assert status.check("internal-docs", repo, prior, target)["reason"] == "grafted_history"


def test_metadata_only_even_with_replace_refs_and_missing_blob(repo):
    prior = commit(repo, "doc/page.md")
    target = commit(repo, "doc/page.md")
    git(repo, "replace", prior, target)
    blob = git(repo, "rev-parse", target + ":doc/page.md")
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    row = status.check("internal-docs", repo, prior, target)
    assert row["hits"] == {"M": 1} and not row["same_commit"]


def test_unrecognized_and_nonregular_files_never_look_clean(repo):
    prior = commit(repo, "doc/page.md")
    second = commit(repo, "doc/incomplete\nname.md", "doc/asset.dat")
    git(repo, "update-index", "--add", "--cacheinfo", "160000", second, "doc/module.md")
    git(repo, "commit", "-qm", "gitlink")
    row = status.check("internal-docs", repo, prior, git(repo, "rev-parse", "HEAD"))
    assert row["categories"] == {"unknown": 3}
    assert row["status"] == "review" and not row["hits"]
