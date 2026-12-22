"""Read-only checks against a sealed five-part product media bundle.

Run `python -m benchmarks.check_media_delivery BUNDLE --offline` to inspect
the reviewed manifests and their combined input_sha256. Set BASE_URL and
KB_CA_FILE for a trusted HTTPS root. Add --lan-readonly for guest access,
otherwise the public client uses KB_TOKEN_FILE. Pin --expect to a digest from
a trusted review. Nothing in the bundle or in a response is used as a URL.

Every online run walks every directory over HTTP and MCP, reconciles source
citations with original product and protocol lines, and reads the complete
Markdown texts. The default samples original downloads by source, collection,
role, format and extraction class. It checks a page range from each readable
PDF binding and every OCR page. --originals all hashes every served original.
--pdf-pages unique verifies each physical page per distinct original and
still samples the other bindings. --full checks every file and every readable
PDF page on every binding. Restricted PDFs are never submitted for text reads.
The shared original byte stream uses HTTP after both transports agree on its
metadata. The JSON report contains counts and digests only.

If the review rejects otherwise valid objects, pass --rejections with a
private JSON map from exact lowercase SHA-256 digests to review codes. Its
digest participates in input_sha256. Rejected bytes and derived text are
never opened. Any rejected digest present in a published directory fails.
Historical reference-only labels can remain when tied to an explicit review
decision, without download links, PDF pages, file bytes or a published digest.

An optional --supplement DIRECTORY requires --supplement-sha256 from the
independent review. Localized product originals and all their readable PDF
pages are always checked. Their source Markdown remains private.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import io
import json
import os
import re
import sys
import threading
import time
import zlib
from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from itertools import groupby
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from kb import media_corrections
from kb.client.fetch_original import Failure, checked, client, metadata, verify_reader

PRODUCTS = "products-docs"
PROTOCOLS = "product-protocols"
IMAGES = "product-images"
PDFS = "product-pdfs"
COLLECTIONS = (PRODUCTS, PROTOCOLS, "datasheets", "schematics", PDFS, IMAGES)
PACKS = ("media", "protocol-media", "large", "exceptions", "legacy-media")
LANGUAGE = "language-media"
PACKAGING = "包装外观参考，不代表当前标配或随附清单"
LANGUAGE_MIME = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "pdf": "application/pdf",
}
REVIEW_CODES = {"marked_nonpublic", "mislabeled_report", "model_conflict"}
SHA = re.compile("[0-9a-f]{64}")
REV = re.compile("[0-9a-f]{40}|[0-9a-f]{64}")
ID = re.compile("[a-zA-Z0-9_-]{1,128}")
CHUNK = 16_000
MAX_JSON = 64 * 1024**2
FILES = "/api/v1/files"


class Mismatch(Exception):
    """Only pass static labels. Avoid server text, paths and credentials in failures."""


def require(condition, label):
    if not condition:
        raise Mismatch(label)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def match(actual, expected, label):
    require(canonical({k: actual[k] for k in expected}) == canonical(expected), label)


def safe_path(base, relative):
    require(base.is_dir() and not base.is_symlink(), "invalid_input_directory")
    parts = relative.split("/")
    require(not any(x in {"", ".", ".."} or "\\" in x for x in parts), "invalid_input_path")
    for part in parts:
        base = base / part
        require(not base.is_symlink(), "symlink_input")
    require(base.is_file(), "missing_input")
    return base


def pin_blob(folder, name, size, sha):
    require(SHA.fullmatch(sha) and type(size) is int and size > 0, "invalid_input_digest")
    file = safe_path(folder, name)
    require(file.stat().st_size == size, "input_length_mismatch")
    with file.open("rb") as src:
        require(hashlib.file_digest(src, "sha256").hexdigest() == sha, "input_hash_mismatch")
    return file


def markdown(raw):
    return raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def rejections(path, *, codes=REVIEW_CODES):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_rejection")
        return result

    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_JSON,
        "invalid_rejection_file",
    )
    raw = path.read_bytes()
    data = json.loads(raw, object_pairs_hook=unique)
    require(
        isinstance(data, dict)
        and all(
            SHA.fullmatch(sha) and isinstance(reason, str) and reason in codes
            for sha, reason in data.items()
        ),
        "invalid_rejection_map",
    )
    return data, digest(raw)


def verify_line(text, row):
    """Check the original one-based link position. No link is ever followed."""
    line, column = row["line"], row["column"]
    require(type(line) is int and type(column) is int and min(line, column) > 0, "bad_coordinates")
    lines = text.split("\n")
    require(line <= len(lines), "missing_source_line")
    source = lines[line - 1][column - 1 :]
    if "protocol_path" in row:
        target = row["protocol_path"].removeprefix("static").removesuffix(".md")
        require(re.match(re.escape(target) + r"""(?:\.md)?['"]""", source), "protocol_location")
        return
    if row["url"].startswith("/"):
        # Git links are stored relative to static/, not relative to the
        # Markdown file. Require an actual link at the exact character
        # offset, including Markdown reference uses and escaped file names.
        from ops.product_media import _links, _masked, address

        offset = sum(len(s) + 1 for s in lines[: line - 1]) + column - 1
        link = dict(_links(_masked(text))).get(offset) if source else None
        resolved = address(link[0], row["path"]) if link else None
        require(
            resolved
            and resolved["status"] == "pending"
            and resolved["url"] == row["url"]
            and resolved["filename"] == row.get("filename", resolved["filename"]),
            "unmatched_relative_link",
        )
        return
    # For Markdown reference links, the position names the use site.
    if use := re.match(r"!?\[([^\]]*)\]\[([^\]]*)\]", source):
        label = re.escape(use[2] or use[1])
        definition = re.search(
            rf"^ {{0,3}}\[{label}\]:[ \t]*<?([^>\n]+)", text, re.MULTILINE | re.IGNORECASE
        )
        require(definition, "missing_link_definition")
        source = definition[1]
    target = unquote(row["url"], errors="strict")
    actual = unquote(html.unescape(source), errors="strict").replace(r"\(", "(").replace(r"\)", ")")
    require(
        target
        and actual.startswith(target)
        and not re.match(r"[\w./?&%#-]", actual[len(target) :], re.ASCII),
        "unmatched_source_line",
    )


def language_spec(folder, pin):
    def unique(items):
        fields = dict(items)
        require(len(fields) == len(items), "duplicate_language_field")
        return fields

    path = safe_path(folder, "supplement.json")
    require(path.stat().st_size <= MAX_JSON, "oversized_manifest")
    raw = path.read_bytes()
    require(SHA.fullmatch(pin) and digest(raw) == pin, "wrong_supplement_digest")
    spec = json.loads(raw, object_pairs_hook=unique)
    require(
        set(spec)
        <= {
            "format",
            "source_rev",
            "products_sha256",
            "manifest_sha256",
            "text_report_sha256",
            "entries",
        }
        and spec["format"] == "product-media-language-v1"
        and SHA.fullmatch(spec["manifest_sha256"])
        and ("text_report_sha256" not in spec or SHA.fullmatch(spec["text_report_sha256"]))
        and isinstance(spec["entries"], list)
        and 1 <= len(spec["entries"]) <= 64,
        "invalid_supplement",
    )
    return spec


def localized_reference(folder, entry, pages, target):
    """Check a pinned public Git page. The Chinese sibling proves identity only."""
    from ops.product_media import HOSTS, _masked, extract
    from ops.product_sync import Page

    row = entry["row"]
    path = row["path"]
    require(
        set(entry) <= {"purpose", "catalog_sha256", "line_sha256", "row", "receipt"}
        and SHA.fullmatch(entry["catalog_sha256"])
        and re.fullmatch(r"static/(?:en|ja)/[^%?#]+\.md", path)
        and all(not part.startswith((".", "_")) for part in path.split("/")),
        "invalid_language_source",
    )
    _, locale, tail = path.split("/", 2)
    owner = pages.get((PRODUCTS, "static/zh_CN/" + tail))
    require(
        owner
        and "/" not in owner["sku"]
        and owner["sku"] == row["sku"]
        and owner["product"] == row["product"]
        and target == row["source_rev"],
        "language_owner",
    )
    file = safe_path(folder, "pages/" + path)
    require(file.stat().st_size <= 1024**2, "oversized_language_source")
    raw = file.read_bytes()
    require(digest(raw) == row["page_sha256"], "language_page_digest")
    text = raw.decode("utf-8-sig")
    verify_line(text, row)
    line = text.split("\n")[row["line"] - 1].removesuffix("\r")
    require(digest(line.encode()) == entry["line_sha256"], "language_line_digest")
    codes = re.findall(
        r"""(?i)<span\s+class=["']product-sku["']>\s*SKU\s*[:：]\s*([^<\r\n]+)</span>""", _masked(text)
    )
    require([c.strip() for c in codes] == [owner["sku"]], "language_page_sku")
    page = Page(
        path=path, product=owner["product"], sku=owner["sku"], series=row["series"], sha256=digest(raw)
    )
    # Re-read the public link syntax independently of the sync plan,
    # database and operator decisions. No target URL is opened.
    refs = [
        r
        for r in extract(page, target, text)
        if (r["line"], r["column"]) == (row["line"], row["column"])
    ]
    require(
        len(refs) == 1
        and refs[0]["status"] == "pending"
        and urlsplit(refs[0]["url"]).hostname in HOSTS,
        "language_link",
    )
    pdf = row["kind"] == "pdf"
    fields = {"sha256", "size_bytes", "mime"} | (
        {"pages", "encrypted", "copyable"} if pdf else {"width", "height"}
    )
    expected = refs[0] | {"status": "ok"} | {k: row[k] for k in fields}
    require(canonical(row) == canonical(expected), "language_link_metadata")
    require(
        SHA.fullmatch(row["sha256"])
        and type(row["size_bytes"]) is int
        and 0 < row["size_bytes"] <= MAX_JSON,
        "language_object",
    )
    if pdf:
        require(
            entry["purpose"] == "timing_diagram"
            and locale == "ja"
            and row["role"] == "other"
            and "タイミング図" in row["label"]
            and row["mime"] == "application/pdf"
            and row["copyable"] is True
            and row["encrypted"] is False,
            "language_pdf",
        )
    else:
        require(
            entry["purpose"] == "packaging_reference"
            and locale == "en"
            and row["kind"] == "image"
            and row["role"] == "gallery"
            and row["mime"] in {"image/jpeg", "image/png", "image/webp"}
            and all(type(row[k]) is int and row[k] > 0 for k in ("width", "height"))
            and "receipt" not in entry,
            "language_photo",
        )
    return row | {"part": LANGUAGE, "purpose": entry["purpose"], "line_sha256": entry["line_sha256"]}


class Bundle:
    """Use source Markdown, attachment manifests and extraction receipts as the oracle."""

    def __init__(self, root, rejected=None, review=None, *, supplement=None, supplement_sha256=None):
        self.root = root
        self.seals = {}
        self.localized = {}
        self.text_dirs = {}
        require((supplement is None) == (supplement_sha256 is None), "supplement_pin_pair")
        if supplement is not None:
            spec = language_spec(supplement, supplement_sha256)
            self.seals["language-media/supplement.json"] = supplement_sha256
        self.decisions = {}
        if review is not None:
            self.decisions, self.seals["pdf-review.json"] = rejections(
                review, codes={"approved", "source_only", "intranet_only"}
            )
        self.rejected, self.rejected_rows = {}, []
        if rejected is not None:
            self.rejected, self.seals["rejections.json"] = rejections(rejected)
        matched_rejections = set()
        products, parent = self.read("products/products.json")
        if supplement is not None:
            match(
                spec, {"source_rev": products["target"], "products_sha256": parent}, "language_snapshot"
            )
        protocols, secondary = self.read("protocols/products.json")
        self.target = products["target"]
        require(REV.fullmatch(self.target) and products["format"] == "products-v1", "product_source")
        match(
            protocols,
            {"format": "products-protocol-v1", "target": self.target, "products_sha256": parent},
            "protocol_source",
        )
        self.pages, self.texts = {}, {}
        for folder, collection, pages in (
            ("products", PRODUCTS, products["pages"]),
            ("protocols", PROTOCOLS, protocols["pages"]),
        ):
            for page in pages:
                path, sha = page["path"], page["sha256"]
                require(
                    (collection, path) not in self.pages and sha not in self.texts, "duplicate_source"
                )
                src = safe_path(root / folder / "pages", path)
                require(src.stat().st_size <= MAX_JSON, "oversized_source")
                raw = src.read_bytes()
                require(digest(raw) == sha, "source_hash_mismatch")
                self.texts[sha] = markdown(raw)
                self.pages[collection, path] = page
        self.embeds = defaultdict(list)
        for row in protocols["references"]:
            self.check_page(PRODUCTS, row)
            require(
                self.pages[PROTOCOLS, row["protocol_path"]]["sha256"] == row["protocol_sha256"],
                "protocol_hash",
            )
            self.embeds[row["protocol_sha256"], row["page_sha256"]].append(row)
        self.bindings = defaultdict(list)
        self.receipts = {}
        self.included, self.excluded = Counter(), Counter()
        self.objects = {}
        positions, extra, files, urls = {}, set(), set(), set()
        for part in PACKS:
            manifest, seal = self.read(f"{part}/manifest.json")
            require(manifest["format"] == "product-media-v1", "media_format")
            if part != "legacy-media":
                match(
                    manifest,
                    {
                        "source_rev": self.target,
                        "products_sha256": secondary if part == "protocol-media" else parent,
                    },
                    "media_snapshot",
                )
            documents = {}
            has_pdf = False
            for row in manifest["entries"]:
                key = row["path"], row["line"], row["column"]
                if supplement is not None and row.get("url"):
                    urls.add(row["url"])
                require(row["source_rev"] == manifest["source_rev"], "link_revision")
                if part in ("large", "exceptions"):
                    prior = positions[key]
                    reason, validation = (
                        ("too_large", "gif_frames")
                        if part == "large"
                        else ("missing_pdf_eof", "reviewed_xref_tail")
                    )
                    require(
                        key not in extra
                        and prior.get("reason") == reason
                        and row.get("validation") == validation
                        and row["status"] == "ok",
                        "supplement_mismatch",
                    )
                    match(
                        row,
                        {k: prior[k] for k in ("page_sha256", "kind", "role", "url", "filename")},
                        "supplement_origin",
                    )
                    extra.add(key)
                elif part != "legacy-media":
                    require(key not in positions, "duplicate_link_position")
                    positions[key] = row
                else:
                    require(
                        row["kind"] == "pdf"
                        and row["status"] == "ok"
                        and row["source_rev"] != self.target,
                        "legacy_source",
                    )
                if row["status"] != "ok":
                    continue
                if part != "legacy-media":
                    self.check_page(PROTOCOLS if part == "protocol-media" else PRODUCTS, row)
                sha = row["sha256"]
                require(SHA.fullmatch(sha), "bad_object_digest")
                has_pdf |= row["kind"] == "pdf"
                if sha in self.rejected:
                    matched_rejections.add(sha)
                    self.rejected_rows.append(row)
                    self.excluded["reviewed_rejection"] += 1
                    continue
                require(
                    self.objects.setdefault(sha, row["size_bytes"]) == row["size_bytes"],
                    "inconsistent_size",
                )
                if (part, sha) not in files:
                    pin_blob(root / part, f"objects/{sha[:2]}/{sha}", row["size_bytes"], sha)
                    files.add((part, sha))
                if row["kind"] == "pdf":
                    docs = {key: row[key] for key in ("pages", "copyable", "encrypted")}
                    require(
                        documents.setdefault(sha, docs) == docs and row["mime"] == "application/pdf",
                        "pdf_metadata",
                    )
                else:
                    require(
                        row["kind"] == "image" and row["mime"].startswith("image/"), "image_metadata"
                    )
                self.included[part] += 1
                self.bindings[row["page_sha256"], row["role"], sha].append({**row, "part": part})
            if has_pdf:
                self.check_receipts(seal, documents)
        if supplement is not None:
            self.check_language(supplement, spec, urls)
        for key, row in positions.items():
            if key not in extra and row["status"] != "ok":
                require(row["status"] in {"blocked", "invalid", "unavailable"}, "unreviewed_link")
                self.excluded[row["status"]] += 1
        if review is not None:
            require(self.receipts.keys() <= self.decisions.keys(), "incomplete_pdf_review")
        self.seal = digest(canonical(self.seals))
        self.stats = {
            "input_sha256": self.seal,
            "target": self.target,
            "accepted_positions": self.included,
            "excluded_positions": self.excluded,
            "rejected_hashes": len(matched_rejections),
            "other_rejected_hashes": len(self.rejected.keys() - matched_rejections),
            "bindings": len(self.bindings),
            "protocol_bindings": len(self.embeds),
            "markdown": len(self.pages),
            "originals": len(self.objects),
            "original_bytes": sum(self.objects.values()),
            "pdf_methods": Counter(r["method"] for r in self.receipts.values()),
            "pdf_decisions": Counter(self.decisions.get(h, "unconfigured") for h in self.receipts),
            "readable_pages": sum(
                r["pages"] for r in self.receipts.values() if r["method"] in {"text", "ocr", "mixed"}
            ),
        }
        if supplement is not None:
            self.stats.update(
                supplement_sha256=supplement_sha256,
                language_pages=len({r["page_sha256"] for r in self.localized.values()}),
                language_roles=Counter(r["purpose"] for r in self.localized.values()),
            )

    def read(self, name):
        path = safe_path(self.root, name)
        require(path.stat().st_size <= MAX_JSON, "oversized_manifest")
        raw = path.read_bytes()
        self.seals[name] = digest(raw)
        return json.loads(raw), self.seals[name]

    def check_page(self, collection, row):
        page = self.pages[collection, row["path"]]
        match(
            row,
            {k: page[k] for k in ("product", "sku", "series")}
            | {"page_sha256": page["sha256"], "source_rev": self.target},
            "source_identity",
        )
        verify_line(self.texts[page["sha256"]], row)

    def check_language(self, folder, spec, urls):
        catalogs, origins, positions = {}, {}, set()
        for entry in spec["entries"]:
            row = localized_reference(folder, entry, self.pages, self.target)
            h = row["sha256"]
            key = row["path"], row["line"], row["column"]
            page = row["page_sha256"]
            locale = row["path"].split("/")[1]
            source = (row["path"], row["series"])
            require(
                key not in positions
                and row["url"] not in urls
                and h not in self.objects
                and origins.setdefault(page, source) == source
                and catalogs.setdefault(locale, entry["catalog_sha256"]) == entry["catalog_sha256"],
                "duplicate_language_binding",
            )
            # A language extension must be wholly deliverable. Never read a
            # rejected original or its text, even when a supplement claims it.
            require(h not in self.rejected, "rejected_language_object")
            positions.add(key)
            urls.add(row["url"])
            pin_blob(folder, f"objects/{h[:2]}/{h}", row["size_bytes"], h)
            if row["kind"] == "pdf":
                receipt = entry["receipt"]
                require(
                    spec.get("text_report_sha256")
                    and set(receipt)
                    == {
                        "sha256",
                        "pages",
                        "copyable",
                        "encrypted",
                        "method",
                        "ocr_pages",
                        "size_bytes",
                        "text_sha256",
                    }
                    and receipt["sha256"] == h
                    and receipt["method"] in {"ocr", "text", "mixed"},
                    "language_receipt",
                )
                expected = {k: row[k] for k in ("pages", "copyable", "encrypted")}
                self.record_receipts(folder, [receipt], {h: expected})
            self.objects[h] = row["size_bytes"]
            self.included[LANGUAGE] += 1
            self.localized[h] = row
            self.bindings[page, row["role"], h].append(row)

    def check_receipts(self, seal, documents):
        report, _ = self.read(f"text/{seal}.json")
        require(report["manifest_sha256"] == seal, "extraction_manifest")
        self.record_receipts(self.root, report["results"], documents)

    def record_receipts(self, folder, results, documents):
        for result in results:
            sha = result["sha256"]
            if sha in self.rejected:
                continue
            require(sha in documents, "unmatched_receipt")
            match(result, documents.pop(sha), "pdf_permission_mismatch")
            method = result["method"]
            require(
                method in {"text", "ocr", "mixed", "restricted", "empty"}
                and type(result["pages"]) is int
                and type(result["copyable"]) is bool
                and type(result["encrypted"]) is bool
                and 1 <= result["pages"] <= 8192,
                "pdf_method",
            )
            if method in {"restricted", "empty"}:
                require(
                    not result.get("text_sha256") and not result.get("ocr_pages"), "unexpected_pdf_text"
                )
            else:
                require(result["copyable"] is True, "pdf_copy_restricted")
                pin_blob(
                    folder / "text",
                    f"objects/{sha[:2]}/{sha}.json.gz",
                    result["size_bytes"],
                    result["text_sha256"],
                )
                self.text_dirs[sha] = folder / "text"
            info = {k: result.get(k) for k in ("method", "pages", "text_sha256", "ocr_pages")}
            require(self.receipts.setdefault(sha, info) == info, "conflicting_receipt")
        require(not documents, "missing_receipt")

    def pdf(self, sha):
        info = self.receipts[sha]
        require(info["method"] in {"text", "ocr", "mixed"}, "unreadable_pdf")
        path = safe_path(self.text_dirs[sha], f"objects/{sha[:2]}/{sha}.json.gz")
        require(path.stat().st_size <= MAX_JSON, "oversized_pdf_text")
        compressed = path.read_bytes()
        require(digest(compressed) == info["text_sha256"], "changed_extraction")
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            body = stream.read(MAX_JSON + 1)
        require(len(body) <= MAX_JSON, "oversized_extraction")
        data = json.loads(body)
        match(
            data,
            {"format": "m5kb-pdf-1", "sha256": sha, "ocr_pages": info["ocr_pages"]},
            "sidecar_mismatch",
        )
        pages, ocr = data["pages"], data["ocr_pages"]
        require(
            isinstance(pages, list)
            and len(pages) == info["pages"]
            and all(isinstance(p, str) for p in pages),
            "page_count",
        )
        nonblank = {i for i, p in enumerate(pages, 1) if p.strip()}
        require(
            nonblank
            and all(type(n) is int for n in ocr)
            and sorted(set(ocr)) == ocr
            and set(ocr) <= nonblank,
            "invalid_ocr_indices",
        )
        method = ("ocr" if set(ocr) == nonblank else "mixed") if ocr else "text"
        require(info["method"] == method, "ocr_method")
        return pages


class Pace:
    """One monotonic budget across tool calls, HTTPS reads and the final generation fence."""

    def __init__(self, rate, progress=False):
        require(type(rate) is int and 1 <= rate < 75, "invalid_rate")
        self.interval = 1 / rate
        self.start = self.next = self.last = time.monotonic()
        self.requests = 0
        self.progress = progress
        self.phase = "authorization"
        self.lock = threading.Lock()

    def __call__(self, request):
        # All HTTP and MCP starts share one clock. Never accumulate catch-up credit.
        with self.lock:
            self._start()

    def _start(self):
        while (delay := self.next - time.monotonic()) > 0:
            time.sleep(delay)
        now = time.monotonic()
        self.next = now + self.interval
        self.requests += 1
        if self.progress and now - self.last >= 30:
            print(
                json.dumps(
                    {
                        "phase": self.phase,
                        "requests": self.requests,
                        "elapsed": round(now - self.start, 1),
                    }
                ),
                file=sys.stderr,
                flush=True,
            )
            self.last = now


def check_file(item, current=True):
    require(ID.fullmatch(item["asset_id"]) and ID.fullmatch(item["doc_id"]), "file_identity")
    require(REV.fullmatch(item["source_rev"]), "file_revision")
    rev = item["revision"]
    require(
        type(rev) is int
        and type(item["current_revision"]) is int
        and 0 < rev < 2**63
        and (rev == item["current_revision"] if current else rev < item["current_revision"]),
        "stale_revision",
    )
    if current and item.get("distribution_notice") == "source_only":
        require(
            item.get("availability") == "reference_only"
            and item.get("parse_status") == "skipped"
            and item.get("source") == "product-media"
            and item.get("ext") == "pdf"
            and SHA.fullmatch(item.get("sha256") or "")
            and type(item.get("size_bytes")) is int
            and item["size_bytes"] > 0
            and not {"links", "page", "page_end", "source_review"}.intersection(item),
            "invalid_source_only",
        )
        return
    if current and item.get("availability") == "reference_only":
        require(
            item.get("sha256") is None
            and item.get("size_bytes") is None
            and item["parse_status"] == "skipped"
            and not {"links", "media", "page", "page_end", "pages", "source_citations"}.intersection(
                item
            ),
            "unexpected_reference_content",
        )
        return
    require(SHA.fullmatch(item["sha256"]), "file_digest")
    require(type(item["size_bytes"]) is int and item["size_bytes"] > 0, "invalid_size")
    match(
        item,
        {"availability": "available", "links": {"original": f"{FILES}/{item['asset_id']}/original"}},
        "missing_original",
    )


def citation(item):
    return {
        k: item[k] for k in ("collection", "doc_id", "asset_id", "revision", "source_rev", "sha256")
    }


class Reader:
    """Only use fixed public endpoints, independently checking the two transports."""

    def __init__(self, http, pace):
        self.http = http
        self.pace = pace
        self.generation = None
        self.counts = Counter()
        self.context = {}

    def pair(self, tool, args):
        if tool == "list_files":
            reply = checked(self.http.get(FILES, params=args)).json()
        elif tool == "get_original_file":
            reply = metadata(self.http, False, tool, args)
        else:
            url = f"/api/v1/docs/{args['doc_id']}/revisions/{args['revision']}/text"
            reply = checked(
                self.http.get(
                    url, params={k: v for k, v in args.items() if k not in ("doc_id", "revision")}
                )
            ).json()
        other = metadata(self.http, True, tool, args)
        require(canonical(reply) == canonical(other), "http_mcp_disagree")
        self.counts[tool + "_pairs"] += 1
        return reply

    def listing(self, collection, path, cursor=None):
        args = {"collection": collection, "path": path, "limit": 100}
        if cursor is not None:
            args["cursor"] = cursor
        data = self.pair("list_files", args)
        if self.generation is None:
            self.generation = data["catalog_generation"]
            require(type(self.generation) is int and self.generation >= 0, "bad_generation")
        match(
            data,
            {"collection": collection, "path": path, "catalog_generation": self.generation},
            "catalog_changed",
        )
        return data

    def _directory(self, collection, path):
        names, cursors = set(), set()
        cursor = total = None
        while True:
            data = self.listing(collection, path, cursor)
            total = total if total is not None else data["total"]
            require(type(total) is int and total == data["total"] and total > 0, "directory_total")
            dirs, files = data["directories"], data["results"]
            require(0 < len(dirs) + len(files) <= 100, "invalid_listing_size")
            for row in [*dirs, *files]:
                name = row.get("name", row.get("filename"))
                require(
                    isinstance(name, str)
                    and name
                    and "/" not in name
                    and "\\" not in name
                    and name not in {".", ".."}
                    and name not in names,
                    "invalid_directory_entry",
                )
                names.add(name)
                expected = f"{path}/{name}" if path else name
                require(row["path"] == expected, "directory_path")
            for row in files:
                require(row["collection"] == collection, "unexpected_collection")
                check_file(row)
            yield [r["path"] for r in dirs], files
            cursor = data["next_cursor"]
            if cursor is None:
                require(len(names) == total, "truncated_directory")
                break
            require(
                len(names) < total
                and isinstance(cursor, str)
                and 0 < len(cursor) <= 256
                and cursor.isprintable()
                and cursor not in cursors,
                "invalid_cursor",
            )
            cursors.add(cursor)

    def catalog(self, *, checks=None):
        all_rows = []
        ids, docs = set(), set()

        def layer(collection, paths, todo):
            # Snapshot the width before appending any children from this level.
            for _ in range(len(todo)):
                path = todo.popleft()
                self.context = {"directory_sha256": digest(canonical([collection, path]))}
                require(path not in paths and len(paths) < 100_000, "duplicate_directory")
                paths.add(path)
                yield collection, path

        def read(local, item):
            return list(local._directory(*item))

        def accept(pages):
            for children, files in pages:
                todo.extend(children)
                for row in files:
                    require(row["asset_id"] not in ids and row["doc_id"] not in docs, "duplicate_file")
                    ids.add(row["asset_id"])
                    docs.add(row["doc_id"])
                    all_rows.append(row)
                    self.counts[collection] += 1
            self.counts["directories"] += 1

        for collection in COLLECTIONS:
            self.pace.phase = "catalog/" + collection
            paths = set()
            todo = deque([""])
            while todo:
                items = layer(collection, paths, todo)
                if len(todo) == 1 or checks is None or checks.workers == 1:
                    # Keep the root on the owner to pin generation before forking.
                    for item in items:
                        accept(self._directory(*item))
                else:
                    checks.each(items, read, accept=accept)
        self.context = {}
        return all_rows

    def detail(self, asset_id):
        require(ID.fullmatch(asset_id), "bad_citation_asset")
        return self.pair("get_original_file", {"asset_id": asset_id})

    def denied(self, row, *, counter="source_only_denied"):
        """Check direct access using a known ID. Missing download buttons are insufficient."""
        require(canonical(self.detail(row["asset_id"])) == canonical(row), "source_only_detail")
        request = {k: row[k] for k in ("doc_id", "asset_id", "revision")}
        url = f"/api/v1/docs/{row['doc_id']}/revisions/{row['revision']}/text"
        require(self.http.get(f"{FILES}/{row['asset_id']}/original").status_code == 410, "pdf_download")
        require(self.http.get(url, params={"page": 1}).status_code == 409, "pdf_text")
        try:
            metadata(self.http, True, "read", {**request, "page": 1})
        except Failure as exc:
            require(exc.report == {"error": "tool_error", "status": 409}, "unexpected_read_error")
        else:
            require(False, "pdf_mcp_read")
        self.counts[counter] += 1

    def original(self, row, *, history=False):
        if not history:
            require(canonical(self.detail(row["asset_id"])) == canonical(row), "detail_mismatch")
        sha, size = row["sha256"], row["size_bytes"]
        count = 0
        h = hashlib.sha256()
        chunks = [] if history else None
        # Do not dereference a server-provided URL, even on a trusted LAN.
        with self.http.stream("GET", f"{FILES}/{row['asset_id']}/original") as response:
            checked(response)
            require(
                response.headers.get("X-Content-SHA256") == sha
                and response.headers.get("ETag") == f'"{sha}"'
                and response.headers.get("Content-Length") == str(size),
                "download_headers",
            )
            for chunk in response.iter_bytes(65536):
                count += len(chunk)
                require(count <= size, "download_oversize")
                h.update(chunk)
                if chunks is not None:
                    chunks.append(chunk)
        require(count == size and h.hexdigest() == sha, "download_corrupt")
        self.counts["originals"] += 1
        self.counts["original_bytes"] += count
        if chunks is not None:
            return markdown(b"".join(chunks))

    def read(self, row, text, *, page=None, start=0, line=1, total=None):
        args = {k: row[k] for k in ("asset_id", "doc_id", "revision")}
        args["limit"] = CHUNK
        expected = citation(row)
        if "distribution_notice" in row:
            expected["distribution_notice"] = row["distribution_notice"]
        if page is not None:
            media = row["media"]
            args["page"] = page
            expected.update(
                page=page,
                page_end=page,
                pages=media["pages"],
                filename=media["filename"],
                extraction="ocr" if page in media["ocr_pages"] else "text",
            )
        offset = 0
        while True:
            result = self.pair("read", args)
            block = text[offset : offset + CHUNK]
            stop = offset + len(block)
            next_offset = start + stop if stop < len(text) else None
            match(
                result,
                {
                    "offset": start + offset,
                    "limit": CHUNK,
                    "total": len(text) if total is None else total,
                    "next_offset": next_offset,
                },
                "wrong_text_range",
            )
            require(result["text"] == block, "text_mismatch")
            if page is not None:
                require(result.get("page_end_offset") == start + len(text), "wrong_page_boundary")
            match(
                result["citation"],
                expected
                | {
                    "line_start": line,
                    "line_end": line + block[:-1].count("\n"),
                    "links": row["links"],
                },
                "wrong_text_citation",
            )
            if next_offset is None:
                break
            line += block.count("\n")
            offset = stop
            args["offset"] = next_offset
        if page is None:
            self.counts["markdown_texts"] += 1
        else:
            self.counts["pdf_pages"] += 1
            self.counts["ocr_pages" if expected["extraction"] == "ocr" else "native_pages"] += 1
            self.counts["blank_pages"] += int(not text.strip())


def attachment(row, ref, bundle, *, retained=None):
    """Match the exposed file and its extraction class to the reference, not a generated path or ID."""
    media = row["media"]
    image = ref["kind"] == "image"
    section = ref.get("section", "")
    expected_role = ref["role"]
    fix = media_corrections.correction(row["collection"], expected_role, ref["sha256"])
    if fix:
        require(media.get("source_role") == ref["role"], "lost_original_role")
        expected_role, caption, _ = fix
        require(row.get("title") == f"{ref['product']} · {caption}", "wrong_corrected_title")
    else:
        require("source_role" not in media, "unknown_role_correction")
    context = None
    if (
        image
        and expected_role == "illustration"
        and re.match(r"^(?:产品对比|产品比较|新旧版本对比)(?: / |$)", section)
    ):
        context = "comparison"
        require(ref["sku"] == row.get("sku"), "comparison_scope")
    if ref["role"] == "manual":
        if re.search(r"(?:^| / )通[讯信]协议(?: / |$)", section):
            context = "protocol_section"
        elif image and re.fullmatch(
            r"操作说明 / (?:.+ / )?(?:使用说明书|使用手册|电子说明手册)", section
        ):
            context = "illustrated_manual"
    require(media.get("context") == context, "media_context")
    if context in {"protocol_section", "comparison"}:
        require(
            row.get("review_required") is True and row.get("match_scope") == context,
            "missing_context_warning",
        )
    if image:
        location, kind = IMAGES, "image"
        props = {"width": ref["width"], "height": ref["height"], "method": "image"}
    else:
        if ref["part"] != "protocol-media" and ref["role"] == "datasheet":
            location, kind = "datasheets", "datasheet"
        elif ref["part"] != "protocol-media" and ref["role"] == "schematic":
            location, kind = "schematics", "schematic_pdf"
        else:
            location, kind = PDFS, "document"
        receipt = bundle.receipts[ref["sha256"]]
        props = {"pages": receipt["pages"], "method": receipt["method"]}
        require(media.get("ocr_pages", []) == (receipt["ocr_pages"] or []), "ocr_page_metadata")
    status = "ready" if props["method"] in {"ocr", "text", "mixed"} else "skipped"
    if bundle.decisions.get(ref["sha256"]) == "source_only":
        status = "skipped"
    revision = ref["source_rev"]
    if retained is not None and revision != row["source_rev"]:
        require(
            ref.get("part") != "legacy-media"
            and revision == bundle.target
            and row.get("availability") == "available"
            and row["sha256"] == ref["sha256"],
            "invalid_retained_revision",
        )
        revision = row["source_rev"]
        retained.add(
            (
                row["collection"],
                row["doc_id"],
                row["asset_id"],
                row["revision"],
                row["sha256"],
                revision,
            )
        )
    match(
        row,
        {
            "collection": location,
            "kind": kind,
            "source": "product-media",
            "source_rev": revision,
            "mime": ref["mime"],
            "size_bytes": ref["size_bytes"],
            "parse_status": status,
        },
        "media_metadata",
    )
    match(
        media,
        props
        | {
            "role": expected_role,
            "filename": ref["filename"],
            "legacy": ref["part"] == "legacy-media",
            "grouped": "/" in row.get("sku", ""),
        },
        "media_binding",
    )
    require(
        media.get("validation") == ref.get("validation")
        and not {"link_sha256", "text_sha256", "language_proof"} & media.keys(),
        "media_disclosure",
    )
    if location in {PDFS, IMAGES}:
        role = "protocol" if location == PDFS and ref["part"] == "protocol-media" else expected_role
        require(row["role"] == role, "wrong_attachment_role")


def localized_attachment(row, ref, bundle):
    """Check the private source projection, never a synthetic citation to a sibling page."""
    require(
        ref
        and row.get("related_products", []) == []
        and not {
            "source_citation",
            "source_citations",
            "source_unavailable",
            "source_review",
            "evidence_path",
            "evidence_line",
            "evidence_collection",
            "evidence_sha256",
            "evidence_source_rev",
            "language_proof",
        }.intersection(row),
        "unexpected_language_binding",
    )
    proof = row.get("source_reference")
    require(isinstance(proof, dict), "missing_language_reference")
    expected = {
        "repo": "nuxt-m5-docs",
        "source_rev": ref["source_rev"],
        "locale": ref["path"].split("/")[1],
        "sha256": ref["page_sha256"],
        "line": ref["line"],
        "column": ref["column"],
        "line_sha256": ref["line_sha256"],
    }
    if "path_in_repo" in proof:
        expected["path_in_repo"] = ref["path"]
    require(canonical(proof) == canonical(expected), "wrong_language_reference")
    label = PACKAGING if ref["purpose"] == "packaging_reference" else ref["label"]
    title = label if ref["kind"] == "image" else "时序图 · " + label
    match(
        row,
        {k: ref[k] for k in ("sku", "product", "series", "sha256")}
        | {"match_scope": ref["purpose"], "title": f"{ref['product']} · {title}"[:256]},
        "language_attachment_identity",
    )
    ext = row["ext"]
    require(
        row["media"]["label"] == label
        and row["filename"].lower().endswith("." + ext)
        and LANGUAGE_MIME.get(ext) == ref["mime"],
        "language_attachment_metadata",
    )
    attachment(row, ref, bundle)
    return ref["page_sha256"], ref["role"], ref["sha256"]


def sources(row):
    if group := row.get("source_citations"):
        expected = set(row["related_products"])
        if main := row.get("source_citation"):
            require(
                row["collection"] == "schematics"
                and row["role"] == "base"
                and {"product": row["product"], "sku": row["sku"], "citation": main} in group
                and row["evidence_collection"] == main["collection"]
                and row["evidence_line"] == main["line_start"],
                "ambiguous_primary_source",
            )
            expected.add(row["product"])
        require(
            {r["product"] for r in group} == expected,
            "ambiguous_owner",
        )
        return group
    cite = row["source_citation"]
    require(
        row["evidence_collection"] == cite["collection"] and row["evidence_line"] == cite["line_start"],
        "missing_evidence",
    )
    return [{"product": row["product"], "sku": row["sku"], "citation": cite}]


def historical(reader, bundle, cite, ref, current):
    """Legacy pages are absent from the current package. Verify the pinned historical source itself."""
    item = reader.detail(cite["asset_id"])
    check_file(item, current=False)
    match(
        item,
        {
            "doc_id": current["doc_id"],
            "path": ref["path"],
            "collection": PRODUCTS,
            "source_rev": ref["source_rev"],
            "sha256": ref["page_sha256"],
            "product": ref["product"],
            "sku": ref["sku"],
            "current_revision": current["revision"],
            "parse_status": "ready",
        },
        "legacy_page",
    )
    require(item["size_bytes"] <= MAX_JSON, "oversized_history")
    text = reader.original(item, history=True)
    reader.read(item, text)
    bundle.texts[item["sha256"]] = text
    reader.counts["legacy_pages"] += 1
    return item


def reviewed_reference(reader, bundle, row, items):
    """A known rejected link can remain only as a disclosed, non-downloadable reference."""
    match(
        row,
        {
            "collection": "datasheets",
            "kind": "datasheet",
            "source": "product-media",
            "source_rev": bundle.target,
            "source_review": "mislabeled_report",
        },
        "unknown_reference",
    )
    cite = row.get("source_citation")
    refs = [
        r
        for r in bundle.rejected_rows
        if bundle.rejected[r["sha256"]] == row["source_review"]
        and all(row[k] == r[k] for k in ("filename", "product", "sku"))
        and (not cite or cite["line_start"] == r["line"])
    ]
    require(len({(r["sha256"], r["page_sha256"]) for r in refs}) == 1, "unverified_rejection")
    ref = refs[0]
    if cite:
        page = items[PRODUCTS, ref["path"]]
        match(
            cite,
            citation(page) | {"line_start": ref["line"], "line_end": ref["line"]},
            "reference_citation",
        )
        require(not {"page", "page_end", "extraction"}.intersection(cite), "rejected_pdf_citation")
    require(canonical(reader.detail(row["asset_id"])) == canonical(row), "reference_detail")
    reader.counts["reference_only"] += 1
    return ref["sha256"]


def specific_sku(sku, ref):
    """A narrowed SKU must belong to its page and respect explicit filename prefixes."""
    codes = re.split(r"\s*/\s*", re.sub(r"^sku\s*:\s*", "", ref["sku"], flags=re.IGNORECASE))
    if not sku or sku not in codes:
        return False
    # Older reviewed pilot files may not mention any SKU. A longer exact
    # model prefix wins when a page also lists the unsuffixed model.
    prefixes = [
        code
        for code in codes
        if code and re.match(re.escape(code) + r"(?=$|[_. -])", ref["filename"], re.IGNORECASE)
    ]
    return not prefixes or sku == max(prefixes, key=len)


def reviewed_model_link(reader, bundle, row, items):
    """Confirm a specific mislabeled link without rejecting that manual on other pages."""
    match(
        row,
        {
            "collection": "datasheets",
            "kind": "datasheet",
            "source": "product-media",
            "source_rev": bundle.target,
            "product": "ToughC5",
            "sku": "K162",
            "filename": "esp32_datasheet_cn.pdf",
            "source_review": "model_conflict",
            "availability": "reference_only",
            "parse_status": "skipped",
            "review_required": True,
        },
        "wrong_model_review",
    )
    cite = row["source_citation"]
    key = (cite["sha256"], "datasheet", media_corrections.ESP32)
    refs = [
        r
        for r in bundle.bindings.get(key, [])
        if r["path"] == "static/zh_CN/core/ToughC5.md"
        and r["filename"] == row["filename"]
        and r["line"] == cite["line_start"]
        and r["label"] == "ESP32-C5"
        and r["product"] == row["product"]
        and r["sku"] == row["sku"]
    ]
    require(len(refs) == 1, "unverified_model_link")
    ref = refs[0]
    page = items[PRODUCTS, ref["path"]]
    match(
        cite,
        citation(page) | {"line_start": ref["line"], "line_end": ref["line"]},
        "model_link_citation",
    )
    verify_line(bundle.texts[key[0]], ref)
    reader.denied(row, counter="model_conflict_denied")
    return key


def reconcile(reader, bundle, rows):
    """Join on source page bytes, source role and attachment bytes. Preserve duplicate link positions."""
    reader.pace.phase = "source_bindings"
    require(all(row.get("sha256") not in bundle.rejected for row in rows), "rejected_original_visible")
    items = {}
    reuse_pin = getattr(bundle, "reuse_pin", None)
    reused = set() if reuse_pin is not None else None
    visible_paths = set()
    for row in rows:
        if row.get("sha256") not in bundle.localized:
            require(
                "source_reference" not in row
                and row.get("match_scope") not in {"timing_diagram", "packaging_reference"},
                "unexpected_language_binding",
            )
            if (
                bundle.localized
                and row.get("evidence_collection") == PRODUCTS
                and row.get("source_citation")
            ):
                # Paths for private language proof and public product citations
                # use the same collection's show_path flag.
                visible_paths.add("evidence_path" in row)
        decision = bundle.decisions.get(row.get("sha256"), "approved")
        require(
            row.get("distribution_notice") == (None if decision == "approved" else decision),
            "wrong_pdf_decision",
        )
        if decision == "source_only":
            require(row["availability"] == "reference_only", "pdf_review_bypassed")
            reader.denied(row)
        elif decision == "intranet_only":
            require(row["availability"] == "available", "missing_intranet_pdf")
            reader.counts["intranet_only"] += 1
        collection = row["collection"]
        if collection not in (PRODUCTS, PROTOCOLS):
            continue
        key = collection, row["path"]
        require(key in bundle.pages and key not in items, "unexpected_source_page")
        page = bundle.pages[key]
        match(
            row,
            {"sha256": page["sha256"], "kind": "document", "locale": "zh_CN", "parse_status": "ready"},
            "published_markdown",
        )
        if collection == PRODUCTS:
            # An unchanged page retains the revision in which it first appeared.
            match(row, {k: page[k] for k in ("product", "sku", "series")}, "product_identity")
        else:
            match(
                row,
                {"role": "protocol", "source_rev": bundle.target, "title": page["product"]},
                "protocol_identity",
            )
        items[key] = row
    require(items.keys() == bundle.pages.keys(), "missing_markdown")
    direct, protocol, old, retained = set(), set(), {}, set()
    for row in rows:
        if row["collection"] == PRODUCTS:
            continue
        reader.context = {
            "binding_sha256": digest(canonical([row["collection"], row["path"], row.get("sha256")]))
        }
        if ref := bundle.localized.get(row.get("sha256")):
            key = localized_attachment(row, ref, bundle)
            require(key not in direct, "duplicate_language_binding")
            visible_paths.add("path_in_repo" in row["source_reference"])
            require(len(visible_paths) == 1, "language_path_visibility")
            direct.add(key)
            reader.counts["language_bindings"] += 1
            continue
        if row["availability"] == "reference_only" and row.get("distribution_notice") != "source_only":
            if row.get("source_review") == "model_conflict":
                key = reviewed_model_link(reader, bundle, row, items)
                require(key not in direct, "duplicate_model_link")
                direct.add(key)
                continue
            rejected = reviewed_reference(reader, bundle, row, items)
            require(rejected not in retained, "duplicate_reference")
            retained.add(rejected)
            continue
        embed = row["collection"] == PROTOCOLS
        sha = row["sha256"]
        media = row.get("media", {})
        proofs = sources(row)
        for proof in proofs:
            cite = proof["citation"]
            parent = cite["sha256"]
            line = cite["line_start"]
            if embed:
                key = sha, parent
                candidates = bundle.embeds.get(key, [])
                seen = protocol
            else:
                key = parent, media.get("source_role", media["role"]), sha
                candidates = bundle.bindings.get(key, [])
                seen = direct
            found = [
                r
                for r in candidates
                if r["line"] == line and (embed or r["filename"] == media["filename"])
            ]
            require(found and key not in seen, "missing_or_duplicate_binding")
            seen.add(key)
            ref = found[0]
            origin = PROTOCOLS if ref.get("part") == "protocol-media" else PRODUCTS
            page = items[origin, ref["path"]]
            if ref.get("part") == "legacy-media":
                if parent not in old:
                    old[parent] = historical(reader, bundle, cite, ref, page)
                page = old[parent]
                verify_line(bundle.texts[parent], ref)
            match(cite, citation(page) | {"line_start": line, "line_end": line}, "source_citation")
            require(
                proof["product"] == ref["product"]
                and type(line) is int
                and line > 0
                and cite.get("parser_version"),
                "wrong_owner",
            )
            if proof["sku"] != ref["sku"]:
                require(
                    not embed and len(proofs) == 1 and specific_sku(proof["sku"], ref),
                    "unrelated_sku",
                )
                reader.counts["specific_skus"] += 1
            if not embed:
                if (
                    ref["sha256"] == media_corrections.ESP32
                    and ref["product"] == "ToughC5"
                    and ref["label"] == "ESP32-C5"
                ):
                    require(False, "mislabeled_model_pdf_visible")
                attachment(row, ref, bundle, retained=reused)
                if "source_role" in media:
                    reader.counts["corrected_roles"] += 1
                if len(proofs) == 1 or cite == row.get("source_citation"):
                    require(
                        row.get("series") == ref["series"]
                        and any(media.get("label") == v["label"] for v in found),
                        "attachment_label",
                    )
        if row.get("related_products") and not row.get("source_citations"):
            # Product labels alone are insufficient for a secondary owner.
            reader.counts["related_without_citations"] += len(row["related_products"])
    if reused is not None:
        require(
            digest(canonical([bundle.target, sorted(reused)])) == reuse_pin,
            "retained_revision_mismatch",
        )
        reader.counts["retained_revisions"] = len(reused)
    reader.counts.update(
        direct_bindings=len(direct),
        missing_bindings=len(bundle.bindings.keys() - direct),
        protocol_bindings=len(protocol),
    )
    reader.context = {}
    require(
        not reader.counts["related_without_citations"] and direct == bundle.bindings.keys(),
        "incomplete_media_coverage",
    )
    require(protocol == bundle.embeds.keys(), "incomplete_protocol_coverage")


def sample(rows):
    """One reproducible representative per stratum, plus all OCR and reviewed outliers."""
    selected, strata = set(), set()
    for row in sorted(rows, key=lambda r: (r["sha256"], r["path"])):
        media = row.get("media")
        if not media or row.get("source_reference"):
            selected.add(row["asset_id"])
            continue
        group = (
            row["collection"],
            row["mime"],
            media["role"],
            media["method"],
            media.get("validation"),
            media["grouped"],
            media["legacy"],
            row.get("evidence_collection"),
            bool(row.get("source_citations")),
        )
        if group not in strata or media["legacy"] or media.get("validation") or media.get("ocr_pages"):
            selected.add(row["asset_id"])
        strata.add(group)
    return selected


class Checks:
    """Bound pending tasks and isolate counters and failure context per independent check."""

    def __init__(self, reader, workers):
        require(type(workers) is int and 1 <= workers <= 6, "invalid_workers")
        self.reader = reader
        self.workers = workers
        self.pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=True)

    def each(self, items, check, *, accept=None):
        reader = self.reader
        if not self.pool:
            for item in items:
                result = check(reader, item)
                if accept is not None:
                    accept(result)
            return
        pending = {}

        def finish():
            # Directory results must enter the queue in breadth-first discovery
            # order. Keep the reorder buffer bounded by the same worker limit.
            targets = pending if accept is None else (next(iter(pending)),)
            done, _ = wait(targets, return_when=FIRST_COMPLETED)
            for future in tuple(pending):
                if future not in done:
                    continue
                local = pending.pop(future)
                reader.counts.update(local.counts)
                if future.exception() is not None:
                    reader.context = local.context
                    future.result()
                if accept is not None:
                    reader.context = local.context
                    accept(future.result())

        try:
            for item in items:
                local = Reader(reader.http, reader.pace)
                local.context = reader.context.copy()
                local.generation = reader.generation
                pending[self.pool.submit(check, local, item)] = local
                if len(pending) == self.workers:
                    finish()
            while pending:
                finish()
        finally:
            # On the first error stop scheduling, account for already-started
            # requests and let the original exception reach the report.
            if pending:
                wait(pending)
                for local in pending.values():
                    reader.counts.update(local.counts)


