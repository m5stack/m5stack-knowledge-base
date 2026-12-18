"""Exercise failed-job retries in a disposable loopback library."""

import argparse
import tempfile
from contextlib import closing
from pathlib import Path
from traceback import extract_tb
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from benchmarks.replay_files import service
from kb.access import Policy, issue
from kb.db import Store, transaction
from kb.worker import run
from tests.web.browser import btn, login

ENGINES = ("chromium", "firefox", "webkit")


def journey(page, store, client):
    root = str(client.base_url).rstrip("/") + "/"
    assert root.startswith("http://127.0.0.1:")
    policy = Policy(
        name="test",
        scopes=["admin.read", "admin.write", "search", "text.read", "write"],
        search_collections=["progress"],
        text_collections=["progress"],
        write_collections=["progress"],
    )
    with store.connect() as db, transaction(db):
        principal = issue(db, policy, actor="local")

    def save(key, text, **fields):
        response = client.put(
            "/api/v1/collections/progress/docs/" + key,
            headers={"Authorization": "Bearer " + principal["token"]},
            json={"markdown": text, **fields},
        )
        response.raise_for_status()
        return response.json()

    replaced = save("plan", "Original draft")
    current = save("review", "Checklist complete")
    with patch("kb.knowledge.parse", side_effect=ValueError):
        run(store, once=True)

    page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(root) else r.abort())
    page.goto(root)
    login(page, principal)
    btn(page, "管理").click()
    page.get_by_label("管理栏目").select_option("jobs")
    panel = page.locator("dialog[open]")

    def open_retry(receipt):
        row = page.get_by_role("row").filter(has_text=receipt["job_id"])
        btn(row, "重试").click()
        expect(panel).to_contain_text(receipt["doc_id"])
        expect(panel).to_contain_text("修订 1")
        expect(panel.locator("input")).to_have_count(0)
        return row

    def read(text):
        btn(page, "内容").click()
        query = page.get_by_role("searchbox")
        query.fill(text.split()[0])
        query.press("Enter")
        evidence = page.locator(".results:visible .evidence").filter(has_text=text)
        btn(evidence, "读正文").click()
        expect(panel.locator(".marked")).to_contain_text(text)
        page.keyboard.press("Escape")

    # Publish while the old confirmation remains open. Check the new text before any more work.
    old = open_retry(replaced)
    save("plan", "Milestone delivered", expected_revision=1)
    run(store, once=True)
    btn(panel, "确认重试").press("Enter")
    expect(panel.locator(".error")).to_contain_text("请刷新任务列表")
    page.keyboard.press("Escape")
    btn(page, "刷新").click()
    expect(btn(old, "重试")).to_have_count(0)
    expect(old).to_be_visible()
    read("Milestone delivered")

    btn(page, "管理").click()
    active = open_retry(current)
    btn(panel, "确认重试").click()
    expect(page.locator("#work")).to_contain_text("已提交 1 项任务")
    expect(active).to_contain_text("待解析")
    run(store, once=True)
    btn(page, "刷新").click()
    expect(active).to_contain_text("已就绪")
    expect(btn(active, "重试")).to_have_count(0)
    read("Checklist complete")


def check(browser, width):
    viewport = {"width": width, "height": 844}
    page = browser.new_page(locale="zh-CN", viewport=viewport, service_workers="block")
    page.set_default_timeout(5000)
    with closing(page), tempfile.TemporaryDirectory() as root:
        store = Store(Path(root))
        store.migrate()
        with service(store, live=True) as client:
            journey(page, store, client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="append", choices=ENGINES)
    args = parser.parse_args()
    with sync_playwright() as pw:
        for name in args.browser or ENGINES:
            with closing(getattr(pw, name).launch()) as browser:
                for width in (320, 1440):
                    try:
                        check(browser, width)
                    except Exception as error:  # noqa: BLE001
                        # Playwright traces can include login form values and generated identifiers.
                        trace = extract_tb(error.__traceback__)
                        line = next(f.lineno for f in reversed(trace) if f.filename == __file__)
                        reason = f"{name} {width} retry.py:{line} {type(error).__name__}"
                        raise SystemExit(reason) from None
                    print(name, browser.version, width, "passed")


if __name__ == "__main__":
    main()
