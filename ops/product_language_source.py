"""Prepare public product translations from one immutable documentation revision.

The public Chinese catalog owns identity. A translation is an independent text
source, never a compatibility assertion or evidence for an absent attachment.
Transfer the returned manifest pin independently of the prepared directory.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import subprocess
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, PrivateAttr, model_validator

from kb.access import Model, Short, relative
from kb.catalog import _spelling
from kb.db import canonical, check, digest
from kb.importer import read_git, read_local
from kb.originals import validate_file
from kb.parsers import _plain
from ops import center_safety as safety
from ops import center_source as center
from ops.center_source import CATALOGS
from ops.expand_products import _public_path
from ops.prepare_pilot import LIMIT
from ops.product_media import _links, _masked
from ops.product_sync import Checksum, Revision
from ops.signed_links import has_temporary_signed_link

COLLECTION = SOURCE = "product-languages"
MANIFEST = "product-languages.json"
PAGE_LIMIT = 1024**2
LANGUAGES = ("en", "ja")
Notice = Literal[
    "mixed_language",
    "catalog_sku_only",
    "sku_shorthand",
    "grouped_sku",
    "shared_sku",
    "localized_name",
    "nonstandard_sku_tag",
    "partial_placeholder",
    "redacted",
]
_SKU = re.compile(
    r"""(?i)<(span|el-tag)\s+class=["']product-sku["']>\s*SKU\s*[:：]\s*([^<\r\n]+)</\1>"""
)
_PARTIAL = re.compile(
    r"(?i)\bcoming[\s_-]*soon\b|敬请期待|即将推出|待更新|準備中|工事中|近日公開|作成中|"
    r"しばらくお待ちください|under construction"
)
_FIRMWARE = re.compile(r"https://burner\.m5stack\.com/share/firmware/[A-Za-z0-9]{6}")
_HOST = re.compile(r"""(?i)(?:https?:|(?<![:/]))//[^/'"\s#?<>()]+""")
# Only matched assignments are redacted. Reject other sensitive fields, including
# encoded or commented-out examples, instead of quietly storing a second copy.
_SECRET = re.compile(
    r"""(?ix)(?:https?:)?//[^/\s<>"']+@|-----BEGIN\s+[A-Z\ ]*PRIVATE\s+KEY-----"""
    r"""|(?:api[_-]?key|access[_-]?key|token|secret|authorization|pass(?:word|wd|phrase)?|pwd|"""
    r"""username|user[_-]?name|credential|account|client[_-]?secret|session[_-]?id|cookie|"""
    r"""密码|密钥|パスワード)["'`*]{0,3}\s*[:：=]"""
    r"""|[?&#;](?:x-(?:amz|oss|goog)-)?(?:signature|sig|credential|session|key|auth|jwt|sid)="""
    r"""|javascript:|file://|data:(?:text/|application/)|<(?:script|object|embed|form)\b"""
    r"""|<[A-Za-z][^<>\r\n]{0,1024}\son[a-z]+\s*="""
)
_SHARE = re.compile(r"(?i)/(?:share|shares|invite|webhook|subscribe|subscription|token|auth)/")
_SSID = re.compile(r"""(?i)\bssid\s*[:：=]\s*([^\s,，;；]+)""")
_CLEAN_ASSIGNMENT = re.compile(
    r"""(?i)(?:password|passwd|pwd)["'`*]{0,3}\s*[:：=]\s*["'`*]?\[REDACTED\](?![A-Za-z0-9_])"""
)
_SKIP = {
    "not_public",
    "outside_catalog",
    "owner_withheld",
    "unpublished",
    "empty_or_placeholder",
    "unsafe",
}


def _route(locale: str, path: str) -> str:
    """Reuse the Chinese product allowlist without changing any other path component."""
    prefix = locale + "/"
    if (
        not path.startswith(prefix)
        or relative(path) != path
        or center._excluded(path) != "product_tree"
        or _public_path("/zh_CN/" + path[len(prefix) :]) != "static/zh_CN/" + path[len(prefix) :]
    ):
        raise ValueError("Expected a public product route")
    return path[len(prefix) :]


