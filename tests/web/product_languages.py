"""Exercise the language selector and readback in the same LAN guest flow."""

import argparse
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from kb.center import LANGUAGES
from kb.db import Store, now, transaction
from kb.originals import publish, stage
from kb.worker import run
from tests.web.browser import WIDTHS, btn
from tests.web.center import seed
from tests.web.lan import service


def prepare(store):
    seed(store)
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (LANGUAGES,))
        zh_path = "static/zh_CN/unit/Entry One.md"
        zh = stage(store, zh_path, "# 中文产品页\n\n请核对模块的工作电压。\n".encode())
        publish(
            db,
            "products-docs",
            "product-zh",
            {
                "path": zh_path,
                "kind": "document",
                "source": "catalog",
                "source_rev": "b" * 40,
                "product": "Sample Module",
                "sku": "T901/T902",
                "series": "Module",
                "locale": "zh_CN",
            },
            zh,
        )
        db.execute(
            "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
            ("base", "catalog", "products-docs", "a" * 40, "directory", "c" * 64, 1, 1, now()),
        )
        for loc in ("en", "ja"):
            path = f"{loc}/unit/Entry One.md"
            title = "Sample Module" if loc == "en" else "モジュールの使い方"
            text = (
                "The supply voltage is printed on the case.\n\n"
                "| Device | Sample | Sample |\n"
                "| -- | -- | -- |\n"
                "| SKU | T901 | T902 |\n"
                "| Sensor | Yes | No |\n\n"
                "## Prepare\n\n"
                "| Function | Command |\n"
                "| -- | -- |\n"
                "| Set Offset | 0x10 |\n\n"
                "## Execute\n\n"
                "| Function | Command |\n"
                "| -- | -- |\n"
                "| Set Offset | 0x11 |"
                if loc == "en"
                else "入力電圧については [REDACTED] を参照してください。"
            )
            values = {
                "source": LANGUAGES,
                "source_rev": "a" * 40,
                "role": "product_reference",
                "kind": "document",
                "path": path,
                "path_in_repo": "static/" + path,
                "repo": "nuxt-m5-docs",
                "product": "Sample Module",
                "sku": "T901/T902",
                "series": "Module",
                "title": title,
                "locale": loc,
                "family": "product",
                "language_notices": ["grouped_sku"],
                "language_parent_sha256": zh.sha256,
            }
            if loc == "ja":
                values["language_notices"].append("redacted")
                values["original_sha256"] = "e" * 64
            blob = stage(store, path, ("# " + title + "\n\n" + text + "\n").encode())
            publish(db, LANGUAGES, "languages-" + loc, values, blob)
            if loc == "en":
                other = "en/unit/Entry Two.md"
                name = "Second Module"
                blob = stage(store, other, b"# Second Module\n\nRefer to the adapter voltage label.\n")
                publish(
                    db,
                    LANGUAGES,
                    "second-en",
                    values
                    | {
                        "path": other,
                        "path_in_repo": "static/" + other,
                        "title": name,
                        "product": name,
                        "sku": "T902",
                        "language_notices": ["shared_sku"],
                    },
                    blob,
                )
        db.execute(
            "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
            ("language-pages", LANGUAGES, LANGUAGES, "a" * 40, "directory", "c" * 64, 3, 1, now()),
        )
    assert run(store, once=True) == {"ready": 4}


