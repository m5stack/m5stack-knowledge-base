"""Check mode changes, evidence labels and title scores with disposable loopback HTTP.

Run with Playwright. Only the provider uses httpx.MockTransport. Browser fixtures
also exercise exceptional response shapes, score boundaries and unsafe text.
"""

import argparse
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from traceback import extract_tb
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from benchmarks.replay_files import service
from kb import models, vectors
from kb.db import Store
from tests import test_models
from tests.web.access import seed
from tests.web.browser import WIDTHS, btn, login, logout

PRODUCT = "Board Seven"
TITLE = "Board Seven › Device › 规格参数 › 产品重量"
FACTS = "facts"
SEARCH = None
ENDPOINT = "/api/v1/search"
RELATED = "查看同型号相关原文"
MISSING = {
    "outcome": "insufficient_evidence",
    "resolved_filters": {"product": PRODUCT},
    "total": 0,
    "results": [],
}
HEADER = "| 参数 | 数值 |"
ROW = {
    "type": "passage",
    "product": PRODUCT,
    "title": TITLE,
    "title_source": {
        "document": PRODUCT,
        "source": "h1",
        "document_line": 7,
        "section": "Device › 规格参数",
        "section_line": 9,
        "field": "产品重量",
    },
    "snippet": "| 产品重量 | 7.1g |",
    "review_required": True,
    "table_header": HEADER,
    "matched_title": "产品重量",
    "scores": {
        "title": 1.0,
        "content": 0,
        "bm25_title": 3.012345,
        "bm25_content": 0,
        "rrf": 0.03136,
        "jev": 0.919,
        "title_cosine": -0.002,
    },
    "citation": {
        "collection": "products-docs",
        "doc_id": "demo",
        "asset_id": "sample",
        "revision": 1,
        "header_line": 10,
        "line_start": 12,
        "line_end": 12,
    },
}
ROUTE = {
    "requested": "semantic",
    "route": "hybrid",
    "reason": "supported_passages",
    "embedding": True,
    "judge": True,
    "support": 0.89,
}


class Provider:
    def __init__(self):
        self.calls = []
        self.fail = False

    def __call__(self, request):
        self.calls.append(request.url.path.rsplit("/", 1)[-1])
        if self.fail:
            return httpx.Response(502, json={"error": "UNTRUSTED_PROVIDER_MESSAGE"})
        return test_models.simulate(request)


