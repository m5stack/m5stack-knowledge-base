"""Read-only deployment check for the CoreS3 reader and optional administrator.

Use BASE_URL, KB_TOKEN_FILE (or --lan-readonly) and optionally KB_CA_FILE and KB_ADMIN_TOKEN_FILE.
Only --models sends a fixed public question through semantic retrieval.
"""

import argparse
import hashlib
import json
import math
import os
import re
import ssl
import stat
import sys
from contextlib import closing, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from kb.integration import skill_archive

DOCS = "products-docs"
QUESTION = "CoreS3 的 Flash 有多大"
REPO = "https://github.com/m5stack/m5stack-knowledge-base"
SESSION = "/api/v1/session"
SKILL = "/api/v1/integrations/skill.zip"
ADMIN = "/api/v1/admin/"
STATES = {"ready": "已就绪", "disabled": "未启用", "warming": "索引不完整", "degraded": "已降级"}


def credential(name):
    path = Path(os.environ[name])
    assert path.is_absolute()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        info = os.fstat(file.fileno())
        assert stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 512
        if os.name == "posix":
            assert info.st_uid == os.getuid() and not info.st_mode & 0o077
        secret = file.read(513).decode("ascii").strip()
    assert re.fullmatch(r"kb_[a-zA-Z0-9_-]{20,509}", secret)
    return secret


def target():
    url = os.environ["BASE_URL"]
    assert url.isascii() and url.isprintable() and not any(c in url for c in " @?#%\\")
    parsed = urlsplit(url)
    host = parsed.hostname
    assert host and parsed.path in ("", "/") and parsed.port != 0
    ca = os.getenv("KB_CA_FILE") or None
    if parsed.scheme != "https":
        assert parsed.scheme == "http" and host in {"127.0.0.1", "::1", "localhost"} and not ca
    assert not ca or Path(ca).is_absolute()
    port = parsed.port
    authority = f"[{host}]" if ":" in host else host
    if port and port != (443 if parsed.scheme == "https" else 80):
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}", ssl.create_default_context(cafile=ca)


class Network:
    """Relay the browser's own requests, including its cookies, with strict TLS and no redirects."""

    def __init__(self, origin, client, models):
        self.origin, self.client, self.models = origin, client, models
        self.admin = False
        self.lan = False
        self.error = None

    def allowed(self, request):
        if not request.url.startswith(self.origin + "/"):
            return False
        path = urlsplit(request.url).path
        method = request.method
        if path == SESSION:
            return method in ("POST", "DELETE")
        if method == "GET":
            if path.startswith(ADMIN):
                return self.admin and path[len(ADMIN) :] in {"collections", "keys", "retrieval"}
            return (
                path in {"/", "/api/v1/me", "/api/v1/files", SKILL}
                or re.fullmatch(r"/static/[\w.-]+\.(js|css|svg|ico)", path)
                or re.fullmatch(r"/api/v1/docs/[\w-]+/revisions/\d+/text", path)
            )
        if method != "POST":
            return False
        data = request.post_data_json
        if path == "/mcp":
            return data["method"] in {"initialize", "notifications/initialized", "tools/list"}
        if data.get("q") != QUESTION or data.get("collections") != [DOCS]:
            return False
        return path == "/api/v1/search" and (
            (data.get("mode") == "facts" and data.get("retrieval") == "local")
            or (self.models and "mode" not in data and data.get("retrieval") == "semantic")
        )

    def forward(self, route):
        try:
            request = route.request
            if not self.allowed(request):
                raise PermissionError
            headers = request.all_headers()
            assert "authorization" not in headers
            headers["accept-encoding"] = "identity"
            # Build directly so the relay never injects its own cookies into the browser's session.
            reply = self.client.send(
                httpx.Request(
                    request.method, request.url, headers=headers, content=request.post_data_buffer
                )
            )
            assert not reply.is_redirect
            if urlsplit(request.url).path.startswith(("/api/", "/mcp")):
                assert "no-store" in reply.headers["cache-control"].lower()
            if urlsplit(request.url).path == SKILL and reply.status_code == 200:
                assert 0 < len(reply.content) == int(reply.headers["content-length"]) <= 1 << 20
            headers = dict(reply.headers)
            for key in ("content-encoding", "transfer-encoding", "connection"):
                headers.pop(key, None)
            headers["content-length"] = str(len(reply.content))
            route.fulfill(status=reply.status_code, headers=headers, body=reply.content)
        except Exception as error:  # noqa: BLE001 - redact private request diagnostics
            self.error = type(error).__name__
            route.abort()