def visit(browser, origin, width, output):
    with browser.new_context(viewport={"width": width, "height": 850}) as context:
        page = context.new_page()
        page.set_default_timeout(6000)
        external = []
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def restrict(route):
            if not route.request.url.startswith(origin + "/"):
                external.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        page.route("**/*", restrict)

        def capture(label):
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
            if output:
                page.screenshot(
                    path=str(output / f"{width}-{browser.browser_type.name}-{label}.png"),
                    full_page=True,
                )

        page.goto(origin + "/#languages")
        center = page.locator("section.center")
        tab = btn(center, "英日产品页")
        expect(tab).to_have_attribute("aria-current", "location")
        area = center.locator("section.product-languages")
        expect(center.locator(".heading")).to_contain_text("3 篇")
        lang = area.get_by_role("combobox", name="语言")
        series = area.get_by_role("combobox", name="系列")
        expect(lang).to_be_enabled()
        expect(series.locator("option")).to_have_count(2)
        capture("directory")
        series.select_option("Module")
        lang.select_option("en")
        q = area.get_by_role("searchbox")
        q.fill("T902 voltage")
        with page.expect_response(origin + "/api/v1/search") as req:
            q.press("Enter")
        assert req.value.request.post_data_json["filters"] == {"locale": "en", "series": "Module"}
        articles = area.locator("article.evidence")
        expect(articles).to_have_count(2)
        expect(articles.first.locator(".reference-match")).to_contain_text("候选产品")
        choice = area.get_by_role("combobox", name="候选型号")
        choice.select_option("Sample Module")
        capture("clarify")
        with page.expect_response(origin + "/api/v1/search") as narrowed:
            btn(area, "按型号查询").click()
            assert not errors, errors
        assert narrowed.value.request.post_data_json["filters"] == {
            "locale": "en",
            "series": "Module",
            "product": "Sample Module",
        }
        expect(articles).to_have_count(1)
        expect(area.locator(".product-scope")).to_contain_text("Sample Module")
        expect(articles.locator(".reference-match")).to_have_count(0)
        expect(articles).to_contain_text("English")
        expect(articles).to_contain_text("supply voltage")
        expect(articles.locator(".language-note")).to_contain_text("多个 SKU")
        expect(articles.get_by_role("link")).to_have_attribute(
            "href", "https://docs.m5stack.com/en/unit/Entry%20One"
        )
        articles.locator("summary").last.click()
        expect(articles).to_contain_text("SHA-256")
        capture("english")
        btn(articles, "读正文").click()
        modal = page.get_by_role("dialog")
        expect(modal).to_contain_text("supply voltage")
        expect(modal.locator(".language-note")).to_be_visible()
        capture("reader")
        page.keyboard.press("Escape")
        expect(modal).to_have_count(0)
        btn(articles, "核对中文页").click()
        expect(modal).to_contain_text("请核对模块的工作电压")
        capture("counterpart")
        page.keyboard.press("Escape")
        expect(modal).to_have_count(0)
        btn(area, "清除型号").click()
        expect(articles).to_have_count(2)
        choice.select_option("Second Module")
        btn(area, "按型号查询").click()
        expect(articles).to_have_count(1)
        expect(articles).to_contain_text("adapter voltage")
        expect(btn(articles, "核对中文页")).to_have_count(0)
        lang.select_option("ja")
        q.fill("T901")
        expect(area.locator(".product-scope")).to_be_hidden()
        q.press("Enter")
        expect(articles).to_contain_text("日本語")
        expect(articles.locator(".reference-match")).to_contain_text("按产品目录定位")
        expect(articles.get_by_role("link")).to_have_count(0)
        expect(articles.locator(".copy-note")).to_be_visible()
        btn(articles, "查看副本").click()
        expect(modal.locator(".copy-note")).to_be_visible()
        expect(modal.locator(".language-note")).to_be_visible()
        expect(modal).not_to_contain_text("e" * 64)
        capture("copy")
        page.keyboard.press("Escape")
        expect(modal).to_have_count(0)
        btn(center, "产品教程").click()
        expect(area).to_be_hidden()
        tab.click()
        expect(lang).to_have_value("ja")
        expect(articles).to_contain_text("日本語")
        btn(area, "重置").click()
        expect(lang).to_have_value("")
        expect(series).to_have_value("")
        expect(articles).to_have_count(0)
        q.fill("T901")
        q.press("Enter")
        expect(articles).to_have_count(2)
        capture("both")
        q.fill("T901 英文产品页 Sensor")
        q.press("Enter")
        table = articles.locator(".reference-table")
        expect(table.locator("tbody tr")).to_have_count(2)
        expect(table.locator("tbody tr").first.locator("td")).to_have_text(["T901", "Yes"])
        expect(table.locator("tbody tr").last.locator("td")).to_have_text(["T902", "No"])
        expect(table.locator("caption")).to_contain_text("按 SKU 分行")
        articles.locator(".edition-source summary").click()
        expect(articles.locator(".edition-source")).to_contain_text("| SKU | T901 | T902 |")
        capture("sku-table")
        q.fill("T901 英文产品页 Set Offset")
        q.press("Enter")
        expect(articles).to_have_count(2)
        warning = area.get_by_text("指令内容不同", exact=False)
        expect(warning).to_be_visible()
        expect(choice).to_have_count(0)
        capture("different-commands")
        q.fill('T901 英文产品页 "Prepare" "Set Offset"')
        q.press("Enter")
        expect(articles).to_have_count(1)
        expect(articles).to_contain_text("0x10")
        expect(articles).not_to_contain_text("0x11")
        expect(warning).to_have_count(0)
        capture("qualified-command")
        assert not external and not errors, (external, errors)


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
        prepare(store)
        with service(store, "products-docs,internal-docs,docs-center," + LANGUAGES) as origin:
            for name in args.browser or ("chromium", "firefox", "webkit"):
                with closing(getattr(pw, name).launch()) as browser:
                    for width in args.width or WIDTHS:
                        visit(browser, origin, width, args.screenshots)
                        print(name, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    main()