def exceptional_cases(page, submit, results, capture):
    report = results.locator(".route-report")
    row = results.locator("article.evidence")
    button = page.get_by_role("radio", name="语义", exact=True)
    button.check()
    unsafe = '<img src="invalid" onerror="throw 1">'
    data = {
        "outcome": "found",
        "total": 1,
        "results": [dict(ROW, matched_condition="unapproved", value="unapproved")],
        "retrieval": ROUTE,
    }
    submit(SEARCH, "Board Seven 产品重量", mock=data)
    expect(row.locator(".review-required")).to_contain_text("待核对")
    expect(row.locator(".fact-value")).to_have_count(0)
    expect(row).not_to_contain_text("unapproved")
    summary = row.locator(".score-details summary")
    summary.press("Enter")
    expect(summary).to_be_focused()
    for value in ("标题覆盖 100%", "正文覆盖 0%", "检索依据"):
        expect(summary).to_contain_text(value)
    details = row.locator(".score-panel")
    for key, value in (
        ("标题来源", "首个一级标题 · 第 7 行"),
        ("章节", "Device › 规格参数 · 第 9 行"),
        ("属性", "产品重量"),
        ("表头", "第 10 行 · " + HEADER),
        ("标题 BM25", "3.012345"),
        ("正文 BM25", "0"),
        ("命中标题", "产品重量"),
        ("标题余弦相似度", "-0.002"),
        ("融合排序 RRF", "0.03136"),
        ("JEV 相关度", "91.9%"),
    ):
        cell = details.get_by_text(key, exact=True).locator("xpath=following-sibling::dd[1]")
        expect(cell).to_have_text(value)
    expect(details).to_contain_text("不能当作事实准确率")
    expect(details.locator("b")).to_have_count(0)
    capture("scores-fixture")
    summary.press("Space")
    expect(details).to_be_hidden()
    lead = {
        "type": "passage",
        "review_required": True,
        "product": PRODUCT,
        "title": "Board Seven › 产品说明",
        "title_source": {
            "document": PRODUCT,
            "source": "metadata",
            "section": "产品说明",
            "section_line": 3,
        },
        "snippet": "Board Seven 支持多个扩展接口。",
        "scores": {"title": 0.182, "content": 0.545, "jev": 0.95},
        "citation": {
            "collection": "products-docs",
            "doc_id": "demo",
            "asset_id": "sample",
            "revision": 1,
            "line_start": 4,
            "line_end": 4,
        },
    }
    submit(
        SEARCH,
        "按特征查找",
        mock={
            **data,
            "identification": [lead],
            "retrieval": dict(ROUTE, identity_candidates=4, identity_support=0.96),
        },
    )
    source = results.get_by_role("region", name="型号识别依据")
    expect(source).to_contain_text(lead["snippet"])
    expect(source).to_contain_text("请先核对")
    expect(source.locator(".review-required")).to_be_visible()
    expect(report).to_contain_text("型号候选 4 条")
    expect(report).to_contain_text("型号支持度 96%")
    expect(report).to_contain_text("整体证据支持度 89%")
    expect(results.locator(".toolbar .sub")).to_have_text("1 项")
    capture("identity-fixture")
    bad = dict(ROW, title=unsafe, table_header=unsafe, scores={"title": "0.9", "content": 3, "jev": -1})
    submit(
        SEARCH,
        "回退",
        mock={
            **data,
            "retrieval": dict(ROUTE, route="fallback", reason=unsafe, support="0.89"),
            "identification": [dict(lead, review_required=False)],
            "results": [bad],
        },
    )
    expect(source).to_have_count(0)
    expect(report).to_contain_text("已回退到本地检索")
    expect(report).not_to_contain_text(unsafe)
    expect(report).not_to_contain_text("89%")
    expect(row.locator("h3")).to_have_text(unsafe)
    expect(row.locator(".score-panel")).to_contain_text(unsafe)
    expect(row.locator("img")).to_have_count(0)
    expect(row).not_to_contain_text("标题覆盖")
    expect(row).not_to_contain_text("正文覆盖")
    expect(row).not_to_contain_text("JEV 相关度")
    for reason, note in (
        ("unconfirmed_product", "未能根据特征确认型号"),
        ("multiple_products", "涉及多个型号"),
        ("incomplete_comparison", "缺少完整的对比证据"),
        ("local_passages", "保留本地原文"),
        ("insufficient_support", "原文支持不足"),
        ("method_candidate", "候选方法，请核对用途和参数"),
        ("invalid_response", "模型响应无效"),
    ):
        route = "fallback" if reason == "invalid_response" else "hybrid"
        submit(SEARCH, "未确认", mock={**MISSING, "retrieval": dict(ROUTE, route=route, reason=reason)})
        expect(report).to_contain_text(note)
    expect(row).to_have_count(0)


def mode_changes(page, base, sent, submit, results):
    local = page.get_by_role("radio", name="仅本地")
    semantic = page.get_by_role("radio", name="语义")
    box = page.get_by_role("searchbox")
    url = base + ENDPOINT
    reply = {"outcome": "found", "results": [ROW], "total": 2, "retrieval": ROUTE}
    more = btn(results, "加载更多")
    submit(SEARCH, "分页", mock=reply)
    expect(more).to_be_visible()
    local.check()
    expect(more).to_be_hidden()
    expect(btn(results, "刷新结果")).to_be_hidden()
    semantic.check()
    page.route(url, lambda r: r.fulfill(status=503, json={"detail": "private detail"}), times=1)
    with page.expect_response(url):
        box.press("Enter")
    expect(btn(results, "重试")).to_be_visible()
    expect(results).not_to_contain_text("private detail")
    local.check()
    expect(btn(results, "重试")).to_have_count(0)

    semantic.check()
    pending = []
    page.route(url, lambda r: pending.append(r), times=1)
    with page.expect_request(url):
        box.press("Enter")
    expect(results).to_have_attribute("aria-busy", "true")
    before = len(sent)
    local.check()
    expect(results).to_have_attribute("aria-busy", "false")
    pending[0].fulfill(json=reply)
    assert len(sent) == before
    mock = dict(reply, retrieval={"route": "local", "reason": "requested"})
    submit(SEARCH, "仅本地分页", mock=mock)
    assert sent[-1]["retrieval"] == "local"
    page.route(url, lambda r: r.fulfill(json=dict(mock, total=1)), times=1)
    with page.expect_response(url):
        more.click()
    assert sent[-1]["retrieval"] == "local" and sent[-1]["limit"] > 20
    expect(more).to_be_hidden()
    expect(results.locator(".route-report")).to_contain_text("本地检索")


