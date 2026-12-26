"""Offline PDF reader journeys. Run with python -m tests.web.pdf_pages [--browser chromium]."""

from __future__ import annotations

import argparse
import hashlib
import io
import mimetypes
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

from tests.web.usability import ORIGIN, STATIC, button

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
ORIGINAL = b"%PDF-1.7\n% offline download fixture only\n%%EOF\n"
PAGES = ["Cover", "", "Pin map\nSENSOR REFERENCE 3.3 V", "🙂" * 8000 + "\nContinuation", "Appendix"]
COLLECTION = "datasheets"
PIN = {
    "collection": COLLECTION,
    "asset_id": "a_manual",
    "doc_id": "d_guide",
    "filename": "Panel-Controller-v2.pdf",
    "revision": 7,
    "sha256": hashlib.sha256(ORIGINAL).hexdigest(),
    "source_rev": "a" * 40,
    "product": "Demo Panel",
    "sku": "K999",
    "links": {"original": "/api/v1/files/a_manual/original"},
}
MEDIA = {"method": "mixed", "pages": len(PAGES), "ocr_pages": [3], "role": "datasheet"}
PREVIEW = {"format": "webp", "pages": len(PAGES), "max_edge": 2304}
FILE = {
    **PIN,
    "source": "product-media",
    "ext": "pdf",
    "mime": "application/pdf",
    "kind": "datasheet",
    "role": "component",
    "current_revision": 7,
    "parse_status": "ready",
    "size_bytes": len(ORIGINAL),
    "availability": "available",
    "media": MEDIA,
    "pdf_preview": PREVIEW,
}
DETAIL = "/api/v1/files/a_manual"
SHEETS = DETAIL + "/pdf-pages/"
TEXT = "/api/v1/docs/d_guide/revisions/7/text"


def text(n, offset=None):
    prefix = "".join(value + "\n" for value in PAGES[: n - 1])
    source = PAGES[n - 1]
    start = int(offset) if offset is not None else len(prefix)
    part = source[start - len(prefix) :][:8000]
    end = len(prefix) + len(source)
    before = (prefix + source)[:start]
    first = before.count("\n") + 1
    return {
        "citation": {
            **PIN,
            "line_start": first,
            "line_end": first + part.count("\n"),
            "page": n,
            "pages": len(PAGES),
            "extraction": "ocr" if n == 3 else "text",
            "parser_version": "fixture",
        },
        "text": part,
        "offset": start,
        "total": len("\n".join(PAGES)),
        "page_end_offset": end,
        "next_offset": start + len(part) if start + len(part) < end else None,
    }


@lru_cache
def raster(n):
    # Independent dimensions make accidental reuse of a previous image visible.
    width, height = (1260, 1800) if n % 2 else (1800, 1260)
    image = Image.new("RGB", (width + n % 10, height), "white")
    ink = ImageDraw.Draw(image)
    ink.rectangle((0, 0, width, 190), fill="#0064c2")
    ink.text((80, 57), f"Demo Panel    /    page {n}", fill="white", font_size=74)
    for i in range(1, 6):
        y = 130 + i * 155
        ink.rectangle((80, y, width - 80, y + 110), outline="#777777", width=2)
        ink.text(
            (110, y + 30), f"CH {i}      SENSOR REFERENCE      3.3 V", fill="#333333", font_size=48
        )
    buffer = io.BytesIO()
    image.save(buffer, format="WEBP", lossless=True)
    return image.size, buffer.getvalue()


