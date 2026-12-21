"""Read-only browser journeys for trusted raster previews and physical PDF pages."""

from __future__ import annotations

import argparse
import hashlib
import struct
import tempfile
import zlib
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from kb import pdf_text
from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run
from tests import test_product_pdf as fixtures
from tests.web.browser import WIDTHS, btn
from tests.web.lan import service

COLLECTIONS = "product-images,product-pdfs,product-protocols,uiflow2-docs,datasheets"


def png():
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = struct.pack(">2I5B", 64, 32, 8, 2, 0, 0, 0)
    scanlines = (b"\0" + b"\x02\x82\xcb" * 64) * 32
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )


def seed(store):
    store.migrate()
    records = {}
    pages = [
        "Front cover",
        "",
        "Digital Pressure Sensor\nBMP280",
        "😀" * 8000 + "Continuation\n<svg>text only</svg>",
        "",
    ]
    with store.connect() as db, transaction(db):
        for collection in COLLECTIONS.split(","):
            db.execute("INSERT OR IGNORE INTO collections VALUES(?, 'sync', 0)", (collection,))
        pdf, *_ = fixtures.pair(store, db, *pdf_text.encode(fixtures.DIGEST, pages, [3]))
        records["pdf"] = pdf["asset_id"]
        for name, validation, payload in [
            ("Raster.png", None, png()),
            ("Drawing.png", "streamed_png", png()),
            ("Animation.gif", "gif_frames", b"GIF89a" + b"\0" * 32),
            ("Mismatch.png", None, b'<svg onload="throw 1"></svg>'),
        ]:
            media = {
                **fixtures.BASE,
                "method": "image",
                "filename": name.replace(".png", ".jpg"),
                "role": "gallery",
                "width": 64,
                "height": 32,
                "validation": validation,
            }
            item = publish(
                db,
                "product-images",
                name,
                {
                    **fixtures.META,
                    "kind": "image",
                    "role": "gallery",
                    "path": name,
                    "media": media,
                },
                stage(store, name, payload),
                expected=0,
            )
            records[name] = item["asset_id"]
        record = publish(
            db,
            "product-pdfs",
            "restricted",
            {
                **fixtures.META,
                "path": "Protected.pdf",
                "kind": "document",
                "role": "manual",
                "media": {
                    **fixtures.BASE,
                    "filename": "Protected.pdf",
                    "method": "restricted",
                    "pages": 4,
                },
            },
            stage(store, "Protected.pdf", fixtures.ORIGINAL),
            expected=0,
        )
        records["protected"] = record["asset_id"]
    assert run(store, once=True) == {"ready": 1}
    return records


def screenshot(page, output, name):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for node in page.locator("dialog[open], .pdf-navigation:visible, .quick-preview:visible").all():
        assert node.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if output:
        page.screenshot(path=output / f"{page.viewport_size['width']}-{name}.png")


def close(page):
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    page.wait_for_function("() => !history.state?.panel")


def query(page, text):
    q = page.get_by_role("searchbox")
    q.fill(text)
    with page.expect_response(lambda r: r.url.endswith("/api/v1/search")) as response:
        q.press("Enter")
    assert response.value.status == 200
    expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
    return response.value.json()


def open_detail(page, base, asset):
    page.goto(f"{base}/#file/{asset}")
    panel = page.get_by_role("dialog", name="原件详情")
    expect(panel.locator(".info")).to_be_visible()
    return panel


def replace_metadata(**fields):
    def response(route):
        item = route.fetch().json()
        route.fulfill(json={**item, **fields})

    return response


def preview(page, base, records, files, output):
    btn(page, "文件").click()
    options = page.locator("select[name=collection]:visible")
    for label in ["产品附图", "产品 PDF", "通信协议", "UIFlow2 文档"]:
        expect(options).to_contain_text(label)
    query(page, "Raster.png")
    row = page.locator("article.file-row").first
    expect(row).to_contain_text("PNG · 64 × 32 px")
    trigger = btn(row, "预览图片")
    assert not files
    screenshot(page, output, "list")
    if page.viewport_size["width"] < 600:
        trigger.tap()
    else:
        trigger.press("Enter")
    image = page.locator(".picture-surface img")
    expect(image).to_be_visible()
    assert image.evaluate(
        "i => i.src.startsWith('blob:') && i.naturalWidth === 64 && i.naturalHeight === 32"
    )
    assert files == [records["Raster.png"]]
    assert page.evaluate("window.testUrls.size") == 1
    screenshot(page, output, "image")
    btn(page, "原始尺寸").click()
    btn(page, "适应窗口").click()
    close(page)
    assert page.evaluate("window.testUrls.size") == 0
    if page.viewport_size["width"] >= 600:
        expect(trigger).to_be_focused()
    btn(row, "详情").click()
    panel = page.get_by_role("dialog", name="原件详情")
    expect(panel).to_contain_text("Raster.jpg")
    assert len(files) == 1
    close(page)
    for filename in ("Drawing.png", "Animation.gif"):
        panel = open_detail(page, base, records[filename])
        expect(panel).to_contain_text("仅提供下载")
        expect(btn(panel, "下载")).to_be_visible()
        expect(btn(panel, "预览图片")).to_have_count(0)
        close(page)
    panel = open_detail(page, base, records["protected"])
    expect(panel).to_contain_text("限制复制")
    expect(btn(panel, "读正文")).to_have_count(0)
    assert len(files) == 1
    screenshot(page, output, "restricted")
    close(page)


