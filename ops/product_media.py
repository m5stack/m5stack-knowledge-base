"""Collect attachment references from verified product pages without guessing applicability.

Prepare an offline inventory. Fetch requires the reviewed digest and re-derives
the whole inventory from the original product bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from kb.drawing_names import author_icon
from kb.importer import read_local
from ops.product_sync import LIMIT, Bundle, _bytes, _public_path

FORMAT = "product-media-v1"
# Reviewed public object namespaces. Never allow a wildcard domain or OSS bucket.
HOSTS = {
    "m5stack-doc.oss-cn-shenzhen.aliyuncs.com": r"/[0-9]+/[^/]+",
    "m5stack.oss-cn-shenzhen.aliyuncs.com": r"/(?:resource/docs|image/m5-docs_(?:schematic|table))/.+",
    "static-cdn.m5stack.com": r"/resource/docs/.+",
    "m5daily.oss-cn-shenzhen.aliyuncs.com": r"/cover-images/[0-9a-f]{32}\.png",
}
EXTERNAL = {
    "https://docs.arduino.cc/resources/datasheets/ABX00162-ABX00173-datasheet.pdf",
    "https://docs.arduino.cc/resources/datasheets/TPX00227-datasheet.pdf",
    "https://docs.arduino.cc/resources/pinouts/TPX00227-full-pinout.pdf",
    "https://www.ti.com/lit/ds/symlink/ina199.pdf",
    (
        "https://pip-assets.raspberrypi.com/categories/1286-raspberry-pi-compute-module-zero/"
        "documents/RP-009251-DS-3-cm0-datasheet.pdf"
    ),
}
GITHUB = re.compile(
    r"/m5stack/(?P<repo>M5-Schematic|M5Unit-(?:EXTIO2|WeightI2C|Miniscale|PbHub|ACMeasure)"
    r"|M5Module-4EncoderMotor-Internal-FW)/blob/(?P<branch>main|master)/"
    r"(?P<file>[A-Za-z0-9._/-]+\.pdf)"
)
RAW_GITHUB = (
    "https://raw.githubusercontent.com/m5stack/M5Unit-PbHub/main/docs/V2/PbHub_V2_I2C_Protocol.pdf"
)
_EXT = re.compile(r"\.(pdf|png|jpe?g|webp|gif|avif|svg|bmp|tiff?)$", re.IGNORECASE)
_BAD = re.compile(r"[\x00-\x1f\x7f\\<>\"`?#]|[\u202a-\u202e\u2066-\u2069]")
_TAG = re.compile(r"<[A-Za-z][\w:-]*(?:\s+[^<>]{0,8192}?)?/?>")
_ATTR = re.compile(
    r"""(?:\s|^)(?P<name>alt|title|src|href|poster|url|image|cover|srcset)\s*=\s*"""
    r"""(?:"(?P<dq>[^"]+)"|'(?P<sq>[^']+)'|(?P<raw>[^\s>]+))""",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*$")
