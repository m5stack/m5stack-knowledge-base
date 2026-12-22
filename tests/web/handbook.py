"""Offline journeys for the handbook reader. All pages, identities and API replies are synthetic."""

import argparse
import hashlib
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tests.web.browser import WIDTHS
from tests.web.media import png
from tests.web.usability import ORIGIN, Fixture, button

SOURCE = "embedded-handbook"
TARGET = "https://standards.invalid/demo/#first"
SEARCH = ORIGIN + "/api/v1/search"
CATALOG = {
    "collection": SOURCE,
    "source_rev": "c" * 64,
    "coverage_sha256": "a" * 64,
    "total": 6,
    "indexed": 5,
    "redacted": 1,
    "criteria": {"total": 5, "confirmed": 2, "review": 1, "unreviewed": 2, "important": 1},
    "facets": {
        "family": {"输入": 3, "元件": 2, "开发": 1},
        "role": {"test": 3, "chip": 1, "manual": 1, "procedure": 1},
        "locale": {"zh_CN": 6},
    },
}
PIN = {
    "collection": "datasheets",
    "role": "manual",
    "target_role": "component",
    "attachment_role": "manual",
    "doc_id": "manual",
    "asset_id": "manual_a",
    "source_rev": "b" * 40,
    "sha256": "d" * 64,
    "size_bytes": 300,
    "title": "Demo-Handbook-April.pdf",
    "revision": 4,
    "alias": True,
}
IMAGE = {
    "collection": SOURCE,
    "role": "illustration",
    "attachment_role": "illustration",
    "target_role": "illustration",
    "doc_id": "image",
    "asset_id": "diagram",
    "source_rev": "c" * 64,
    "sha256": hashlib.sha256(png()).hexdigest(),
    "size_bytes": len(png()),
    "title": "Demo-step-diagram-with-a-long-title-for-small-screens.png",
    "revision": 1,
    "truncated": True,
}
REF = {
    "collection": SOURCE,
    "doc_id": "demo",
    "asset_id": "button",
    "revision": 2,
    "sha256": "e" * 64,
    "source_rev": CATALOG["source_rev"],
    "title": "示例按键检查",
    "path": "test/demo.md",
    "source_url": TARGET,
    "line_start": 2,
    "line_end": 3,
    "role": "test",
    "family": "输入",
    "links": {"original": "/api/v1/files/button/original"},
    "handbook": {"status": "review", "scope": "带按键的演示板", "code": "Demo", "important": True},
}


def passage(title, snippet, **changes):
    return {
        "type": "passage",
        "snippet": snippet,
        "scores": {"title": 1, "content": 0.75},
        "citation": {**REF, "title": title, **changes},
    }


TEST = passage(REF["title"], "按下再松开按键，记录状态变化。")
CHIP = passage(
    "示例芯片",
    "查看手册和接线说明。",
    family="元件",
    role="chip",
    handbook={
        "status": "published",
        "attachments": [
            PIN,
            IMAGE,
            PIN,
            {**PIN, "asset_id": "another_reference"},
            {
                **PIN,
                "asset_id": "unavailable",
                "sha256": "5" * 64,
                "distribution_notice": "source_only",
            },
        ],
        "manual_status": "review",
        "manuals": [
            {"title": "Demo April", "status": "reference"},
            {"title": "Demo May", "status": "mismatch"},
            {"title": "Demo June", "status": "pending"},
        ],
    },
)
MATCH = {
    **{
        k: PIN[k]
        for k in ("collection", "doc_id", "asset_id", "revision", "source_rev", "sha256", "size_bytes")
    },
    "role": "component",
    "filename": PIN["title"],
    "match": "filename",
    "review_required": True,
    "pages": 2,
    "distribution_notice": "intranet_only",
}
PENDING = passage(
    "待补芯片",
    "手册名称待核对。",
    role="chip",
    family="元件",
    handbook={
        "status": "published",
        "manual_status": "pending",
        "manuals": [{"title": PIN["title"], "status": "pending"}],
        "catalog_matches": [
            MATCH,
            MATCH,
            {**MATCH, "collection": "private", "asset_id": "hidden", "sha256": "4" * 64},
            {**MATCH, "review_required": False, "asset_id": "bad", "sha256": "5" * 64},
        ],
    },
)
MASKED = passage(
    "示例流程",
    "请填写 [REDACTED]。",
    family="开发",
    role="procedure",
    redacted=True,
    handbook={"status": "published"},
)
PDF = passage(
    "样例手册",
    "Demo manual page",
    family="元件",
    role="manual",
    filename="demo.pdf",
    doc_id="pdf",
    asset_id="current",
    links={},
    page=2,
    pages=2,
    line_end=2,
    extraction="text",
    distribution_notice="intranet_only",
    handbook={"status": "published"},
)