def journey(page, base, auth, provider, output):
    errors, sent = [], []
    page.on("pageerror", lambda _: errors.append("pageerror"))
    page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())

    def record(request):
        if urlsplit(request.url).path == ENDPOINT:
            sent.append(request.post_data_json)

    page.on("request", record)
    page.set_default_timeout(5000)
    page.goto(base)
    login(page, auth["reader"])
    query = page.locator(".query:visible")
    results = page.locator(".results:visible")
    report = results.locator(".route-report")
    box = query.get_by_role("searchbox")
    local = query.get_by_role("radio", name="仅本地")
    semantic = query.get_by_role("radio", name="语义")
    auto = query.get_by_role("radio", name="自动")

    def capture(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if output:
            engine = page.context.browser.browser_type.name
            # Full-page screenshots otherwise paint the sticky masthead in
            # the middle of the results at the current scroll offset.
            offset = page.evaluate("window.scrollY")
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(
                path=output / f"{engine}-{page.viewport_size['width']}-{name}.png", full_page=True
            )
            page.evaluate("offset => window.scrollTo(0, offset)", offset)

    def submit(mode, q, *, mock=None):
        if mock is not None:
            page.route(base + ENDPOINT, lambda r: r.fulfill(json=mock), times=1)
        box.fill(q)
        with page.expect_response(base + ENDPOINT) as reply:
            box.press("Enter")
        assert reply.value.status == 200
        expect(results).to_have_attribute("aria-busy", "false")
        assert sent[-1].get("mode") == mode
        return reply.value.json()

    btn(page, "文件").click()
    expect(query.locator("[name=retrieval]")).to_have_count(0)
    submit("files", PRODUCT)
    assert "retrieval" not in sent[-1]
    btn(page, "规格").press("Enter")
    expect(auto).to_be_checked()
    expect(query).to_contain_text("敏感问题")
    btn(query, "检索说明").press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text("向量索引只嵌入标题")
    expect(page.get_by_role("dialog")).to_contain_text("元数据标题、首个一级标题")
    page.keyboard.press("Escape")
    answer = submit(FACTS, "Board Seven 产品重量多少")
    assert "retrieval" not in sent[-1] and not provider.calls
    assert answer["retrieval"]["route"] == "local"
    expect(report).to_contain_text("本地检索")
    expect(results.locator("article h3")).to_have_text(TITLE)
    expect(results.locator(".fact-value")).to_have_text("7.1g")
    expect(results.locator(".score-details summary")).to_contain_text("正文覆盖 0%")
    expect(results.locator(".score-details")).not_to_contain_text("BM25")
    capture("facts")
    btn(page, "搜索").click()
    question = "Board Seven 文档细节说明"
    found = submit(SEARCH, question)
    assert "retrieval" not in sent[-1] and provider.calls == ["embeddings", "systemone"]
    assert found["retrieval"]["route"] == "hybrid"
    expect(report).to_contain_text("已使用 JEV")
    expect(report).to_contain_text("整体证据支持度")
    first = results.locator("article").first
    expect(first.locator("h3")).to_have_text(found["results"][0]["title"])
    expect(first.locator(".review-required")).to_be_visible()
    first.locator(".score-details summary").click()
    expect(first.locator(".score-panel")).to_contain_text("命中标题")
    capture("hybrid-simulated")
    provider.calls.clear()
    auto.press("ArrowRight")
    expect(local).to_be_checked()
    expect(box).to_have_value(question)
    expect(results.locator("article")).to_have_count(0)
    expect(query).to_contain_text("不向外部模型发送")
    btn(query, "重置").click()
    expect(local).to_be_checked()
    response = submit(SEARCH, "Board Seven prose details")
    assert sent[-1]["retrieval"] == "local" and response["retrieval"]["reason"] == "requested"
    # The Markdown heading and first sentence share a chunk. Only "prose"
    # belongs to the body, while Board, Seven and Details belong to the title.
    scores = response["results"][0]["scores"]
    assert scores["title"] == 0.75 and scores["content"] == 0.25
    expect(first.locator(".score-details summary")).to_contain_text("标题覆盖 75%")
    expect(first.locator(".score-details summary")).to_contain_text("正文覆盖 25%")
    first.locator(".score-details summary").press("Enter")
    displayed = first.element_handle()
    refresh = btn(results, "刷新结果")
    with page.expect_response(base + ENDPOINT):
        refresh.press("Enter")
    expect(results).to_have_attribute("aria-busy", "false")
    expect(refresh).to_be_focused()
    expect(first.locator(".score-panel")).to_be_visible()
    assert displayed.evaluate("row => row.isConnected")
    assert sent[-1]["retrieval"] == "local"
    capture("local")
    btn(page, "规格").click()
    expect(local).to_be_checked()
    expect(results.locator("article")).to_have_count(0)
    submit(FACTS, "Board Seven 产品重量多少")
    assert sent[-1]["retrieval"] == "local" and not provider.calls
    semantic.check()
    submit(FACTS, "Board Seven 产品重量多少")
    assert sent[-1]["retrieval"] == "semantic"
    btn(page, "搜索").click()
    expect(semantic).to_be_checked()
    provider.calls.clear()
    discovery = submit(SEARCH, "带彩色墨水屏的产品重量是多少")
    assert provider.calls == ["systemone", "embeddings", "systemone"]
    assert len(discovery["identification"]) == 1
    assert discovery["retrieval"]["identity_candidates"] == 1
    expect(results.get_by_role("region", name="型号识别依据")).to_contain_text("彩色墨水屏")
    expect(report).to_contain_text("型号支持度")
    expect(results.locator(".toolbar .sub")).to_have_text(f"{discovery['total']} 项")
    capture("identity-simulated")
    provider.fail = True
    failed = submit(SEARCH, "Board Seven 更多细节说明")
    assert failed["retrieval"]["route"] == "fallback" and sent[-1]["retrieval"] == "semantic"
    expect(report).to_contain_text("已回退到本地检索")
    expect(report).to_contain_text("模型服务不可用")
    expect(page.locator("body")).not_to_contain_text("UNTRUSTED_PROVIDER_MESSAGE")
    capture("fallback-simulated")
    provider.calls.clear()
    for selector in [semantic, local]:
        selector.check()
        submit(SEARCH, "Board Seven 续航", mock=MISSING)
        expect(btn(results, RELATED)).to_be_visible()
        with page.expect_response(base + ENDPOINT):
            btn(results, RELATED).click()
        assert sent[-1]["related"] is True and "retrieval" not in sent[-1]
        assert not provider.calls
    exceptional_cases(page, submit, results, capture)
    mode_changes(page, base, sent, submit, results)
    assert not provider.calls and not errors
    logout(page)


def run(browser, width, output):
    with tempfile.TemporaryDirectory() as home:
        store = Store(Path(home))
        auth = seed(store)
        test_models.seed(
            store,
            # No blank line between the heading and the identifying passage.
            text=test_models.DOC + "\n## 产品简介\nBoard Seven 配有彩色墨水屏和可更换键盘。\n",
        )
        provider = Provider()
        with (
            closing(
                models.Runtime(
                    store.root,
                    test_models.settings(store.root),
                    transport=httpx.MockTransport(provider),
                )
            ) as runtime,
            service(replace(store, models=runtime), live=True) as client,
            closing(
                browser.new_page(
                    locale="zh-CN",
                    viewport={"width": width, "height": 900 if width > 700 else 710},
                    has_touch=width < 700,
                    reduced_motion="reduce",
                    service_workers="block",
                )
            ) as page,
        ):
            assert vectors.refresh(store, runtime)["embedded"] == 7
            provider.calls.clear()
            journey(page, str(client.base_url).rstrip("/"), auth, provider, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", type=int, choices=WIDTHS, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for engine in args.browser or ("chromium", "firefox", "webkit"):
            with closing(getattr(pw, engine).launch()) as browser:
                for width in args.width or (320, 1440):
                    try:
                        run(browser, width, args.screenshots)
                    except Exception as error:  # noqa: BLE001
                        # No browser traces or request data in logs.
                        frames = extract_tb(error.__traceback__)
                        line = next(f.lineno for f in reversed(frames) if f.filename == __file__)
                        raise SystemExit(
                            f"{engine} {width} scores.py:{line} {type(error).__name__}"
                        ) from None
                    print(engine, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    main()