def read_pages(reader, bundle, row, all_pages, *, checks=None):
    media = row["media"]
    if media["method"] in {"restricted", "empty"}:
        reader.counts[media["method"] + "_pdfs_skipped"] += 1
        return
    pages = bundle.pdf(row["sha256"])
    total = sum(map(len, pages)) + len(pages) - 1
    # Physical pages include covers and blanks. Every OCR page is checked
    # even in the sample. Keep page offsets absolute across page requests.
    selected = {1, (len(pages) + 1) // 2, len(pages), *media["ocr_pages"]}
    for predicate in (lambda text: not text.strip(), lambda text: len(text) > CHUNK):
        first = next((n for n, t in enumerate(pages, 1) if predicate(t)), None)
        if first:
            selected.add(first)
    reader.counts["readable_pdfs"] += 1
    reader.counts["readable_binding_pages"] += len(pages)

    def ranges():
        line, start = 1, 0
        for n, text in enumerate(pages, 1):
            if all_pages or n in selected:
                yield n, text, start, line
            line += text.count("\n") + 1
            start += len(text) + 1

    def page(local, item):
        n, text, start, line = item
        local.context["page"] = n
        local.read(row, text, page=n, start=start, line=line, total=total)

    (checks or Checks(reader, 1)).each(ranges(), page)


def run(reader, bundle, *, originals="sample", pdf_pages="sample", workers=1):
    with closing(Checks(reader, workers)) as checks:
        _run(reader, bundle, originals, pdf_pages, checks)


def _run(reader, bundle, originals, pdf_pages, checks):
    rows = reader.catalog(checks=checks)
    reconcile(reader, bundle, rows)
    rows = [r for r in rows if r["availability"] == "available"]
    selected = sample(rows) if originals == "sample" else {r["asset_id"] for r in rows}
    reader.counts["current_files"] = len(rows)
    reader.counts["selected_originals"] = len(selected)
    checked_pdfs = set()

    def binding(row):
        return {"binding_sha256": digest(canonical([row["collection"], row["path"], row["sha256"]]))}

    def original(local, row):
        local.context = binding(row)
        if row["asset_id"] in selected:
            local.original(row)
            if row["sha256"] in bundle.localized:
                local.counts["language_originals"] += 1
        if row["collection"] in (PRODUCTS, PROTOCOLS):
            local.read(row, bundle.texts[row["sha256"]])

    for collection, group in groupby(rows, key=lambda row: row["collection"]):
        reader.pace.phase = "originals/" + collection
        if collection in (PRODUCTS, PROTOCOLS, IMAGES):
            checks.each(group, original)
            continue
        if checks.workers > 1:
            group = list(group)
            checks.each((r for r in group if r["asset_id"] in selected), original)
        for row in group:
            reader.context = binding(row)
            if checks.workers == 1:
                reader.pace.phase = "originals/" + collection
                original(reader, row)
            reader.pace.phase = "pdf_pages/" + collection
            full = pdf_pages == "all" or (pdf_pages == "unique" and row["sha256"] not in checked_pdfs)
            localized = row["sha256"] in bundle.localized
            before = reader.counts["pdf_pages"]
            read_pages(reader, bundle, row, full or localized, checks=checks)
            if localized:
                reader.counts["language_pdf_pages"] += reader.counts["pdf_pages"] - before
            checked_pdfs.add(row["sha256"])
    reader.context = {}
    reader.pace.phase = "generation_fence"
    reader.listing(PRODUCTS, "")
    require(
        reader.counts["originals"] == len(selected) + reader.counts["legacy_pages"],
        "incomplete_downloads",
    )
    require(
        reader.counts["markdown_texts"] == len(bundle.pages) + reader.counts["legacy_pages"],
        "incomplete_markdown",
    )
    if pdf_pages == "all":
        require(
            reader.counts["pdf_pages"] == reader.counts["readable_binding_pages"], "incomplete_pages"
        )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--supplement", type=Path, help="Sealed language supplement directory")
    parser.add_argument("--supplement-sha256", help="Independent review digest for supplement.json")
    parser.add_argument("--reuse-sha256", help="Retained identity digest from the approved preview")
    parser.add_argument(
        "--rejections", type=Path, help="Reviewed JSON map from SHA-256 to rejection code"
    )
    parser.add_argument(
        "--expect", help="Reviewed input_sha256 for the exact set of manifests and receipts"
    )
    parser.add_argument(
        "--offline", action="store_true", help="Check local bundle only, without contacting a service"
    )
    parser.add_argument(
        "--lan-readonly", action="store_true", help="Confirm the HTTPS LAN guest before testing"
    )
    parser.add_argument("--originals", choices=("sample", "all"), default="sample")
    parser.add_argument("--pdf-pages", choices=("sample", "unique", "all"), default="sample")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Check all originals and all readable pages for every binding",
    )
    parser.add_argument(
        "--qps", type=int, default=65, help="Maximum aggregate request starts per second, 1 to 74"
    )
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 7),
        default=1,
        help="Concurrent checks sharing the same aggregate --qps limit",
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Print phase and request totals to stderr every 30 seconds",
    )
    parser.add_argument(
        "--pdf-review", type=Path, help="Independent PDF decisions included in the input digest"
    )
    args = parser.parse_args()
    if args.full:
        args.originals = args.pdf_pages = "all"
    report = {"passed": False, "scope": "offline" if args.offline else "delivery"}
    start = time.monotonic()
    reader = None
    try:
        bundle = Bundle(
            args.bundle,
            args.rejections,
            args.pdf_review,
            supplement=args.supplement,
            supplement_sha256=args.supplement_sha256,
        )
        report["input"] = bundle.stats
        if args.reuse_sha256 is not None:
            require(
                not args.offline and re.fullmatch("[0-9a-f]{64}", args.reuse_sha256),
                "invalid_reuse_pin",
            )
            bundle.reuse_pin = args.reuse_sha256
            report["reuse_sha256"] = args.reuse_sha256
        require(args.expect is None or args.expect == bundle.seal, "different_bundle")
        pace = Pace(args.qps, args.progress)
        if args.offline:
            for sha, info in bundle.receipts.items():
                if info["method"] in {"ocr", "text", "mixed"}:
                    bundle.pdf(sha)
        else:
            report.update(
                originals=args.originals,
                pdf_pages=args.pdf_pages,
                reader="guest" if args.lan_readonly else "configured",
            )
            with client(lan_readonly=args.lan_readonly) as http:
                http.event_hooks["request"].append(pace)
                reader = Reader(http, pace)
                if args.lan_readonly:
                    verify_reader(http)
                run(
                    reader,
                    bundle,
                    originals=args.originals,
                    pdf_pages=args.pdf_pages,
                    workers=args.workers,
                )
        report["passed"] = True
    except Mismatch as exc:
        report["error"] = str(exc)
    except Failure as exc:
        report.update(exc.report)
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        IndexError,
        OSError,
        EOFError,
        zlib.error,
        OverflowError,
        RecursionError,
    ) as exc:
        report["error"] = type(exc).__name__
    if reader:
        report.update(
            counts=reader.counts,
            requests=pace.requests,
            catalog_generation=reader.generation,
            phase=pace.phase,
        )
        if reader.context and not report["passed"]:
            report["failure_context"] = reader.context
    report["elapsed_seconds"] = round(time.monotonic() - start, 2)
    print(json.dumps(report, sort_keys=True))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
