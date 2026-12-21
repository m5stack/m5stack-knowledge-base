"""Verify only disposable Git commits and a mock transport. Never use an operator's portal."""

import json
import logging
import socket
from urllib.parse import quote

import httpx
import pytest

from ops import portal_source, portal_sync
from ops import portal_verify as verify
from tests.test_portal_source import commit, repository

ORIGIN = "https://portal.example.invalid:8443/"
PAGE = "指南/07. 安装 +&.md"
BODY = "\ufeff# 安装\r\n\r\npassword=synthetic-value\r\n"
HTML = {"Content-Type": "text/html; charset=UTF-8"}


class Portal:
    def __init__(self, tmp_path):
        self.docs = repository(tmp_path)
        self.pages = {PAGE: BODY}
        self.target = commit(self.docs, self.pages)
        self.seen = []
        self.reply = self.normal

    def normal(self, request):
        if request.url.path == "/api/files":
            return httpx.Response(
                200,
                json=[{"path": path, "url": "https://other.invalid"} for path in reversed(self.pages)],
                headers={"Set-Cookie": "session=untrusted; Path=/"},
            )
        if request.url.path == "/api/content":
            assert list(request.url.params.keys()) == ["path"]
            return httpx.Response(200, json={"content": self.pages[request.url.params["path"]]})
        assert request.url.path.removeprefix("/docs/") in self.pages
        return httpx.Response(200, headers=HTML, text="<main>Example</main>")

    def handle(self, request):
        self.seen.append(request)
        assert request.method == "GET" and not request.content
        assert request.headers["accept-encoding"] == "identity"
        assert not {"cookie", "authorization", "proxy-authorization"} & set(request.headers)
        assert self.target not in str(request.url) and "synthetic-value" not in str(request.url)
        return self.reply(request)

    def invoke(self, capsys, code):
        assert verify.main(["--docs", str(self.docs), "--target", self.target]) == code
        output = capsys.readouterr()
        assert not output.err
        assert all(
            value not in output.out
            for value in (str(self.docs), self.target, ".md", "synthetic-value", "invalid", "untrusted")
        )
        return json.loads(output.out)


