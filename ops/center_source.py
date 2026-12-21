"""Build a reviewed publication bundle from the documentation site's Git routes.

Markdown follows generate-routes.js, the four index files follow static-cache.js.
Product pages have a different approval source. Links and attachments in Markdown
are references and never cause network requests during preparation or verification.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import quote

from pydantic import Field, model_validator

from kb.access import Model, Short, relative
from kb.catalog import _model_spans
from kb.db import canonical, check, digest
from kb.importer import read_git, read_local
from kb.originals import validate_file
from kb.parsers import MAX_TEXT, parse
from kb.titles import document
from ops.center_directory import DIRECTORIES, directory_aliases
from ops.center_safety import MARKER, screen
from ops.expand_products import PRODUCT_FILES, PRODUCT_ROOTS, _placeholder
from ops.prepare_pilot import LIMIT
from ops.product_sync import Checksum, Revision
from ops.signed_links import checked_public_text

COLLECTION = "docs-center"
SOURCE = "docs-center"
CATALOGS = {
    lang: f"static/json/product_collection_{code}.json"
    for lang, code in (("zh_CN", "cn"), ("en", "en"), ("ja", "ja"))
}
_HIDDEN = re.compile(
    r"(?i)^internal(?:\.md)?$|(?:^|[-_.])(?:drafts?|private|unpublished|hidden|templates?|backups?|tmp|"
    r"草稿|未发布|非公開|下書き)(?:[-_.]|$)"
)
_UNPUBLISHED = re.compile(
    r"(?im)^[ \t#>*_-]*(?:draft|private|internal only|unpublished|work in progress|wip|"
    r"仅供内部|内部文档|草稿|未公开|未发布|非公開|社内限定|下書き|"
    r"(?:publish(?:ed)?|public)\s*:\s*false|(?:draft|private|hidden)\s*:\s*true)\s*[!。….-]*\s*$"
)
_NOT_READY = re.compile(
    r"(?i)^(?:coming[\s_-]*soon|敬请期待|即将推出|待更新|準備中|工事中|近日公開|作成中|"
    r"しばらくお待ちください|under construction)$"
)


def _url(path):
    return "https://docs.m5stack.com/" + quote(path.removesuffix(".md"), safe="/")


def _excluded(path):
    route = relative(path)
    locale, _, rest = path.partition("/")
    check(
        route == path
        and locale in CATALOGS
        and rest.endswith(".md")
        and "?" not in path
        and "#" not in path
        and "%" not in path,
        400,
        "Invalid documentation route",
    )
    if any(x.startswith((".", "_")) or _HIDDEN.search(x) for x in rest.split("/")):
        return "unpublished_path"
    if rest.partition("/")[0] in PRODUCT_ROOTS or rest.removesuffix(".md") in PRODUCT_FILES:
        return "product_tree"
    return None


def _family(path):
    parts = path.split("/")
    return parts[1] if len(parts) > 2 else "guide"


def _role(path):
    root = _family(path).casefold()
    parts = set(path[:-3].casefold().split("/")[1:])
    if parts.intersection(
        {
            "service",
            "services",
            "ezdata",
            "ezdata2",
            "iot_cloud",
            "openai_api",
            "m5burner",
            "aiflow",
            "uiflow_web",
            "uiflow_desktop",
        }
    ):
        return "service"
    if parts.intersection({"projects", "examples", "example", "applications", "demos"}):
        return "example"
    if parts.intersection(
        {
            "protocol",
            "protocols",
            "api",
            "models",
            "components",
            "reference",
            "m5gfx",
            "m5unified",
            "product_release_timeline",
        }
    ):
        return "reference"
    if root in {
        "arduino",
        "uiflow",
        "uiflow2",
        "esp_idf",
        "homeassistant",
        "quick_start",
        "tutorial",
        "tutorials",
    }:
        return "tutorial"
    return "guide"


class Page(Model):
    path: Short
    sha256: Checksum
    original_sha256: Checksum | None = None
    title: Short
    role: Literal["service", "tutorial", "reference", "guide", "example"]
    family: Short
    locale: Literal["zh_CN", "en", "ja", "multi"]
    aliases: list[Short] = Field(default_factory=list, max_length=50)
    related_products: list[Short] = Field(default_factory=list, max_length=100)
    source_url: str

    @model_validator(mode="after")
    def validate_page(self):
        if self.sha256 == self.original_sha256:
            raise ValueError("Identical screened digest")
        if entry := DIRECTORIES.get(self.path):
            if (
                entry != (self.locale, self.family, self.role, self.title)
                or self.source_url != entry.url
            ):
                raise ValueError("Invalid directory metadata")
            return self
        if (
            _excluded(self.path)
            or not self.path.startswith(self.locale + "/")
            or self.source_url != _url(self.path)
            or self.role != _role(self.path)
            or self.family != _family(self.path)
        ):
            raise ValueError("Invalid documentation metadata")
        return self


class Bundle(Model):
    format: Literal["center-v1"]
    target: Revision
    parents: list[Revision]
    catalog_sha256: dict[str, Checksum]
    pages: list[Page] = Field(min_length=1)
    skipped: dict[str, int]

    @model_validator(mode="after")
    def validate_snapshot(self):
        paths = [p.path for p in self.pages]
        directories = DIRECTORIES.keys() & set(paths)
        if (
            set(self.catalog_sha256) != set(CATALOGS)
            or self.parents != sorted(set(self.parents))
            or (directories and directories != DIRECTORIES.keys())
            or paths != sorted(set(paths))
            or len({p.casefold() for p in paths}) != len(paths)
            or any(n < 0 for n in self.skipped.values())
        ):
            raise ValueError("Invalid documentation snapshot")
        return self


def _git(docs, *args, data=b""):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(docs), *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        input=data,
        timeout=60,
    )


def _routes(docs, target):
    roots = ["static/" + x for x in (*CATALOGS, *DIRECTORIES)]
    loader = "libs/static-cache.js"
    tree = _git(docs, "ls-tree", "-r", "-z", "-l", target, "--", *roots, loader)
    directories = set()
    has_loader = False
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        if path.decode() == loader:
            has_loader = True
            continue
        route = path.decode().removeprefix("static/")
        if route in DIRECTORIES:
            directories.add(route)
        elif not route.endswith(".md"):
            continue
        mode, kind, blob, size = meta.split()
        check(mode in {b"100644", b"100755"} and kind == b"blob", 400, "Not a regular document")
        check(int(size) <= MAX_TEXT, 413, "Document too large")
        yield route, blob, int(size)
    if has_loader or directories:
        check(directories == set(DIRECTORIES), 409, "Incomplete start/download directories")


def _groups(records):
    # Batch small sources while bounding the total output for large documents.
    group = []
    size = 0
    for row in records:
        if len(group) == 128 or size + row[2] > MAX_TEXT:
            yield group
            group, size = [], 0
        group.append(row)
        size += row[2]
    if group:
        yield group


def _blobs(docs, records):
    for group in _groups(records):
        data = b"".join(oid + b"\n" for _, oid, _ in group)
        stream = io.BytesIO(_git(docs, "cat-file", "--batch", data=data))
        for path, oid, size in group:
            header = stream.readline().split()
            check(header == [oid, b"blob", str(size).encode()], 409, "Git object mismatch")
            content = stream.read(size)
            check(len(content) == size and stream.read(1) == b"\n", 409, "Incomplete document")
            check(
                not content.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS"
            )
            validate_file(path, content, MAX_TEXT)
            yield path, content
        check(not stream.read(1), 409, "Unexpected Git output")


def _norm(term):
    return re.sub(r"[\s_./-]", "", term.casefold())


class _Products:
    """Exact directory, SKU and published product links can identify related hardware."""

    def __init__(self):
        self.names = defaultdict(set)
        self.links = {}
        self.codes = defaultdict(set)
        self.titles = defaultdict(set)

    def add(self, row):
        path = row["link"].lstrip("/").removesuffix(".md")
        if row.get("public") is not True:
            return
        name = row["name"]
        codes = [s.strip() for s in re.sub(r"(?i)^sku\s*:\s*", "", row["sku"]).split("/") if s.strip()]
        self.links[path] = name
        self.codes[name].update(codes)
        self.titles[name.casefold()].add(name)
        for term in [name, path.split("/")[-1], *codes]:
            self.names[_norm(term)].add(name)

    def labels(self, path, title, text):
        # A filename may describe a function. For example camera.md on a
        # controller is not an M5Camera page. Only consider the device folder,
        # published links and whole, unambiguous names in the printed title.
        names = set()
        for _, _, model in _model_spans(title.casefold(), self.titles):
            matches = self.titles[model]
            if len(matches) == 1 and (not model.isalpha() or len(model) >= 7):
                names.update(matches)
        # A variant-specific article in a family folder does not prove
        # applicability to its parent model.
        parts = path.split("/")
        if not names and len(parts) >= 4:
            key = _norm(parts[2])
            match = self.names.get(key) or self.names.get(key.removeprefix("m5"), set())
            if len(match) == 1:
                names.update(match)
        # A link labelled "compatibility table" is not a target identity.
        # Keep all links in the file, but only index corroborated names.
        for label, route in re.findall(
            r"\[([^]\n]{1,256})\]\((?:https://docs\.m5stack\.com)?/((?:zh_CN|en|ja)/[^)\s?#]+)",
            text,
        ):
            linked = self.links.get(route.removesuffix(".md"))
            if linked and linked in self.names.get(_norm(label), ()):
                names.add(linked)
        # Broad indexes are not product-specific instructions.
        if len(names) > 100:
            names.clear()
        tags = {PurePosixPath(path).stem.replace("_", " ")}
        tags.update(code for name in names for code in self.codes[name])
        return sorted(names), sorted(tags)[:50]


def _reason(text):
    first = text.lstrip()[:2048]
    if _UNPUBLISHED.search(first.replace("<!--", "").replace("-->", "")):
        return "unpublished"
    first = re.sub(r"<!--.*?-->", "", first, flags=re.DOTALL).lstrip()
    lead = first.split("\n", 1)[0].strip(" \t\r#>*_~.-!！。…\x60")
    if _NOT_READY.fullmatch(lead):
        return "empty_or_placeholder"
    body = "\n".join(
        line
        for line in text.splitlines()
        if not _NOT_READY.fullmatch(line.strip(" \t#>*_~.-!！。…\x60"))
    )
    if _placeholder(body):
        return "empty_or_placeholder"
    if re.search(r'(?i)class=["\x27]product-sku["\x27]', text):
        return "product_page"
    return None


def _title(path, data):
    asset = {"path": path, "collection": COLLECTION}
    title = document(asset, parse(asset, data))
    if title.source == "filename":
        return " ".join(title.label.replace("_", " ").split())
    return title.label


def prepare(output: Path, docs: Path, target: str, parents=()):
    parents = sorted(set(parents))
    for rev in [target, *parents]:
        check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", rev), 400, "Use complete Git revisions")
        check(
            _git(docs, "rev-parse", "--verify", rev + "^{commit}").strip() == rev.encode(),
            400,
            "Invalid commit",
        )
    for parent in parents:
        try:
            _git(docs, "merge-base", "--is-ancestor", parent, target)
        except subprocess.CalledProcessError:
            check(False, 409, "Previous release is not an ancestor")
    blocked = set()
    products = {lang: _Products() for lang in CATALOGS}
    catalogs = {}
    for locale, catalog in CATALOGS.items():
        data = read_git(docs, target, catalog, LIMIT)
        catalogs[locale] = hashlib.sha256(data).hexdigest()
        for row in json.loads(data)["Products"]:
            blocked.add(row["link"].lstrip("/").removesuffix(".md") + ".md")
            products[locale].add(row)
    skipped = Counter()
    rows = []
    for record in _routes(docs, target):
        path = record[0]
        reason = (
            None if path in DIRECTORIES else ("catalog_product" if path in blocked else _excluded(path))
        )
        if reason:
            skipped[reason] += 1
        else:
            rows.append(record)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    pages = []
    for path, raw in _blobs(docs, sorted(rows)):
        directory = DIRECTORIES.get(path)
        if not directory and (why := _reason(raw.decode("utf-8-sig"))):
            skipped[why] += 1
            continue
        text = screen(checked_public_text(raw.decode("utf-8")))
        data = text.encode("utf-8")
        if directory:
            lang, family, role, title = directory
            names, aliases = [], directory_aliases(path, data)
        else:
            lang = path.partition("/")[0]
            family, role, title = _family(path), _role(path), _title(path, data)
            names, aliases = products[lang].labels(path, title, text)
        page = Page(
            path=path,
            sha256=hashlib.sha256(data).hexdigest(),
            original_sha256=hashlib.sha256(raw).hexdigest() if raw != data else None,
            title=title,
            role=role,
            locale=lang,
            family=family,
            related_products=names,
            aliases=aliases,
            source_url=directory.url if directory else _url(path),
        )
        dest = output / "pages" / path
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dest.open("xb") as f:
            f.write(data)
        pages.append(page)
    bundle = Bundle(
        format="center-v1",
        target=target,
        parents=parents,
        catalog_sha256=catalogs,
        skipped=dict(skipped),
        pages=pages,
    )
    encoded = canonical(bundle.model_dump()) + "\n"
    (output / ".pending").write_text(encoded, encoding="utf-8")
    (output / ".pending").rename(output / "center.json")
    return {
        "target": target,
        "selected": len(pages),
        "skipped": bundle.skipped,
        "bundle_sha256": digest(encoded),
        "screened": sum(bool(p.original_sha256) for p in pages),
        "locales": dict(Counter(p.locale for p in pages)),
        "roles": dict(Counter(p.role for p in pages)),
        "markdown": sum(p.path.endswith(".md") for p in pages),
        "directories": sum(p.path in DIRECTORIES for p in pages),
    }


def load_bundle(folder: Path) -> Bundle:
    return Bundle.model_validate_json(read_local(folder, "center.json", LIMIT))


def read_page(folder: Path, page: Page) -> bytes:
    data = read_local(folder, "pages/" + page.path, MAX_TEXT)
    check(not data.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS")
    check(hashlib.sha256(data).hexdigest() == page.sha256, 409, "Document digest mismatch")
    validate_file(page.path, data, MAX_TEXT)
    text = checked_public_text(data.decode("utf-8-sig"))
    check(screen(text) == text, 400, "Unscreened document")
    check(not page.original_sha256 or MARKER in text, 400, "Screened document missing marker")
    if page.path in DIRECTORIES:
        check(page.aliases == directory_aliases(page.path, data), 409, "Directory metadata mismatch")
    else:
        check(not _reason(text), 400, "Excluded document")
        check(_title(page.path, data) == page.title, 409, "Title mismatch")
    return data
