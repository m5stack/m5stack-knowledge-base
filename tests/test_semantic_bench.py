"""Synthetic captures and transport only. No deployment or model is contacted."""

import json
from copy import deepcopy

import httpx
import pytest

from benchmarks import check_semantic as bench

DATA = bench.load_fixture()


def row(e, passage=False):
    attribute = e.get("attribute")
    value = " / ".join(e["key_values"])
    item = {
        "product": e["product"],
        "sku": e["sku"],
        "snippet": f"{attribute} | {value}" if attribute else value,
        "type": "passage",
        "citation": {
            "collection": DATA["collection"],
            "asset_id": "synthetic-asset",
            "doc_id": "synthetic-document",
            "revision": 1,
            "source_rev": DATA["source_rev"],
            "sha256": e["sha256"],
            "path": e["path"],
            "sku": e["sku"],
            "line_start": e["line"],
            "line_end": e["line"],
        },
    }
    if attribute and not passage:
        item.update(type="fact", attribute=attribute, value=value)
        item["citation"]["column"] = e["column"]
    return item


def capture(i, *, passage=False, candidates=False):
    case = DATA["cases"][i - 1]
    rows = [row(e, passage) for e in case["evidence"]]
    body = {"outcome": "found", "index_status": {"ready": 1}}
    if case["expect"] in ("clarify", "insufficient_evidence"):
        if not candidates:
            rows = []
        if case["expect"] == "clarify":
            body.update(outcome="ambiguous", clarification="请补充型号或测量条件。")
        else:
            body["outcome"] = "insufficient_evidence"
    return {**body, "total": len(rows), "results": rows}


def perfect():
    return {case["id"]: capture(i) for i, case in enumerate(DATA["cases"], 1)}


def assess(i, body):
    return bench.score({DATA["cases"][i - 1]["id"]: body})["cases"][i - 1]


def test_frozen_denominators_and_missing_data(tmp_path, monkeypatch):
    results = perfect()
    report = bench.score(results)
    assert report["passed"] == report["total"] == 27
    assert report["positive_total"] == report["first_complete"] == report["top10_complete"] == 22
    assert report["by_expect"]["specification"]["structured_first"] == 16
    assert report["by_expect"]["body_only"]["passed"] == 6
    assert report["by_expect"]["clarify"]["passed"] == 2
    assert report["by_expect"]["insufficient_evidence"]["passed"] == 3
    results.pop("blind-01")
    results["blind-02"] = {"outcome": "found", "results": [None]}
    results["extra"] = capture(1)
    assert bench.score(results)["passed"] == 25
    assert bench.compare({}, {})["parity"] == 0
    damaged = tmp_path / "tampered.json"
    damaged.write_bytes(bench.FIXTURE.read_bytes() + b" ")
    monkeypatch.setattr(bench, "FIXTURE", damaged)
    with pytest.raises(ValueError):
        bench.score(results)


def test_source_verification_uses_only_pinned_public_git_blobs(tmp_path, monkeypatch):
    data = deepcopy(DATA)
    case = data["cases"][0]
    data["cases"] = [case]
    e = case["evidence"][0]
    doc = [""] * e["line"]
    doc[0] = "# " + e["title"]
    doc[e["section_line"] - 1] = "## " + e["section"]
    doc[-1] = "| " + e["attribute"] + " | " + e["key_values"][0] + " |"
    raw = "\r\n".join(doc).encode()
    e["sha256"] = bench._sha(raw)
    product = {
        "public": True,
        "link": e["path"][6:-3],
        "name": e["product"],
        "sku": e["sku"],
        "series": e["series"],
    }
    blobs = {e["path"]: raw}

    def read(command, **kwargs):
        assert command[:6] == ["git", "--no-replace-objects", "-C", str(tmp_path), "cat-file", "blob"]
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        rev, path = command[-1].split(":")
        assert rev == DATA["source_rev"]
        return blobs[path]

    monkeypatch.setattr(bench, "load_fixture", lambda suite: data)
    monkeypatch.setattr(bench.subprocess, "check_output", read)
    for public in (True, False):
        product["public"] = public
        catalog = json.dumps({"Products": [product]}).encode()
        blobs[data["catalog"]["path"]] = catalog
        data["catalog"]["sha256"] = bench._sha(catalog)
        if public:
            assert bench.verify_git(tmp_path)["evidence"] == 1
            blobs[e["path"]] = raw + b"changed"
            with pytest.raises(ValueError):
                bench.verify_git(tmp_path)
            blobs[e["path"]] = raw
        else:
            with pytest.raises(ValueError):
                bench.verify_git(tmp_path)


