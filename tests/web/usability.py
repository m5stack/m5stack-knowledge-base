"""Offline first-use journeys. Run directly with Playwright and an installed browser."""

import argparse
import mimetypes
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[2] / "kb/static"
ORIGIN = "https://kb.invalid"
PRODUCT = "DemoBoard Pro"
QUESTION = "DemoBoard 输入几伏？"
MANUAL = "硬件设计/开发套件/DemoBoard-Pro-使用说明和板载外设规格表.md"
CITATION = {
    "collection": "products-docs",
    "product": PRODUCT,
    "doc_id": "demo",
    "asset_id": "guide",
    "revision": 3,
    "path": MANUAL,
    "line_start": 17,
    "line_end": 17,
    "column": 2,
    "links": {"original": "/api/v1/files/guide/original"},
}
FACT = {
    "type": "fact",
    "attribute": "输入电压",
    "key": "voltage",
    "value": "5 V",
    "product": PRODUCT,
    "citation": CITATION,
    "snippet": "| 输入电压 | 5 V |",
}
FILES = [
    {
        "collection": "schematics",
        "product": PRODUCT,
        "asset_id": name,
        "filename": f"DemoBoard-Pro-主板原理图-{name}.pdf",
        "hardware_version": name,
        "kind": "schematic_pdf",
        "role": "mainboard",
        "availability": "available",
        "revision": 2,
        "size_bytes": 304,
        "links": {"original": f"/api/v1/files/{name}/original"},
    }
    for name in ("V1", "V2")
]


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


class Fixture:
    """Fulfil all requests inside the browser context, including the initial page."""

    def __init__(self, page, static=STATIC, limited=False):
        self.logged_in = False
        self.calls = []
        self.errors = []
        self.static = static
        self.account = {
            "name": "测试同事",
            "scopes": ["search"] if limited else ["search", "files.read", "text.read"],
            "files_collections": [] if limited else ["products-docs", "schematics"],
            "search_collections": ["products-docs"],
            "text_collections": [] if limited else ["products-docs"],
            "write_collections": [],
            "write_docs": [],
            "write_prefixes": [],
        }
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.context.route("**/*", self.route)

    def route(self, route):
        r = route.request
        url = urlsplit(r.url)
        path = url.path
        if not r.url.startswith(ORIGIN + "/"):
            self.errors.append("External request")
            return route.abort()
        if path == "/entry":
            return route.fulfill(content_type="text/html", body="Start")
        if path == "/" or path.startswith("/static/"):
            file = self.static / ("index.html" if path == "/" else Path(path).name)
            return route.fulfill(
                body=file.read_bytes(),
                content_type=mimetypes.guess_type(file)[0],
                headers={"Content-Security-Policy": "default-src 'self'; object-src 'none'"},
            )
        if path.startswith("/api/v1/") and r.headers.get("x-kb-request") == "web":
            path = path.removeprefix("/api/v1")
            if path == "/session" and r.method == "POST":
                self.logged_in = True
                return route.fulfill(json=self.account)
            self.calls.append(path)
            if path == "/me":
                if not self.logged_in:
                    return route.fulfill(status=401, json={})
                return route.fulfill(json=self.account)
            if path == "/files":
                return route.fulfill(
                    json={"directories": [{"name": "开发板", "path": "开发板"}], "results": []}
                )
            if path == "/search" and r.post_data_json.get("mode") == "facts":
                product = r.post_data_json["filters"].get("product")
                if not product:
                    return route.fulfill(
                        json={
                            "outcome": "ambiguous",
                            "candidate_products": ["DemoBoard Lite", PRODUCT],
                            "clarification": "同系列有不同型号，请先确认具体型号。",
                            "results": [],
                        }
                    )
                assert product == PRODUCT
                return route.fulfill(
                    json={
                        "outcome": "found",
                        "total": 1,
                        "results": [FACT],
                        "resolved_filters": {"product": product, "attribute": "voltage"},
                    }
                )
            if path == "/docs/demo/revisions/3/text":
                assert parse_qs(url.query) == {
                    "line": ["17"],
                    "before": ["4"],
                    "limit": ["8000"],
                    "asset_id": ["guide"],
                }
                lines = [
                    FACT["snippet"] if n == 17 else "本节介绍供电方式及各接口的连接说明。"
                    for n in range(13, 50)
                ]
                text = "\n".join(lines)
                return route.fulfill(
                    json={
                        "text": text,
                        "offset": 155,
                        "total": len(text) + 155,
                        "next_offset": None,
                        "citation": {**CITATION, "line_start": 13, "line_end": 49},
                    }
                )
            if path == "/search" and r.post_data_json.get("mode") == "files":
                return route.fulfill(
                    json={
                        "outcome": "ambiguous",
                        "results": [],
                        "files": {
                            "outcome": "ambiguous",
                            "clarification": "请核对硬件版本后选定原件。",
                            "results": FILES,
                            "total": 2,
                        },
                    }
                )
            if path == "/files/V2":
                return route.fulfill(json=FILES[1])
            if path == "/files/guide":
                return route.fulfill(
                    json={
                        **CITATION,
                        "filename": Path(MANUAL).name,
                        "availability": "available",
                        "kind": "document",
                        "parse_status": "ready",
                        "size_bytes": 755,
                    }
                )
        self.errors.append(path)
        return route.abort()


