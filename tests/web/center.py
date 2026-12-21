"""Opt-in browser checks of the documentation center against a disposable LAN service.

Synthetic documents and identities. Faults and a removed category use intercepted responses.
"""

import argparse
import json
import os
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright

from kb.access import Policy, bootstrap, issue
from kb.db import Store, now, transaction
from kb.originals import publish, stage
from kb.worker import run
from tests.web.browser import WIDTHS, btn, login
from tests.web.lan import service

DOCS = "docs-center"
INTERNAL = "internal-docs"
ORIGIN = "https://handbook.invalid"
KEYS = "入门/01.md"
STAFF_PAGES = {
    KEYS: ("service", "# 申请 API Key\n\n填写示例表单，提交后查看申请进度。\n"),
    "入门/02.md": ("tutorial", "# 选择 AI 工具\n\n按任务类型选择合适的 AI 工具。\n"),
    "入门/03.md": ("example", "# 示例配置\n\n示例值 [REDACTED]。\n"),
    **{f"示例/{i:02}.md": ("guide", f"# 演示指南 {i}\n\n切换到第 {i} 个示例。\n") for i in range(20)},
}
REVISION = "a" * 40
START = "zh_CN/guide/ezdata2/第一步 + 开始.md"
PUBLIC = "https://docs.m5stack.com/" + quote(START[:-3], safe="/")
COPY = "zh_CN/guide/ezdata2/example.md"
MASKED = b"# Example\n\n[REDACTED] Test value.\n"
CATALOGS = {
    "json/download.json": ("multi", "download", "service", "en/download"),
    "json/start_page_cn.json": ("zh_CN", "start", "guide", "zh_CN/start"),
    "json/start_page_en.json": ("en", "start", "guide", "en/start"),
    "json/start_page_ja.json": ("ja", "start", "guide", "ja/start"),
}


def catalog_data(family):
    item = {"Name": "Sample", "Link": "https://example.invalid"}
    data = (
        {"resource": {"Tools": {"list": [item]}}}
        if family == "download"
        else {"Contents": [{"category": "Guide", "detail": [{"title": "Quick start"}]}]}
    )
    return json.dumps(data, indent=2).encode()


PAGES = {
    START: ("service", "# EzData2 快速上手\n\n## 配置示例\n\n输入确认码后启用测试模式。\n".encode()),
    COPY: ("example", MASKED),
    "en/arduino/camera.md": ("tutorial", b"# CoreS3 Camera\n\nArduino example for the camera.\n"),
    "ja/uiflow/serial.md": ("guide", "# M5Burner ガイド\n\nシリアルの使い方\n".encode()),
    **{path: (parts[2], catalog_data(parts[1])) for path, parts in CATALOGS.items()},
    **{
        f"en/protocol/port-{i}.md": ("reference", f"# Serial Port {i}\n\nProtocol.\n".encode())
        for i in range(22)
    },
    **{
        f"en/protocol/setup-{i}.md": ("guide", f"# Network Setup {i}\n\nConfiguration.\n".encode())
        for i in range(82)
    },
}