class Handbook(Fixture):
    def __init__(self, page, limited=False):
        super().__init__(page, limited=limited)
        self.logged_in = True
        self.account["guest"] = True
        self.account["search_collections"] = [SOURCE]
        if not limited:
            self.account["search_collections"] += [
                "internal-docs",
                "docs-center",
                "product-languages",
                "products-docs",
            ]
            self.account["files_collections"] += [SOURCE, "datasheets"]
            self.account["text_collections"].append(SOURCE)
        self.sent = []
        self.catalog = CATALOG
        self.rows = [TEST, CHIP, MASKED]
        self.pin = PIN
        self.ref = REF

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        # WebKit also intercepts local object URLs. Only an image created by
        # this page may be resolved without a synthetic network response.
        if req.resource_type == "image" and req.url.startswith("blob:" + ORIGIN + "/"):
            return route.continue_()
        if req.url.startswith(ORIGIN + "/") and url.path == "/":
            return route.fulfill(
                body=(self.static / "index.html").read_bytes(),
                content_type="text/html",
                headers={
                    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; object-src 'none'"
                },
            )
        if not req.url.startswith(ORIGIN + "/api/v1/"):
            return super().route(route)
        assert req.headers.get("x-kb-request") == "web"
        if req.url == SEARCH:
            assert req.method == "POST"
            body = req.post_data_json
            self.sent.append(body)
            if body.get("mode") == "catalog":
                assert body == {"mode": "catalog", "collections": [SOURCE]}
                if isinstance(self.catalog, int):
                    return route.fulfill(status=self.catalog, json={})
                return route.fulfill(json={"catalog": self.catalog})
            if isinstance(self.rows, int):
                return route.fulfill(status=self.rows, json={})
            return route.fulfill(
                json={
                    "results": self.rows,
                    "total": len(self.rows),
                    "outcome": "found" if self.rows else "not_found",
                    "retrieval": {"route": "local", "reason": "handbook"},
                }
            )
        if url.path == "/api/v1/docs/demo/revisions/2/text":
            assert parse_qs(url.query) == {
                "asset_id": ["button"],
                "line": ["2"],
                "before": ["4"],
                "limit": ["8000"],
            }
            text = "# 示例\n观察输入\n" + TEST["snippet"]
            return route.fulfill(
                json={
                    "text": text,
                    "total": len(text),
                    "offset": 0,
                    "citation": {**self.ref, "line_start": 1},
                }
            )
        if url.path == "/api/v1/docs/pdf/revisions/2/text":
            assert parse_qs(url.query) == {"asset_id": ["current"], "page": ["2"], "limit": ["8000"]}
            text = PDF["snippet"]
            end = len(text) + 10
            return route.fulfill(
                json={
                    "text": text,
                    "total": end,
                    "offset": 10,
                    "next_offset": None,
                    "page_end_offset": end,
                    "citation": PDF["citation"],
                }
            )
        if url.path == "/api/v1/files/diagram/original":
            return route.fulfill(body=png(), content_type="image/png")
        if url.path in {"/api/v1/files/manual_a", "/api/v1/files/diagram"}:
            picture = url.path.endswith("diagram")
            file = IMAGE if picture else self.pin
            return route.fulfill(
                json={
                    **file,
                    "role": file["target_role"],
                    "filename": file["title"],
                    "source": SOURCE if picture else "product-media",
                    "kind": "image" if picture else "datasheet",
                    "mime": "image/png" if picture else "application/pdf",
                    "ext": "png" if picture else "pdf",
                    "current_revision": file["revision"],
                    "availability": "available",
                    "links": {"original": url.path + "/original"},
                    "media": {"method": "image", "width": 64, "height": 32}
                    if picture
                    else {
                        "method": "restricted",
                        "pages": 2,
                    },
                    "handbook": {"status": "published", "truncated": True} if picture else None,
                }
            )
        return super().route(route)


