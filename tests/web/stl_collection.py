"""Optional read-only, end-to-end sweep of all 92 accepted STL originals.

Use BASE_URL and KB_TOKEN_FILE. Pass both plans with --plan FILE --plan FILE.
Default Chromium at 1440. Add --width 320 for a phone viewport or --browser
firefox / webkit with a trusted server certificate. KB_CA_FILE pins a verified
public key for Chromium. Only a loopback service may use --local-ui.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .stl import button, guard, launch_args, origin_for, rotated_surface, surface
else:
    from stl import button, guard, launch_args, origin_for, rotated_surface, surface


def inventory(plans):
    entries = []
    for plan in plans:
        for group in json.loads(plan.read_text())["sources"]:
            assert group["collection"] == "design-sources"
            for entry in group["entries"]:
                path = entry["path"]
                assert path.endswith(".stl") and entry["metadata"]["role"] == "mechanical"
                assert re.fullmatch("[a-f0-9]{64}", entry["sha256"])
                entries.append((path, group["source_rev"], entry["sha256"]))
    assert len(entries) == len({t[2] for t in entries}) == 92
    assert len({Path(t[0]).name.casefold() for t in entries}) == len(entries)
    return entries


def preview(page, target, stage, allowed):
    path, revision, sha = target
    name = Path(path).name
    stage[0] = "search"
    query = page.get_by_role("searchbox", name="查找文件")
    query.fill(name)
    with page.expect_response("**/api/v1/search") as event:
        query.press("Enter")
    assert event.value.request.post_data_json["mode"] == "files"
    result = event.value.json()["files"]
    if result.get("outcome") in ("not_found", "ambiguous", "degraded", "conflict"):
        stage[0] = "search-" + result["outcome"]
    assert result["outcome"] == "found" and not result.get("degraded")
    (item,) = result["results"]
    assert item["path"] == path and item["sha256"] == sha and item["source_rev"] == revision
    row = page.locator(".results:visible article.file-row")
    expect(row).to_have_attribute("data-asset-id", item["asset_id"])
    stage[0] = "details"
    trigger = button(row, "详情")
    with page.expect_response("**/api/v1/files/" + item["asset_id"]) as event:
        trigger.press("Enter")
    asset = event.value.json()
    for field in (
        "collection",
        "asset_id",
        "filename",
        "path",
        "size_bytes",
        "sha256",
        "source_rev",
        "revision",
    ):
        assert item[field] == asset[field]
    assert asset["collection"] == "design-sources" and asset["filename"] == name
    assert 134 <= asset["size_bytes"] <= 8388608
    detail = page.get_by_role("dialog", name="原件详情")
    show = button(detail, "预览结构")
    stage[0] = "preview-button"
    expect(show).to_be_visible()
    stage[0] = "original"
    expected = "/api/v1/files/" + asset["asset_id"] + "/original"
    assert asset["links"]["original"] == expected
    allowed.append(expected)
    with page.expect_response(lambda r: urlsplit(r.url).path == expected) as event:
        show.press("Enter")
    assert not allowed and event.value.status == 200
    stage[0] = "integrity"
    data = event.value.body()
    assert hashlib.sha256(data).hexdigest() == sha and len(data) == asset["size_bytes"]
    faces = struct.unpack_from("<I", data, 80)[0]
    assert len(data) == 84 + 50 * faces
    stage[0] = "first-frame"
    view = page.get_by_role("dialog", name="预览结构")
    canvas = view.locator("canvas[data-ready]")
    expect(canvas).to_be_focused()
    expect(view).to_contain_text(f"修订 {asset['revision']} · {faces:,} 个三角面")
    first = surface(canvas)
    assert first[1] > 30 and first[2] > 1
    stage[0] = "rotation"
    moved = rotated_surface(canvas)
    assert moved[1] > 30 and moved[2] > 1 and moved[0] != first[0]
    stage[0] = "reset"
    canvas.press("Home")
    assert surface(canvas) == first
    stage[0] = "close"
    ref = canvas.element_handle()
    page.go_back()
    expect(page.locator("dialog.structure")).to_have_count(0)
    expect(show).to_be_focused()
    assert ref.evaluate("c=>!c.isConnected && c.width===0 && c.height===0")
    page.go_back()
    expect(trigger).to_be_focused()
    ref.dispose()
    return len(data), faces


def sweep(browser, args, origin, entries, stage):
    ctx = browser.new_context(
        viewport={"width": args.width, "height": 844 if args.width == 320 else 940},
        reduced_motion="reduce",
        locale="zh-CN",
        accept_downloads=False,
        service_workers="block",
    )
    allowed, blocked = [], []

    def intercept(route):
        path = urlsplit(route.request.url).path
        if path.endswith("/original"):
            if allowed != [path]:
                blocked.append("unexpected-original")
                return route.abort()
            allowed.clear()
        return guard(route, origin, args.local_ui, blocked)

    ctx.route("**/*", intercept)
    page = ctx.new_page()
    page.set_default_timeout(12000)
    page.on("download", lambda _: blocked.append("download"))
    page.on("pageerror", lambda _: blocked.append("javascript"))
    # A shared reader quota can also block the recovery or logout request.
    # Keep the first failed journey visible without recording URLs or tokens.
    limited = []

    def on_response(response):
        if response.status == 429 and not limited:
            limited.append(stage[0])

    page.on("response", on_response)
    failures = []
    sizes = []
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
        for index, target in enumerate(entries, 1):
            try:
                sizes.append(preview(page, target, stage, allowed))
            except Exception as exc:
                failures.append(
                    {
                        "index": index,
                        "sha256": target[2],
                        "stage": stage[0],
                        "error": type(exc).__name__,
                    }
                )
                allowed.clear()
                if limited:
                    raise
                stage[0] = "recover"
                page.goto(origin + "/")
                expect(page.locator("#work")).to_be_visible()
                button(page.locator("#sections"), "文件").click()
            stage[0] = "request-boundary"
            assert not allowed and not blocked
        stage[0] = "logout"
        page.locator("#account").click()
        button(page, "退出登录").click()
        expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
        assert not blocked and not limited
        return {
            "status": "passed" if not failures else "failed",
            "browser": args.browser,
            "version": browser.version,
            "width": args.width,
            "local_ui": args.local_ui,
            "total": len(entries),
            "passed": len(sizes),
            "downloads": 0,
            "verified_bytes": sum(s[0] for s in sizes),
            "max_bytes": max((s[0] for s in sizes), default=0),
            "max_triangles": max((s[1] for s in sizes), default=0),
            "by_stage": Counter(f["stage"] for f in failures),
            "failures": failures,
        }
    except Exception:
        if limited:
            stage[0] = "rate-limit"
            return {
                "status": "error",
                "error": "rate_limit",
                "stage": limited[0],
                "browser": args.browser,
                "width": args.width,
                "total": len(entries),
                "passed": len(sizes),
                "failures": failures,
            }
        raise
    finally:
        try:
            if page.url.startswith(origin + "/") and page.locator("#account:not(.guest)").is_visible():
                ctx.request.delete(
                    origin + "/api/v1/session", headers={"X-KB-Request": "web"}, max_redirects=0
                )
        finally:
            ctx.close()


def main(args, stage):
    if not __debug__:
        raise RuntimeError("Assertions required")
    origin = origin_for(args)
    entries = inventory(args.plan)
    stage[0] = "launch"
    with sync_playwright() as pw:
        browser = getattr(pw, args.browser).launch(args=launch_args(args.browser))
        try:
            report = sweep(browser, args, origin, entries, stage)
        finally:
            browser.close()
    print(json.dumps(report, indent=2))
    return {"passed": 0, "failed": 1, "error": 2}[report["status"]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(live=True)
    parser.add_argument("--plan", required=True, type=Path, action="append")
    parser.add_argument("--local-ui", action="store_true")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--width", type=int, default=1440, choices=(320, 1440))
    options = parser.parse_args()
    stage = ["setup"]
    try:
        sys.exit(main(options, stage))
    except Exception as exc:  # noqa: BLE001 - conceal browser logs and paths
        sys.exit(f"FAILED {stage[0]} ({type(exc).__name__})")