class Site:
    """Fulfil the application, API and all resources without an HTTP listener."""

    def __init__(self, page):
        self.file = FILE
        self.scopes = ["search", "text.read", "files.read"]
        self.files = [COLLECTION]
        self.citation = text(3)["citation"]
        self.block = None
        self.calls = []
        self.errors = []
        self.headers = {}
        self.payload = None
        self.status = 200
        page.context.route("**/*", self.route)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.add_init_script("""
            window.pageUrls = new Set();
            window.violations = [];
            window.urlsCreated = 0;
            addEventListener('securitypolicyviolation', e => violations.push(e.violatedDirective));
            const create = URL.createObjectURL, revoke = URL.revokeObjectURL;
            URL.createObjectURL = blob => {
              const url = create.call(URL, blob);
              if (blob.type === 'image/webp') { pageUrls.add(url); urlsCreated++; }
              return url;
            };
            URL.revokeObjectURL = url => { pageUrls.delete(url); revoke.call(URL, url); };
            const decode = HTMLImageElement.prototype.decode;
            HTMLImageElement.prototype.decode = async function() {
              await decode.call(this);
              if (pageUrls.has(this.src) && window.holdDecode) {
                await new Promise(resolve => { window.resume = resolve; });
              }
            };
        """)

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if request.url.startswith(f"blob:{ORIGIN}/"):
            return route.continue_()  # WebKit also intercepts local browser-managed Blob URLs.
        if not request.url.startswith(ORIGIN + "/"):
            self.errors.append("External request")
            return route.abort()
        if path == "/" or path.startswith("/static/"):
            file = STATIC / ("index.html" if path == "/" else Path(path).name)
            return route.fulfill(
                body=file.read_bytes(),
                content_type=mimetypes.guess_type(file)[0],
                headers={"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"},
            )
        assert request.headers["x-kb-request"] == "web"
        assert request.method == ("POST" if path == "/api/v1/search" else "GET")
        self.calls.append(path)
        if path == "/api/v1/me":
            return route.fulfill(
                json={
                    "name": "测试读者",
                    "scopes": self.scopes,
                    "search_collections": [COLLECTION],
                    "text_collections": [COLLECTION],
                    "files_collections": self.files,
                    "write_collections": [],
                    "write_docs": [],
                    "write_prefixes": [],
                }
            )
        if path == "/api/v1/files":
            return route.fulfill(json={"directories": [], "results": [self.file]})
        if path == "/api/v1/search":
            item = {"type": "passage", "citation": self.citation, "snippet": PAGES[2]}
            if self.block:
                item["pdf_block"] = self.block
            return route.fulfill(json={"outcome": "found", "results": [item], "total": 1})
        if path == DETAIL:
            assert not url.query
            return route.fulfill(json=self.file)
        if path == TEXT:
            query = parse_qs(url.query)
            assert query["limit"] == ["8000"] and query["asset_id"] == [PIN["asset_id"]]
            part = text(int(query["page"][0]), query.get("offset", [None])[0])
            if self.block and part["citation"]["page"] == 3:
                part["pdf_block"] = self.block
            return route.fulfill(json=part)
        if path == DETAIL + "/original":
            assert not url.query
            return route.fulfill(body=ORIGINAL, content_type="application/octet-stream")
        if path.startswith(SHEETS):
            n = int(path.removeprefix(SHEETS))
            assert 1 <= n <= self.file["media"]["pages"] and path == f"{SHEETS}{n}"
            assert parse_qs(url.query, keep_blank_values=True) == {
                "revision": ["7"],
                "sha256": [PIN["sha256"]],
            }
            return self.reply(route, n)
        self.errors.append(f"Unexpected API {path}")
        route.abort()

    def reply(self, route, n):
        if self.status >= 400:
            return route.fulfill(status=self.status, json={"detail": "PRIVATE ERROR"})
        (width, height), image = raster(n)
        data = self.payload if self.payload is not None else image
        headers = {
            "Content-Type": "image/webp",
            "Content-Length": str(len(data)),
            "X-Page-SHA256": hashlib.sha256(data).hexdigest(),
            "X-Original-SHA256": PIN["sha256"],
            "X-Revision": "7",
            "X-PDF-Page": str(n),
            "X-PDF-Pages": str(self.file["media"]["pages"]),
            "X-Page-Width": str(width),
            "X-Page-Height": str(height),
            **self.headers,
        }
        route.fulfill(status=self.status, headers={k: v for k, v in headers.items() if v}, body=data)


def search(page):
    page.goto(ORIGIN + "/")
    q = page.get_by_role("searchbox")
    q.fill("Demo Panel 传感器基准电压在哪一页")
    q.press("Enter")
    button(page, "读第 3 页").press("Enter")
    panel = page.locator("dialog.pdf-reader")
    expect(panel.locator(".marked").last).to_contain_text("SENSOR REFERENCE")
    return panel


