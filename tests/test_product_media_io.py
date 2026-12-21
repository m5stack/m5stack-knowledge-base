"""Offline tests for bounded transport, document permissions and cache verification."""

import json
import struct
import zlib
from types import SimpleNamespace

import httpx
import pytest

from ops import product_media as media
from ops import product_media_io as transport

URL = "https://static-cdn.m5stack.com/resource/docs/example.pdf"
PDF = b"%PDF-1.7\nmock\n%%EOF"
REV = "a" * 40


def _source(tmp_path):
    return transport.Fetch(tmp_path, REV, None, 1)


def _client(fn):
    return httpx.Client(transport=httpx.MockTransport(fn), trust_env=False, follow_redirects=False)


def _response(status, body=b"", **headers):
    return httpx.Response(status, stream=httpx.ByteStream(body), headers=headers)


def _read(client, folder):
    return transport._download(
        client, transport.Gate(), URL, folder / "body.part", folder / "body.resume"
    )


@pytest.mark.parametrize("resume_ok", (True, False))
def test_resume_only_known_length_and_intact_strong_prefix(tmp_path, resume_ok):
    requests = []
    body = b"abcdef"

    def handle(request):
        requests.append(request)
        assert request.headers["accept-encoding"] == "identity"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if len(requests) == 1:
            return _response(200, body[:3], **{"Content-Length": "6", "ETag": '"tag"'})
        if resume_ok:
            assert request.headers["range"] == "bytes=3-" and request.headers["if-range"] == '"tag"'
            return _response(
                206,
                body[3:],
                **{"Content-Length": "3", "ETag": '"tag"', "Content-Range": "bytes 3-5/6"},
            )
        assert "range" not in request.headers
        return _response(200, body, **{"Content-Length": "6", "ETag": '"tag"'})

    with _client(handle) as client:
        with pytest.raises(transport.Rejected, match="incomplete"):
            _read(client, tmp_path)
        if not resume_ok:
            (tmp_path / "body.part").write_bytes(b"xyz")
        assert _read(client, tmp_path) == body
    assert len(requests) == 2


@pytest.mark.parametrize(
    "status,body,headers,reason",
    (
        (403, b"", {}, "http_403"),
        (302, b"", {"Location": "https://not-approved.invalid/"}, "http_302"),
        (429, b"", {"Retry-After": "86400"}, "rate_limit"),
        (206, b"abc", {}, "invalid_range"),
        (200, b"abc", {"Content-Encoding": "gzip"}, "encoded_response"),
        (200, b"abc", {"Content-Length": str(transport.LIMIT + 1)}, "too_large"),
        (200, b"abc", {"Content-Length": "0"}, "empty"),
        (200, b"abc", {"Content-Length": "bad"}, "invalid_length"),
        (200, b"abc", {"Content-MD5": "incorrect"}, "transport_checksum"),
    ),
)
def test_response_must_be_direct_bounded_and_valid(tmp_path, status, body, headers, reason):
    with (
        _client(lambda request: _response(status, body, **headers)) as c,
        pytest.raises(transport.Rejected, match=reason),
    ):
        _read(c, tmp_path)


def test_very_long_retry_after_defers_host_without_sending():
    gate = transport.Gate()
    gate.backoff("86400")
    with pytest.raises(transport.Rejected, match="rate_limit"), gate.acquire():
        pytest.fail("unexpected additional request")


def test_github_fetch_pins_and_preserves_source(monkeypatch, tmp_path):
    source = _source(tmp_path)
    calls = []

    def pin(repo, branch):
        calls.append((repo, branch))
        return "b" * 40

    monkeypatch.setattr(transport, "resolve_revision", pin)
    bodies = []

    def handle(request):
        bodies.append(str(request.url))
        return _response(200, PDF)

    with _client(handle) as client:
        monkeypatch.setattr(source, "client", lambda: client)
        for _ in range(2):
            assert source.obtain(media.RAW_GITHUB, tmp_path / "saved.json") == (PDF, "b" * 40)
    assert calls == [("M5Unit-PbHub", "main")]
    assert bodies == [media.RAW_GITHUB.replace("/main/", "/" + "b" * 40 + "/")] * 2


