"""Read-only KiCad footprint and extension board template browser acceptance.

Requires BASE_URL and KB_TOKEN_FILE. Use HTTPS except on loopback. KB_CA_FILE
pins an independently verified certificate's public key in Chromium only.
No raw text, paths or runtime identifiers are included in reports.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .manuals import DOCS, button, launch_args
    from .stl import guard, origin_for
    from .structure_files import HARDWARE, LICENSE_SHA, back, original
else:
    from manuals import DOCS, button, launch_args
    from stl import guard, origin_for
    from structure_files import HARDWARE, LICENSE_SHA, back, original


class File(NamedTuple):
    role: str
    path: str
    size: int
    sha: str


class Case(NamedTuple):
    question: str
    sku: str
    product: str
    subject: str
    target: File
    page_sha: str
    line: int
    line_sha: str
    license: File
    attribution: File | None = None


# Fixed independently of the live catalog. Pin the exact lines as digests so
# neither source links nor the generated attribution text need to be logged.
FOOTPRINT = Case(
    "找 S012 的 KiCad 封装库",
    "S012",
    "Stamp C6LoRa",
    "SMD 贴片",
    File(
        "footprint",
        "KiCad/Footprints/M5Stack.pretty/Stamp_C6LoRa_SMD.kicad_mod",
        14999,
        "c215f99dbadda8a29f56f3d1cb30daabe19a50c5702d1bbd71650b40a307c0bc",
    ),
    "e6bd5badb14e24b08be0f74747b04046485825721f96048af4e09aa8f176803e",
    131,
    "77ff35a42fad4beb85ec5f6c73d37257f0e7fa877396b190836ef23f6b0cebd8",
    File(
        "license",
        "M5_Hardware/KiCad/LICENSE",
        983,
        "891a1de695e924bf0725d11e210d5848a7ac1d0cb12829c07f041f8740db13cd",
    ),
    File(
        "generated_attribution",
        "M5_Hardware/KiCad/ATTRIBUTION.txt",
        701,
        "1a1b9f7769df83ce69a5ec514b08e6284aee7b210f7d192d517cd5ae827e82c4",
    ),
)
TEMPLATE = Case(
    "找 K128 CoreS3 的 PCB 模板",
    "K128",
    "CoreS3",
    "Module Type A M5 Bus 扩展模块总线",
    File(
        "template",
        "Common/Module_Type_A/Footprints/Module_Type_A_CoreS3_M5_Bus.PcbDoc",
        12737536,
        "0b3110425a9648cd03068f00a43cb8d94a7e658a3c7be772359892b039f72e03",
    ),
    "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046",
    298,
    "396c66f8bb0b0931431c6da590ddc3893c51750c92e4a2e4ab3173f066a05373",
    File("license", "M5_Hardware/LICENSE", 1063, LICENSE_SHA),
)
NEGATIVES = (
    "CoreS3 主板 PCB 工程",
    "CoreS3 SE 的 PCB 模板",
    "Stamp C6 的 KiCad 封装库",
    "S012 KiCad DIP 封装",
)


def verify(asset, expected):
    assert asset["path"] == expected.path and asset["filename"] == Path(expected.path).name
    assert asset["role"] == expected.role and asset["availability"] == "available"
    assert asset["revision"] == asset["current_revision"]
    assert asset["sha256"] == expected.sha and asset["size_bytes"] == expected.size
    assert asset["source_rev"] == (
        expected.sha if expected.role == "generated_attribution" else HARDWARE
    )


def search(page, question):
    query = page.get_by_role("searchbox", name="查找文件")
    query.fill(question)
    with page.expect_response("**/api/v1/files/search") as event:
        query.press("Enter")
    response = event.value
    assert response.status == 200 and response.request.post_data_json["q"] == question
    data = response.json()
    assert not data.get("degraded")
    expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
    return data


def read_source(page, detail, case, ref, allowed):
    assert ref["collection"] == "products-docs" and ref["source_rev"] == DOCS
    assert ref["line_start"] == ref["line_end"] == case.line and ref["sha256"] == case.page_sha
    trigger = button(detail, "定位来源行")
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    assert not allowed
    allowed.append(path)
    with page.expect_response(lambda r: urlsplit(r.url).path == path) as event:
        trigger.press("Enter")
    response = event.value
    assert response.status == 200 and not allowed
    params = parse_qs(urlsplit(response.url).query)
    assert params["line"] == [str(case.line)] and params["asset_id"] == [ref["asset_id"]]
    body = response.json()
    cited = body["citation"]
    for key in ("collection", "doc_id", "asset_id", "revision", "source_rev", "sha256"):
        assert cited[key] == ref[key]
    assert cited["sku"] == case.sku and cited["line_start"] <= case.line <= cited["line_end"]
    line = body["text"].splitlines()[case.line - cited["line_start"]]
    assert hashlib.sha256(line.encode()).hexdigest() == case.line_sha
    marked = page.locator("dialog.reader[open] .marked")
    expect(marked).to_have_count(1)
    expect(marked).to_be_in_viewport()
    expect(marked.locator(".line-number")).to_have_text(str(case.line))
    assert marked.locator("span").last.text_content() == line
    back(page, trigger)


def preview(page, panel, asset, allowed, markers):
    assert asset["role"] in ("footprint", "license", "generated_attribution")
    data = original(page, panel, asset, allowed, "预览原件")
    text = data.decode("utf-8-sig")
    assert all(part.casefold() in text.casefold() for part in markers)
    pre = page.get_by_role("dialog", name="预览原件").locator("pre")
    expect(pre).to_have_text(text)
    assert pre.text_content() == text
    expect(pre.locator("*")).to_have_count(0)
    back(page, button(panel, "预览原件"))


def save(page, panel, asset, allowed):
    # Hash the temporary download as a stream. In particular, never render,
    # decode or return the binary template.
    path = f"/api/v1/files/{asset['asset_id']}/original"
    assert asset["links"]["original"] == path and not allowed
    allowed.append(path)
    with page.expect_download() as download:
        button(panel, "下载").press("Enter")
    saved = download.value
    try:
        assert not allowed and saved.suggested_filename == asset["filename"]
        assert saved.path().stat().st_size == asset["size_bytes"]
        with saved.path().open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == asset["sha256"]
    finally:
        saved.delete()
    expect(panel).to_contain_text("SHA-256 一致")


def check_notice(page, detail, asset, expected, allowed):
    generated = expected.role == "generated_attribution"
    pin = asset["attribution_file" if generated else "license_file"]
    assert pin["collection"] == "licenses" and pin["asset_id"] != asset["asset_id"]
    trigger = button(detail, "查看署名" if generated else "查看许可证")
    with page.expect_response("**/api/v1/files/" + pin["asset_id"]) as event:
        trigger.press("Enter")
    item = event.value.json()
    assert all(item[key] == value for key, value in pin.items())
    verify(item, expected)
    panel = page.get_by_role("dialog", name="署名说明" if generated else "许可文件")
    expect(panel).to_contain_text(expected.sha)
    for label in ("查看许可证", "查看署名"):
        expect(button(panel, label)).to_have_count(0)
    if generated:
        expect(panel).to_contain_text("知识库生成")
        markers = ("知识库生成", "M5Stack", "Stamp_C6LoRa_SMD", "CC BY-SA 4.0")
    elif expected.sha == LICENSE_SHA:
        markers = ("MIT License", "Copyright (c) 2021 M5Stack")
    else:
        markers = ("Creative Commons", "by-sa/4.0", "KiCad", "exception")
    preview(page, panel, item, allowed, markers)
    save(page, panel, item, allowed)
    back(page, trigger)


def journey(page, case, allowed, stage):
    stage[0] = "search"
    result = search(page, case.question)
    assert result["outcome"] == "found"
    (row_data,) = result["results"]
    verify(row_data, case.target)
    row = page.locator(".results:visible article.file-row")
    expect(row).to_have_attribute("data-asset-id", row_data["asset_id"])
    expect(row).to_contain_text(row_data["filename"])
    stage[0] = "details"
    trigger = button(row, "详情")
    with page.expect_response("**/api/v1/files/" + row_data["asset_id"]) as event:
        trigger.press("Enter")
    asset = event.value.json()
    verify(asset, case.target)
    for field in ("asset_id", "revision", "source_citation", "license_file", "attribution_file"):
        assert asset.get(field) == row_data.get(field)
    assert asset["collection"] == "design-sources" and asset["kind"] == "design_source"
    assert (
        asset["sku"] == case.sku
        and asset["product"] == case.product
        and asset["subject"] == case.subject
    )
    assert asset["evidence_line"] == case.line and asset["evidence_collection"] == "products-docs"
    detail = page.get_by_role("dialog", name="原件详情")
    expect(detail).to_contain_text(case.subject)
    expect(detail).to_contain_text(f"第 {case.line} 行")
    expect(detail).to_contain_text(DOCS)
    expect(detail).to_contain_text(HARDWARE)
    expect(detail).not_to_contain_text("PCB 工程")
    assert detail.evaluate("d=>d.scrollWidth<=d.clientWidth")
    if case.attribution:
        stage[0] = "footprint-preview"
        expect(detail).to_contain_text("封装")
        assert asset["license_file"]["asset_id"] != asset["attribution_file"]["asset_id"]
        preview(page, detail, asset, allowed, ("(footprint", "(attr smd)", "(pad", "stamp", "lora"))
    else:
        expect(detail).to_contain_text("模板")
        assert not asset.get("attribution_file")
        for label in ("查看署名", "预览原件", "预览结构", "读正文"):
            expect(button(detail, label)).to_have_count(0)
    stage[0] = "source"
    read_source(page, detail, case, asset["source_citation"], allowed)
    stage[0] = "license"
    check_notice(page, detail, asset, case.license, allowed)
    if case.attribution:
        stage[0] = "attribution"
        check_notice(page, detail, asset, case.attribution, allowed)
    stage[0] = "download"
    save(page, detail, asset, allowed)
    back(page, trigger)
    expect(page.get_by_role("searchbox", name="查找文件")).to_have_value(case.question)


def run(browser, width, origin, stage):
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width == 320 else 940},
        has_touch=width == 320,
        service_workers="block",
        accept_downloads=True,
        locale="zh-CN",
        reduced_motion="reduce",
    )
    allowed, blocked, downloads = [], [], []

    def guard_read(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.url.startswith(origin + "/") and req.method == "GET":
            if path.endswith(("/original", "/text")):
                if allowed != [path]:
                    blocked.append("unexpected-read")
                    return route.abort()
                allowed.clear()
            if re.fullmatch(r"/api/v1/docs/[\w-]+/revisions/\d+/text", path):
                return route.continue_()
        return guard(route, origin, False, blocked)

    context.route("**/*", guard_read)
    page = context.new_page()
    page.set_default_timeout(15000)
    page.on("pageerror", lambda _: blocked.append("javascript"))
    page.on("download", lambda _: downloads.append(stage[0]))
    try:
        stage[0] = "login"
        page.goto(origin + "/#login")
        key = page.locator("#access-key")
        key.fill(Path(os.environ["KB_TOKEN_FILE"]).read_text().strip())
        key.press("Enter")
        expect(page.locator("#work")).to_be_visible()
        expect(key).to_have_value("")
        assert "kb_session" not in page.evaluate("document.cookie")
        button(page.locator("#sections"), "文件").click()
        for case in (FOOTPRINT, TEMPLATE):
            try:
                journey(page, case, allowed, stage)
            except Exception:
                stage[0] = case.target.role + "-" + stage[0]
                raise
        for index, question in enumerate(NEGATIVES, 1):
            stage[0] = f"no-match-{index}"
            result = search(page, question)
            assert result["outcome"] == "not_found" and result["results"] == []
            results = page.locator(".results:visible")
            expect(results).to_contain_text("没有符合条件的结果")
            expect(results.locator("article.file-row")).to_have_count(0)
            expect(button(results, "下载")).to_have_count(0)
        stage[0] = "logout"
        page.locator("#account").click()
        button(page, "退出登录").click()
        expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
        stage[0] = "request-boundary"
        assert not blocked and not allowed
        assert downloads == ["license", "attribution", "download", "license", "download"]
        return {
            "engine": browser.browser_type.name,
            "version": browser.version,
            "width": width,
            "downloads": len(downloads),
            "rejections": len(NEGATIVES),
            "source_lines": [FOOTPRINT.line, TEMPLATE.line],
            "verified": [
                {"role": f.role, "size_bytes": f.size, "sha256": f.sha}
                for f in (
                    FOOTPRINT.target,
                    FOOTPRINT.license,
                    FOOTPRINT.attribution,
                    TEMPLATE.target,
                    TEMPLATE.license,
                )
            ],
        }
    finally:
        try:
            if page.url.startswith(origin + "/") and page.locator("#account:not(.guest)").is_visible():
                context.request.delete(
                    origin + "/api/v1/session", headers={"X-KB-Request": "web"}, max_redirects=0
                )
        finally:
            context.close()


def main(args, stage):
    if not __debug__:
        raise RuntimeError("Assertions required")
    origin = origin_for(args)
    engines = args.browser or (
        ["chromium"] if os.environ.get("KB_CA_FILE") else ["chromium", "firefox", "webkit"]
    )
    reports = []
    with sync_playwright() as pw:
        for engine in engines:
            stage[0] = engine + "-launch"
            browser = getattr(pw, engine).launch(args=launch_args(engine))
            try:
                for width in args.width or (320, 1440):
                    stage[0] = "start"
                    try:
                        reports.append(run(browser, width, origin, stage))
                    except Exception:
                        stage[0] = f"{engine}-{width}-{stage[0]}"
                        raise
            finally:
                browser.close()
    print(json.dumps({"status": "passed", "runs": reports}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(live=True, local_ui=False)
    parser.add_argument("--browser", action="append", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--width", action="append", type=int, choices=(320, 1440))
    options = parser.parse_args()
    stage = ["setup"]
    try:
        main(options, stage)
    except Exception as exc:  # noqa: BLE001 - do not print runtime URLs or browser input
        sys.exit(f"FAILED {stage[0]} ({type(exc).__name__})")
