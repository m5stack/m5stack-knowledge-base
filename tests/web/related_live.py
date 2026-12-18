"""Run python -m tests.web.related_live against a disposable loopback service.

Only synthetic Markdown, an empty temporary store and freshly created test
accounts are used. No HTTP requests or responses are mocked.
"""

import argparse
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from benchmarks.replay_files import service
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run
from tests.web.browser import login
from tests.web.usability import assert_visible, button

COLLECTION = "products-docs"
MODEL = "DemoBoard Pro"
OTHER = "DemoBoard Lite"
PASSAGE = "更换电池之前请关闭电源并断开外设。续航时间受背光和外设负载影响，本说明未列出实测时长。"
MARKDOWN = f"""# {MODEL}

## 供电说明

{PASSAGE}

## 接线

请按接口标记连接信号线。

## 规格参数

| 规格 | 参数 |
| --- | --- |
| Flash | 24 MB |
"""
QUESTION = MODEL + " 的电池续航时间是多少？"


def seed(store):
    bootstrap(store)
    auth = {}
    with store.connect() as db, transaction(db):
        for name, texts in (("reader", [COLLECTION]), ("search", [])):
            auth[name] = issue(
                db,
                Policy(
                    name=name,
                    scopes=["search", "text.read"] if texts else ["search"],
                    search_collections=[COLLECTION],
                    text_collections=texts,
                ),
                actor="local",
            )
        receipts = []
        for product, sku, text in (
            (MODEL, "D-012", MARKDOWN),
            (OTHER, "D-013", f"# {OTHER}\n\n## 供电说明\n\n该型号续航时间约 99 小时。\n"),
        ):
            path = product.replace(" ", "-") + ".md"
            receipts.append(
                publish(
                    db,
                    COLLECTION,
                    sku,
                    {
                        "path": path,
                        "product": product,
                        "kind": "document",
                        "sku": sku,
                        "series": "DemoBoard",
                        "hardware_version": "v2",
                        "version": "v3",
                        "subject": product,
                    },
                    stage(store, path, text.encode()),
                )
            )
    counts = run(store, once=True)
    assert counts == {"ready": 2}, counts
    return auth, receipts[0]


