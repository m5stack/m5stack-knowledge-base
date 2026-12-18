"""Gold integrity, diagnostic categories, protocol parity and request minimization."""

import json
import os
import subprocess
from collections import Counter

import httpx
import pytest

from benchmarks import check_held_out as bench


@pytest.fixture
def gold():
    return bench.load()


def test_freeze_and_coverage(gold, tmp_path):
    assert bench.LOCK == "da66673402a0eaa4286c379df190c9b2288cd882a1575426ff57bed900215ead"
    assert gold["source_rev"] == "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
    assert len(gold["sources"]) == 27
    series = {s["series"] for s in gold["sources"].values()}
    assert len(series) == 9 and "Core" not in series
    assert Counter(c["expect"] for c in gold["cases"]) == {"fact": 25, "insufficient_evidence": 5}
    assert len({c["q"] for c in gold["cases"]}) == 30
    assert [c["id"] for c in gold["cases"]] == [f"h{i:02d}" for i in range(1, 31)]
    changed = tmp_path / "changed.json"
    changed.write_bytes(bench.FIXTURE.read_bytes() + b" ")
    with pytest.raises(ValueError):
        bench.load(changed)


def test_original_public_cells_when_local_git_objects_exist(gold, docs_repository):
    if not (docs_repository / ".git").exists():
        pytest.skip("Local product documentation repository unavailable")

    def read(path):
        proc = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "-C",
                str(docs_repository),
                "cat-file",
                "blob",
                gold["source_rev"] + ":" + path,
            ],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            timeout=20,
            check=False,
        )
        if proc.returncode:
            pytest.skip("Frozen product documentation objects unavailable")
        return proc.stdout

    catalog = read(gold["catalog"]["path"])
    assert bench.sha(catalog) == gold["catalog"]["sha256"]
    by_name = {p["name"]: p for p in json.loads(catalog)["Products"] if p.get("public") is True}
    for name, source in gold["sources"].items():
        raw = read(source["path"])
        bench.verify_source(gold, by_name[name], raw)
        with pytest.raises(ValueError):
            bench.verify_source(gold, by_name[name], raw + b"\n")


def fact(gold, case):
    source = gold["sources"][case["product"]]
    return {
        "type": "fact",
        "attribute": case["attribute"],
        "product": case["product"],
        "sku": source["sku"],
        "value": case["answer"],
        "unit": case["unit"],
        "snippet": case["attribute"] + " | " + case["answer"],
        "citation": {
            "collection": gold["collection"],
            "doc_id": "document",
            "revision": 2,
            "asset_id": "asset",
            "line_start": case["line"],
            "line_end": case["line"],
            "header_line": source["header_line"],
            "column": case["column"],
            "source_rev": gold["source_rev"],
            "sha256": source["sha256"],
            "sku": source["sku"],
        },
    }


def test_full_cell_not_just_number_and_required_qualifiers(gold):
    case = gold["cases"][10]
    row = fact(gold, case)
    assert bench.classify(gold, case, row) == "fact"
    for change, expected in (
        ({"product": "Unit ENV-II"}, "wrong_product"),
        ({"sku": "U001-B"}, "wrong_sku"),
        ({"attribute": "气压绝对精度"}, "wrong_attribute"),
        ({"value": "±3.9Pa"}, "wrong_value_or_condition"),
        ({"value": "±3.9Pa (其他模式)"}, "wrong_value_or_condition"),
        ({"unit": None}, "missing_unit"),
        ({"unit": "hPa"}, "wrong_unit"),
        ({"snippet": "±3.9Pa"}, "wrong_summary"),
    ):
        assert bench.classify(gold, case, {**row, **change}) == expected
    for field, bad in [
        ("sha256", "wrong"),
        ("source_rev", "wrong"),
        ("revision", 0),
        ("doc_id", ""),
        ("asset_id", ""),
    ]:
        altered = {**row, "citation": {**row["citation"], field: bad}}
        assert bench.classify(gold, case, altered) == "wrong_source"
    for field in ("line_start", "line_end", "column", "header_line"):
        altered = {**row, "citation": {**row["citation"], field: 1}}
        assert bench.classify(gold, case, altered) == "wrong_cell"


def test_passage_or_later_fact_cannot_replace_top1(gold):
    case = gold["cases"][0]
    row = fact(gold, case)
    passage = {**row, "type": "passage"}
    result = bench.assess(gold, case, {"outcome": "found", "results": [passage, row]})
    assert result["result"] == "passage_only" and result["fact_rank"] == 2
    assert not result["exact_cell_and_summary"]
    assert (
        bench.assess(gold, case, {"outcome": "conflict", "results": [row]})["result"]
        == "unexpected_outcome"
    )
    assert bench.assess(gold, case, {"outcome": "not_found", "results": []})["result"] == "miss"


def test_abstention_requires_matching_indexed_product_and_no_results(gold):
    case = gold["cases"][3]
    response = {
        "outcome": "insufficient_evidence",
        "results": [],
        "total": 0,
        "resolved_filters": {"product": case["product"]},
        "index_status": {"ready": 1},
    }
    assert bench.assess(gold, case, response)["result"] == "abstention"
    for change, expected in (
        ({"degraded": "unavailable"}, "degraded"),
        ({"index_status": {"pending": 1}}, "unbound_abstention"),
        ({"resolved_filters": {"product": "AtomS3R"}}, "unbound_abstention"),
        ({"outcome": "not_found"}, "implicit_miss"),
    ):
        assert bench.assess(gold, case, {**response, **change})["result"] == expected
    positive = {**gold["cases"][0], "product": case["product"]}
    row = fact(gold, positive)
    for kind, status in [("fact", "unsupported_fact"), ("passage", "unverified_lead")]:
        body = {**response, "results": [{**row, "type": kind}], "total": 1}
        assert bench.assess(gold, case, body)["result"] == status


def test_live_client_only_sends_raw_questions_and_compares_protocols(gold, monkeypatch):
    calls = []
    answers = iter(case["q"] for case in gold["cases"] for _ in range(2))

    def handler(request):
        payload = json.loads(request.content)
        mcp = request.url.path == "/mcp"
        calls.append(request.url.path)
        assert mcp or request.url.path == "/api/v1/search"
        if mcp:
            assert payload["method"] == "tools/call" and payload["params"]["name"] == "search"
        args = payload["params"]["arguments"] if mcp else payload
        assert args == {"q": next(answers), "limit": 5}
        body = {"outcome": "not_found", "total": 0, "results": [], "extra": "private-response-marker"}
        if mcp:
            if payload["id"] == 1:
                body["extra"] = "different-private-response-marker"
            body = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "isError": False,
                    "content": [{"text": json.dumps(body)}],
                    "structuredContent": body,
                },
            }
        return httpx.Response(200, json=body)

    def fake_service(evaluator):
        with httpx.Client(
            base_url="https://test.invalid", transport=httpx.MockTransport(handler)
        ) as client:
            report = evaluator(client, {"unrelated": "not part of the holdout"})
        assert report["passed"] == 0 and report["parity"] == 29
        assert report["http"]["outcomes"] == {"miss": 25, "implicit_miss": 5}
        assert "private-response-marker" not in json.dumps(report)
        return 1

    monkeypatch.setattr(bench, "run_service", fake_service)
    monkeypatch.setattr(bench, "replay", lambda *_: pytest.fail("Unexpected local import"))
    assert bench.main(["--live"]) == 1
    assert calls == ["/api/v1/search", "/mcp"] * 30
