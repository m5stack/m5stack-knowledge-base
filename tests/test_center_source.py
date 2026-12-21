"""Small, local Git fixtures for the public documentation publication boundary."""

import hashlib
import json
import subprocess

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ops import center_source as source
from ops.center_directory import DIRECTORIES, directory_aliases
from ops.center_safety import MARKER, screen


def git(repo, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgSign=false",
                *args,
            ]
        )
        .decode()
        .strip()
    )


def put(repo, path, content):
    dest = repo / "static" / path
    dest.parent.mkdir(exist_ok=True, parents=True)
    if isinstance(content, dict):
        content = json.dumps(content, ensure_ascii=False)
    dest.write_bytes(content.encode() if isinstance(content, str) else content)
    return dest


def snap(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Source revision")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def docs(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    for lang, cat in source.CATALOGS.items():
        rows = [
            {"name": name, "sku": sku, "link": f"/{lang}/{route}", "public": public}
            for name, sku, route, public in [
                ("Demo7", "Q7/Q7-X", "core/Demo7", True),
                ("Demo7-SE", "Q7-SE", "core/Demo7-SE", True),
                ("M5Camera", "Q11", "core/M5Camera", True),
                ("Prototype", "Q12", "new/prototype", False),
            ]
        ]
        put(repo, cat.removeprefix("static/"), {"Products": rows})
    return repo


def test_git_routes_languages_classification_and_original_bytes(docs, tmp_path):
    raw = (
        b"\xef\xbb\xbf# [Camera](https://example.invalid)\r\n\r\n"
        b"Setup. [PDF](https://example.invalid/spec.pdf)\r\n"
    )
    path = "zh_CN/arduino/m5demo7/camera.md"
    live = put(docs, path, raw)
    put(docs, "ja/protocol/Q7-SE/I2C.md", "# 通信\n接続を確認")
    put(docs, "en/guide/ezdata2/api.md", "# Cloud\nDownload the example.")
    put(docs, "en/guide/common/internal_fw_upgrade.md", "# Demo7 / Demo7-SE\n[link](/en/core/Demo7)")
    put(docs, "en/arduino/projects/module/demo.md", "# Demo\nSample code")
    put(docs, "zh_CN/未来/算法 + 示例.md", "# 测试\n## 新功能\n敬请期待\n## 已开放\n可用")
    put(docs, "en/guide/empty.md", "# Page\nComing soon...")
    put(docs, "zh_CN/new/prototype.md", "# Prototype\nNot yet published.")
    put(docs, "zh_CN/core/Demo7.md", "# Public product\nNot a tutorial.")
    put(docs, "ja/unit/test.md", "# Unsupported product\nSpecifications")
    put(docs, "other/test.md", "not a site route")
    put(docs, "json/more.json", "not a supported directory")
    put(docs, "en/guide/archive.zip", b"test")
    commit = snap(docs)
    live.write_text("Uncommitted text.")
    put(docs, "en/guide/draft_not_tracked.md", "old")
    out = tmp_path / "out"
    summary = source.prepare(out, docs, commit)
    bundle = source.load_bundle(out)
    pages = {p.path: p for p in bundle.pages}
    assert summary["target"] == commit and bundle.parents == []
    assert set(bundle.catalog_sha256) == set(source.CATALOGS)
    assert summary["selected"] == summary["markdown"] == 6 and not summary["directories"]
    assert summary["bundle_sha256"] == hashlib.sha256((out / "center.json").read_bytes()).hexdigest()
    assert bundle.skipped == {"catalog_product": 2, "empty_or_placeholder": 1, "product_tree": 1}
    assert all(not p.original_sha256 for p in pages.values())
    page = pages[path]
    assert page.title == "Camera" and page.family == "arduino" and page.role == "tutorial"
    assert page.related_products == ["Demo7"] and set(page.aliases) == {"Q7", "Q7-X", "camera"}
    assert source.read_page(out, page) == raw
    assert pages["ja/protocol/Q7-SE/I2C.md"].related_products == ["Demo7-SE"]
    assert pages["ja/protocol/Q7-SE/I2C.md"].role == "reference"
    assert pages["en/guide/common/internal_fw_upgrade.md"].related_products == ["Demo7", "Demo7-SE"]
    assert pages["en/guide/ezdata2/api.md"].role == "service"
    assert pages["en/arduino/projects/module/demo.md"].role == "example"
    assert pages["zh_CN/未来/算法 + 示例.md"].source_url.endswith("%20%2B%20%E7%A4%BA%E4%BE%8B")
    assert source.prepare(tmp_path / "copy", docs, commit) == summary


@pytest.mark.parametrize(
    "value",
    [
        "# To do\n\n![alt](img.png)\n<!-- TODO -->\n\n**敬请期待**",
        "# 予告\n\n準備中…",
        "## coming soon...\n# Title\n## Example\nTemplate to fill in",
        "# Title\n\n<!-- commentary -->",
        '# Page\n\n<span class="product-sku">SKU:Q7</span>\nSpecs',
        "<!-- DRAFT -->\n# Do not index\nContent",
        "---\npublic: false\n---\n# Page\nContent",
        "---\ndraft: true\n---\n# Page\nContent",
        "# Private\nNotes",
    ],
)
def test_exclude_withheld_or_placeholder(value):
    assert source._reason(value)


@pytest.mark.parametrize(
    "path",
    [
        "en/private/doc.md",
        "en/guide/foo.draft.md",
        "ja/.hidden/page.md",
        "zh_CN/_drafts/topic.md",
        "en/internal/tutorial.md",
    ],
)
def test_non_public_paths(path):
    assert source._excluded(path) == "unpublished_path"


def test_ancestry_and_git_objects(docs, tmp_path):
    original = put(docs, "zh_CN/guide/first.md", "# Original\nFirst")
    first = snap(docs)
    original.rename(original.with_name("renamed.md"))
    later = snap(docs)
    for i, rev in enumerate(("HEAD", first[:12], "-h")):
        with pytest.raises(HTTPException):
            source.prepare(tmp_path / str(i), docs, rev)
    with pytest.raises(HTTPException) as e:
        source.prepare(tmp_path / "back", docs, first, parents=[later])
    assert e.value.status_code == 409
    source.prepare(tmp_path / "ok", docs, later, parents=[first, first])
    assert source.load_bundle(tmp_path / "ok").parents == [first]
    original.symlink_to("renamed.md")
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "linked", docs, snap(docs))
    original.unlink()
    original.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "pointer", docs, snap(docs))
    assert not (tmp_path / "pointer" / "center.json").exists()