def test_source_does_not_follow_a_redirect_or_retry_forbidden(tmp_path, monkeypatch):
    source = _source(tmp_path)
    requests = []

    def handle(request):
        requests.append(request)
        return _response(403, b"private")

    with _client(handle) as client:
        monkeypatch.setattr(source, "client", lambda: client)
        url, info = source.one({"url": URL, "path": "static/zh_CN/core/A.md", "kind": "pdf"})
    assert info == {"status": "unavailable", "reason": "http_403"} and url == URL
    assert len(requests) == 1
    assert not any((tmp_path / "objects").rglob("*"))
    assert not (tmp_path / ".review").exists()
    with pytest.raises(ValueError, match="Unapproved address"):
        source.one(
            {
                "url": "https://not-approved.invalid/private.pdf",
                "path": "static/zh_CN/core/A.md",
                "kind": "pdf",
            }
        )


def _poppler(monkeypatch, stdout=b"", stderr=b"", code=0):
    monkeypatch.setattr(transport.shutil, "which", lambda name: name)

    def info(args, **kw):
        assert args == ["pdfinfo", "-"] and kw["input"] == PDF and kw["timeout"] > 0
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=code)

    monkeypatch.setattr(transport.subprocess, "run", info)


def test_restricted_pdf_metadata_only_and_unknown_permission(monkeypatch):
    _poppler(
        monkeypatch, b"Title: spec\nEncrypted: no\nPages: 42\nEncrypted: yes (print:yes copy:no)\n"
    )
    info = transport.inspect_bytes(PDF, "pdf")
    assert info == {
        "mime": "application/pdf",
        "pages": 42,
        "encrypted": True,
        "printable": True,
        "copyable": False,
    }
    _poppler(monkeypatch, b"Pages: 4\nEncrypted: yes\n")
    assert transport.inspect_bytes(PDF, "pdf")["copyable"] is None
    _poppler(monkeypatch, stderr=b"Command Line Error: Incorrect password", code=1)
    info = transport.inspect_bytes(PDF, "pdf")
    assert info["pages"] is None and info["copyable"] is None and info["encrypted"]


@pytest.mark.parametrize(
    "body,reason",
    (
        (b"", "empty"),
        (b"<html>service</html>", "html_document"),
        (b"\xef\xbb\xbf <!DOCTYPE HTML>\n", "html_document"),
        (b"ok", "invalid_pdf_structure"),
        (b"%PDF-1.7\n", "missing_pdf_eof"),
    ),
)
def test_invalid_pdf_and_html_fallback(body, reason):
    with pytest.raises(transport.Rejected, match=reason):
        transport.inspect_bytes(body, "pdf")


def _png(row):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = struct.pack(">2I5B", 2, 2, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row))
        + chunk(b"IEND", b"")
    )


def test_streamed_png_validation_and_isolation(monkeypatch, tmp_path):
    monkeypatch.setattr(transport, "DIRECT_PIXELS", 1)
    body = _png(b"\x00" * 14)
    info = transport._large_png(body)
    assert info == {"width": 2, "height": 2, "mime": "image/png", "validation": "streamed_png"}
    for broken in (body[:-1], _png(b"\x05" * 14), _png(b"\x00" * 15), _png(b"\x00" * 13)):
        with pytest.raises(transport.Rejected):
            transport._large_png(broken)
    source = _source(tmp_path)
    key = "1" * 64
    source.review(key, b"<html>error</html>", "html_document")
    assert not (tmp_path / ".review").exists()
    source.review(key, body, "streamed_png")
    assert transport.read_object(tmp_path / ".review", media.sha(body)) == body
    assert not any((tmp_path / "objects").rglob("*"))


def test_real_png_if_pillow_installed():
    pytest.importorskip("PIL.Image")
    assert transport.inspect_bytes(_png(b"\x00" * 14), "image") == {
        "width": 2,
        "height": 2,
        "mime": "image/png",
    }
    with pytest.raises(transport.Rejected):
        transport.inspect_bytes(b"corrupt", "image")