@pytest.fixture
def portal(tmp_path, monkeypatch):
    site = Portal(tmp_path)
    real = httpx.Client

    def client(**kwargs):
        assert kwargs["trust_env"] is kwargs["follow_redirects"] is False
        assert kwargs.get("verify", True) is True and not kwargs.get("proxy")
        assert 0 < kwargs["timeout"] <= 10
        return real(transport=httpx.MockTransport(site.handle), **kwargs)

    def no_dns(*args, **kwargs):
        pytest.fail("Unexpected DNS lookup")

    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    monkeypatch.setenv("KB_PORTAL_ORIGIN", ORIGIN)
    monkeypatch.setenv("KB_TOKEN_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    return site


def test_anonymous_raw_bytes_at_pinned_commit_and_direct_routes(portal, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    extra = "# Another page\n"
    portal.target = commit(portal.docs, {"Upper.MD": extra, "image.svg": "not served"})
    portal.pages["Upper.MD"] = extra
    commit(portal.docs, {PAGE: None, "newer.md": "# Newer"})
    (portal.docs / "doc/Upper.MD").write_text("uncommitted")
    assert portal.invoke(capsys, 0) == {
        "ok": True,
        "files": 2,
        "served": 2,
        "inventory_match": True,
        "identical": 2,
        "matched_routes": 2,
        "bytes": len((BODY + extra).encode()),
    }
    assert all(str(r.url).startswith(ORIGIN) for r in portal.seen)
    assert [r.url.path for r in portal.seen] == [
        "/api/files",
        "/api/content",
        "/docs/Upper.MD",
        "/api/content",
        "/docs/" + PAGE,
        "/api/files",
    ]
    assert portal.seen[4].url.raw_path == ("/docs/" + quote(PAGE)).encode()
    assert portal.seen[3].url.params["path"] == PAGE
    assert not caplog.records and logging.getLogger().isEnabledFor(logging.DEBUG)


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8001/", "http://[::1]", "http://10.0.0.1"])
def test_http_literals_need_no_dns(portal, monkeypatch, capsys, origin):
    monkeypatch.setenv("KB_PORTAL_ORIGIN", origin)
    assert portal.invoke(capsys, 0)["ok"]
    assert all(str(r.url).startswith(origin.rstrip("/") + "/") for r in portal.seen)


@pytest.mark.parametrize("addresses", [["10.0.0.1"], ["::1"], ["fd00::1"], ["127.0.0.1", "192.0.2.4"]])
def test_http_resolves_once_and_only_connects_to_lan(portal, monkeypatch, capsys, addresses):
    resolved = []

    def resolve(host, port, *, type):
        resolved.append((host, port, type))
        return [(None, None, None, None, (ip, port)) for ip in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setenv("KB_PORTAL_ORIGIN", "http://portal.example.invalid:8123")
    if len(addresses) > 1:
        assert portal.invoke(capsys, 2) == {"error": "portal_origin_failed"}
        assert not portal.seen
    else:
        assert portal.invoke(capsys, 0)["ok"]
        assert all(r.url.host == addresses[0] and r.url.port == 8123 for r in portal.seen)
        assert all(r.headers["host"] == "portal.example.invalid:8123" for r in portal.seen)
    assert resolved == [("portal.example.invalid", 8123, socket.SOCK_STREAM)]


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "",
        "//host",
        "ftp://host",
        "https://user@host",
        "https://x:y@host",
        "https://host/path",
        "https://host//",
        "https://host?x",
        "https://host#",
        "https://host%2F",
        "https://host\\evil",
        "https://host:0",
        "https://host:65536",
        "https://[::1]other",
        "https://[::]",
        "https://host\n",
        "https://127.0.0.999",
        "http://169.254.1.1",
        "http://192.0.2.1",
        "http://[2001:db8::1]",
        "https://bad..host",
    ],
)
def test_bad_or_missing_origin_never_contacts_a_site(portal, monkeypatch, capsys, origin):
    if origin is None:
        monkeypatch.delenv("KB_PORTAL_ORIGIN")
    else:
        monkeypatch.setenv("KB_PORTAL_ORIGIN", origin)
    assert portal.invoke(capsys, 2) == {"error": "portal_origin_failed"}
    assert not portal.seen


@pytest.mark.parametrize("mode", ["head", "short", "empty", "link", "opaque", "traversal", "private"])
def test_reject_source_before_contact(portal, capsys, mode):
    if mode == "head":
        portal.target = "HEAD"
    elif mode == "short":
        portal.target = portal.target[:10]
    elif mode == "empty":
        portal.target = commit(portal.docs, {PAGE: None})
    elif mode == "link":
        (portal.docs / "doc/link.md").symlink_to(PAGE)
        portal.target = commit(portal.docs, {})
    else:
        path = {"opaque": "a" * 40 + ".md", "traversal": "%2e%2e.md", "private": "password=abc.md"}[
            mode
        ]
        portal.target = commit(portal.docs, {path: "# Unsafe"})
    assert portal.invoke(capsys, 2) == {"error": "portal_source_failed"}
    assert not portal.seen


@pytest.mark.parametrize(
    "paths", [[], [PAGE, PAGE], [PAGE, "extra.md"], ["../a.md"], ["//other.invalid"]]
)
def test_inventory_mismatch_never_queries_a_page(portal, capsys, paths):
    portal.reply = lambda _: httpx.Response(200, json=[{"path": path} for path in paths])
    result = portal.invoke(capsys, 1)
    assert not result["ok"] and not result["inventory_match"]
    assert result["served"] == len(paths) and result["identical"] == result["matched_routes"] == 0
    assert [r.url.path for r in portal.seen] == ["/api/files"]


def test_reject_changed_git_path_before_sending_it(portal, monkeypatch, capsys):
    trees = iter([[(PAGE, BODY.encode())], [("another.md", BODY.encode())]])
    monkeypatch.setattr(portal_source, "_tree", lambda *args: next(trees))
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
    assert [r.url.path for r in portal.seen] == ["/api/files"]


def test_detect_withdrawal_during_verification(portal, capsys):
    portal.reply = lambda r: httpx.Response(200, json=[]) if len(portal.seen) > 3 else portal.normal(r)
    result = portal.invoke(capsys, 1)
    assert not result["inventory_match"] and result["identical"] == 1 and not result["ok"]


@pytest.mark.parametrize(
    "body", [BODY.removeprefix("\ufeff"), BODY.replace("\r", ""), BODY.rstrip(), "# 其他"]
)
def test_exact_unmodified_utf8_content_required(portal, capsys, body):
    portal.pages[PAGE] = body
    result = portal.invoke(capsys, 1)
    assert result["identical"] == 0 and result["matched_routes"] == 1 and not result["ok"]


@pytest.mark.parametrize(
    "status,headers,body",
    [
        (200, {"Content-Type": "text/htmlish"}, "body"),
        (200, [("Content-Type", "text/html; charset=UTF-8"), ("Content-Type", "text/plain")], "body"),
        (200, HTML, " "),
        (404, HTML, "missing"),
        (302, {"Location": "https://other.invalid/"}, ""),
        (301, {"Location": "/docs/elsewhere.md"}, ""),
    ],
)
def test_route_must_be_direct_nonempty_html(portal, capsys, status, headers, body):
    def reply(request):
        if request.url.path.startswith("/docs/"):
            return httpx.Response(status, headers=headers, text=body)
        return portal.normal(request)

    portal.reply = reply
    result = portal.invoke(capsys, 1)
    assert result["identical"] == 1 and result["matched_routes"] == 0 and not result["ok"]
    assert len(portal.seen) == 4 and all(str(r.url).startswith(ORIGIN) for r in portal.seen)


@pytest.mark.parametrize(
    "endpoint,response",
    [
        ("/api/files", httpx.Response(307, headers={"Location": "https://other.invalid/"})),
        ("/api/files", httpx.Response(200, json={"path": PAGE})),
        ("/api/files", httpx.Response(200, json=[{"path": 1}])),
        ("/api/files", httpx.Response(200, text="[]")),
        ("/api/content", httpx.Response(401, json={"detail": "synthetic-value"})),
        ("/api/content", httpx.Response(200, json={"content": None})),
        ("/api/content", httpx.Response(200, json={"content": "x" * 70000})),
        ("/api/content", httpx.Response(200, json={}, headers={"Content-Length": "1"})),
        ("/api/content", httpx.Response(200, json={}, headers={"Content-Encoding": "unknown"})),
        (
            "/api/content",
            httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                content=b'{"content":"x","content":"y"}',
            ),
        ),
        (
            "/api/content",
            httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                content=b'{"content":"synthetic-value"',
            ),
        ),
    ],
)
def test_reject_redirect_malformed_or_oversized_api(portal, capsys, endpoint, response):
    portal.reply = lambda r: response if r.url.path == endpoint else portal.normal(r)
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
    assert len(portal.seen) == (1 if endpoint == "/api/files" else 2)