@pytest.mark.parametrize(
    "field, bad",
    [
        ("product", "wrong"),
        ("sku", "different"),
        ("attribute", "包装尺寸"),
        ("snippet", "fake"),
        ("citation.asset_id", ""),
        ("citation.doc_id", None),
        ("citation.revision", True),
        ("citation.sha256", "different"),
        ("citation.collection", "wrong"),
        ("citation.sku", "wrong"),
        ("citation.source_rev", "different"),
        ("citation.path", "wrong"),
        ("citation.column", 1),
        ("citation.line_start", 46),
        ("citation.line_end", 48),
    ],
)
def test_strict_model_source_and_table_coordinates(field, bad):
    body = capture(1)
    item = body["results"][0]
    if field.startswith("citation."):
        item = item["citation"]
    item[field.split(".")[-1]] = bad
    result = assess(1, body)
    assert not result["top10_complete"]
    assert bool(result["wrong_model_ranks"]) == (field in ("product", "sku", "citation.sku"))


@pytest.mark.parametrize(
    "i, value",
    [
        (2, "150ms"),
        (2, "-50ms"),
        (2, "50msec"),
        (6, "10 kHz"),
        (7, "典型值：61.4dB"),
        (11, "负载：500g 电机转速：1400rpm 电流：DC 16V/601mA"),
        (13, "I2C 通信 @ 0x280"),
        (14, "0/10"),
        (27, "Grove 口 DC 5V 供电 @70mA"),
    ],
)
def test_wrong_quantity_or_missing_condition(i, value):
    body = capture(i, candidates=True)
    item = body["results"][-1]
    item.update(value=value, snippet=item["attribute"] + " | " + value)
    assert not assess(i, body)["passed"]


def test_two_coordinates_require_distinct_first_two_and_report_late_recovery():
    body = capture(5)
    rows = body["results"]
    rows.reverse()
    result = assess(5, body)
    assert result["matched_ranks"] == [2, 1] and result["structured_first"]
    rows.insert(0, capture(1)["results"][0])
    body["total"] = len(rows)
    report = bench.score({"blind-05": body})
    result = report["cases"][4]
    assert result["matched_ranks"] == [3, 2] and result["wrong_model_ranks"] == [1]
    assert report["wrong_model_first"] == report["wrong_model_top10"] == 1
    assert not result["passed"] and result["structured_top10"] and result["top10_complete"]
    body = capture(14, passage=True)
    first, second = body["results"]
    first["snippet"] += "\n" + second["snippet"]
    first["citation"]["line_end"] += 1
    body.update(total=1, results=[first])
    assert not assess(14, body)["passed"]
    body.update(total=2, results=[first, deepcopy(first)])
    assert not assess(14, body)["passed"]
    body.update(total=2, results=[first, second])
    assert assess(14, body)["matched_ranks"] == [1, 2]
    body.update(total=11, results=[first] + [capture(1)["results"][0]] * 9 + [second])
    assert not assess(14, body)["top10_complete"]


def test_separate_passage_fallback_and_structured_rank():
    body = capture(1, passage=True)
    body["results"] += capture(1)["results"]
    body["total"] += 1
    report = bench.score({"blind-01": body})
    stats = report["by_expect"]["specification"]
    assert stats["first_complete"] == stats["passage_fallback_first"] == stats["structured_top10"] == 1
    assert stats["structured_first"] == stats["passage_fallback_top10"] == 0
    assert report["cases"][0]["ranks"] == [{"line": 47, "fact": [2], "passage": [1]}]
    assert report["first_with_review"] == 0
    body["results"][0]["review_required"] = True
    reviewed = bench.score({"blind-01": body})
    assert reviewed["first_with_review"] == reviewed["passed"] == 1
    assert reviewed["by_expect"] == report["by_expect"]
    body["results"][0]["snippet"] = "包装尺寸 | 128.0 x 24.0 x 23.0mm"
    assert not assess(1, body)["first_complete"]
    body = capture(19)
    body["outcome"] = "insufficient_evidence"
    assert not assess(19, body)["passed"]
    body["outcome"] = "found"
    item = body["results"][0]
    item["citation"]["line_start"] -= 1
    item["snippet"] += "\n其他行"
    assert not assess(19, body)["passed"]
    item["snippet"] = "其他行\n输出高电平，2 秒延时"
    assert not assess(19, body)["passed"]


@pytest.mark.parametrize("i", range(23, 28))
def test_explicit_negatives_validate_all_supplied_candidates(i):
    body = capture(i, candidates=True)
    assert assess(i, body)["passed"]
    body["results"][0]["citation"]["source_rev"] = "wrong"
    assert assess(i, body)["reason"] == "unverified_candidates"
    body = capture(i, candidates=True)
    body["outcome"] = "found"
    assert not assess(i, body)["passed"]
    for patch in ({"degraded": "error"}, {"index_status": {}}, {"outcome": "not_found"}, {"total": 1}):
        assert not assess(i, {**capture(i), **patch})["passed"]