def _codes(sku):
    parts = [s.strip() for s in re.sub(r"(?i)^sku\s*[:：]\s*", "", sku).split("/")]
    if len(set(parts)) != len(parts) or not all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,79}", s) for s in parts
    ):
        raise ValueError("Invalid SKU declaration")
    return parts


class Page(Model):
    path: Short
    locale: Literal["en", "ja"]
    role: Literal["product_reference"] = "product_reference"
    family: Literal["product"] = "product"
    product: Short
    sku: Short
    series: Short
    title: Short
    aliases: list[Short] = Field(max_length=1)
    related_products: list[Short] = Field(default_factory=list, max_length=0)
    notices: list[Notice]
    sha256: Checksum
    original_sha256: Checksum | None = None
    source_url: Short
    # Preparation-only provenance, not new product names or alternate SKUs.
    localized_name: Short
    zh_sha256: Checksum
    zh_sku: Short
    shared_sku: bool
    firmware_links: list[Checksum]
    _approved: str | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def validate_page(self):
        _route(self.locale, self.path)
        if (
            self.source_url != center._url(self.path)
            or self.sha256 == self.original_sha256
            or self.notices != sorted(set(self.notices))
            or self.firmware_links != sorted(set(self.firmware_links))
            or not _matches_sku(self.zh_sku, self.sku, allow_group=True)
        ):
            raise ValueError("Invalid product translation metadata")
        return self


class Bundle(Model):
    format: Literal["product-languages-v1"]
    target: Revision
    parents: list[Revision]
    catalog_sha256: dict[str, Checksum]
    pages: list[Page] = Field(min_length=1)
    skipped: dict[str, int]

    @model_validator(mode="after")
    def validate_snapshot(self):
        paths = [p.path for p in self.pages]
        if (
            set(self.catalog_sha256) != set(CATALOGS)
            or self.parents != sorted(set(self.parents))
            or any(len(p) != len(self.target) for p in self.parents)
            or paths != sorted(set(paths))
            or len({p.casefold() for p in paths}) != len(paths)
            or not self.skipped.keys() <= _SKIP
            or any(n < 1 for n in self.skipped.values())
        ):
            raise ValueError("Invalid product language snapshot")
        owners = {}
        names = defaultdict(set)
        paths_set = set(paths)
        for p in self.pages:
            suffix = p.path.split("/", 1)[1]
            owner = (p.product, p.sku, p.series, p.zh_sha256, p.zh_sku, p.shared_sku, p.firmware_links)
            if owners.setdefault(suffix, owner) != owner or (
                p.firmware_links and not all(lang + "/" + suffix in paths_set for lang in LANGUAGES)
            ):
                raise ValueError("Inconsistent product owner or firmware evidence")
            names[_spelling(p.product)].add(suffix)
        codes = Counter(code for _, sku, *_ in owners.values() for code in _codes(sku))
        for p in self.pages:
            suffix = p.path.split("/", 1)[1]
            if any(
                _spelling(label) in names and suffix not in names[_spelling(label)]
                for label in (p.title, p.localized_name)
            ):
                raise ValueError("Translated label belongs to a different product")
            if not p.shared_sku and any(codes[code] > 1 for code in _codes(p.sku)):
                raise ValueError("Ambiguous product code requires a notice")
        return self


def _views(text):
    yield text
    for _ in range(2):
        decoded = unquote(html.unescape(text))
        if decoded == text:
            break
        yield decoded
        text = decoded


def _private_host(view):
    for match in _HOST.finditer(view):
        try:
            host = (urlsplit(match[0]).hostname or "").rstrip(".")
        except ValueError:
            return True
        if (
            host.lower().endswith((".lan", ".localhost", ".local", ".internal"))
            or host.lower() == "localhost"
            or (match[0].lower().startswith("http") and "." not in host and ":" not in host)
        ):
            return True
        if ":" in host or re.fullmatch(r"[\d.]+", host):
            try:
                if not ipaddress.ip_address(host).is_global:
                    return True
            except ValueError:
                return True
    return False


