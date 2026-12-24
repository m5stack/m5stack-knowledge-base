"""Role navigation, Agent onboarding and one-time keys on a disposable loopback service.

Grants, downloads, tool listings and model status use the actual API.
The model provider, network failures and damaged responses use fixtures.
"""

import argparse
import hashlib
import json
import os
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from traceback import extract_tb
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

import httpx
from playwright.sync_api import expect, sync_playwright

from benchmarks.replay_files import service
from kb import models, vectors
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from tests import test_models
from tests.web.browser import WIDTHS, btn, login, logout

AGENT_TAB = "MCP 与 Skill 接入"
READ = ["files.read", "search", "text.read"]
FILES = ["find_files", "list_files", "get_original_file", "search"]
TOOLS = FILES + ["facts", "read"]
PACKAGE = "/api/v1/integrations/skill.zip"


def seed(store):
    identity = {"admin": bootstrap(store)}
    with store.connect() as db, transaction(db):
        for name, scopes in (
            ("file-reader", ["files.read"]),
            ("reader", READ),
            ("issuer", ["admin.write"]),
            ("auditor", ["admin.read"]),
        ):
            data = Policy(
                name=name,
                scopes=scopes,
                files_collections=["products-docs"] if "files.read" in scopes else [],
                search_collections=["products-docs"] if "search" in scopes else [],
                text_collections=["products-docs"] if "text.read" in scopes else [],
            )
            identity[name] = issue(db, data, actor="local")
        identity["editor"] = issue(
            db,
            Policy(
                name="协作与规则查询的专用身份",
                scopes=READ + ["write"],
                files_collections=["products-docs"],
                search_collections=["products-docs", "rules"],
                text_collections=["products-docs"],
                write_collections=["progress"],
            ),
            actor="local",
        )
    return identity


def check_tools(page, base, required):
    btn(page, AGENT_TAB).click()
    expect(page.locator(".endpoint code")).to_have_text(base + "/mcp")
    expect(page.get_by_role("link", name="完整接入指南")).to_have_attribute(
        "href", "https://github.com/m5stack/m5stack-knowledge-base/blob/main/docs/AGENT-SETUP.md"
    )
    expect(page.get_by_role("link", name="获取 Skill")).to_have_attribute(
        "href",
        "https://github.com/m5stack/m5stack-knowledge-base/tree/main/skills/m5stack-knowledge-base",
    )
    check = btn(page, "检查当前工具")
    if required == FILES:
        page.route("**/mcp", lambda r: r.abort(), times=1)
        check.press("Enter")
        expect(page.locator(".probe .error")).to_be_visible()
    methods = []

    def observe(request):
        if request.url == base + "/mcp":
            assert request.method == "POST"
            assert "authorization" not in request.headers
            methods.append(request.post_data_json["method"])

    page.on("request", observe)
    check.press("Enter")
    expect(page.locator(".probe .notice")).to_contain_text("连接成功")
    page.remove_listener("request", observe)
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
    expect(check).to_be_focused()
    assert sorted(page.locator(".tool-list code").all_text_contents()) == sorted(required)
    if not required:
        expect(page.locator(".probe")).to_contain_text("没有可用的资料工具")


def denied(page, base):
    response = page.request.post(
        base + "/api/v1/admin/keys",
        headers={"X-KB-Request": "web"},
        data={"name": "must-be-refused", "scopes": READ, "files_collections": ["products-docs"]},
    )
    assert response.status == 403
    expect(btn(page, "创建密钥")).to_have_count(0)


