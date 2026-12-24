"""Offline browser journeys for the single search endpoint. All traffic is intercepted."""

import argparse
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tests.web.usability import FACT, FILES, ORIGIN, Fixture, button

SEARCH = ORIGIN + "/api/v1/search"
INTERNAL = "internal-docs"
SOURCE = "https://handbook.invalid/intro"
CITATION = {
    "collection": INTERNAL,
    "doc_id": "intro",
    "asset_id": "guide",
    "revision": 3,
    "path": "demo/intro.md",
    "title": "演示指南",
    "source_url": SOURCE,
    "line_start": 2,
    "line_end": 2,
    "sha256": "a" * 64,
    "links": {"original": "/api/v1/files/guide/original"},
}
PAGE = {"type": "passage", "citation": CITATION, "snippet": "演示步骤 <b>仅为文本</b>"}
FLOW = "uiflow2-docs"
PYTHON = {
    "collection": FLOW,
    "asset_id": "demo_py",
    "doc_id": "py",
    "filename": "project_really_long_example_name_for_a_narrow_device.py",
    "role": "example",
    "sha256": "d" * 64,
    "source_rev": "e" * 40,
    "size_bytes": 233,
    "rst_line": 22,
    "availability": "available",
    "revision": 1,
    "links": {"original": "/api/v1/files/demo_py/original"},
}
BLOCKS = {
    **PYTHON,
    "filename": "demo.m5f2",
    "asset_id": "blocks",
    "doc_id": "blocks_doc",
    "links": {"original": "/api/v1/files/blocks/original"},
}
TOPIC = {
    "type": "passage",
    "citation": {"collection": FLOW, "doc_id": "api", "asset_id": "api_md"},
    "snippet": "Probe.readInt()",
    "topic_examples": {
        "scope": "topic_only",
        "source": {"commit": "b" * 40, "sha256": "c" * 64},
        "items": [PYTHON, BLOCKS],
    },
}
LOCAL = {"route": "local", "reason": "internal_docs"}
PRODUCT = {**PAGE, "citation": {"collection": "docs-center", "title": "产品使用指南"}}
CATALOG = {
    "collection": INTERNAL,
    "total": 1,
    "indexed": 1,
    "facets": {"family": {"demo": 1}, "role": {"tutorial": 1}, "locale": {"zh_CN": 1}},
}
MIXED = "DemoBoard 的输入电压是多少，能一起找原理图吗？"
FIRST = {"outcome": "found", "results": FILES[:1], "total": 2, "next_cursor": "second"}
LAST = {"outcome": "found", "results": FILES[1:], "total": 2}


def answer(*rows, files=None):
    result = {"outcome": "found", "total": len(rows), "results": list(rows)}
    if files is not None:
        result["files"] = files
        if not rows:
            result["outcome"] = files["outcome"]
    return result


class Portal(Fixture):
    def __init__(self, page, limited=False):
        super().__init__(page, limited=limited)
        self.logged_in = True
        self.account["search_collections"] = [INTERNAL]
        if not limited:
            self.account["search_collections"] += [
                "products-docs",
                "docs-center",
                FLOW,
                "product-protocols",
            ]
            self.account["files_collections"] += [INTERNAL, FLOW]
            self.account["text_collections"].append(INTERNAL)
        self.sent = []
        self.catalog = CATALOG
        self.reply = answer(FACT, files=FIRST)

    def route(self, route):
        r = route.request
        url = urlsplit(r.url)
        if r.url == ORIGIN + "/api/v1/files/demo_py":
            return route.fulfill(json={**PYTHON, "current_revision": 1})
        if r.url == ORIGIN + "/api/v1/files/blocks":
            return route.fulfill(json={**BLOCKS, "current_revision": 1, "doc_id": "different"})
        if r.url == SEARCH:
            assert r.method == "POST" and r.headers.get("x-kb-request") == "web"
            self.sent.append(r.post_data_json)
            if r.post_data_json.get("mode") == "catalog":
                assert r.post_data_json == {"mode": "catalog", "collections": [INTERNAL]}
                if isinstance(self.catalog, int):
                    return route.fulfill(status=self.catalog, json={})
                return route.fulfill(json={"catalog": self.catalog, "results": [], "total": 1})
            if isinstance(self.reply, int):
                return route.fulfill(status=self.reply, json={"detail": "synthetic"})
            return route.fulfill(json=self.reply)
        if r.url.startswith(ORIGIN + "/api/v1/docs/intro/revisions/3/text?"):
            assert parse_qs(url.query) == {
                "asset_id": ["guide"],
                "line": ["2"],
                "before": ["4"],
                "limit": ["8000"],
            }
            text = "# 演示指南\n演示步骤 [已脱敏]\n下一步"
            return route.fulfill(
                json={
                    "text": text,
                    "offset": 0,
                    "total": len(text),
                    "citation": {**CITATION, "line_start": 1, "line_end": 3, "redacted": True},
                }
            )
        if r.url == ORIGIN + "/api/v1/center":
            self.calls.append("/center")
            return route.fulfill(
                json={
                    "collection": "docs-center",
                    "total": 1,
                    "indexed": 1,
                    "facets": {"family": {"guide": 1}, "role": {"tutorial": 1}, "locale": {"en": 1}},
                }
            )
        return super().route(route)