def _safe(text):
    return all(
        not (
            _SECRET.search(_CLEAN_ASSIGNMENT.sub("", view))
            or _SHARE.search(view)
            or any(not re.search(r"(?i)x{2,}|[*]{2,}|<[^>]+>", m[1]) for m in _SSID.finditer(view))
            or safety._ACCOUNT.search(view)
            or safety._EXTRA_SECRET.search(view)
            or _private_host(view)
            or safety.screen(view) != view
            or has_temporary_signed_link(view)
        )
        for view in _views(text)
    )


def _visible(data):
    return _masked(data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n"))


def _firmware(visible):
    if "/share/" not in visible:
        return set()
    return {digest(url) for _, (url, _) in _links(visible) if _FIRMWARE.fullmatch(url)}


def _protect(text, allowed):
    """Keep original line breaks. Never include unsafe inputs in errors or receipts."""
    if any(has_temporary_signed_link(v) for v in _views(text)):
        return None
    to_hide = set()
    for m in safety._ASSIGN.finditer(_CLEAN_ASSIGNMENT.sub("", text)):
        if m["field"].casefold() in {"pwd", "passwd", "password"} and m["sep"].strip():
            value = m["value"].strip("\"'`“”")
            if value != safety.MARKER:
                if not re.fullmatch(r"[A-Za-z0-9_@!$+./-]{4,128}", value):
                    return None
                to_hide.add(value)
    checked = []
    if _SHARE.search(text):
        for offset, (url, _) in _links(_masked(text)):
            if _SHARE.search(url) and digest(url) not in allowed:
                to_hide.add(url)
            if _FIRMWARE.fullmatch(url) and digest(url) in allowed and text.startswith(url, offset):
                checked.append((offset, url))
    # Ignore only the exact, visible occurrence. A hidden copy with parameters
    # cannot borrow approval from an otherwise identical Markdown destination.
    check_text = text
    for offset, url in reversed(checked):
        check_text = check_text[:offset] + check_text[offset + len(url) :]
    for value in sorted(to_hide, key=lambda v: (-len(v), v)):
        text = text.replace(value, safety.MARKER)
        check_text = check_text.replace(value, safety.MARKER)
        if any(value in view for view in _views(text)):
            return None
    return text if _safe(check_text) else None


def _unpublishable(raw):
    text = raw.decode("utf-8-sig")
    if any(center._UNPUBLISHED.search(v.replace("<!--", "").replace("-->", "")) for v in _views(text)):
        return "unpublished"
    if center._reason(_SKU.sub("", text)) == "empty_or_placeholder":
        return "empty_or_placeholder"
    if safety.MARKER in text or "\0" in text:
        return "unsafe"
    return None


def _matches_sku(code, declared, *, allow_group):
    actual, reference = _codes(code), _codes(declared)
    return actual == reference or (allow_group and len(reference) == 1 and actual[:1] == reference)


def _identity(visible, declared, *, chinese=False):
    matches = list(_SKU.finditer(visible))
    if not matches and not chinese and not re.search(r"(?i)product-sku|\bsku\s*[:：]", visible):
        return None, None
    check(
        len(matches) == 1
        and len(re.findall(r"""(?i)["']product-sku["'][^>]*>\s*SKU\s*[:：]""", visible)) == 1,
        409,
        "Expected a single visible SKU declaration",
    )
    match = matches[0]
    code = match[2].strip()
    # Some catalogs abbreviate a list to its first code. Only the matching
    # visible list on the Chinese and translated page establishes the grouping.
    check(
        _matches_sku(code, declared, allow_group=chinese),
        409,
        "Catalog and printed SKU declarations disagree",
    )
    return match[1].casefold(), code


def _language_warning(locale, visible):
    for line in visible.split("\n"):
        if line.lstrip().startswith(("#", "|", "<", "![")) or "://" in line:
            continue
        prose = _plain(line)
        if len(prose) > 28:
            return (
                not re.search(r"[ぁ-ゖァ-ヺ]", prose)
                if locale == "ja"
                else not re.search(r"[A-Za-z]{2,}", prose)
            )
    return False


def _page(
    path,
    data,
    *,
    product,
    sku,
    series,
    zh_sha256,
    zh_sku,
    shared_sku,
    localized_name,
    firmware_links,
    original_sha256,
):
    locale = path.split("/", 1)[0]
    visible = _visible(data)
    tag, code = _identity(visible, zh_sku)
    heads = re.findall(r"(?m)^ {0,3}#[ \t]+([^\r\n]+)$", visible)
    check(len(heads) == 1, 409, "Expected one product heading")
    title = _plain(heads[0]).strip(" #")
    if code is None:
        # A catalog-only page may not borrow an unrelated title or a part
        # number inferred from an image URL.
        first = localized_name.split()[0].casefold()
        check(
            not shared_sku
            and len(_codes(zh_sku)) == 1
            and not re.search(r"(?i)product-sku|\bsku\s*[:：]", data.decode("utf-8-sig"))
            and title
            and (
                title.casefold() == localized_name.casefold()
                or (
                    first == title.split()[0].casefold()
                    and re.search("[a-z]", first)
                    and re.search("[0-9]", first)
                    and len(first) >= 3
                )
            ),
            409,
            "Missing product identity",
        )
    check(
        all(
            field and _safe(field) and safety.MARKER not in field
            for field in (product, sku, zh_sku, localized_name, title, series, path)
        ),
        409,
        "Unsafe product metadata",
    )
    flags = {
        "catalog_sku_only": not code,
        "nonstandard_sku_tag": tag is not None and tag != "span",
        "sku_shorthand": _codes(zh_sku) != _codes(sku),
        "grouped_sku": len(_codes(zh_sku)) > 1,
        "shared_sku": shared_sku,
        "localized_name": product != localized_name,
        "mixed_language": _language_warning(locale, visible),
        "partial_placeholder": bool(_PARTIAL.search(visible)),
        "redacted": original_sha256 is not None,
    }
    check(
        set(firmware_links) == _firmware(visible),
        409,
        "Firmware link evidence mismatch",
    )
    return Page(
        path=path,
        locale=locale,
        source_url=center._url(path),
        title=title,
        aliases=[localized_name] if localized_name not in (title, product) else [],
        sha256=hashlib.sha256(data).hexdigest(),
        original_sha256=original_sha256,
        notices=sorted(k for k, v in flags.items() if v),
        product=product,
        sku=sku,
        series=series,
        zh_sha256=zh_sha256,
        zh_sku=zh_sku,
        localized_name=localized_name,
        shared_sku=shared_sku,
        firmware_links=firmware_links,
    )


def _unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), 409, "Duplicate catalog key")
    return result