def reject_preview(page, base, records, files):
    def failure(data):
        def bad(route):
            if data is None:
                return route.fulfill(status=403, json={})
            return route.fulfill(body=data, content_type="application/octet-stream")

        return bad

    path = base + "/api/v1/files/" + records["Raster.png"] + "/original"
    before = len(files)
    for override in ({"source": "upload"}, {"revision": 2}, {"mime": "image/svg+xml"}):
        panel = open_detail(page, base, records["Raster.png"])
        page.route(path.removesuffix("/original"), replace_metadata(**override), times=1)
        btn(panel, "预览图片").click()
        expect(page.locator("dialog.picture-viewer .notice.error")).to_contain_text("变化")
        assert page.evaluate("window.testUrls.size") == 0
        page.keyboard.press("Escape")
        expect(page.locator("dialog.picture-viewer")).to_have_count(0)
        close(page)
    assert len(files) == before
    for payload, reason in [(png()[:-1], "长度不符"), (png()[:-1] + b"x", "摘要不符"), (None, "权限")]:
        panel = open_detail(page, base, records["Raster.png"])

        page.route(path, failure(payload), times=1)
        btn(panel, "预览图片").click()
        expect(page.locator("dialog.picture-viewer .notice.error")).to_contain_text(reason)
        assert page.evaluate("window.testUrls.size") == 0
        if payload is None:
            btn(page, "重试").click()
            expect(page.locator(".picture-surface img")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("dialog.picture-viewer")).to_have_count(0)
        close(page)
    panel = open_detail(page, base, records["Mismatch.png"])
    btn(panel, "预览图片").click()
    expect(page.locator("dialog.picture-viewer .notice.error")).to_contain_text("格式与记录不符")
    assert page.evaluate("window.testUrls.size") == 0
    page.keyboard.press("Escape")
    expect(page.locator("dialog.picture-viewer")).to_have_count(0)
    close(page)


def reference_only(page, base, records, files):
    before = len(files)
    asset = records["pdf"]
    generic = "原件待复核，仅供追溯文档出处，请勿用作规格依据。"
    warnings = {
        "mislabeled_report": generic,
        "model_conflict": "手册中的型号与产品页标注不符。请核对原页和实际型号，勿将这条链接用作规格依据。",
        "marked_nonpublic": generic,
    }

    def unverified(status):
        def handle(route):
            data = route.fetch().json()
            item = data["files"]["results"][0]
            item.update(source_review=status, availability="reference_only", media=None)
            route.fulfill(json=data)

        return handle

    btn(page, "文件").click()
    for reason, warning in warnings.items():
        page.route(base + "/api/v1/search", unverified(reason), times=1)
        query(page, "BMP280.pdf")
        row = page.locator("article.file-row").first
        expect(row).to_contain_text(warning)
        expect(btn(row, "下载")).to_have_count(0)
        expect(btn(row, "读正文")).to_have_count(0)
        expect(row.locator(".batch-check")).to_have_count(0)
        page.route(
            f"{base}/api/v1/files/{asset}",
            replace_metadata(source_review=reason, availability="reference_only", media=None),
            times=1,
        )
        panel = open_detail(page, base, asset)
        expect(panel).to_contain_text(warning)
        expect(btn(panel, "下载")).to_have_count(0)
        expect(btn(panel, "读正文")).to_have_count(0)
        close(page)
    assert len(files) == before


