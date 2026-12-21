"""Entirely synthetic protocol tests. No network, external snapshot or model needed."""

import json

import httpx
import pytest

from benchmarks import check_center as bench

REV = "b" * 40
PATH = "static/en/demo.md"
SIBLING = "static/ja/demo.md"
TEXT = "".join(f"row {i} 測試\n" for i in range(1, 33))
CASE = {
    "lang": "en",
    "category": "example",
    "q": "synthetic question",
    "path": PATH,
    "lines": [12, 13],
    "summary": "answer never sent",
}


def snapshot(text=TEXT):
    page = bench.Page(bench.digest(text.encode()), len(text.splitlines()), text)
    return bench.Snapshot(REV, {PATH: page, SIBLING: page})


def cite(start, end, path=PATH, text=TEXT, **changes):
    fields = {
        "collection": "docs-center",
        "path": path,
        "source_rev": REV,
        "revision": 7,
        "doc_id": "doc_1",
        "asset_id": "asset_1",
        "sha256": bench.digest(text.encode()),
        "line_start": start,
        "line_end": end,
    }
    return dict(fields, **changes)


def response(*hits, outcome="found", **changes):
    return dict(
        {
            "outcome": outcome,
            "total": len(hits),
            "results": [{"citation": hit} for hit in hits],
            "retrieval": {"requested": "local", "route": "local", "embedding": False, "judge": False},
        },
        **changes,
    )


def read_body(text, anchor):
    start = max(1, anchor - 8)
    offset = sum(map(len, text.splitlines(keepends=True)[: start - 1]))
    chunk = text[offset : offset + 2400]
    stop = offset + len(chunk)
    return {
        "text": chunk,
        "total": len(text),
        "offset": offset,
        "next_offset": stop if stop < len(text) else None,
        "citation": cite(start, start + chunk[:-1].count("\n"), text=text),
    }


def replay(search, *, case=CASE, implicit=False, text=TEXT, alternate=None, mutate_read=None):
    """Assert that the service sees exactly the ordinary client query and citation anchor."""

    def respond(request):
        rpc = request.url.path == "/mcp"
        if rpc:
            assert request.method == "POST"
            envelope = json.loads(request.content)
            assert envelope["method"] == "tools/call"
            name = envelope["params"]["name"]
            args = envelope["params"]["arguments"]
        elif request.url.path == "/api/v1/search":
            assert request.method == "POST"
            name, args = "search", json.loads(request.content)
        else:
            name = "read"
            assert request.method == "GET"
            assert request.url.path == "/api/v1/docs/doc_1/revisions/7/text"
            params = dict(request.url.params)
            args = {"doc_id": "doc_1", "revision": 7, "asset_id": params.pop("asset_id")}
            args.update({k: int(v) for k, v in params.items()})

        if name == "search":
            expected = {"q": case["q"], "retrieval": "local", "limit": 5}
            if not implicit:
                expected["collections"] = ["docs-center"]
            assert args == expected
            result = alternate if rpc and alternate is not None else search
        else:
            assert name == "read"
            assert args["line"] in {
                r["citation"]["line_start"]
                for r in search["results"]
                if r["citation"]["path"] == PATH and r["citation"]["collection"] == "docs-center"
            }
            assert args == {
                "doc_id": "doc_1",
                "asset_id": "asset_1",
                "revision": 7,
                "line": args["line"],
                "limit": 2400,
                "before": 8,
            }
            result = read_body(text, args["line"])
            if rpc and mutate_read:
                mutate_read(result)
        if rpc:
            result = {
                "jsonrpc": "2.0",
                "id": envelope["id"],
                "result": {"isError": False, "structuredContent": result},
            }
        return httpx.Response(200, json=result)

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="https://bench.invalid") as http:
        return bench.evaluate(http, snapshot(text), [case], implicit)


def test_frozen_fixture(tmp_path, monkeypatch):
    cases = bench.frozen_cases()["cases"]
    assert len(cases) == len({c["q"] for c in cases}) == 48
    for lang in ("en", "ja", "zh_CN"):
        group = [c for c in cases if c["lang"] == lang]
        assert len(group) == 16
        assert sum("absent" in c for c in group) == 1
        assert all(c["summary"].strip() and c["path"].startswith("static/") for c in group)
    changed = tmp_path / "changed.json"
    changed.write_bytes(bench.CASES.read_bytes() + b"\n")
    monkeypatch.setattr(bench, "CASES", changed)
    with pytest.raises(ValueError):
        bench.frozen_cases()


