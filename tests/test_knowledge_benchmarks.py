"""Keep acceptance answers out of query inputs and response content out of reports."""

import copy
import json
from pathlib import Path

import httpx

from benchmarks import check_facts, check_questions


def dataset():
    return json.loads((Path(__file__).parents[1] / "benchmarks/core-facts.json").read_text())


def test_benchmark_inputs_and_denominators():
    data = dataset()
    cases = data["cases"]
    assert len(cases) == len({x["id"] for x in cases}) == 30
    assert len({x["product"] for x in cases}) == 11
    assert set(data["sources"]) == set(check_questions.CONTROLLERS)
    assert len(data["sources"]) == 29
    calls = []

    def transport(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(503, json={"detail": "Private response text"})

    with httpx.Client(
        transport=httpx.MockTransport(transport), base_url="https://example.invalid"
    ) as client:
        facts = check_facts.evaluate(client, data)
        questions = check_questions.evaluate(client, data)
    assert facts["passed"] == questions["passed"] == 0
    assert len(calls) == 50
    for (path, payload), case in zip(calls[:30], cases):
        assert path == "/api/v1/facts"
        assert payload == {
            "collections": ["products-docs"],
            "filters": {"product": case["product"]},
            "attribute": case["attribute"],
            "limit": 1,
        }
    for (path, payload), (qid, query) in zip(calls[30:], check_questions.questions()):
        assert path == "/api/v1/search"
        assert payload == {"q": query, "limit": 100 if qid == "q9" else 5}
    assert "Private response text" not in json.dumps([facts, questions])


def test_score_rejects_incorrect_values_units_and_citations():
    data = dataset()
    case = next(c for c in data["cases"] if c["id"] == "f12")
    row = {
        "product": "CoreS3",
        "attribute": "电池容量",
        "value": "500mAh",
        "unit": "mAh",
        "citation": {
            "asset_id": "a",
            "doc_id": "d",
            "collection": "products-docs",
            "revision": 1,
            "source_rev": data["source_rev"],
            "sha256": data["sources"]["CoreS3"]["sha256"],
            "line_start": 424,
            "line_end": 424,
            "column": 3,
        },
    }
    result = {"outcome": "found", "results": [row]}
    assert check_facts.assess(data, case, result) == []
    for wrong in ({"unit": "Ah"}, {"value": "1500mAh"}, {"product": "CoreS3-Lite"}):
        assert check_facts.assess(data, case, {**result, "results": [{**row, **wrong}]})
    for wrong in ({"column": 2}, {"sha256": "0" * 64}, {"source_rev": "other"}, {"line_end": 425}):
        changed = copy.deepcopy(result)
        changed["results"][0]["citation"].update(wrong)
        assert check_facts.assess(data, case, changed)
    assert check_facts.assess(data, case, {**result, "outcome": "conflict"}) == ["outcome"]


def test_abstention_not_scored_as_an_answer():
    for key in ("q11", "q12", "s2"):
        outcome = {"outcome": "insufficient_evidence", "results": []}
        assert check_questions.grade(key, outcome, dataset()) == ("INSUFFICIENT_EVIDENCE", [])
        assert check_questions.grade(key, {**outcome, "outcome": "found"}, dataset()) == ("FAIL", [])
        assert check_questions.grade(key, {**outcome, "results": [{}]}, dataset()) == ("FAIL", [])
