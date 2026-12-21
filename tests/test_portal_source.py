"""Only synthetic, local materials. Never load an operator's checkout or bundle."""

import hashlib
import json
import subprocess

import pytest
from fastapi import HTTPException

from kb.originals import metadata
from ops import portal_source as source
from ops.center_safety import MARKER, screen_internal


def git(root, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=root,
        )
        .decode()
        .strip()
    )


def repository(tmp_path):
    repo = tmp_path / "git"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


def commit(repo, entries):
    for relative, text in entries.items():
        target = repo / "doc" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            target.unlink()
        else:
            target.write_bytes(text.encode())
    git(repo, "add", ".")
    git(repo, "commit", "--allow-empty", "--quiet", "-m", "snapshot")
    return git(repo, "rev-parse", "HEAD")


def test_pinned_full_tree_new_families_and_unique_titles(tmp_path):
    repo = repository(tmp_path)
    (repo / "README.md").write_text("Not served")
    (repo / "docs").mkdir()
    (repo / "docs/extra.md").write_text("Not served either")
    first = commit(
        repo,
        {
            "新组/04. 实验助手.md": "# AI 教程\n\n见 [附件](../images/chart.svg)\n",
            "分组/子目录/小工具.md": "# AI 教程\n\n另一节\n",
            "分组/参考.md": "# 接口参考\n\n说明\n",
            "应用.MD": "# 工具服务\n\n示例说明。\n",
            "示例.md": "# 入门案例\n\n操作。\n",
            "短文.md": "无一级标题时使用文件名。\n",
            "软件.zip": "ignored",
        },
    )
    commit(repo, {"示例.md": None, "下一版.md": "newer page"})
    (repo / "doc/应用.MD").write_text("Uncommitted content")
    folder = tmp_path / "bundle"
    summary = source.prepare(folder, repo, first)
    assert summary["target"] == first and summary["selected"] == 6
    assert summary["skipped"] == {"non_markdown": 1}
    assert summary["roles"] == {"tutorial": 2, "guide": 1, "service": 1, "reference": 1, "example": 1}
    assert "实验助手" not in json.dumps(summary, ensure_ascii=False)
    bundle = source.load_bundle(folder)
    pages = {p.path: p for p in bundle.pages}
    assert len({p.title for p in pages.values()}) == 6
    assert pages["应用.MD"].family == "综合" and pages["短文.md"].title == "短文"
    p = pages["新组/04. 实验助手.md"]
    assert p.title == "AI 教程 · 新组" and p.family == "新组"
    assert {"实验助手", "AI", "人工智能"} <= set(p.aliases)
    assert p.locale == "zh_CN"
    assert b"../images/chart.svg" in source.read_page(folder, p)
    for page in pages.values():
        expected = git(repo, "show", first + ":doc/" + page.path)
        assert source.read_page(folder, page).decode().strip() == expected
        assert page.original_sha256 is None
    assert len([f for f in (folder / "pages").rglob("*") if f.is_file()]) == 6
    assert (folder / "portal.json").stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        source.prepare(folder, repo, first)


@pytest.mark.parametrize(
    "line,values",
    [
        ("用户名：**learner9**，默认密码：**sx!7**", ["learner9", "sx!7"]),
        ("账号和密码分别是 learner9 和 sx!7", ["learner9", "sx!7"]),
        ("用户名/密码：learner9 / sx!7", ["learner9", "sx!7"]),
        ("密码是月光口令", ["月光口令"]),
        ('key="演示用非英文值"', ["演示用非英文值"]),
        ("key = sample-agent-17", ["sample-agent-17"]),
        ("授权码：6387", ["6387"]),
        ("帐号：学习者", ["学习者"]),
        ("登录口令：\n\x60\x60\x60text\nsx!7\n\x60\x60\x60", ["sx!7"]),
        ("账号\nlearner9", ["learner9"]),
        (
            "| 账号 | 密码 | 说明 |\n| --- | --- | --- |\n| learner9 | sx!7 | 步骤 |",
            ["learner9", "sx!7"],
        ),
        ("| 用户名 | learner9 |\n| 密码 | sx!7 |", ["learner9", "sx!7"]),
        ("export APP_ACCESS_TOKEN='sample-agent-17'", ["sample-agent-17"]),
        (
            '{"authorization":"Bearer sample-agent-17","password":"a long sample"}',
            ["sample-agent-17", "a long sample"],
        ),
        ('-H "Authorization: Basic T25seSBBIFRlc3Q="', ["T25seSBBIFRlc3Q="]),
        ("ssh learner9@host.invalid", ["learner9"]),
        ("curl --user learner9:sx!7", ["learner9", "sx!7"]),
        ("服务 https://learner9:sx!7@demo.invalid", ["learner9", "sx!7"]),
        ("分享 https://demo.invalid/s/syntheticCode9 提取码：7132", ["syntheticCode9", "7132"]),
        ("订阅 https://demo.invalid/feed?access_token=syntheticToken42", ["syntheticToken42"]),
        (
            "跳转 https://demo.invalid/r?next=https%3A%2F%2Fdemo.invalid%2F%3Ftoken%3DsyntheticToken42",
            ["syntheticToken42"],
        ),
        ("地址 https://demo.invalid/#token=syntheticToken42", ["syntheticToken42"]),
        (
            "-----BEGIN PRIVATE KEY-----\nexample-only-base64\n-----END PRIVATE KEY-----",
            ["example-only-base64"],
        ),
        ("联系 learner9@example.invalid", ["learner9@example.invalid"]),
    ],
)
def test_private_forms_masked_without_reflow(line, values):
    cleaned = screen_internal(line)
    assert MARKER in cleaned and all(v not in cleaned for v in values)
    assert cleaned.count("\n") == line.count("\n")
    assert screen_internal(cleaned) == cleaned