def journey(browser, width, shots, limited=False):
    page = browser.new_page(
        viewport={"width": width, "height": 844 if width < 700 else 900},
        reduced_motion="reduce",
        service_workers="block",
    )
    page.set_default_timeout(4000)
    mock = Portal(page, limited)
    page.goto(ORIGIN)
    expect(button(page, "搜索")).to_have_attribute("aria-current", "page")
    form = page.locator(".query:visible")
    scope = form.get_by_label("查询集合")
    q = form.get_by_role("searchbox")
    results = page.locator(".results:visible")
    files = page.get_by_role("region", name="匹配文件")
    expect(q).to_be_in_viewport()
    assert mock.calls == ["/me"] and not mock.sent

    def capture(label):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
        if shots and not limited:
            page.screenshot(path=shots / f"{browser.browser_type.name}-{width}-{label}.png")

    def send(control, reply):
        mock.reply = reply
        count = len(mock.sent)
        with page.expect_response(SEARCH):
            control.press("Enter")
        expect(results).to_have_attribute("aria-busy", "false")
        assert len(mock.sent) == count + 1
        return mock.sent[-1]

    def ask(question, reply):
        q.fill(question)
        return send(q, reply)

    capture("home")
    expect(form.locator(".filter-drawer")).to_be_hidden()
    examples = page.locator(".suggestions button")
    expect(examples).to_have_count(1 if limited else 6)
    connection = "CoreS3 如何连接电脑？"
    usage = examples.filter(has_text=connection)
    expect(usage).to_have_count(0 if limited else 1)
    if not limited:
        # Ask across authorized sources. The example must preserve the reader's
        # retrieval choice, including local-only, and never force a model call.
        expect(form.get_by_role("radio", name="自动")).to_be_checked()
        expect(form).to_contain_text("敏感问题请选择「仅本地」")
        scope.select_option(INTERNAL)
        route = {"route": "hybrid", "reason": "supported_passages", "embedding": True, "judge": True}
        request = send(usage, {**answer(PRODUCT), "retrieval": route})
        assert request == {"q": connection, "filters": {}, "include_history": False, "limit": 20}
        expect(scope).to_have_value("")
        expect(q).to_have_value(connection)
        report = results.locator(".route-report")
        for text in ("混合检索", "已计算查询向量", "已使用 JEV"):
            expect(report).to_contain_text(text)
        form.get_by_role("radio", name="仅本地").check()
        expect(form).to_contain_text("不向外部模型发送")
        local_route = {"route": "local", "reason": "requested", "embedding": False, "judge": False}
        assert send(usage, {**answer(PRODUCT), "retrieval": local_route}) == {
            **request,
            "retrieval": "local",
        }
        expect(report).to_contain_text("本地检索")
        expect(report).not_to_contain_text("已使用 JEV")
        form.get_by_role("radio", name="语义").check()
        expect(form).to_contain_text("条件不符时使用本地检索")
        form.get_by_role("radio", name="自动").check()
    # A suggestion describes a complete query. Stale filters must not hide
    # the answer or redirect the example into a different collection.
    if not limited:
        scope.select_option("schematics")
        form.locator("button[aria-controls]").click()
        form.locator("input[name=product]").fill("Unrelated")
    example = examples.filter(has_text="如何申请 API Key？")
    request = send(example, {**answer(PAGE), "retrieval": LOCAL})
    assert request == {
        "q": "如何申请 API Key？",
        "collections": [INTERNAL],
        "filters": {},
        "include_history": False,
        "limit": 20,
    }
    expect(q).to_have_value(request["q"])
    expect(scope).to_have_value(INTERNAL)
    expect(results.locator(".route-report")).to_contain_text("本地检索")
    expect(results.locator("blockquote")).to_have_text(PAGE["snippet"])
    button(form, "重置").click()
    gap = {
        "outcome": "insufficient_evidence",
        "results": [],
        "total": 0,
        "retrieval": {"route": "local", "reason": "scope", "judge": False, "embedding": False},
    }
    operation = "UIFlow2 Probe 怎么读取数值？"
    hint = "核对类名大小写"
    ask(operation, gap)
    if limited:
        expect(results).not_to_contain_text(hint)
    else:
        expect(results).to_contain_text(hint)
        expect(results).not_to_contain_text("不适用语义检索")
        count = len(mock.sent)
        button(form, "检索说明").press("Enter")
        detail = page.get_by_role("dialog")
        expect(detail).to_contain_text("仅当问题可公开且允许发给外部模型")
        expect(detail).to_contain_text("向量索引只嵌入标题")
        expect(detail).to_contain_text("JEV 从公开的英文声明中筛选候选方法")
        expect(detail).to_contain_text("部分读取或扫描问题在自动模式下也可能")
        expect(detail).to_contain_text("本地证据不足")
        assert detail.evaluate("panel => panel.scrollWidth <= panel.clientWidth")
        capture("retrieval-help")
        page.keyboard.press("Escape")
        expect(detail).to_have_count(0)
        assert len(mock.sent) == count
        expect(form.get_by_role("radio", name="自动")).to_be_checked()
        candidate = {"route": "hybrid", "reason": "method_candidate", "embedding": False, "judge": True}
        reply = answer({**TOPIC, "review_required": True})
        request = ask(operation, {**reply, "retrieval": candidate})
        assert "retrieval" not in request
        for text in ("候选方法", "未采用向量", "已使用 JEV"):
            expect(report).to_contain_text(text)
        expect(results.locator(".review-required")).to_be_visible()
        ask("UIFlow2-coder", gap)
        expect(results).not_to_contain_text(hint)
        scope.select_option(INTERNAL)
        ask(operation, gap)
        expect(results).not_to_contain_text(hint)
        scope.select_option(FLOW)
        form.get_by_role("radio", name="仅本地").check()
        request = ask("Probe 的取值范围", {**gap, "outcome": "not_found"})
        assert request["retrieval"] == "local"
        expect(results).to_contain_text(hint)
        expect(results).not_to_contain_text("发送给")
        capture("method-gap")
        prompt = "请将问题中的类名替换为完整的类名.方法名，保留参数名。"
        ask(operation, {**gap, "outcome": "ambiguous", "clarification": prompt})
        expect(results).to_contain_text(prompt)
        expect(results).not_to_contain_text(hint)
        count = len(mock.sent)
        button(results, "补充问题").press("Enter")
        expect(q).to_be_focused()
        expect(q).to_have_value(operation)
        expect(scope).to_have_value(FLOW)
        expect(form.get_by_role("radio", name="仅本地")).to_be_checked()
        form.get_by_role("radio", name="自动").check()
        assert len(mock.sent) == count
    button(form, "重置").click()
    if limited:
        ask("无原件权限", answer(TOPIC))
        expect(results.locator(".topic-examples")).to_have_count(0)
        button(form, "重置").click()
        for tab in ("文件", "产品教程", "规格"):
            expect(button(page, tab)).to_have_count(0)
        expect(scope.locator("option")).to_have_count(2)
        expect(page.locator(".suggestions button")).to_have_count(1)
        ask("演示指南", answer(PAGE, files=FIRST))
        expect(files).to_have_count(0)
        for action in ("读正文", "查看原件", "下载"):
            expect(button(results, action)).to_have_count(0)
        mock.reply = answer(PAGE)
        page.goto(ORIGIN + "/#center")
        expect(button(page, "文档中心")).to_have_attribute("aria-current", "page")
        expect(results.locator(".guide-preview")).to_have_count(1)
        expect(button(page, "产品教程")).to_have_count(0)
        expect(button(results, "读正文")).to_have_count(0)
        expect(button(results, "查看原件")).to_have_count(0)
        assert "/center" not in mock.calls
        assert not mock.errors, mock.errors
        page.close()
        return

    expect(scope.locator("option[value=schematics]")).to_contain_text("仅文件")
    expect(page.locator(".suggestions button")).to_have_count(6)
    ask("UIFlow2 Probe.readInt", answer(TOPIC))
    group = results.get_by_role("region", name="同主题示例")
    expect(group.get_by_role("button")).to_have_count(2)
    expect(group).to_contain_text("请核对开发板")
    capture("topic")
    button(group, PYTHON["filename"]).press("Enter")
    modal = page.get_by_role("dialog")
    expect(button(modal, "下载")).to_be_visible()
    expect(modal).to_contain_text(PYTHON["sha256"])
    blocks = button(group, BLOCKS["filename"])
    if width == 320:
        # Dispatch the next click after close schedules history.go, before popstate.
        modal.evaluate(
            """(panel, next) => panel.addEventListener('close', () => {
                window.addEventListener('popstate', () => { next.dataset.ready = 'yes'; }, {once: true});
                next.focus();
                next.click();
            }, {once: true})""",
            blocks.element_handle(),
        )
        page.keyboard.press("Escape")
        expect(blocks).to_have_attribute("data-ready", "yes")
        expect(modal).to_be_visible()
        assert page.evaluate("history.state.panel") == modal.get_attribute("aria-labelledby")
    else:
        page.keyboard.press("Escape")
        blocks.press("Enter")
    expect(modal).to_contain_text("示例原件已变更或不可用")
    expect(button(modal, "下载")).to_have_count(0)
    if width == 320:
        page.go_back()
        expect(modal).to_have_count(0)
        expect(blocks).to_be_focused()
        assert "panel" not in page.evaluate("history.state")
    else:
        page.keyboard.press("Escape")
    ask("无效范围", answer({**TOPIC, "topic_examples": {**TOPIC["topic_examples"], "scope": "bad"}}))
    expect(group).to_have_count(0)
    method = "Probe.readInt"
    label = "UIFlow2 · unit · Probe · 中文译文摘录"
    reviewed = {
        "type": "passage",
        "title": label + " › Probe · 中文译文摘录 › Probe › " + method,
        "heading": method,
        "title_source": {"document": label, "source": "metadata"},
        "snippet": "### Probe.readInt\n读取数值。",
        "review_required": True,
        "citation": {
            **TOPIC["citation"],
            "method_notices": [
                {"method": method, "line_start": 4, "line_end": 7, "reason": "conflict"}
            ],
        },
    }
    ask("UIFlow2 Probe.readInt", answer(reviewed))
    expect(results.locator(".evidence h3")).to_have_text(method)
    expect(results.locator(".evidence blockquote")).to_have_text("读取数值。")
    expect(results.locator(".evidence .media-note")).to_contain_text("第 4–7 行")
    expect(results.locator(".evidence .media-note")).to_contain_text("核对英文原文和对应版本的实现")
    expect(button(results, "核对英文声明")).to_have_count(0)
    capture("reviewed")
    protocol = {
        "type": "passage",
        "citation": {
            "collection": "product-protocols",
            "doc_id": "protocol",
            "revision": 3,
            "header_line": 5,
            "line_start": 8,
            "line_end": 8,
            "column": 4,
        },
        "table_header": "| 功能 | P1 地址 | P2 地址 | 默认值 |",
        "snippet": "| 方向 | 0x61 | 0x62 | 1（输入） |",
        "table_cell": {
            "header": "默认值",
            "value": "1（输入）",
            "selector": {"header": "P2 地址", "column": 3, "value": "0x62"},
        },
    }
    ask("P2 方向默认值", answer(protocol))
    values = results.locator(".protocol-values")
    expect(values.locator("dt")).to_have_text(["P2 地址", "默认值"])
    expect(values.locator("dd")).to_have_text(["0x62", "1（输入）"])
    results.get_by_text("查看原文节选", exact=True).click()
    expect(results.locator("blockquote")).to_have_text(
        protocol["table_header"] + "\n" + protocol["snippet"]
    )
    capture("protocol")
    passage = {
        "type": "passage",
        "review_required": True,
        "snippet": "0x61 至 0x62",
        "citation": {
            k: v for k, v in protocol["citation"].items() if k not in {"column", "header_line"}
        },
    }
    for state, reason, notice in [
        ("conflict", "channel_order", "两处颜色顺序不同。"),
        ("insufficient_evidence", "reserved_address", "寄存器位于保留区。"),
    ]:
        ask(
            "设置颜色的顺序",
            {
                **answer(passage),
                "retrieval": {"reason": "product_protocol", "route": "local", "requested": "auto"},
                "protocol_review": reason,
                "clarification": notice,
                "outcome": state,
            },
        )
        expect(page.get_by_text(notice, exact=False)).to_be_visible()
        expect(results.locator(".review-required")).to_contain_text("固件版本和读写条件")
        expect(values).to_have_count(0)
        capture("protocol-" + state)
    ask("缺少依据", answer({**protocol, "snippet": "| 方向 | 0x61 | 0x62 | — |"}))
    expect(values).to_have_count(0)
    expect(results.locator("blockquote")).to_contain_text("P2 地址")
    button(form, "重置").click()
    flagged = {
        **PRODUCT,
        "citation": {**PRODUCT["citation"], "guide_notice": "wrong_link"},
        "review_required": True,
    }
    ask("演示模块教程", answer(flagged))
    expect(results.locator(".media-note")).to_contain_text("文内链接")
    expect(results.locator(".review-required")).to_contain_text("具体步骤")
    expect(results.locator("blockquote")).to_have_text(PRODUCT["snippet"])
    comparison = {
        "type": "passage",
        "citation": {"collection": "products-docs", "line_start": 42, "line_end": 47},
        "snippet": "| SKU | X12-B | X12 | X12-Lite |\n…\n| 显示屏 | <img src=x> | 2” | 无 |",
        "match_scope": "sku",
        "matched_skus": ["X12"],
        "source_lines": [42, 47],
    }
    ask("X12 的显示屏", answer(comparison))
    table = results.locator("table.edition-table")
    expect(table.locator("caption")).to_have_text("型号对比表节选 · 第 42、47 行")
    expect(table.locator("th.selected-sku")).to_have_text("X12")
    expect(table.locator("td.selected-sku")).to_have_text("2”")
    expect(table.locator("td").first).to_have_text("<img src=x>")
    expect(results.locator("img")).to_have_count(0)
    assert table.evaluate("t => t.parentElement.scrollWidth <= t.parentElement.clientWidth + 1")
    if width <= 700:
        expect(table.locator("td").first).to_be_hidden()
        expand = button(results, "显示全部型号")
        expand.press("Enter")
        expect(table.locator("td").first).to_be_visible()
        button(results, "只看所问型号").click()
        expect(table.locator("td").first).to_be_hidden()
    expect(table.locator("td.selected-sku")).to_be_visible()
    results.locator(".edition-source summary").click()
    expect(results.locator("blockquote")).to_have_text(comparison["snippet"])
    capture("comparison")
    rows = {**comparison, "snippet": "| SKU | 名称 | 天线座 |\n…\n| X12 | 模块 | 有 |"}
    ask("X12 天线座", answer(rows))
    expect(table.locator('th[scope="row"].selected-sku')).to_have_text("X12")
    expect(table.locator("td.selected-sku")).to_have_text(["模块", "有"])
    assert table.evaluate("t => t.parentElement.scrollWidth <= t.parentElement.clientWidth + 1")
    expect(table.locator("td").last).to_have_attribute("data-field", "天线座")
    ask("X12 颜色", answer({**comparison, "match_scope": "product_page", "review_required": True}))
    expect(table).to_have_count(1)
    expect(table.locator(".selected-sku")).to_have_count(0)
    expect(results.locator(".review-required")).to_have_count(1)
    ask("X12 规格", answer({**comparison, "source_lines": [42, 43, 47]}))
    expect(table).to_have_count(0)
    expect(results.locator("blockquote")).to_have_text(comparison["snippet"])
    original = ask(MIXED, answer(FACT, files=FIRST))
    assert original == {"q": MIXED, "limit": 20, "filters": {}, "include_history": False}
    expect(results.locator(".fact-value")).to_have_text("5 V")
    expect(files.locator("article")).to_have_count(1)
    results.locator(".citation summary").click()
    button(results, "查看文件").press("Enter")
    expect(files.locator("h2")).to_be_focused()
    capture("mixed")
    q.fill("还未提交的新问题")
    page_two = send(button(files, "加载更多文件"), answer(files=LAST))
    assert page_two == {**original, "cursor": "second"}
    expect(files.locator("article")).to_have_count(2)
    expect(results.locator(".citation[open]")).to_have_count(1)
    expect(results.locator(".fact-value")).to_have_text("5 V")
    expect(q).to_have_value("还未提交的新问题")
    expect(button(files, "加载更多文件")).to_have_count(0)
    # An expired cursor must remove stale results and retry from the first page.
    assert send(button(results, "刷新结果"), answer(FACT, files=FIRST)) == original
    assert send(button(files, "加载更多文件"), 503) == page_two
    assert send(button(results, "重试"), 409) == page_two
    expect(results.locator("article")).to_have_count(0)
    assert send(button(results, "重新查询"), answer(FACT, files=FIRST)) == original

    scope.select_option("schematics")
    versions = {"outcome": "ambiguous", "results": FILES, "total": 2}
    request = ask("找原理图", answer(files=versions))
    assert request["collections"] == ["schematics"] and request["mode"] == "files"
    assert request["retrieval"] == "local"
    expect(form.get_by_text("此集合仅可查找文件，使用本地检索。")).to_be_visible()
    expect(form.get_by_role("radiogroup")).to_have_count(0)
    expect(results).not_to_contain_text("没有符合条件的结果")
    expect(button(results, "补充问题")).to_have_count(0)
    expect(button(files, "选定")).to_have_count(2)
    expect(button(files, "下载")).to_have_count(0)
    listed = send(button(files, "列出全部"), answer(files={**versions, "outcome": "found"}))
    assert listed == {**request, "selection": "list"}
    expect(button(files, "下载")).to_have_count(2)

    scope.select_option(INTERNAL)
    request = ask("演示指南", {**answer(PAGE), "retrieval": LOCAL})
    assert request["collections"] == [INTERNAL] and "mode" not in request
    expect(files).to_have_count(0)
    expect(results.locator(".route-report")).to_contain_text("检索内部文档")
    expect(results.locator(".evidence h3")).to_have_text("演示指南")
    expect(results.locator("blockquote")).to_have_text(PAGE["snippet"])
    expect(results.locator("blockquote b")).to_have_count(0)
    link = results.get_by_role("link", name="查看内部来源")
    for name, value in {
        "href": SOURCE,
        "target": "_blank",
        "rel": "noopener noreferrer",
        "referrerpolicy": "no-referrer",
    }.items():
        expect(link).to_have_attribute(name, value)
    capture("internal")
    addresses = [
        "javascript:alert(1)",
        "//handbook.invalid",
        "https:///handbook.invalid",
        "https://user:pass@handbook.invalid/",
        "https://handbook.invalid\\@example.invalid/",
        "https://handbook.invalid/%0d%0a",
        "https://handbook.invalid/\npage",
        "https://[broken/",
        "file:///demo.md",
        "http://handbook.invalid/intro",
    ]
    variants = [{**PAGE, "citation": {**CITATION, "source_url": url}} for url in addresses]
    ask("来源", answer(*variants))
    expect(link).to_have_count(1)
    expect(link).to_have_attribute("href", addresses[-1])
    redacted = {**PAGE, "citation": {**CITATION, "redacted": True}}
    ask("副本", answer(redacted))
    expect(link).to_have_count(0)
    expect(results.locator(".copy-note")).to_contain_text("保留原行号")
    expect(button(results, "查看副本")).to_be_visible()
    button(results, "读正文").press("Enter")
    expect(page.locator(".marked")).to_contain_text("2演示步骤 [已脱敏]")
    expect(page.get_by_role("dialog").locator(".copy-note")).to_have_count(1)
    page.keyboard.press("Escape")

    # 关闭正文弹窗会异步回退历史，等回退完成再访问深链接。
    page.wait_for_function("() => !document.querySelector('dialog[open]') && !history.state?.panel")
    # Deep links on an already-open session must still work without a login or reload.
    mock.reply = answer(PAGE)
    page.goto(ORIGIN + "/#center")
    expect(page.locator(".center h1")).to_have_text("文档中心")
    expect(button(page, "内部文档")).to_have_attribute("aria-current", "location")
    expect(button(page, "查看版本")).to_be_visible()
    expect(results.locator(".guide-preview h3")).to_have_text("演示指南")
    assert "/center" not in mock.calls
    capture("center")
    center = ask("教程", {**answer(PAGE), "retrieval": LOCAL})
    assert center["collections"] == [INTERNAL] and center["retrieval"] == "local"
    expect(results.locator(".route-report")).to_contain_text("检索内部文档")
    if width == 320:
        # A stale or mismatched collection must never appear as an internal guide.
        ask("错误集合", answer(PRODUCT))
        expect(results.locator(".error")).to_contain_text("无法核对文档来源")
        expect(results.locator("article")).to_have_count(0)
        send(button(results, "重试"), answer(PAGE))
        expect(results.locator("article")).to_have_count(1)
        mock.catalog = 403
        button(page, "刷新目录").press("Enter")
        expect(page.locator(".center .heading .error")).to_be_visible()
        expect(results.locator("article")).to_have_count(0)
        expect(button(page, "查看版本")).to_have_count(0)
        mock.catalog = CATALOG
        button(page, "重试").click()
        expect(button(page, "查看版本")).to_be_visible()
        expect(results.locator("article")).to_have_count(1)
    page.goto(ORIGIN + "/#tutorials")
    expect(button(page, "产品教程")).to_have_attribute("aria-current", "location")
    expect(button(page, "查看版本")).to_be_visible()
    center = ask("教程", answer(PRODUCT))
    assert center["collections"] == ["docs-center"] and "mode" not in center
    expect(results.locator(".evidence h3")).to_have_text("产品使用指南")
    page.goto(ORIGIN + "/#files")
    expect(button(page, "文件")).to_have_attribute("aria-current", "page")
    assert ask("原理图", answer(files=FIRST))["mode"] == "files"
    page.goto(ORIGIN + "/#facts")
    expect(button(page, "规格")).to_have_attribute("aria-current", "page")
    assert ask("供电", answer(FACT))["mode"] == "facts"
    page.goto(ORIGIN + "/#agents")
    expect(page.locator(".agent-search")).to_contain_text("先用 search 提问")
    capture("agents")
    assert not mock.errors, mock.errors
    page.close()