def seed(store):
    bootstrap(store)
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (DOCS,))
        for i, (path, (role, data)) in enumerate(PAGES.items()):
            locale, family = CATALOGS[path][:2] if path in CATALOGS else path.split("/")[:2]
            metadata = {
                "path": path,
                "path_in_repo": "static/" + path,
                "source": DOCS,
                "source_rev": REVISION,
                "locale": locale,
                "role": role,
                "family": family,
                "title": path if path in CATALOGS else data.splitlines()[0].decode().removeprefix("# "),
            }
            if path == COPY:
                metadata["original_sha256"] = "b" * 64
            publish(db, DOCS, f"sample-{i}", metadata, stage(store, path, data))
        db.execute(
            "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("fixture", DOCS, DOCS, REVISION, "test", "c" * 64, len(PAGES), 1, now()),
        )
        db.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (INTERNAL,))
        for i, (path, (role, text)) in enumerate(STAFF_PAGES.items()):
            metadata = {
                "source": INTERNAL,
                "repo": INTERNAL,
                "source_rev": "d" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "family": path.split("/")[0],
                "title": text.splitlines()[0][2:],
                "locale": "zh_CN",
                "role": role,
            }
            if "[REDACTED]" in text:
                metadata["original_sha256"] = "e" * 64
            publish(db, INTERNAL, f"intro-{i}", metadata, stage(store, path, text.encode()))
        identities = [
            Policy(name="staff-search", scopes=["search"], search_collections=[INTERNAL]),
            Policy(
                name="dual",
                scopes=["search", "text.read", "files.read"],
                search_collections=[DOCS, INTERNAL],
                text_collections=[INTERNAL],
                files_collections=[INTERNAL],
            ),
            Policy(name="search", scopes=["search"], search_collections=[DOCS]),
            Policy(name="outside", scopes=["search"], search_collections=["products-docs"]),
            Policy(
                name="管理与协作的临时身份",
                scopes=["files.read", "text.read", "search", "write", "admin.write"],
                files_collections=[DOCS],
                text_collections=[DOCS],
                search_collections=[DOCS, INTERNAL, "products-docs", "rules"],
                write_collections=["progress"],
            ),
        ]
        users = {p.name: issue(db, p, actor="local") for p in identities}
    assert run(store, once=True) == {"ready": len(PAGES) + len(STAFF_PAGES)}
    return users