def _catalog(docs, target, language, skipped):
    data = read_git(docs, target, CATALOGS[language], LIMIT)
    rows = json.loads(data, object_pairs_hook=_unique)["Products"]
    check(isinstance(rows, list), 409, "Missing product list")
    seen = set()
    public = {}
    for row in rows:
        check(isinstance(row, dict), 409, "Malformed product row")
        link = row.get("link")
        published = row.get("public") is True
        if not published:
            skipped["not_public"] += 1
            if not link:
                continue
        check(
            isinstance(link, str) and link.startswith("/" + language + "/"), 409, "Wrong catalog locale"
        )
        path = link[1:].removesuffix(".md") + ".md"
        check(path.casefold() not in seen, 409, "Repeated product path")
        seen.add(path.casefold())
        classification = center._excluded(path)
        if not published:
            continue
        if classification != "product_tree":
            skipped["outside_catalog"] += 1
            continue
        suffix = _route(language, path)
        check(
            all(
                isinstance(row.get(k), str)
                and row[k]
                and row[k].strip() == row[k]
                and len(row[k]) <= 256
                for k in ("name", "sku", "series")
            ),
            409,
            "Invalid catalog identity",
        )
        _codes(row["sku"])
        public[suffix] = row
    return public, hashlib.sha256(data).hexdigest()


