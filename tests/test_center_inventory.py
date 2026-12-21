"""Two synthetic pages, an in-memory HTTP/MCP peer and a simulated rate clock."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import httpx
import pytest

from benchmarks import check_center_inventory as inv

TARGET, OLDER = "a" * 40, "b" * 40
CURSOR = "untrusted_opaque_cursor"
HIDDEN = "do-not-echo-private-data"


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, interval):
        self.now += interval


class Peer:
    def __init__(self, root):
        self.root = root
        self.clock = Clock()
        self.calls = []
        self.rows = []
        self.change = lambda *args: None
        self.original_data = {}
        self.raw = [
            "# Demo first\r\n\r\nChoose one 模式.\rThen test it.\n".encode("utf-8-sig"),
            b"# Demo second\n\nKeys are [REDACTED] on every copy.\n",
        ]
        self.text = [
            "# Demo first\n\nChoose one 模式.\nThen test it.\n",
            "# Demo second\n\nKeys are [REDACTED] on every copy.\n",
        ]
        pages = []
        for n, path in enumerate(("en/guide/demo.md", "ja/guide/sample.md")):
            data = self.raw[n]
            file = root / "pages" / path
            file.parent.mkdir(parents=True)
            file.write_bytes(data)
            page = {
                "path": path,
                "title": ("Demo first", "Demo second")[n],
                "locale": path[:2],
                "family": "guide",
                "role": "guide",
                "sha256": hashlib.sha256(data).hexdigest(),
                "source_url": "https://docs.m5stack.com/" + path[:-3],
            }
            pages.append(page)
            row = {
                **page,
                "collection": "docs-center",
                "source": "docs-center",
                "source_rev": (TARGET, OLDER)[n],
                "path_in_repo": "static/" + path,
                "kind": "document",
                "availability": "available",
                "parse_status": "ready",
                "current_revision": n + 1,
                "revision": n + 1,
                "asset_id": f"asset{n}",
                "doc_id": f"doc{n}",
                "size_bytes": len(data),
                "links": {"original": f"/api/v1/files/asset{n}/original"},
            }
            if n:
                page["original_sha256"] = "c" * 64
                row["redacted"] = True
                del row["source_url"]
            self.rows.append(row)
        manifest = {
            "format": "center-v1",
            "target": TARGET,
            "parents": ["d" * 40],
            "pages": pages,
            "skipped": {},
            "catalog_sha256": {lang: "e" * 64 for lang in ("en", "ja", "zh_CN")},
        }
        (root / "center.json").write_text(json.dumps(manifest))
        pairs = [(page["path"], page["sha256"]) for page in pages]
        self.summary = {
            "source_rev": TARGET,
            "collection": "docs-center",
            "indexed": 2,
            "redacted": 1,
            "total": 2,
            "coverage_sha256": hashlib.sha256(
                json.dumps(pairs, separators=(",", ":")).encode()
            ).hexdigest(),
            "facets": {"locale": {"en": 1, "ja": 1}, "family": {"guide": 2}, "role": {"guide": 2}},
            "catalog_generation": 4,
            "index_generation": 5,
        }

    def reply(self, request):
        self.calls.append((self.clock.now, request.url.path))
        path = request.url.path
        rpc = path == "/mcp"
        if path == "/api/v1/me":
            name, args = "me", {}
        elif rpc:
            assert request.method == "POST"
            envelope = json.loads(request.content)
            assert envelope["method"] == "tools/call"
            name = envelope["params"]["name"]
            args = envelope["params"]["arguments"]
        elif path == "/api/v1/center":
            assert request.method == "GET"
            name, args = "docs_center", {}
        elif path == "/api/v1/files/search":
            assert request.method == "POST"
            name, args = "find_files", json.loads(request.content)
        elif path.endswith("/original"):
            assert request.method == "GET"
            i = int(path.split("/")[-2][-1])
            assert path == self.rows[i]["links"]["original"]
            return httpx.Response(
                200,
                headers={
                    "Content-Length": str(len(self.raw[i])),
                    "X-Content-SHA256": self.rows[i]["sha256"],
                },
                stream=httpx.ByteStream(self.original_data.get(i, self.raw[i])),
            )
        else:
            assert request.method == "GET"
            name = "read"
            parts = path.split("/")
            args = {
                "doc_id": parts[4],
                "revision": int(parts[6]),
                "asset_id": request.url.params["asset_id"],
            }
            args.update({k: int(request.url.params[k]) for k in ("offset", "limit")})
            assert path == f"/api/v1/docs/{args['doc_id']}/revisions/{args['revision']}/text"

        if name == "me":
            body = {
                "id": "lan-reader",
                "guest": True,
                "name": "公司内网",
                "scopes": ["files.read", "search", "text.read"],
            }
        elif name == "docs_center":
            assert args == {}
            body = deepcopy(self.summary)
        elif name == "find_files":
            i = int("cursor" in args)
            query = {
                "collections": ["docs-center"],
                "selection": "list",
                "filters": {"kind": "document"},
                "limit": 1,
            }
            if i:
                query["cursor"] = CURSOR
            assert args == query
            body = {
                "outcome": "found",
                "total": 2,
                "catalog_generation": 4,
                "results": [deepcopy(self.rows[i])],
                "next_cursor": None if i else CURSOR,
            }
        else:
            assert name == "read"
            i = int(args["doc_id"][-1])
            offset = args["offset"]
            assert args == {
                "doc_id": f"doc{i}",
                "revision": i + 1,
                "asset_id": f"asset{i}",
                "offset": offset,
                "limit": 13,
            }
            text = self.text[i]
            part = text[offset : offset + 13]
            start = text[:offset].count("\n") + 1
            stop = offset + len(part)
            cite = deepcopy(self.rows[i])
            cite["path"] = cite.pop("path_in_repo")
            cite.update(line_start=start, line_end=start + part[:-1].count("\n"))
            body = {
                "text": part,
                "limit": 13,
                "offset": offset,
                "total": len(text),
                "next_offset": stop if stop < len(text) else None,
                "citation": cite,
            }
        self.change(name, rpc, body)
        if rpc:
            body = {
                "jsonrpc": "2.0",
                "id": envelope["id"],
                "result": {"isError": False, "structuredContent": body},
            }
        return httpx.Response(200, json=body)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.reply), base_url="https://invalid.test")

    def run(self, *, lan=False, originals=False):
        with self.client() as http:
            result = inv.inspect_center(http, self.root, lan_readonly=lan, originals=originals, qps=50)
            assert not http.event_hooks["request"]
        for sensitive in (
            HIDDEN,
            "Demo first",
            "en/guide/demo.md",
            str(self.root),
            CURSOR,
            "asset0",
            OLDER,
        ):
            assert sensitive not in json.dumps(result)
        return result


@pytest.fixture
def peer(tmp_path, monkeypatch):
    service = Peer(tmp_path)
    monkeypatch.setattr(inv, "BATCH", 1)
    monkeypatch.setattr(inv, "CHUNK", 13)
    monkeypatch.setattr(inv, "time", service.clock)
    return service


@pytest.mark.parametrize("lan, originals", [(True, True), (False, False)])
def test_whole_snapshot_and_pagination(peer, lan, originals):
    result = peer.run(lan=lan, originals=originals)
    assert result["status"] == "pass", result
    pairs = sum((len(text) + 12) // 13 for text in peer.text)
    expected_calls = int(lan) + 2 * (2 + 2 + pairs) + 2 * int(originals)
    assert result["counts"] == {
        "files": 2,
        "overview_pairs": 2,
        "find_pairs": 2,
        "expected": 2,
        "pages_at_target": 1,
        "pages_other_revision": 1,
        "redacted": 1,
        "pages_read": 2,
        "read_pairs": pairs,
        "characters": sum(map(len, peer.text)),
        "raw_bytes": sum(map(len, peer.raw)),
        "originals_checked": 2 * int(originals),
        "requests": expected_calls,
    }
    assert len(peer.calls) == expected_calls
    assert [at for at, _ in peer.calls] == pytest.approx([n / 50 for n in range(expected_calls)])


@pytest.mark.parametrize(
    "delta",
    [
        {"source_rev": OLDER},
        {"coverage_sha256": "f" * 64},
        {"indexed": 1},
        {"redacted": 0},
        {"facets": {"locale": {"en": 2}, "role": {"guide": 2}, "family": {"guide": 2}}},
    ],
)
def test_bad_publication_stops_before_catalog(peer, delta):
    peer.summary.update(delta)
    result = peer.run()
    assert result["status"] == "fail" and result["stage"] == "center"
    assert len(peer.calls) == 2


@pytest.mark.parametrize(
    "delta",
    [
        {"title": HIDDEN},
        {"locale": "en"},
        {"family": "other"},
        {"role": "service"},
        {"sha256": "a" * 64},
        {"path_in_repo": "wrong"},
        {"path": "en/guide/demo.md"},
        {"doc_id": "doc0"},
        {"asset_id": "asset0"},
        {"current_revision": 3},
        {"source_rev": HIDDEN},
        {"source_url": "https://invalid.test/" + HIDDEN},
        {"redacted": False},
        {"original_sha256": "c" * 64},
        {"availability": "unavailable"},
        {"links": {"original": "https://invalid.test/" + HIDDEN}},
    ],
)
def test_reject_file_mismatch_or_redaction_leak(peer, delta):
    peer.rows[1].update(delta)
    result = peer.run(originals=True)
    assert result["status"] == "fail" and result["stage"] == "catalog"
    assert len(peer.calls) == 6


@pytest.mark.parametrize("fault", ["missing", "repeat", "generation", "degraded", "mcp"])
def test_partial_or_inconsistent_cursor_runs_are_failures(peer, fault):
    def change(name, rpc, data):
        if name != "find_files":
            return
        if fault == "missing":
            data["next_cursor"] = None
        elif fault == "repeat":
            data["next_cursor"] = CURSOR
        elif fault == "generation":
            data["catalog_generation"] += 1
        elif fault == "degraded":
            data["degraded"] = True
        elif rpc:
            data["results"][0]["title"] = HIDDEN

    peer.change = change
    result = peer.run()
    assert result["status"] == "fail" and result["stage"] == "catalog"
    assert result["counts"]["requests"] <= 6
    if fault == "mcp":
        assert result["error"] == "http_mcp_disagree"


@pytest.mark.parametrize(
    "fault",
    [
        "offset",
        "next_offset",
        "total",
        "limit",
        "text",
        "path",
        "line_start",
        "line_end",
        "asset_id",
        "doc_id",
        "source_rev",
        "revision",
        "sha256",
        "redacted",
        "mcp",
    ],
)
def test_read_is_pinned_through_the_last_character(peer, fault):
    def change(name, rpc, data):
        if name != "read" or data["citation"]["doc_id"] != "doc1" or data["next_offset"] is not None:
            return
        if fault == "mcp":
            if rpc:
                data["text"] = HIDDEN
        elif fault in data:
            data[fault] = HIDDEN
        else:
            data["citation"][fault] = {"source_rev": TARGET, "revision": 1, "redacted": False}.get(
                fault, HIDDEN
            )

    peer.change = change
    result = peer.run()
    assert result["status"] == "fail" and result["stage"] == "read"
    assert result["counts"]["pages_read"] == 1
    if fault == "mcp":
        assert result["error"] == "http_mcp_disagree"


@pytest.mark.parametrize("payload", [b"short", b"extra" * 99, None])
def test_stream_detects_truncation_excess_and_same_size_corruption(peer, payload):
    peer.original_data[1] = payload if payload is not None else b"x" * len(peer.raw[1])
    result = peer.run(originals=True)
    assert result["status"] == "fail" and result["stage"] == "original"
    assert result["counts"]["originals_checked"] == 1


def test_unchanged_snapshot_with_generation_change_fails_at_final_check(peer):
    def change(name, rpc, data):
        if name == "docs_center" and len(peer.calls) > 2:
            data["index_generation"] += 1

    peer.change = change
    result = peer.run()
    assert result["status"] == "fail" and result["stage"] == "recheck"
    assert result["error"] == "publication_changed"


def test_verify_source_before_read_and_reject_local_tampering(peer):
    (peer.root / "pages" / peer.rows[0]["path"]).write_text(HIDDEN)
    result = peer.run()
    assert result["status"] == "fail" and result["stage"] == "source"
    assert len(peer.calls) == 6


def test_wrong_guest_never_contacts_the_directory(peer):
    def change(name, rpc, data):
        assert name == "me"
        data["scopes"].append("write")

    peer.change = change
    result = peer.run(lan=True)
    assert result["status"] == "fail" and result["stage"] == "identity"
    assert peer.calls == [(0.0, "/api/v1/me")]


def test_text_scope_denial_stops_and_hides_body(peer, monkeypatch, capsys):
    def deny(request):
        if request.url.path.endswith("/text"):
            return httpx.Response(403, text=HIDDEN)
        return peer.reply(request)

    def fake_client(*, lan_readonly):
        assert not lan_readonly
        return httpx.Client(transport=httpx.MockTransport(deny), base_url="https://invalid.test")

    monkeypatch.setattr(inv, "client", fake_client)
    assert inv.main(["--snapshot", str(peer.root), "--originals"]) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["stage"] == "read" and result["http_status"] == 403
    assert result["counts"]["originals_checked"] == 0 and result["counts"]["requests"] == 7
    assert not captured.err and HIDDEN not in captured.out


@pytest.mark.parametrize("rate", ["0", "-1", "nan", "inf"])
def test_invalid_request_budget_stops_before_creating_client(peer, monkeypatch, rate):
    monkeypatch.setattr(inv, "client", lambda **kw: pytest.fail("unexpected client"))
    with pytest.raises(SystemExit) as exc:
        inv.main(["--snapshot", str(peer.root), "--qps", rate])
    assert exc.value.code == 2


@pytest.mark.parametrize("lan", [False, True])
def test_cli_uses_real_client_configuration_over_synthetic_transport(peer, monkeypatch, capsys, lan):
    token = peer.root / "synthetic-key"
    token.write_text(HIDDEN)
    monkeypatch.setenv("BASE_URL", "https://invalid.test")
    monkeypatch.setenv("KB_TOKEN_FILE", str(token))
    monkeypatch.delenv("KB_CA_FILE", raising=False)
    real_client = httpx.Client

    def handler(request):
        assert request.headers.get("Authorization") == (None if lan else "Bearer " + HIDDEN)
        if lan:
            assert "Cookie" not in request.headers
        response = peer.reply(request)
        response.headers["set-cookie"] = "session=" + HIDDEN + "; Path=/"
        return response

    def isolated(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        assert kwargs["verify"].check_hostname
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", isolated)
    args = ["--snapshot", str(peer.root), "--qps", "25"]
    if lan:
        args.append("--lan-readonly")
    assert inv.main(args) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "pass" and HIDDEN not in captured.out
    assert not captured.err
    assert [t for t, _ in peer.calls] == pytest.approx([n / 25 for n in range(len(peer.calls))])
