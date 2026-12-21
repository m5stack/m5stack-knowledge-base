"""Offline shared manual journeys. Run python -m tests.web.shared_sources."""

import argparse
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .usability import ORIGIN, Fixture, assert_visible, button
else:
    from usability import ORIGIN, Fixture, assert_visible, button


def binding(product, sku, key, revision, line):
    return {
        "product": product,
        "sku": sku,
        "citation": {
            "collection": "products-docs",
            "doc_id": "doc_" + sku,
            "asset_id": "page_" + key,
            "revision": revision,
            "sha256": key * 64,
            "source_rev": key * 40,
            "parser_version": "fixture",
            "line_start": line,
            "line_end": line,
        },
    }


FIRST = binding("Board A", "K123", "a", 2, 17)
SECOND = binding("Board B", "K456", "b", 3, 31)
UPDATED = binding("Board A", "K123", "c", 4, 43)
MANUAL = {
    "collection": "datasheets",
    "filename": "PX100.pdf",
    "subject": "PX100",
    "kind": "datasheet",
    "asset_id": "manual",
    "revision": 7,
    "size_bytes": 304,
    "related_products": [FIRST["product"], SECOND["product"]],
    "availability": "available",
    "links": {"original": "/api/v1/files/manual/original"},
}
SHARED = {**MANUAL, "source_citations": [FIRST, SECOND]}


def selected(entry):
    return {**MANUAL, "source_citation": entry["citation"], "source_citations": [entry]}


class Catalog(Fixture):
    def __init__(self, page, reader):
        super().__init__(page)
        self.account.update(
            scopes=["files.read", "text.read"] if reader else ["files.read"],
            files_collections=["datasheets", "design-sources"],
            search_collections=[],
            text_collections=["products-docs"] if reader else [],
        )
        self.row = self.detail = SHARED if reader else MANUAL
        self.reads = []
        self.searches = []

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path.removeprefix("/api/v1")
        if (
            not request.url.startswith(ORIGIN + "/api/v1/")
            or request.headers.get("x-kb-request") != "web"
        ):
            return super().route(route)
        if path in ("/files", "/search"):
            data = {"outcome": "found", "results": [self.row], "total": 1}
            if path == "/search":
                assert request.post_data_json["mode"] == "files"
                self.searches.append(request.post_data_json)
                data = {"outcome": "found", "results": [], "files": data}
            return route.fulfill(json=data)
        if path == "/files/manual":
            return route.fulfill(json=self.detail)
        if path.endswith("/text"):
            params = parse_qs(url.query)
            self.reads.append((path, params))
            for entry in (FIRST, SECOND, UPDATED):
                cite = entry["citation"]
                if params.get("asset_id") != [cite["asset_id"]]:
                    continue
                text = f"{entry['product']} 使用 PX100。"
                return route.fulfill(
                    json={
                        "text": text,
                        "offset": 0,
                        "limit": 8000,
                        "total": len(text),
                        "next_offset": None,
                        "citation": cite,
                    }
                )
        return super().route(route)


