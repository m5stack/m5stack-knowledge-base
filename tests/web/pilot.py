"""Read-only browser acceptance of the approved CoreS3 pilot, with an ephemeral session.

BASE_URL and KB_TOKEN_FILE are required. KB_CA_FILE optionally names an independently
verified self-signed leaf certificate. Runtime URLs, cookies and secrets stay out of reports.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from ops.prepare_pilot import COMMITS, DOCS, MECH

if __package__:
    from .manuals import discard_session
else:
    from manuals import discard_session


def chromium_args():
    """Trust just the known site public key for a private self-signed deployment."""
    certificate = os.environ.get("KB_CA_FILE")
    if not certificate:
        return []
    public = subprocess.run(
        ["openssl", "x509", "-in", certificate, "-pubkey", "-noout"],
        capture_output=True,
        check=True,
    ).stdout
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "der"],
        input=public,
        capture_output=True,
        check=True,
    ).stdout
    pin = base64.b64encode(hashlib.sha256(der).digest()).decode()
    return ["--ignore-certificate-errors-spki-list=" + pin]


def button(scope, name):
    return scope.get_by_role("button", name=name, exact=True)


def sample(page, args, stage):
    def shot(label):
        if args.screenshots:
            page.screenshot(
                path=args.screenshots / (label + ".png"),
                mask=[page.locator("#username")],
                mask_color="#e5e5e5",
                animations="disabled",
            )

    def ask(mode, q, extra=None):
        expected = {"文件": "files", "搜索": None, "规格": "facts"}[mode]
        button(page.locator("#sections"), mode).click()
        query = page.locator(".query:visible")
        drawer = query.locator(".filter-drawer")
        for key in ("repo", "commit", "path"):
            control = query.locator(f'[name="{key}"]')
            value = (extra or {}).get(key, "")
            if value != control.input_value():
                if not drawer.is_visible():
                    query.locator("button[aria-controls]").click()
                control.fill(value)
        if drawer.is_visible():
            query.locator("button[aria-controls]").click()
        query.get_by_role("searchbox").fill(q)
        with page.expect_response("**/api/v1/search") as observed:
            query.get_by_role("searchbox").press("Enter")
        response = observed.value
        assert response.status == 200
        expect(page.locator(".results:visible")).to_have_attribute("aria-busy", "false")
        assert response.request.post_data_json.get("mode") == expected
        return response.json()["files"] if expected == "files" else response.json()

    report = {"browser": page.context.browser.version, "originals": []}
    approved = {}
    if args.plan:
        for group in json.loads(args.plan.read_text())["sources"]:
            for entry in group["entries"]:
                if "sha256" in entry:
                    approved[(group["collection"], group["source_rev"], entry["path"])] = entry[
                        "sha256"
                    ]
    stage[0] = "login"
    expect(page.locator("#access-key")).to_be_visible()
    shot("login")
    page.locator("#access-key").fill(Path(os.environ["KB_TOKEN_FILE"]).read_text().strip())
    page.locator("#access-key").press("Enter")
    expect(page.locator("#work")).to_be_visible()
    expect(page.locator("#access-key")).to_have_value("")
    assert "kb_session" not in page.evaluate("document.cookie")
    cases = [
        (
            "schematics",
            DOCS,
            "K128/Sch_M5_CoreS3_v1.0.pdf",
            "找一下 K128 的原理图",
            "58a15454eccb11d2668e1a9a3ad85943b9a58b104c5f1ed137b790192ec27c04",
        ),
        (
            "design-sources",
            MECH,
            "Products/K128_CoreS3/Structures/CoreS3.stl",
            "CoreS3.stl",
            "e113f76db8d829b8737cfcc79c1835fa98274a9fc828ef5df5173b1c9c58e585",
        ),
        *(
            ("code:M5Unified", revision, "src/utility/IMU_Class.cpp", "IMU_Class.cpp", None)
            for revision in COMMITS
        ),
    ]
    for index, (collection, revision, path, q, known) in enumerate(cases):
        stage[0] = "select-" + str(index + 1)
        filters = (
            {"repo": "M5Unified", "commit": revision, "path": path}
            if collection.startswith("code:")
            else {}
        )
        data = ask("文件", q, filters)
        assert data["outcome"] == "found"
        (asset,) = data["results"]
        assert asset["collection"] == collection and asset["source_rev"] == revision
        assert (asset.get("path_in_repo") or asset["path"]) == path
        if filters:
            assert asset["commit"] == revision
        result = page.locator(".results:visible article.file-row")
        expect(result).to_have_attribute("data-asset-id", asset["asset_id"])
        expect(result).to_contain_text(Path(path).name)
        shot("file-" + str(index + 1))
        stage[0] = "download-" + str(index + 1)
        with page.expect_download() as event:
            button(result, "下载").click()
        download = event.value
        content = download.path().read_bytes()
        assert download.suggested_filename == Path(path).name
        sha = hashlib.sha256(content).hexdigest()
        assert sha == asset["sha256"] and len(content) == asset["size_bytes"]
        if known:
            assert sha == known
        if args.plan:
            assert sha == approved[(collection, revision, path)]
        if args.preview and collection.startswith("code:"):
            stage[0] = "preview-" + str(index + 1)
            button(result, "详情").click()
            details = page.locator("dialog[open]").last
            with page.expect_response(
                lambda response, key=asset["asset_id"]: response.url.endswith(f"/{key}/original")
            ) as preview:
                button(details, "预览原件").click()
            assert preview.value.status == 200
            body = page.locator("pre.preview")
            expect(body).not_to_be_empty()
            assert body.text_content() == content.decode("utf-8-sig")
            report["verified_code_previews"] = report.get("verified_code_previews", 0) + 1
            page.keyboard.press("Escape")
            expect(page.locator("dialog[open]")).to_have_count(1)
            page.keyboard.press("Escape")
            expect(page.locator("dialog[open]")).to_have_count(0)
        report["originals"].append(
            {
                "collection": collection,
                "revision": asset["revision"],
                "source_rev": revision,
                "size_bytes": len(content),
                "sha256": sha,
            }
        )
    stage[0] = "content"
    answer = ask("搜索", "CoreS3 的电源管理芯片是什么")
    assert answer["outcome"] == "found" and "AXP2101" in answer["results"][0]["value"]
    expect(page.locator(".results:visible")).to_contain_text("AXP2101")
    shot("content")
    stage[0] = "facts"
    answer = ask("规格", "CoreS3 的 Flash 有多大")
    item = answer["results"][0]
    assert answer["outcome"] == "found" and "16MB" in item["value"].upper().replace(" ", "")
    assert item["citation"]["line_start"] == 69 and item["citation"]["source_rev"] == DOCS
    expect(page.locator(".results:visible")).to_contain_text(item["value"])
    shot("facts")
    report["flash_line"] = item["citation"]["line_start"]
    if button(page, "读正文").count():
        stage[0] = "read"
        button(page, "读正文").first.click()
        expect(page.locator(".marked")).to_contain_text("Flash")
        shot("text")
        page.keyboard.press("Escape")
        report["read"] = "verified"
    else:
        report["read"] = "not_granted"
    stage[0] = "partial"
    partial = ask("规格", "M5Stack CoreS3 的 Flash、PSRAM 和续航时间？")
    assert partial["outcome"] == "insufficient_evidence"
    assert partial["coverage"]["missing_attributes"] == {"CoreS3": ["runtime"]}
    lines = {item["key"]: item["citation"]["line_start"] for item in partial["results"]}
    assert lines == {"flash": 69, "psram": 70}
    expect(page.locator("#work")).to_contain_text("CoreS3 缺少续航时间的证据")
    expect(page.locator(".results:visible .evidence")).to_have_count(2)
    report["partial"] = {"lines": lines, "missing": ["runtime"]}
    shot("partial")
    stage[0] = "manual"
    manual = ask("文件", "找 CoreS3 管供电的芯片手册")
    assert manual["outcome"] == "found"
    (match,) = manual["results"]
    assert match["availability"] == "reference_only" and "links" not in match
    assert match["subject"] == "AXP2101"
    fact = manual["evidence"][0]
    assert "AXP2101" in fact["value"] and fact["citation"]["line_start"] == 75
    expect(page.locator(".results:visible .cross-evidence")).to_contain_text("AXP2101")
    expect(page.locator(".results:visible .state")).to_have_text("尚未归档")
    expect(button(page, "下载")).to_have_count(0)
    report["manual"] = {
        "subject": match["subject"],
        "availability": match["availability"],
        "evidence_line": fact["citation"]["line_start"],
    }
    shot("manual")
    if report["read"] == "verified":
        stage[0] = "manual-source"
        assert match["source_citation"]["line_start"] == 319
        assert match["source_citation"]["asset_id"] == fact["citation"]["asset_id"]
        button(page, "详情").click()
        reads = []

        def inspect_read(request):
            target = urlsplit(request.url)
            if target.path.endswith("/text"):
                reads.append(parse_qs(target.query))

        page.on("request", inspect_read)
        button(page, "定位来源行").click()
        expect(page.locator(".marked")).to_contain_text("AXP2101")
        assert len(reads) == 1 and reads[0]["line"] == ["319"]
        assert reads[0]["asset_id"] == [fact["citation"]["asset_id"]]
        page.remove_listener("request", inspect_read)
        report["manual"]["positioning_requests"] = len(reads)
        shot("manual-source")
        report["manual"]["source_line"] = 319
        button(page, "上一页").click()
        expect(page.locator(".marked")).to_have_count(0)
        button(page, "下一页").click()
        expect(page.locator(".marked")).to_contain_text("AXP2101")
        button(page, "定位引用行").click()
        expect(page.locator(".marked")).to_contain_text("AXP2101")
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(1)
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    shot("manual-mobile")
    if args.expanded:
        page.set_viewport_size({"width": 1440, "height": 940})
        if args.templates:
            stage[0] = "source-disambiguation"
            choice = ask("文件", "找一下 CoreS3 的源文件")
            assert choice["outcome"] == "ambiguous" and choice["total"] == 2
            assert {r["role"] for r in choice["results"]} == {"mechanical", "template"}
            expect(page.locator("#work")).to_contain_text("需要结构设计，还是扩展模板？")
            choices = page.locator(".results:visible article.file-row")
            expect(button(choices, "下载")).to_have_count(0)
            expect(button(choices, "选定")).to_have_count(2)
            shot("source-choices")
            template = ask("文件", "K128 扩展模块 PCB 模板")
            assert template["outcome"] == "found" and template["total"] == 1
            assert template["results"][0]["source_citation"]["line_start"] == 298
            assert ask("文件", "CoreS3 主板 PCB 工程")["outcome"] == "not_found"
            report["design_choices"] = {"roles": 2, "template_line": 298, "host_pcb": "not_found"}
        stage[0] = "batch-selection"
        inventory = ask("文件", "列出 CoreS3 的全部资料")
        assert inventory["outcome"] == "found" and inventory["total"] == 15 + int(args.templates)
        rows = page.locator(".results:visible article.file-row")
        expect(rows.locator(".batch-check")).to_have_count(4 + int(args.templates))
        for result in inventory["results"]:
            choice = rows.filter(has_text=result["filename"]).locator(".batch-check input")
            if result["availability"] != "available":
                expect(choice).to_have_count(0)
            elif result["role"] in ("mainboard", "mechanical"):
                choice.check()
        button(page, "批量取件").click()
        panel = page.locator("dialog[open]")
        expect(panel).to_contain_text("共 2 份原件")
        shot("batch-selection")
        stage[0] = "batch-downloads"
        with (
            page.expect_download(lambda d: d.suggested_filename == "Sch_M5_CoreS3_v1.0.pdf") as a,
            page.expect_download(lambda d: d.suggested_filename == "CoreS3.stl") as b,
        ):
            button(panel, "确认取件").click()
        for event, original in zip((a, b), report["originals"][:2], strict=True):
            body = event.value.path().read_bytes()
            assert hashlib.sha256(body).hexdigest() == original["sha256"]
            assert len(body) == original["size_bytes"]
        expect(panel).to_contain_text("已发起 2 / 2 份下载")
        report["batch_verified"] = 2
        shot("batch-complete")
        page.keyboard.press("Escape")
        stage[0] = "power"
        standby = ask("规格", "U182 待机电流")
        assert standby["outcome"] == "ambiguous" and "电压" in standby["clarification"]
        expect(page.locator("#work")).to_contain_text(standby["clarification"])
        button(page, "补充问题").click()
        expect(page.locator(".query:visible").get_by_role("searchbox")).to_be_focused()
        answer = ask("规格", "U182 在 RS-485 口 16V 供电时待机电流是多少")
        assert answer["outcome"] == "found"
        (point,) = answer["results"]
        assert point["matched_condition"] in point["value"] == standby["results"][0]["value"]
        assert "32mA" in point["matched_condition"] and "70mA" not in point["matched_condition"]
        shown = page.locator(".results:visible .condition-values")
        expect(shown.locator(".fact-value")).to_have_text(point["matched_condition"])
        expect(shown).to_contain_text(point["value"])
        assert point["citation"]["line_start"] == 75 and point["citation"]["source_rev"] == DOCS
        report["condition_line"] = 75
        shot("condition")
        stage[0] = "missing"
        unsupported = ask("搜索", "U104 读到 6500ppm 时的精度")
        assert unsupported["outcome"] == "insufficient_evidence" and not unsupported["results"]
        expect(page.locator("#work")).to_contain_text("适用量程内的测量精度")
        stage[0] = "measurement"
        missing_rate = ask("规格", "CoreS3 的 Flash 容量和屏幕刷新率是多少")
        assert missing_rate["outcome"] == "insufficient_evidence"
        assert missing_rate["coverage"]["missing_attributes"] == {"CoreS3": ["display"]}
        (capacity,) = missing_rate["results"]
        assert capacity["key"] == "flash" and capacity["citation"]["line_start"] == 69
        expect(page.locator(".results:visible .fact-value")).to_have_count(1)
        report["unsubstantiated_refresh_rate"] = missing_rate["outcome"]
        stage[0] = "related-passages"
        page.set_viewport_size({"width": 390, "height": 844})
        unsupported = ask("搜索", "CoreS3 的麦克风灵敏度是多少")
        assert unsupported["outcome"] == "insufficient_evidence" and not unsupported["results"]
        with page.expect_response(lambda r: r.url.endswith("/api/v1/search")) as extra:
            button(page, "查看同型号相关原文").click()
        related = extra.value.json()
        assert related["related"] and related["outcome"] == "found"
        assert all(
            r["type"] == "passage"
            and r["review_required"]
            and r["product"] == "CoreS3"
            and "value" not in r
            and "matched_keys" not in r
            for r in related["results"]
        )
        lead = related["results"][0]
        assert lead["citation"]["source_rev"] == DOCS and lead["citation"]["line_start"] == 81
        section = page.get_by_role("region", name="同型号相关原文")
        expect(section).to_contain_text("仅供核对")
        expect(section.locator("blockquote").first).to_contain_text("双麦克风输入")
        expect(section.locator(".fact-value")).to_have_count(0)
        report["related"] = {"outcome": unsupported["outcome"], "line": 81, "review_required": True}
        shot("related")
        if report["read"] == "verified":
            button(section, "读正文").first.click()
            expect(page.locator(".marked")).to_contain_text("双麦克风输入")
            report["related"]["positioning"] = "verified"
            shot("related-line")
            page.keyboard.press("Escape")
        button(page, "返回原查询").click()
        expect(section).to_be_hidden()
        page.set_viewport_size({"width": 1440, "height": 940})
        if args.drawings:
            stage[0] = "drawing-source"
            figure = ask("文件", "找 U104 的原理图")
            assert figure["outcome"] == "found"
            (ref,) = figure["results"]
            assert ref["availability"] == "reference_only" and "links" not in ref
            assert ref["filename"] == "SCH_UNIT_CO2L.pdf" and ref["sku"] == "U104"
            expect(button(page, "下载")).to_have_count(0)
            expect(page.locator(".results:visible .state")).to_have_text("尚未归档")
            report["drawing"] = {"availability": ref["availability"], "sku": "U104"}
            if report["read"] == "verified":
                assert ref["source_citation"]["line_start"] == 57
                button(page, "详情").click()
                button(page, "定位来源行").click()
                expect(page.locator(".marked")).to_contain_text(ref["filename"])
                report["drawing"]["source_line"] = 57
                shot("drawing-source")
                page.keyboard.press("Escape")
                page.keyboard.press("Escape")
                expect(page.locator("dialog[open]")).to_have_count(0)
        stage[0] = "clarify"
        family = ask("搜索", "Unit INA226 能测到几安的电流")
        assert family["outcome"] == "ambiguous" and family["total"] == 2
        expect(page.locator("#work")).to_contain_text(family["clarification"])
        shot("variants")
        page.get_by_role("combobox", name="候选型号").select_option("Unit INA226-1A")
        with page.expect_response(lambda r: r.url.endswith("/api/v1/search")) as observed:
            button(page, "按型号查询").click()
        answer = observed.value.json()
        assert answer["outcome"] == "found"
        (small,) = answer["results"]
        assert small["product"] == "Unit INA226-1A" and "±1A" in small["value"]
        assert small["citation"]["line_start"] == 54 and small["citation"]["source_rev"] == DOCS
        expect(page.locator(".results:visible .evidence")).to_have_count(1)
        expect(page.locator(".results:visible .evidence")).to_contain_text(small["value"])
        report["clarification"] = {"variants": 2, "selected": small["sku"], "line": 54}
    return report


def main(args, stage):
    url = urlsplit(os.environ["BASE_URL"])
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("Use HTTPS")
    if (
        not url.hostname
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("Invalid origin")
    if args.screenshots:
        args.screenshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    origin = url.scheme + "://" + url.netloc
    with sync_playwright() as p:
        browser = p.chromium.launch(args=chromium_args())
        context = browser.new_context(
            locale="zh-CN",
            viewport={"width": 1440, "height": 940},
            accept_downloads=True,
            service_workers="block",
        )
        context.route(
            "**/*",
            lambda route: (
                route.continue_() if route.request.url.startswith(origin + "/") else route.abort()
            ),
        )
        page = context.new_page()
        page.set_default_timeout(15000)
        try:
            page.goto(origin + "/#login")
            report = sample(page, args, stage)
            stage[0] = "logout"
            page.locator("#account").click()
            button(page, "退出登录").click()
            expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            try:
                discard_session(page, origin)
            finally:
                context.close()
                browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument(
        "--expanded", action="store_true", help="Check batch downloads and expanded product evidence"
    )
    parser.add_argument(
        "--drawings",
        action="store_true",
        help="Also check a pinned schematic lead on the expanded pilot",
    )
    parser.add_argument("--templates", action="store_true", help="Also check the CoreS3 bus template")
    parser.add_argument(
        "--preview", action="store_true", help="Compare both text previews with originals"
    )
    parser.add_argument(
        "--plan", type=Path, help="Approved local plan.json for independent code hashes"
    )
    options = parser.parse_args()
    if options.drawings and not options.expanded:
        parser.error("--drawings requires --expanded")
    if options.templates and not options.expanded:
        parser.error("--templates requires --expanded")
    stage = ["setup"]
    try:
        main(options, stage)
    except Exception as error:  # noqa: BLE001 - redact playwright credential diagnostics
        # Browser diagnostics can contain DOM text, typed input, private hosts and session metadata.
        sys.exit(f"FAILED {stage[0]} ({type(error).__name__})")