def login(page):
    page.goto(ORIGIN + "/entry")
    page.goto(ORIGIN + "/")
    key = page.get_by_label("访问密钥")
    key.fill("synthetic-only")
    key.press("Enter")
    expect(button(page, "规格")).to_be_visible()
    expect(key).to_have_value("")


def ask(page):
    button(page, "规格").press("Enter")
    q = page.get_by_role("searchbox", name="查询规格")
    q.fill(QUESTION)
    q.press("Enter")
    candidate = page.get_by_label("候选型号")
    expect(candidate).to_be_visible()
    return candidate


def select_model(page, candidate, tab_key):
    candidate.select_option(PRODUCT)
    page.keyboard.press(tab_key)
    expect(button(page, "按型号查询")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".fact-value")).to_have_text("5 V")


def assert_visible(control):
    expect(control).to_be_in_viewport(ratio=0.99)
    assert control.evaluate("""el => {
        const {left, top, width, height} = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(left + width / 2, top + height / 2));
    }"""), "Sticky header hides control"


def journey(browser, width, height, shots=None, limited=False):
    page = browser.new_page(
        service_workers="block", reduced_motion="reduce", viewport={"width": width, "height": height}
    )
    page.set_default_timeout(4000)
    fixture = Fixture(page, limited=limited)

    def capture(step):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if shots and not limited:
            page.screenshot(path=shots / f"{browser.browser_type.name}-{width}-{step}.png")

    login(page)
    expect(button(page, "搜索")).to_be_focused()
    capture("home")
    button(page, "账户和退出登录").press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text("产品文档")
    capture("account")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    candidate = ask(page)
    expect(candidate).to_be_focused()
    assert_visible(candidate)
    capture("candidate")
    # On macOS WebKit, Option+Tab includes buttons in the keyboard traversal.
    tab_key = "Alt+Tab" if sys.platform == "darwin" and browser.browser_type.name == "webkit" else "Tab"
    select_model(page, candidate, tab_key)
    expect(page.get_by_text("查询结果", exact=True)).to_be_focused()
    assert_visible(page.locator(".fact-value"))
    capture("selected")
    read = button(page, "读正文")
    original = button(page, "查看原件")
    if limited:
        for control in (read, original, button(page, "文件")):
            expect(control).to_have_count(0)
        assert fixture.calls == ["/me", "/me", "/search", "/search"]
        assert not fixture.errors, fixture.errors
        page.close()
        return

    assert_visible(read)
    assert_visible(original)
    assert "/files/search" not in fixture.calls
    for control in (button(page, "刷新结果"), page.locator(".citation summary"), read):
        page.keyboard.press(tab_key)
        expect(control).to_be_focused()
    page.keyboard.press("Enter")
    marker = page.locator(".marked")
    expect(marker).to_have_text("17" + FACT["snippet"])
    assert_visible(marker)
    capture("read")
    assert set(page.evaluate("history.state")) == {"page", "panel"}
    assert page.url == ORIGIN + "/"
    count = len(fixture.calls)
    page.go_back()
    expect(read).to_be_focused()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert len(fixture.calls) == count
    assert_visible(read)
    if height < 540:
        assert not fixture.errors, fixture.errors
        page.close()
        return
    original.press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text(MANUAL)
    button(page.get_by_role("dialog"), "读正文").press("Enter")
    expect(marker).to_be_visible()
    page.go_back()
    expect(page.get_by_role("dialog")).to_have_count(1)
    expect(button(page.get_by_role("dialog"), "读正文")).to_be_focused()
    page.keyboard.press("Escape")
    expect(original).to_be_focused()

    # Hit the visible sticky header. Locator.press() scrolls before focusing it.
    tab = button(page, "文件").bounding_box()
    page.mouse.click(tab["x"] + tab["width"] / 2, tab["y"] + tab["height"] / 2)
    query = page.get_by_role("searchbox", name="查找文件")
    query.fill(PRODUCT + " 主板原理图")
    query.press("Enter")
    chosen = button(page, "选定")
    expect(chosen).to_have_count(2)
    expect(chosen.last).to_have_accessible_description(FILES[1]["filename"] + " · 硬件 V2 · 修订 2")
    expect(button(page, "下载")).to_have_count(0)
    expect(page.locator(".batch-check")).to_have_count(0)
    capture("files")
    chosen.last.press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text(FILES[1]["filename"])
    expect(button(page, "下载")).to_have_count(1)
    capture("detail")
    count = len(fixture.calls)
    page.go_back()
    expect(chosen.last).to_be_focused()
    assert_visible(chosen.last)
    page.go_back()
    expect(read).to_be_visible()
    expect(page.get_by_role("searchbox", name="查询规格")).to_have_value(QUESTION)
    expect(page.locator(".fact-value")).to_have_text("5 V")
    assert_visible(read)
    capture("back")
    page.go_forward()
    expect(chosen).to_have_count(2)
    expect(query).to_have_value(PRODUCT + " 主板原理图")
    assert len(fixture.calls) == count
    assert not fixture.errors, fixture.errors
    page.close()