def open_from_login(browser, fragment, text):
    """A cold link should open only the requested source and respect independent grants."""
    page = browser.new_page(viewport={"width": 390 if text else 1440, "height": 850})
    page.set_default_timeout(4000)
    mock = Portal(page)
    mock.logged_in = False
    # Retain unrelated file or text scopes to check collection-level enforcement.
    mock.account["files_collections" if text else "text_collections"].remove(INTERNAL)
    mock.reply = answer(PAGE)
    page.goto(ORIGIN + "/#" + fragment)
    key = page.locator("#access-key")
    expect(key).to_be_visible()
    assert mock.calls == ["/me"] and not mock.sent
    key.fill("fixture")
    key.press("Enter")
    expect(button(page, "文档中心")).to_have_attribute("aria-current", "page")
    expect(button(page, "查看版本")).to_be_visible()
    assert page.url == ORIGIN + "/"
    if fragment == "tutorials":
        expect(button(page, "产品教程")).to_have_attribute("aria-current", "location")
        assert not mock.sent and mock.calls.count("/center") == 1
        button(page, "内部文档").click()
    else:
        assert "/center" not in mock.calls
    preview = page.locator(".guide-preview")
    expect(preview).to_have_count(1)
    expect(button(preview, "读正文")).to_have_count(int(text))
    expect(button(preview, "查看原件")).to_have_count(int(not text))
    assert len(mock.sent) == 2 and all(body["collections"] == [INTERNAL] for body in mock.sent)
    assert not mock.errors, mock.errors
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
            for width in (320, 390, 768, 1024, 1440):
                journey(browser, width, args.screenshots)
                print(engine, width, "passed")
            journey(browser, 320, args.screenshots, limited=True)
            print(engine, "internal search only passed")
            open_from_login(browser, "center", text=True)
            open_from_login(browser, "tutorials", text=False)
            print(engine, "cold links and separate grants passed")
            browser.close()


if __name__ == "__main__":
    main()