def staff_documents(page, origin, calls, width, dual, capture):
    endpoint = origin + "/api/v1/search"
    start = len(calls)
    expect(btn(page, "搜索")).to_have_attribute("aria-current", "page")
    entry = btn(page.locator("#sections"), "文档中心")
    expect(entry).to_be_visible()
    expect(btn(page.locator("#sections"), "产品教程")).to_have_count(0)
    example = page.locator(".suggestions button").filter(has_text="如何申请 API Key？")
    with page.expect_response(endpoint) as reply:
        example.tap() if width <= 390 else example.press("Enter")
    assert reply.value.request.post_data_json["collections"] == [INTERNAL]
    assert reply.value.json()["retrieval"]["reason"] == "internal_docs"
    expect(page.locator(".search .evidence").first).to_contain_text("填写示例表单")
    assert [p for p in calls[start:] if p.startswith("/api/")] == ["/api/v1/search"]

    def catalog(reply):
        return reply.url == endpoint and reply.request.post_data_json.get("mode") == "catalog"

    def browse(reply):
        return reply.url == endpoint and reply.request.post_data_json.get("filters") == {
            "source": INTERNAL
        }

    center = page.locator("section.center")
    with page.expect_response(catalog) as inventory, page.expect_response(browse) as listing:
        if dual:
            page.goto(origin + "/#center")
        elif width <= 390:
            entry.tap()
        else:
            entry.press("Enter")
    assert inventory.value.request.post_data_json == {"mode": "catalog", "collections": [INTERNAL]}
    assert inventory.value.json()["catalog"]["total"] == len(STAFF_PAGES)
    first = listing.value.request.post_data_json
    assert first == {
        "q": "",
        "mode": "search",
        "filters": {"source": INTERNAL},
        "collections": [INTERNAL],
        "limit": 20,
        "retrieval": "local",
    }
    expect(entry).to_have_attribute("aria-current", "page")
    expect(page).to_have_title("文档中心 · M5Stack 企业知识库")
    expect(center.locator("h1")).to_have_text("文档中心")
    expect(center.locator(".heading")).to_contain_text(f"{len(STAFF_PAGES)} 篇")
    expect(center.locator(".toolbar:visible")).to_contain_text("全部文档")
    articles = center.locator(".internal-docs article.evidence")
    expect(articles).to_have_count(20)
    expect(articles.first).to_contain_text("填写示例表单")
    expect(articles.first).to_contain_text("入门 · 服务")
    expect(articles.first.locator(".score-details")).to_have_count(0)
    link = articles.first.get_by_role("link", name="查看内部来源")
    expect(link).to_have_attribute("href", ORIGIN + "/docs/" + quote(KEYS))
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    expect(link).to_have_attribute("referrerpolicy", "no-referrer")
    masked = articles.filter(has_text="示例配置")
    expect(masked.locator(".copy-note")).to_be_visible()
    expect(masked.get_by_role("link")).to_have_count(0)
    capture("staff" if dual else "search-only")
    citation = articles.first.locator(".citation")
    citation.locator("summary").press("Enter")
    expect(citation).to_contain_text("第 3 行")
    expect(citation).to_contain_text(KEYS)
    capture("staff-citation" if dual else "search-only-citation")
    saved = articles.first.element_handle()
    with page.expect_response(browse):
        btn(center, "刷新结果").press("Enter")
    expect(center.locator(".results")).to_have_attribute("aria-busy", "false")
    expect(btn(center, "刷新结果")).to_be_focused()
    assert saved.evaluate("item => item.isConnected")
    expect(citation).to_have_attribute("open", "")
    citation.locator("summary").click()
    with page.expect_response(browse) as following:
        btn(center, "加载更多").click()
    assert following.value.request.post_data_json == {**first, "limit": 40}
    expect(articles).to_have_count(len(STAFF_PAGES))
    assert len(set(articles.locator("h3").all_text_contents())) == len(STAFF_PAGES)
    assert "/api/v1/center" not in calls[start:]
    if not dual:
        expect(center.get_by_role("navigation", name="文档来源")).to_have_count(0)
        for label in ("读正文", "查看原件", "查看副本"):
            expect(btn(center, label)).to_have_count(0)
        assert not any(path.startswith(("/api/v1/files", "/api/v1/docs")) for path in calls[start:])
    else:
        read = btn(articles.first, "读正文")
        read.press("Enter")
        panel = page.get_by_role("dialog", name="阅读正文")
        expect(panel.locator(".marked")).to_contain_text(["填写示例表单"])
        assert any("line=3" in path and "asset_id=" in path for path in calls[start:])
        page.keyboard.press("Escape")
        expect(read).to_be_focused()
        expect(btn(articles.first, "查看原件")).to_be_visible()
        expect(btn(masked, "查看副本")).to_be_visible()
    q = center.get_by_role("searchbox", name="搜索内部文档")
    q.fill("怎么选择 AI 工具？")
    with page.expect_response(endpoint) as answer:
        q.press("Enter")
    assert answer.value.request.post_data_json == {**first, "q": "怎么选择 AI 工具？", "filters": {}}
    expect(articles.first).to_contain_text("按任务类型")
    expect(center.locator(".route-report:visible")).to_contain_text("检索内部文档")
    if dual:
        public = btn(center, "产品教程")
        staff = btn(center, "内部文档")
        public.tap() if width <= 390 else public.press("Enter")
        expect(public).to_have_attribute("aria-current", "location")
        expect(center.get_by_role("searchbox")).to_have_accessible_name("搜索产品教程")
        expect(center.get_by_role("searchbox")).to_have_value("")
        btn(center, "EzData2 快速上手").click()
        expect(center.locator(".docs-center article").first).to_contain_text("EzData2")
        expect(btn(center, "读正文")).to_have_count(0)
        staff.press("Enter")
        expect(staff).to_be_focused()
        expect(q).to_have_value("怎么选择 AI 工具？")
        expect(articles.first).to_be_visible()
        page.goto(origin + "/#tutorials")
        expect(public).to_have_attribute("aria-current", "location")
        expect(center.get_by_role("searchbox")).to_have_value("EzData2 快速上手")
        page.goto(origin + "/#center")
        expect(staff).to_have_attribute("aria-current", "location")
        expect(q).to_have_value("怎么选择 AI 工具？")
    q.fill("")
    center.locator(".internal-docs select[name=family]").select_option("入门")
    q.press("Enter")
    expect(articles).to_have_count(3)
    btn(center, "重置").click()
    expect(articles).to_have_count(20)
    if not dual:
        page.goto(origin + "/#tutorials")
        expect(entry).to_have_attribute("aria-current", "page")
        assert "/api/v1/center" not in calls[start:]


