"""Prepare only the screened Markdown tree of a pinned internal documentation commit."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from kb.access import Model, Short, relative
from kb.db import canonical, check, digest
from kb.importer import read_local
from kb.originals import validate_file
from kb.parsers import MAX_TEXT, parse
from kb.titles import document
from ops import portal_catalog, portal_notes
from ops.center_safety import MARKER, screen_internal
from ops.prepare_pilot import LIMIT
from ops.product_sync import Checksum, Revision

COLLECTION = SOURCE = "internal-docs"
_NUMBER = re.compile(r"^\s*\d{1,3}(?:[._-]\d{1,3})*[.、)_\s-]+")
_TOOL = re.compile(r"(?<![a-zA-Z0-9_-])[A-Za-z][A-Za-z0-9+.-]{1,39}(?![a-zA-Z0-9_-])")
_GENERIC = re.compile(
    r"(?i)api|json|url|http|https|html|yaml|yml|xml|toml|key|token|secret|redacted|password|"
    r"config|configuration|post|get|guide|settings|readme|how|with|and|from|use|the|for|app|web|"
    r"配置|配置项|使用|教程|指南|说明|参考|安装|部署|服务|(?:.*[.])(?:json|yaml|toml|env|ini|cfg)"
)
_SYNONYMS = {
    "ai": "人工智能",
    "llm": "大语言模型",
    "mcp": "模型上下文协议",
    "cli": "命令行",
    "ide": "集成开发环境",
}


def _family(path):
    return path.partition("/")[0] if "/" in path else "综合"


def _route(path):
    check(
        path == relative(path)
        and relative("doc/" + path) == "doc/" + path
        and not any(ch in path for ch in "%?#")
        and PurePosixPath(path).suffix.casefold() == ".md"
        and screen_internal(path) == path,
        400,
        "Unsafe internal documentation path",
    )
    return path


class Page(Model):
    path: str
    sha256: Checksum
    original_sha256: Checksum | None = None
    title: Short
    family: Short
    role: Literal["service", "tutorial", "reference", "guide", "example"]
    locale: Literal["zh_CN"] = "zh_CN"
    aliases: list[Short] = Field(max_length=50)
    # Keep older snapshots and approval digests unchanged without navigation.
    catalog_count: int = Field(
        default=0, strict=True, ge=0, le=portal_catalog.MAX_ADDED, exclude_if=lambda n: n == 0
    )

    @model_validator(mode="after")
    def validate_page(self):
        if (
            self.original_sha256 == self.sha256
            or self.family != _family(_route(self.path))
            or self.catalog_count > len(self.aliases)
        ):
            raise ValueError("Invalid portal entry")
        return self


class Bundle(Model):
    format: Literal["portal-v1"]
    target: Revision
    parents: list[Revision] = Field(max_length=1)
    pages: list[Page] = Field(min_length=1)
    skipped: dict[
        Literal[
            "non_markdown",
            "catalog_invalid",
            "catalog_unmatched",
            "catalog_unparsed",
            "catalog_no_topics",
            "catalog_filtered",
            "catalog_unlisted",
            "catalog_limited",
        ],
        int,
    ]

    @model_validator(mode="after")
    def validate_bundle(self):
        paths = [p.path for p in self.pages]
        if (
            paths != sorted(paths)
            or len({p.casefold() for p in paths}) != len(paths)
            or len({p.title.casefold() for p in self.pages}) != len(paths)
            or any(n < 0 for n in self.skipped.values())
        ):
            raise ValueError("Invalid portal snapshot")
        return self


def _role(path, title):
    label = title + " " + PurePosixPath(path).stem
    if re.search(r"示例|实例|案例|样例|演示|\b(?:example|demo)\b", label, re.IGNORECASE):
        return "example"
    if re.search(
        r"参考|规范|速查|常见问题|接口说明|接口文档|\b(?:faq|reference)\b", label, re.IGNORECASE
    ):
        return "reference"
    if re.search(r"服务|平台|网关|控制台|订阅|访问入口|资源目录|\bservices?\b", label, re.IGNORECASE):
        return "service"
    if re.search(
        r"教程|实战|实操|入门|搭建|安装|部署|上手|实践|配置|快速开始|\btutorial\b", label, re.IGNORECASE
    ):
        return "tutorial"
    return "guide"


def _aliases(stem, title):
    terms = [stem]
    names = re.sub(r"(?i)https?://\S+|\b[A-Z][A-Z0-9_.-]*\s*=\s*\S+", "", title + " " + stem)
    for name in _TOOL.findall(names):
        name = name.strip(".-")
        terms.append(name.upper() if name.casefold() in _SYNONYMS else name)
    for abbreviation, label in _SYNONYMS.items():
        if label in title + stem or any(t.casefold() == abbreviation for t in terms):
            terms.extend([abbreviation.upper(), label])
    unique = {}
    for t in terms:
        if (
            t
            and not _GENERIC.fullmatch(t)
            and t.casefold() != title.casefold()
            and MARKER not in t
            and not re.search(r"[/\\$={}:\x60]|(?:密钥|密码|账号|令牌)", t)
            and screen_internal(t) == t
        ):
            unique.setdefault(t.casefold(), t)
    return list(unique.values())[:50]


def _page(path, data, original=None):
    asset = {"collection": COLLECTION, "path": path}
    stem = _NUMBER.sub("", PurePosixPath(path).stem).strip()
    name = document(asset, parse(asset, data)).label
    title = _NUMBER.sub("", name).strip() or stem or name
    return Page(
        path=path,
        title=title,
        family=_family(path),
        role=_role(path, title),
        aliases=_aliases(stem, title),
        sha256=hashlib.sha256(data).hexdigest(),
        original_sha256=original,
    )


def _extend(page, terms):
    seen = {name.casefold() for name in [page.title, *page.aliases]}
    for term in terms:
        if term.casefold() in seen or _GENERIC.fullmatch(term) or not portal_catalog.permitted(term):
            continue
        if len(page.aliases) == 50 or page.catalog_count == portal_catalog.MAX_ADDED:
            return False
        seen.add(term.casefold())
        page.aliases.append(term)
        page.catalog_count += 1
    return True


def _names(text):
    return {n.casefold() for n in _TOOL.findall(text) if not _GENERIC.fullmatch(n)}


def _navigation(docs, target, pages, skipped):
    # A tag can refer to a different client. Keep a named tool's own identity
    # separate from a sibling guide that only mentions it in the navigation.
    owners = {p.path: _names(" ".join([p.title, p.path, *p.aliases])) for p in pages}
    known = set().union(*owners.values())
    labels, report, issues = portal_catalog.navigation(_git, docs, target, owners.keys())
    for page in pages:
        terms = []
        for term in labels.get(page.path, ()):
            if (_names(term) & known) - owners[page.path]:
                issues["catalog_filtered"] += 1
            else:
                terms.append(term)
        if not _extend(page, terms):
            issues["catalog_limited"] += 1
    skipped.update(issues)
    return {
        **report,
        "enriched_pages": sum(bool(p.catalog_count) for p in pages),
        "added_aliases": sum(p.catalog_count for p in pages),
    }


def _qualified(page, *, full):
    path = PurePosixPath(page.path)
    suffix = (
        str(path.with_suffix("")) if full else str(path.parent) if "/" in page.path else page.family
    )
    if len(suffix) > 120:
        suffix = suffix[:105] + "…" + digest(page.path)[:10]
    return page.title[: 253 - len(suffix)] + " · " + suffix


def _disambiguate(pages):
    """Prefer a short parent qualifier, using the full relative name only for ties."""
    duplicates = Counter(page.title.casefold() for page in pages)
    short = Counter(_qualified(p, full=False).casefold() for p in pages)
    for p in pages:
        if duplicates[p.title.casefold()] > 1:
            label = _qualified(p, full=False)
            p.title = _qualified(p, full=True) if short[label.casefold()] > 1 else label


def _git(docs, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(docs), *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )


def _tree(docs, target, parents):
    for rev in (target, *parents):
        check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", rev), 400, "Pin a full Git revision")
        check(
            _git(docs, "rev-parse", "--verify", rev + "^{commit}").strip() == rev.encode(),
            400,
            "Invalid commit",
        )
    for previous in parents:
        try:
            _git(docs, "merge-base", "--is-ancestor", previous, target)
        except subprocess.CalledProcessError:
            raise HTTPException(409, "Prior release is not an ancestor") from None
    tree = _git(docs, "ls-tree", "-r", "-z", "-l", target, "--", "doc")
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        meta, rawpath = entry.split(b"\t", 1)
        path = rawpath.decode()
        check(path.startswith("doc/"), 400, "Invalid document root")
        mode, kind, blob, size = meta.split()
        if not path.lower().endswith(".md"):
            yield None, None
            continue
        path = _route(path[4:])
        check(mode in {b"100644", b"100755"} and kind == b"blob", 400, "Not a regular document")
        check(int(size) <= MAX_TEXT, 413, "Document too large")
        raw = _git(docs, "cat-file", "blob", blob.decode())
        check(len(raw) == int(size), 409, "Incomplete Git object")
        check(not raw.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS")
        validate_file(path, raw, MAX_TEXT)
        yield path, raw


def _write(dest, data):
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with dest.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)


def prepare(
    output: Path,
    docs: Path,
    target: str,
    previous: str | None = None,
    *,
    reading_notes: Path | None = None,
):
    parents = [] if previous is None else [previous]
    pending = portal_notes.load(reading_notes) if reading_notes is not None else {}
    total = len(pending)
    pages, skipped = [], Counter()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for path, raw in _tree(docs, target, parents):
        if path is None:
            skipped["non_markdown"] += 1
            continue
        text = screen_internal(raw.decode("utf-8"))
        check(screen_internal(text) == text, 400, "Review screening")
        if instructions := pending.pop(path, None):
            text = instructions.apply(text)
        data = text.encode("utf-8")
        original = hashlib.sha256(raw).hexdigest() if raw != data else None
        page = _page(path, data, original)
        if instructions:
            check(original and MARKER in text, 400, "Expected a screened copy")
            validate_file(path, data, MAX_TEXT)
        _write(output / "pages" / path, data)
        pages.append(page)
    check(not pending, 409, "Reading instructions refer to absent documents")
    catalog = _navigation(docs, target, pages, skipped)
    _disambiguate(pages)
    bundle = Bundle(
        format="portal-v1",
        target=target,
        parents=parents,
        pages=sorted(pages, key=lambda p: p.path),
        skipped=skipped,
    )
    manifest = canonical(bundle.model_dump()) + "\n"
    _write(output / ".pending", manifest.encode())
    (output / ".pending").rename(output / "portal.json")
    return {
        "target": target,
        "selected": len(pages),
        "screened": sum(bool(p.original_sha256) for p in pages),
        **({"annotated": total} if total else {}),
        "roles": dict(Counter(p.role for p in pages)),
        "skipped": bundle.skipped,
        "catalog": catalog,
        "bundle_sha256": digest(manifest),
    }


def load_bundle(folder: Path) -> Bundle:
    return Bundle.model_validate_json(read_local(folder, "portal.json", LIMIT))


def read_page(folder: Path, page: Page) -> bytes:
    data = read_local(folder, "pages/" + page.path, MAX_TEXT)
    check(hashlib.sha256(data).hexdigest() == page.sha256, 409, "Document digest mismatch")
    check(not data.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS")
    validate_file(page.path, data, MAX_TEXT)
    text = data.decode("utf-8")
    check(screen_internal(text) == text, 400, "Unscreened document")
    check(not page.original_sha256 or MARKER in text, 400, "Missing screening marker")
    expected = _page(page.path, data, page.original_sha256)
    if page.catalog_count:
        _extend(expected, page.aliases[-page.catalog_count :])
    check(
        page.title
        in {expected.title, _qualified(expected, full=True), _qualified(expected, full=False)}
        and page == expected.model_copy(update={"title": page.title}),
        409,
        "Portal metadata mismatch",
    )
    return data