def detail(page):
    page.goto(ORIGIN + "/#file/a_manual")
    panel = page.get_by_role("dialog", name="原件详情")
    expect(panel.locator(".info")).to_be_visible()
    return panel


def sheet(panel, n):
    img = panel.locator(".pdf-sheet img")
    expect(img).to_be_visible()
    expect(img).to_have_attribute("alt", f"{PIN['filename']} 第 {n} 页预览")
    expect(panel.locator(".pdf-position strong")).to_have_text(f"第 {n} 页")
    expect(panel.get_by_label("PDF 页码")).to_have_value(str(n))
    assert img.evaluate("e => e.src.startsWith('blob:') && pageUrls.size === 1")
    assert img.evaluate("e => [e.naturalWidth, e.naturalHeight]") == list(raster(n)[0])
    return img


def capture(page, output, step):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for node in page.locator(
        "dialog[open], .quick-preview:visible, .pdf-controls:visible, .pdf-zoom:visible"
    ).all():
        assert node.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if output:
        page.screenshot(path=output / f"{page.viewport_size['width']}-{step}.png", caret="initial")


def close(page):
    page.keyboard.press("Escape")
    expect(page.locator("dialog.pdf-reader")).to_have_count(0)
    page.wait_for_function("() => !window.pageUrls.size")
    page.wait_for_function(
        "() => !history.state?.panel || !!document.getElementById(history.state.panel)"
    )


def reading(page, site, output):
    site.block = {
        "kind": "table",
        "heading": "2 Pinout › <b>Power</b>",
        "header": "Signal Description Voltage",
        "line_start": 4,
        "line_end": 4,
    }
    panel = search(page)
    for box in (page.locator(".evidence"), panel):
        expect(box.locator(".pdf-heading")).to_have_text("第 4 行 · 2 Pinout › <b>Power</b>")
        expect(box.locator(".pdf-header")).to_have_text("表头　Signal Description Voltage")
        expect(box.locator(".pdf-context b")).to_have_count(0)
    expect(page.locator(".evidence blockquote")).to_have_text(PAGES[2])
    expect(panel.locator(".line")).to_have_count(2)
    expect(panel.locator(".pdf-context + .line .line-number")).to_have_text("4")
    expect(panel.locator(".pdf-position")).to_contain_text("OCR 识别")
    expect(button(panel, "查看原页")).to_be_visible()
    capture(page, output, "text")
    assert not any(url.startswith(SHEETS) or url.endswith("/original") for url in site.calls)
    button(panel, "查看原页").press("Enter")
    img = sheet(panel, 3)
    expect(panel.locator(".pdf-caution")).to_contain_text("OCR")
    expect(panel.locator(".pdf-caution")).to_contain_text("加工依据")
    expect(page.locator("iframe, object, embed")).to_have_count(0)
    capture(page, output, "page")
    frame = panel.locator(".pdf-sheet")
    assert frame.evaluate("e => e.scrollHeight <= e.clientHeight && e.scrollWidth <= e.clientWidth")
    initial = img.evaluate("e => e.width")
    button(panel, "放大").press("Enter")
    assert img.evaluate("e => e.width") > initial
    button(panel, "缩小").click()
    button(panel, "看大图").click()
    assert img.evaluate("e => e.width === e.naturalWidth")
    assert frame.evaluate("e => e.scrollWidth > e.clientWidth || e.scrollHeight > e.clientHeight")
    capture(page, output, "large")
    frame.press("0")
    button(panel, "适应窗口").click()
    expect(button(panel, "适应窗口")).to_have_attribute("aria-pressed", "true")
    button(panel, "收起大图").click()
    frame.press("PageDown")
    sheet(panel, 4)
    expect(frame).to_be_focused()
    page.keyboard.press("PageDown")
    sheet(panel, 5)
    page.keyboard.press("PageUp")
    sheet(panel, 4)
    frame.press("=")
    expect(button(panel, "适应窗口")).to_have_attribute("aria-pressed", "false")
    frame.press("-")
    frame.press("0")
    expect(button(panel, "适应窗口")).to_have_attribute("aria-pressed", "true")
    expect(panel.locator(".pdf-caution")).not_to_contain_text("OCR")
    button(panel, "查看文字").click()
    expect(panel.locator(".reading")).to_contain_text("🙂")
    expect(panel.locator(".pdf-context")).to_have_count(0)
    button(panel, "下一段").click()
    expect(panel.locator(".reading")).to_contain_text("Continuation")
    button(panel, "查看原页").click()
    sheet(panel, 4)
    button(panel, "查看文字").click()
    expect(panel.locator(".reading")).to_contain_text("Continuation")
    button(panel, "上一段").click()
    expect(panel.locator(".reading")).to_contain_text("🙂")
    button(panel, "回到引用页").click()
    expect(panel.locator(".marked").last).to_contain_text("SENSOR REFERENCE")
    expect(panel.locator(".pdf-context")).to_have_count(1)
    button(panel, "查看原页").click()
    sheet(panel, 3)
    frame.press("PageUp")
    sheet(panel, 2)
    button(panel, "查看文字").click()
    expect(panel.locator(".pdf-caution")).to_contain_text("没有可提取的文字")
    button(panel, "查看原页").click()
    sheet(panel, 2)
    address = panel.get_by_label("PDF 页码")
    address.fill("1")
    address.press("Enter")
    sheet(panel, 1)
    expect(button(panel, "上一页")).to_be_disabled()
    button(panel, "回到引用页").click()
    sheet(panel, 3)
    assert DETAIL + "/original" not in site.calls
    with page.expect_download() as transfer:
        button(panel, "下载 PDF").click()
    assert transfer.value.path().read_bytes() == ORIGINAL
    close(page)
    expect(button(page, "读第 3 页")).to_be_focused()


