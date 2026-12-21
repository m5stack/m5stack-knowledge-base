"""Resolve download *directory entries*. Never imply the software is archived or verified."""

from __future__ import annotations

import re

from . import knowledge
from .parsers_facts import fold

_DOWNLOAD = re.compile(
    r"下载(?!模式)|安装包|ダウンロード|入手(?:したい|でき|方法)|インストーラー?|"
    r"\b(?:downloads?\b(?! mode)|installers?\b|where (?:do|can) i (?:get|obtain)\b)",
    re.ASCII,
)
_DRIVER = re.compile(r"驱动(?:程序)?|ドライバ[ー]?|\bdrivers?\b", re.ASCII)
_MAC = re.compile(r"\b(?:mac(?:\s*os(?: x)?)?|os x)\b|苹果(?:电脑|系统)|マック", re.ASCII)
_WIN = re.compile(r"\bwin(?:dows)?[ -]?([0-9]*)\b|微软系统|ウィンドウズ", re.ASCII)
_X64 = re.compile(r"\b(?:x86[_ -]?64|amd64)\b", re.ASCII)
_OS = {"macos", "linux", "windows", "android", "ios", "x64", "arm", "arm64", "silicon", "64bit"}
_IGNORE = {
    "available",
    "build",
    "can",
    "could",
    "direct",
    "give",
    "computer",
    "binary",
    "device",
    "find",
    "laptop",
    "latest",
    "me",
    "need",
    "official",
    "obtain",
    "there",
    "want",
    "would",
    "your",
    "app",
    "bin",
    "center",
    "downloads",
    "driver",
    "drivers",
    "file",
    "firmware",
    "get",
    "install",
    "installer",
    "link",
    "links",
    "machine",
    "os",
    "package",
    "pc",
    "point",
    "provide",
    "run",
    "running",
    "software",
    "tool",
    "tools",
    "url",
    "version",
}


def normalize(text):
    text = _X64.sub(" x64 ", text)
    text = re.sub(r"\b64[ -]?bits?\b|64\s*(?:位|ビット)", " 64bit ", text, flags=re.ASCII)
    text = re.sub(r"\bapple\s+silicon\b", " silicon ", text, flags=re.ASCII)
    text = _DRIVER.sub(" driver ", text)
    text = _MAC.sub(" macos ", text).replace("リナックス", " linux ")
    return _WIN.sub(lambda m: " win" + m[1] + " " if m[1] else " windows ", text)


def requested(text):
    return bool(
        _DOWNLOAD.search(text)
        or _DRIVER.search(text)
        and (_MAC.search(text) or _WIN.search(text) or "usb" in text or "linux" in text)
    )


def strip(text):
    return normalize(_DOWNLOAD.sub(" ", text))


def _tokens(text):
    words = set(knowledge._tokens(normalize(re.sub(r"[_-]+", " ", _X64.sub(" x64 ", fold(text))))))
    if any(re.fullmatch(r"win[0-9]+", word) for word in words):
        words.add("windows")
    # An explicit CPU architecture stays mandatory. Bitness alone is
    # satisfied only by an entry that actually names a 64-bit variant.
    if words.intersection({"x64", "arm64"}):
        words.add("64bit")
    return words


def _constraints(words):
    # Technical names and platform restrictions must all belong to a single
    # directory entry. Never combine two entries just because they share a page.
    return {w for w in words if w.isascii() and w not in _IGNORE}


def constrained(words):
    """An absent platform or driver must not fall back to a generic introduction."""
    return bool(words & (_OS | {"driver", "usb"}) or any(re.fullmatch(r"win\d+", w) for w in words))


def matches_file(asset, words):
    """A file-only reader can see names, never a body's actual download links."""
    needed = _constraints(words)
    if "driver" in words and len(needed) > 1:
        needed.discard("usb")
    return not needed or any(needed <= _tokens(name) for name in asset.get("aliases", ()))


def entries(db, asset, words):
    needed = _constraints(words)
    if "driver" in words:
        needed.add("driver")
    if not needed and any(not w.isascii() and w not in {"工具", "软件", "链接", "资源"} for w in words):
        return
    rows = db.execute(
        """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
           WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start,c.id""",
        (asset["asset_id"], knowledge.PARSER_VERSION),
    )
    for row in rows:
        # Only the original group and Name qualify. Do not guess compatibility
        # from a CDN filename or treat an incidental URL as a platform label.
        if not needed <= _tokens(row["heading"]):
            continue
        yield {
            "type": "passage",
            "heading": row["heading"],
            "snippet": row["snippet"],
            "citation": knowledge._citation(asset, row["line_start"], row["line_end"]),
            "review_required": True,
        }