def _sources(docs, target, selected):
    # Bound both argv and batch output. Only open public paths identified above.
    for offset in range(0, len(selected), 128):
        names = selected[offset : offset + 128]
        records = {}
        for entry in center._git(docs, "ls-tree", "-z", "-l", target, "--", *names).split(b"\0"):
            if not entry:
                continue
            meta, name = entry.split(b"\t", 1)
            mode, kind, oid, size = meta.split()
            check(mode in {b"100644", b"100755"} and kind == b"blob", 409, "Not a regular Git product")
            check(int(size) <= PAGE_LIMIT, 413, "Product source too large")
            path = name.decode()
            records[path] = (path, oid, int(size))
        check(set(records) == set(names), 409, "Missing product source")
        yield from center._blobs(docs, [records[path] for path in names])


def _translations(paths, catalogs, shared, skipped):
    suffix = next(iter(paths)).split("/", 2)[2]
    raw = {key.split("/")[1]: value for key, value in paths.items()}
    cn = raw.pop("zh_CN")
    if _unpublishable(cn):
        skipped["owner_withheld"] += len(raw)
        return
    owner = catalogs["zh_CN"][suffix]
    visible = _visible(cn)
    _, zh_sku = _identity(visible, owner["sku"], chinese=True)
    allowed = _firmware(visible)
    eligible = {}
    for locale in LANGUAGES:
        if locale not in raw:
            allowed.clear()
            continue
        if reason := _unpublishable(raw[locale]):
            skipped[reason] += 1
            allowed.clear()
            continue
        allowed.intersection_update(_firmware(_visible(raw[locale])))
        eligible[locale] = raw[locale]
    protected = {l: _protect(v.decode(), allowed) for l, v in eligible.items()}
    # If a sibling is held it must not attest firmware links for a released page.
    if allowed and any(text is None for text in protected.values()):
        allowed.clear()
        protected = {l: _protect(v.decode(), allowed) for l, v in eligible.items()}
    for locale, text in protected.items():
        if text is None:
            skipped["unsafe"] += 1
            continue
        data = text.encode()
        original = raw[locale]
        page = _page(
            locale + "/" + suffix,
            data,
            product=owner["name"],
            sku=owner["sku"],
            series=owner["series"],
            localized_name=catalogs[locale][suffix]["name"],
            zh_sha256=hashlib.sha256(cn).hexdigest(),
            zh_sku=zh_sku,
            shared_sku=any(code in shared for code in _codes(owner["sku"])),
            firmware_links=sorted(allowed),
            original_sha256=hashlib.sha256(original).hexdigest() if original != data else None,
        )
        yield page, data