def files_only(page, site, output):
    site.scopes = ["files.read"]
    site.file = {
        **FILE,
        "pdf_preview": {**PREVIEW, "url": "https://outside.invalid/wrong"},
    }
    page.goto(ORIGIN + "/")
    row = page.locator("article.file-row").first
    trigger = button(row, "查看原页")
    expect(trigger).to_be_visible()
    expect(button(row, "下载")).to_be_visible()
    capture(page, output, "list")
    assert DETAIL not in site.calls
    trigger.press("Enter")
    sheet(page.locator("dialog.pdf-reader"), 1)
    assert site.calls[-2:] == [DETAIL, SHEETS + "1"]
    close(page)
    expect(trigger).to_be_focused()
    button(row, "详情").press("Enter")
    parent = page.get_by_role("dialog", name="原件详情")
    expect(button(parent, "读正文")).to_have_count(0)
    button(parent, "查看原页").press("Enter")
    panel = page.locator("dialog.pdf-reader")
    sheet(panel, 1)
    expect(panel.locator(".pdf-caution")).to_contain_text("不能替代 PDF 原件")
    expect(button(panel, "查看文字")).to_have_count(0)
    expect(button(panel, "下载 PDF")).to_be_visible()
    capture(page, output, "files")
    address = panel.get_by_label("PDF 页码")
    address.fill("5")
    address.press("Enter")
    sheet(panel, 5)
    expect(button(panel, "下一页")).to_be_disabled()
    button(panel, "上一页").click()
    sheet(panel, 4)
    close(page)
    expect(parent).to_be_visible()
    expect(button(parent, "查看原页")).to_be_focused()
    assert TEXT not in site.calls and DETAIL + "/original" not in site.calls
    button(parent, "关闭").click()


def unsupported(page, site, output):
    page.add_init_script("window.createImageBitmap = undefined")
    panel = search(page)
    expect(button(panel, "查看原页")).to_have_count(0)
    expect(button(panel, "下载 PDF")).to_be_visible()
    assert DETAIL not in site.calls
    close(page)
    parent = detail(page)
    expect(button(parent, "查看原页")).to_have_count(0)
    expect(button(parent, "读正文")).to_be_visible()
    expect(button(parent, "下载")).to_be_visible()
    assert not any(url.startswith(SHEETS) for url in site.calls)