def test_bound_cache_deduplication_summary_and_reverification(tmp_path, monkeypatch):
    _poppler(monkeypatch, b"Pages: 7\nEncrypted: no\n")
    text = f"# A\n## 数据手册\n[one]({URL})\n[two]({URL})\n[three]({URL.replace('example', 'second')})"
    page = SimpleNamespace(
        path="static/zh_CN/core/A.md",
        product="A",
        series="Core",
        sku="K1",
        sha256=media.sha(text.encode()),
    )
    data = {
        "format": media.FORMAT,
        "source_rev": REV,
        "products_sha256": "0" * 64,
        "entries": list(media.extract(page, REV, text)),
    }
    monkeypatch.setattr(transport, "inventory", lambda *args: data)
    calls = []

    def obtain(self, url, receipt):
        calls.append(url)
        return PDF, ""

    monkeypatch.setattr(transport.Fetch, "obtain", obtain)
    args = SimpleNamespace(
        action="fetch",
        out=tmp_path,
        bundle=tmp_path,
        products=None,
        docs=None,
        gib=1,
        workers=2,
        review_oversize=False,
        expect="wrong",
        manifest_sha256=None,
    )
    expected = media.dump(tmp_path, "inventory.json", data)
    with pytest.raises(ValueError, match="Inventory changed"):
        transport.run(args)
    assert not calls
    args.expect = expected
    transport.run(args)
    assert len(calls) == 2
    raw = (tmp_path / "manifest.json").read_bytes()
    summary = json.loads((tmp_path / "summary.json").read_bytes())
    assert summary["total"] == 3 and summary["unique_urls"] == 2 and summary["unique_objects"] == 1
    assert summary["object_bytes"] == len(PDF)
    assert summary["by_mime"]["application/pdf"]["max_pages"] == 7
    assert summary["pdf"]["copyable"]["true"]["unique_urls"] == 2
    assert summary["by_role"]["datasheet"]["bytes"] == 3 * len(PDF)
    receipt = next((tmp_path / ".media-cache").glob("*.json"))
    cache = json.loads(receipt.read_bytes())
    cache["object"]["fake"] = "never published"
    receipt.write_bytes(media.encoded(cache))
    transport.run(args)
    assert len(calls) == 2 and (tmp_path / "manifest.json").read_bytes() == raw
    args.action = "verify"
    args.manifest_sha256 = media.sha(raw)
    transport.run(args)
    for key, value in (
        ("line", 1),
        ("copyable", 1),
        ("sha256", "0" * 64),
        ("pages", 1),
        ("mime", "text/html"),
        ("unexpected", None),
    ):
        report = json.loads(raw)
        report["entries"][0][key] = value
        with pytest.raises((ValueError, OSError)):
            transport.verify(tmp_path, data, report)
    args.manifest_sha256 = "0" * 64
    with pytest.raises(ValueError, match="Unexpected manifest digest"):
        transport.run(args)
    args.manifest_sha256 = media.sha(raw)
    transport._file(tmp_path, media.sha(PDF)).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="Media digest mismatch"):
        transport.run(args)


def test_oversize_review_never_declares_success(tmp_path, monkeypatch):
    # Simulate an oversized binary with a small cap. The ordinary import remains closed.
    monkeypatch.setattr(transport, "LIMIT", 10)
    source = transport.Fetch(tmp_path, REV, None, 1, review_oversize=True)
    assert source.ceiling > transport.LIMIT
    monkeypatch.setattr(source, "obtain", lambda url, receipt: (PDF, ""))
    _, outcome = source.one({"url": URL, "path": "static/zh_CN/core/A.md", "kind": "pdf"})
    assert outcome == {"status": "invalid", "reason": "too_large"}
    assert not any((tmp_path / "objects").rglob("*"))
    assert transport.read_object(tmp_path / ".review", media.sha(PDF), source.ceiling) == PDF
    record = json.loads(next((tmp_path / ".review" / "items").glob("*.json")).read_bytes())
    assert record["reason"] == "too_large" and record["sha256"] == media.sha(PDF)


