"""Acquire a private, reviewable snapshot of the embedded development handbook.

This operator command is deliberately separate from publication. Only a fresh
directory can be used. No result should be imported without a review of private
material, archive references, PDF identities and the candidate changes.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import handbook_render as render
from .client.fetch_original import Parser, _anonymous
from .handbook_render import SourceError, clean, key, positive, require
from .lan import _PRIVATE

FORMAT = "m5kb-handbook-1"
_DOCS = "/api/documents"
_TESTS = "/api/testing/catalog"
_CHIPS = "/library/chips/"
_PDF = re.compile(r"/manuals/chips/[\w.-]+\.pdf", re.ASCII)
_IMAGE = re.compile(r"/media/(?:[\w-]+/)*[\w.-]+\.png", re.ASCII)
_DOWNLOAD = re.compile(r"/downloads/(?:[\w-]+/)*[\w.-]+\.(xlsx|zip|rar)", re.ASCII)
_STATIC = re.compile(r"/(?:sources|skills)/(?:[A-Za-z0-9_-]+/)?")
_SHA = re.compile("[a-f0-9]{64}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "duplicate_field")
    return data


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _origin(value):
    parts = urlsplit(value)
    require(
        parts.scheme in ("http", "https")
        and parts.hostname
        and parts.path in ("", "/")
        and not parts.username
        and "@" not in parts.netloc
        and not parts.fragment
        and not parts.query
        and parts.port != 0
        and value == f"{parts.scheme}://{parts.netloc}{parts.path}",
        "invalid_origin",
    )
    address = ipaddress.IPv4Address(parts.hostname)
    require(any(address in net for net in _PRIVATE), "private_origin_required")
    return value.rstrip("/")


class Reader:
    """Bounded requests to fixed reader routes, never to arbitrary link targets."""

    def __init__(self, client):
        self.client = client
        self.count = self.total = 0

    def get(self, path):
        if _PDF.fullmatch(path):
            expected, limit = "application/pdf", 32 * 1024**2
        elif _IMAGE.fullmatch(path):
            expected, limit = "image/png", 8 * 1024**2
        elif path in (_DOCS, _TESTS):
            expected, limit = "application/json", 8 * 1024**2
        else:
            require(
                _STATIC.fullmatch(path)
                or path
                in (
                    "/",
                    _CHIPS,
                    "/testing/product/",
                    "/library/",
                    "/development/",
                    "/firmware/",
                    "/records/",
                    "/tools/",
                    "/cases/",
                ),
                "unsupported_route",
            )
            expected, limit = "text/html", 4 * 1024**2
        require(self.count < 256, "too_many_requests")
        if self.count:
            time.sleep(0.34)
        self.count += 1
        self.client.cookies.clear()
        started = time.monotonic()
        with self.client.stream("GET", path) as response:
            require(response.status_code == 200, "source_unavailable")
            headers = response.headers
            types = headers.get_list("content-type")
            require(
                len(types) == 1 and types[0].partition(";")[0].strip().lower() == expected, "wrong_type"
            )
            require(
                headers.get("content-encoding", "identity").lower() == "identity", "encoded_response"
            )
            size = headers.get("content-length")
            if size is not None:
                require(size.isdecimal() and 0 < int(size) <= limit, "invalid_size")
            data = bytearray()
            for chunk in response.iter_raw(65536):
                self.total += len(chunk)
                require(len(data) + len(chunk) <= limit and self.total <= 256 * 1024**2, "too_large")
                require(time.monotonic() - started <= 90, "too_slow")
                data += chunk
        require(data, "empty_response")
        require(size is None or len(data) == int(size), "incomplete_response")
        return bytes(data)


def _unwrap(value):
    """Read the restricted data-only subset used by the static chip catalog."""
    require(isinstance(value, list) and len(value) == 2, "unsupported_island")
    tag, data = value
    if tag == 0:
        if isinstance(data, dict):
            return {k: _unwrap(v) for k, v in data.items()}
        require(type(data) in (type(None), bool, int, str))
        return data
    require(tag == 1 and isinstance(data, list), "unsupported_island")
    return [_unwrap(v) for v in data]


def _chips(tree):
    candidates = []
    for island in tree.walk("astro-island"):
        props = _json(island.attrs.get("props") or "{}")
        if "chips" in props:
            candidates.append(_unwrap(props["chips"]))
    require(
        len(candidates) == 1 and candidates[0] and isinstance(candidates[0], list),
        "missing_chip_catalog",
    )
    return candidates[0]


def _links(tree):
    return {a.attrs.get("href", "") for a in tree.walk("a")}


def _withheld(item):
    if any(item.get(k) for k in ("deleted_at", "draft", "hidden", "source_only")):
        return True
    state = item.get("status")
    if state in ("draft", "deleted", "archived", "private"):
        return True
    require(state in (None, "published"), "new_publication_state")
    return False


def _put(path, data):
    with path.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)


class Snapshot:
    def __init__(self, folder, reader):
        self.folder = folder
        self.reader = reader
        self.raw = folder / "raw"
        self.blobs = folder / "blobs"
        self.raw.mkdir(mode=0o700)
        self.blobs.mkdir(mode=0o700)
        self.sources = {}
        self.pages = {}
        self.manuals = {}
        self.assets = []
        self.pending = []
        self.counts = Counter()

    def _store(self, folder, data):
        sha = digest(data)
        path = folder / sha
        if not path.exists():
            _put(path, data)
        require(digest(path.read_bytes()) == sha, "write_mismatch")
        return sha

    def read(self, path, *, blob=False):
        """The same URL is always represented by the same bytes within a snapshot."""
        directory = self.blobs if blob else self.raw
        if path in self.sources:
            return (directory / self.sources[path]["sha256"]).read_bytes()
        raw = self.reader.get(path)
        sha = self._store(directory, raw)
        self.sources[path] = {"path": path, "sha256": sha, "bytes": len(raw)}
        return raw

    def html(self, path):
        return render.parse(self.read(path).decode("utf-8"))

    def add(self, page, tree=None):
        require(page.key not in self.pages, "duplicate_page")
        record = page.manifest()
        require(record["sha256"] == self._store(self.blobs, page.render()), "page_changed")
        self.pages[page.key] = record
        self.counts[page.kind] += 1
        if tree is None:
            return
        links = _links(tree)
        images = {img.attrs.get("src", "") for img in tree.walk("img")}
        for path in sorted(links | images):
            if _IMAGE.fullmatch(path) and path in images:
                raw = self.read(path, blob=True)
                require(
                    raw.startswith(b"\x89PNG\r\n\x1a\n") and raw.endswith(b"IEND\xaeB\x60\x82"),
                    "invalid_image",
                )
                kind, status = "image", "ready"
            elif match := _DOWNLOAD.fullmatch(path):
                raw = b""
                kind = "workbook" if match[1] == "xlsx" else "archive"
                status = "reference"
            else:
                if path.startswith(("/downloads/", "/media/", "/manuals/")):
                    raise SourceError("unreviewed_attachment")
                continue
            self.assets.append(
                {
                    "page_key": page.key,
                    "path": path,
                    "filename": Path(path).name,
                    "kind": kind,
                    "status": status,
                    "sha256": digest(raw) if raw else "",
                    "bytes": len(raw),
                }
            )

    def articles(self):
        docs = _json(self.read(_DOCS))
        require(isinstance(docs, list) and docs, "missing_documents")
        for doc in docs:
            if _withheld(doc) or doc.get("isIndex"):
                self.counts["skipped_docs"] += 1
                continue
            self.add(*render.article(doc))

    def tests(self):
        groups = _json(self.read(_TESTS))["groups"]
        require(isinstance(groups, list) and groups, "missing_tests")
        ids = set()
        anchors = set()
        for group in groups:
            if _withheld(group):
                self.counts["skipped_groups"] += 1
                continue
            for feature in group["features"]:
                if _withheld(feature):
                    self.counts["skipped_features"] += 1
                    continue
                rows = []
                for item in feature["tests"]:
                    if _withheld(item):
                        self.counts["skipped_tests"] += 1
                        continue
                    anchor = (group["slug"], item["anchor"])
                    require(item["id"] not in ids and anchor not in anchors, "duplicate_test")
                    ids.add(item["id"])
                    anchors.add(anchor)
                    rows.append(item)
                if rows:
                    page = render.feature(group, feature, rows)
                    self.counts["tests"] += len(rows)
                    self.counts["tests_" + page.status] += len(rows)
                    self.add(page)

    def chips(self, tree):
        links = _links(tree)
        details = {v.attrs.get("id") for v in tree.walk("details") if v.has("chip-record")}
        for chip in _chips(tree):
            page = render.chip(chip)
            require(page.anchor in details, "missing_chip_anchor")
            for item in chip["manuals"]:
                status = item["status"]
                name = clean(item["name"])
                path = sha = filename = ""
                size = pages = 0
                if status == "ready":
                    path = item["local"]
                    sha = item["sha256"]
                    filename = Path(path).name
                    require(
                        _PDF.fullmatch(path)
                        and path in links
                        and _SHA.fullmatch(sha)
                        and filename == item["filename"],
                        "invalid_pdf_link",
                    )
                    size, pages = positive(item["bytes"]), positive(item["pages"])
                    data = self.read(path, blob=True)
                    require(
                        sha == digest(data)
                        and len(data) == size
                        and data.startswith(b"%PDF-")
                        and b"%%EOF" in data[-1024:],
                        "invalid_pdf",
                    )
                else:
                    require(not item.get("local"), "unexpected_pdf")
                stable = key("manual", page.key + "\n" + (path or name))
                require(stable not in self.manuals, "duplicate_manual")
                self.manuals[stable] = {
                    "key": stable,
                    "page_key": page.key,
                    "model": page.meta["model"],
                    "name": name,
                    "filename": filename,
                    "path": path,
                    "status": status,
                    "sha256": sha,
                    "bytes": size,
                    "pages": pages,
                }
                self.counts["manuals_" + status] += 1
            self.add(page)

    def collect(self):
        home = self.html("/")
        links = _links(home)
        require(
            {"/sources/", "/skills/", "/library/chips/", "/testing/product/", "/library/"} <= links,
            "layout_changed",
        )
        self.articles()
        self.tests()
        self.chips(self.html(_CHIPS))
        for topic in ("development", "firmware", "records", "tools", "cases"):
            path = f"/{topic}/"
            require(path in links, "layout_changed")
            for section in self.html(path).walk("section"):
                if section.has("pending-documents"):
                    for detail in section.walk("details"):
                        name = clean(render.text(next(detail.one("summary").walk("span"))))
                        self.pending.append({"path": path, "name": name})
        for topic in ("sources", "skills"):
            path = f"/{topic}/"
            tree = self.html(path)
            main = tree.one("main")
            self.add(render.static_page(path, main), main)
            # Some source transcripts are linked only by the reader sidebar.
            for child in sorted(_links(tree)):
                if child.startswith(path) and child != path and _STATIC.fullmatch(child):
                    child_main = self.html(child).one("main")
                    self.add(render.static_page(child, child_main), child_main)

        # Catch concurrent edits, stale assignments and partial reads before committing.
        for path, entry in sorted(self.sources.items()):
            if not (_IMAGE.fullmatch(path) or _PDF.fullmatch(path)):
                require(digest(self.reader.get(path)) == entry["sha256"], "source_changed")
        require(
            all(self.counts[k] for k in ("doc", "chip", "feature", "page", "tests")), "empty_category"
        )
        manifest = {
            "format": FORMAT,
            "pages": sorted(self.pages.values(), key=lambda row: row["key"]),
            "manuals": sorted(self.manuals.values(), key=lambda row: row["key"]),
            "assets": sorted(self.assets, key=lambda row: (row["page_key"], row["path"])),
            "pending": self.pending,
            "sources": sorted(self.sources.values(), key=lambda row: row["path"]),
            "counts": dict(
                self.counts,
                pages=len(self.pages),
                manuals=len(self.manuals),
                assets=len(self.assets),
                pending=len(self.pending),
                sources=len(self.sources),
            ),
        }
        data = (
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        _put(self.folder / "handbook.json", data)
        return {"sha256": digest(data), "counts": manifest["counts"]}


def prepare(origin, output: Path, *, transport=None):
    """Use a new, private folder. A failed verification publishes no manifest."""
    origin = _origin(origin)
    output = output.absolute()
    require(not output.exists() and not output.is_symlink(), "output_exists")
    staging = Path(tempfile.mkdtemp(prefix=".handbook-", dir=output.parent))
    try:
        with httpx.Client(
            base_url=origin,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=12,
            headers={"Accept-Encoding": "identity"},
            event_hooks={"request": [_anonymous]},
        ) as client:
            result = Snapshot(staging, Reader(client)).collect()
        require(not output.exists() and not output.is_symlink(), "output_exists")
        staging.rename(output)
        return result
    except BaseException:
        shutil.rmtree(staging)
        raise


def main(argv=None):
    parser = Parser(description="Prepare a private handbook snapshot for review")
    parser.add_argument("--origin", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare(args.origin, args.output)
    except SourceError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except (
        OSError,
        ValueError,
        httpx.HTTPError,
        LookupError,
        AttributeError,
        TypeError,
        RecursionError,
        StopIteration,
    ):
        print(json.dumps({"error": "acquisition_failed"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
