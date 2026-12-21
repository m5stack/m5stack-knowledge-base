"""STL preview journeys with Playwright, offline by default.

python -m tests.web.stl [--browser chromium] [--width 320] [--screenshots <directory>]
--live exercises the read-only CoreS3 pilot via BASE_URL and KB_TOKEN_FILE.
Add --cardputer for the 135,512-triangle Cardputer-Adv model.
--local-ui can overlay this checkout's static assets on a loopback pilot only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import mimetypes
import os
import re
import struct
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

if __package__:
    from .manuals import discard_session, launch_args
    from .usability import ORIGIN, STATIC, Fixture, button
else:
    from manuals import discard_session, launch_args
    from usability import ORIGIN, STATIC, Fixture, button

CORES3 = "e113f76db8d829b8737cfcc79c1835fa98274a9fc828ef5df5173b1c9c58e585"
CARDPUTER = "50c2b2a72694dd7461125489d99a2f863630bb0c224f86f98f95dda15ae45c00"


def stl(triangles):
    header = b"solid <img src=x>".ljust(80, b"\0")  # opaque, even when it starts with "solid"
    return (
        header
        + struct.pack("<I", len(triangles))
        + b"".join(struct.pack("<3f9fH", 0, 0, 0, *triangle, 0) for triangle in triangles)
    )


def box():
    points = [(x, y, z) for z in (0, 2) for y in (0, 3) for x in (0, 4)]
    sides = [(0, 1, 3, 2), (4, 5, 7, 6), (0, 1, 5, 4), (1, 3, 7, 5), (3, 2, 6, 7), (2, 0, 4, 6)]
    return stl([points[a] + points[i] + points[j] for a, b, c, d in sides for i, j in ((b, c), (c, d))])


def asset(data, **updates):
    return {
        "collection": "design-sources",
        "kind": "design_source",
        "filename": "样件.STL",
        "asset_id": "design",
        "revision": 4,
        "availability": "available",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "links": {"original": "/api/v1/files/design/original"},
        **updates,
    }


def largest_mesh():
    """Last complete 50-byte triangle below 8 MiB. Tile a plane without overlap."""
    count = (8 * 1024 * 1024 - 84) // 50
    data = bytearray(84 + count * 50)
    struct.pack_into("<I", data, 80, count)
    for i in range(count):
        x, y = divmod(i // 2, 290)
        if i % 2:
            points = (x + 1, y + 1, 0, x, y + 1, 0, x + 1, y, 0)
        else:
            points = (x, y, 0, x + 1, y, 0, x, y + 1, 0)
        struct.pack_into("<3f9fH", data, 84 + i * 50, 0, 0, 1, *points, 0)
    return bytes(data)


class Catalog(Fixture):
    def __init__(self, page):
        super().__init__(page)
        self.account.update(
            scopes=["files.read"], files_collections=["design-sources"], text_collections=[]
        )
        self.data = box()
        self.detail = asset(self.data)
        self.status = 200
        self.pending = None

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        if req.url.startswith(ORIGIN + "/") and req.headers.get("x-kb-request") == "web":
            if url.path == "/api/v1/search":
                assert req.post_data_json["mode"] == "files"
                return route.fulfill(
                    json={
                        "outcome": "found",
                        "results": [],
                        "files": {"outcome": "found", "results": [self.detail]},
                    }
                )
            if url.path == "/api/v1/files/design":
                return route.fulfill(json=self.detail)
            if url.path == "/api/v1/files/design/original":
                if not self.status:
                    self.pending = route
                    return
                if self.status != 200:
                    return route.fulfill(status=self.status, json={})
                return route.fulfill(body=self.data, content_type="application/octet-stream")
        if url.path == "/api/v1/session" and req.method == "DELETE":
            self.logged_in = False
            return route.fulfill(status=204)
        return super().route(route)


def origin_for(args):
    if not args.live:
        return ORIGIN
    url = urlsplit(os.environ["BASE_URL"])
    local = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if not url.hostname or url.username is not None or url.password is not None:
        raise ValueError("Invalid origin")
    if url.path not in ("", "/") or url.query or url.fragment or (args.local_ui and not local):
        raise ValueError("Only a loopback pilot can use local static files")
    if url.scheme != "https" and not (local and url.scheme == "http"):
        raise ValueError("Use HTTPS")
    return url.scheme + "://" + url.netloc


def guard(route, origin, local_ui, blocked):
    req = route.request
    path = urlsplit(req.url).path
    if req.url.startswith(origin + "/"):
        if req.method == "GET":
            if local_ui and path.startswith("/static/"):
                file = STATIC / Path(path).name
                return route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0])
            if (
                path in ("/", "/api/v1/me", "/api/v1/files")
                or path.startswith("/static/")
                or re.fullmatch(r"/api/v1/files/[\w-]+(?:/original)?", path)
            ):
                return route.continue_()
        if req.method == "POST" and (
            path == "/api/v1/session"
            or (path == "/api/v1/search" and req.post_data_json.get("mode") == "files")
        ):
            return route.continue_()
        if req.method == "DELETE" and path == "/api/v1/session":
            return route.continue_()
    blocked.append("unexpected-request")
    return route.abort()


def surface(canvas):
    """Sample real, settled canvas pixels, excluding the axis marker."""
    return canvas.evaluate("""async c => {
      const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
      await frame();
      for (let i = 0; i < 120 && c.width !== 2 * c.clientWidth; i++) await frame();
      if (!c.width || c.width !== 2 * c.clientWidth) throw Error('no idle frame');
      const {data} = c.getContext('2d').getImageData(0, 0, c.width, c.height);
      let hits = 0, hash = 0;
      const colors = new Set();
      for (let y=0; y<c.height; y+=5) for (let x=140; x<c.width; x+=5) {
        const i=(y*c.width+x)*4;
        if (!data[i+3]) continue;
        colors.add(data[i+1]);
        hash = Math.imul(hash ^ data[i+2] ^ i, 16777619);
        hits++;
      }
      return [hash, hits, colors.size];
    }""")


def rotated_surface(canvas):
    """Check both the interactive and the settled frame against the raster limits."""
    canvas.evaluate("""c => {
      c.samples = [];
      c.observe = new MutationObserver(() => c.samples.push(c.width * c.height));
      c.observe.observe(c, {attributes:true, attributeFilter:['width','height']});
    }""")
    canvas.press("ArrowRight")
    result = surface(canvas)
    samples = canvas.evaluate("c => { c.observe.disconnect(); return c.samples; }")
    assert len(samples) >= 2 and 0 < samples[0] <= 220000 and max(samples) <= 2100000
    return result


def exercise(page, model, reads, shots, stage):
    engine, width = page.context.browser.browser_type.name, page.viewport_size["width"]
    detail = page.get_by_role("dialog", name="原件详情")
    trigger = button(detail, "预览结构")
    view = page.get_by_role("dialog", name="预览结构")
    canvas = view.locator("canvas[data-ready]")
    stage[0] = "before-preview"
    expect(trigger).to_be_visible()
    assert not reads
    with page.expect_response("**/api/v1/files/*/original") as event:
        trigger.press("Enter")
    expected = f"/api/v1/files/{model['asset_id']}/original"
    assert event.value.status == 200 and reads == [expected]
    assert hashlib.sha256(event.value.body()).hexdigest() == model["sha256"]
    stage[0] = "geometry"
    expect(canvas).to_be_visible()
    expect(canvas).to_be_focused()
    expect(view).to_contain_text(model["filename"])
    faces = (model["size_bytes"] - 84) // 50
    expect(view).to_contain_text(f"修订 {model['revision']} · {faces:,} 个三角面")
    assert view.evaluate("d => d.scrollWidth <= d.clientWidth && d.scrollHeight <= d.clientHeight + 1")
    first = surface(canvas)
    assert first[1] > 500 and first[2] > 8
    if shots:
        view.screenshot(path=shots / f"{engine}-{width}-overview.png")
    if width == 320:
        stage[0] = "landscape"
        page.set_viewport_size({"width": 568, "height": 320})
        assert view.evaluate(
            "d => d.scrollWidth <= d.clientWidth && d.scrollHeight <= d.clientHeight + 1"
        )
        expect(button(view, "复位")).to_be_in_viewport()
        assert surface(canvas)[1] > 500
        if shots:
            view.screenshot(path=shots / f"{engine}-568-landscape.png")
        page.set_viewport_size({"width": 320, "height": 844})
        assert surface(canvas) == first

    stage[0] = "rotate"
    assert rotated_surface(canvas)[0] != first[0]
    canvas.press("Home")
    assert surface(canvas) == first
    box = canvas.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 50, y - 30, steps=5)
    page.mouse.up()
    turned = surface(canvas)[0]
    assert turned != first[0]

    stage[0] = "zoom-and-pan"
    button(view, "平移").click()
    canvas.press("ArrowLeft")
    assert surface(canvas)[0] != turned
    button(view, "复位").click()
    expect(button(view, "平移")).to_have_attribute("aria-pressed", "false")
    assert surface(canvas) == first
    if width == 320:
        button(view, "放大").tap()
    else:
        button(view, "放大").click()
    expect(view.locator("output")).to_have_text("125%")
    assert surface(canvas)[1] > first[1]
    button(view, "缩小").click()
    expect(view.locator("output")).to_have_text("100%")
    assert surface(canvas) == first
    if engine == "chromium" and width == 320:
        stage[0] = "touch"
        device = page.context.new_cdp_session(page)

        def touch(event, points=()):
            device.send(
                "Input.dispatchTouchEvent",
                {
                    "type": "touch" + event,
                    "touchPoints": [{"x": px, "y": py, "id": i} for i, (px, py) in enumerate(points)],
                },
            )

        touch("Start", [(x, y)])
        touch("Move", [(x + 50, y - 35)])
        touch("End")
        assert surface(canvas)[0] != first[0]
        button(view, "复位").tap()
        touch("Start", [(x - 28, y), (x + 28, y)])
        touch("Move", [(x - 56, y), (x + 56, y)])
        touch("End")
        expect(view.locator("output")).to_have_text("200%")
        button(view, "复位").tap()
        assert surface(canvas) == first
        device.detach()
    page.mouse.move(x + box["width"] * 0.32, y + box["height"] * 0.2)
    page.mouse.wheel(0, -160)
    expect(view.locator("output")).not_to_have_text("100%")
    assert surface(canvas)[0] != first[0]
    if shots:
        view.screenshot(path=shots / f"{engine}-{width}-detail.png")

    stage[0] = "close"
    ref = canvas.element_handle()
    page.go_back()
    # The queued close event must dispose buffers, not just hide the dialog.
    expect(page.locator("dialog.structure")).to_have_count(0)
    expect(trigger).to_be_focused()
    assert ref.evaluate("c => c.width === 0 && c.height === 0 && !c.isConnected")
    assert reads == [expected]


def rejection_cases(page, server, reads, stage):
    trigger = button(page.locator(".results:visible"), "详情")
    detail = page.get_by_role("dialog", name="原件详情")
    show = button(detail, "预览结构")
    view = page.get_by_role("dialog", name="预览结构")

    def close():
        page.wait_for_function(
            "id => history.state?.panel === id", arg=detail.get_attribute("aria-labelledby")
        )
        page.go_back()
        expect(page.locator("dialog")).to_have_count(0)
        expect(trigger).to_be_focused()

    close()
    stage[0] = "no-fetch"
    for updates, note in (
        ({"availability": "unavailable"}, "暂不可用"),
        ({"collection": "private"}, "无法取得原件"),
        ({"links": {"original": "https://untrusted.invalid/x"}}, "无法取得原件"),
        ({"size_bytes": 8 * 1024 * 1024 + 1}, "超过 8 MiB"),
        ({"sha256": None}, "无法校验 SHA-256"),
        ({"size_bytes": 84}, "无法预览二进制 STL"),
    ):
        server.detail = asset(server.data, **updates)
        trigger.press("Enter")
        expect(detail).to_contain_text(note)
        expect(show).to_have_count(0)
        if "size_bytes" in updates:
            expect(button(detail, "下载")).to_be_visible()
        close()
    assert len(reads) == 1
    stage[0] = "largest-complete-file"
    server.data = largest_mesh()
    server.detail = asset(server.data)
    assert len(server.data) == 8388584
    trigger.press("Enter")
    show.press("Enter")
    expect(view).to_contain_text("167,770 个三角面")
    canvas = view.locator("canvas[data-ready]")
    expect(canvas).to_be_focused()
    first = surface(canvas)
    assert first[1] > 500 and rotated_surface(canvas)[0] != first[0]
    page.go_back()
    expect(show).to_be_focused()
    close()
    triangle = (0, 0, 0, 0, 2, 0, 0, 0, 2)
    for name, data, updates, error in (
        ("length", box(), {"size_bytes": 200}, "长度不符"),
        ("sha256", box(), {"sha256": "0" * 64}, "摘要不符"),
        ("ascii", b"solid demo\n" * 16, {}, "二进制 STL"),
        ("mismatch", box()[:-1], {}, "二进制 STL"),
        ("nonfinite", stl([(math.nan, *triangle[1:])]), {}, "二进制 STL"),
        ("degenerate", stl([(1,) * 9]), {}, "二进制 STL"),
        ("overlap", stl([triangle] * 1800), {}, "无法预览此结构"),
        ("revoked", box(), {}, "没有此操作权限"),
    ):
        stage[0] = name
        server.data = data
        server.detail = asset(data, **updates)
        server.status = 403 if name == "revoked" else 200
        trigger.press("Enter")
        show.press("Enter")
        expect(view).to_contain_text(error)
        expect(view.locator("canvas")).to_have_count(0)
        button(view, "返回详情").press("Enter")
        expect(show).to_be_focused()
        close()
    stage[0] = "in-flight"
    server.status = 0
    trigger.press("Enter")
    with page.expect_request("**/api/v1/files/*/original"):
        show.press("Enter")
    expect(view).to_contain_text("正在核对")
    page.keyboard.press("Escape")
    expect(show).to_be_focused()
    assert server.pending
    server.pending.fulfill(body=server.data)
    close()
    stage[0] = "without-web-crypto"
    page.evaluate("Object.defineProperty(crypto, 'subtle', {value: undefined})")
    before = len(reads)
    trigger.press("Enter")
    expect(detail).to_contain_text("无法校验 SHA-256")
    expect(show).to_have_count(0)
    expect(button(detail, "下载")).to_be_visible()
    expect(page.locator("canvas")).to_have_count(0)
    assert len(reads) == before
    close()


def run(browser, args, width, stage):
    origin = origin_for(args)
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width == 320 else 940},
        has_touch=width == 320,
        reduced_motion="reduce",
        locale="zh-CN",
        service_workers="block",
        accept_downloads=False,
    )
    blocked, reads = [], []
    page = context.new_page()
    page.on("download", lambda _: blocked.append("download"))
    page.on("pageerror", lambda _: blocked.append("page-error"))
    page.on(
        "request",
        lambda req: reads.append(urlsplit(req.url).path) if req.url.endswith("/original") else None,
    )
    page.set_default_timeout(10000)
    if args.live:
        context.route("**/*", lambda route: guard(route, origin, args.local_ui, blocked))
    else:
        server = Catalog(page)
    try:
        stage[0] = "login"
        page.goto(origin + "/#login")
        key = page.locator("#access-key")
        key.fill(Path(os.environ["KB_TOKEN_FILE"]).read_text().strip() if args.live else "offline")
        key.press("Enter")
        expect(page.locator("#work")).to_be_visible()
        expect(key).to_have_value("")
        assert "kb_session" not in page.evaluate("document.cookie")
        stage[0] = "search"
        button(page.locator("#sections"), "文件").click()
        query = page.get_by_role("searchbox", name="查找文件")
        name = "样件.STL"
        if args.live:
            name = "Cardputer-Adv.stl" if args.cardputer else "CoreS3.stl"
        query.fill(name)
        with page.expect_response("**/api/v1/search") as event:
            query.press("Enter")
        assert event.value.request.post_data_json["mode"] == "files"
        result = event.value.json()["files"]
        assert result["outcome"] == "found"
        (item,) = result["results"]
        assert item["filename"] == name
        stage[0] = "detail"
        with page.expect_response("**/api/v1/files/*") as event:
            button(page.locator(".results:visible"), "详情").press("Enter")
        model = event.value.json()
        assert model["asset_id"] == item["asset_id"] and model["filename"] == name
        if args.live:
            expected = (CARDPUTER, 6775684) if args.cardputer else (CORES3, 1930484)
            assert (model["sha256"], model["size_bytes"]) == expected
        exercise(page, model, reads, args.screenshots, stage)
        if args.live:
            page.go_back()
            expect(button(page.locator(".results:visible"), "详情")).to_be_focused()
        else:
            rejection_cases(page, server, reads, stage)
            assert not server.errors
        stage[0] = "logout"
        page.locator("#account").click()
        button(page, "退出登录").click()
        expect(page.locator("#login:visible, #guest-login:visible")).to_have_count(1)
        assert not blocked
        return {
            "engine": browser.browser_type.name,
            "version": browser.version,
            "width": width,
            "sha256": model["sha256"],
            "revision": model["revision"],
            "bytes": model["size_bytes"],
            "triangles": (model["size_bytes"] - 84) // 50,
            "downloads": 0,
        }
    finally:
        try:
            if args.live:
                discard_session(page, origin)
        finally:
            context.close()


def main(args):
    if not __debug__:
        raise RuntimeError("Assertions required")
    if args.screenshots:
        args.screenshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    reports = []
    with sync_playwright() as pw:
        defaults = (
            ("chromium",)
            if args.live and os.environ.get("KB_CA_FILE")
            else ("chromium", "firefox", "webkit")
        )
        for engine in args.browser or defaults:
            browser = getattr(pw, engine).launch(args=launch_args(engine) if args.live else [])
            try:
                for width in args.width or (320, 1440):
                    stage = ["setup"]
                    try:
                        reports.append(run(browser, args, width, stage))
                    except Exception as exc:
                        if args.live:
                            sys.exit(f"FAILED {engine}-{width} {stage[0]} ({type(exc).__name__})")
                        raise
            finally:
                browser.close()
    print(
        json.dumps(
            {"status": "passed", "live": args.live, "local_ui": args.local_ui, "runs": reports},
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="append", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--width", action="append", type=int, choices=(320, 1440))
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--local-ui", action="store_true")
    parser.add_argument("--cardputer", action="store_true")
    options = parser.parse_args()
    if options.local_ui and not options.live:
        parser.error("--local-ui requires --live")
    if options.cardputer and not options.live:
        parser.error("--cardputer requires --live")
    main(options)