def test_budget_and_symlink_fail_before_network(tmp_path, monkeypatch):
    source = transport.Fetch(tmp_path, REV, None, 0)
    monkeypatch.setattr(source, "obtain", lambda *args: pytest.fail("network must not run"))
    _, outcome = source.one({"url": URL, "path": "static/zh_CN/core/A.md", "kind": "pdf"})
    assert outcome == {"status": "unavailable", "reason": "budget_exhausted"}
    part, note = tmp_path / "body.part", tmp_path / "body.resume"
    note.write_bytes(b"{}")
    part.symlink_to(note)
    with pytest.raises(ValueError, match="Invalid partial"):
        transport._partial(part, note)


def test_accept_only_exact_bom_before_verified_pdf(monkeypatch):
    def reader(args, **kw):
        assert args == ["pdfinfo", "-"] and kw["input"] == b"\xef\xbb\xbf" + PDF
        return SimpleNamespace(returncode=0, stdout=b"Pages: 19\nEncrypted: no\n", stderr=b"")

    monkeypatch.setattr(transport.subprocess, "run", reader)
    assert transport.inspect_bytes(b"\xef\xbb\xbf" + PDF, "pdf")["validation"] == "pdf_bom"
    for bad in (b" " + PDF, b"\xef\xbb\xbf " + PDF, b"wrong" + PDF, PDF + b"\0" * 4100):
        with pytest.raises(transport.Rejected):
            transport.inspect_bytes(bad, "pdf")


def test_bitmap_signature_length_and_gif_frames():
    import io

    from ops.product_media_gif import gif_metadata

    pillow = pytest.importorskip("PIL.Image")
    frame = pillow.new("RGB", (5, 5), "blue")
    f = io.BytesIO()
    frame.save(f, "BMP")
    bmp = f.getvalue()
    assert transport.inspect_bytes(bmp, "image")["mime"] == "image/bmp"
    with pytest.raises(transport.Rejected, match="invalid_bitmap_size"):
        transport.inspect_bytes(bmp + b"trailing", "image")
    f = io.BytesIO()
    frame.save(
        f,
        "GIF",
        save_all=True,
        append_images=[pillow.new("RGB", (5, 5), "green")],
        duration=100,
        loop=0,
    )
    body = f.getvalue()
    info = gif_metadata(body)
    assert info["frames"] == 2 and info["total_pixels"] == info["encoded_pixels"] == 50
    assert info["duration_ms"] == 200 and not info["auto_preview"]
    with pytest.raises(ValueError, match="trailer"):
        gif_metadata(body[:-1])


def test_gif_package_rechecks_parent_binding_and_bytes(tmp_path, monkeypatch):
    from ops import product_media_gif as gif

    src = media.address(URL.replace("example.pdf", "large.gif"), "static/zh_CN/core/A.md") | {
        "path": "static/zh_CN/core/A.md",
        "role": "gallery",
        "sha256": None,
        "size_bytes": None,
        "mime": None,
    }
    parent = {"format": media.FORMAT, "source_rev": REV, "products_sha256": "1" * 64, "entries": [src]}
    monkeypatch.setattr(gif, "inventory", lambda path: parent)
    monkeypatch.setattr(gif, "LIMIT", 5)
    monkeypatch.setattr(
        gif, "gif_metadata", lambda body: {"mime": "image/gif", "frames": 2, "auto_preview": False}
    )
    media.dump(tmp_path, "inventory.json", parent)
    original = parent | {"entries": [src | {"status": "invalid", "reason": "too_large"}]}
    expected = media.dump(tmp_path, "manifest.json", original)
    key = media.sha((REV + "\0" + src["url"]).encode())
    body = b"GIF89abench"
    source = _source(tmp_path)
    source.review(key, body, "too_large")
    out = tmp_path / "restricted"
    with pytest.raises(ValueError, match="parent manifest"):
        gif.package(tmp_path, tmp_path, out, "0" * 64)
    summary = gif.package(tmp_path, tmp_path, out, expected)
    assert summary["unique_objects"] == 1
    assert summary == gif.package(tmp_path, tmp_path, out, expected, True)
    with pytest.raises(ValueError, match="restricted manifest digest"):
        gif.package(tmp_path, tmp_path, out, expected, True, "0" * 64)
    transport._file(out, media.sha(body)).write_bytes(b"replaced")
    with pytest.raises(ValueError, match="Media digest mismatch"):
        gif.package(tmp_path, tmp_path, out, expected, True)