def journey(browser, origin, auth, asset, width, role, output):
    context = browser.new_context(
        locale="zh-CN",
        service_workers="block",
        reduced_motion="reduce",
        viewport={"width": width, "height": 568 if width == 320 else 900},
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, searches, texts = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def record(request):
        if not request.url.startswith(origin):
            errors.append("Unexpected destination")
        elif request.url.endswith("/api/v1/search"):
            searches.append(request.post_data_json)
        elif urlsplit(request.url).path.endswith("/text"):
            texts.append(request.url)

    def capture(step):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if output:
            page.screenshot(path=output / f"{browser.browser_type.name}-{width}-{role}-{step}.png")

    def lookup(control):
        with page.expect_response("**/api/v1/search") as event:
            control.press("Enter")
        response = event.value
        assert response.status == 200, response.status
        expect(results).to_have_attribute("aria-busy", "false")
        return response.json()

    page.on("request", record)
    page.goto(origin)
    login(page, auth[role])
    form = page.locator(".query:visible")
    q = page.get_by_role("searchbox", name="搜索内容")
    results = page.locator(".results:visible")
    offer = button(results, "查看同型号相关原文")
    review = page.get_by_role("region", name="同型号相关原文")
    drawer = form.locator("button[aria-controls=search-filters]")
    form.locator("[name=collection]").select_option(COLLECTION)
    drawer.click()
    form.locator("[name=hardware_version]").fill("v2")
    form.locator("[name=limit]").select_option("5")
    drawer.click()
    q.fill(QUESTION)
    ordinary = lookup(q)
    assert ordinary["outcome"] == "insufficient_evidence" and not ordinary["results"]
    assert ordinary["resolved_filters"]["product"] == MODEL
    expect(offer).to_be_visible()
    assert_visible(offer)
    expect(review).to_have_count(0)
    request = {
        "q": QUESTION,
        "collections": [COLLECTION],
        "filters": {"hardware_version": "v2"},
        "limit": 5,
        "include_history": False,
    }
    assert searches == [request] and not texts
    capture("offer")

    related = lookup(offer)
    assert searches == [request, {**request, "related": True}]
    assert related["related"] is True and related["outcome"] == "found"
    assert len(related["results"]) == related["total"] == 1
    row = related["results"][0]
    assert row["type"] == "passage" and row["review_required"] is True
    assert row["snippet"] == PASSAGE and row["product"] == MODEL
    citation = row["citation"]
    line = MARKDOWN.splitlines().index(PASSAGE) + 1
    assert citation["line_start"] == citation["line_end"] == line
    assert all(citation[key] == asset[key] for key in ("asset_id", "doc_id", "revision"))
    expect(review.locator("blockquote")).to_have_text(PASSAGE)
    expect(review).to_contain_text("仅供核对，不代表已确认数值")
    expect(review).not_to_contain_text("99 小时")
    expect(review.locator(".fact-value")).to_have_count(0)
    expect(review).to_contain_text(f"第 {line} 行")
    assert_visible(review.locator("blockquote"))
    capture("review")
    assert not texts
    read = button(review, "读正文")
    expect(button(review, "查看原件")).to_have_count(0)
    path = f"/api/v1/docs/{asset['doc_id']}/revisions/{asset['revision']}/text"
    if role == "reader":
        with page.expect_response("**" + path + "?*") as event:
            read.press("Enter")
        response = event.value
        assert response.status == 200 and texts == [response.url]
        query = parse_qs(urlsplit(response.url).query)
        assert query["line"] == [str(line)] and query["asset_id"] == [asset["asset_id"]]
        source = response.json()
        assert source["text"].splitlines()[line - source["citation"]["line_start"]] == PASSAGE
        marked = page.locator(".reading .marked")
        expect(marked).to_have_count(1)
        expect(marked.locator(".line-number")).to_have_text(str(line))
        expect(marked.locator("span").last).to_have_text(PASSAGE)
        assert_visible(marked)
        capture("line")
        page.go_back()
        expect(read).to_be_focused()
        expect(review.locator("blockquote")).to_have_text(PASSAGE)
        assert len(texts) == 1
    else:
        expect(read).to_have_count(0)
        denied = context.request.get(
            origin.rstrip("/") + path,
            params={"line": line, "asset_id": asset["asset_id"]},
            headers={"X-KB-Request": "web"},
        )
        assert denied.status == 403 and PASSAGE not in denied.text()

    button(page, "返回原查询").press("Enter")
    expect(offer).to_be_focused()
    expect(review).to_have_count(0)
    expect(q).to_have_value(QUESTION)
    assert len(searches) == 2
    capture("restored")

    q.fill(f"{MODEL} 和 {OTHER} 的续航时间")
    multi = lookup(q)
    assert set(multi["resolved_filters"]["products"]) == {MODEL, OTHER}
    expect(offer).to_have_count(0)
    capture("multiple")
    drawer.click()
    form.locator("[name=include_history]").check()
    drawer.click()
    q.fill(QUESTION)
    history = lookup(q)
    assert searches[-1]["include_history"] is True
    assert (
        history["outcome"] == "insufficient_evidence"
        and history["resolved_filters"]["product"] == MODEL
    )
    expect(offer).to_have_count(0)
    capture("history")
    assert len(searches) == 4 and not any("related" in body for body in searches[2:])
    assert not errors, errors
    context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="append", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kb-related-") as directory, sync_playwright() as pw:
        store = Store(Path(directory).resolve())
        auth, asset = seed(store)
        with service(store, live=True) as client:
            origin = str(client.base_url)
            assert urlsplit(origin).hostname == "127.0.0.1"
            for engine in args.browser or ("chromium", "firefox", "webkit"):
                browser = getattr(pw, engine).launch()
                try:
                    for width in (320, 1440):
                        for role in auth:
                            journey(browser, origin, auth, asset, width, role, args.screenshots)
                            print(engine, browser.version, width, role, "passed")
                finally:
                    browser.close()


if __name__ == "__main__":
    main()