def test_ordinary_prose_placeholders_and_links_unchanged():
    raw = (
        "# 配置 API Key\n\n生成密码后请妥善保管。\n"
        "打开 https://docs.example.invalid/start?view=doc&page=2 和 [使用说明](./manual.md)\n"
        "Authorization: Bearer <你的令牌>\nAPI_KEY=$API_KEY\nTOKEN=${MY_TOKEN}\n"
        "|名称|步骤|\n|---|---|\n|密码|在网页上设置|\n|工具|使用指导|\n"
    )
    assert screen_internal(raw) == raw


def test_preserve_bytes_and_reject_unscreened_or_forged_payload(tmp_path):
    repo = repository(tmp_path)
    key = "sk-" + "A4b2" * 8
    text = f'\ufeff# 建立连接\r\n\r\napi_key = "{key}"\r\n发出请求 {key}\n'
    first = commit(repo, {"教程.md": text})
    folder = tmp_path / "private"
    assert source.prepare(folder, repo, first)["screened"] == 1
    page = source.load_bundle(folder).pages[0]
    cleaned = source.read_page(folder, page)
    assert cleaned == text.replace(key, MARKER).encode()
    assert page.original_sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert page.sha256 == hashlib.sha256(cleaned).hexdigest()
    assert key.encode() not in (folder / "portal.json").read_bytes()
    assert (repo / "doc/教程.md").read_bytes() == text.encode()
    with pytest.raises(HTTPException):
        source.read_page(folder, page.model_copy(update={"aliases": ["unexpected"]}))
    target = folder / "pages" / page.path
    target.write_text(text)
    forged = page.model_copy(update={"sha256": page.original_sha256, "original_sha256": None})
    with pytest.raises(HTTPException, match="Unscreened"):
        source.read_page(folder, forged)
    target.unlink()
    target.symlink_to(repo / "doc/教程.md")
    with pytest.raises(OSError):
        source.read_page(folder, forged)


def test_bad_revisions_unsafe_paths_and_empty_snapshot_refused(tmp_path):
    repo = repository(tmp_path)
    first = commit(repo, {"a.md": "# First\n"})
    second = commit(repo, {"a.md": None})
    with pytest.raises(ValueError):
        source.prepare(tmp_path / "empty", repo, second)
    with pytest.raises(HTTPException, match="ancestor"):
        source.prepare(tmp_path / "old", repo, first, second)
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "live", repo, "HEAD")
    (repo / "doc/alias.md").symlink_to("../README.md")
    third = commit(repo, {})
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "symlink", repo, third)
    for path in (
        "../a.md",
        "/doc/a.md",
        "a.md/../b.md",
        "unsafe%2fdir.md",
        "a\\b.md",
        "a.json",
        "a?.md",
    ):
        with pytest.raises((ValueError, HTTPException)):
            source._route(path)


def test_metadata_cannot_cross_source_boundaries():
    values = {
        "path": "未知目录/help.md",
        "title": "说明",
        "source": source.SOURCE,
        "source_rev": "a" * 40,
        "repo": source.SOURCE,
        "path_in_repo": "doc/未知目录/help.md",
        "family": "未知目录",
        "role": "guide",
        "locale": "zh_CN",
        "original_sha256": "b" * 64,
    }
    assert metadata(source.COLLECTION, "item", values)["title"] == "说明"
    for bad in (
        {"locale": "en"},
        {"source": "docs-center"},
        {"repo": "elsewhere"},
        {"source_rev": "HEAD"},
        {"family": "other"},
        {"role": "product"},
        {"product": "Widget"},
        {"path_in_repo": "docs/help.md"},
        {"path": "unsafe.csv", "path_in_repo": "doc/unsafe.csv", "family": "综合"},
    ):
        with pytest.raises(HTTPException):
            metadata(source.COLLECTION, "item", values | bad)
    with pytest.raises(HTTPException):
        metadata("docs-center", "item", values)
    with pytest.raises(HTTPException):
        metadata("misc", "item", values)


def test_aliases_do_not_include_configuration_or_repeated_case():
    page = source._page("指南/01. settings.json.md", b"# ai AI ModelTool API_KEY=demo-x\n\nUsage")
    assert {"AI", "人工智能", "ModelTool"} <= set(page.aliases)
    assert not {"settings.json", "demo-x", "API_KEY", "REDACTED"}.intersection(page.aliases)
    assert len({a.casefold() for a in page.aliases}) == len(page.aliases)
