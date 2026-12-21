"""Opt-in public product media transport. No service or credentials required."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import HTTPException

from kb.importer import read_git, read_local
from ops.product_media import address, describe, dump, encoded, github_target, inventory, sha

LIMIT = 64 * 1024**2
REVIEW_LIMIT = 256 * 1024**2
DIRECT_PIXELS = 64_000_000
INVENTORY_LIMIT = 128 * 1024**2
_IMAGE = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
}
_HASH = re.compile("[0-9a-f]{64}")
_REV = re.compile("[0-9a-f]{40}")
_ETAG = re.compile(r'"[a-zA-Z0-9._:+-]{1,160}"')


class Rejected(Exception):
    def __init__(self, reason, status="unavailable", retry=False):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.retry = retry


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _large_png(body):
    """Check very large static dimension sheets without a full bitmap allocation."""
    if not body.startswith(b"\x89PNG\r\n\x1a\n") or len(body) < 33:
        return None
    width = int.from_bytes(body[16:20], "big")
    height = int.from_bytes(body[20:24], "big")
    if width * height <= DIRECT_PIXELS:
        return None
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(body[25])
    if (
        not channels
        or body[24] != 8
        or body[26:29] != b"\0\0\0"
        or max(width, height) > 32768
        or width * height > 400_000_000
        or (width * channels + 1) * height > 1_200_000_000
    ):
        raise Rejected("too_many_pixels", "invalid")
    row_size = width * channels + 1
    expected = row_size * height
    data = memoryview(body)
    pos = 8
    stream = zlib.decompressobj()
    written = 0
    deadline = time.monotonic() + 20
    try:
        while pos + 12 <= len(body):
            if time.monotonic() > deadline:
                raise Rejected("png_timeout", "invalid")
            total = int.from_bytes(data[pos : pos + 4], "big")
            end = pos + 8 + total
            name = bytes(data[pos + 4 : pos + 8])
            if end + 4 > len(body) or zlib.crc32(data[pos + 4 : end]) != int.from_bytes(
                data[end : end + 4], "big"
            ):
                break
            if pos == 8:
                if name != b"IHDR" or total != 13:
                    break
            elif name == b"IEND":
                if total == 0 and end + 4 == len(body) and stream.eof and written == expected:
                    return {
                        "mime": "image/png",
                        "width": width,
                        "height": height,
                        "validation": "streamed_png",
                    }
                break
            elif name == b"IDAT":
                while_chunk = data[pos + 8 : end]
                while while_chunk:
                    if time.monotonic() > deadline:
                        raise Rejected("png_timeout", "invalid")
                    decoded = stream.decompress(while_chunk[:65536], 65536)
                    if stream.unused_data or written + len(decoded) > expected:
                        raise Rejected("oversize_stream", "invalid")
                    if any(f > 4 for f in decoded[-written % row_size :: row_size]):
                        raise Rejected("invalid_filter", "invalid")
                    written += len(decoded)
                    consumed = min(len(while_chunk), 65536) - len(stream.unconsumed_tail)
                    if consumed == 0 and not decoded:
                        raise Rejected("stalled_stream", "invalid")
                    while_chunk = while_chunk[consumed:]
            elif name in {b"acTL", b"fcTL", b"fdAT"} or (65 <= name[0] <= 90 and name != b"PLTE"):
                break
            pos = end + 4
    except zlib.error as e:
        raise Rejected("unreadable_image", "invalid") from e
    raise Rejected("unreadable_image", "invalid")


def _permissions(info):
    # The final pair follows user-controlled metadata fields in pdfinfo's output.
    counts = re.findall(rb"^Pages:\s*(\d+)\s*$", info, re.MULTILINE)
    encryption = re.findall(rb"^Encrypted:\s*(yes|no)\b([^\r\n]*)", info, re.MULTILINE)
    if not counts or not encryption or int(counts[-1]) < 1:
        raise Rejected("unreadable_pdf", "invalid")
    flag, details = encryption[-1]

    def permitted(key):
        if flag == b"no":
            return True
        if match := re.search(rb"\b" + key + rb":(yes|no)\b", details):
            return match[1] == b"yes"
        return None

    return {
        "mime": "application/pdf",
        "pages": int(counts[-1]),
        "encrypted": flag == b"yes",
        "copyable": permitted(b"copy"),
        "printable": permitted(b"print"),
    }


def inspect_bytes(body, kind):
    """Check the received file itself. Server content type and extension are hints only."""
    if not 1 <= len(body) <= LIMIT:
        raise Rejected("too_large" if body else "empty", "invalid")
    if (
        body[:1024]
        .removeprefix(b"\xef\xbb\xbf")
        .lstrip()
        .lower()
        .startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script"))
    ):
        raise Rejected("html_document", "invalid")
    if kind == "image":
        from PIL import Image

        if info := _large_png(body):
            return info
        try:
            with Image.open(io.BytesIO(body), formats=tuple(_IMAGE)) as img:
                if img.width * img.height > DIRECT_PIXELS:
                    raise Rejected("too_many_pixels", "invalid")
                if img.format == "JPEG" and b"\xff\xd9" not in body[-8192:]:
                    raise Rejected("truncated_image", "invalid")
                if img.format == "BMP" and (
                    body[:2] != b"BM" or int.from_bytes(body[2:6], "little") != len(body)
                ):
                    raise Rejected("invalid_bitmap_size", "invalid")
                meta = {"width": img.width, "height": img.height, "mime": _IMAGE[img.format]}
                img.verify()
            # Header checks alone miss truncated JPEGs and corrupt first frames.
            with Image.open(io.BytesIO(body), formats=tuple(_IMAGE)) as image:
                image.load()
            return meta
        except (
            Image.DecompressionBombError,
            ValueError,
            KeyError,
            SyntaxError,
            EOFError,
            OSError,
        ) as e:
            raise Rejected("unreadable_image", "invalid") from e
    bom = body.startswith(b"\xef\xbb\xbf%PDF-")
    if kind != "pdf" or not (body.startswith(b"%PDF-") or bom):
        raise Rejected("invalid_pdf_structure", "invalid")
    if b"%%EOF" not in body[-4096:]:
        raise Rejected("missing_pdf_eof", "invalid")
    try:
        p = subprocess.run(
            ["pdfinfo", "-"],
            input=body,
            check=False,
            capture_output=True,
            timeout=16,
            env={"PATH": os.environ["PATH"], "LC_ALL": "C"},
        )
    except subprocess.TimeoutExpired as e:
        raise Rejected("pdf_timeout", "invalid") from e
    if p.returncode and b"Incorrect password" in p.stderr and not bom:
        return {
            "mime": "application/pdf",
            "pages": None,
            "encrypted": True,
            "copyable": None,
            "printable": None,
        }
    if p.returncode:
        raise Rejected("unreadable_pdf", "invalid")
    attrs = _permissions(p.stdout)
    if bom:
        attrs["validation"] = "pdf_bom"
    return attrs


def resolve_revision(repo, branch):
    """Read only the explicit public branch ref. Never use local Git credentials."""
    ref = "refs/heads/" + branch
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LANG": "C",
    }
    try:
        output = (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "credential.helper=",
                    "-c",
                    "http.followRedirects=false",
                    "ls-remote",
                    "--exit-code",
                    f"https://github.com/m5stack/{repo}.git",
                    ref,
                ],
                env=env,
                cwd="/",
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=25,
            )
            .decode("ascii")
            .strip()
        )
        commit, found = output.split("\t")
        if _REV.fullmatch(commit) and found == ref:
            return commit
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise Rejected("github_ref")


class Gate:
    """Limit simultaneous reads and space starts per origin, including retries."""

    def __init__(self):
        self.lock = threading.Lock()
        self.limit = threading.BoundedSemaphore(2)
        self.ready = 0

    @contextmanager
    def acquire(self):
        with self.limit:
            while True:
                with self.lock:
                    if self.ready == float("inf"):
                        raise Rejected("rate_limit")
                    delay = self.ready - time.monotonic()
                    if delay <= 0:
                        self.ready = time.monotonic() + 0.15
                        break
                time.sleep(delay)
            yield

    def backoff(self, value):
        delay = 30
        if value:
            if re.fullmatch("[0-9]+", value):
                delay = int(value) if len(value) <= 9 else float("inf")
            else:
                try:
                    delay = parsedate_to_datetime(value).timestamp() - time.time()
                except (OverflowError, TypeError, ValueError, OSError):
                    pass
        with self.lock:
            if delay > 300:
                # Do not keep an entire batch asleep for an extended outage.
                self.ready = float("inf")
            else:
                self.ready = max(self.ready, time.monotonic() + max(5, delay))


class Budget:
    def __init__(self, root, gib):
        self.root = root
        self.lock = threading.Lock()
        self.free = gib * 1024**3 - sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
        self.reserved = 0

    @contextmanager
    def reserve(self, amount=LIMIT):
        with self.lock:
            if (
                self.free - self.reserved < amount
                or shutil.disk_usage(self.root).free - self.reserved < amount + 1024**3
            ):
                raise Rejected("budget_exhausted")
            self.reserved += amount
        try:
            yield
        finally:
            with self.lock:
                self.reserved -= amount

    def account(self, change):
        with self.lock:
            self.free -= change


def _dir(folder):
    folder.mkdir(exist_ok=True, mode=0o700)
    require(
        folder.is_dir() and not folder.is_symlink() and not folder.stat().st_mode & 0o077,
        "Expected a private directory",
    )


def _write(path, data):
    tmp = path.with_suffix(".writing")
    tmp.unlink(missing_ok=True)
    with tmp.open("xb") as f:
        f.write(data)
    os.replace(tmp, path)


def _file(root, h):
    require(isinstance(h, str) and bool(_HASH.fullmatch(h)), "Invalid object digest")
    return root / "objects" / h[:2] / h


def read_object(root, h, limit=LIMIT):
    file = _file(root, h)
    data = read_local(root, file.relative_to(root).as_posix(), limit)
    require(sha(data) == h, "Media digest mismatch")
    return data


def _partial(part, note, ceiling=LIMIT):
    if not part.exists() or not note.exists():
        return None
    require(
        not part.is_symlink() and not note.is_symlink() and part.stat().st_nlink == 1, "Invalid partial"
    )
    data = json.loads(read_local(note.parent, note.name, 4096))
    n = part.stat().st_size
    if (
        0 < n < data["length"] <= ceiling
        and _ETAG.fullmatch(data["etag"])
        and n == data.get("offset")
        and data.get("sha256") == sha(read_local(part.parent, part.name, ceiling))
    ):
        return data
    return None


def _size(headers, ceiling=LIMIT):
    raw = headers.get("content-length", "")
    if raw:
        if not re.fullmatch(r"[0-9]{1,19}", raw):
            raise Rejected("invalid_length", "invalid")
        if not 1 <= int(raw) <= ceiling:
            raise Rejected("too_large" if int(raw) else "empty", "invalid")
    return int(raw) if raw else None


def _receive(response, part, note, prior, ceiling=LIMIT):
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise Rejected("encoded_response", "invalid")
    size = _size(response.headers, ceiling)
    etag = response.headers.get("etag", "")
    if response.status_code == 206:
        if not prior or etag != prior["etag"]:
            raise Rejected("invalid_range", "invalid")
        lo = prior["offset"]
        total = prior["length"]
        if (
            response.headers.get("content-range") != f"bytes {lo}-{total - 1}/{total}"
            or size != total - lo
        ):
            raise Rejected("invalid_range", "invalid")
        length = lo
        mode = "ab"
    else:
        part.unlink(missing_ok=True)
        note.unlink(missing_ok=True)
        length = 0
        total = size
        mode = "xb"
    md = hashlib.md5(usedforsecurity=False)
    deadline = time.monotonic() + 120
    try:
        with part.open(mode) as f:
            for chunk in response.iter_raw(65536):
                if time.monotonic() > deadline:
                    raise Rejected("stream_timeout", retry=True)
                length += len(chunk)
                if length > ceiling:
                    raise Rejected("too_large", "invalid")
                if total and length > total:
                    raise Rejected("invalid_length", "invalid")
                f.write(chunk)
                md.update(chunk)
        if not length or (total and length != total):
            raise Rejected("incomplete", "invalid", retry=True)
    except (httpx.HTTPError, Rejected):
        if total and 0 < length < total and _ETAG.fullmatch(etag):
            prefix = read_local(part.parent, part.name, ceiling)
            _write(
                note,
                encoded({"length": total, "etag": etag, "offset": len(prefix), "sha256": sha(prefix)}),
            )
        raise
    if (
        response.status_code == 200
        and (expected := response.headers.get("content-md5"))
        and base64.b64encode(md.digest()).decode() != expected
    ):
        raise Rejected("transport_checksum", "invalid", retry=True)
    body = read_local(part.parent, part.name, ceiling)
    # A resumed object should agree with its original strong validator. OSS
    # advertises single-part object MD5s as quoted hex ETags.
    if (
        response.status_code == 206
        and urlsplit(str(response.url)).hostname
        in {"m5stack.oss-cn-shenzhen.aliyuncs.com", "m5stack-doc.oss-cn-shenzhen.aliyuncs.com"}
        and re.fullmatch('"[A-Fa-f0-9]{32}"', etag)
        and hashlib.md5(body, usedforsecurity=False).hexdigest() != etag[1:-1].lower()
    ):
        raise Rejected("transport_checksum", "invalid", retry=True)
    return body


def _download(client, gate, url, part, note, ceiling=LIMIT):
    prior = _partial(part, note, ceiling)
    headers = {"Accept-Encoding": "identity", "User-Agent": "M5StackKnowledgeMedia/1.0"}
    if prior:
        headers.update({"If-Range": prior["etag"], "Range": f"bytes={prior['offset']}-"})
    try:
        with gate.acquire(), client.stream("GET", url, headers=headers) as response:
            n = response.status_code
            if n == 429 or (n == 503 and "retry-after" in response.headers):
                gate.backoff(response.headers.get("retry-after"))
                raise Rejected("rate_limit", retry=True)
            if n == 416 and prior:
                part.unlink(missing_ok=True)
                note.unlink(missing_ok=True)
                raise Rejected("range_expired", retry=True)
            if n not in (200, 206):
                raise Rejected(f"http_{n}", retry=n in (408, 500, 502, 503, 504))
            return _receive(response, part, note, prior, ceiling)
    except httpx.HTTPError as e:
        cause = e
        while cause:
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise Rejected("tls_verification", "blocked") from e
            cause = cause.__cause__
        raise Rejected("transport", retry=True) from e


def _metadata(url, revision, attrs, h, n, fetched, ref):
    """Construct an exact public shape even when a private cache is reused."""
    require(
        isinstance(fetched, str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", fetched)
        and datetime.fromisoformat(fetched).tzinfo == UTC,
        "Invalid collection date",
    )
    meta = {**attrs, "status": "ok", "sha256": h, "size_bytes": n, "fetched_utc": fetched}
    if url.startswith("/"):
        require(ref == revision, "Wrong local Git object version")
        meta["resolved_rev"] = ref
    elif github_target(url):
        require(isinstance(ref, str) and _REV.fullmatch(ref), "Unresolved public Git version")
        meta["resolved_rev"] = ref
    else:
        require(not ref, "Unexpected version")
    return meta


class Fetch:
    def __init__(self, root, revision, docs, gib, review_oversize=False):
        self.root = root
        self.ceiling = REVIEW_LIMIT if review_oversize else LIMIT
        self.revision = revision
        self.docs = docs
        self.state = root / ".media-cache"
        _dir(self.state)
        _dir(root / "objects")
        self.budget = Budget(root, gib)
        self.lock = threading.Lock()
        self.gates = {}
        self.pins = {}
        self.transport = threading.local()
        self.clients = []

    def close(self):
        for c in self.clients:
            c.close()

    def client(self):
        if not hasattr(self.transport, "client"):
            self.transport.client = httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(20, connect=10),
                limits=httpx.Limits(max_connections=3),
            )
            self.clients.append(self.transport.client)
        c = self.transport.client
        c.cookies.clear()
        return c

    def pin(self, target):
        key = target["repo"], target["branch"]
        with self.lock:
            if key not in self.pins:
                filename = self.state / (sha("/".join(key).encode()) + ".revision")
                if filename.exists():
                    rev = read_local(self.state, filename.name, 64).decode()
                    require(bool(_REV.fullmatch(rev)), "Invalid saved Git revision")
                else:
                    rev = resolve_revision(*key)
                    _write(filename, rev.encode())
                self.pins[key] = rev
            return self.pins[key]

    def obtain(self, url, cache):
        ref = ""
        if url.startswith("/"):
            if not self.docs:
                raise Rejected("missing_docs")
            try:
                return read_git(self.docs, self.revision, "static" + unquote(url), LIMIT), self.revision
            except (HTTPException, OSError, ValueError, subprocess.SubprocessError) as e:
                raise Rejected("git_original") from e
        if target := github_target(url):
            ref = self.pin(target)
            url = f"https://raw.githubusercontent.com/m5stack/{target['repo']}/{ref}/{target['file']}"
        with self.lock:
            gate = self.gates.setdefault(urlsplit(url).hostname, Gate())
        part = cache.with_suffix(".part")
        note = cache.with_suffix(".resume")
        for p in (part, note):
            require(not p.is_symlink(), "Invalid partial file")
        last = part.stat().st_size if part.exists() else 0
        try:
            for n in range(3):
                try:
                    data = _download(self.client(), gate, url, part, note, self.ceiling)
                    part.unlink(missing_ok=True)
                    note.unlink(missing_ok=True)
                    return data, ref
                except Rejected as e:
                    if e.status == "invalid" and e.reason != "incomplete":
                        part.unlink(missing_ok=True)
                        note.unlink(missing_ok=True)
                    if n == 2 or not e.retry:
                        raise
                    time.sleep(1 + 2 * n)
        finally:
            self.budget.account((part.stat().st_size if part.exists() else 0) - last)

    def store(self, root, body, h):
        path = _file(root, h)
        with self.lock:
            _dir(path.parent)
            if path.exists():
                read_object(root, h, self.ceiling)
            else:
                _write(path, body)
                self.budget.account(len(body))

    def review(self, key, body, reason, fetched=None):
        """Isolate recognizable binaries only. Never archive HTML or error pages."""
        if not (
            body.startswith(
                (
                    b"\x89PNG\r\n\x1a\n",
                    b"\xff\xd8\xff",
                    b"GIF87a",
                    b"GIF89a",
                    b"RIFF",
                    b"BM",
                    b"PK\x03\x04",
                    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
                )
            )
            or (b"%PDF-" in body[:1024] and b"<" not in body.split(b"%PDF-", 1)[0])
        ):
            return
        h = sha(body)
        folder = self.root / ".review"
        for d in (folder, folder / "objects", folder / "items"):
            _dir(d)
        info = {
            "source_key": key,
            "sha256": h,
            "size_bytes": len(body),
            "reason": reason,
            "fetched_utc": fetched or datetime.now(UTC).replace(microsecond=0).isoformat(),
        }
        if body.startswith(b"\x89PNG\r\n\x1a\n") and len(body) >= 24:
            info["header_width"] = int.from_bytes(body[16:20], "big")
            info["header_height"] = int.from_bytes(body[20:24], "big")
        with self.budget.reserve(len(body)):
            self.store(folder, body, h)
        _write(folder / "items" / (key + ".json"), encoded(info))

    def one(self, row):
        url = row["url"]
        locator = address(url, row["path"])
        require(
            locator and locator["url"] == url and locator["kind"] == row["kind"], "Unapproved address"
        )
        key = sha((self.revision + "\0" + url).encode())
        receipt = self.state / (key + ".json")
        if receipt.exists():
            prior = json.loads(read_local(self.state, receipt.name, 4096))
            require(prior["key"] == key, "Wrong media receipt")
            saved = prior["object"]
            body = read_object(self.root, saved["sha256"])
            require(len(body) == saved["size_bytes"], "Wrong cached length")
            attrs = inspect_bytes(body, row["kind"])
            ref = saved.get("resolved_rev", "")
            if target := github_target(url):
                name = sha((target["repo"] + "/" + target["branch"]).encode()) + ".revision"
                require(read_local(self.state, name, 64).decode() == ref, "Wrong cached revision")
            meta = _metadata(
                url, self.revision, attrs, saved["sha256"], len(body), saved["fetched_utc"], ref
            )
            if saved != meta:
                _write(receipt, encoded({"key": key, "object": meta}))
            if attrs.get("validation"):
                self.review(key, body, attrs["validation"], saved["fetched_utc"])
            return url, meta
        try:
            with self.budget.reserve(self.ceiling):
                body, ref = self.obtain(url, receipt)
                try:
                    attrs = inspect_bytes(body, row["kind"])
                except Rejected as e:
                    self.review(key, body, e.reason)
                    raise
                if attrs.get("validation"):
                    self.review(key, body, attrs["validation"])
                h = sha(body)
                self.store(self.root, body, h)
                fetched = datetime.now(UTC).replace(microsecond=0).isoformat()
                meta = _metadata(url, self.revision, attrs, h, len(body), fetched, ref)
                _write(receipt, encoded({"key": key, "object": meta}))
                return url, meta
        except Rejected as exc:
            return url, {"status": exc.status, "reason": exc.reason}


def fetch(args, data):
    indexed = {row["url"]: row for row in data["entries"] if row["status"] == "pending"}
    kinds = {row["kind"] for row in indexed.values()}
    if "pdf" in kinds:
        require(shutil.which("pdfinfo"), "Install Poppler to fetch PDFs")
    if "image" in kinds:
        from PIL import Image

        require(Image, "Install Pillow to fetch images")
    source = Fetch(args.out, data["source_rev"], args.docs, args.gib, args.review_oversize)
    answers = {}
    counts = Counter()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            tasks = [pool.submit(source.one, item) for item in indexed.values()]
            for job in as_completed(tasks):
                url, outcome = job.result()
                answers[url] = outcome
                counts[outcome.get("reason", outcome["status"])] += 1
                if len(answers) % 100 == 0 or len(answers) == len(tasks):
                    print(
                        json.dumps({"received": len(answers), "total": len(tasks), "statuses": counts}),
                        flush=True,
                    )
    finally:
        source.close()
    rows = [row | answers.get(row["url"], {}) for row in data["entries"]]
    return data | {"entries": rows}


def verify(root, data, manifest):
    expected = data["entries"]
    received = manifest["entries"]
    require(
        len(expected) == len(received) and manifest | {"entries": expected} == data,
        "Manifest base mismatch",
    )
    seen = {}
    links = {}
    for row, source in zip(received, expected, strict=True):
        if source["status"] == "blocked":
            require(row == source, "Blocked reference was changed")
            continue
        url = source["url"]
        if row["status"] != "ok":
            actual = {"status": row["status"], "reason": row.get("reason")}
            require(
                row["status"] in {"invalid", "blocked", "unavailable"}
                and isinstance(actual["reason"], str)
                and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", actual["reason"])
                and row == source | actual,
                "Invalid unavailable record",
            )
            require(links.setdefault(url, actual) == actual, "Conflicting URL bindings")
            continue
        h = row["sha256"]
        if h not in seen:
            body = read_object(root, h)
            seen[h] = inspect_bytes(body, row["kind"]) | {"size_bytes": len(body)}
        attrs = seen[h]
        actual = _metadata(
            url,
            data["source_rev"],
            attrs,
            h,
            attrs["size_bytes"],
            row.get("fetched_utc"),
            row.get("resolved_rev", ""),
        )
        # JSON booleans and integers must remain distinct, e.g. copyable=true vs 1.
        require(encoded(row) == encoded(source | actual), "Source binding or object metadata mismatch")
        require(links.setdefault(url, actual) == actual, "Conflicting URL bindings")
        require((attrs["mime"] == "application/pdf") == (row["kind"] == "pdf"), "Media kind mismatch")
    return len(seen)


def _sidecar(root, name, digest):
    require(
        read_local(root, name + ".sha256", 128) == f"{digest}  {name}\n".encode(),
        "File digest mismatch",
    )


def run(args):
    root = args.out
    _dir(root)
    data = inventory(args.bundle, args.products)
    digest = sha(encoded(data))
    require(
        args.expect == digest and sha(read_local(root, "inventory.json", INVENTORY_LIMIT)) == digest,
        "Inventory changed or unapproved",
    )
    _sidecar(root, "inventory.json", digest)
    if args.action == "fetch":
        require(args.manifest_sha256 is None, "Manifest digest only applies to verify")
        report = fetch(args, data)
        tag = dump(root, "manifest.json", report)
        summary = {"manifest_sha256": tag, "inventory_sha256": digest, **describe(report)}
        dump(root, "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    else:
        content = read_local(root, "manifest.json", INVENTORY_LIMIT)
        tag = sha(content)
        _sidecar(root, "manifest.json", tag)
        require(args.manifest_sha256 in (None, tag), "Unexpected manifest digest")
        report = json.loads(content)
        require(encoded(report) == content, "Manifest is not canonical")
        count = verify(root, data, report)
        summary = {"manifest_sha256": tag, "inventory_sha256": digest, **describe(report)}
        summary_bytes = encoded(summary)
        _sidecar(root, "summary.json", sha(summary_bytes))
        require(read_local(root, "summary.json", INVENTORY_LIMIT) == summary_bytes, "Bad summary")
        print(
            json.dumps({"verified_objects": count, "manifest_sha256": tag, "inventory_sha256": digest})
        )
