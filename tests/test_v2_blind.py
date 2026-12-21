"""Frozen-source and synthetic protocol checks. No external client is used."""

import json
import subprocess
from collections import Counter
from copy import deepcopy

import httpx
import pytest

from benchmarks import check_v2_blind as bench


def test_lock_and_document_holdout(tmp_path):
    data = bench.load()
    assert bench.LOCK == "72e6b6fa81aafa751ec43ae1bd4d77ddcffd796fb7890c31767721c7b18fc4df"
    assert data["source_rev"] == "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
    cases = data["cases"]
    targets = {e["path"] for c in cases for group in bench._sets(c) for e in group}
    assert len(cases) == len({c["q"] for c in cases}) == len({c["id"] for c in cases}) == 92
    assert len(targets) == 96
    for key in bench.DIMENSIONS:
        assert Counter(c[key] for c in cases) == data["counts"][key]
    assert data["counts"]["expect"] == {
        "specification": 59,
        "body_only": 17,
        "insufficient_evidence": 8,
        "clarify": 8,
    }
    previous = set()
    for name in (
        "core-facts",
        "held-out-products",
        "products-semantic-blind",
        "products-field-blind",
        "products-reserve-blind",
        "products-acceptance-blind",
        "products-transfer-a",
        "products-transfer-b",
    ):
        prior = json.loads(bench.FIXTURE.with_name(name + ".json").read_text(encoding="utf-8"))
        previous.update(e["path"] for e in prior.get("sources", {}).values())
        previous.update(e["path"] for c in prior["cases"] for e in c.get("evidence", []))
    assert len(previous) == 278 and targets.isdisjoint(previous)
    changed = tmp_path / "changed.json"
    changed.write_bytes(bench.FIXTURE.read_bytes() + b" ")
    with pytest.raises(ValueError):
        bench.load(changed)


DATA = {"collection": "collection", "source_rev": "a" * 40}
LINE = "| Net weight | 20 g (without case) |"
E = {
    "product": "sample",
    "sku": "K-01",
    "sha256": "b" * 64,
    "path": "sample.md",
    "attribute": "Net weight",
    "column": 2,
    "visible_cell_sha256": bench.sha("20 g (without case)"),
    "key_values": ["20 g"],
    "line": 8,
    "line_chars": len(LINE),
    "line_sha256": bench.sha(LINE),
}
CASE = {
    "id": "hidden",
    "q": "private query",
    "expect": "specification",
    "evidence": [E],
    "group": "single",
    "language": "en",
    "anchor": "sku",
}


def row(e=E, line=LINE, data=DATA):
    ref = {
        "collection": data["collection"],
        "source_rev": data["source_rev"],
        "sha256": e["sha256"],
        "doc_id": "doc",
        "asset_id": "asset",
        "revision": 1,
        "sku": e["sku"],
        "line_start": e["line"],
        "line_end": e["line"],
        "path": e["path"],
    }
    r = {"product": e["product"], "sku": e["sku"], "citation": ref, "type": "passage", "snippet": line}
    if "attribute" in e:
        value = bench._visible(line.split("|")[2])
        ref["column"] = e["column"]
        r.update(
            type="fact", value=value, attribute=e["attribute"], snippet=e["attribute"] + " | " + value
        )
    return r


def body(*rows, outcome="found", **extra):
    return dict(
        outcome=outcome, index_status={"ready": 661}, total=len(rows), results=list(rows), **extra
    )


def test_all_approved_sets_against_immutable_sources(docs_repository, tmp_path):
    if not (docs_repository / ".git").exists():
        pytest.skip("Local documentation checkout unavailable")
    data = bench.load()
    root = tmp_path / "source"
    try:
        plan = bench.stage(docs_repository, root, {**data, "sources": {}})
    except subprocess.CalledProcessError:
        pytest.skip("Pinned product Git objects unavailable")
    assert bench._verify(data, plan, root)["evidence"] == 127
    passed = 0
    for case in data["cases"]:
        for group in bench._sets(case):
            rows = []
            for e in group:
                line = (root / e["path"]).read_text(encoding="utf-8-sig").splitlines()[e["line"] - 1]
                rows.append(row(e, line, data))
            capture = body(*rows)
            if case["expect"] == "insufficient_evidence":
                capture = body(
                    outcome="insufficient_evidence", resolved_filters={"product": group[0]["product"]}
                )
            if case["expect"] == "clarify":
                capture = body(
                    *rows,
                    outcome="ambiguous",
                    clarification="Which model?",
                    candidate_products=[e["product"] for e in group],
                )
            passed += bench.assess(data, case, capture)[0]["passed"]
    assert passed == 92 + 14


def score(response, case=CASE):
    return bench.assess(DATA, case, response)[0]


