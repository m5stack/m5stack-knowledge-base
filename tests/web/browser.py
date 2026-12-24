"""Opt-in browser checks against the real loopback service and disposable test data.

Run from the repository root using the command in tests/web/README.md.
No deployed instance, existing KB_HOME or operator credential is needed.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from benchmarks.replay_files import FIXTURE, seed, service
from kb.access import Policy, issue
from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run

WIDTHS = (1440, 1024, 768, 390, 320)
BODY = b"# Progress\r\n\r\nHardware team\r\n"
PRODUCT = (
    "# DemoChip\n\n## 规格参数\n\n| 规格 | 参数 |\n| --- | --- |\n| Flash | 24 MB |\n"
    "| 机械端子间距 | 2.8 mm |\n"
)
NAME = "note-" + ("example-" * 12) + "测试.md"


def provision(store):
    auth, expected = seed(store, json.loads(FIXTURE.read_bytes()))
    with store.connect() as db, transaction(db):
        granted = [*auth["librarian"]["files_collections"], "progress", "daily-reports", "rules"]
        policy = Policy(
            name="test-editor",
            scopes=["files.read", "search", "text.read", "write", "admin.read", "admin.write"],
            files_collections=granted,
            search_collections=["products-docs", "progress", "rules"],
            text_collections=["products-docs", "progress"],
            write_collections=["progress", "daily-reports"],
        )
        auth["editor"] = issue(db, policy, actor="local")
        auth["batch_reader"] = issue(
            db,
            Policy(name="batch-reader", scopes=["files.read"], files_collections=["products-docs"]),
            actor="local",
        )
        auth["publisher"] = issue(db, Policy(name="publisher", scopes=["admin.write"]), actor="local")
        auth["derived"] = issue(
            db,
            Policy(name="derived", scopes=["text.read"], text_collections=["products-docs"]),
            actor="local",
        )
        auth["rule_reader"] = issue(
            db,
            Policy(name="rule-reader", scopes=["search"], search_collections=["rules"]),
            actor="local",
        )
        auth["writer"] = issue(
            db,
            Policy(
                name="test-writer",
                scopes=["write"],
                write_docs=[{"collection": "progress", "doc_key": "only"}],
            ),
            actor="local",
        )
        for index in range(23):
            filename = f"spec-{index:02}.md" if index else NAME
            payload = PRODUCT.encode() if not index else f"# Example {index}".encode()
            if index == 1:
                payload += b"\n" + b"A sentence for pagination.\n" * 350 + b"Last line."
            if index == 2:
                payload += b"\n<b>literal HTML</b>"
            if index in (3, 4):
                filename = f"spec-{index:02}.cpp"
                payload = b" " * (1024 * 1024 + 1) if index == 3 else b"Z" * 65535 + "末尾".encode()
            product = "DemoChip" if not index else f"Example-{index:02}"
            receipt = publish(
                db,
                "products-docs",
                f"sample-{index}",
                {
                    "path": filename,
                    "product": product,
                    "kind": "document",
                    "version": "v2.1",
                    "hardware_version": "v1.3",
                    "subject": "<b>Test</b>" if not index else product,
                },
                stage(store, filename, payload),
            )
            if index == 2:
                sample = receipt
    run(store, once=True)
    return auth, expected, sample


def btn(page, name):
    return page.get_by_role("button", name=name, exact=True)


def login(page, principal):
    page.locator("#access-key").fill(principal["token"])
    page.locator("#access-key").press("Enter")
    expect(page.locator("#work")).to_be_visible()
    expect(page.locator("#access-key")).to_have_value("")
    assert "kb_session" not in page.evaluate("document.cookie")


def logout(page):
    page.locator("#account").click()
    btn(page, "退出登录").click()
    expect(page.locator("#login")).to_be_visible()


def search(page, text):
    q = page.get_by_role("searchbox")
    q.fill(text)
    with page.expect_response(lambda r: r.url.endswith("/api/v1/search")) as response:
        q.press("Enter")
    assert response.value.status == 200
    expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
    assert response.value.request.post_data_json["mode"] == "files"
    return response.value.json()["files"]


def screenshot(page, output, tag):
    width = page.viewport_size["width"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (tag, width)
    if output:
        page.evaluate("""() => Promise.allSettled(document.getAnimations()
            .filter(a => Number.isFinite(a.effect?.getComputedTiming().endTime))
            .map(a => a.finished))""")
        page.screenshot(path=output / f"{width}-{tag}.png", caret="initial")


def layout(page, client, auth, output):
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900 if width > 700 else 844})
        screenshot(page, output, "login")
    login(page, auth["editor"])
    btn(page, "文件").click()
    expect(page.locator(".folder-entry")).to_be_visible()
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900 if width > 700 else 844})
        screenshot(page, output, "library")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator(".matches article").first.evaluate("el => window.savedRow = el")
    refresh = btn(page, "刷新结果")
    refresh.focus()
    with page.expect_response(lambda r: "/files?" in r.url):
        refresh.press("Enter")
    expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
    expect(refresh).to_be_focused()
    assert page.evaluate("window.savedRow.isConnected")
    page.get_by_label("选择 spec-01.md").check()
    expect(page.locator(".batch-bar")).to_be_visible()
    change = client.post(
        "/api/v1/admin/collections",
        json={"id": "cursor-change", "channel": "upload"},
        headers={"Authorization": "Bearer " + auth["admin"]["token"]},
    )
    assert change.status_code == 201
    with page.expect_response(lambda r: "/files?" in r.url and "cursor=" in r.url) as expired:
        btn(page, "加载更多").click()
    assert expired.value.status == 409
    expect(btn(page, "重新查询")).to_be_visible()
    expect(page.locator(".matches article")).to_have_count(0)
    expect(page.locator(".batch-bar")).to_be_hidden()
    btn(page, "重新查询").click()
    expect(page.locator(".folder-entry")).to_be_visible()
    btn(page, "加载更多").click()
    expect(page.locator(".matches article")).to_have_count(23)
    assert page.locator(".target b").count() == 0
    page.evaluate("scrollTo(0, 0)")
    btn(page, "更多筛选").click()
    screenshot(page, output, "filters")
    btn(page, "更多筛选").click()
    page.locator(".folder-entry").click()
    expect(page.locator(".filename")).to_have_text("guide.pdf")
    page.locator(".crumbs button").first.click()
    expect(page.locator(".folder-entry")).to_be_visible()
    page.route("**/api/v1/search", lambda route: route.abort(), times=1)
    page.get_by_role("searchbox").fill("spec-01.md")
    page.get_by_role("searchbox").press("Enter")
    expect(page.locator(".results:visible")).to_contain_text("无法连接服务")
    btn(page, "重试").click()
    expect(page.locator(".filename")).to_have_text("spec-01.md")
    btn(page, "详情").click()
    panel = page.locator("dialog[open]").last
    btn(panel, "读正文").click()
    expect(panel.locator(".reading")).to_contain_text("# Example 1")
    btn(panel, "下一页").click()
    expect(panel.locator(".reading")).to_contain_text("Last line.")
    expect(btn(panel, "下一页")).to_be_disabled()
    btn(panel, "上一页").click()
    expect(btn(panel, "上一页")).to_be_disabled()
    expect(panel.locator(".reading")).to_contain_text("# Example 1")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")


def matrix(page, client, auth, expected):
    """Replay the same inputs and compare rendered identities and downloaded bytes."""
    fixture = json.loads(FIXTURE.read_bytes())
    mapping = {record["asset_id"]: key for key, (_, record, _) in expected.items()}
    passed = denied = downloads = 0
    for principal in fixture["principals"]:
        login(page, auth[principal])
        if "files.read" in auth[principal]["scopes"]:
            btn(page, "文件").click()
        for case in fixture["cases"]:
            if case["principal"] != principal:
                continue
            request = case["request"]
            want = case["expect"]
            if want["status"] == 403:
                # The forbidden controls cannot be selected. Verify the same
                # session's refusal as well as the rendered control set.
                if principal == "text_reader":
                    expect(btn(page, "文件")).to_have_count(0)
                else:
                    expect(
                        page.locator('[name=collection] option[value="design-sources"]')
                    ).to_have_count(0)
                response = page.context.request.post(
                    str(client.base_url).rstrip("/") + "/api/v1/search",
                    data={**request, "mode": "files"},
                    headers={"X-KB-Request": "web"},
                )
                assert response.status == 403 and set(response.json()) == {"detail"}, case["id"]
                denied += 1
                continue
            form = page.locator(".query:visible")
            btn(form, "重置").click()
            expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
            btn(form, "更多筛选").click()
            if "collections" in request:
                form.locator("[name=collection]").select_option(request["collections"][0])
            if "limit" in request:
                form.locator("[name=limit]").select_option(str(request["limit"]))
            for name, value in request.get("filters", {}).items():
                field = form.locator(f"[name={name}]")
                if name == "kind":
                    field.select_option(value)
                else:
                    field.fill(value)
            with page.expect_request(lambda r: r.url.endswith("/api/v1/search")) as sent:
                data = search(page, request["q"])
            assert sent.value.post_data_json == {
                "mode": "files",
                "filters": {},
                "limit": 20,
                "include_history": False,
                **request,
            }, case["id"]
            assert data["outcome"] == want["outcome"], case["id"]
            rows = page.locator(".matches article.file-row")
            expect(rows).to_have_count(len(want["asset_ids"]))
            actual = {mapping[row.get_attribute("data-asset-id")]: row for row in rows.all()}
            assert sorted(actual) == sorted(want["asset_ids"]), case["id"]
            for key, row in actual.items():
                linked = key in want["original_link_asset_ids"]
                expect(btn(row, "下载")).to_have_count(int(linked))
                if linked:
                    with page.expect_download() as download:
                        btn(row, "下载").click()
                    assert download.value.path().read_bytes() == expected[key][2], case["id"]
                    downloads += 1
            passed += 1
        logout(page)
    assert passed + denied == len(fixture["cases"])
    print(
        f"File matrix: {passed} browser queries, {denied} denied, {downloads} bytes-verified downloads"
    )


def preview(page, client, auth, expected, sample, output):
    login(page, auth["derived"])
    expect(btn(page, "文件")).to_have_count(0)
    page.locator("[name=doc_id]").fill(sample["doc_id"])
    page.locator("[name=revision]").fill("1")
    btn(page, "读正文").click()
    expect(page.locator(".reading")).to_contain_text("literal HTML")
    expect(page.locator(".reading b")).to_have_count(0)
    page.keyboard.press("Escape")
    page.goto(str(client.base_url).rstrip("/") + "/#file/" + sample["asset_id"])
    expect(page.locator("dialog[open]")).to_contain_text("没有原件权限")
    expect(btn(page, "预览原件")).to_have_count(0)
    page.keyboard.press("Escape")
    logout(page)

    login(page, auth["librarian"])
    btn(page, "文件").click()
    calls = []

    def record(request):
        if request.url.endswith("/original") or "/text?" in request.url:
            calls.append(request.url)

    page.on("request", record)
    for name in ("spec-02.md", "spec-03.cpp", "spec-04.cpp"):
        calls.clear()
        assert search(page, name)["outcome"] == "found"
        btn(page, "详情").click()
        panel = page.locator("dialog[open]").last
        expect(panel).to_contain_text(name)
        expect(btn(panel, "读正文")).to_have_count(0)
        assert not calls
        if name == "spec-03.cpp":
            expect(btn(panel, "预览原件")).to_have_count(0)
            expect(panel).to_contain_text("超过 1 MiB")
            expect(btn(panel, "下载")).to_be_visible()
        else:
            btn(panel, "预览原件").click()
            body = panel.locator(".preview")
            expect(body).not_to_be_empty()
            assert len(calls) == 1 and calls[0].endswith("/original")
            if name == "spec-02.md":
                expect(body).to_contain_text("<b>literal HTML</b>")
                expect(body.locator("*")).to_have_count(0)
            else:
                expect(panel).to_contain_text("仅显示前 64 KiB")
                assert body.text_content() == "Z" * 65535
            page.keyboard.press("Escape")
            expect(page.locator("dialog[open]")).to_have_count(1)
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)
    calls.clear()
    asset_id = expected["a04"][1]["asset_id"]
    page.goto(str(client.base_url).rstrip("/") + "/#file/" + asset_id)
    expect(page.locator("dialog[open]")).to_contain_text("main.cpp")
    assert not calls
    btn(page, "预览原件").click()
    expect(page.locator(".preview")).to_contain_text("int main()")
    assert len(calls) == 1 and calls[0].endswith(f"/{asset_id}/original")
    screenshot(page, output, "preview")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.remove_listener("request", record)
    logout(page)


def revoke_session(page, client, auth, expected, principal, key, action):
    reader = auth[principal]
    asset_id = expected[key][1]["asset_id"]
    page.goto(str(client.base_url).rstrip("/") + "/#file/" + asset_id)
    login(page, reader)
    expect(page.locator("dialog[open]")).to_contain_text(asset_id)
    revoked = client.post(
        f"/api/v1/admin/keys/{reader['id']}/revoke",
        headers={"Authorization": "Bearer " + auth["admin"]["token"]},
    )
    assert revoked.status_code == 200
    downloads = []

    def record(event):
        downloads.append(event)

    page.on("download", record)
    with page.expect_response(lambda r: r.url.endswith("/original")) as refused:
        btn(page.locator("dialog[open]"), action).click()
    assert refused.value.status == 401
    expect(page.locator("#login")).to_be_visible()
    expect(page.locator("body")).not_to_contain_text(asset_id)
    assert not downloads
    page.remove_listener("download", record)


def files(page, expected, output):
    question = "DemoBoard 原理图"
    result = search(page, question)
    assert result["outcome"] == "ambiguous"
    expect(page.locator(".matches article")).to_have_count(2)
    expect(btn(page, "下载")).to_have_count(0)
    expect(page.locator(".batch-check")).to_have_count(0)
    screenshot(page, output, "ambiguous")
    chosen = btn(page, "选定").first
    chosen.focus()
    chosen.press("Enter")
    details = page.locator("dialog[open]")
    expect(details).to_contain_text(expected["a01"][1]["asset_id"])
    expect(btn(details, "预览原件")).to_have_count(0)
    screenshot(page, output, "details")
    with page.expect_download() as event:
        btn(details, "下载").click()
    file = event.value
    assert file.suggested_filename == "schematic.pdf" and file.path().read_bytes() == expected["a01"][2]
    page.keyboard.press("Escape")
    expect(chosen).to_be_focused()
    page.locator('.query:visible input[name="hardware_version"]').fill("v1.0")
    assert search(page, question)["outcome"] == "found"
    with page.expect_download() as event:
        btn(page, "下载").click()
    assert event.value.path().read_bytes() == expected["a01"][2]
    page.locator('.query:visible input[name="hardware_version"]').clear()
    assert search(page, "DemoBoard-Lite 原理图")["outcome"] == "not_found"
    expect(page.locator(".matches:visible")).to_contain_text("没有符合条件的结果")
    for question, label in [("DemoSensor 数据手册", "尚未归档"), ("DemoBoard 固件", "暂不可用")]:
        assert search(page, question)["outcome"] == "found"
        expect(page.locator(".state")).to_have_text(label)
        expect(btn(page, "下载")).to_have_count(0)
        expect(page.locator(".batch-check")).to_have_count(0)
    assert search(page, "找一下 DemoBoard 的源文件")["outcome"] == "ambiguous"
    expect(page.locator(".matches article")).to_have_count(3)
    btn(page, "列出全部").click()
    expect(btn(page, "下载")).to_have_count(3)
    assert search(page, "DemoBoard 原理图")["outcome"] == "ambiguous"
    assert search(page, "列出 DemoBoard 的所有资料")["outcome"] == "found"
    expect(page.locator("article.file-row")).to_have_count(7)
    assert search(page, "DemoBoard 的 PCB 工程")["outcome"] == "found"
    with page.expect_download() as downloaded:
        btn(page, "下载").click()
    assert downloaded.value.path().read_bytes() == expected["a03"][2]


def batch(page, output):
    bar = page.locator(".batch-bar")
    panel = page.locator("dialog.batch-dialog[open]")
    line = panel.locator(".batch-list li")
    checks = page.locator(".batch-check input:checked")
    calls, downloads = [], []

    def record_request(request):
        if request.url.endswith("/original"):
            calls.append(request.url.split("/")[-2])

    def record_download(event):
        downloads.append(event)

    page.on("request", record_request)
    page.on("download", record_download)
    btn(page, "重置").click()
    first = page.get_by_label("选择 spec-02.md")
    last = page.get_by_label("选择 spec-22.md")
    first.check()
    expect(last).to_have_count(0)
    btn(page, "加载更多").click()
    last.check()
    expect(first).to_be_checked()
    expect(bar).to_contain_text("已选 2 份")
    btn(bar, "全选已加载").click()
    expect(bar).to_contain_text("最多 20 份")
    expect(checks).to_have_count(2)
    original = first.input_value()
    final = last.input_value()
    btn(bar, "批量取件").click()
    expect(line).to_have_count(2)
    expect(line.first).to_contain_text("spec-02.md")
    expect(line.last).to_contain_text("spec-22.md")
    expect(panel).to_contain_text("修订 1")
    screenshot(page, output, "batch-review")
    btn(panel, "返回选择").click()
    assert not calls and not downloads
    btn(bar, "批量取件").click()
    with (
        page.expect_download(lambda event: event.suggested_filename == "spec-02.md") as one,
        page.expect_download(lambda event: event.suggested_filename == "spec-22.md") as two,
    ):
        btn(panel, "确认取件").click()
    expect(panel).to_contain_text("已发起 2 / 2 份下载")
    assert calls == [original, final]
    assert one.value.path().read_bytes() == b"# Example 2\n<b>literal HTML</b>"
    assert two.value.path().read_bytes() == b"# Example 22"
    expect(line.locator(".success")).to_have_count(2)
    screenshot(page, output, "batch-result")
    btn(panel, "返回列表").click()

    # A corrupt response of exactly the original length cannot pass the digest check.
    first_bytes = one.value.path().read_bytes()
    page.route(
        f"**/files/{original}/original",
        lambda route: route.fulfill(body=b"!" * len(first_bytes)),
        times=1,
    )
    btn(bar, "批量取件").click()
    with page.expect_download() as good:
        btn(panel, "确认取件").click()
    expect(panel).to_contain_text("已发起 1 / 2 份下载")
    expect(line.first).to_contain_text("摘要不符")
    assert len(downloads) == 3 and good.value.suggested_filename == "spec-22.md"
    with page.expect_download() as retried:
        btn(line.first, "单独下载").click()
    assert retried.value.path().read_bytes() == first_bytes
    assert calls[-3:] == [original, final, original]
    expect(panel).to_contain_text("已发起 2 / 2 份下载")
    btn(panel, "返回列表").click()

    # Hold an in-flight response. Neither Stop nor Escape should start the next item.
    held = []

    def pause_response(route):
        held.append(route)
        page.evaluate("window.batchRequestHeld = true")

    for close in (False, True):
        calls.clear()
        page.evaluate("window.batchRequestHeld = false")
        page.route(f"**/files/{original}/original", pause_response, times=1)
        btn(bar, "批量取件").click()
        btn(panel, "确认取件").click()
        page.wait_for_function("window.batchRequestHeld")
        expect(line.first).to_contain_text("正在核验")
        if close:
            page.keyboard.press("Escape")
        else:
            btn(panel, "停止取件").click()
            expect(panel).to_contain_text("已停止取件")
            expect(line.last).to_contain_text("未发起下载")
            btn(panel, "返回列表").click()
        expect(panel).to_have_count(0)
        held.pop().abort()
        assert calls == [original] and len(downloads) == 4

    calls.clear()
    page.get_by_label("选择 spec-01.md").check()
    # Keep interception active for the whole sequence. Toggling it between
    # consecutive responses can race the preceding cancellation in WebKit.
    pattern = "**/files/*/original"

    def short_then_denied(route):
        if route.request.url.endswith(f"/{original}/original"):
            route.fulfill(body=b"short")
        else:
            route.fulfill(status=403, json={})

    page.route(pattern, short_then_denied)
    btn(bar, "批量取件").click()
    btn(panel, "确认取件").click()
    expect(line.first).to_contain_text("长度不符")
    expect(line.last).to_contain_text("未发起下载")
    expect(panel).to_contain_text("请刷新后核对权限")
    expect(btn(panel, "单独下载")).to_have_count(0)
    assert calls == [original, final] and len(downloads) == 4
    page.unroute(pattern, short_then_denied)
    btn(panel, "返回列表").click()
    expect(bar).to_be_hidden()

    # Non-file and unavailable entries never join a batch, even on explicit listing.
    data = search(page, "列出 DemoBoard 的所有资料")
    expect(bar).to_be_hidden()
    expect(page.locator("article.file-row .batch-check")).to_have_count(6)
    expect(page.locator("article:has(.problem) .batch-check")).to_have_count(0)
    page.locator(".batch-check input").first.check()
    btn(bar, "全选已加载").click()
    expect(checks).to_have_count(6)
    btn(bar, "清空选择").click()
    expect(checks).to_have_count(0)
    expect(bar).to_be_hidden()

    # An explicit search uses a different paging endpoint from the directory.
    page.locator(".query:visible button[aria-controls]").click()
    page.locator('.query:visible [name="limit"]').select_option("5")
    paged = search(page, "列出 DemoBoard 的所有资料")
    assert paged["next_cursor"] and len(paged["results"]) == 5
    first_hit = page.locator(".batch-check input").first
    first_hit.check()
    selected_id = first_hit.input_value()
    btn(page, "加载更多").click()
    expect(page.locator(".batch-check input")).to_have_count(6)
    expect(checks).to_have_count(1)
    assert checks.input_value() == selected_id
    page.locator(".batch-check input").last.check()
    expect(bar).to_contain_text("已选 2 份")
    search(page, "DemoBoard 原理图")
    expect(bar).to_be_hidden()
    expect(page.locator(".batch-check")).to_have_count(0)
    btn(page, "重置").click()

    listed = [asset for asset in data["results"] if asset.get("links")]
    listed[0]["size_bytes"] = 64 * 1024 * 1024
    listed[2]["sha256"] = None
    page.route(
        "**/api/v1/search",
        lambda route: route.fulfill(json={"outcome": data["outcome"], "results": [], "files": data}),
        times=1,
    )
    search(page, "列出 DemoBoard 的所有资料")
    available = page.locator(".batch-check input")
    expect(available).to_have_count(5)
    available.first.check()
    available.nth(1).click()
    expect(bar).to_contain_text("不超过 64 MiB")
    expect(checks).to_have_count(1)
    assert len(downloads) == 4
    page.remove_listener("request", record_request)
    page.remove_listener("download", record_download)
    btn(page, "重置").click()
    expect(bar).to_be_hidden()


def revoke_batch(page, client, auth):
    reader = auth["batch_reader"]
    login(page, reader)
    btn(page, "文件").click()
    checks = page.locator(".batch-check input")
    ids = []
    for index in range(3):
        checks.nth(index).check()
        ids.append(checks.nth(index).input_value())
    calls = []

    def record(request):
        if request.url.endswith("/original"):
            calls.append(request.url.split("/")[-2])

    def revoke(route):
        response = client.post(
            f"/api/v1/admin/keys/{reader['id']}/revoke",
            headers={"Authorization": "Bearer " + auth["admin"]["token"]},
        )
        assert response.status_code == 200
        route.continue_()

    page.on("request", record)
    page.route(f"**/files/{ids[1]}/original", revoke, times=1)
    btn(page, "批量取件").click()
    with page.expect_response(lambda r: r.url.endswith(f"/{ids[1]}/original")) as rejected:
        btn(page, "确认取件").click()
    assert rejected.value.status == 401
    expect(page.locator("#login")).to_be_visible()
    expect(page.locator(".batch-bar")).to_have_count(0)
    assert calls == ids[:2]
    page.remove_listener("request", record)


def knowledge(page, output, limited=False):
    btn(page, "规格").click()
    q = page.get_by_role("searchbox")
    q.fill("DemoChip 的 Flash 有多大")
    q.press("Enter")
    row = page.locator(".results:visible .evidence")
    expect(row).to_contain_text("24 MB")
    expect(row).to_contain_text("第 7 行")
    if limited:
        expect(btn(row, "读正文")).to_have_count(0)
        expect(btn(row, "查看原件")).to_have_count(0)
        return
    screenshot(page, output, "fact")
    btn(row, "读正文").click()
    expect(page.locator(".marked")).to_contain_text("24 MB")
    page.keyboard.press("Escape")
    btn(row, "查看原件").click()
    expect(page.locator("dialog[open]")).to_contain_text(NAME)
    page.keyboard.press("Escape")
    q.fill("DemoChip 一次充电能撑多久")
    q.press("Enter")
    expect(page.locator(".results:visible .notice.warn")).to_have_text("DemoChip 缺少续航时间的证据。")
    btn(page, "搜索").click()
    page.get_by_role("searchbox").fill("DemoChip 接线端子之间的间距是多少毫米")
    page.get_by_role("searchbox").press("Enter")
    expect(row).to_contain_text("相关规格原文，请核对字段和适用条件。")
    expect(row.locator("blockquote")).to_contain_text("2.8 mm")
    expect(row.locator(".fact-value")).to_have_count(0)
    btn(row, "读正文").click()
    expect(page.locator(".marked")).to_contain_text("机械端子间距")
    page.keyboard.press("Escape")
    page.get_by_role("searchbox").fill("DemoChip")
    page.get_by_role("searchbox").press("Enter")
    expect(page.locator(".results:visible .evidence").first).to_contain_text("DemoChip")
    query = page.locator(".query:visible")
    btn(query, "重置").click()
    btn(query, "更多筛选").click()
    query.locator('[name="kind"]').select_option("document")
    query.locator('[name="limit"]').select_option("5")
    btn(query, "查询").click()
    expect(page.locator(".results:visible .evidence")).to_have_count(5)
    btn(page, "加载更多").click()
    expect(page.locator(".results:visible .evidence")).to_have_count(10)


def clarifications(page, output, limited=False):
    """Exercise both knowledge tabs with synthetic response variants and real role-based UI."""
    form = page.locator(".query:visible")
    q = form.get_by_role("searchbox")
    results = page.locator(".results:visible")
    warning = results.locator(".notice.warn")
    rows = results.locator("article.evidence")
    choices = results.get_by_label("候选型号")

    def submit(endpoint, items, *, outcome="ambiguous", via_button=False, **fields):
        suffix = "/api/v1/search"
        body = {"outcome": outcome, "results": items, "total": len(items), **fields}
        page.route("**" + suffix, lambda route: route.fulfill(json=body), times=1)
        with page.expect_response(lambda r: r.url.endswith(suffix)) as response:
            if via_button:
                btn(results, "按型号查询").click()
            else:
                q.press("Enter")
        request = response.value.request.post_data_json
        assert request.get("mode") == ("facts" if endpoint == "facts" else None)
        assert "selection" not in request
        expect(results).to_have_attribute("aria-busy", "false")
        expect(rows).to_have_count(len(items))
        expect(btn(results, "列出全部")).to_have_count(0)
        expect(btn(results, "下载")).to_have_count(0)
        return request

    fact = {
        "type": "fact",
        "product": "DemoBoard",
        "attribute": "工作电流",
        "value": "背光开启 120 mA\n背光关闭 < 50 mA",
        "citation": {
            "doc_id": "d_fixture",
            "revision": 2,
            "collection": "products-docs",
            "asset_id": "a_fixture",
            "line_start": 11,
            "links": {"original": "/api/v1/files/a_fixture/original"},
        },
    }
    other = {
        "type": "passage",
        "product": "DemoModule",
        "snippet": "模块在 5 V 下测试。",
        "citation": {
            "doc_id": "d_other",
            "collection": "products-docs",
            "revision": 1,
            "line_start": 3,
        },
    }
    btn(page, "搜索").click()
    btn(form, "重置").click()
    form.locator("[name=collection]").select_option("products-docs")
    form.locator("button[aria-controls=search-filters]").click()
    form.locator("[name=hardware_version]").fill("v1.0")
    q.fill("工作电流是多少")
    question = "请确认型号 <b>DemoBoard</b> 或 DemoModule。"
    submit("search", [fact, other], clarification=question)
    expect(warning).to_contain_text(question)
    expect(warning.locator("b")).to_have_count(0)
    expect(rows.first).to_contain_text("第 11 行")
    expect(rows.last).to_contain_text(other["snippet"])
    expect(rows.last).to_contain_text("第 3 行")
    expect(btn(results, "读正文")).to_have_count(0 if limited else 2)
    expect(btn(results, "查看原件")).to_have_count(0 if limited else 1)
    expect(btn(results, "按型号查询")).to_be_disabled()
    expect(choices.locator("option")).to_have_count(3)
    if not limited:
        screenshot(page, output, "clarify-model")
        page.set_viewport_size({"width": 320, "height": 844})
        screenshot(page, output, "clarify-model")
    choices.select_option("DemoBoard")
    selected = {**fact, "matched_condition": "背光关闭 < 50 mA"}
    request = submit("search", [selected], outcome="found", via_button=True)
    assert request["filters"] == {"hardware_version": "v1.0", "product": "DemoBoard"}
    assert request["collections"] == ["products-docs"] and request["q"] == "工作电流是多少"
    expect(warning).to_have_count(0)
    expect(rows.locator("dd.fact-value")).to_have_text(selected["matched_condition"])
    expect(rows.locator(".condition-values dd").last).to_have_text(fact["value"])
    expect(rows.locator(".condition-values dd").last).to_be_visible()
    if limited:
        expect(btn(results, "读正文")).to_have_count(0)
        expect(btn(results, "查看原件")).to_have_count(0)
        return

    page.set_viewport_size({"width": 1440, "height": 900})
    btn(page, "规格").click()
    btn(form, "重置").click()
    q.fill("DemoBoard 工作电流")
    submit("facts", [fact, {**fact, "condition": "省电模式"}], clarification="请说明背光状态。")
    expect(warning).to_contain_text("请说明背光状态。")
    expect(choices).to_have_count(0)
    expect(rows.last).to_contain_text("省电模式")
    btn(results, "补充问题").click()
    expect(q).to_be_focused()
    page.keyboard.insert_text("，背光关闭")
    request = submit("facts", [selected], outcome="found")
    assert request["q"] == "DemoBoard 工作电流，背光关闭"
    expect(rows.locator(".condition-values dt")).to_have_text(["匹配条件与数值", "完整原文"])
    expect(rows.locator(".condition-values dd")).to_have_text(
        [selected["matched_condition"], fact["value"]]
    )
    screenshot(page, output, "condition")
    page.set_viewport_size({"width": 390, "height": 844})
    screenshot(page, output, "condition")
    q.fill("这个模块的参数是什么")
    submit("facts", [], clarification="请提供完整型号。")
    expect(warning).to_contain_text("请提供完整型号。")
    expect(results).not_to_contain_text("没有符合条件的结果")
    expect(choices).to_have_count(0)
    expect(btn(results, "加载更多")).to_have_count(0)
    btn(results, "补充问题").click()
    expect(q).to_be_focused()
    expect(q).to_have_value("这个模块的参数是什么")
    screenshot(page, output, "clarify-empty")
    page.set_viewport_size({"width": 1440, "height": 900})

    submit(
        "facts",
        [fact],
        clarification="请确认完整型号。",
        candidate_products=["DemoBoard", "DemoBoard-B"],
        coverage={"missing_products": ["DemoBoard-B"]},
    )
    expect(choices.locator("option")).to_have_count(3)
    choices.select_option("DemoBoard-B")
    selected_query = submit("facts", [], outcome="insufficient_evidence", via_button=True)
    assert selected_query["filters"]["product"] == "DemoBoard-B"
    expect(choices).to_have_count(0)
    btn(form, "重置").click()
    q.fill("CoreS3 的 Flash 和续航时间")
    submit(
        "facts",
        [{"type": "fact", "product": "CoreS3", "attribute": "Flash", "value": "16MB"}],
        outcome="insufficient_evidence",
        resolved_filters={"product": "CoreS3"},
        coverage={"missing_products": ["CoreS3"], "missing_attributes": {"CoreS3": ["runtime"]}},
    )
    expect(warning).to_have_text("CoreS3 缺少续航时间的证据。")
    expect(rows).to_contain_text("16MB")
    submit("facts", [], outcome="insufficient_evidence")
    expect(warning).to_have_text("证据不足，当前资料无法确认结论。")


def edit(page, client, auth, output):
    btn(page, "协作").click()
    form = page.locator("form.entry:visible")
    form.locator("input[type=file]").set_input_files(
        {"name": "progress.md", "mimeType": "text/markdown", "buffer": BODY}
    )
    form.locator('[name="doc_key"]').fill("team-progress")
    screenshot(page, output, "upload")
    with page.expect_response(lambda r: r.url.endswith("/progress/files")) as received:
        btn(form, "上传原件").click()
    assert received.value.status == 202
    first = received.value.json()
    expect(page.locator("#work")).to_contain_text(first["asset_id"])
    btn(page, "查看原件").click()
    btn(page.locator("dialog[open]"), "编辑文档").click()
    text = form.locator("textarea")
    expect(text).to_have_value(BODY.decode().replace("\r\n", "\n"))
    expect(form.locator('[name="expected_revision"]')).to_have_value("1")
    text.fill("Updated\n")
    screenshot(page, output, "edit")
    with page.expect_response(lambda r: r.url.endswith("/docs/team-progress")) as saved:
        btn(form, "保存修订").click()
    second = saved.value.json()
    assert second["revision"] == 2 and second["asset_id"] != first["asset_id"]
    # The link stays fixed after replacing the current revision.
    page.goto(str(client.base_url) + "/#file/" + first["asset_id"])
    expect(page.locator("dialog[open]")).to_contain_text(first["asset_id"])
    with page.expect_download() as event:
        btn(page.locator("dialog[open]"), "下载").click()
    assert event.value.path().read_bytes() == BODY
    page.keyboard.press("Escape")
    btn(page, "写入文档").click()
    text.fill("browser draft")
    competing = client.put(
        "/api/v1/collections/progress/docs/team-progress",
        headers={"Authorization": "Bearer " + auth["editor"]["token"], "If-Match": '"2"'},
        json={"markdown": "Other editor"},
    )
    assert competing.status_code == 200
    btn(form, "保存修订").click()
    expect(form).to_contain_text("修订冲突")
    expect(text).to_have_value("browser draft")
    btn(form, "清空").click()
    btn(page, "放弃草稿").click()
    form.locator('[name="collection"]').select_option("daily-reports")
    form.locator('[name="author_id"]').fill("editor")
    form.locator('[name="report_date"]').fill("2026-12-17")
    expect(form.locator('[name="doc_key"]')).to_have_value("report:editor:2026-12-17")
    text.fill("Daily report")
    with page.expect_response(lambda r: "/daily-reports/docs/" in r.url) as published:
        btn(form, "保存修订").click()
    assert published.value.status == 200
    btn(page, "写入文档").click()
    for field in ("doc_key", "report_date", "author_id", "expected_revision"):
        expect(form.locator(f"[name={field}]")).not_to_be_editable()
    btn(form, "清空").click()
    btn(page, "文件").click()
    btn(page.locator(".tree"), "日报").click()
    query = page.locator(".query:visible")
    query.get_by_label("作者 ID").fill("editor")
    query.get_by_label("内容日期").fill("2026-12-17")
    query.get_by_role("searchbox").clear()
    btn(query, "查找").click()
    expect(page.locator(".results:visible article")).to_have_count(1)
    expect(page.locator(".results:visible article")).to_contain_text("内容待解析")
    btn(page, "详情").click()
    btn(page.locator("dialog[open]"), "编辑文档").click()
    expect(text).to_have_value("Daily report")
    for field in ("doc_key", "report_date", "author_id", "expected_revision"):
        expect(form.locator(f"[name={field}]")).not_to_be_editable()
    expect(form.locator("[name=doc_key]")).to_have_value("report:editor:2026-12-17")
    btn(page, "文件").click()
    btn(page.locator(".tree"), "产品文档").click()
    expect(query.locator("[name=collection]")).to_have_value("")
    expect(query.locator("[name=author]")).to_have_value("")
    btn(page, "搜索").click()
    btn(query, "重置").click()
    query.locator("[name=collection]").select_option("progress")
    query.get_by_role("searchbox").fill("Other editor")
    btn(query, "查询").click()
    expect(page.locator(".results:visible")).to_contain_text("1 份内容待解析")


def admin(page, output):
    btn(page, "管理").click()
    expect(page.locator(".metrics")).to_be_visible()
    screenshot(page, output, "admin")
    btn(page, "新建集合").click()
    panel = page.locator("dialog[open]")
    panel.locator('input[name="id"]').fill("example-collection")
    btn(panel, "新建集合").click()
    expect(panel).to_have_count(0)
    nav = page.get_by_label("管理栏目")
    nav.select_option("collections")
    expect(page.locator(".table-wrap")).to_contain_text("example-collection")
    nav.select_option("keys")
    btn(page, "创建密钥").click()
    panel.locator('[name="name"]').fill("ephemeral")
    panel.get_by_label("权限模板").select_option("search")
    panel.locator('input[name="collections"][value="example-collection"]').check()
    with page.expect_response("**/api/v1/admin/keys") as reply:
        btn(panel, "创建密钥").click()
    assert reply.value.status == 201
    policy = reply.value.request.post_data_json
    assert policy["scopes"] == ["search"]
    assert policy["search_collections"] == ["example-collection"]
    expect(panel.get_by_label("访问密钥")).to_have_attribute("type", "password")
    page.keyboard.press("Escape")
    row = page.locator("tr").filter(has_text="ephemeral")
    btn(row, "查看").click()
    expect(panel).to_contain_text("example-collection")
    btn(panel, "撤销密钥").click()
    btn(page, "撤销").click()
    expect(panel).to_have_count(0)
    expect(row.locator("td").last).not_to_have_text("—")
    for code in ("audit", "usage", "jobs"):
        nav.select_option(code)
        expect(page.locator(".table-wrap")).to_be_visible()


def rules(page, auth, output):
    # A publisher can create a rule without being able to look it up.
    login(page, auth["publisher"])
    btn(page.locator("#sections"), "规则").click()
    expect(page.locator('input[name="as_of"]')).to_have_count(0)
    expect(btn(page, "查询规则")).to_have_count(0)
    form = page.locator("form.entry:visible")
    statement = "核对 <b>提交信息</b>"
    for key, value in {
        "rule_id": "commit-title",
        "owner": "team",
        "statement": statement,
        "effective_from": "2026-12-01",
        "review_at": "2026-12-18",
        "repos": "demo/firmware",
        "paths": "src/**",
        "actions": "commit",
        "branches": "main\nrelease/*",
    }.items():
        form.locator(f'[name="{key}"]').fill(value)
    screenshot(page, output, "publish-rule")
    btn(form, "核对并发布").click()
    expect(page.locator("dialog[open]")).to_contain_text(statement)
    expect(page.locator("dialog b")).to_have_count(0)
    btn(page, "确认发布").click()
    expect(form).to_contain_text("已发布")
    expect(form.locator('[name="expected_revision"]')).to_have_value("1")
    form.locator('[name="priority"]').fill("4")
    btn(form, "核对并发布").click()
    btn(page, "确认发布").click()
    expect(form.locator('[name="expected_revision"]')).to_have_value("2")
    form.locator('[name="expected_revision"]').fill("1")
    btn(form, "核对并发布").click()
    btn(page, "确认发布").click()
    expect(page.locator("dialog .error")).to_be_visible()
    page.keyboard.press("Escape")
    expect(form.locator('[name="statement"]')).to_have_value(statement)
    form.locator('[name="expected_revision"]').clear()
    form.locator('[name="rule_id"]').fill("ban-title")
    form.locator('[name="severity"]').select_option("must_not")
    btn(form, "核对并发布").click()
    btn(page, "确认发布").click()
    expect(form).to_contain_text("已发布")
    logout(page)
    for identity in ("rule_reader", "editor"):
        login(page, auth[identity])
        btn(page.locator("#sections"), "规则").click()
        query = page.locator("form.entry:visible")
        for key, value in {
            "repo": "demo/firmware",
            "branch": "release/test",
            "action": "commit",
            "paths": "src/display.cpp\ntest/unrelated.cpp",
            "as_of": "2026-12-19",
        }.items():
            query.locator(f'[name="{key}"]').fill(value)
        btn(query, "查询规则").click()
        expect(query).to_contain_text("冲突")
        articles = page.locator("article.rule")
        expect(articles).to_have_count(2)
        first = articles.first
        expect(first).to_contain_text("src/display.cpp")
        expect(first).not_to_contain_text("test/unrelated.cpp")
        expect(first).to_contain_text("已到复审日期")
        if identity == "rule_reader":
            expect(btn(page, "发布规则")).to_have_count(0)
            expect(btn(page, "查看原件")).to_have_count(0)
            expect(page.locator('input[name="rule_id"]')).to_have_count(0)
            screenshot(page, output, "rule-match")
        else:
            expect(btn(page, "发布规则")).to_be_visible()
            btn(first, "查看原件").click()
            expect(page.locator("dialog[open]")).to_contain_text(".json")
            page.keyboard.press("Escape")
        query.locator('[name="branch"]').fill("feature/test")
        btn(query, "查询规则").click()
        expect(query).to_contain_text("未命中")
        expect(articles).to_have_count(0)
        logout(page)


def mobile(browser, url, auth, expected, output):
    context = browser.new_context(
        locale="zh-CN",
        accept_downloads=True,
        reduced_motion="reduce",
        viewport={"width": 390, "height": 844},
        has_touch=True,
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    page.goto(url)
    login(page, auth["editor"])
    btn(page, "文件").click()
    page.locator(".tree summary").tap()
    page.keyboard.press("Escape")
    expect(page.locator(".tree summary")).to_be_focused()
    page.locator(".tree summary").tap()
    btn(page.locator(".tree"), "原理图").tap()
    page.locator(".folder-entry").filter(has_text="DemoBoard").tap()
    page.locator(".folder-entry").filter(has_text="v1.0").tap()
    expect(page.locator(".filename")).to_have_text("schematic.pdf")
    screenshot(page, output, "folder")
    with page.expect_download() as download:
        btn(page, "下载").tap()
    assert download.value.path().read_bytes() == expected["a01"][2]
    assert search(page, "DemoBoard 原理图")["outcome"] == "ambiguous"
    btn(page, "选定").first.tap()
    expect(page.locator("dialog[open]")).to_contain_text("硬件版本")
    screenshot(page, output, "selected")
    btn(page, "关闭").tap()
    search(page, "列出 DemoBoard 的所有资料")
    page.locator(".batch-check").first.tap()
    btn(page, "全选已加载").tap()
    btn(page, "批量取件").tap()
    expect(page.locator(".batch-list li")).to_have_count(6)
    screenshot(page, output, "batch-review")
    btn(page, "返回选择").tap()
    btn(page, "清空选择").tap()
    btn(page, "筛选条件").tap()
    screenshot(page, output, "all-filters")
    btn(page, "协作").tap()
    screenshot(page, output, "upload")
    btn(page, "管理").tap()
    expect(page.locator(".metrics")).to_be_visible()
    screenshot(page, output, "admin")
    logout(page)
    context.close()


def exercise(browser, output):
    with tempfile.TemporaryDirectory(prefix="kb-web-") as tmp:
        store = Store(Path(tmp) / "store")
        auth, expected, sample = provision(store)
        with service(store, live=True) as client:
            context = browser.new_context(locale="zh-CN", accept_downloads=True)
            page = context.new_page()
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            # Playwright WebKit injects an empty "body {}" style for screenshots.
            # Capture CSP violations from the page and allow only that known tool injection.
            page.add_init_script("""
                let injected = 0;
                new MutationObserver(records => {
                  for (const r of records) for (const node of r.addedNodes)
                    if (node.nodeName === 'STYLE' && node.textContent === 'body {}') injected++;
                }).observe(document, {childList: true, subtree: true});
                document.addEventListener('securitypolicyviolation', e => {
                  if (e.effectiveDirective === 'style-src-elem' && e.blockedURI === 'inline' &&
                      e.lineNumber === 5 && !e.sourceFile && injected > 0) { injected--; return; }
                  console.error('TEST_CSP:' + e.effectiveDirective);
                });
            """)
            page.on(
                "console", lambda m: errors.append(m.text) if m.text.startswith("TEST_CSP:") else None
            )
            page.goto(str(client.base_url))
            expect(page.locator("#access-key")).to_be_visible()
            assert page.locator(".brand img").evaluate("image => image.naturalWidth > 0")
            try:
                layout(page, client, auth, output)
                files(page, expected, output)
                batch(page, output)
                knowledge(page, output)
                clarifications(page, output)
                edit(page, client, auth, output)
                admin(page, output)
                logout(page)
                login(page, auth["text_reader"])
                expect(btn(page, "文件")).to_have_count(0)
                expect(page.locator(".batch-check")).to_have_count(0)
                knowledge(page, output, limited=True)
                clarifications(page, output, limited=True)
                logout(page)
                login(page, auth["writer"])
                expect(btn(page, "文件")).to_have_count(0)
                expect(btn(page, "管理")).to_have_count(0)
                expect(btn(page, "规则")).to_have_count(0)
                btn(page, "写入文档").click()
                form = page.locator("form.entry:visible")
                expect(form.locator('[name="doc_key"]')).to_have_value("only")
                form.locator("textarea").fill("Submitted")
                btn(form, "保存修订").click()
                expect(page.locator("dl.info:visible")).to_contain_text("内部修订")
                expect(btn(page, "查看原件")).to_have_count(0)
                logout(page)
                rules(page, auth, output)
                matrix(page, client, auth, expected)
                preview(page, client, auth, expected, sample, output)
                revoke_batch(page, client, auth)
                revoke_session(page, client, auth, expected, "schematic_reader", "a01", "下载")
                revoke_session(page, client, auth, expected, "librarian", "a04", "预览原件")
            finally:
                if errors:
                    print("Client errors", errors)
                context.close()
            assert not errors
            mobile(browser, str(client.base_url), auth, expected, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], default="chromium")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = getattr(p, args.browser).launch()
        try:
            exercise(browser, args.screenshots)
            print(f"{args.browser} {browser.version} passed")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