def interruptions(browser):
    page = browser.new_page(service_workers="block")
    fixture = Fixture(page)
    login(page)
    button(page, "规格").press("Enter")
    q = page.get_by_role("searchbox", name="查询规格")
    pending = []
    page.route("**/api/v1/search", lambda route: pending.append(route), times=1)
    q.fill(QUESTION)
    with page.expect_request("**/api/v1/search"):
        q.press("Enter")
    q.fill(QUESTION + " 安全范围呢？")
    pending[0].fulfill(json={"outcome": "found", "results": [FACT], "total": 1})
    original = button(page, "查看原件")
    expect(original).to_be_visible()
    expect(q).to_be_focused()
    for _ in range(2):
        original.press("Enter")
        button(page.get_by_role("dialog"), "读正文").press("Enter")
        expect(page.locator(".marked")).to_be_visible()
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        expect(original).to_be_focused()
        for _ in range(30):
            if not page.evaluate("history.state?.panel"):
                break
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
        assert page.evaluate("history.state") == {"page": "facts"}
    page.go_back()
    expect(page.get_by_role("searchbox", name="搜索内容")).to_be_visible()
    # Activate another tab after close requests history.go() but before its
    # popstate arrives. A prompt keyboard action must win that race.
    button(page, "账户和退出登录").press("Enter")
    page.get_by_role("dialog").evaluate("""panel => {
        window.addEventListener('popstate', () => { document.documentElement.finishedClose = true; }, {once:true});
        const next = [...document.querySelectorAll('#sections button')].find(b => b.textContent === '规格');
        panel.addEventListener('close', () => next.click(), {once:true});
    }""")
    page.keyboard.press("Escape")
    expect(page.locator("html")).to_have_js_property("finishedClose", True)
    expect(q).to_be_visible()
    assert page.evaluate("history.state") == {"page": "facts"}
    page.go_back()
    expect(page.get_by_role("searchbox", name="搜索内容")).to_be_visible()
    assert not fixture.errors, fixture.errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for engine in args.browser or ("chromium", "firefox", "webkit"):
            browser = getattr(pw, engine).launch()
            for width, height in ((320, 568), (390, 844), (568, 320), (1440, 900)):
                journey(browser, width, height, args.screenshots)
                print(f"{engine} {width}×{height} passed")
            journey(browser, 320, 568, limited=True)
            print(f"{engine} search-only passed")
            interruptions(browser)
            print(f"{engine} delayed replies and repeated Escape passed")
            browser.close()


if __name__ == "__main__":
    main()
