"""The start/download pages are rendered from four JSON files, not Markdown.

Keep the original records, including language-specific links, notices and resource
types. An advertised download is not itself a knowledge-base file.
"""

from __future__ import annotations

import json
from typing import NamedTuple
from urllib.parse import urlsplit

from kb.db import check


class Entry(NamedTuple):
    locale: str
    family: str
    role: str
    title: str

    @property
    def url(self):
        return (
            f"https://docs.m5stack.com/{'en' if self.locale == 'multi' else self.locale}/{self.family}"
        )


DIRECTORIES = {
    "json/start_page_cn.json": Entry("zh_CN", "start", "guide", "M5Stack 文档中心快速入口与开发工具"),
    "json/start_page_en.json": Entry(
        "en", "start", "guide", "M5Stack Getting Started and Development Tools"
    ),
    "json/start_page_ja.json": Entry("ja", "start", "guide", "M5Stack クイックアクセスと開発ツール"),
    "json/download.json": Entry(
        "multi", "download", "service", "M5Stack 工具与 USB 驱动下载 / Downloads / ダウンロード"
    ),
}


def _text(value):
    check(isinstance(value, str) and value.strip(), 400, "Expected a directory label")
    return value.strip()


def _items(values):
    check(
        isinstance(values, list) and values and all(isinstance(v, dict) for v in values),
        400,
        "Invalid directory list",
    )
    return values


def _link(value, *, local=False):
    value = _text(value)
    url = urlsplit(value)
    check(
        "\\" not in value
        and not any(ord(c) < 32 for c in value)
        and (
            (local and value.startswith("/") and not value.startswith("//"))
            or (
                url.scheme in {"https", "http"}
                and url.hostname
                and not url.username
                and not url.password
            )
        ),
        400,
        "Invalid directory link",
    )


def _start(doc):
    intro = doc["Introduction"]
    _text(intro["title"])
    _text(intro["desc"])
    categories = [_text(group["category"]) for group in _items(doc["Contents"])]
    check(doc["ContentsCategory"] == categories, 400, "Inconsistent start page categories")
    yield from categories
    for group in doc["Contents"]:
        for entry in _items(group["detail"]):
            yield _text(entry["title"])
            if "link" in entry:
                _link(entry["link"], local=True)
            else:
                # Some connector descriptions have text but no button.
                _text(entry["desc"])


def _downloads(doc):
    groups = doc["resource"]
    check(isinstance(groups, dict) and groups, 400, "Missing download groups")
    for category in groups:
        yield _text(category)
    if "USB Driver" in groups:
        yield from ("USB 驱动", "驱动下载", "USBドライバー")
    for group in groups.values():
        for entry in _items(group["list"]):
            yield _text(entry["Name"])
            _text(entry["Type"])
            _link(entry["Link"])


def directory_aliases(path, data):
    """Validate every entry even if only the first 50 labels fit in the catalog."""

    def unique(pairs):
        obj = dict(pairs)
        check(len(obj) == len(pairs), 400, "Duplicate directory key")
        return obj

    try:
        doc = json.loads(data, object_pairs_hook=unique)
        labels = _downloads(doc) if DIRECTORIES[path].family == "download" else _start(doc)
        return list(dict.fromkeys(labels))[:50]
    except (KeyError, TypeError, ValueError, RecursionError):
        check(False, 400, "Malformed documentation directory")