def visit(browser, width, output, limited=False):
    mobile = width <= 390
    page = browser.new_page(
        viewport={"width": width, "height": 850},
        has_touch=mobile,
        reduced_motion="reduce" if mobile else "no-preference",
        service_workers="block",
    )
    page.set_default_timeout(4500)
    mock = Handbook(page, limited)
    page.goto(ORIGIN + "/#handbook")
    nav = page.locator("#sections")
    center = page.locator("section.center")
    view = center.locator(".embedded-handbook")
    rows = view.locator("article.evidence")
    status = view.locator("select[name=status]")
    priority = view.locator("select[name=important]")
    role = view.locator("select[name=role]")
    family = view.locator("select[name=family]")
    query = view.get_by_role("searchbox")
    pop = page.locator("dialog")
    expect(view).to_be_visible()
    expect(rows).to_have_count(3)
    expect(center.locator(".center-catalog")).to_contain_text("5 条测试标准")
    expect(status).to_be_enabled()
    assert page.url == ORIGIN + "/" and len(mock.sent) == 2
    browse = {
        "mode": "search",
        "q": "",
        "collections": [SOURCE],
        "filters": {"source": SOURCE},
        "retrieval": "local",
        "limit": 20,
    }
    assert browse in mock.sent and not mock.errors

    def capture(label):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
        if output and not limited:
            page.screenshot(path=output / f"{browser.browser_type.name}-{width}-{label}.png")

    def send(target, results, *, tap=False):
        mock.rows = results
        count = len(mock.sent)
        with page.expect_response(SEARCH):
            target.tap() if tap else target.press("Enter")
        expect(view.locator(".results")).to_have_attribute("aria-busy", "false")
        assert len(mock.sent) == count + 1
        return mock.sent[-1]

    def close():
        page.keyboard.press("Escape")
        expect(pop).to_have_count(0)

    expect(rows.first).to_contain_text("原站分类待确认")
    expect(rows.first).to_contain_text("重点测试项")
    expect(rows.first).to_contain_text("带按键的演示板")
    link = rows.first.get_by_role("link", name="查看内部来源")
    expect(link).to_have_attribute("href", TARGET)
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    expect(rows.last.get_by_role("link")).to_have_count(0)
    expect(rows.last).to_contain_text("敏感信息已替换")
    if limited:
        expect(button(nav, "嵌软规范")).to_have_attribute("aria-current", "page")
        expect(button(nav, "规格")).to_have_count(0)
        expect(button(view, "读正文")).to_have_count(0)
        expect(button(view, "查看原件")).to_have_count(0)
        expect(view.locator(".handbook-attachments")).to_have_count(0)
        send(button(view, "查询"), [PENDING])
        expect(view.locator(".handbook-attachments")).to_have_count(0)
        expect(view).not_to_contain_text("产品库候选手册")
        assert not mock.errors
        mock.account["search_collections"] = ["products-docs"]
        count = len(mock.sent)
        page.goto(ORIGIN + "/entry")
        page.goto(ORIGIN + "/#handbook")
        expect(button(nav, "搜索")).to_have_attribute("aria-current", "page")
        expect(center).to_have_count(0)
        expect(page.get_by_text("嵌软规范")).to_have_count(0)
        assert len(mock.sent) == count and not mock.errors
        page.close()
        return

    expect(button(center, "嵌软规范")).to_have_attribute("aria-current", "location")
    expect(view.locator(".handbook-attachments li")).to_have_count(2)
    expect(view.locator(".handbook-attachments")).to_contain_text("原图显示不全")
    manuals = view.get_by_role("list", name="手册收录状态")
    expect(manuals.get_by_role("listitem")).to_have_text(
        ["复用已收录版本Demo April", "型号不符，暂不提供Demo May", "待补充Demo June"]
    )
    expect(rows.nth(1)).not_to_contain_text("手册待复核")
    expect(page.locator(".brand img")).to_have_js_property("complete", True)
    assert page.locator(".brand img").evaluate("img => img.naturalWidth > 0")
    capture("directory")
    versions = button(center, "查看版本")
    versions.press("Enter")
    expect(pop).to_contain_text("已确认 2")
    expect(pop).to_contain_text("待确认 1")
    expect(pop).to_contain_text("待核对 2")
    close()
    expect(versions).to_be_focused()
    # Each attachment is resolved against the current file identity before use.
    manual = button(view, PIN["title"])
    manual.press("Enter")
    expect(pop).to_contain_text("限制复制")
    expect(button(pop, "读正文")).to_have_count(0)
    close()
    mock.pin = {**PIN, "sha256": "0" * 64}
    manual.press("Enter")
    expect(pop).to_contain_text("手册已变更或不可用")
    expect(button(pop, "下载")).to_have_count(0)
    close()
    button(view, IMAGE["title"]).click()
    expect(pop).to_contain_text("原图显示不全")
    button(pop, "预览图片").press("Enter")
    expect(page.locator(".picture-surface img")).to_be_visible()
    expect(pop.last).to_contain_text("原图显示不全")
    capture("diagram")
    page.keyboard.press("Escape")
    expect(pop).to_have_count(1)
    close()
    role.select_option("procedure")
    status.select_option("confirmed")
    expect(role).to_have_value("test")
    family.select_option("输入")
    priority.select_option("false")
    query.fill("按键测试规范")
    confirmed = passage(
        "示例按键检查",
        TEST["snippet"],
        handbook={"status": "confirmed", "important": False, "test_id": "example", "revision": 5},
    )
    submit = button(view, "查询")
    request = send(submit, [confirmed], tap=mobile)
    assert request == {
        **browse,
        "q": "按键测试规范",
        "filters": {"family": "输入", "role": "test"},
        "criteria": {"status": "confirmed", "important": False},
    }
    expect(rows).to_contain_text("原站分类已确认")
    expect(rows).not_to_contain_text("待核对")
    assert "按键" not in page.url
    citation = rows.locator(".citation summary")
    citation.press("Enter")
    expect(rows).to_contain_text("第 2–3 行")
    expect(rows.locator(".citation")).to_contain_text("原站测试项")
    expect(rows.locator(".citation")).to_contain_text("原站修订")
    original = rows.element_handle()
    refresh = button(view, "刷新结果")
    assert send(refresh, [confirmed]) == request
    expect(refresh).to_be_focused()
    assert original.evaluate("node => node.isConnected")
    expect(rows.locator(".citation")).to_have_attribute("open", "")
    capture("conditions")
    mock.ref = confirmed["citation"]
    read = button(rows, "读正文")
    read.press("Enter")
    expect(pop.locator(".line.marked")).to_have_count(2)
    expect(pop).to_contain_text("原站分类已确认")
    capture("read")
    close()
    expect(read).to_be_focused()
    mock.ref = {**REF, "sha256": "a" * 64}
    read.press("Enter")
    expect(pop).to_contain_text("正文与当前引用不一致")
    expect(pop.locator(".reading")).to_be_empty()
    close()
    assert send(refresh, [TEST]) == request
    expect(view).to_contain_text("测试项与筛选条件不一致")
    expect(rows).to_have_count(0)
    status.select_option("review")
    priority.select_option("true")
    assert send(query, [TEST])["criteria"] == {"status": "review", "important": True}
    role.select_option("chip")
    expect(status).to_have_value("")
    expect(priority).to_have_value("")
    assert "criteria" not in send(submit, [PENDING])
    matches = view.get_by_role("region", name="产品库候选手册")
    expect(matches.get_by_role("listitem")).to_have_count(1)
    expect(matches).to_contain_text("同文件名")
    expect(matches).to_contain_text("2 页")
    expect(matches).to_contain_text("SHA-256 " + MATCH["sha256"][:12])
    expect(matches).to_contain_text("仅限公司内部查阅")
    expect(rows).to_contain_text("待补充")
    expect(view.get_by_role("region", name="关联附件")).to_have_count(0)
    capture("candidates")
    alternative = button(matches, PIN["title"])
    mock.pin = {**PIN, "title": "Renamed.pdf"}
    alternative.press("Enter")
    expect(pop).to_contain_text("候选手册已变更或不可用")
    expect(button(pop, "下载")).to_have_count(0)
    close()
    mock.pin = {**PIN, "distribution_notice": MATCH["distribution_notice"]}
    alternative.press("Enter")
    expect(pop).to_contain_text("限制复制")
    close()
    peer = {**MATCH, "pages": 84, "asset_id": "peer", "sha256": "7" * 64}
    options = {**PENDING["citation"]["handbook"], "catalog_matches": [MATCH, peer]}
    both = {**PENDING, "citation": {**PENDING["citation"], "handbook": options}}
    send(submit, [both])
    expect(matches.get_by_role("listitem")).to_have_count(1)
    expect(matches.locator(".catalog-name")).to_have_text(MATCH["filename"])
    expect(matches.get_by_role("button")).to_have_count(2)
    expect(matches).to_contain_text("84 页")
    capture("versions")
    matches.get_by_role("button").first.press("Enter")
    expect(pop).to_contain_text("限制复制")
    close()
    assert "criteria" not in send(submit, [])
    expect(view).to_contain_text("没有符合条件的结果")
    assert send(button(view, "重置"), [TEST]) == browse
    role.select_option("test")
    assert send(submit, 503)["criteria"] == {}
    expect(view).to_contain_text("查询服务暂不可用")
    unreviewed = passage("演示", "<b>仅文本</b>", handbook={"status": "unreviewed"})
    assert send(button(view, "重试"), [unreviewed])["criteria"] == {}
    expect(rows).to_contain_text("原站分类待核对")
    expect(rows.locator("b")).to_have_count(0)
    bad = [
        "javascript:invalid",
        "https://u@handbook.invalid/",
        TARGET + "?a=b",
        "https://handbook.invalid/../",
        "https:///demo/",
        "https://handbook.invalid/%0A/",
    ]
    send(refresh, [passage("演示", "样例", source_url=url) for url in bad])
    expect(rows).to_have_count(len(bad))
    expect(view.locator(".guide-link")).to_have_count(0)
    role.select_option("manual")
    req = send(submit, [PDF])
    assert req["filters"] == {"role": "manual"} and "criteria" not in req
    button(view, "读第 2 页").press("Enter")
    expect(pop.locator(".line.marked")).to_contain_text(PDF["snippet"])
    expect(pop).to_contain_text("仅限公司内部查阅")
    expect(button(pop, "下载 PDF")).to_have_count(0)
    close()
    catalog = button(center, "刷新目录")
    mock.catalog = 403
    catalog.press("Enter")
    expect(center).to_contain_text("当前身份没有此操作权限")
    expect(rows).to_have_count(0)
    expect(status).to_be_disabled()
    mock.catalog = CATALOG
    mock.rows = [TEST]
    button(center, "重试").press("Enter")
    expect(status).to_be_enabled()
    expect(rows).to_have_count(1)
    button(nav, "搜索").press("Enter")
    search = page.locator("section.search")
    semantic = search.get_by_role("radio", name="语义")
    semantic.check()
    with page.expect_response(SEARCH):
        page.locator(".suggestions button").filter(has_text="按键测试规范").press("Enter")
    assert mock.sent[-1]["collections"] == [SOURCE] and mock.sent[-1]["retrieval"] == "local"
    expect(semantic).to_have_count(0)
    expect(search).to_contain_text("嵌软规范仅在本地检索")
    expect(search.locator(".route-report")).to_contain_text("在本地检索嵌软规范")
    expect(search.locator(".evidence")).to_contain_text("原站分类待确认")
    capture("search")
    search.get_by_role("link", name="按分类和审核状态筛选").press("Enter")
    expect(view).to_be_visible()
    button(nav, "搜索").press("Enter")
    search.get_by_label("查询集合").select_option("products-docs")
    expect(semantic).to_be_checked()
    expect(search.locator(".evidence")).to_have_count(0)
    assert not mock.errors, mock.errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", choices=WIDTHS, type=int, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, mode=0o700, exist_ok=True)
    with sync_playwright() as pw:
        for name in args.browser or ("chromium", "firefox", "webkit"):
            with closing(getattr(pw, name).launch()) as browser:
                for width in args.width or WIDTHS:
                    visit(browser, width, args.screenshots)
                    print(name, browser.version, width, "passed", flush=True)
                visit(browser, 320, args.screenshots, limited=True)
                print(name, "separate grants passed", flush=True)


if __name__ == "__main__":
    main()