def grants(page, site, output):
    site.files = ["schematics"]
    panel = search(page)
    expect(button(panel, "查看原页")).to_have_count(0)
    expect(button(panel, "下载 PDF")).to_have_count(0)
    close(page)
    site.files = [COLLECTION]
    site.citation = {**site.citation, "links": {"original": DETAIL + "/original?token=untrusted"}}
    panel = search(page)
    expect(button(panel, "查看原页")).to_have_count(0)
    expect(button(panel, "下载 PDF")).to_have_count(0)
    close(page)
    assert DETAIL not in site.calls

    # Old services, stale links, reference-only records and invalid capabilities.
    for change in (
        {"pdf_preview": None},
        {"pdf_preview": {**PREVIEW, "max_edge": 3073}},
        {"pdf_preview": {**PREVIEW, "pages": 4}},
        {"pdf_preview": {**PREVIEW, "format": "pdf"}},
        {"media": {**MEDIA, "method": "restricted", "ocr_pages": []}},
        {"media": {**MEDIA, "method": "empty", "ocr_pages": []}},
        {"media": {**MEDIA, "method": "unreadable", "ocr_pages": []}},
        {"distribution_notice": "source_only"},
        {"distribution_notice": "unknown"},
        {"distribution_notice": "intranet_only"},
        {"source_review": "model_conflict"},
        {"availability": "reference_only"},
        {"current_revision": 8},
        {"links": {}},
        {"links": {"original": "//outside.invalid/original"}},
    ):
        site.file = {**FILE, **change}
        parent = detail(page)
        expect(button(parent, "查看原页")).to_have_count(0)
        button(parent, "关闭").click()
        page.wait_for_function("() => !history.state?.panel && !document.querySelector('dialog')")
    assert not any(url.startswith(SHEETS) or url.endswith("/original") for url in site.calls)


def invalid(page, site, output):
    panel = search(page)
    expect(button(panel, "查看原页")).to_be_visible()
    error = panel.locator(".notice.error")

    def reject(action="重试"):
        button(panel, action).click()
        expect(error).to_contain_text("无法核对")
        expect(panel).not_to_contain_text("PRIVATE ERROR")
        expect(panel.locator(".pdf-sheet img")).to_have_count(0)
        expect(button(panel, "下载 PDF")).to_be_visible()
        expect(button(panel, "查看文字")).to_be_visible()
        assert page.evaluate("pageUrls.size === 0 && urlsCreated === 0")

    site.file = {**FILE, "doc_id": "different"}
    reject("查看原页")
    for change in (
        {"revision": 8, "current_revision": 8},
        {"sha256": "e" * 64},
        {"source_rev": "e" * 40},
        {"links": {}},
        {"pdf_preview": None},
        {"distribution_notice": "source_only"},
        {"distribution_notice": "intranet_only"},
        {"source_review": "model_conflict"},
    ):
        site.file = {**FILE, **change}
        reject()
    assert not any(path.startswith(SHEETS) for path in site.calls)
    site.file = FILE
    for status in (403, 409, 404, 206):
        site.status = status
        reject()
    site.status = 200
    for name, value in (
        ("Content-Type", "image/png"),
        ("Content-Length", "8388609"),
        ("Content-Length", "26"),
        ("X-Page-SHA256", "1" * 64),
        ("X-Original-SHA256", "2" * 64),
        ("X-Revision", "8"),
        ("X-PDF-Page", "2"),
        ("X-PDF-Pages", "6"),
        ("X-Page-Width", "1262"),
        ("X-Page-Height", "2305"),
        ("X-Page-SHA256", None),
        ("X-Page-Width", None),
    ):
        site.headers = {name: value}
        reject()
    site.headers = {}
    data = raster(3)[1]
    # Recompute the digest as if the catalogue accepted a wrong raster. Reject before decode.
    for bad in (
        b"<svg>malformed</svg>",
        data[:-2],
        data.replace(b"VP8L", b"VP8X", 1),
        data[:24] + bytes([data[24] | 0x10]) + data[25:],  # alpha flag
        raster(2)[1],
    ):
        site.payload = bad
        reject()
    # A valid length and frame header do not guarantee decodable pixels.
    site.payload = (
        b"RIFF"
        + (18).to_bytes(4, "little")
        + b"WEBPVP8L"
        + (6).to_bytes(4, "little")
        + data[20:25]
        + b"\xff"
    )
    reject()
    capture(page, output, "invalid")
    # Switching back must make a new authorized text request. A stale passage
    # cannot be displayed when its permission disappeared along with the image.
    page.route("**/revisions/*/text?*", lambda r: r.fulfill(status=403, json={}), times=1)
    button(panel, "查看文字").click()
    expect(panel.locator(".reading")).to_be_empty()
    expect(error).to_be_visible()
    expect(panel).not_to_contain_text("SENSOR REFERENCE")
    button(panel, "重试").click()
    expect(panel.locator(".marked").last).to_contain_text("SENSOR REFERENCE")
    site.payload = None
    button(panel, "查看原页").click()
    sheet(panel, 3)
    close(page)