def button(scope, name):
    return scope.get_by_role("button", name=name, exact=True)


def check_storage(page, tokens):
    assert page.evaluate("""async () => !localStorage.length && !sessionStorage.length &&
        !(await caches.keys()).length && !(await indexedDB.databases()).length &&
        !document.cookie.includes('kb_session')""")
    # Compare in Python. Never inject a different identity's key into this page.
    visible = page.evaluate("""() => JSON.stringify([location.href, history.state,
        document.documentElement.outerHTML, ...Array.from(document.querySelectorAll(
          'input,textarea'), el => el.value)])""")
    assert all(secret not in visible for secret in tokens)
    expect(page.locator("#access-key")).to_have_value("")


def login(page, network, token, admin=False):
    network.admin = admin
    key = page.locator("#access-key")
    expect(key).to_have_attribute("type", "password")
    expect(key).to_have_attribute("autocomplete", "off")
    key.fill(token)
    with page.expect_response(network.origin + SESSION) as session:
        key.press("Enter")
    assert session.value.status == 200
    profile = session.value.json()
    scopes = set(profile["scopes"])
    if admin:
        assert {"admin.read", "admin.write"} <= scopes
    else:
        assert "search" in scopes and scopes <= {"search", "files.read", "text.read"}
        assert DOCS in profile["search_collections"]
        expect(button(page, "管理权限说明")).to_be_visible()
        expect(page.locator(".management, .key-table")).to_have_count(0)
        expect(button(page, "创建密钥")).to_have_count(0)
    expect(page.locator("#role-name")).to_be_visible()
    expect(page.locator("#role-name")).to_have_text("管理员" if admin else "读者")
    expect(page.locator("#username")).to_have_text(profile["name"])
    (cookie,) = [c for c in page.context.cookies() if c["name"] == "kb_session"]
    assert cookie["httpOnly"] and cookie["sameSite"] == "Strict"
    assert cookie["secure"] == network.origin.startswith("https:")
    return profile


def guest_view(page):
    expect(page.locator("#role-name")).to_have_text("内网只读")
    expect(page.locator("#guest-login")).to_be_visible()
    expect(page.locator("#login")).to_be_hidden()
    expect(page.locator(".management, .key-table")).to_have_count(0)
    expect(button(page, "创建密钥")).to_have_count(0)
    expect(button(page, "协作")).to_have_count(0)
    assert not any(c["name"] == "kb_session" for c in page.context.cookies())


def sign_out(page, network, tokens, *, switch=False, sibling=None):
    if not switch:
        page.locator("#account").click()
    with page.expect_response(network.origin + SESSION) as session:
        button(page, "切换身份" if switch else "退出登录").click()
    assert session.value.status == 200 and session.value.request.method == "DELETE"
    network.admin = False
    for view in [page, sibling] if sibling else [page]:
        if network.lan and not switch:
            guest_view(view)
        else:
            expect(view.locator("#login")).to_be_visible()
            for selector in ("#work", "#username", "#role-name", "#sections"):
                expect(view.locator(selector)).to_be_empty()
        check_storage(view, tokens)
    assert not any(c["name"] == "kb_session" for c in page.context.cookies())


