"""Read-only structure, documentation and license journeys against the pinned pilot.

Set BASE_URL and KB_TOKEN_FILE. HTTPS is required except on loopback. An optional
KB_CA_FILE pins the independently verified server public key in Chromium only.
Playwright's temporary downloads are checked and deleted, never opened.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .manuals import DOCS, button, launch_args
    from .stl import CORES3, guard, origin_for, surface
else:
    from manuals import DOCS, button, launch_args
    from stl import CORES3, guard, origin_for, surface


HARDWARE = "1f54026e3fa736d183f0f625e8ee3f4015b672d3"
LICENSE_SHA = "44611d917bece311f5c8eeffce83d8bf9e9ca3f815d262f694ff4a7996af50ea"


class Target(NamedTuple):
    question: str
    product: str
    sku: str
    revision: int
    path: str
    sha256: str
    size: int
    faces: int
    page: str
    page_sha: str
    line: int


CASES = (
    Target(
        "找 U104 的 3D 模型",
        "Unit CO2L",
        "U104",
        1,
        "Products/U104_Unit_CO2L/Structures/Unit_CO2L.stl",
        "c91de459d790ec6f85ae96321928c97983bce5d532b132a74136767c59bdbc80",
        1339684,
        26792,
        "static/zh_CN/unit/Unit_CO2L.md",
        "923ef5e1c6389d08c953dac8f9cfdcba525417cdcf076eb4cbebc1fd86176d86",
        82,
    ),
    Target(
        "找 CoreS3 的结构文件",
        "CoreS3",
        "K128",
        2,
        "Products/K128_CoreS3/Structures/CoreS3.stl",
        CORES3,
        1930484,
        38608,
        "static/zh_CN/core/CoreS3.md",
        "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046",
        307,
    ),
)


def verify(asset, case):
    assert asset["kind"] == "design_source" and asset["role"] == "mechanical"
    assert asset["product"] == case.product and asset["sku"] == case.sku
    assert asset["collection"] == "design-sources" and asset["path"] == case.path
    assert asset["filename"] == Path(case.path).name
    assert asset["revision"] == asset["current_revision"] == case.revision
    assert asset["size_bytes"] == case.size and asset["sha256"] == case.sha256
    assert asset["availability"] == "available" and asset["source_rev"] == HARDWARE
    # An authorized citation can omit the source path under the collection's
    # visibility policy. Always verify page SHA, Git revision and exact line.
    assert asset["evidence_collection"] == "products-docs" and asset["evidence_line"] == case.line
    if "evidence_path" in asset:
        assert asset["evidence_path"] == case.page
    ref = asset["source_citation"]
    assert ref["collection"] == "products-docs" and ref["source_rev"] == DOCS
    assert ref["line_start"] == ref["line_end"] == case.line and ref["sha256"] == case.page_sha
    notice = asset["license_file"]
    assert notice["asset_id"] not in (asset["asset_id"], ref["asset_id"])
    assert notice["collection"] == "licenses" and notice["filename"] == "LICENSE"
    assert notice["source_rev"] == HARDWARE and notice["sha256"] == LICENSE_SHA
    assert notice["size_bytes"] == 1063


def back(page, trigger):
    page.go_back()
    expect(trigger).to_be_focused()


def read_source(page, detail, case, ref, allowed, shots):
    trigger = button(detail, "定位来源行")
    path = f"/api/v1/docs/{ref['doc_id']}/revisions/{ref['revision']}/text"
    assert not allowed
    allowed.append(path)
    with page.expect_response(lambda r: urlsplit(r.url).path == path) as event:
        trigger.press("Enter")
    response = event.value
    params = parse_qs(urlsplit(response.url).query)
    assert response.status == 200 and not allowed and params["line"] == [str(case.line)]
    assert params["asset_id"] == [ref["asset_id"]]
    body = response.json()
    cited = body["citation"]
    for field in ("collection", "doc_id", "asset_id", "revision", "source_rev", "sha256"):
        assert cited[field] == ref[field]
    assert cited["line_start"] <= case.line <= cited["line_end"]
    assert cited["sku"] == case.sku and cited.get("path", case.page) == case.page
    expected = f'  <StlItem src="https://github.com/m5stack/M5_Hardware/blob/master/{case.path}" />'
    assert body["text"].splitlines()[case.line - cited["line_start"]] == expected
    marked = page.locator("dialog.reader[open] .marked")
    expect(marked).to_have_count(1)
    expect(marked).to_be_in_viewport()
    expect(marked.locator(".line-number")).to_have_text(str(case.line))
    assert marked.locator("span").last.text_content() == expected
    if shots:
        marked.screenshot(path=shots / f"{case.sku}-source.png")
    back(page, trigger)


def original(page, panel, asset, allowed, label):
    expected = f"/api/v1/files/{asset['asset_id']}/original"
    assert asset["links"]["original"] == expected and not allowed
    allowed.append(expected)
    with page.expect_response(lambda r: urlsplit(r.url).path == expected) as event:
        button(panel, label).press("Enter")
    assert event.value.status == 200 and not allowed
    data = event.value.body()
    assert len(data) == asset["size_bytes"] and hashlib.sha256(data).hexdigest() == asset["sha256"]
    return data


def download(page, panel, asset, allowed):
    with page.expect_download() as event:
        data = original(page, panel, asset, allowed, "下载")
    saved = event.value
    try:
        assert saved.suggested_filename == asset["filename"]
        assert saved.path().read_bytes() == data
    finally:
        saved.delete()
    expect(panel).to_contain_text("SHA-256 一致")


def journey(page, case, allowed, stage, shots):
    stage[0] = "search"
    query = page.get_by_role("searchbox", name="查找文件")
    query.fill(case.question)
    with page.expect_response("**/api/v1/files/search") as event:
        query.press("Enter")
    response = event.value
    assert response.status == 200 and response.request.post_data_json["q"] == case.question
    result = response.json()
    assert result["outcome"] == "found" and not result.get("degraded")
    (item,) = result["results"]
    verify(item, case)
    row = page.locator(".results:visible article.file-row")
    expect(row).to_have_attribute("data-asset-id", item["asset_id"])
    expect(row).to_contain_text(item["filename"])
    stage[0] = "detail"
    trigger = button(row, "详情")
    with page.expect_response("**/api/v1/files/" + item["asset_id"]) as event:
        trigger.press("Enter")
    asset = event.value.json()
    verify(asset, case)
    for key in ("asset_id", "source_citation", "license_file"):
        assert item[key] == asset[key]
    detail = page.get_by_role("dialog", name="原件详情")
    expect(detail).to_contain_text(HARDWARE)
    expect(detail).to_contain_text(DOCS)
    expect(detail).to_contain_text(f"第 {case.line} 行")
    stage[0] = "preview"
    data = original(page, detail, asset, allowed, "预览结构")
    assert struct.unpack_from("<I", data, 80)[0] == case.faces
    assert len(data) == 84 + 50 * case.faces
    view = page.get_by_role("dialog", name="预览结构")
    expect(view).to_contain_text(f"修订 {case.revision} · {case.faces:,} 个三角面")
    canvas = view.locator("canvas[data-ready]")
    expect(canvas).to_be_focused()
    before = surface(canvas)
    assert before[1] > 500 and before[2] > 8
    if shots:
        view.screenshot(path=shots / f"{case.sku}-model.png")
    canvas.press("ArrowRight")
    assert surface(canvas)[0] != before[0]
    back(page, button(detail, "预览结构"))
    stage[0] = "source"
    read_source(page, detail, case, asset["source_citation"], allowed, shots)

    stage[0] = "license"
    notice = asset["license_file"]
    license_button = button(detail, "查看许可证")
    with page.expect_response("**/api/v1/files/" + notice["asset_id"]) as event:
        license_button.press("Enter")
    license_file = event.value.json()
    assert all(license_file[key] == value for key, value in notice.items())
    assert license_file["path"] == "M5_Hardware/LICENSE" and license_file["role"] == "license"
    assert license_file["revision"] == license_file["current_revision"]
    license_panel = page.get_by_role("dialog", name="许可文件")
    expect(license_panel).to_contain_text(LICENSE_SHA)
    expect(button(license_panel, "查看许可证")).to_have_count(0)
    stage[0] = "license-preview"
    raw = original(page, license_panel, license_file, allowed, "预览原件")
    text = raw.decode("utf-8-sig")
    assert "MIT License" in text and "Copyright (c) 2021 M5Stack" in text
    preview = page.get_by_role("dialog", name="预览原件")
    expect(preview.locator("pre")).to_have_text(text)
    assert preview.locator("pre").text_content() == text
    if shots:
        preview.screenshot(path=shots / f"{case.sku}-license.png")
    back(page, button(license_panel, "预览原件"))
    stage[0] = "license-download"
    download(page, license_panel, license_file, allowed)
    back(page, license_button)
    stage[0] = "structure-download"
    download(page, detail, asset, allowed)
    back(page, trigger)
    expect(query).to_have_value(case.question)
    return notice


def run(browser, width, origin, shots, stage, cases):
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width == 320 else 940},
        service_workers="block",
        accept_downloads=True,
        locale="zh-CN",
        reduced_motion="reduce",
    )
    allowed, blocked, downloads = [], [], []
    engine = browser.browser_type.name
    if shots:
        shots = shots / f"{engine}-{width}"
        shots.mkdir(parents=True, exist_ok=True, mode=0o700)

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
    page.set_default_timeout(12000)
    page.on("pageerror", lambda _: blocked.append("javascript"))
    page.on("download", lambda _: downloads.append(stage[0]))
    try:
        stage[0] = "login"
        page.goto(origin + "/#login")
        key = page.locator("#access-key")
        expect(key).to_be_visible()
        key.fill(Path(os.environ["KB_TOKEN_FILE"]).read_text().strip())
        key.press("Enter")
        expect(page.locator("#work")).to_be_visible()
        expect(key).to_have_value("")
        assert "kb_session" not in page.evaluate("document.cookie")
        button(page.locator("#sections"), "文件").click()
        notices = []
        for case in cases:
            try:
                notices.append(journey(page, case, allowed, stage, shots))
            except Exception:
                stage[0] = case.sku + "-" + stage[0]
                raise
        stage[0] = "shared-license"
        assert notices[0] == notices[1]
        stage[0] = "logout"
        page.locator("#account").click()
        button(page, "退出登录").click()
        expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
        stage[0] = "request-boundary"
        assert not blocked and not allowed
        assert downloads == ["license-download", "structure-download"] * len(cases)
        return {
            "engine": engine,
            "version": browser.version,
            "width": width,
            "downloads": len(downloads),
            "originals": [
                {
                    "sku": t.sku,
                    "revision": t.revision,
                    "bytes": t.size,
                    "sha256": t.sha256,
                    "triangles": t.faces,
                    "source_line": t.line,
                    "source_page_sha256": t.page_sha,
                }
                for t in cases
            ],
            "license": {
                "type": "MIT",
                "copyright": "2021 M5Stack",
                "bytes": 1063,
                "sha256": LICENSE_SHA,
            },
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
    cases = tuple(t._replace(revision=args.core_revision) if t.sku == "K128" else t for t in CASES)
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
                        reports.append(run(browser, width, origin, args.screenshots, stage, cases))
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
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument(
        "--core-revision",
        type=int,
        choices=(1, 2),
        default=2,
        help="Expected CoreS3 STL revision. Use 1 for a new library, 2 for an upgraded pilot.",
    )
    options = parser.parse_args()
    stage = ["setup"]
    try:
        main(options, stage)
    except Exception as exc:  # noqa: BLE001 - never print browser input, paths or runtime URLs
        sys.exit(f"FAILED {stage[0]} ({type(exc).__name__})")