def skill_package(page, base):
    download = btn(page, "下载 Skill 包")
    url = base + PACKAGE
    observed = []

    def observe(artifact):
        observed.append(artifact)

    page.on("download", observe)
    page.route(
        url,
        lambda r: r.fulfill(
            content_type="application/zip",
            headers={"X-Content-SHA256": "0" * 64, "Content-Length": "4"},
            body=b"demo",
        ),
        times=1,
    )
    download.click()
    expect(page.locator(".skill-package .error")).to_contain_text("校验失败")
    assert not observed
    with page.expect_download() as transfer, page.expect_response(url) as reply:
        download.click()
    assert reply.value.status == 200 and "no-store" in reply.value.headers["cache-control"]
    assert "authorization" not in reply.value.request.headers
    artifact = transfer.value
    assert artifact.suggested_filename == "m5stack-knowledge-base.zip"
    try:
        path = artifact.path()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == reply.value.headers["x-content-sha256"]
        with ZipFile(path) as archive:
            assert set(archive.namelist()) == {
                "AGENT-SETUP.md",
                "m5stack-knowledge-base/SKILL.md",
                "m5stack-knowledge-base/agents/openai.yaml",
                "m5stack-knowledge-base/scripts/mcp_client.py",
            }
    finally:
        artifact.delete()
        page.remove_listener("download", observe)
    expect(page.locator(".skill-package .success")).to_contain_text("SHA-256 校验通过")
    expect(page.locator(".skill-package .success code")).to_have_text(
        reply.value.headers["x-content-sha256"]
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def take_secret(page):
    panel = page.get_by_role("dialog", name="保存新密钥")
    token = panel.get_by_label("访问密钥")
    expect(token).to_have_attribute("type", "password")
    value = token.input_value()
    assert value.startswith("kb_") and len(value) > 30
    # Clipboard denial must not produce a second, unmasked input.
    btn(panel, "复制密钥").click()
    expect(panel.get_by_role("status")).to_contain_text("手动复制")
    expect(panel.locator("input")).to_have_count(1)
    expect(token).to_have_attribute("type", "password")
    btn(panel, "显示").click()
    expect(token).to_have_attribute("type", "text")
    btn(panel, "隐藏").click()
    expect(token).to_have_attribute("type", "password")
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)
    assert page.evaluate(
        """secret => [location.href, document.body.innerText, document.body.innerHTML,
          JSON.stringify(history.state), JSON.stringify(localStorage), JSON.stringify(sessionStorage)]
          .every(s => !s.includes(secret))""",
        value,
    )
    return {"token": value}