def rotate(page, site, output):
    panel = search(page)
    button(panel, "查看原页").press("Enter")
    img = sheet(panel, 3)
    for width, height in [(320, 568), (568, 320), (844, 390), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        expect(img).to_be_in_viewport(ratio=0.95)
        capture(page, output, "rotate")
    assert site.calls.count(SHEETS + "3") == 1
    close(page)


def long_manual(page, site, output):
    site.file = {
        **FILE,
        "media": {**MEDIA, "pages": 8192, "method": "text", "ocr_pages": []},
        "pdf_preview": {**PREVIEW, "pages": 8192, "max_edge": 3072},
    }
    parent = detail(page)
    button(parent, "查看原页").press("Enter")
    panel = page.locator("dialog.pdf-reader")
    sheet(panel, 1)
    address = panel.get_by_label("PDF 页码")
    for bad in ("0", "8193", "1.5"):
        address.fill(bad)
        address.press("Enter")
        assert not address.evaluate("e => e.validity.valid")
    address.fill("8192")
    address.press("Enter")
    sheet(panel, 8192)
    expect(button(panel, "下一页")).to_be_disabled()
    assert [s for s in site.calls if s.startswith(SHEETS)] == [SHEETS + "1", SHEETS + "8192"]
    capture(page, output, "long")
    close(page)


def interruptions(page, site, output):
    panel = search(page)
    button(panel, "查看原页").click()
    sheet(panel, 3)
    requests = []
    page.route("**/pdf-pages/2?*", lambda route: requests.append(route), times=1)
    with page.expect_request("**/pdf-pages/2?*"):
        button(panel, "上一页").click()
    expect(panel.locator(".pdf-sheet img")).to_have_count(0)
    assert page.evaluate("pageUrls.size === 0")
    button(panel, "下一页").click()
    sheet(panel, 3)
    site.reply(requests.pop(), 2)
    sheet(panel, 3)
    page.evaluate("window.holdDecode = true")
    button(panel, "下一页").click()
    page.wait_for_function("() => !!window.resume")
    button(panel, "查看文字").click()
    expect(panel.locator(".reading")).to_contain_text("🙂")
    page.evaluate("window.resume(); window.resume = null")
    expect(panel.locator(".pdf-sheet img")).to_have_count(0)
    assert page.evaluate("pageUrls.size === 0")
    button(panel, "查看原页").click()
    page.wait_for_function("() => !!window.resume")
    close(page)
    page.evaluate("window.resume()")
    assert page.evaluate("pageUrls.size === 0")
    expect(page.locator("dialog")).to_have_count(0)


def journey(browser, width, output, scenario):
    with closing(
        browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
    ) as ctx:
        page = ctx.new_page()
        if output:
            page.emulate_media(reduced_motion="reduce")
        page.set_default_timeout(5000)
        site = Site(page)
        scenario(page, site, output)
        assert not site.errors, site.errors
        violations = page.evaluate("window.violations")
        assert not violations, violations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", type=int, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        for engine in args.browser or ("chromium", "firefox", "webkit"):
            # Playwright injects an inline style for WebKit screenshots. Keep the real CSP.
            output = args.screenshots / engine if args.screenshots and engine != "webkit" else None
            if output:
                output.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(getattr(playwright, engine).launch()) as browser:
                for width in args.width or [320, 1440]:
                    for scenario in (reading, files_only):
                        journey(browser, width, output, scenario)
                    print(engine, browser.version, width, "passed", flush=True)
                for scenario in (grants, invalid, interruptions, rotate, unsupported, long_manual):
                    journey(browser, (args.width or [320])[0], output, scenario)
                    print(engine, scenario.__name__, "passed", flush=True)


if __name__ == "__main__":
    main()