def test_read_back_rejects_tampering_and_hostile_paths(docs, tmp_path):
    put(docs, "en/guide/tool.md", "# Title\nOriginal")
    out = tmp_path / "out"
    source.prepare(out, docs, snap(docs))
    bundle = source.load_bundle(out)
    page = bundle.pages[0]
    for changes in [
        {"path": "en/../tool.md"},
        {"locale": "zh_CN"},
        {"family": "unit"},
        {"role": "service"},
        {"source_url": "https://example.invalid/"},
        {"original_sha256": page.sha256},
    ]:
        with pytest.raises((ValidationError, HTTPException)):
            source.Page(**(page.model_dump() | changes))
    with pytest.raises(ValidationError):
        source.Bundle(**(bundle.model_dump() | {"pages": [page, page]}))
    with pytest.raises(HTTPException):
        source.read_page(out, page.model_copy(update={"title": "Spoofed title"}))
    f = out / "pages" / page.path
    f.write_bytes(b"replacement")
    with pytest.raises(HTTPException):
        source.read_page(out, page)
    f.unlink()
    f.symlink_to(docs / "static" / page.path)
    with pytest.raises(OSError):
        source.read_page(out, page)


def directories():
    start = {
        "Introduction": {"title": "Get started", "desc": "Project selector"},
        "ContentsCategory": ["Tools"],
        "Contents": [
            {
                "category": "Tools",
                "detail": [
                    {"title": "Installer", "link": "/en/guide/setup"},
                    {"title": "Port", "desc": "Connector without a link"},
                ],
            }
        ],
    }
    download = {
        "resource": {
            "USB Driver": {
                "list": [
                    {
                        "Name": "Demo USB",
                        "Link": "https://example.invalid/setup.exe",
                        "Type": "resource",
                    }
                ]
            }
        }
    }
    return {
        path: (download if item.family == "download" else start) for path, item in DIRECTORIES.items()
    }


def test_directories_are_the_json_not_the_linked_binary(docs, tmp_path):
    for path, body in directories().items():
        put(docs, path, body)
    out = tmp_path / "out"
    summary = source.prepare(out, docs, snap(docs))
    assert summary["directories"] == summary["selected"] == 4
    for page in source.load_bundle(out).pages:
        assert source.read_page(out, page) == (docs / "static" / page.path).read_bytes()
        if page.path == "json/download.json":
            assert page.locale == "multi" and page.role == "service"
            assert {"USB 驱动", "Demo USB"} <= set(page.aliases)
            assert page.source_url == "https://docs.m5stack.com/en/download"
        else:
            assert page.role == "guide" and page.family == "start"
            assert {"Tools", "Installer", "Port"} <= set(page.aliases)
            assert page.source_url.endswith("/" + page.locale + "/start")
    assert len(list((out / "pages").rglob("*.json"))) == 4
    (docs / "static/json/start_page_ja.json").unlink()
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "partial", docs, snap(docs))