def test_offline_snapshot_verifies_unselected_pages_ranges_and_controls(tmp_path, monkeypatch, capsys):
    rows = []
    for name in ("en/demo.md", "ja/second.md"):
        file = tmp_path / "pages" / name
        file.parent.mkdir(parents=True)
        file.write_bytes(TEXT.encode())
        rows.append({"path": name, "sha256": bench.digest(file.read_bytes())})
    (tmp_path / "center.json").write_text(
        json.dumps({"format": "center-v1", "target": REV, "pages": rows})
    )
    pairs = [(row["path"], row["sha256"]) for row in rows]
    case = dict(CASE, evidence_sha256=bench.digest("\n".join(TEXT.splitlines()[11:13]).encode()))
    suite = {
        "source_rev": REV,
        "pages": 2,
        "cases": [case],
        "paths_and_digests_sha256": bench.digest(json.dumps(pairs, separators=(",", ":")).encode()),
    }
    monkeypatch.setattr(bench, "frozen_cases", lambda: suite)
    monkeypatch.setattr(bench, "client", lambda **kwargs: pytest.fail("unexpected connection"))
    assert bench.main(["--offline", "--snapshot", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["pages_verified"] == 2
    assert CASE["q"] not in output and CASE["path"] not in output
    case["absent"] = "ＳＥＣＯＮＤ"
    with pytest.raises(ValueError):
        bench.verify_snapshot(tmp_path, suite)
    case.pop("absent")
    case["lines"] = [12, 12]
    with pytest.raises(ValueError):
        bench.verify_snapshot(tmp_path, suite)
    case["lines"] = [12, 13]
    file.write_bytes(b"different")
    assert bench.main(["--offline", "--snapshot", str(tmp_path)]) == 2
    assert str(tmp_path) not in capsys.readouterr().err


def test_ranks_are_rows_and_each_target_hit_is_read_once_per_transport():
    output = replay(response(cite(12, 13, SIBLING), cite(6, 8), cite(12, 13)))
    score = output["overall"]
    assert score["page_at_1"] == score["direct_at_1"] == score["read_at_1"] == 0
    assert score["page_at_5"] == score["direct_at_5"] == score["read_at_5"] == 1
    assert score["sibling_only_at_5"] == score["read_only_at_5"] == 0
    assert output["by_category"]["example"] == output["by_language"]["en"] == score
    assert output["protocol"] == {
        "search_pairs": 1,
        "search_agree": 1,
        "read_pairs": 2,
        "read_agree": 2,
    }
    for private in (CASE["q"], CASE["summary"], PATH, "asset_1"):
        assert private not in json.dumps(output)


def test_fixed_window_can_rescue_partial_span_but_cannot_use_answer_to_recenter():
    scores = replay(response(cite(13, 13)))["overall"]
    assert scores["page_at_1"] == scores["read_only_at_5"] == scores["read_at_1"] == 1
    assert scores["direct_at_5"] == 0
    outside = replay(response(cite(21, 22)))["overall"]
    assert outside["page_at_1"] == 1 and outside["read_at_5"] == 0
    edge = replay(response(cite(20, 21)))["overall"]
    assert edge["read_at_1"] == 1


def test_window_ending_mid_evidence_line_is_not_credit():
    text = "a\n" + "測" * 2399
    output = replay(response(cite(1, 1, text=text)), text=text, case=dict(CASE, lines=[2, 2]))
    assert output["protocol"]["read_agree"] == 1
    assert output["overall"]["read_at_5"] == 0


def test_no_credit_for_translation_or_other_collection_even_if_path_and_hash_match():
    wrong = replay(response(cite(12, 13, SIBLING)))["overall"]
    assert wrong["page_at_5"] == 0 and wrong["sibling_only_at_5"] == 1
    other = response(cite(12, 13, collection="other"))
    assert replay(other)["overall"]["protocol_error_cases"] == 1
    score = replay(other, implicit=True)["overall"]
    assert score["positive"] == 1 and score["page_at_5"] == score["protocol_error_cases"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        response(cite(12, 13, source_rev="different")),
        response(cite(12, 13, sha256="f" * 64)),
        response(cite(12, 13, revision=True)),
        response(cite(12, 13, doc_id="../not-an-id")),
        response(cite(12, 999)),
        response(cite(12, 13), degraded=True),
        response(*[cite(12, 13)] * 6),
        response(cite(12, 13), retrieval={"requested": "local", "route": "hybrid"}),
        response(
            cite(12, 13),
            retrieval={"requested": "local", "route": "local", "embedding": True, "judge": False},
        ),
        response(cite(12, 13), outcome="not_found"),
        response(),
    ],
)
def test_invalid_search_never_receives_credit(bad):
    output = replay(bad)
    counts = output["overall"]
    assert counts["positive"] == counts["protocol_error_cases"] == 1
    assert counts["page_at_5"] == output["protocol"]["read_pairs"] == 0
    assert output["protocol"]["search_http_invalid"] == output["protocol"]["search_mcp_invalid"] == 1


def test_disagreeing_rank_order_is_a_protocol_failure():
    target, other = cite(12, 13), cite(12, 13, SIBLING)
    output = replay(response(target, other), alternate=response(other, target))
    assert output["protocol"]["search_disagree"] == 1
    assert output["overall"]["protocol_error_cases"] == 1
    assert output["overall"]["page_at_5"] == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data["citation"].update(revision=8),
        lambda data: data["citation"].update(asset_id="different"),
        lambda data: data["citation"].update(doc_id="unrelated"),
        lambda data: data["citation"].update(path=SIBLING),
        lambda data: data["citation"].update(line_start=3),
        lambda data: data.update(offset=1),
        lambda data: data.update(text="x" + data["text"][1:]),
        lambda data: data.update(next_offset=100),
    ],
)
def test_bad_read_cannot_hide_behind_valid_search(mutate):
    output = replay(response(cite(12, 13)), mutate_read=mutate)
    counts = output["overall"]
    assert counts["positive"] == counts["page_at_5"] == counts["direct_at_5"] == 1
    assert counts["read_at_5"] == 0
    assert counts["protocol_error_cases"] == output["protocol"]["read_mcp_invalid"] == 1


