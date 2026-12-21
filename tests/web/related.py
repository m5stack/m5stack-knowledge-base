"""Offline browser regression for the opt-in same-model passage review."""

import argparse
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .usability import CITATION, FACT, ORIGIN, PRODUCT, Fixture, assert_visible, button, login
else:
    from usability import CITATION, FACT, ORIGIN, PRODUCT, Fixture, assert_visible, button, login

LABEL = "查看同型号相关原文"
MISSING = {
    "outcome": "not_found",
    "resolved_filters": {"product": PRODUCT},
    "results": [],
    "total": 0,
}
PARTIAL = {
    **MISSING,
    "outcome": "insufficient_evidence",
    "resolved_filters": {"sku": "D-012"},
    "coverage": {"missing_attributes": {PRODUCT: ["runtime"]}},
    "results": [FACT],
    "total": 1,
}
PASSAGE = {
    "type": "passage",
    "product": PRODUCT,
    "heading": "供电方式",
    "review_required": True,
    "snippet": FACT["snippet"],
    "citation": CITATION,
}
REVIEW = {**MISSING, "outcome": "found", "related": True, "results": [PASSAGE], "total": 1}


class Catalog(Fixture):
    def __init__(self, page, limited):
        self.sent = []
        self.reply = MISSING
        self.pending = None
        super().__init__(page, limited=limited)

    def route(self, route):
        r = route.request
        if r.url == ORIGIN + "/api/v1/session" and r.method == "DELETE":
            self.logged_in = False
            return route.fulfill(json={})
        if r.url == ORIGIN + "/api/v1/search":
            assert r.method == "POST" and r.headers.get("x-kb-request") == "web"
            self.sent.append(r.post_data_json)
            if self.reply is None:
                self.pending = route
                return
            if self.reply == 401:
                self.logged_in = False
                return route.fulfill(status=401, json={})
            return route.fulfill(json=self.reply)
        return super().route(route)