@pytest.mark.parametrize("declared", [True, False])
def test_bounded_reads_close_the_stream_before_more_data(portal, monkeypatch, capsys, declared):
    class Chunks(httpx.SyncByteStream):
        closed = False

        def __iter__(self):
            if not declared:
                yield b"1234"
                yield b"5"
            pytest.fail("Read past size bound")

        def close(self):
            self.closed = True

    monkeypatch.setattr(verify, "_INDEX_LIMIT", 4)
    chunks = Chunks()
    headers = {"Content-Type": "application/json"}
    if declared:
        headers["Content-Length"] = "5"
    portal.reply = lambda _: httpx.Response(200, stream=chunks, headers=headers)
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
    assert chunks.closed


def test_html_is_bounded_too(portal, monkeypatch, capsys):
    monkeypatch.setattr(verify, "MAX_TEXT", 4)
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
    assert len(portal.seen) == 3


def test_transport_error_and_arguments_do_not_echo_private_values(portal, capsys):
    def fail(request):
        raise httpx.ReadTimeout("synthetic-value " + str(request.url))

    portal.reply = fail
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
    with pytest.raises(SystemExit) as raised:
        verify.main(["--origin", ORIGIN, "--synthetic-value"])
    assert raised.value.code == 2
    assert capsys.readouterr().err == "Use --help to check arguments.\n"


def test_prepare_stays_offline_and_screens_a_copy(portal, tmp_path, capsys):
    bundle = tmp_path / "candidate"
    assert portal_sync.main(["prepare", str(bundle), str(portal.docs), portal.target]) == 0
    assert json.loads(capsys.readouterr().out)["screened"] == 1 and not portal.seen
    assert b"synthetic-value" not in (bundle / "pages" / PAGE).read_bytes()
    assert (portal.docs / "doc" / PAGE).read_bytes() == BODY.encode()
    assert portal_source.load_bundle(bundle).target == portal.target


