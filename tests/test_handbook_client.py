"""Exercise both client transports using synthetic, revision-bound handbook evidence."""

import io
import json
import sys

import httpx
import pytest

from kb.client import center, fetch_original, query, read
from kb.client.fetch_original import Failure, guide_fields

COLLECTION = "embedded-handbook"
TEXT = "## 稳定性\n判定标准：连续运行 10 min\n重点测试项\n审核状态：待确认"


def citation():
    return {
        "collection": COLLECTION,
        "doc_id": "d_demo",
        "asset_id": "a_demo",
        "revision": 7,
        "line_start": 9,
        "line_end": 12,
        "sha256": "a" * 64,
        "source_rev": "b" * 64,
        "role": "test",
        "locale": "zh_CN",
        "family": "testing",
        "title": "示例",
        "review_required": True,
        "redacted": True,
        "path": "private-path",
        "links": {"original": "private-link"},
        "handbook": {
            "key": "feature-" + "c" * 24,
            "test_id": "test-" + "d" * 24,
            "revision": 4,
            "seq": 2,
            "important": True,
            "status": "review",
            "scope": "仅样机",
            "code": "EX",
            "anchor": "private-anchor",
        },
    }


def response(outcome="found"):
    row = {
        "type": "passage",
        "snippet": TEXT,
        "citation": citation(),
        "review_required": True,
        "score": 13.5,
        "scores": {"title": 0.5, "content": 1},
    }
    return {
        "outcome": outcome,
        "results": [row],
        "total": 1,
        "retrieval": {
            "route": "local",
            "reason": "handbook",
            "requested": "auto",
            "embedding": False,
            "judge": False,
        },
    }


def mock(body, calls, *, tool="search"):
    def serve(req):
        if req.url.path == "/mcp":
            packet = json.loads(req.content)
            assert packet["method"] == "tools/call" and packet["params"]["name"] == tool
            calls.append(packet["params"]["arguments"])
            reply = {"isError": False, "structuredContent": body}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": packet["id"], "result": reply})
        if tool == "read":
            assert req.method == "GET" and req.url.path == "/api/v1/docs/d_demo/revisions/7/text"
            calls.append(dict(req.url.params))
        else:
            assert req.method == "POST" and req.url.path == "/api/v1/search"
            calls.append(json.loads(req.content))
        return httpx.Response(200, json=body)

    return httpx.Client(base_url="https://kb.invalid", transport=httpx.MockTransport(serve))


@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_query_and_read_the_same_test(flags, monkeypatch, capsys):
    calls = []
    body = response()
    monkeypatch.setattr(query, "client", lambda: mock(body, calls))
    filters = {"family": "testing", "role": "test"}
    assert (
        query.main(
            [
                "稳定性",
                *flags,
                "--criteria-status",
                "review",
                "--important",
                "--filters",
                json.dumps(filters),
            ]
        )
        == 0
    )
    assert calls == [
        {
            "q": "稳定性",
            "collections": [COLLECTION],
            "criteria": {"status": "review", "important": True},
            "filters": filters,
            "limit": 5,
        }
    ]
    output = capsys.readouterr().out
    assert "private" not in output
    row = json.loads(output)["content"]["results"][0]
    cite = row["citation"]
    assert row["snippet"] == TEXT and row["review_required"] and cite["redacted"]
    assert row["score"] == 13.5 and row["scores"] == {"title": 0.5, "content": 1}
    assert cite["revision"] == 7 and cite["handbook"]["revision"] == 4
    assert cite["handbook"]["scope"] == "仅样机" and cite["handbook"]["seq"] == 2
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(output.encode())))
    args = read.parse([*flags, "--from-query", "1"])
    source = citation()
    packet = {
        "text": TEXT,
        "citation": source,
        "offset": 80,
        "total": 80 + len(TEXT),
        "next_offset": None,
    }
    with mock(packet, calls, tool="read") as client:
        assert read.request(client, args)["citation"] == cite
        assert calls[-1]["asset_id"] == cite["asset_id"] and int(calls[-1]["line"]) == 9
        assert "handbook_pin" not in calls[-1]
        source["handbook"]["test_id"] = "test-" + "e" * 24
        with pytest.raises(Failure, match="identity_mismatch"):
            read.request(client, args)


@pytest.mark.parametrize(
    ("flags", "criteria"),
    [
        (["--criteria"], {}),
        (["--collection", COLLECTION, "--no-important"], {"important": False}),
        (["--criteria-status", "confirmed"], {"status": "confirmed"}),
        (["--criteria-status", "unreviewed"], {"status": "unreviewed"}),
    ],
)
def test_optional_filters_do_not_broaden_search(flags, criteria):
    calls = []
    body = response("not_found") | {"results": [], "total": 0}
    with mock(body, calls) as http:
        assert query.content(http, query.parse(flags))["outcome"] == "not_found"
    assert calls == [
        {"q": "", "collections": [COLLECTION], "filters": {}, "criteria": criteria, "limit": 5}
    ]


def test_directory_browse_without_criteria_can_return_an_unresolved_manual():
    info = {
        "key": "chip-" + "f" * 24,
        "status": "published",
        "revision": 1,
        "manual_status": "review",
        "manuals": [{"title": "示例", "status": "review", "path": "private"}],
    }
    body = response()
    row = body["results"][0]
    row.update(snippet="示例手册待复核")
    row["citation"].update(role="chip", handbook=info)
    calls = []
    with mock(body, calls) as http:
        args = query.parse(["--collection", COLLECTION, "--filters", '{"role":"chip"}'])
        result = query.content(http, args)
        assert "criteria" not in calls[0] and calls[0]["filters"] == {"role": "chip"}
        assert "private" not in json.dumps(result)
        cite = result["results"][0]["citation"]
        assert "attachments" not in cite["handbook"] and cite["handbook"]["manual_status"] == "review"
        with pytest.raises(Failure):
            query.content(http, query.parse(["--criteria"]))