def guide(page, origin):
    button(page, "MCP 与 Skill 接入").click()
    expect(page.locator(".endpoint code")).to_have_text(origin + "/mcp")
    for label, target in [
        ("完整接入指南", "/blob/main/docs/AGENT-SETUP.md"),
        ("获取 Skill", "/tree/main/skills/m5stack-knowledge-base"),
    ]:
        link = page.get_by_role("link", name=label)
        expect(link).to_be_visible()
        expect(link).to_have_attribute("href", REPO + target)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def onboarding(page, origin, profile):
    guide(page, origin)
    button(page, "检查当前工具").click()
    expect(page.locator(".probe .success")).to_contain_text("连接成功")
    tools = {"search", "facts"}
    if "docs-center" in profile["search_collections"]:
        tools.add("docs_center")
    if "rules" in profile["search_collections"]:
        tools.add("applicable_rules")
    if "files.read" in profile["scopes"] and profile["files_collections"]:
        tools.update(("find_files", "list_files", "get_original_file"))
    if "text.read" in profile["scopes"] and profile["text_collections"]:
        tools.add("read")
    assert set(page.locator(".tool-list code").all_text_contents()) == tools
    with page.expect_download() as file, page.expect_response(origin + SKILL) as reply:
        button(page, "下载 Skill 包").click()
    artifact = file.value
    try:
        assert artifact.suggested_filename == "m5stack-knowledge-base.zip"
        data = artifact.path().read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        assert data == skill_archive() and digest == reply.value.headers["x-content-sha256"]
        expect(page.locator(".skill-package .success")).to_contain_text("SHA-256 校验通过")
        expect(page.locator(".skill-package .success code")).to_have_text(digest)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if profile.get("guest") and origin.startswith("https://"):
            command = page.locator(".skill-command").filter(has_text="复制检查命令").locator("code")
            expect(command).to_have_text(
                f"BASE_URL='{origin}' "
                'python3 -I "$HOME/.agents/skills/m5stack-knowledge-base/scripts/mcp_client.py" '
                "--lan-readonly check"
            )
    finally:
        artifact.delete()
    return {"tools": len(tools), "skill_sha256": digest}


def percent(value):
    assert type(value) in (int, float) and 0 <= value <= 1
    return f"{math.floor(value * 1000 + 0.5) / 10:g}%"


def search(page, origin, profile, semantic=False):
    button(page.locator("#sections"), "搜索" if semantic else "规格").click()
    form = page.locator(".query:visible")
    expect(form.get_by_role("radio", name="仅本地" if semantic else "自动")).to_be_checked()
    expect(form.get_by_role("radio", name="语义")).to_be_enabled()
    if not semantic:
        button(form, "检索说明").click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_contain_text("向量索引只嵌入标题")
        expect(dialog).to_contain_text("元数据标题、首个一级标题")
        page.keyboard.press("Escape")
    form.get_by_role("radio", name="语义" if semantic else "仅本地").check()
    form.get_by_label("查询集合").select_option(DOCS)
    box = form.get_by_role("searchbox")
    box.fill(QUESTION)
    with page.expect_response(origin + "/api/v1/search", timeout=45000) as reply:
        box.press("Enter")
    assert reply.value.status == 200
    assert reply.value.request.post_data_json.get("mode") == (None if semantic else "facts")
    data = reply.value.json()
    meta = data["retrieval"]
    assert meta["requested"] == ("semantic" if semantic else "local")
    assert meta["route"] == ("hybrid" if semantic else "local")
    assert meta["embedding"] is semantic and meta["judge"] is semantic
    assert data["outcome"] == "found"
    item = data["results"][0]
    assert item["product"] == "CoreS3" and item["citation"]["collection"] == DOCS
    assert item["key"] == "flash" and "16MB" in item["value"].upper().replace(" ", "")
    scores = item["scores"]
    assert scores["title"] > scores["content"]
    results = page.locator(".results:visible")
    expect(results.locator(".route-report")).to_contain_text("已使用 JEV" if semantic else "本地检索")
    row = results.locator("article.evidence").first
    expect(row.locator("h3")).to_have_text(item["title"])
    expect(row.locator(".fact-value")).to_have_text(item["value"])
    summary = row.locator(".score-details summary")
    for label, key in [("标题覆盖", "title"), ("正文覆盖", "content")]:
        expect(summary).to_contain_text(label + " " + percent(scores[key]))
    summary.click()
    panel = row.locator(".score-panel")
    expect(panel).to_contain_text(item["title_source"]["document"])
    expect(panel).to_contain_text("标题来源")
    metrics = {"title": scores["title"], "content": scores["content"]}
    if semantic:
        assert -1 <= scores["title_cosine"] <= 1 and 0 < scores["rrf"] < 1
        expect(panel).to_contain_text(item["matched_title"])
        for label, key in [("标题余弦相似度", "title_cosine"), ("融合排序 RRF", "rrf")]:
            value = panel.get_by_text(label, exact=True).locator("+ dd")
            assert float(value.inner_text()) == scores[key]
        jev = panel.get_by_text("JEV 相关度", exact=True).locator("+ dd")
        expect(jev).to_have_text(percent(scores["jev"]))
        metrics.update({key: scores[key] for key in ("title_cosine", "rrf", "jev")})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    can_read = "text.read" in profile["scopes"] and DOCS in profile["text_collections"]
    if can_read and not semantic:
        button(row, "读正文").click()
        expect(page.locator(".marked").first).to_contain_text("Flash")
        page.keyboard.press("Escape")
    elif not can_read:
        expect(button(row, "读正文")).to_have_count(0)
    if not semantic:
        metrics["read"] = "verified" if can_read else "not_granted"
    return metrics