def quick_grant(page):
    btn(page, "创建密钥").click()
    panel = page.get_by_role("dialog", name="创建访问密钥")
    panel.get_by_label("身份名称").fill("快速授权助手")
    preset = panel.get_by_label("权限模板")
    expect(preset).to_have_value("reader")
    expect(panel.get_by_text("授予全局管理权限", exact=True)).to_be_hidden()
    selected = panel.locator('input[name="collections"]:checked')
    products = panel.locator('input[name="collections"][value="products-docs"]')
    progress = panel.locator('input[name="collections"][value="progress"]')
    query = panel.locator('input[name="collection_filter"]')
    expect(products).to_be_visible()
    expect(selected).to_have_count(0)
    progress.check()
    query.fill("产品文档")
    expect(progress).to_be_hidden()
    expect(products).to_be_visible()
    btn(panel, "清空选择").click()
    expect(selected).to_have_count(0)
    query.fill("products-docs")
    btn(panel, "全选匹配项").click()
    expect(selected).to_have_count(1)
    expect(products).to_be_checked()
    query.fill("")
    progress.check()
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")

    # Custom mode inherits only the selected read scopes. Its extra grants
    # must never leak back into the quick preset, even when folded away.
    preset.select_option("custom")
    rows = panel.locator(".grant-row")
    expect(rows).to_have_count(2)
    by_id = {row.get_by_label("授权集合").input_value(): row for row in rows.all()}
    assert set(by_id) == {"products-docs", "progress"}
    for row in by_id.values():
        expect(row.get_by_label("取原件")).not_to_be_checked()
        expect(row.get_by_label("检索")).to_be_checked()
        expect(row.get_by_label("读正文")).to_be_checked()
    by_id["progress"].get_by_label("写入").check()
    panel.get_by_text("限定写入范围", exact=True).click()
    panel.locator('[name="write_docs"]').fill("daily-reports/notes")
    panel.locator('[name="write_prefixes"]').fill("daily-reports/docs/")
    admin = panel.get_by_text("授予全局管理权限", exact=True)
    admin.click()
    panel.locator('[name="admin.read"]').check()
    panel.locator('[name="admin.write"]').check()
    admin.click()
    expect(panel.locator(".notice.warn")).to_contain_text("可签发其他密钥")
    preset.select_option("reader")
    expect(panel.locator(".notice.warn")).to_be_hidden()
    expect(products).to_be_checked()
    expect(progress).to_be_checked()
    requests = []

    def observe(request):
        if request.method == "POST" and urlsplit(request.url).path == "/api/v1/admin/keys":
            requests.append(request.post_data_json)

    page.on("request", observe)
    btn(panel, "API 预览").click()
    preview = page.get_by_role("dialog", name="API 请求预览")
    expect(preview).to_contain_text("Idempotency-Key")
    raw = preview.get_by_label("JSON 请求体").input_value()
    assert "token" not in raw and "Authorization" not in raw
    btn(preview, "复制 JSON").click()
    expect(preview.get_by_label("待复制的内容")).to_have_value(raw)
    assert preview.evaluate("node => node.scrollWidth <= node.clientWidth")
    page.keyboard.press("Escape")
    expect(preview).to_have_count(0)
    expect(btn(panel, "API 预览")).to_be_focused()
    assert not requests
    with page.expect_response("**/api/v1/admin/keys") as reply:
        btn(panel, "创建密钥").click()
    page.remove_listener("request", observe)
    assert requests == [json.loads(raw)]
    assert reply.value.status == 201
    key = take_secret(page)
    me = page.request.get(
        urljoin(reply.value.url, "/api/v1/me"), headers={"Authorization": "Bearer " + key["token"]}
    )
    assert me.status == 200
    for policy in (reply.value.request.post_data_json, me.json()):
        assert policy["scopes"] == ["search", "text.read"]
        for field in ("search_collections", "text_collections"):
            assert sorted(policy[field]) == ["products-docs", "progress"]
        for field in ("files_collections", "write_collections", "write_docs", "write_prefixes"):
            assert not policy.get(field)


def create(page, name, capture):
    # The first attempt to fetch the catalog fails. Retrying preserves the name.
    page.route("**/api/v1/admin/collections?*", lambda r: r.abort(), times=1)
    btn(page, "创建密钥").press("Enter")
    panel = page.get_by_role("dialog", name="创建访问密钥")
    expect(panel.locator('[name="name"]')).to_be_focused()
    panel.locator('[name="name"]').fill(name)
    btn(panel, "重新读取集合").click()
    expect(panel.locator('[name="name"]')).to_have_value(name)
    submit = btn(panel, "创建密钥")
    submit.click()
    expect(panel.locator(".issue-actions .error")).to_be_visible()
    panel.get_by_label("权限模板").select_option("readonly")
    panel.get_by_label("权限模板").select_option("custom")
    first = panel.locator(".grant-row").first
    first.get_by_label("授权集合").select_option("products-docs")
    for operation in ("取原件", "检索", "读正文"):
        expect(first.get_by_label(operation)).to_be_checked()
    expect(first.get_by_label("写入")).to_be_disabled()
    for operation in ("取原件", "检索", "读正文"):
        first.get_by_label(operation).uncheck()
    submit.click()
    expect(panel.locator(".issue-actions .error")).to_contain_text("至少一项权限")
    for operation in ("取原件", "检索", "读正文"):
        first.get_by_label(operation).check()
    btn(panel, "添加集合权限").click()
    second = panel.locator(".grant-row").nth(1)
    expect(second.locator('option[value="products-docs"]')).to_be_disabled()
    second.get_by_label("授权集合").select_option("progress")
    second.get_by_label("写入").check()
    second.get_by_label("授权集合").select_option("schematics")
    expect(second.get_by_label("写入")).to_be_disabled()
    expect(second.get_by_label("写入")).not_to_be_checked()
    second.get_by_label("授权集合").select_option("progress")
    second.get_by_label("写入").check()
    panel.get_by_text("限定写入范围", exact=True).click()
    panel.locator('[name="write_docs"]').fill("progress/test")
    submit.click()
    expect(panel.locator(".issue-actions .error")).to_contain_text("已授权写入整个集合")
    panel.locator('[name="write_docs"]').fill("")
    panel.get_by_text("限定写入范围", exact=True).click()
    expect(panel.locator(".issue-actions .error")).to_have_count(0)
    admin = panel.get_by_text("授予全局管理权限", exact=True)
    admin.click()
    grant = panel.get_by_label("创建密钥、重建和撤回")
    expect(grant).not_to_be_checked()
    grant.check()
    admin.click()
    expect(panel.locator(".notice.warn")).to_contain_text("可签发其他密钥")
    admin.click()
    grant.uncheck()
    admin.click()
    expect(panel.locator(".notice.warn")).to_be_hidden()
    first.get_by_label("授权集合").focus()
    capture("grant")
    with page.expect_response("**/api/v1/admin/keys") as reply:
        submit.press("Enter")
    assert reply.value.status == 201
    assert "no-store" in reply.value.headers["cache-control"]
    data = reply.value.request.post_data_json
    assert data["scopes"] == READ + ["write"]
    for k in ("files_collections", "search_collections", "text_collections"):
        assert data[k] == ["products-docs", "progress"]
    assert data["write_collections"] == ["progress"]
    return take_secret(page)


