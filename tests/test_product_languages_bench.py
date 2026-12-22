"""Anonymous delivery checks against a tiny, deterministic HTTP/MCP fixture."""

import json
from collections import Counter

import httpx
import pytest

from benchmarks import check_product_languages as check
from kb.client.fetch_original import _anonymous
from ops import product_language_source as language

TARGET = "a" * 40
PRIOR = "b" * 40
URL = "https://reader.invalid"
PATH = "unit/Fixture.md"
COLLECTION = language.COLLECTION
ECHO = "PRIVATE_FIXTURE_TEXT"


class Service:
    def __init__(self, folder):
        self.folder = folder
        self.calls = Counter()
        self.fault = ""
        self.raw = {}
        self.rows = {}
        pages = []
        for i, locale in enumerate(("en", "ja")):
            path = f"{locale}/{PATH}"
            if locale == "en":
                extra = ECHO + " " + "0123456789" * (check.CHUNK // 10 + 2)
            else:
                extra = "本体のラベルで詳しい安全手順を確認してから電源を入れてください。\n\npwd: [REDACTED]"
            text = '# Fixture\n\n<span class="product-sku">SKU:Q1</span>\n\n' + extra + "\n"
            raw = b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode()
            file = folder / "pages" / path
            file.parent.mkdir(parents=True)
            file.write_bytes(raw)
            p = language.Page(
                path=path,
                locale=locale,
                title="Fixture",
                sku="Q1",
                product="Fixture",
                series="Series",
                aliases=[],
                localized_name="Fixture",
                zh_sha256="d" * 64,
                zh_sku="Q1",
                sha256=check.digest(raw),
                original_sha256="c" * 64 if i else None,
                shared_sku=False,
                firmware_links=[],
                notices=["redacted"] if i else [],
                source_url=f"https://docs.m5stack.com/{locale}/unit/Fixture",
            )
            pages.append(p)
            aid = f"asset{i}"
            self.raw[aid] = raw
            self.rows[path] = {
                "path": path,
                "path_in_repo": "static/" + path,
                "filename": "Fixture.md",
                "collection": COLLECTION,
                "repo": "nuxt-m5-docs",
                "source_rev": PRIOR if i else TARGET,
                "source": COLLECTION,
                "asset_id": aid,
                "doc_id": f"doc{i}",
                "revision": 1,
                "current_revision": 1,
                "sha256": p.sha256,
                "size_bytes": len(raw),
                "availability": "available",
                "parse_status": "ready",
                "product": p.product,
                "sku": p.sku,
                "title": p.title,
                "series": p.series,
                "locale": locale,
                "role": p.role,
                "kind": "document",
                "ext": "md",
                "family": p.family,
                "review_required": True,
                "aliases": [],
                "related_products": [],
                "links": {"original": f"/api/v1/files/{aid}/original"},
                **(
                    {"redacted": True, "language_notices": p.notices}
                    if i
                    else {"source_url": p.source_url}
                ),
            }
        bundle = language.Bundle(
            format="product-languages-v1",
            target=TARGET,
            parents=[PRIOR],
            catalog_sha256={k: "1" * 64 for k in language.CATALOGS},
            pages=pages,
            skipped={},
        )
        raw = check.canonical(bundle.model_dump()) + b"\n"
        self.pin = check.digest(raw)
        (folder / language.MANIFEST).write_bytes(raw)
        self.overview = {
            "collection": COLLECTION,
            "source_rev": TARGET,
            "index_generation": 12,
            "catalog_generation": 11,
            "coverage_sha256": check.digest(check.canonical([(p.path, p.sha256) for p in pages])),
            "total": 2,
            "indexed": 2,
            "held_for_review": 0,
            "with_notices": 1,
            "redacted": 1,
            "facets": {
                "family": {"product": 2},
                "role": {"product_reference": 2},
                "locale": {"en": 1, "ja": 1},
                "series": {"Series": 2},
            },
        }

    def open(self, *, lan_readonly=True):
        assert lan_readonly is True
        return httpx.Client(
            base_url=URL,
            transport=httpx.MockTransport(self.dispatch),
            event_hooks={"request": [_anonymous]},
        )

    def dispatch(self, r):
        assert r.url.host == "reader.invalid" and not {"authorization", "cookie"} & set(r.headers)
        path = r.url.path
        mcp = path == "/mcp"
        if path == "/api/v1/me":
            self.calls["identity"] += 1
            actor = {
                "guest": self.fault != "admin",
                "id": "lan-reader",
                "name": "公司内网",
                "scopes": ["files.read", "search", "text.read"],
            }
            return httpx.Response(200, json=actor, headers={"Set-Cookie": "drop=never_forward; Path=/"})
        if mcp:
            call = json.loads(r.content)
            assert call["method"] == "tools/call"
            tool = call["params"]["name"]
            args = call["params"]["arguments"]
        elif path == "/api/v1/search":
            tool, args = "search", json.loads(r.content)
        elif path == check.FILES:
            tool, args = "list_files", dict(r.url.params)
        elif path.endswith("/original"):
            aid = path.split("/")[-2]
            raw = self.raw[aid]
            sha = check.digest(raw)
            if self.fault == "http_denied":
                return httpx.Response(403, json={"detail": ECHO})
            if self.fault == "bytes":
                raw = b"X" + raw[1:]
            if self.fault == "redirect":
                return httpx.Response(302, headers={"Location": "https://other.invalid"})
            headers = {"X-Content-SHA256": sha, "Content-Length": str(len(raw)), "ETag": f'"{sha}"'}
            return httpx.Response(200, stream=httpx.ByteStream(raw), headers=headers)
        elif path.startswith(check.FILES + "/"):
            tool, args = "get_original_file", {"asset_id": path.rsplit("/", 1)[1]}
        else:
            assert path.startswith("/api/v1/docs/") and path.endswith("/revisions/1/text")
            tool, args = "read", dict(r.url.params)
        action = args["mode"] if tool == "search" else tool
        self.calls[(action, mcp)] += 1
        data = self.reply(action, args)
        if mcp:
            if self.fault == "disagreement" and action == "list_files":
                data["mismatch"] = ECHO
            denied = self.fault == "denied" and action == "read"
            data = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "isError": denied,
                    "structuredContent": {"status": 403, "detail": ECHO} if denied else data,
                },
            }
        return httpx.Response(200, json=data)

    def reply(self, action, args):
        if action == "catalog":
            info = dict(self.overview)
            if self.fault == "changed" and self.calls[("catalog", False)] > 1:
                info["catalog_generation"] += 1
            return {"catalog": info, "outcome": "found", "total": 2, "index_generation": 12}
        if action == "list_files":
            path = args["path"]
            assert args["collection"] == COLLECTION
            dirs, results = [], []
            cursor = None
            if path in ("", "static", "static/en", "static/ja"):
                if path == "static":
                    if "cursor" not in args:
                        name, cursor = "en", "page-2"
                    else:
                        assert args["cursor"] == "page-2"
                        name = "ja"
                else:
                    name = "static" if not path else "unit"
                dirs = [{"name": name, "path": f"{path}/{name}".lstrip("/")}]
            else:
                p = path.removeprefix("static/") + "/Fixture.md"
                result = dict(self.rows[p])
                if self.fault == "wrong_sku":
                    result["sku"] = "Other"
                if self.fault == "path":
                    result["path_in_repo"] = "static/ja/../bad"
                if self.fault == "leak" and result.get("redacted"):
                    result["source_url"] = ECHO
                if self.fault == "foreign_url":
                    result["links"] = {"original": "https://other.invalid"}
                if self.fault == "absent":
                    return dict(
                        self.overview, path=path, results=[], directories=[], total=1, next_cursor=None
                    )
                results.append(result)
            return {
                "collection": COLLECTION,
                "catalog_generation": 11,
                "path": path,
                "directories": dirs,
                "results": results,
                "next_cursor": None if self.fault == "truncated" else cursor,
                "total": 2 if path == "static" else 1,
            }
        if action == "search":
            assert args["collections"] == [COLLECTION] and args["retrieval"] == "local"
            row = self.rows[args["filters"]["path"]]
        else:
            row = next(r for r in self.rows.values() if r["asset_id"] == args["asset_id"])
        if action == "get_original_file":
            return dict(row, sku=ECHO) if self.fault == "detail" else row
        cite = dict(
            row, path=row["path_in_repo"], parser_version=check.PARSER_VERSION, line_start=1, line_end=1
        )
        if action == "search":
            if self.fault == "missing":
                return {"outcome": "insufficient_evidence", "total": 0, "results": []}
            if self.fault == "catalog_notice":
                cite["language_notices"] = ["shared_sku"]
            if self.fault == "citation":
                cite["asset_id"] = "not-this-asset"
            if self.fault == "line":
                cite["line_end"] = 2
            if self.fault == "wrong_series":
                cite["series"] = ECHO
            hit = {
                "type": "passage",
                "title": ECHO if self.fault == "wrong_title" else "Fixture",
                "title_source": {"document": ECHO if self.fault == "wrong_source" else "Fixture"},
                "heading": "Fixture",
                "snippet": "# Fixture",
                "product": "Fixture",
                "sku": "Q1",
                "review_required": True,
                "citation": cite,
            }
            if self.fault == "passage":
                hit["snippet"] = ECHO
            if self.fault == "nested_leak" and row.get("redacted"):
                hit["debug"] = {"sha": "c" * 64}
            return {
                "outcome": "found",
                "results": [hit],
                "total": 1,
                "index_generation": 12,
                "index_status": {"ready": 1},
                "retrieval": {"route": "local", "embedding": False, "judge": False},
                "resolved_filters": {} if self.fault == "dropped_filter" else args["filters"],
            }
        assert action == "read"
        text = self.raw[row["asset_id"]].decode("utf-8-sig").replace("\r\n", "\n")
        limit = int(args["limit"])
        if "line" in args:
            offset = sum(len(x) + 1 for x in text.split("\n")[: int(args["line"]) - 1])
        else:
            offset = int(args["offset"])
        part = text[offset : offset + limit]
        end = offset + len(part)
        cite["line_start"] = text.count("\n", 0, offset) + 1
        cite["line_end"] = cite["line_start"] + part[:-1].count("\n")
        if self.fault == "redacted" and row.get("redacted"):
            cite.pop("redacted")
        if self.fault == "wrong_rev":
            cite["source_rev"] = "9" * 40
        if self.fault == "body":
            part = ECHO
        return {
            "text": part,
            **(
                {"link": "https://docs.m5stack.com/ja/unit/Fixture"}
                if row.get("redacted") and self.fault == "url_leak"
                else {}
            ),
            "citation": cite,
            "offset": offset,
            "limit": limit,
            "total": len(text),
            "next_offset": end if end < len(text) and self.fault != "cursor" else None,
        }