def management(page, origin, models):
    expect(button(page, "管理")).to_have_attribute("aria-current", "page")
    sections = page.get_by_label("管理栏目")
    expect(sections).to_have_value("keys")
    expect(page.locator(".key-table")).to_be_visible()
    button(page, "创建密钥").click()
    dialog = page.get_by_role("dialog", name="创建访问密钥")
    expect(dialog.get_by_label("身份名称")).to_be_focused()
    preset = dialog.get_by_label("权限模板")
    expect(preset).to_have_value("reader")
    docs = dialog.locator(f'input[name="collections"][value="{DOCS}"]')
    expect(docs).not_to_be_checked()
    docs.check()
    preset.select_option("readonly")
    expect(docs).to_be_checked()
    preset.select_option("custom")
    expect(dialog.get_by_label("授权集合")).to_have_value(DOCS)
    for label in ("取原件", "检索", "读正文"):
        expect(dialog.get_by_label(label, exact=True)).to_be_checked()
    expect(dialog.get_by_label("写入", exact=True)).to_be_disabled()
    expect(dialog.locator('[name="admin.write"]')).not_to_be_checked()
    expect(button(dialog, "创建密钥")).to_be_enabled()
    # Never submit. The network policy also blocks every admin mutation.
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    with page.expect_response(origin + ADMIN + "retrieval") as reply:
        sections.select_option("retrieval")
    report = reply.value.json()
    state = report["state"]
    expect(page.locator(".model-state")).to_have_text(STATES[state])
    if models:
        assert state == "ready" and report["embedding"]["enabled"] and report["judge"]["enabled"]
        for model in ("gemini-embedding-2", "jev-latest"):
            expect(page.locator(".retrieval-summary")).to_contain_text(model)
    page.get_by_text("标题如何生成？", exact=True).click()
    expect(page.locator(".retrieval-summary details")).to_contain_text("首个一级标题")
    guide(page, origin)
    button(page, "前往密钥管理").click()
    expect(page.locator(".key-table")).to_be_visible()
    return state