def lifecycle(browser, page, base, capture):
    self_row = page.locator(".key-table tr").filter(has_text="当前身份")
    btn(self_row, "查看").click()
    expect(btn(page, "撤销密钥")).to_have_count(0)
    expect(btn(page, "轮换密钥")).to_have_count(0)
    # Trigger a fast follow-up click while the previous dialog's history
    # entry is being removed. Wait for popstate before checking the field.
    page.get_by_role("dialog", name="授权详情").evaluate(
        """(panel, create) => {
            panel.addEventListener('close', () => {
                window.addEventListener('popstate', () => { create.dataset.settled = 'true'; }, {once: true});
                create.focus();
                create.click();
            }, {once: true});
        }""",
        page.locator(".management .heading .primary").element_handle(),
    )
    page.keyboard.press("Escape")
    expect(page.locator(".management .heading .primary")).to_have_attribute("data-settled", "true")
    expect(page.get_by_role("dialog", name="创建访问密钥").locator('[name="name"]')).to_be_focused()
    page.keyboard.press("Escape")
    name = "资料协作助手"
    first = create(page, name, capture)
    rows = page.locator(".key-table tr").filter(has_text=name)
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("有效")
    previous = rows.element_handle()
    refresh = btn(page, "刷新")
    with page.expect_response("**/api/v1/admin/keys?*"):
        refresh.press("Enter")
    expect(page.locator(".admin-records")).to_have_attribute("aria-busy", "false")
    expect(refresh).to_be_focused()
    assert previous.evaluate("row => row.isConnected")
    capture("keys")
    with closing(browser.new_page()) as member:
        member.goto(base)
        login(member, first)
        expect(member.locator("#role-name")).to_have_text("协作者")
        expect(btn(member, "协作")).to_be_visible()
        denied(member, base)
        check_tools(member, base, TOOLS + ["write_document", "get_write_job"])
        btn(rows, "查看").click()
        detail = page.get_by_role("dialog", name="授权详情")
        expect(detail).to_contain_text("progress")
        btn(detail, "轮换密钥").click()
        btn(page, "轮换").click()
        second = take_secret(page)
        assert first != second
        assert member.request.get(base + "/api/v1/me").status == 401
        member.reload()
        login(member, second)
        me = member.request.get(base + "/api/v1/me").json()
        assert me["write_collections"] == ["progress"] and set(me["scopes"]) == {*READ, "write"}
        active = rows.filter(has_text="有效")
        expect(active).to_have_count(1)
        btn(active, "查看").press("Enter")
        btn(page, "撤销密钥").click()
        btn(page, "撤销").click()
        expect(rows.filter(has_text="已撤销")).to_have_count(2)
        assert member.request.get(base + "/api/v1/me").status == 401
        for key in (first, second):
            assert (
                member.request.get(
                    base + "/api/v1/me", headers={"Authorization": "Bearer " + key["token"]}
                ).status
                == 401
            )