@pytest.fixture
def service(tmp_path, monkeypatch):
    # Test only the pacing hook; avoid wall-clock delays in each simulated failure.
    def immediate(pace, request):
        pace.requests += 1

    monkeypatch.setattr(check.Pace, "__call__", immediate)
    return Service(tmp_path)


def inspect(service, **kwargs):
    with service.open() as http:
        hooks = list(http.event_hooks["request"])
        result = check.inspect_languages(http, service.folder, bundle_sha256=service.pin, **kwargs)
        assert hooks == http.event_hooks["request"]
        return result


def test_full_two_transports_and_line_resume(service):
    result = inspect(service)
    assert result["status"] == "pass" and result["scope"] == "full"
    counts = result["counts"]
    assert counts["read_pairs"] == 4  # three segments for the long English line and one Japanese page
    assert counts["listed"] == counts["verified"] == counts["originals"] == 2
    assert counts["original_bytes"] == sum(map(len, service.raw.values()))
    assert counts["redacted"] == counts["with_notices"] == counts["prior_source_revision"] == 1
    for action, n in (
        ("list_files", 7),
        ("catalog", 2),
        ("get_original_file", 2),
        ("read", 4),
        ("search", 2),
    ):
        assert service.calls[(action, False)] == service.calls[(action, True)] == n
    assert counts["requests"] == 37
    assert "Fixture" not in json.dumps(result)