@pytest.mark.parametrize("outcome", ["ambiguous", "insufficient_evidence"])
def test_partial_hits_keep_clarification_and_cannot_be_piped_to_read(outcome, monkeypatch):
    body = response(outcome) | {"clarification": "请核对适用范围"}
    calls = []
    with mock(body, calls) as http:
        result = query.content(http, query.parse(["嵌软规范"]))
    assert "criteria" not in calls[0] and "collections" not in calls[0]
    assert result["outcome"] == outcome and result["clarification"] == body["clarification"]
    assert result["results"][0]["review_required"]
    data = json.dumps({"content": result}).encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    with pytest.raises(ValueError):
        read.from_query(1)


def test_attachment_aliases_and_unresolved_manuals_do_not_copy_links():
    attachment = {
        "collection": "datasheets",
        "title": "示例手册",
        "asset_id": "a_manual",
        "doc_id": "d_manual",
        "role": "manual",
        "attachment_role": "manual",
        "target_role": "component",
        "sha256": "f" * 64,
        "source_rev": "1" * 40,
        "size_bytes": 80,
        "revision": 2,
        "distribution_notice": "intranet_only",
        "alias": True,
        "truncated": False,
    }
    image = {
        "collection": COLLECTION,
        "title": "附图",
        "asset_id": "a_image",
        "doc_id": "d_image",
        "role": "illustration",
        "attachment_role": "illustration",
        "target_role": "illustration",
        "sha256": "2" * 64,
        "source_rev": "3" * 64,
        "size_bytes": 60,
        "revision": 1,
        "truncated": True,
        "alias": False,
    }
    info = {
        "key": "chip-" + "a" * 24,
        "revision": 1,
        "status": "published",
        "manual_status": "review",
        "manuals": [
            {"title": "别名", "status": "reference"},
            {"title": "待核对", "status": "mismatch"},
        ],
        "attachments": [
            attachment | {"path": "private-path", "source_sha256": "private-source"},
            image,
        ],
    }
    row = citation() | {
        "handbook": info,
        "role": "chip",
        "availability": "available",
        "source_url": "private-url",
        "filename": "sample.md",
        "size_bytes": 300,
    }
    result = fetch_original.file_results({"outcome": "found", "total": 1, "results": [row]})
    item = result["results"][0]
    assert "private" not in json.dumps(item)
    assert item["doc_id"] == "d_demo" and item["handbook"]["manuals"] == info["manuals"]
    assert item["handbook"]["attachments"] == [attachment, image]
    for bad in (
        {"sha256": "invalid"},
        {"role": "illustration"},
        {"target_role": None},
        {"target_role": "other"},
        {"target_role": "illustration"},
    ):
        info["attachments"][0] = attachment | bad
        with pytest.raises(Failure):
            guide_fields(row)
    info["attachments"] = [attachment, image | {"target_role": "component"}]
    with pytest.raises(Failure):
        guide_fields(row)


@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_catalog_counts_criteria_separately_from_documents(flags, monkeypatch, capsys):
    counts = {"total": 4, "confirmed": 2, "review": 1, "unreviewed": 1, "important": 3}
    data = {
        "collection": COLLECTION,
        "total": 2,
        "indexed": 2,
        "redacted": 0,
        "source_rev": "a" * 64,
        "coverage_sha256": "b" * 64,
        "catalog_generation": 2,
        "index_generation": 1,
        "facets": {"locale": {"zh_CN": 2}, "role": {"test": 2}, "family": {"testing": 2}},
        "criteria": counts | {"raw": "private"},
    }
    calls = []
    monkeypatch.setattr(center, "client", lambda **kw: mock({"catalog": data}, calls))
    assert center.main([*flags, "--handbook"]) == 0
    assert calls == [{"mode": "catalog", "collections": [COLLECTION]}]
    result = json.loads(capsys.readouterr().out)
    assert result["criteria"] == counts and result["total"] == 2
    for bad in ({"review": 2}, {"important": 5}, {"important": True}):
        with pytest.raises(Failure):
            center.directory(data | {"criteria": counts | bad}, COLLECTION)


@pytest.mark.parametrize(
    "flags",
    [
        ["--facts"],
        ["--related"],
        ["--collection", "other"],
        ["--important", "--no-important"],
        ["--criteria-status", "passed"],
    ],
)
def test_reject_incompatible_options(flags):
    with pytest.raises(SystemExit):
        query.parse(["示例", "--criteria", *flags])


@pytest.mark.parametrize(
    "bad",
    [
        {"important": 1},
        {"test_id": None},
        {"seq": False},
        {"status": "passed"},
        {"revision": 0},
        {"key": "doc-" + "e" * 24},
    ],
)
def test_invalid_test_metadata(bad):
    cite = citation()
    cite["handbook"].update(bad)
    with pytest.raises(Failure):
        guide_fields(cite)


def test_filter_mismatch_and_wrong_route_are_not_successful_matches():
    body = response()
    with mock(body, []) as http:
        for flags in (["--no-important"], ["--criteria-status", "confirmed"]):
            with pytest.raises(Failure):
                query.content(http, query.parse(flags))
        body["retrieval"]["reason"] = "scope"
        with pytest.raises(Failure):
            query.content(http, query.parse(["--criteria"]))