def limited_grant(page):
    btn(page, "创建密钥").click()
    panel = page.get_by_role("dialog", name="创建访问密钥")
    panel.locator('[name="name"]').fill("受限协作身份")
    expiry = panel.locator('[name="expires_at"]')
    expiry.fill("2000-01-01T00:00")
    panel.get_by_label("权限模板").select_option("custom")
    panel.get_by_text("限定写入范围", exact=True).click()
    panel.locator('[name="write_docs"]').fill("progress/notes")
    panel.locator('[name="write_prefixes"]').fill("progress/docs/")
    submit = btn(panel, "创建密钥")
    submit.click()
    expect(panel.locator(".issue-actions .error")).to_contain_text("当前时间之后")
    expiry.fill("2099-01-01T00:00")
    with page.expect_response("**/api/v1/admin/keys") as reply:
        submit.click()
    assert reply.value.status == 201
    data = reply.value.request.post_data_json
    assert data["expires_at"].endswith("Z")
    assert data["scopes"] == ["write"] and not data["write_collections"]
    assert data["write_docs"] == [{"collection": "progress", "doc_key": "notes"}]
    assert data["write_prefixes"] == [{"collection": "progress", "prefix": "docs/"}]
    take_secret(page)


def model_states(page, capture):
    url = "**/api/v1/admin/retrieval"
    with page.expect_response(url) as report:
        page.get_by_label("管理栏目").select_option("retrieval")
    assert report.value.status == 200 and report.value.json()["state"] == "disabled"
    expect(page.locator(".model-state")).to_have_text("未启用")
    page.get_by_text("标题如何生成？", exact=True).click()
    expect(page.locator(".retrieval-summary details")).to_contain_text("首个一级标题")
    capture("model-disabled")
    page.route(url, lambda r: r.fulfill(status=404, json={"detail": "Unknown resource"}), times=1)
    btn(page, "刷新").click()
    expect(page.locator(".management")).to_contain_text("未提供检索与模型报告")
    page.route(
        url, lambda r: r.fulfill(json={"enabled": False, "titles": None, "usage": None}), times=1
    )
    btn(page, "刷新").press("Enter")
    expect(page.locator(".model-state")).to_have_text("未启用")
    expect(page.locator(".retrieval-summary")).not_to_contain_text("gemini-embedding-2")
    page.route(
        url,
        lambda route: route.fulfill(
            json={
                "enabled": True,
                "state": "ready",
                "embedding": {"enabled": True},
                "judge": {"enabled": True},
                "gateway": {
                    "endpoint": "inferera",
                    "proxy": False,
                    "recent": {
                        "embeddings": {"at": "2026-12-21T09:45:00Z", "status": "ok"},
                        "systemone": {"at": "2026-12-21T09:45:04Z", "status": "timeout"},
                    },
                },
            }
        ),
        times=1,
    )
    btn(page, "刷新").click()
    expect(page.locator(".model-state")).to_have_text("最近调用失败")
    expect(page.locator(".retrieval-summary")).to_contain_text("api.inferera.com · 直连")
    expect(page.locator(".retrieval-summary")).to_contain_text("超时 · 2026-12-21 09:45:04 UTC")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    btn(page, "刷新").click()
    expect(page.locator(".model-state")).to_have_text("未启用")