def test_sample_still_compares_the_complete_directory(service):
    result = inspect(service, sample=1)
    assert result["status"] == "pass" and result["scope"] == "sample"
    assert result["counts"]["listed"] == 2 and result["counts"]["verified"] == 1
    service.fault = "leak"
    assert inspect(service, sample=1)["status"] == "fail"


def test_unverified_manifest_sends_no_request(service):
    service.pin = "0" * 64
    result = inspect(service)
    assert result["status"] == "fail" and not service.calls


def test_changed_local_file_cannot_be_used_as_the_expected_original(service):
    (service.folder / "pages" / "en" / PATH).write_bytes(ECHO.encode())
    report = inspect(service)
    assert report["status"] == "fail" and report["stage"] == "bundle_page"
    assert not service.calls[("get_original_file", False)]
    assert ECHO not in json.dumps(report)


def test_series_facet_must_match_manifest_even_when_total_matches(service):
    service.overview["facets"]["series"] = {ECHO: 2}
    report = inspect(service)
    assert report["status"] == "fail" and report["stage"] == "catalog"
    assert ECHO not in json.dumps(report)


@pytest.mark.parametrize(
    "problem",
    [
        "admin",
        "disagreement",
        "absent",
        "truncated",
        "path",
        "wrong_sku",
        "foreign_url",
        "leak",
        "detail",
        "bytes",
        "redirect",
        "denied",
        "http_denied",
        "body",
        "cursor",
        "wrong_rev",
        "redacted",
        "missing",
        "dropped_filter",
        "catalog_notice",
        "citation",
        "passage",
        "wrong_title",
        "wrong_source",
        "wrong_series",
        "nested_leak",
        "url_leak",
        "line",
        "changed",
    ],
)
def test_invalid_responses_cannot_pass_or_echo_data(service, problem):
    service.fault = problem
    result = inspect(service)
    assert result["status"] == "fail" and result["error"]
    if problem in ("denied", "http_denied"):
        assert result["http_status"] == 403
    output = json.dumps(result)
    assert not any(
        field in output
        for field in (ECHO, "Fixture", "http://", "https://", "asset0", "c" * 64, str(service.folder))
    )


def test_cli_always_uses_guest_and_rejects_bad_rates(service, monkeypatch, capsys):
    seen = []

    def cli_client(*, lan_readonly):
        seen.append(lan_readonly)
        return service.open(lan_readonly=lan_readonly)

    monkeypatch.setattr(check, "client", cli_client)
    args = ["--bundle", str(service.folder), "--bundle-sha256", service.pin]
    assert check.main(args + ["--sample", "--progress"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    service.fault = "wrong_rev"
    assert check.main(args) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "fail"
    for flags in (["--qps", "75"], ["--qps", "0"], ["--sample", "0"], ["--bundle-sha256", ECHO]):
        with pytest.raises(SystemExit) as exc:
            check.main(args + flags)
        assert exc.value.code == 2
    assert ECHO not in capsys.readouterr().err
    assert seen == [True, True]