CATALOG = (
    f"\ufeffexport const topics = [['Group','icon',[['demo','{PAGE}','Demo']]]];\r\n"
    "export const tools = []; export const tasks = [];\r\n"
).encode()
JS = {"Content-Type": "text/javascript; charset=utf-8"}


def install_catalog(portal, content=CATALOG):
    file = portal.docs / "public/catalog.js"
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(content)
    portal.target = commit(portal.docs, {})
    return file


def serve_catalog(portal, response):
    def reply(request):
        if request.url.path == "/catalog.js":
            assert not request.url.query and str(request.url) == ORIGIN + "catalog.js"
            return response
        return portal.normal(request)

    portal.reply = reply


@pytest.mark.parametrize("mime", ["text/javascript; charset=utf-8", "Application/JavaScript"])
def test_pinned_catalog_is_compared_without_executing_it(portal, capsys, mime):
    file = install_catalog(portal)
    file.write_bytes(b"uncommitted")
    serve_catalog(portal, httpx.Response(200, headers={"Content-Type": mime}, content=CATALOG))
    result = portal.invoke(capsys, 0)
    assert result["ok"] and result["catalog_match"] is True
    assert result["bytes"] == len(BODY.encode()) and result["files"] == 1
    assert [r.url.path for r in portal.seen] == [
        "/api/files",
        "/api/content",
        "/docs/" + PAGE,
        "/catalog.js",
        "/api/files",
    ]


def test_navigation_only_release_detects_old_label_with_identical_pages(portal, capsys):
    install_catalog(portal)
    install_catalog(portal, CATALOG.replace(b"Demo", b"Next"))
    serve_catalog(portal, httpx.Response(200, headers=JS, content=CATALOG))
    result = portal.invoke(capsys, 1)
    assert not result["ok"] and result["catalog_match"] is False
    assert result["inventory_match"] and result["identical"] == result["matched_routes"] == 1
    assert "Demo" not in str(result) and "Next" not in str(result)


@pytest.mark.parametrize(
    "status,headers,body",
    [
        (200, JS, CATALOG.removeprefix(b"\xef\xbb\xbf")),
        (200, JS, CATALOG.replace(b"\r\n", b"\n")),
        (200, HTML, CATALOG),
        (200, {"Content-Type": "text/javascriptx"}, CATALOG),
        (200, [("Content-Type", "text/javascript"), ("Content-Type", "text/javascript")], CATALOG),
        (302, {"Location": "https://other.invalid/"}, b""),
        (404, JS, b""),
    ],
)
def test_catalog_must_be_exact_direct_javascript(portal, capsys, status, headers, body):
    install_catalog(portal)
    serve_catalog(portal, httpx.Response(status, headers=headers, content=body))
    result = portal.invoke(capsys, 1)
    assert result["catalog_match"] is False and not result["ok"]
    assert all(str(r.url).startswith(ORIGIN) for r in portal.seen)


def test_catalog_is_not_requested_for_unmatched_inventory(portal, capsys):
    install_catalog(portal)
    portal.reply = lambda _: httpx.Response(200, json=[])
    result = portal.invoke(capsys, 1)
    assert not result["inventory_match"] and result["catalog_match"] is None
    assert [r.url.path for r in portal.seen] == ["/api/files"]


@pytest.mark.parametrize("content", [None, b"\xff", b"\xef\xbb\xbf\n", b"a" * (256 * 1024 + 1)])
def test_invalid_pinned_catalog_stops_before_contact(portal, capsys, content):
    if content is None:
        file = portal.docs / "public/catalog.js"
        file.parent.mkdir()
        file.symlink_to("../doc/" + PAGE)
        portal.target = commit(portal.docs, {})
    else:
        install_catalog(portal, content)
    assert portal.invoke(capsys, 2) == {"error": "portal_source_failed"}
    assert not portal.seen


def test_catalog_stream_is_bounded_without_content_length(portal, capsys):
    install_catalog(portal)
    stream = httpx.ByteStream(b"x" * (256 * 1024 + 1))
    serve_catalog(portal, httpx.Response(200, headers=JS, stream=stream))
    assert portal.invoke(capsys, 2) == {"error": "portal_response_failed"}
