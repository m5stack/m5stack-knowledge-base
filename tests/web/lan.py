"""Exercise unauthenticated LAN browsing against an isolated real loopback service."""

import argparse
import os
import socket
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from traceback import extract_tb
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

from kb.app import create_app
from kb.db import Store
from tests import test_models
from tests.web.access import seed
from tests.web.browser import WIDTHS, btn, login
from tests.web.navigation import guest_view, onboarding, search

DOCUMENT = """# CoreS3
## 规格参数
| 规格 | 参数 |
| --- | --- |
| Flash | 16MB |
| PSRAM | 8MB |
"""


@contextmanager
def service(store, collections="products-docs"):
    # Bind before configuration so the approved Host header includes the actual
    # ephemeral port. No reverse proxy, externally routable listener or model key.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        host = f"127.0.0.1:{listener.getsockname()[1]}"
        origin = "http://" + host
        config = {
            "KB_MODEL_COLLECTIONS": "",
            "KB_LAN_NETWORKS": "127.0.0.1/32",
            "KB_LAN_COLLECTIONS": collections,
            "KB_LAN_HOSTS": host,
        }
        with patch.dict(os.environ, config):
            app = create_app(store)
            server = uvicorn.Server(
                uvicorn.Config(app, proxy_headers=False, access_log=False, log_config=None)
            )
            worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                assert httpx.get(origin + "/healthz", trust_env=False).status_code == 200
                yield origin
            finally:
                server.should_exit = True
                worker.join(timeout=5)
                assert not worker.is_alive()


def logout(page):
    page.locator("#account").click()
    btn(page, "退出登录").click()
    guest_view(page)


def rejected(page, base):
    # An explicit bad cookie must not turn into a successful guest login.
    page.context.add_cookies([{"name": "kb_session", "value": "expired", "url": base}])
    with page.expect_response(base + "/api/v1/me") as reply:
        page.reload()
    assert reply.value.status == 401
    expect(page.locator("#login")).to_be_visible()
    expect(page.locator("#return-guest")).to_be_hidden()
    expect(page.locator("#work")).to_be_empty()
    page.context.clear_cookies()
    page.reload()
    guest_view(page)
    btn(page, "登录").click()
    key = page.locator("#access-key")
    expect(key).to_be_visible()
    for fake_success in (False, True):
        if fake_success:
            # Simulate the browser discarding a login cookie. The next /me
            # still returns a LAN identity and must not count as login.
            page.route("**/api/v1/session", lambda route: route.fulfill(json={}), times=1)
        key.fill("invalid")
        with page.expect_response(base + "/api/v1/session") as reply:
            key.press("Enter")
        assert reply.value.status == (200 if fake_success else 401)
        error = page.locator("#login-status.error")
        expect(error).to_be_visible()
        if fake_success:
            expect(error).to_contain_text("登录会话未生效")
        expect(key).to_have_value("")
        expect(page.locator("#guest-login")).to_be_hidden()
    btn(page, "返回内网只读浏览").click()
    guest_view(page)