def read_pdf(page, base, records, files, output):
    mark = len(files)
    btn(page, "搜索").click()
    page.locator("select[name=collection]:visible").select_option("datasheets")
    result = query(page, "Scout7 的 Sensor 在数据手册第几页")
    c = result["results"][0]["citation"]
    assert c["page"] == 3 and c["extraction"] == "ocr"
    expect(page.locator("article.evidence").first).to_contain_text("OCR 识别")
    with page.expect_request(lambda r: "/text?" in r.url) as request:
        btn(page, "读第 3 页").first.press("Enter")
    actual = urlsplit(request.value.url)
    assert actual.path == f"/api/v1/docs/{c['doc_id']}/revisions/{c['revision']}/text"
    assert parse_qs(actual.query) == {"asset_id": [c["asset_id"]], "page": ["3"], "limit": ["8000"]}
    panel = page.locator("dialog.pdf-reader")
    expect(panel.locator(".reading")).to_contain_text("Digital Pressure Sensor")
    expect(panel.locator(".marked").first).to_be_visible()
    expect(panel.locator(".pdf-position")).to_contain_text("OCR 识别")
    screenshot(page, output, "ocr")
    btn(panel, "下一页").click()
    expect(panel.locator(".reading")).to_contain_text("😀")
    expect(panel.locator(".reading")).not_to_contain_text("Continuation")
    expect(panel.locator(".pdf-position")).to_contain_text("PDF 文字层")
    with page.expect_request(lambda r: "/text?" in r.url) as request:
        btn(panel, "下一段").click()
    query_params = parse_qs(urlsplit(request.value.url).query)
    assert query_params["page"] == ["4"] and int(query_params["offset"][0]) > 8000
    expect(panel.locator(".reading")).to_contain_text("Continuation")
    expect(panel.locator(".reading svg")).to_have_count(0)
    btn(panel, "上一段").click()
    expect(panel.locator(".reading")).to_contain_text("😀")
    btn(panel, "下一页").click()
    expect(panel).to_contain_text("没有可提取的文字")
    expect(btn(panel, "下一页")).to_be_disabled()
    address = panel.get_by_label("PDF 页码")
    address.fill("1")
    address.press("Enter")
    expect(panel.locator(".reading")).to_contain_text("Front cover")
    expect(btn(panel, "上一页")).to_be_disabled()
    btn(panel, "回到引用页").click()
    expect(panel.locator(".marked").first).to_be_visible()
    assert len(files) == mark
    with page.expect_download() as transfer:
        btn(panel, "下载 PDF").click()
    assert hashlib.sha256(transfer.value.path().read_bytes()).hexdigest() == c["sha256"]
    assert files[mark:] == [records["pdf"]]

    def tamper(route):
        data = route.fetch().json()
        data["citation"]["revision"] += 1
        route.fulfill(json=data)

    page.route("**/revisions/*/text?*", tamper, times=1)
    btn(panel, "上一页").click()
    expect(panel.locator(".notice.error")).to_contain_text("修订与引用不一致")
    expect(panel.locator(".reading")).to_be_empty()
    btn(panel, "重试").click()
    expect(panel).to_contain_text("没有可提取的文字")
    close(page)


def limited(page, base, records, files):
    before = len(files)
    # Keep another collection in each grant. A link in a stale result must
    # never be used as evidence of the current reader's privileges.
    page.route(base + "/api/v1/me", replace_metadata(files_collections=["product-images"]), times=1)
    page.reload()
    btn(page, "搜索").click()
    page.locator("select[name=collection]:visible").select_option("datasheets")
    query(page, "Scout7 的 Sensor 在数据手册第几页")
    btn(page, "读第 3 页").first.click()
    panel = page.locator("dialog.pdf-reader")
    expect(panel.locator(".reading")).to_contain_text("Digital Pressure Sensor")
    expect(btn(panel, "下载 PDF")).to_have_count(0)
    close(page)
    page.route(base + "/api/v1/me", replace_metadata(text_collections=["product-protocols"]), times=1)
    page.reload()
    btn(page, "搜索").click()
    page.locator("select[name=collection]:visible").select_option("datasheets")
    query(page, "Scout7 的 Sensor 在数据手册第几页")
    first = page.locator("article.evidence").first
    expect(first).to_contain_text("第 3 页")
    expect(btn(first, "读第 3 页")).to_have_count(0)
    expect(btn(first, "读正文")).to_have_count(0)
    panel = open_detail(page, base, records["pdf"])
    expect(btn(panel, "读正文")).to_have_count(0)
    expect(btn(panel, "下载")).to_be_visible()
    assert len(files) == before
    close(page)


def journey(browser, base, records, width, output):
    page = browser.new_page(
        viewport={"width": width, "height": 844}, has_touch=width < 600, reduced_motion="reduce"
    )
    page.set_default_timeout(10000)
    errors = []
    files = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request", lambda r: files.append(r.url.split("/")[-2]) if r.url.endswith("/original") else None
    )
    page.add_init_script(
        """(() => {
      const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
      window.testUrls = new Set();
      URL.createObjectURL = blob => {
        const url = create(blob);
        if (blob.type.startsWith("image/")) window.testUrls.add(url);
        return url;
      };
      URL.revokeObjectURL = url => { window.testUrls.delete(url); revoke(url); };
    })();"""
    )
    try:
        page.goto(base + "/")
        expect(page.locator("#work")).to_be_visible()
        preview(page, base, records, files, output)
        reject_preview(page, base, records, files)
        reference_only(page, base, records, files)
        read_pdf(page, base, records, files, output)
        limited(page, base, records, files)
        assert not errors, errors
    finally:
        page.context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", choices=WIDTHS, type=int, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        store = Store(Path(folder))
        records = seed(store)
        with service(store, COLLECTIONS) as origin:
            for engine in args.browser or ("chromium", "firefox", "webkit"):
                output = args.screenshots / engine if args.screenshots else None
                if output:
                    output.mkdir(mode=0o700, parents=True, exist_ok=True)
                with closing(getattr(pw, engine).launch()) as browser:
                    for width in args.width or (320, 1440):
                        journey(browser, origin, records, width, output)
                        print(engine, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    main()