def test_clarification_is_mandatory_and_must_not_cherry_pick_an_option():
    body = capture(23, candidates=True)
    assert not assess(23, {**body, "clarification": "  "})["passed"]
    assert not assess(23, {**body, "total": 1, "results": body["results"][:1]})["passed"]
    body["results"] += capture(1)["results"]
    body["total"] += 1
    assert not assess(23, body)["passed"]
    wrong = {**capture(24), "resolved_filters": {"product": "unrelated"}}
    assert assess(24, wrong)["reason"] == "wrong_scope"


def test_full_payload_comparison_is_redacted():
    http = perfect()
    mcp = deepcopy(http)
    mcp["blind-03"]["unscored_field"] = "private_data"
    result = bench.compare(http, mcp)
    assert result["http"]["passed"] == result["mcp"]["passed"] == 27
    assert result["passed"] == result["parity"] == 26
    assert result["mismatches"] == ["blind-03"]
    assert "private_data" not in json.dumps(result)
    mcp["blind-04"]["results"][0]["citation"]["revision"] = True
    assert bench.compare(http, mcp)["mismatches"] == ["blind-03", "blind-04"]


def test_live_mock_sends_only_raw_query_and_limit_and_checks_both_mcp_views(monkeypatch):
    calls = []

    def handler(request):
        i = len(calls) // 2 + 1
        is_http = len(calls) % 2 == 0
        calls.append(request.url.path)
        query = {"q": DATA["cases"][i - 1]["q"], "limit": 10}
        payload = json.loads(request.content)
        assert request.method == "POST"
        if is_http:
            assert request.url.path == "/api/v1/search" and payload == query
            return httpx.Response(200, json=capture(i))
        assert request.url.path == "/mcp"
        assert payload == {
            "jsonrpc": "2.0",
            "id": i,
            "method": "tools/call",
            "params": {"name": "search", "arguments": query},
        }
        if i == 2:
            return httpx.Response(403, text="private_text")
        result = {
            "isError": False,
            "structuredContent": capture(i),
            "content": [
                {"type": "text", "text": json.dumps(capture(i) if i != 1 else {"private_text": 1})}
            ],
        }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": i, "result": result})

    def run(evaluator):
        with httpx.Client(
            base_url="https://synthetic.invalid", transport=httpx.MockTransport(handler)
        ) as client:
            report = evaluator(client, {})
        assert report["http"]["passed"] == 27
        assert report["parity"] == report["passed"] == report["mcp"]["passed"] == 25
        assert report["mismatches"] == ["blind-01", "blind-02"]
        assert len(report["request_errors"]) == 2 and "private_text" not in json.dumps(report)
        return 1

    monkeypatch.setattr(bench, "run_service", run)
    assert bench.main(["--live"]) == 1 and len(calls) == 54


@pytest.mark.parametrize(
    "suite,n",
    [("field", 16), ("reserve", 24), ("acceptance", 36), ("transfer-a", 50), ("transfer-b", 50)],
)
def test_independent_set_is_digest_locked(tmp_path, monkeypatch, suite, n):
    data = bench.load_fixture(suite)
    assert not {e["product"] for c in data["cases"] for e in c["evidence"]}.intersection(
        e["product"] for c in DATA["cases"] for e in c["evidence"]
    )
    assert len(data["cases"]) == len({c["id"] for c in data["cases"]}) == n
    for name in bench.SUITES[1 : bench.SUITES.index(suite)]:
        previous = bench.load_fixture(name)
        assert not {e["product"] for c in data["cases"] for e in c["evidence"]}.intersection(
            e["product"] for c in previous["cases"] for e in c["evidence"]
        )
    responses = {}
    for case in data["cases"]:
        outcome = {"clarify": "ambiguous", "insufficient_evidence": "insufficient_evidence"}.get(
            case["expect"], "found"
        )
        responses[case["id"]] = {
            "outcome": outcome,
            "results": [row(e) for e in case["evidence"]] if outcome == "found" else [],
            "clarification": "请确认型号" if outcome == "ambiguous" else "",
        }
    assert bench.compare(responses, responses, suite)["passed"] == n
    assert bench.score(responses)["passed"] == 0
    damaged = tmp_path / "field.json"
    damaged.write_bytes(bench.fixture(suite)[0].read_bytes() + b" ")
    monkeypatch.setattr(bench, suite.upper().replace("-", "_"), damaged)
    with pytest.raises(ValueError):
        bench.load_fixture(suite)
    with pytest.raises(ValueError):
        bench.load_fixture("unknown")