_DEFINITION = re.compile(r"(?m)^ {0,3}\[([^\]\n]+)\]:[ \t]*(?:<([^>\n]+)>|(\S+))")
_REFERENCE = re.compile(r"!?\[([^\]\n]*)\]\[([^\]\n]*)\]")
_MD = re.compile(r"!?\[([^\]\n]{0,512})\]\([ \t]*(?:\n[ \t]*)?")
_URL = re.compile(r"""(?i)(?<![\w:/])https?://[^\s"'<>|]+""")
_REDACT = re.compile(
    r"(?i)https?://|[?&][^ ]+=|authorization\s*:|(?:token|password|secret|access.key)\s*[:=]|sk-[\w-]{16,}"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def dump(root, name, value):
    data = encoded(value)
    for target, payload in ((name, data), (name + ".sha256", f"{sha(data)}  {name}\n".encode())):
        tmp = root / (target + ".tmp")
        with tmp.open("xb") as output:
            output.write(payload)
        os.replace(tmp, root / target)
    return sha(data)


def _clean(s):
    s = " ".join(html.unescape(re.sub(r"<[^>]{0,512}>", "", s)).split())
    return "" if _REDACT.search(s) or _BAD.search(s) else s[:256]


def _git_path(page, href):
    path = ["static"] if href.startswith("/") else page.split("/")[:-1]
    for part in href.lstrip("/").split("/"):
        if part == ".":
            continue
        if part == "..":
            if len(path) <= 1:
                return None
            path.pop()
        elif part and not part.startswith(".") and ":" not in part:
            path.append(part)
        else:
            return None
    return "/".join(path) if len(path) >= 3 and path[:2] == ["static", "zh_CN"] else None


def github_target(url):
    if url == RAW_GITHUB:
        return GITHUB.fullmatch(urlsplit(url).path.replace("/main/", "/blob/main/"))
    if url.startswith("https://github.com/"):
        return GITHUB.fullmatch(urlsplit(url).path)
    return None


def address(raw, page):
    """Only emit locators the fixed transport is allowed to open."""
    raw = html.unescape(raw.strip())
    try:
        parts = urlsplit(raw)
        path = unquote(parts.path, errors="strict")
    except (ValueError, UnicodeError):
        return None
    match = _EXT.search(path)
    if not match:
        return None
    ext = match[1].casefold()
    kind = "pdf" if ext == "pdf" else "image"
    base = {"kind": kind, "url": "", "filename": "", "status": "blocked", "reason": "invalid_source"}
    if (
        len(raw) > 2048
        or _BAD.search(raw)
        or _BAD.search(path)
        or _REDACT.search(path)
        or re.search(r"%(?:2f|5c|25)|%(?![a-f0-9]{2})", parts.path, re.IGNORECASE)
        or "%" in path
        or "//" in path
        or raw.startswith("//")
    ):
        return base
    name = path.rsplit("/", 1)[-1]
    if len(name) > 256 or name.startswith(".") or name != name.strip() or ":" in name:
        return base
    if ext not in {"pdf", "jpg", "jpeg", "png", "gif", "webp", "bmp"}:
        return dict(base, reason="unsupported_format")
    if not parts.scheme and not parts.netloc:
        target = _git_path(page, path)
        if target:
            return {
                "kind": kind,
                "url": "/" + quote(target[7:], safe="/-_.~"),
                "filename": name,
                "status": "pending",
            }
        return base
    if (
        parts.scheme != "https"
        or parts.netloc != parts.hostname
        or any(x in {"", ".", ".."} or x.startswith(".") for x in path[1:].split("/"))
    ):
        return dict(base, reason="https_only" if parts.scheme == "http" else "invalid_source")
    netloc = parts.netloc
    if not (
        (netloc in HOSTS and re.fullmatch(HOSTS[netloc], path)) or raw in EXTERNAL or github_target(raw)
    ):
        return dict(base, reason="unapproved_source")
    url = "https://" + netloc + quote(path, safe="/-_.~()")
    return {"kind": kind, "url": url, "filename": name, "status": "pending"}


def _masked(text):
    """Remove hidden comments, code and script bodies while preserving offsets."""

    def mask(m):
        return re.sub(r"[^\r\n]", " ", m[0])

    # Consume complete Markdown code spans before their literal tags can start
    # an HTML body extending to EOF. Keep comments opaque. The line pass below
    # masks the spans after checking fences, preserving the original offsets.
    text = re.sub(
        r"<!--.*?(?:-->|\Z)|<(script|style|pre|code)\b[^>]*>.*?(?:</\1\s*>|\Z)"
        r"|(?<![\\`])(?P<ticks>`+)(?!`)(?![^`\r\n]*<!--)[^`\r\n]+(?P=ticks)(?!`)",
        lambda m: m[0] if m["ticks"] else mask(m),
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    fence = ""
    out = []
    for line in text.splitlines(keepends=True):
        found = _FENCE.match(line)
        if fence or found:
            if not fence:
                fence = found[1]
            elif found and found[1].startswith(fence) and not line[found.end() :].strip():
                fence = ""
            line = re.sub(r"[^\r\n]", " ", line)
        else:
            line = re.sub(r"(`+)[^`\n]+?\1", mask, line)
        out.append(line)
    return "".join(out)


def _dest(text, start):
    """Read Markdown's balanced parentheses or angle-bracket destination."""
    if start >= len(text):
        return None
    if text[start] == "<":
        end = text.find(">", start + 1, start + 2050)
        if end > start and text[end + 1 : end + 2] == ")":
            return start + 1, text[start + 1 : end]
        return None
    depth = 0
    for i in range(start, min(start + 2049, len(text))):
        c = text[i]
        if c == "\n":
            break
        if c in "()" and (i == start or text[i - 1] != "\\"):
            if c == "(":
                depth += 1
            elif depth:
                depth -= 1
            else:
                url = re.sub(r"""\s+(?:"[^"]*"|'[^']*')\s*$""", "", text[start:i])
                return start, re.sub(r"\\([()])", r"\1", url.strip())
    return None


def _links(text):
    # Distinct source offsets matter even for identical addresses.
    links = {}
    for tag in _TAG.finditer(text):
        attrs = list(_ATTR.finditer(tag[0]))
        title = ""
        for a in attrs:
            if a["name"].casefold() in {"alt", "title"}:
                title = next(x for x in a.groups()[1:] if x)
                break
        for a in attrs:
            key = a["name"].casefold()
            if key in {"alt", "title"}:
                continue
            group = next(g for g in ("dq", "sq", "raw") if a[g])
            offset = tag.start() + a.start(group)
            if key == "srcset":
                for src in re.finditer(r"(?:^|,)\s*([^\s,]+)", a[group]):
                    links[offset + src.start(1)] = (src[1], title)
            else:
                links[offset] = (a[group], title)
    for m in _MD.finditer(text):
        if link := _dest(text, m.end()):
            start, raw = link
            links[start] = (raw, m[1])
    refs = {}
    for m in _DEFINITION.finditer(text):
        idx = 2 if m[2] else 3
        refs.setdefault(m[1].casefold(), (m[idx], m.start(idx)))
    definition_offsets = {x[1] for x in refs.values()}
    for m in _REFERENCE.finditer(text):
        if target := refs.get((m[2] or m[1]).casefold()):
            links[m.start()] = (target[0], m[1])
    for m in _URL.finditer(text):
        if m.start() in links or m.start() in definition_offsets:
            continue
        raw = m[0].rstrip("。,，;；.!！】")
        while raw.endswith(")") and raw.count(")") > raw.count("("):
            raw = raw[:-1]
        links[m.start()] = (raw, "")
    return sorted(links.items())


_SCHEMATIC = "原理图|电路图|schematic|回路図"
_DATASHEET = "数据手册|规格书|datasheet"
_SHEET_LINK = _DATASHEET + r"|data[ _-]+sheet"


def _role(kind, section, label, gallery, viewer, filename=""):
    if kind == "image" and author_icon(filename):
        return "illustration"
    if gallery and kind == "image":
        return "gallery"
    # Adjacent native headings retain their own meaning. A genuinely mixed
    # heading cannot by itself identify *any* PDF as a board schematic.
    if kind == "pdf" and mixed_heading(section):
        link = label + " " + filename
        drawing = re.search(_SCHEMATIC + r"|(?<![a-z0-9])sch(?![a-z0-9])", link, re.IGNORECASE)
        sheet = re.search(_SHEET_LINK, link, re.IGNORECASE)
        if bool(drawing) == bool(sheet):
            return "other"
        return "schematic" if drawing else "datasheet"
    for pattern, role in [
        ("尺寸图|机械尺寸|外形尺寸|model[ _-]?size|dimension", "dimension"),
        ("管脚|引脚|pin[ _-]?(?:out|map)", "pinout"),
        (_SCHEMATIC, "schematic"),
        (_DATASHEET, "datasheet"),
        ("协议|手册|manual|说明书", "manual"),
        ("教程|快速上手|使用示例", "tutorial"),
        ("示意图|接线图|框图|连接图|拓扑图|diagram", "diagram"),
    ]:
        if re.search(pattern, section + " " + label, re.IGNORECASE):
            return role
    if viewer:
        return "diagram"
    return "illustration" if kind == "image" else "other"


def mixed_heading(section):
    return bool(
        re.search(_SCHEMATIC, section, re.IGNORECASE) and re.search(_SHEET_LINK, section, re.IGNORECASE)
    )


def drawing_links(section, body, role):
    """Restrict mixed sections to links classified using the same attachment rules."""
    kind = "pdf" if role == "pdf" else "image"
    for _, (raw, label) in _links(_masked(body)):
        candidate = address(raw, "static/zh_CN/index.md")
        if not candidate or candidate["kind"] != kind or candidate["status"] != "pending":
            continue
        if _role(kind, section, _clean(label), False, False, candidate["filename"]) == "schematic":
            yield raw


def extract(page, revision, text):
    text = _masked(text)
    offsets = [0]
    offsets.extend(m.end() for m in re.finditer("\n", text))
    headings, contexts = {}, []
    gallery = viewer = False
    for line in text.split("\n"):
        if m := _HEADING.match(line):
            n = len(m[1])
            headings = {k: v for k, v in headings.items() if k < n}
            headings[n] = _clean(m[2])
        gallery = gallery or "<PictureViewer" in line
        viewer = viewer or "<SchViewer" in line
        contexts.append(
            (
                " / ".join(v for k, v in headings.items() if k > 1) or headings.get(1, ""),
                gallery,
                viewer,
            )
        )
        gallery = gallery and "</PictureViewer>" not in line
        viewer = viewer and "</SchViewer>" not in line
    for start, (raw, label) in _links(text):
        candidate = address(raw, page.path)
        if not candidate:
            continue
        index = bisect_right(offsets, start) - 1
        scope, gallery, viewer = contexts[index]
        title = (_clean(label) or candidate["filename"]) if candidate["status"] == "pending" else ""
        yield {
            "source_rev": revision,
            "page_sha256": page.sha256,
            "path": page.path,
            "line": index + 1,
            "column": start - offsets[index] + 1,
            "product": page.product,
            "sku": page.sku,
            "series": page.series,
            "label": title,
            "section": scope[:256],
            "role": _role(candidate["kind"], scope, title, gallery, viewer, candidate["filename"]),
            "sha256": None,
            "size_bytes": None,
            "mime": None,
            **candidate,
        }


def product_pages(bundle: Path):
    raw = read_local(bundle, "products.json", LIMIT)
    spec = Bundle.model_validate_json(raw)
    paths = set()
    pages = []
    for p in spec.pages:
        if (
            p.path in paths
            or not p.path.startswith("static/zh_CN/")
            or _public_path(p.path[6:]) != p.path
        ):
            raise ValueError("Invalid or duplicate page path")
        paths.add(p.path)
        text = _bytes(bundle, p, LIMIT).decode("utf-8-sig")
        pages.append((p, text))
    return spec.target, sha(raw), pages


def inventory(bundle: Path, products: Path | None = None):
    if products:
        from ops.product_media_protocol import protocol_pages

        revision, digest, pages = protocol_pages(bundle, products)
    else:
        revision, digest, pages = product_pages(bundle)
    items = [row for p, text in pages for row in extract(p, revision, text)]
    return {"format": FORMAT, "source_rev": revision, "products_sha256": digest, "entries": items}


def _stats(rows):
    urls = {r["url"] for r in rows if r["url"]}
    bodies = {r["sha256"]: r["size_bytes"] for r in rows if r["sha256"]}
    return {
        "references": len(rows),
        "unique_urls": len(urls),
        "unique_objects": len(bodies),
        "object_bytes": sum(bodies.values()),
        "max_bytes": max(bodies.values(), default=0),
        "max_pages": max((r.get("pages") or 0 for r in rows), default=0),
        "bytes": sum(r["size_bytes"] or 0 for r in rows),
        "status": Counter(r["status"] for r in rows),
    }


def _split(rows, key):
    groups = {}
    for r in rows:
        groups.setdefault(key(r), []).append(r)
    return {k: _stats(group) for k, group in groups.items()}


def describe(data):
    rows = data["entries"]
    pdfs = [r for r in rows if r["kind"] == "pdf" and r["status"] == "ok"]
    formats = {"jpg": "jpeg"}
    mismatches = []
    for r in rows:
        ext = r["filename"].rsplit(".", 1)[-1].lower()
        if r["mime"] and formats.get(ext, ext) != r["mime"].rsplit("/", 1)[-1]:
            mismatches.append(r)
    return {
        **_stats(rows),
        "total": len(rows),
        "pages": len({r["path"] for r in rows}),
        "domains": _split(
            rows, lambda r: (urlsplit(r["url"]).hostname or "git") if r["url"] else "blocked"
        ),
        "by_mime": _split(rows, lambda r: r["mime"] or "unknown"),
        "by_role": _split(rows, lambda r: r["role"]),
        "by_kind": _split(rows, lambda r: r["kind"]),
        "by_status": _split(rows, lambda r: r["status"]),
        "pdf": {
            flag: _split(
                pdfs, lambda r, f=flag: str(r.get(f)).lower() if r.get(f) is not None else "unknown"
            )
            for flag in ("copyable", "printable", "encrypted")
        },
        "extension_mismatch": _stats(mismatches),
        "referenced_bytes": sum(r["size_bytes"] or 0 for r in rows),
        "kinds": Counter(r["kind"] for r in rows),
        "roles": Counter(r["role"] for r in rows),
        "reasons": Counter(r["reason"] for r in rows if r.get("reason")),
    }


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("prepare", "fetch", "verify"))
    p.add_argument("bundle", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--expect")
    p.add_argument("--manifest-sha256")
    p.add_argument("--docs", type=Path)
    p.add_argument(
        "--products", type=Path, help="verify a protocol supplement against its product bundle"
    )
    p.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    p.add_argument("--gib", type=int, choices=range(1, 65), default=14)
    p.add_argument(
        "--review-oversize",
        action="store_true",
        help="quarantine recognized binaries up to 256 MiB, never publish them",
    )
    args = p.parse_args()
    if args.action == "prepare":
        data = inventory(args.bundle, args.products)
        args.out.mkdir(mode=0o700, exist_ok=False)
        tag = dump(args.out, "inventory.json", data)
        print(json.dumps({"inventory_sha256": tag, **describe(data)}, ensure_ascii=False))
        return
    from ops.product_media_io import run

    run(args)


if __name__ == "__main__":
    main()