def check(browser, width, shots, limited=False):
    page = browser.new_page(
        viewport={"width": width, "height": 568 if width == 320 else 900},
        reduced_motion="reduce",
        service_workers="block",
    )
    page.set_default_timeout(4000)
    server = Catalog(page, limited)
    login(page)
    button(page, "搜索").press("Enter")
    q = page.get_by_role("searchbox", name="搜索内容")
    form = page.locator(".query:visible")
    results = page.locator(".results:visible")
    review = page.get_by_role("region", name="同型号相关原文")
    show = button(page, LABEL)
    back = button(page, "返回原查询")
    tab = "Alt+Tab" if sys.platform == "darwin" and browser.browser_type.name == "webkit" else "Tab"

    def capture(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if shots and not limited:
            page.screenshot(path=shots / f"{browser.browser_type.name}-{width}-{name}.png")

    def submit(data, question="DemoBoard Pro 能给外设供多少电？"):
        server.reply = data
        n = len(server.sent)
        q.fill(question)
        with page.expect_response("**/api/v1/search"):
            q.press("Enter")
        expect(results).to_have_attribute("aria-busy", "false")
        assert len(server.sent) == n + 1 and "related" not in server.sent[-1]
        return server.sent[-1]

    def open_review(data=REVIEW):
        server.reply = data
        original = server.sent[-1]
        n = len(server.sent)
        with page.expect_request("**/api/v1/search"):
            show.press("Enter")
        if data is None:
            expect(button(page, "取消查看")).to_be_visible()
        elif data == 401:
            expect(page.locator("#login")).to_be_visible()
        else:
            expect(back).to_be_visible()
        assert len(server.sent) == n + 1 and server.sent[-1] == {**original, "related": True}

    # An ordinary search has a filled-out scope even when no passage matches.
    form.locator("[name=collection]").select_option("products-docs")
    drawer = form.locator("button[aria-controls=search-filters]")
    drawer.click()
    form.locator("[name=hardware_version]").fill("v2")
    form.locator("[name=limit]").select_option("5")
    form.locator("[name=include_history]").check()
    assert submit(MISSING)["include_history"] is True
    expect(show).to_have_count(0)
    form.locator("[name=include_history]").uncheck()
    submit(MISSING, "")
    expect(show).to_have_count(0)
    drawer.click()
    before = len(server.sent)
    ordinary = submit(MISSING)
    assert ordinary == {
        "q": q.input_value(),
        "collections": ["products-docs"],
        "filters": {"hardware_version": "v2"},
        "include_history": False,
        "limit": 5,
    }
    expect(show).to_be_visible()
    expect(review).to_have_count(0)
    assert_visible(show)
    capture("offer")
    page.keyboard.press(tab)
    expect(button(results, "刷新结果")).to_be_focused()
    page.keyboard.press(tab)
    expect(show).to_be_focused()
    open_review()
    expect(back).to_be_focused()
    expect(review).to_contain_text("仅供核对，不代表已确认数值")
    expect(review).not_to_contain_text("相关规格原文")
    expect(review.locator("blockquote")).to_have_text(PASSAGE["snippet"])
    expect(review.locator(".fact-value")).to_have_count(0)
    expect(review).to_contain_text("修订 3")
    expect(review).to_contain_text("第 17 行")
    assert_visible(back)
    assert_visible(review.locator("blockquote"))
    capture("review")

    if limited:
        expect(button(review, "读正文")).to_have_count(0)
        expect(button(review, "查看原件")).to_have_count(0)
        assert server.calls == ["/me", "/me"]
    else:
        page.keyboard.press(tab)
        expect(review.locator("summary")).to_be_focused()
        page.keyboard.press(tab)
        read = button(review, "读正文")
        expect(read).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator(".marked")).to_contain_text(PASSAGE["snippet"])
        capture("citation")
        page.go_back()
        expect(read).to_be_focused()
        expect(button(review, "查看原件")).to_be_visible()
    back.press("Enter")
    expect(show).to_be_focused()
    expect(results).to_contain_text("没有符合条件的结果")
    expect(review).to_have_count(0)
    assert len(server.sent) == before + 2
    if limited:
        assert not server.errors, server.errors
        page.close()
        return

    submit(PARTIAL)
    expect(results).to_contain_text("缺少续航时间的证据")
    expect(results.locator(".fact-value")).to_be_visible()
    sku_review = {**REVIEW, "resolved_filters": PARTIAL["resolved_filters"]}
    open_review(
        {**sku_review, "results": [{**PASSAGE, "value": "伪造值", "snippet": "输入端 <b>5 V</b>"}]}
    )
    expect(review).not_to_contain_text("伪造值")
    expect(review.locator("blockquote")).to_have_text("输入端 <b>5 V</b>")
    expect(review.locator("b")).to_have_count(0)
    back.click()
    expect(results.locator(".fact-value")).to_be_visible()
    expect(results.locator(".fact-value")).to_have_text("5 V")
    capture("restored")
    if width == 320:
        submit(MISSING)
        open_review(None)
        button(page, "账户和退出登录").click()
        button(page, "退出登录").click()
        expect(page.locator("#login")).to_be_visible()
        server.pending.fulfill(json=REVIEW)
        expect(page.locator("body")).not_to_contain_text(PRODUCT)
        assert not server.errors, server.errors
        page.close()
        return

    for extra in (
        {"outcome": "found"},
        {"outcome": "ambiguous"},
        {"outcome": "conflict"},
        {"related": True},
        {"degraded": "index_unavailable"},
        {"clarification": "请补充版本。"},
        {"resolved_filters": {}},
        {"resolved_filters": {"product": "  "}},
        *(
            {"resolved_filters": {"product": PRODUCT, k: v}}
            for k, v in (
                ("products", [PRODUCT, "DemoBoard Lite"]),
                ("series", "DemoBoard"),
                ("attribute", "runtime"),
            )
        ),
    ):
        submit({**MISSING, **extra})
        expect(show).to_have_count(0)

    submit({**MISSING, "outcome": "found", "results": [PASSAGE]})
    expect(results).to_contain_text("相关规格原文，请核对字段和适用条件。")
    submit(MISSING)
    open_review({**MISSING, "related": True})
    expect(review).to_contain_text("未找到可供核对")
    submit(MISSING)
    open_review({**REVIEW, "outcome": "degraded"})
    expect(review).to_contain_text("暂时无法完整检索")
    expect(review.locator("article")).to_have_count(0)
    for data in (
        MISSING,
        {**REVIEW, "results": [FACT]},
        {**REVIEW, "results": [PASSAGE, {**PASSAGE, "citation": {}}]},
        {**REVIEW, "results": [{**PASSAGE, "review_required": False}]},
        {**REVIEW, "resolved_filters": {"product": "DemoBoard Lite"}},
        {**REVIEW, "results": [{**PASSAGE, "citation": {**CITATION, "line_start": 0}}]},
        {
            **REVIEW,
            "total": 2,
            "results": [PASSAGE, {**PASSAGE, "citation": {**CITATION, "asset_id": "different"}}],
        },
    ):
        submit(MISSING)
        open_review(data)
        expect(review).to_contain_text("无法核对")
        expect(review.locator("article")).to_have_count(0)

    submit({**PARTIAL, "total": 2})
    with page.expect_response("**/api/v1/search"):
        button(results, "加载更多").click()
    expect(results).to_have_attribute("aria-busy", "false")
    assert server.sent[-1]["limit"] == 6
    open_review(sku_review)
    expect(button(results, "加载更多")).to_have_count(0)
    back.click()
    expect(button(results, "加载更多")).to_be_visible()
    submit(MISSING)
    open_review(None)
    button(results, "取消查看").click()
    server.pending.fulfill(json=REVIEW)
    expect(show).to_be_visible()
    expect(review).to_have_count(0)
    server.reply = MISSING
    with page.expect_response("**/api/v1/search"):
        button(results, "刷新结果").click()
    expect(show).to_be_visible()
    assert server.sent[-1] == ordinary
    open_review(None)
    drawer.click()
    form.locator("[name=hardware_version]").fill("v3")
    expect(review).to_have_count(0)
    expect(show).to_have_count(0)
    server.pending.fulfill(json=REVIEW)
    submit(MISSING)
    open_review(None)
    submit({**MISSING, "outcome": "found", "results": [FACT]}, "换一个问题")
    server.pending.fulfill(json=REVIEW)
    expect(results.locator(".fact-value")).to_have_text("5 V")
    expect(review).to_have_count(0)

    for section, mode, title in (("规格", "facts", "查询规格"), ("文件", "files", "查找文件")):
        reply = {**MISSING, "files": MISSING} if mode == "files" else MISSING
        page.route("**/api/v1/search", lambda route, *, body=reply: route.fulfill(json=body), times=1)
        button(page, section).click()
        query = page.get_by_role("searchbox", name=title)
        query.fill(PRODUCT)
        with page.expect_response("**/api/v1/search") as response:
            query.press("Enter")
        assert response.value.request.post_data_json["mode"] == mode
        expect(results).to_have_attribute("aria-busy", "false")
        expect(show).to_have_count(0)
    button(page, "搜索").click()
    submit(MISSING)
    open_review(401)
    expect(page.locator("body")).not_to_contain_text(PRODUCT)
    assert not server.errors, server.errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for name in args.browser or ("chromium", "firefox", "webkit"):
            browser = getattr(pw, name).launch()
            for width, limited in ((320, False), (1440, False), (320, True)):
                check(browser, width, args.screenshots, limited)
                print(name, width, "search only" if limited else "reader", "passed")
            browser.close()


if __name__ == "__main__":
    main()