def test_two_independently_valid_windows_must_also_agree():
    # A shorter context still includes the requested line but is a different response.
    output = replay(response(cite(12, 13)), mutate_read=lambda data: data.update(read_body(TEXT, 13)))
    assert output["protocol"]["read_disagree"] == 1
    assert output["overall"]["read_at_5"] == 0


@pytest.mark.parametrize(
    ("body", "metric"),
    [
        (response(outcome="not_found"), "negative_abstained"),
        (response(outcome="insufficient_evidence"), "negative_abstained"),
        (response(cite(12, 13)), "negative_found"),
        (response(cite(12, 13), outcome="insufficient_evidence"), "negative_other"),
        (response(outcome="ambiguous"), "negative_other"),
    ],
)
def test_negative_controls_require_a_clean_abstention(body, metric):
    output = replay(body, case=dict(CASE, category="negative", absent="absent"))
    counts = output["overall"]
    assert counts["negative"] == counts[metric] == 1
    assert counts["positive"] == counts["page_at_5"] == output["protocol"]["read_pairs"] == 0
    assert sum(counts.values()) == 2


def test_timeout_does_not_count_as_abstention_or_skip_other_questions():
    def timeout(request):
        if request.url.path == "/mcp":
            raise httpx.ReadTimeout("untrusted diagnostic")
        return httpx.Response(200, json=response(outcome="not_found"))

    with httpx.Client(transport=httpx.MockTransport(timeout), base_url="https://bench.invalid") as http:
        output = bench.evaluate(
            http, snapshot(), [CASE, dict(CASE, category="negative", absent="absent")]
        )
    assert output["overall"]["negative_abstained"] == 0
    assert (
        output["overall"]["protocol_error_cases"]
        == output["protocol"]["search_mcp_transport_error"]
        == 2
    )
    assert "untrusted diagnostic" not in json.dumps(output)


def test_anonymous_mode_rejects_insecure_configuration(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(bench, "verify_snapshot", lambda *_: snapshot())
    monkeypatch.setenv("BASE_URL", "http://localhost")
    assert bench.main(["--snapshot", str(tmp_path), "--lan-readonly"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "invalid_configuration"


def test_anonymous_preflight_stops_before_search_on_wrong_actor(monkeypatch, tmp_path, capsys):
    def wrong_actor(request):
        assert request.url.path == "/api/v1/me"
        return httpx.Response(200, json={"guest": False, "id": "sensitive"})

    def fake_client(*, lan_readonly):
        assert lan_readonly
        return httpx.Client(
            transport=httpx.MockTransport(wrong_actor), base_url="https://bench.invalid"
        )

    monkeypatch.setattr(bench, "verify_snapshot", lambda *_: snapshot())
    monkeypatch.setattr(bench, "client", fake_client)
    assert bench.main(["--snapshot", str(tmp_path), "--lan-readonly"]) == 1
    assert json.loads(capsys.readouterr().err) == {"error": "client_or_preflight_failed"}


def test_same_coordinates_with_different_snippets_disagree():
    first, second = response(cite(12, 13)), response(cite(12, 13))
    first["results"][0]["snippet"] = "untrusted HTTP excerpt"
    second["results"][0]["snippet"] = "untrusted MCP excerpt"
    result = replay(first, alternate=second)
    assert result["protocol"]["search_disagree"] == 1
    assert result["overall"]["page_at_5"] == 0
    assert "untrusted" not in json.dumps(result)