def test_reject_incomplete_or_invalid_directory_data(docs, tmp_path):
    (docs / "libs").mkdir()
    (docs / "libs/static-cache.js").write_text("// loader")
    put(docs, "en/guide/intro.md", "# Guide\nPublic")
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "missing", docs, snap(docs))
    records = directories()
    top = "json/start_page_cn.json"
    records[top]["ContentsCategory"] = []
    with pytest.raises(HTTPException):
        directory_aliases(top, json.dumps(records[top]))
    path = "json/download.json"
    rows = records[path]["resource"]["USB Driver"]["list"]
    rows.extend([dict(rows[0], Name="Tool" + str(i)) for i in range(60)])
    rows[-1]["Link"] = "javascript:invalid"
    with pytest.raises(HTTPException):
        directory_aliases(path, json.dumps(records[path]))


def test_explicit_sample_credentials_are_screened_without_hiding_steps(docs, tmp_path):
    value = "".join(str(i) + chr(65 + i) + chr(97 + i) for i in range(10))
    data = (
        "\ufeff# Cloud\r\n\r\nUse the sample:\r\n"
        f'deviceToken = "{value}"\r\n'
        f"fetch('/v1/data/{value}')\r\n"
        "\r\nSee the tutorial.\r\n"
    ).encode()
    entry = put(docs, "zh_CN/guide/ezdata2/api.md", data)
    out = tmp_path / "out"
    result = source.prepare(out, docs, snap(docs))
    assert result["screened"] == 1
    p = source.load_bundle(out).pages[0]
    assert p.original_sha256 == hashlib.sha256(data).hexdigest()
    assert entry.read_bytes() == data
    assert source.read_page(out, p) == data.replace(value.encode(), MARKER.encode())
    assert value.encode() not in (out / "center.json").read_bytes()
    # Updating a forged record's hash cannot turn an unscreened copy into a publication.
    (out / "pages" / p.path).write_bytes(data)
    forged = p.model_copy(update={"original_sha256": None, "sha256": p.original_sha256})
    with pytest.raises(HTTPException):
        source.read_page(out, forged)


def test_keep_placeholders_checksums_uuids_and_document_links():
    s = (
        "deviceToken=YOUR_DEVICE_TOKEN\napi_key=<replace-me>\n"
        "pageToken=123e4567-e89b-12d3-a456-426614174000\n"
        "Access token SHA-256: "
        + hashlib.sha256(b"public fixture").hexdigest()
        + "\n[token](https://example.invalid/manual/123456789abcde0123456789.html)\n"
    )
    assert screen(s) == s


def test_explicit_variant_and_labeled_product_links_require_support(docs, tmp_path):
    put(
        docs,
        "en/guide/demo7/setup.md",
        "# Demo7-SE setup\n[Table](/en/core/Demo7)\n[Camera](/en/core/M5Camera)\n",
    )
    put(
        docs,
        "en/guide/demo7/sensor.md",
        "# Demo7 setup\n[M5Camera](https://docs.m5stack.com/en/core/M5Camera#device)\n",
    )
    out = tmp_path / "out"
    source.prepare(out, docs, snap(docs))
    pages = {p.path: p for p in source.load_bundle(out).pages}
    assert pages["en/guide/demo7/setup.md"].related_products == ["Demo7-SE"]
    assert pages["en/guide/demo7/sensor.md"].related_products == ["Demo7", "M5Camera"]


def test_mask_high_confidence_examples_but_keep_commands_and_source_lines():
    value = hashlib.sha256(b"synthetic sample").hexdigest()[:32]
    label = "PRIVATE KEY"
    dummy = "ABCDEF123456" * 4
    text = (
        f"TimerCam('{value}', 0, 0)\n# Demo\n-----BEGIN {label}-----\n{dummy}\n-----END {label}-----\n"
    )
    result = screen(text)
    assert result.count(MARKER) == 2 and value not in result
    assert dummy not in result
    assert len(result.splitlines()) == len(text.splitlines())
    assert screen(result) == result


def test_git_batches_bound_memory():
    large = ("test", b"0", source.MAX_TEXT)
    small = ("other", b"1", 1)
    groups = list(source._groups([large, small, large, *([small] * 129)]))
    assert [len(g) for g in groups] == [1, 1, 1, 128, 1]