def check(browser, width, reader, shots):
    page = browser.new_page(
        service_workers="block",
        reduced_motion="reduce",
        viewport={"width": width, "height": 568 if width == 320 else 900},
    )
    page.set_default_timeout(4000)
    server = Catalog(page, reader)
    page.goto(ORIGIN + "/")
    key = page.locator("#access-key")
    key.fill("offline-only")
    key.press("Enter")
    row = page.locator(".matches article.file-row")
    detail = page.get_by_role("dialog", name="原件详情")
    sources = detail.get_by_role("region", name="产品来源")
    locators = detail.get_by_role("button", name=re.compile("^定位来源行"))
    form = page.locator(".query")
    expect(row).to_have_count(1)

    def capture(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert detail.evaluate("d => d.scrollWidth <= d.clientWidth")
        if shots:
            page.screenshot(path=shots / f"{browser.browser_type.name}-{width}-{name}.png")

    def open_detail(by_name=False):
        count = len(server.reads)
        button(row, "PX100.pdf" if by_name else "详情").press("Enter")
        expect(detail).to_contain_text(MANUAL["filename"])
        expect(detail).to_contain_text("Board A、Board B")
        expect(button(detail, "下载")).to_have_count(1)
        assert len(server.reads) == count

    def close():
        # Closing the DOM dialog precedes completion of the same-page Back.
        with page.expect_event("framenavigated"):
            page.keyboard.press("Escape")
        expect(detail).to_have_count(0)
        assert not page.evaluate("history.state?.panel")

    def inspect(control, entry, *, shared=True):
        cite = entry["citation"]
        n = len(server.reads)
        control.press("Enter")
        reader = page.get_by_role("dialog", name="阅读正文")
        expect(reader.locator(".marked")).to_contain_text(entry["product"] + " 使用 PX100。")
        expect(reader.locator(".marked .line-number")).to_have_text(str(cite["line_start"]))
        assert_visible(reader.locator(".marked"))
        if shared:
            expect(reader).to_contain_text(entry["sku"])
        assert server.reads[n:] == [
            (
                f"/docs/{cite['doc_id']}/revisions/{cite['revision']}/text",
                {
                    "asset_id": [cite["asset_id"]],
                    "line": [str(cite["line_start"])],
                    "before": ["4"],
                    "limit": ["8000"],
                },
            )
        ]
        if entry == SECOND and shots:
            page.screenshot(path=shots / f"{browser.browser_type.name}-{width}-citation.png")
        page.go_back()
        expect(control).to_be_focused()

    def search(filters, asset):
        server.row = asset
        drawer = form.locator("button[aria-controls=files-filters]")
        drawer.click()
        for field in ("product", "sku"):
            form.locator(f"[name={field}]").fill(filters.get(field, ""))
        drawer.click()
        q = page.get_by_role("searchbox", name="查找文件")
        q.fill("PX100 数据手册")
        with page.expect_response("**/api/v1/search"):
            q.press("Enter")
        expect(page.locator(".results")).to_have_attribute("aria-busy", "false")
        expect(row).to_have_count(1)
        assert server.searches[-1]["filters"] == filters

    open_detail()
    if not reader:
        expect(sources).to_have_count(0)
        expect(locators).to_have_count(0)
        expect(detail).not_to_contain_text("K123")
        capture("file-only")
        close()
        # The browser also checks the account if a response incorrectly includes sources.
        server.detail = SHARED
        open_detail()
        expect(locators).to_have_count(0)
        expect(detail).not_to_contain_text("K123")
        close()
        assert not server.reads and not server.errors
        page.close()
        return

    expect(sources).to_contain_text("按型号查看来源")
    expect(locators).to_have_count(2)
    expect(button(detail, "定位来源行")).to_have_count(0)
    assert not server.reads
    capture("neutral")
    for entry in (FIRST, SECOND):
        control = button(sources, f"定位来源行 · {entry['product']} · SKU {entry['sku']}")
        assert_visible(control)
        inspect(control, entry)
    close()

    server.detail = {
        **MANUAL,
        "source_citations": [
            {**FIRST, "product": "<b>Board A</b>"},
            {**SECOND, "citation": {**SECOND["citation"], "collection": "restricted"}},
        ],
    }
    open_detail()
    expect(sources).to_contain_text("<b>Board A</b>")
    expect(sources.locator("b")).to_have_count(0)
    expect(sources).not_to_contain_text("K456")
    close()

    for entry, field, other in ((SECOND, "product", FIRST), (FIRST, "sku", SECOND)):
        search({field: entry[field]}, selected(entry))
        server.detail = {**MANUAL, "source_citations": [other, entry]}
        open_detail(by_name=field == "product")
        expect(sources).to_contain_text("本次查询的来源")
        expect(sources).to_contain_text(entry["sku"])
        expect(sources).not_to_contain_text(other["sku"])
        expect(locators).to_have_count(1)
        capture(field)
        inspect(button(sources, "定位来源行"), entry)
        close()

    # Same manual ID and same visible row, but a different source revision.
    updated = {**MANUAL, "source_citations": [SECOND, UPDATED]}
    for current in (
        updated,
        {**MANUAL, "source_citations": [SECOND]},
        MANUAL,
        {**MANUAL, "source_citation": SECOND["citation"]},
        {**MANUAL, "source_citations": [FIRST, FIRST]},
        {**MANUAL, "source_citations": [{**FIRST, "sku": "K999"}]},
        {**MANUAL, "source_citations": [{**FIRST, "product": "Another board"}]},
        {
            **MANUAL,
            "source_citations": [{**FIRST, "citation": {**FIRST["citation"], "line_start": 16}}],
        },
    ):
        server.detail = current
        open_detail()
        expect(detail).to_contain_text("来源已变更或不可用")
        expect(locators).to_have_count(0)
        if current == updated:
            capture("changed")
        close()

    server.detail = SHARED
    # The selected source was already stale at search time. Even if the
    # asset itself is unchanged, a valid sibling must not replace it.
    server.row = {**MANUAL, "source_unavailable": True}
    with page.expect_response("**/api/v1/search"):
        button(page, "刷新结果").press("Enter")
    expect(page.locator(".results")).to_have_attribute("aria-busy", "false")
    open_detail()
    expect(detail).to_contain_text("来源已变更或不可用")
    expect(locators).to_have_count(0)
    close()
    server.row = {**selected(FIRST), "source_citation": SECOND["citation"]}
    with page.expect_response("**/api/v1/search"):
        button(page, "刷新结果").press("Enter")
    expect(page.locator(".results")).to_have_attribute("aria-busy", "false")
    open_detail()
    expect(detail).to_contain_text("来源已变更或不可用")
    expect(locators).to_have_count(0)
    close()
    server.row = selected(UPDATED)
    server.detail = updated
    with page.expect_response("**/api/v1/search"):
        button(page, "刷新结果").press("Enter")
    expect(page.locator(".results")).to_have_attribute("aria-busy", "false")
    open_detail()
    expect(sources).to_contain_text("第 43 行")
    inspect(button(sources, "定位来源行"), UPDATED)
    close()

    # Single-source clients use an exact button name.
    old = {
        **MANUAL,
        "source_citation": FIRST["citation"],
        "evidence_collection": "products-docs",
        "evidence_line": 17,
    }
    server.detail = old
    search({}, old)
    open_detail()
    expect(sources).to_have_count(0)
    expect(detail).to_contain_text("第 17 行")
    inspect(button(detail, "定位来源行"), FIRST, shared=False)
    close()
    # Byte equality never merges the two part records or changes the
    # selection. Readers see the qualification before requesting a file.
    design = {
        **MANUAL,
        "collection": "design-sources",
        "kind": "design_source",
        "role": "mechanical",
        "filename": "Panel.stl",
        "related_products": [],
        "product": "Board A",
        "sku": "K123",
        "shared_design_bytes": True,
    }
    server.detail = design
    search({}, design)
    expect(row).to_contain_text("不能据此认定零件通用")
    expect(row).not_to_contain_text("Board B")
    button(row, "详情").press("Enter")
    expect(detail).to_contain_text("不能据此认定零件通用")
    expect(detail).to_contain_text("K123")
    expect(detail).not_to_contain_text("Board B")
    expect(button(detail, "下载")).to_be_visible()
    capture("design")
    close()
    assert not server.errors, server.errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for name in args.browser or ("chromium", "firefox", "webkit"):
            browser = getattr(pw, name).launch()
            try:
                for width in (320, 1440):
                    for reader in (True, False):
                        check(browser, width, reader, args.screenshots)
                        print(
                            name, browser.version, width, "reader" if reader else "file-only", "passed"
                        )
            finally:
                browser.close()


if __name__ == "__main__":
    main()