def live_index(browser, store, auth, width, output):
    # Use real title extraction, status endpoint and usage accounting. Only
    # the provider HTTP transport is simulated, with disposable settings.
    test_models.seed(store)
    config = test_models.settings(store.root)
    with (
        closing(
            models.Runtime(store.root, config, transport=httpx.MockTransport(test_models.simulate))
        ) as runtime,
        service(replace(store, models=runtime), live=True) as client,
        closing(browser.new_page(viewport={"width": width, "height": 900})) as page,
    ):
        base = str(client.base_url).rstrip("/")
        page.set_default_timeout(5000)
        page.route(
            "**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort()
        )
        page.goto(base + "/#retrieval")
        login(page, auth["auditor"])
        report = page.locator(".retrieval-summary")
        status = report.locator(".model-state")
        expect(status).to_have_text("索引不完整")
        expect(report).to_contain_text("aihubmix.com · 直连")
        expect(report).to_contain_text("本进程尚无记录")
        expect(report.locator(".metrics dd")).to_have_text(["1", "4", "2", "6"])
        for expected in ("6 条待处理", "gemini-embedding-2", "jev-latest", "UTC"):
            expect(report).to_contain_text(expected)
        expect(btn(page, "创建密钥")).to_have_count(0)
        assert vectors.refresh(store, runtime)["embedded"] == 6
        refresh = btn(page, "刷新")
        refresh.press("Enter")
        expect(status).to_have_text("已就绪")
        expect(report).to_contain_text("6 条已嵌入")
        expect(report).to_contain_text("标题嵌入 1 次")
        expect(report).to_contain_text("成功 · ")
        expect(report.locator("progress")).to_have_js_property("position", 1)
        page.get_by_text("标题如何生成？", exact=True).click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if output:
            page.screenshot(
                path=output / f"{browser.browser_type.name}-{width}-model-simulated.png", full_page=True
            )
        config.key_file.unlink()
        refresh.click()
        expect(status).to_have_text("已降级")
        logout(page)