def test_exact_cell_late_hits_wrong_product_and_passages():
    assert score(body(row()))["structured_first"]
    wrong = dict(row(), sku="K-02")
    late = score(body(wrong, row()))
    assert late["wrong_model_first"] and late["top10_complete"] and not late["passed"]
    assert not score(body(row(line="| Net weight | 20 g (with case) |")))["passed"]
    assert not score(body(row(line="| Net weight | 120 g (without case) |")))["passed"]
    assert not score(body(row(line="| Net weight | 20 g (without case) |"), degraded="index"))["passed"]
    for key, value in (
        ("line_start", 7),
        ("column", True),
        ("path", "other.md"),
        ("doc_id", "../x"),
        ("revision", True),
    ):
        bad = row()
        bad["citation"][key] = value
        assert not score(body(bad))["passed"]
    passage = dict(row(), type="passage", snippet=LINE, review_required=True)
    scored = score(body(passage))
    assert scored["passed"] and scored["first_requires_review"] and not scored["structured_first"]
    assert not score(body(dict(passage, snippet="| Net weight | 20 g (with case) |")))["passed"]


def test_same_product_wrong_packaging_is_separate_from_a_wrong_model():
    first = dict(CASE, group="packaging")
    mirror = dict(first, id="mirror", evidence=[dict(E, line=9, attribute="Gross weight")])
    values = body(row(mirror["evidence"][0]), row())
    counts, _ = bench.assess(dict(DATA, cases=[first, mirror]), first, values)
    assert counts["packaging_swap_first"] and not counts["wrong_model_first"]
    assert counts["top10_complete"] and not counts["first_hit"]


def test_pairs_and_complete_alternatives():
    other = dict(E, line=9, attribute="Gross weight")
    alt = dict(E, line=10, key_values=["two values"])
    del alt["attribute"]
    case = dict(CASE, evidence=[E, other], alternatives=[[alt]])
    assert score(body(row(other), row()), case)["first_complete"]
    assert not score(body(row(other), row()), case)["single_result_complete"]
    assert not score(body(row(), row()), case)["passed"]
    altered = row(other)
    altered["citation"]["revision"] = 2
    assert not score(body(row(), altered), case)["passed"]
    assert score(body(row(alt, "two values")), case)["single_result_complete"]


def test_rejections_need_an_index_and_an_explicit_decision():
    missing = dict(CASE, expect="insufficient_evidence")
    response = body(outcome="insufficient_evidence", resolved_filters={"product": E["product"]})
    assert score(response, missing)["correct_abstentions"]
    for bad in (
        dict(response, index_status={"ready": 0}),
        dict(response, outcome="not_found"),
        dict(response, resolved_filters={}),
        dict(response, results=[row()], total=1),
    ):
        assert not score(bad, missing)["passed"]
    case = dict(CASE, expect="clarify", evidence=[E, dict(E, product="other", sku="K-02")])
    decision = body(outcome="ambiguous", clarification="Which?", candidate_products=["sample", "other"])
    assert score(decision, case)["correct_clarifications"]
    for bad in (
        dict(decision, clarification=""),
        dict(decision, candidate_products=["extra", "other"]),
        dict(decision, results=[row()], total=1),
        dict(decision, index_status={"ready": 1}),
    ):
        assert not score(bad, case)["passed"]


@pytest.mark.parametrize("fault", [None, "score", "bad_rpc", "read", "request"])
def test_transport_and_aggregate_only(fault):
    payload = body(row(), scores={"title": 1, "content": 0.2}, extra="hidden response")
    read = {"text": LINE, "citation": row()["citation"]}
    expected = {"q": CASE["q"], "limit": 10}
    strategy = "local" if fault else None
    if strategy:
        expected["retrieval"] = strategy
    calls = Counter()

    def handle(request):
        if request.url.path == "/api/v1/search":
            assert json.loads(request.content) == expected
            calls["http"] += 1
            return httpx.Response(500 if fault == "request" else 200, json=payload)
        if request.url.path == "/api/v1/docs/doc/revisions/1/text":
            calls["read_http"] += 1
            assert request.url.params["line"] == "8"
            assert request.url.params["limit"] == str(len(LINE))
            return httpx.Response(200, json=read)
        assert request.url.path == "/mcp"
        message = json.loads(request.content)
        arguments = message["params"]["arguments"]
        if message["params"]["name"] == "search":
            calls["mcp"] += 1
            assert arguments == expected
            result = deepcopy(payload)
            if fault == "score":
                result["scores"]["title"] = True
        else:
            assert message["params"]["name"] == "read"
            calls["read_mcp"] += 1
            assert arguments == {
                "doc_id": "doc",
                "revision": 1,
                "asset_id": "asset",
                "line": 8,
                "limit": len(LINE),
            }
            result = deepcopy(read)
            if fault == "read":
                result["text"] = "changed"
        text = "{}" if fault == "bad_rpc" else json.dumps(result)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {
                    "isError": False,
                    "structuredContent": result,
                    "content": [{"type": "text", "text": text}],
                },
            },
        )

    with httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(handle)) as client:
        report = bench.evaluate(client, dict(DATA, cases=[CASE]), retrieval=strategy, read_back=True)
    assert calls["http"] == calls["mcp"] == 1
    assert report["passed"] == int(fault is None)
    assert report["parity"] == int(fault in (None, "read"))
    assert report["request_errors"] == int(fault in ("bad_rpc", "request"))
    assert report["read_back"]["matched"] == int(fault is None)
    assert report["read_back"]["checked"] == calls["read_http"] == calls["read_mcp"] == report["parity"]
    assert report["by_group"]["single"]["passed"] == report["passed"]
    assert all(s not in json.dumps(report) for s in ("hidden", "private", LINE, "localhost", "K-01"))