def journey(browser, base, auth, asset, width, output):
    with closing(
        browser.new_context(
            locale="zh-CN",
            viewport={"width": width, "height": 780 if width <= 390 else 940},
            has_touch=width <= 390,
            reduced_motion="reduce",
            service_workers="block",
        )
    ) as context:
        calls, errors = [], []

        def observe(route):
            request = route.request
            path = urlsplit(request.url).path
            if not request.url.startswith(base + "/") or "authorization" in request.headers:
                errors.append("unexpected request")
                return route.abort()
            if path.startswith("/api/") or path == "/mcp":
                calls.append((request.method, path))
            route.continue_()

        context.route("**/*", observe)
        context.on("page", lambda tab: tab.on("pageerror", lambda _: errors.append("script")))
        page = context.new_page()
        page.set_default_timeout(8000)

        def capture(label):
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if output:
                page.screenshot(path=output / f"{browser.browser_type.name}-{width}-{label}.png")

        with page.expect_response(base + "/api/v1/me") as reply:
            page.goto(base)
        profile = reply.value.json()
        assert (
            profile["guest"] is True and profile["id"] == "lan-reader" and profile["name"] == "公司内网"
        )
        guest_view(page)
        expect(btn(page, "搜索")).to_have_attribute("aria-current", "page")
        expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
        expect(btn(page, "登录")).to_be_in_viewport()
        expect(page.locator("#role-name")).to_be_in_viewport()
        assert page.locator(".mast-inner").evaluate("head => head.offsetHeight < 110")
        capture("guest")
        btn(page, "内网只读权限").click()
        expect(page.get_by_role("dialog")).to_contain_text("免登录浏览")
        expect(btn(page, "退出登录")).to_have_count(0)
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)

        with closing(context.new_page()) as shared:
            # Capture only this test tab's copy action, without touching the OS clipboard.
            shared.add_init_script("""Object.defineProperty(navigator, "clipboard", {
                value: { writeText: async text => { window.copiedLink = text; } }
            });""")
            shared.goto(base + "/#file/" + asset)
            detail = shared.get_by_role("dialog", name="原件详情")
            expect(detail).to_contain_text("sample.md")
            btn(detail, "复制站内链接").click()
            expect(detail.locator(".success")).to_contain_text("链接不附带授权")
            link = shared.evaluate("window.copiedLink")
            assert link == base + "/#file/" + asset
            with closing(context.new_page()) as recipient:
                recipient.goto(link)
                guest_view(recipient)
                expect(recipient.get_by_role("dialog", name="原件详情")).to_contain_text("sample.md")
            with shared.expect_download() as event:
                btn(detail, "下载").click()
            try:
                assert event.value.path().read_bytes() == DOCUMENT.encode()
            finally:
                event.value.delete()
            assert "#file" not in shared.url
        # A throttled read must not turn into a login prompt or an automatic replay.
        attempts = []

        def limit(route):
            attempts.append(route.request.method)
            route.fulfill(
                status=429, headers={"Retry-After": "13"}, json={"detail": "unverified marker"}
            )

        url = base + "/api/v1/search"
        page.route(url, limit)
        box = page.locator(".query:visible").get_by_role("searchbox")
        box.fill("CoreS3")
        box.press("Enter")
        expect(page.get_by_text("请求过于频繁，请等待 13 秒后再试。", exact=True)).to_be_visible()
        expect(page.get_by_text("unverified marker")).to_have_count(0)
        assert attempts == ["POST"]
        guest_view(page)
        capture("rate-hint")
        page.unroute(url, limit)
        result = search(page, base, profile)
        assert result["read"] == "verified"
        with closing(context.new_page()) as agents:
            agents.goto(base + "/#agents")
            expect(agents.locator(".agent-guide")).to_be_visible()
            assert onboarding(agents, base, profile)["tools"] == 6
            expect(agents.locator(".agent-guide")).not_to_contain_text("KB_TOKEN_FILE")
            expect(agents.locator(".agent-guide")).to_contain_text("--lan-readonly check")
            expect(agents.locator(".agent-guide")).to_contain_text("内网免登录客户端需要 HTTPS")
            expect(agents.locator(".skill-command").last).not_to_contain_text(base)
            btn(agents, "登录管理密钥").click()
            expect(agents.locator("#auth-title")).to_have_text("登录管理界面")
            btn(agents, "返回内网只读浏览").click()
            expect(agents.locator(".agent-guide")).to_be_visible()
        assert not any(path.endswith("/session") or "/admin/" in path for _, path in calls)
        assert not context.cookies()

        btn(page, "登录管理界面").click()
        expect(page.locator("#auth-title")).to_have_text("登录管理界面")
        capture("login")
        btn(page, "返回内网只读浏览").click()
        guest_view(page)
        rejected(page, base)
        btn(page, "登录").click()
        login(page, auth["reader"])
        expect(page.locator("#role-name")).to_have_text("读者")
        expect(page.locator("#guest-login")).to_be_hidden()
        btn(page, "管理权限说明").click()
        btn(page, "切换身份").click()
        expect(page.locator("#auth-title")).to_have_text("登录管理界面")
        login(page, auth["admin"])
        expect(page.locator(".key-table")).to_be_visible()
        with closing(context.new_page()) as other:
            other.goto(base + "/#retrieval")
            expect(other.locator(".retrieval-summary")).to_be_visible()
            logout(page)
            guest_view(other)
            expect(other.locator(".retrieval-summary")).to_have_count(0)

        for target, section in (("keys", "keys"), ("retrieval", "retrieval"), ("admin", "status")):
            page.goto(base + "/#" + target)
            expect(page.locator("#auth-title")).to_have_text("登录管理界面")
            expect(page.locator("#work")).to_be_empty()
            login(page, auth["admin"])
            expect(page.get_by_label("管理栏目")).to_have_value(section)
            expect(page.locator(".admin-records")).to_have_attribute("aria-busy", "false")
            expect(btn(page, "创建密钥")).to_be_visible()
            btn(page, "MCP 与 Skill 接入").click()
            btn(page, "前往密钥管理").click()
            expect(page.locator(".key-table")).to_be_visible()
            logout(page)
            # History entries from this same tab must not restore a signed-in view.
            start = len(calls)
            for action in (page.go_back, page.go_forward):
                action()
                guest_view(page)
                expect(page.locator("#access-key")).to_have_value("")
            assert not any("/admin/" in path for _, path in calls[start:])

        page.goto(base + "/#login")
        login(page, auth["editor"])
        expect(page.locator("#role-name")).to_have_text("协作者")
        expect(btn(page, "协作")).to_be_visible()
        logout(page)
        assert not any(method != "GET" for method, path in calls if "/admin/" in path)
        assert not errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], action="append")
    parser.add_argument("--width", type=int, choices=WIDTHS, action="append")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for engine in args.browser or ("chromium", "firefox", "webkit"):
            with closing(getattr(pw, engine).launch()) as browser:
                for width in args.width or (320, 1440):
                    with tempfile.TemporaryDirectory() as root:
                        store = Store(Path(root))
                        auth = seed(store)
                        asset = test_models.seed(store, text=DOCUMENT, product="CoreS3")["asset_id"]
                        with service(store) as origin:
                            try:
                                journey(browser, origin, auth, asset, width, args.screenshots)
                                with store.connect() as db:
                                    assert (
                                        db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
                                    )
                            except Exception as error:  # noqa: BLE001 - redact browser diagnostics
                                lines = extract_tb(error.__traceback__)
                                line = next(f.lineno for f in reversed(lines) if f.filename == __file__)
                                raise SystemExit(
                                    f"{engine} {width} lan.py:{line} {type(error).__name__}"
                                ) from None
                        print(engine, browser.version, width, "passed", flush=True)


if __name__ == "__main__":
    main()