def run(models, report, lan_readonly=False):
    origin, tls = target()
    reader = None if lan_readonly else credential("KB_TOKEN_FILE")
    admin = credential("KB_ADMIN_TOKEN_FILE") if os.getenv("KB_ADMIN_TOKEN_FILE") else None
    tokens = [key for key in (reader, admin) if key]
    assert len(set(tokens)) == len(tokens)
    with (
        httpx.Client(verify=tls, trust_env=False, follow_redirects=False, timeout=45) as client,
        sync_playwright() as pw,
        closing(pw.chromium.launch()) as browser,
        closing(
            browser.new_context(
                locale="zh-CN", viewport={"width": 320, "height": 800}, service_workers="block"
            )
        ) as context,
    ):
        report["browser"] = browser.version
        network = Network(origin, client, models)
        context.route("**/*", network.forward)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda _: errors.append(True))
        page.set_default_timeout(15000)
        page.set_default_navigation_timeout(45000)
        try:
            report["stage"] = "reader-login"
            with page.expect_response(origin + "/api/v1/me") as initial:
                page.goto(origin)
            if initial.value.status == 200:
                profile = initial.value.json()
                assert profile["guest"] is True and profile["id"] == "lan-reader"
                assert set(profile["scopes"]) == {"files.read", "search", "text.read"}
                network.lan = True
                guest_view(page)
                if reader:
                    page.locator("#guest-login").click()
            else:
                assert initial.value.status == 401 and reader
            if reader:
                profile = login(page, network, reader)
            report["lan"] = network.lan
            check_storage(page, tokens)
            report["stage"] = "local-scores"
            report["local"] = search(page, origin, profile)
            if models:
                report["stage"] = "semantic-scores"
                report["semantic"] = search(page, origin, profile, True)
            report["stage"] = "agent-guide"
            report.update(onboarding(page, origin, profile))
            if lan_readonly:
                assert report["tools"] == 6 + ("docs-center" in profile["search_collections"])
                expect(page.locator(".agent-guide")).to_contain_text("--lan-readonly check")
                expect(page.locator(".agent-guide")).not_to_contain_text("KB_TOKEN_FILE")
                button(page, "登录管理密钥").click()
            else:
                button(page, "了解密钥权限").click()
                expect(page.locator(".access-help")).to_contain_text("没有系统管理权限")
                expect(button(page, "创建密钥")).to_have_count(0)
                report["stage"] = "identity-switch"
                sign_out(page, network, tokens, switch=True)
            expect(page.locator("#auth-title")).to_have_text("登录管理界面")
            page.set_viewport_size({"width": 1440, "height": 940})
            if admin:
                report["stage"] = "admin-login"
                login(page, network, admin, True)
                report["stage"] = "admin-navigation"
                report["admin"] = management(page, origin, models)
                check_storage(page, tokens)
                report["key_form"] = "opened_not_submitted"
                report["stage"] = "admin-logout"
                with closing(context.new_page()) as sibling:
                    sibling.goto(origin + "/#keys")
                    expect(sibling.locator(".key-table")).to_be_visible()
                    sign_out(page, network, tokens, sibling=sibling)
            elif network.lan:
                button(page, "返回内网只读浏览").click()
            report["stage"] = "reader-return"
            if network.lan:
                guest_view(page)
                if reader:
                    page.locator("#guest-login").click()
            if reader:
                login(page, network, reader)
                page.go_back()
                expect(page.locator("#role-name")).to_have_text("读者")
                expect(page.locator(".management, .key-table, .score-details")).to_have_count(0)
                check_storage(page, tokens)
                report["stage"] = "reader-logout"
                sign_out(page, network, tokens)
            else:
                check_storage(page, tokens)
            assert not errors and not network.error
            role = "reader" if reader else "guest"
            report["sessions"] = f"{role}_admin_{role}" if admin else f"{role}_only"
            report["storage_check"] = "passed"
        finally:
            # A failed browser response (e.g. a missing no-store header) can hide the
            # Set-Cookie from Chromium. Discard that session via the same verified origin.
            if "kb_session" in client.cookies:
                with suppress(httpx.HTTPError):
                    client.delete(origin + SESSION, headers={"X-KB-Request": "web"})
            if network.error:
                report["stage"] = "transport-" + network.error


def main():
    if not __debug__:
        sys.exit("Run without Python optimization")
    parser = argparse.ArgumentParser(prog="navigation", description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", action="store_true", help="Require title vectors and JEV")
    parser.add_argument(
        "--lan-readonly", action="store_true", help="Use LAN access instead of a reader key"
    )
    if set(sys.argv[1:]) - {"--models", "--lan-readonly", "-h", "--help"}:
        parser.error("Only --models and --lan-readonly are supported")
    args = parser.parse_args()
    for key in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "SSLKEYLOGFILE"):
        os.environ.pop(key, None)
    report = {"stage": "setup", "admin": "not_run", "semantic": "not_run"}
    try:
        run(args.models, report, args.lan_readonly)
    except Exception as error:  # noqa: BLE001 - redact browser diagnostics
        # Diagnostics from the browser can include private origin, paths or login input.
        sys.exit(f"FAILED {report['stage']} ({type(error).__name__})")
    report["stage"] = "passed"
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
