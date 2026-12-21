"""Read-only shared OV3660 manual acceptance via the browser.

Set BASE_URL and KB_TOKEN_FILE. Only HTTPS and local loopback HTTP are accepted.
KB_CA_FILE optionally pins a verified self-signed public key in Chromium.
Use repeated --browser / --width flags for a matrix, or omit for Chromium at 1440.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

DOCS = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
PART = "OV3660"
FILENAME = "OV3660_datasheet.pdf"
MANUAL = f"shared/{PART}/{FILENAME}"
# The same Markdown link occurs on all three pages. Its text alone cannot identify a page.
LINK_DIGEST = "eda2d07a565f92da132c5ace02a04c915943ba064afee541d67bdbcca08858f2"


class Model(NamedTuple):
    name: str
    sku: str
    spec: int
    link: int
    sha256: str


MODELS = (
    Model(
        "TimerCamera-F",
        "U082-F",
        50,
        134,
        "e012adcab3c4902d9cac2fede845be9f6affdeacdc72e0e83cd3724beb1e53f0",
    ),
    Model(
        "TimerCamera-X",
        "U082-X",
        49,
        141,
        "213bb407008503505649284a84fdf25307aacb190ae5f5abda028c1cd50131d0",
    ),
    Model(
        "TimerCamera",
        "U082",
        42,
        121,
        "f4793e299c053e129879b4e24965eac6b4a00449c9faf68433c77eaa6cc00755",
    ),
)


def launch_args(engine):
    cert = os.environ.get("KB_CA_FILE")
    if not cert:
        return []
    if engine != "chromium":
        raise ValueError("KB_CA_FILE requires Chromium")
    public = subprocess.run(
        ["openssl", "x509", "-in", cert, "-pubkey", "-noout"], capture_output=True, check=True
    ).stdout
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "der"], input=public, capture_output=True, check=True
    ).stdout
    pin = base64.b64encode(hashlib.sha256(der).digest()).decode()
    return ["--ignore-certificate-errors-spki-list=" + pin]


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True)


def discard_session(page, origin):
    # Use the same pinned TLS transport as the page. Playwright's separate
    # APIRequestContext does not use Chromium's public-key trust list and
    # could hide the original test failure behind a certificate error.
    if not page.url.startswith(origin + "/") or not any(
        c["name"] == "kb_session" for c in page.context.cookies(origin)
    ):
        return
    status = page.evaluate("""async () => (await fetch('/api/v1/session', {
        method: 'DELETE', credentials: 'same-origin', redirect: 'error',
        headers: {'X-KB-Request': 'web'}
    })).status""")
    assert status in (200, 401)
    assert not any(c["name"] == "kb_session" for c in page.context.cookies(origin))


def verify_source(citation, model, line):
    assert citation["collection"] == "products-docs"
    assert citation["source_rev"] == DOCS and citation["sha256"] == model.sha256
    assert citation["line_start"] == citation["line_end"] == line
    if "path" in citation:
        assert citation["path"] == f"static/zh_CN/unit/{model.name}.md"
    if "sku" in citation:
        assert citation["sku"] == model.sku
    identity = tuple(citation[key] for key in ("doc_id", "asset_id", "revision"))
    assert all(identity)
    return identity


def verify_manual(asset, chosen):
    assert asset["collection"] == "datasheets" and asset["kind"] == "datasheet"
    assert asset["subject"] == PART and asset["filename"] == FILENAME
    assert asset["path"] == MANUAL and asset["source_rev"] == DOCS
    assert {m.name for m in MODELS} <= set(asset["related_products"])
    citations = {}
    for model in (chosen,) if chosen else MODELS:
        (binding,) = (row for row in asset["source_citations"] if row["product"] == model.name)
        assert binding["sku"] == model.sku
        citations[model] = binding["citation"]
        verify_source(binding["citation"], model, model.link)
    if chosen:
        assert len(asset["source_citations"]) == 1 and asset["source_citation"] == citations[chosen]
    else:
        assert "source_citation" not in asset
        assert len({c["asset_id"] for c in citations.values()}) == len(MODELS)
    return citations


def exercise(page, stage, shots):
    results = page.locator(".results:visible")
    details = page.get_by_role("dialog", name="原件详情")
    group = details.get_by_role("region", name="产品来源")
    browser = page.context.browser
    engine = browser.browser_type.name
    width = page.viewport_size["width"]
    reads = []
    page.on(
        "request", lambda r: reads.append(r.url) if urlsplit(r.url).path.endswith("/text") else None
    )

    def shot(label):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if shots:
            page.screenshot(
                path=shots / f"{engine}-{width}-{label}.png",
                mask=[
                    page.locator("#username"),
                    page.locator("dialog .info"),
                    page.locator(".tree[open] .tree-items"),
                ],
                mask_color="#e5e5e5",
                animations="disabled",
            )

    def read(control, model, citation, line):
        identity = verify_source(citation, model, line)
        n = len(reads)
        path = f"/api/v1/docs/{identity[0]}/revisions/{identity[2]}/text"
        with page.expect_response(lambda r: urlsplit(r.url).path == path) as event:
            control.press("Enter")
        response = event.value
        assert response.status == 200 and reads[n:] == [response.url]
        params = parse_qs(urlsplit(response.url).query)
        assert params["line"] == [str(line)] and params["asset_id"] == [identity[1]]
        content = response.json()
        returned = content["citation"]
        assert returned["collection"] == citation["collection"]
        assert returned["line_start"] <= line <= returned["line_end"]
        assert tuple(returned[k] for k in ("doc_id", "asset_id", "revision")) == identity
        assert returned["sha256"] == model.sha256 and returned["source_rev"] == DOCS
        assert returned["sku"] == model.sku
        if "path" in returned:
            assert returned["path"] == f"static/zh_CN/unit/{model.name}.md"
        text = content["text"].splitlines()[line - returned["line_start"]]
        marked = page.locator("dialog.reader[open] .marked")
        expect(marked).to_have_count(1)
        expect(marked).to_be_in_viewport()
        expect(marked.locator(".line-number")).to_have_text(str(line))
        expect(marked.locator("span").last).to_have_text(text)
        if line == model.spec:
            assert [cell.strip() for cell in text.strip("|").split("|")] == ["图像传感器", PART]
        else:
            assert hashlib.sha256(text.encode()).hexdigest() == LINK_DIGEST
            expect(page.locator("dialog.reader[open] .modal-body > .sub")).to_have_text(
                f"{model.name} · SKU {model.sku} · 修订 {identity[2]} · 第 {line} 行"
            )
        page.go_back()
        expect(control).to_be_focused()
        expect(marked).to_have_count(0)

    stage[0] = "login"
    key = page.locator("#access-key")
    expect(key).to_be_visible()
    key.fill(Path(os.environ["KB_TOKEN_FILE"]).read_text().strip())
    key.press("Enter")
    expect(page.locator("#work")).to_be_visible()
    expect(key).to_have_value("")
    assert "kb_session" not in page.evaluate("document.cookie")
    button(page.locator("#sections"), "文件").click()
    query = page.get_by_role("searchbox", name="查找文件")
    common = None
    verified = {}
    # Change both identifier and board on each pass. Finish on the neutral file.
    cases = [(m, "product") for m in MODELS] + [(m, "sku") for m in MODELS] + [(None, "filename")]
    for number, (chosen, kind) in enumerate(cases, 1):
        case = f"{kind}-{number}"
        stage[0] = case + "-search"
        if chosen:
            term = chosen.name if kind == "product" else chosen.sku
            question = f"找 {term} 图像传感器手册"
        else:
            question = FILENAME
        query.fill(question)
        n = len(reads)
        with page.expect_response("**/api/v1/search") as event:
            query.press("Enter")
        response = event.value
        assert response.status == 200 and response.request.post_data_json["q"] == question
        assert response.request.post_data_json["mode"] == "files"
        data = response.json()["files"]
        assert data["outcome"] == "found" and not data.get("degraded")
        (asset,) = data["results"]
        stage[0] = case + "-binding"
        selected = verify_manual(asset, chosen)
        common = common or asset["asset_id"]
        assert common == asset["asset_id"]
        expect(results).to_have_attribute("aria-busy", "false")
        row = results.locator("article.file-row")
        expect(row).to_have_attribute("data-asset-id", common)
        expect(row).to_contain_text(FILENAME)
        expect(row.locator(".target")).to_contain_text(PART)
        assert len(reads) == n
        if chosen:
            stage[0] = case + "-evidence"
            (fact,) = data["evidence"]
            assert fact["type"] == "fact" and fact["key"] == "camera"
            assert fact["product"] == chosen.name and fact["value"].strip() == PART
            source = verify_source(fact["citation"], chosen, chosen.spec)
            assert source == verify_source(selected[chosen], chosen, chosen.link)
            evidence = results.locator(".cross-evidence .evidence")
            expect(evidence).to_have_count(1)
            assert fact["title_source"]["document"] == chosen.name
            assert fact["title_source"]["field"] == "图像传感器"
            assert fact["title"] == f"{chosen.name} › 规格参数 › 图像传感器"
            expect(evidence.locator("h3")).to_have_text(fact["title"])
            expect(evidence.locator(".fact-value")).to_have_text(PART)
            expect(evidence.locator(".score-details summary")).to_contain_text("标题覆盖")
            expect(evidence.locator(".score-details summary")).to_contain_text("正文覆盖")
            expect(evidence.locator(".citation summary")).to_contain_text(f"第 {chosen.spec} 行")
            if number == 1:
                shot("evidence")
            stage[0] = case + "-spec-line"
            read(button(evidence, "读正文"), chosen, fact["citation"], chosen.spec)
        stage[0] = case + "-details"
        n = len(reads)
        trigger = button(row, FILENAME if kind == "sku" else "详情")
        with page.expect_response("**/api/v1/files/" + common) as event:
            trigger.press("Enter")
        response = event.value
        assert response.status == 200
        current = response.json()
        assert current["asset_id"] == common
        sources = verify_manual(current, None)
        assert all(sources[m] == ref for m, ref in selected.items())
        if verified:
            assert verified == sources
        else:
            verified = sources
        expect(details).to_contain_text(FILENAME)
        expect(group).to_be_visible()
        controls = group.get_by_role("button")
        expect(controls).to_have_count(1 if chosen else len(current["source_citations"]))
        assert len(reads) == n
        if number == 1 or chosen is None:
            shot("selected" if chosen else "neutral")
        for model in (chosen,) if chosen else MODELS:
            stage[0] = case + "-source-" + model.sku
            label = f"{model.name} · SKU {model.sku}"
            locate = "定位来源行" if chosen else "定位来源行 · " + label
            entry = group.locator(".product-source").filter(has=button(page, locate))
            expect(entry.locator("strong")).to_have_text(label)
            expect(entry.locator(".sub")).to_contain_text(f"第 {model.link} 行")
            read(button(entry, locate), model, sources[model], model.link)
            expect(details).to_be_visible()
        page.go_back()
        expect(details).to_have_count(0)
        expect(trigger).to_be_focused()
        expect(query).to_have_value(question)
    assert len(reads) == len(MODELS) * 5
    return {
        "engine": engine,
        "browser": browser.version,
        "width": width,
        "subject": PART,
        "source_rev": DOCS,
        "searches": len(cases),
        "manuals": 1,
        "positioning_requests": len(reads),
        "downloads": 0,
        "models": [
            {"product": m.name, "sku": m.sku, "spec_line": m.spec, "link_line": m.link} for m in MODELS
        ],
    }


def probe(browser, width, origin, stage, shots):
    context = browser.new_context(
        locale="zh-CN",
        viewport={"width": width, "height": 844 if width == 320 else 940},
        accept_downloads=False,
        service_workers="block",
        reduced_motion="reduce",
    )
    blocked = []

    def guard(route):
        req = route.request
        path = urlsplit(req.url).path
        allowed = (
            req.method == "GET"
            and (
                path in ("/", "/api/v1/me", "/api/v1/files")
                or path.startswith("/static/")
                or re.fullmatch(r"/api/v1/(files/[\w-]+|docs/[\w-]+/revisions/\d+/text)", path)
            )
            or req.method == "POST"
            and (
                path == "/api/v1/session"
                or (path == "/api/v1/search" and req.post_data_json.get("mode") == "files")
            )
            or req.method == "DELETE"
            and path == "/api/v1/session"
        )
        if req.url.startswith(origin + "/") and allowed:
            return route.continue_()
        blocked.append("request")
        return route.abort()

    context.route("**/*", guard)
    page = context.new_page()
    page.on("download", lambda _: blocked.append("download"))
    page.on("pageerror", lambda _: blocked.append("javascript"))
    page.set_default_timeout(15000)
    try:
        page.goto(origin + "/#login")
        report = exercise(page, stage, shots)
        stage[0] = "logout"
        page.locator("#account").click()
        button(page, "退出登录").click()
        expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
        stage[0] = "request-boundary"
        assert not blocked
        return report
    finally:
        try:
            discard_session(page, origin)
        finally:
            context.close()


def main(args, stage):
    if not __debug__:
        raise RuntimeError("Assertions required")
    url = urlsplit(os.environ["BASE_URL"])
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError("Use HTTPS")
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("Invalid origin")
    origin = url.scheme + "://" + url.netloc
    if args.screenshots:
        args.screenshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    reports = []
    with sync_playwright() as pw:
        for engine in args.browser or ["chromium"]:
            stage[0] = "browser"
            browser = getattr(pw, engine).launch(args=launch_args(engine))
            try:
                for width in args.width or [1440]:
                    stage[0] = "start"
                    try:
                        reports.append(probe(browser, width, origin, stage, args.screenshots))
                    except Exception:
                        stage[0] = f"{engine}-{width}-{stage[0]}"
                        raise
            finally:
                browser.close()
    print(json.dumps({"status": "passed", "runs": reports}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="append", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--width", action="append", type=int, choices=(320, 1440))
    parser.add_argument("--screenshots", type=Path)
    options = parser.parse_args()
    stage = ["setup"]
    try:
        main(options, stage)
    except Exception as exc:  # noqa: BLE001 - browser diagnostics can include private input and URLs
        sys.exit(f"FAILED {stage[0]} ({type(exc).__name__})")