def journey(browser, base, auth, width, output):
    with closing(
        browser.new_context(
            locale="zh-CN",
            viewport={"width": width, "height": 900 if width > 700 else 710},
            has_touch=width < 700,
            reduced_motion="reduce",
            service_workers="block",
        )
    ) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        errors, calls = [], []
        page.on("pageerror", lambda _: errors.append("pageerror"))
        page.on("request", lambda request: calls.append(urlsplit(request.url).path))
        page.route(
            "**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort()
        )
        page.add_init_script("""
            Object.defineProperty(navigator, 'clipboard', {value: {
              writeText: () => Promise.reject(new Error('Clipboard unavailable'))
            }});
        """)

        def capture(step):
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if output:
                page.screenshot(path=output / f"{browser.browser_type.name}-{width}-{step}.png")

        page.goto(base)
        expect(page.locator("#login")).to_be_visible()
        capture("login")
        assert page.locator(".brand img").evaluate("img => img.naturalWidth > 0")
        favicon = page.locator('link[rel="icon"]').get_attribute("href")
        assert page.request.get(base + favicon).body()[:4] == bytes.fromhex("00000100")
        login(page, auth["file-reader"])
        expect(btn(page, "文件")).to_be_focused()
        expect(page.locator("#role-name")).to_have_text("读者")
        capture("restricted")
        btn(page, "管理权限说明").press("Enter")
        expect(page.locator(".access-help")).to_contain_text("没有系统管理权限")
        denied(page, base)
        capture("access")
        check_tools(page, base, FILES)
        capture("mcp")
        skill_package(page, base)
        capture("package")
        page.goto(base + "/#retrieval")
        expect(page.locator(".access-help")).to_be_visible()
        assert not any("/admin/" in p for p in calls)
        assert page.request.get(base + "/api/v1/admin/retrieval").status == 403
        # Reproduce navigation to a shared fragment while a closing dialog is
        # cleaning up its history entry, before the queued hashchange event.
        page.evaluate("""() => {
            location.hash = '#agents';
            history.replaceState(history.state, '', location.pathname);
        }""")
        expect(page.locator(".agent-guide")).to_be_visible()
        btn(page, "了解密钥权限").click()
        with closing(context.new_page()) as sibling:
            sibling.goto(base)
            expect(sibling.locator("#role-name")).to_have_text("读者")
            btn(page, "切换身份").click()
            expect(page.locator("#login")).to_be_visible()
            expect(sibling.locator("#login")).to_be_visible()
            expect(sibling.locator("#work")).to_be_empty()
        assert page.request.get(base + "/api/v1/me").status == 401
        login(page, auth["admin"])
        expect(page.get_by_label("管理栏目")).to_have_value("keys")
        expect(btn(page, "创建密钥")).to_be_visible()
        check_tools(page, base, [])
        expect(btn(page, "下载 Skill 包")).to_have_count(0)
        assert page.request.get(base + PACKAGE).status == 403
        btn(page, "前往密钥管理").click()
        lifecycle(browser, page, base, capture)
        quick_grant(page)
        limited_grant(page)
        model_states(page, capture)
        logout(page)

        page.goto(base + "/#agents")
        login(page, auth["reader"])
        expect(page.locator(".agent-guide")).to_be_visible()
        check_tools(page, base, TOOLS)
        capture("agent")
        for label, expected in (
            ("复制安装命令", 'cp -R "$src" "$target"'),
            ("复制检查命令", 'scripts/mcp_client.py" check'),
        ):
            command = page.locator(".skill-command").filter(has_text=label)
            btn(command, label).click()
            text = command.get_by_label("待复制的内容").input_value()
            assert text == command.locator("code").text_content() and expected in text
            if label == "复制安装命令":
                assert "src=m5stack-knowledge-base" in text
                assert '[ -f "$src/SKILL.md" ] || src="skills/$src"' in text
                assert '[ ! -e "$target" ] && [ ! -L "$target" ]' in text
        logout(page)
        page.goto(base + "/#keys")
        login(page, auth["auditor"])
        expect(page.locator("#role-name")).to_have_text("审计员")
        expect(page.locator(".key-table")).to_be_visible()
        denied(page, base)
        expect(btn(page, "撤销密钥")).to_have_count(0)
        logout(page)
        calls.clear()
        page.goto(base + "/#admin")
        login(page, auth["issuer"])
        expect(page.locator(".management")).to_contain_text("没有查看已有密钥")
        btn(page, "创建密钥").click()
        panel = page.get_by_role("dialog", name="创建访问密钥")
        panel.locator('[name="name"]').fill("授权助手")
        panel.locator('[name="search_collections"]').fill("products-docs")
        btn(panel, "创建密钥").click()
        take_secret(page)
        assert [p for p in calls if "/admin/" in p] == ["/api/v1/admin/keys"]
        logout(page)
        login(page, auth["editor"])
        expect(page.locator("#sections button")).to_have_count(7)
        expect(btn(page, "管理权限说明")).to_be_visible()
        capture("editor")
        assert page.locator("#sections button").evaluate_all(
            "buttons => buttons.every(b => b.offsetWidth >= 44 && b.offsetHeight >= 44 && b.offsetHeight < 70)"
        )
        check_tools(page, base, TOOLS + ["applicable_rules", "write_document", "get_write_job"])
        logout(page)
        assert not errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", type=int, choices=WIDTHS, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    os.environ["KB_MODEL_COLLECTIONS"] = ""
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for engine in args.browser or ("chromium", "firefox", "webkit"):
            with closing(getattr(pw, engine).launch()) as browser:
                for width in args.width or (320, 1440):
                    with tempfile.TemporaryDirectory() as home:
                        store = Store(Path(home))
                        auth = seed(store)
                        with service(store, live=True) as client:
                            try:
                                journey(
                                    browser,
                                    str(client.base_url).rstrip("/"),
                                    auth,
                                    width,
                                    args.screenshots,
                                )
                                live_index(browser, store, auth, width, args.screenshots)
                            except Exception as error:  # noqa: BLE001
                                # Playwright traces can contain credential values and local identifiers.
                                frames = extract_tb(error.__traceback__)
                                line = next(
                                    f.lineno for f in reversed(frames) if f.filename == __file__
                                )
                                raise SystemExit(
                                    f"{engine} {width} access.py:{line} {type(error).__name__}"
                                ) from None
                        print(engine, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    main()