def journey(browser, origin, auth, width, output):
    with closing(
        browser.new_context(
            locale="zh-CN",
            viewport={"width": width, "height": 780 if width <= 390 else 940},
            has_touch=width <= 390,
            reduced_motion="reduce" if width <= 390 else "no-preference",
            service_workers="block",
        )
    ) as context:
        errors = []
        calls = []

        def observe(route):
            req = route.request
            if not req.url.startswith(origin + "/") or "authorization" in req.headers:
                errors.append("unexpected request")
                return route.abort()
            calls.append(req.url.removeprefix(origin))
            route.continue_()

        context.route("**/*", observe)
        page = context.new_page()
        page.on("pageerror", lambda _: errors.append("script"))
        page.set_default_timeout(7000)

        def capture(label):
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
            assert page.locator("#sections").evaluate(
                """el => el.scrollWidth <= el.clientWidth && [...el.children].every(
                    b => b.scrollWidth <= b.clientWidth + 1 && b.offsetHeight <= 64
                )"""
            ), label
            if output:
                page.screenshot(path=output / f"{browser.browser_type.name}-{width}-{label}.png")

        page.goto(origin)
        entry = btn(page, "产品教程")
        expect(entry).to_be_in_viewport()
        assert "/api/v1/center" not in calls
        page.route("**/api/v1/center", lambda r: r.fulfill(status=503), times=1)
        entry.tap() if width <= 390 else entry.press("Enter")
        center = page.locator("section.center")
        expect(center.locator(".heading .error")).to_be_visible()
        btn(center, "重试").click()
        expect(entry).to_have_attribute("aria-current", "page")
        version = btn(center, "查看版本")
        reload = btn(center, "刷新目录")
        expect(center.locator(".heading")).to_contain_text(f"{len(PAGES)} 篇")
        expect(reload.locator("svg")).to_be_visible()
        expect(page.locator(".brand img")).to_be_visible()
        assert page.locator(".brand img").evaluate("image => image.naturalWidth > 0")
        assert page.locator('link[rel="icon"]').get_attribute("href") == "/static/favicon.ico"
        expect(page).to_have_title("产品教程 · M5Stack 企业知识库")
        expect(center.get_by_role("heading", level=1)).to_have_text("产品教程与服务")
        capture("start")
        version.press("Enter")
        panel = page.get_by_role("dialog")
        expect(panel).to_contain_text(REVISION)
        expect(panel).to_contain_text("c" * 64)
        capture("version")
        expect(panel).to_contain_text("1 篇")
        page.keyboard.press("Escape")
        expect(version).to_be_focused()
        q = center.get_by_role("searchbox")
        filters = {key: center.locator(f"select[name={key}]") for key in ("locale", "role", "family")}
        items = center.locator("article.evidence")
        btn(center, "EzData2 快速上手").click()
        expect(items.first).to_contain_text("EzData2 快速上手")
        expect(center.locator(".route-report")).to_contain_text("本地检索")
        query = "确认码"
        q.fill(query)
        choices = {"locale": "zh_CN", "role": "service", "family": "guide"}
        for key, value in choices.items():
            filters[key].select_option(value)
        page.route("**/api/v1/search", lambda r: r.fulfill(status=503), times=1)
        q.press("Enter")
        expect(center.locator(".results .error")).to_be_visible()
        with page.expect_response(origin + "/api/v1/search") as response:
            btn(center, "重试").click()
        args = response.value.request.post_data_json
        assert args["q"] == query and args["filters"] == choices
        assert args["collections"] == [DOCS] and args["retrieval"] == "local"
        expect(items).to_have_count(1)
        expect(items).to_contain_text("服务 · 简体中文 · 开发指南")
        expect(items).to_contain_text("确认码")
        expect(items.locator(".score-details")).to_contain_text("标题覆盖 0%")
        expect(items.locator(".score-details")).to_contain_text("正文覆盖 100%")
        expect(q).to_have_value(query)
        with page.expect_response(origin + "/api/v1/center") as inventory:
            reload.press("Enter")
        expect(reload).to_have_attribute("aria-busy", "false")
        expect(reload).to_be_focused()
        for key, value in choices.items():
            expect(filters[key]).to_have_value(value)
            expect(filters[key].locator(f'option[value="{value}"]')).to_have_count(1)
        public = items.get_by_role("link", name="查看在线版")
        expect(public).to_have_attribute("href", PUBLIC)
        expect(public).to_have_attribute("rel", "noopener noreferrer")
        expect(items.locator(".copy-note")).to_have_count(0)
        capture("matched")
        read = btn(items, "读正文")
        read.press("Enter")
        expect(panel.locator(".marked")).to_contain_text(["确认码"])
        expect(panel.locator(".marked").first).to_be_in_viewport()
        assert any("line=5" in url and "asset_id=" in url for url in calls)
        capture("read")
        page.keyboard.press("Escape")
        expect(read).to_be_focused()
        btn(items, "查看原件").click()
        expect(panel.get_by_role("link", name="查看在线版")).to_have_attribute("href", PUBLIC)
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)
        # A link is only for the document it was generated from. Treat the
        # stored text as data even when it looks like an HTML element.
        if width == 320:
            forged = response.value.json()
            entry_data = forged["results"][0]
            entry_data["snippet"] = '<img src="https://example.invalid/secret">'
            for url in ("https://example.invalid", "https://docs.m5stack.com/en/other"):
                entry_data["citation"]["source_url"] = url
                page.route("**/api/v1/search", lambda r: r.fulfill(json=forged), times=1)
                with page.expect_response(origin + "/api/v1/search"):
                    btn(center, "刷新结果").press("Enter")
                expect(center.locator(".results")).to_have_attribute("aria-busy", "false")
                expect(items).to_contain_text("<img")
                expect(items.locator("img, a")).to_have_count(0)
        q.fill("")
        filters["role"].select_option("example")
        q.press("Enter")
        expect(items.locator(".copy-note")).to_contain_text("脱敏副本")
        expect(center).to_contain_text("分类浏览")
        expect(items.locator(".score-details")).to_have_count(0)
        expect(center.locator(".route-report")).to_be_empty()
        expect(items).to_contain_text("SHA-256")
        expect(items.get_by_role("link")).to_have_count(0)
        btn(items, "读正文").click()
        expect(panel.locator(".copy-note")).to_be_visible()
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)
        btn(items, "查看副本").click()
        expect(panel).to_have_accessible_name("脱敏副本详情")
        expect(panel).not_to_contain_text("b" * 64)
        expect(btn(panel, "下载")).to_have_count(0)
        expect(panel.get_by_role("link")).to_have_count(0)
        capture("copy")
        with page.expect_download() as received:
            btn(panel, "下载副本").click()
        assert received.value.path().read_bytes() == MASKED
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)
        filters["locale"].select_option("en")
        filters["role"].select_option("reference")
        q.press("Enter")
        expect(center.locator(".empty")).to_contain_text("没有符合条件")
        filters["family"].select_option("protocol")
        q.press("Enter")
        expect(items).to_have_count(20)
        btn(center, "加载更多").click()
        expect(items).to_have_count(22)
        saved = items.first.element_handle()
        refresh = btn(center, "刷新结果")
        with page.expect_response(origin + "/api/v1/search"):
            refresh.press("Enter")
        expect(center.locator(".results")).to_have_attribute("aria-busy", "false")
        expect(refresh).to_be_focused()
        assert saved.evaluate("item => item.isConnected")
        if width == 320:
            filters["role"].select_option("")
            q.press("Enter")
            expect(center).to_contain_text("最多显示前 100 项")
            expect(center).to_contain_text("「文件」中的「产品教程」")
            for count in (40, 60, 80, 100):
                btn(center, "加载更多").click()
                expect(items).to_have_count(count)
            expect(btn(center, "加载更多")).to_be_hidden()
        # When a refreshed directory retires the selected category, preserve
        # the exact filter and discard results for the earlier snapshot.
        changed = inventory.value.json()
        changed["source_rev"] = "d" * 40
        changed["facets"]["family"].pop("protocol")
        page.route("**/api/v1/center", lambda r: r.fulfill(json=changed), times=1)
        with page.expect_response(origin + "/api/v1/center"):
            reload.press("Enter")
        expect(items).to_have_count(0)
        expect(filters["family"]).to_have_value("protocol")
        expect(filters["family"].locator("option:checked")).to_contain_text("· 0")
        btn(center, "重置").click()
        expect(items).to_have_count(0)
        for field in filters.values():
            expect(field).to_have_value("")
        for path, (locale, family, _, target) in CATALOGS.items():
            filters["locale"].select_option(locale)
            filters["family"].select_option(family)
            q.press("Enter")
            online = items.get_by_role("link", name="查看在线版")
            expect(online).to_have_attribute("href", "https://docs.m5stack.com/" + target)
            expect(items).to_contain_text("JSON")
            expect(items).to_contain_text(path)
            if family == "download":
                btn(items, "查看目录文件").click()
                expect(panel).to_contain_text("软件链接目录")
                with page.expect_download() as received:
                    btn(panel, "下载目录").click()
                assert received.value.path().read_bytes() == PAGES[path][1]
                page.keyboard.press("Escape")
                expect(panel).to_have_count(0)
                capture("catalog")
        page.goto(origin + "/#center")
        expect(entry).to_have_attribute("aria-current", "page")
        btn(page, "MCP 与 Skill 接入").click()
        btn(page, "检查当前工具").click()
        expect(page.locator(".tool-list")).to_contain_text("docs_center")
        btn(page, "文件").click()
        page.locator(".query:visible select[name=collection]").select_option(DOCS)
        files = page.locator(".query:visible")
        files.locator("button[aria-controls]").click()
        files.locator('input[name="selection"]').check()
        files.get_by_role("searchbox").fill("EzData2")
        files.get_by_role("searchbox").press("Enter")
        expect(page.locator(".matches:visible")).to_contain_text("EzData2 快速上手")
        copy = page.locator("article.file-row").filter(has_text="脱敏副本")
        expect(btn(copy, "下载副本")).to_be_visible()
        copy.locator(".batch-check input").check()
        btn(page, "批量取件").click()
        expect(panel.locator(".copy-note")).to_have_text(
            "脱敏副本疑似密钥已替换，保留原行号。大小与 SHA-256 均以副本为准。"
        )
        expect(panel.locator(".batch-list")).to_contain_text("脱敏副本")
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)

        def switch(principal):
            page.goto(origin + "/#login")
            login(page, principal)

        switch(auth["search"])
        expect(btn(page, "搜索")).to_have_attribute("aria-current", "page")
        entry.click()
        expect(entry).to_have_attribute("aria-current", "page")
        expect(btn(page, "规格")).to_have_count(0)
        btn(center, "EzData2 快速上手").click()
        expect(items.first).to_be_visible()
        for label in ("读正文", "查看原件", "查看副本"):
            expect(btn(center, label)).to_have_count(0)
        btn(page, "账户和退出登录").click()
        btn(page, "退出登录").click()
        expect(btn(page, "登录")).to_be_visible()
        start = len(calls)
        switch(auth["outside"])
        page.goto(origin + "/#center")
        expect(btn(page, "搜索")).to_have_attribute("aria-current", "page")
        expect(entry).to_have_count(0)
        expect(btn(page, "文档中心")).to_have_count(0)
        assert not {"/api/v1/center", "/api/v1/search"}.intersection(calls[start:])
        btn(page, "账户和退出登录").click()
        btn(page, "退出登录").click()
        expect(btn(page, "登录")).to_be_visible()
        for profile in ("dual", "staff-search"):
            switch(auth[profile])
            staff_documents(page, origin, calls, width, profile == "dual", capture)
            btn(page, "账户和退出登录").click()
            btn(page, "退出登录").click()
            expect(btn(page, "登录")).to_be_visible()
        switch(auth["管理与协作的临时身份"])
        expect(btn(page, "文档中心")).to_be_visible()
        expect(page.locator("#sections button")).to_have_count(8)
        capture("multi")
        assert not errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", choices=WIDTHS, type=int, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        store = Store(Path(root))
        auth = seed(store)
        with service(store, "products-docs,docs-center") as origin:
            for name in args.browser or ("chromium", "firefox", "webkit"):
                with closing(getattr(pw, name).launch()) as browser:
                    for width in args.width or WIDTHS:
                        journey(browser, origin, auth, width, args.screenshots)
                        print(name, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    with patch.dict(os.environ, {"KB_MODEL_COLLECTIONS": "", "KB_PORTAL_ORIGIN": ORIGIN}):
        main()