def prepare(output: Path, docs: Path, target: str, parents=()):
    """Write screened pages, then atomically publish their canonical manifest last."""
    parents = sorted(set(parents))
    for rev in (target, *parents):
        check(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", rev), 400, "Use full commit IDs")
        check(
            center._git(docs, "rev-parse", "--verify", rev + "^{commit}").strip() == rev.encode(),
            400,
            "Expected a Git commit",
        )
    for prior in parents:
        try:
            center._git(docs, "merge-base", "--is-ancestor", prior, target)
        except subprocess.CalledProcessError:
            check(False, 409, "Previous release is not an ancestor")
    skipped = Counter()
    catalogs = {}
    hashes = {}
    for locale in CATALOGS:
        catalogs[locale], hashes[locale] = _catalog(docs, target, locale, skipped)
    owners = catalogs["zh_CN"]
    counts = Counter(code for row in owners.values() for code in _codes(row["sku"]))
    shared = {code for code, count in counts.items() if count > 1}
    selected = []
    for suffix in sorted(catalogs["en"].keys() | catalogs["ja"].keys()):
        locales = [l for l in LANGUAGES if suffix in catalogs[l]]
        if suffix not in owners:
            skipped["owner_withheld"] += len(locales)
            continue
        check(
            all(catalogs[l][suffix]["sku"] == owners[suffix]["sku"] for l in locales),
            409,
            "Localized catalog SKU mismatch",
        )
        selected.extend(f"static/{l}/{suffix}" for l in ["zh_CN", *locales])
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    pages = []
    for _, records in groupby(_sources(docs, target, selected), key=lambda v: v[0].split("/", 2)[2]):
        for page, data in _translations(dict(records), catalogs, shared, skipped):
            dest = output / "pages" / page.path
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(data)
            pages.append(page)
    check(bool(pages), 409, "No publishable product translations")
    bundle = Bundle(
        format="product-languages-v1",
        target=target,
        parents=parents,
        catalog_sha256=hashes,
        pages=sorted(pages, key=lambda p: p.path),
        skipped=dict(skipped),
    )
    encoded = canonical(bundle.model_dump()) + "\n"
    with (output / ".pending").open("xb") as f:
        f.write(encoded.encode())
    (output / ".pending").rename(output / MANIFEST)
    return {
        "target": target,
        "selected": len(pages),
        "skipped": bundle.skipped,
        "bundle_sha256": digest(encoded),
        "screened": sum(bool(p.original_sha256) for p in pages),
        "locales": dict(Counter(p.locale for p in pages)),
        "roles": dict(Counter(p.role for p in pages)),
        "notices": dict(Counter(n for page in pages for n in page.notices)),
        "markdown": len(pages),
        "directories": 0,
    }


def load_bundle(folder: Path, *, expected_sha256: str | None = None) -> Bundle:
    """Use the independently held prepare receipt when crossing a trust boundary."""
    data = read_local(folder, MANIFEST, LIMIT)
    if expected_sha256 is not None:
        check(
            hashlib.sha256(data).hexdigest() == expected_sha256, 409, "Wrong product language manifest"
        )
    bundle = Bundle.model_validate_json(data)
    check(
        data == (canonical(bundle.model_dump()) + "\n").encode(),
        409,
        "Noncanonical product language manifest",
    )
    # Keep the pinned page identity across preview, staging, and repeated reads.
    for page in bundle.pages:
        page._approved = digest(canonical(page.model_dump()))
    return bundle


def read_page(folder: Path, page: Page) -> bytes:
    """Reopen by descriptor and rederive the publication fields on every read."""
    check(
        isinstance(page, Page) and page._approved == digest(canonical(page.model_dump())),
        409,
        "Expected the unchanged manifest entry",
    )
    data = read_local(folder, "pages/" + page.path, PAGE_LIMIT)
    check(hashlib.sha256(data).hexdigest() == page.sha256, 409, "Product page digest mismatch")
    check(not data.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS content")
    validate_file(page.path, data, PAGE_LIMIT)
    text = data.decode()
    check(
        (safety.MARKER in text) == (page.original_sha256 is not None)
        and _protect(text, set(page.firmware_links)) == text
        and not _unpublishable(data.replace(safety.MARKER.encode(), b"")),
        409,
        "Unscreened or excluded product page",
    )
    expected = _page(
        page.path,
        data,
        product=page.product,
        sku=page.sku,
        series=page.series,
        zh_sha256=page.zh_sha256,
        zh_sku=page.zh_sku,
        shared_sku=page.shared_sku,
        localized_name=page.localized_name,
        firmware_links=page.firmware_links,
        original_sha256=page.original_sha256,
    )
    check(expected.model_dump() == page.model_dump(), 409, "Product translation metadata mismatch")
    return data
