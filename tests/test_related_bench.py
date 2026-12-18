"""Only synthetic fixtures, in-memory HTTP and MCP for optional source scoring."""

import json
from copy import deepcopy

import httpx
import pytest

from benchmarks import check_related as bench

MODEL = "Synthetic Twin"
SKU = "A804"
SCOPE = {"product": MODEL}
EVIDENCE = [
    {
        "product": MODEL,
        "sku": SKU,
        "column": 2,
        "line": 42 + i,
        "attribute": label,
        "key_values": [value],
        "path": "private-path",
        "sha256": "a" * 64,
    }
    for i, (label, value) in enumerate([("Current", "32mA"), ("Voltage", "5V")])
]


def _row(i=0, *, fact=False, **changes):
    e = EVIDENCE[i]
    cite = {
        **{k: e[k] for k in ("path", "sku", "sha256", "column")},
        "source_rev": "private-commit",
        "collection": "products-docs",
        "asset_id": "private-asset",
        "doc_id": "private-doc",
        "revision": 1,
        "line_start": e["line"],
        "line_end": e["line"],
    }
    row = {
        "product": MODEL,
        "sku": SKU,
        "type": "fact" if fact else "passage",
        "review_required": not fact,
        "citation": cite,
        "snippet": e["attribute"] + " | " + e["key_values"][0],
    }
    if fact:
        row.update(attribute=e["attribute"], value=e["key_values"][0])
    return {**row, **changes}


def _reply(outcome="insufficient_evidence", rows=(), **changes):
    return {"outcome": outcome, "results": list(rows), "resolved_filters": SCOPE, **changes}


def _lead(*rows):
    return _reply("found" if rows else "not_found", rows, related=True)


def _run(monkeypatch, pairs, *, labels=None, both=(), alter=None, diagnostic=False, cli=False):
    cases = [
        {
            "id": f"private-id-{i}",
            "q": f"private-question-{i}",
            "expect": (labels or {}).get(i, "specification"),
            "evidence": EVIDENCE if i in both else EVIDENCE[:1],
        }
        for i in range(len(pairs))
    ]
    fixture = {"collection": "products-docs", "source_rev": "private-commit", "cases": cases}
    calls = []
    loaded = []

    def load(suite):
        loaded.append(suite)
        return fixture

    def respond(request):
        envelope = json.loads(request.content)
        mcp = request.url.path == "/mcp"
        if mcp:
            assert envelope["method"] == "tools/call" and envelope["params"]["name"] == "search"
            args = envelope["params"]["arguments"]
        else:
            assert request.url.path == "/api/v1/search"
            args = envelope
        i = next(i for i, c in enumerate(cases) if args["q"] == c["q"])
        related = "related" in args
        assert args == {"q": cases[i]["q"], "limit": 10, **({"related": True} if related else {})}
        assert not related or args["related"] is True
        calls.append((i, mcp, related))
        body = deepcopy(pairs[i][int(related)])
        assert body is not None
        if alter:
            changed = alter(body, mcp, related)
            if changed is not None:
                return changed
        if mcp:
            body = {
                "jsonrpc": "2.0",
                "id": envelope["id"],
                "result": {
                    "isError": False,
                    "structuredContent": body,
                    "content": [{"type": "text", "text": json.dumps(body)}],
                },
            }
        return httpx.Response(200, json=body)

    monkeypatch.setattr(bench.frozen, "load_fixture", load)
    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="https://private-host.invalid"
    ) as client:
        if cli:
            output = {}

            def run(callback):
                output.update(callback(client, {}))
                return 23

            monkeypatch.setattr(bench, "run_service", run)
            assert bench.main(["--live", "--suite", "field", "--all-related"]) == 23
            report = output
        else:
            report = bench.evaluate(client, all_related=diagnostic)
    assert loaded == ["field" if cli else "semantic"]
    serialized = json.dumps(report)
    for secret in ("private-", MODEL, SKU, "32mA", "https://", "Voltage"):
        assert secret not in serialized
    return report, calls


def test_source_recovery_is_not_answer_recovery(monkeypatch):
    pairs = [
        (_reply("found", [_row(fact=True)]), None),
        (_reply("found", [_row()]), None),
        (_reply(), _lead(_row())),
        (
            _reply("not_found", resolved_filters={"sku": SKU}),
            _lead(_row(snippet="noise"), _row(1), _row()),
        ),
        (_reply(resolved_filters={}), None),
        (_reply(), _lead(_row())),
        (_reply("ambiguous", clarification="private-clarification"), None),
        (_reply(), _lead(_row(snippet="noise"))),
        (_reply("conflict"), None),
    ]
    report, calls = _run(
        monkeypatch,
        pairs,
        labels={1: "body_only", 5: "insufficient_evidence", 6: "clarify", 7: "insufficient_evidence"},
        both=[3],
    )
    assert report["total"] == report["chain_parity"] == 9
    assert report["passed"] == report["ordinary"]["passed"] == 5
    before, extra, after = [report[k] for k in ("ordinary", "optional", "after_optional")]
    assert before["positive_total"] == 6 and before["negative_total"] == 3
    assert before["first_complete"] == before["top10_complete"] == 2
    assert before["first_with_review"] == before["top10_with_review"] == 1
    assert extra["traffic"]["attempts"] == extra["traffic"]["parity"] == 4
    assert extra["eligible_fraction"] == round(4 / 9, 6)
    assert extra["first_complete"] == extra["first_with_review"] == 1
    assert extra["top10_complete"] == extra["top10_with_review"] == 2
    assert extra["confirmed_top10"] == 0
    assert after["first_complete"] == 3 and after["top10_complete"] == 4
    assert after["confirmed_first"] == after["confirmed_top10"] == 1
    assert after["missing_source_top10"] == 2 and after["missing_confirmation_top10"] == 5
    assert after["negative_with_clues"] == 2 and after["negative_with_matching_clues"] == 1
    assert [i for i, _, related in calls if related] == [2, 2, 3, 3, 5, 5, 7, 7]


@pytest.mark.parametrize(
    "response",
    [
        _reply("found"),
        _reply("ambiguous"),
        _reply("conflict"),
        _reply(degraded="unavailable"),
        _reply(related=True),
        _reply(resolved_filters=None),
        _reply(resolved_filters={}),
        _reply(resolved_filters={"product": "  "}),
        _reply(resolved_filters={"sku": False}),
        *[
            _reply(resolved_filters={**SCOPE, field: value})
            for field, value in [("attribute", "weight"), ("series", "A"), ("products", [])]
        ],
    ],
)
def test_no_extra_request_outside_gate(monkeypatch, response):
    report, calls = _run(monkeypatch, [(response, None)])
    assert len(calls) == 2 and report["optional"]["traffic"]["attempts"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        _reply("found", [_row()]),
        {**_lead(_row()), "related": 1},
        _lead(_row(fact=True)),
        _lead(_row(review_required=1)),
        _lead(_row(review_required=False)),
        _lead(_row(value=None)),
        _lead(_row(attribute="test")),
        _lead(_row(matched_keys=[])),
        _lead(_row(citation=None)),
        {**_lead(_row()), "degraded": "private-error"},
        {**_lead(_row()), "outcome": "not_found"},
        {**_lead(), "outcome": "found"},
        {**_lead(), "total": 1},
        {**_lead(_row()), "total": 0},
        _lead(*[_row() for _ in range(11)]),
        {**_lead(_row()), "resolved_filters": {"product": "Different"}},
        {**_lead(_row()), "resolved_filters": {"sku": "NotTheOriginal"}},
        {**_lead(_row()), "resolved_filters": {**SCOPE, "series": "Other"}},
    ],
)
def test_related_contract_violation_never_earns_credit(monkeypatch, bad):
    report, _ = _run(monkeypatch, [(_reply(), bad)])
    assert report["after_optional"]["top10_complete"] == 0
    traffic = report["optional"]["traffic"]
    assert traffic["http_invalid_contract"] == traffic["mcp_invalid_contract"] == 1
    assert report["chain_parity"] == 1


def test_source_identity_distinct_coverage_and_no_cross_response_union(monkeypatch):
    wrong_source = _row()
    wrong_source["citation"]["sha256"] = "b" * 64
    report, _ = _run(
        monkeypatch,
        [
            (_reply(), _lead(wrong_source)),
            (_reply(), _lead(_row(snippet="Current | 132mA"))),
            (_reply(), _lead(_row(1, snippet="Current | 32mA"))),
            (_reply(rows=[_row()]), _lead(_row(1))),
            (_reply(), _lead(_row(), _row())),
            (_reply(), _lead(_row(1), _row())),
            (_reply(), _lead(_row(product="Different"))),
            (_reply(), _lead()),
        ],
        both=[3, 4, 5],
    )
    after = report["after_optional"]
    assert after["first_complete"] == after["top10_complete"] == 1
    assert after["wrong_model_first"] == after["wrong_model_top10"] == 1
    traffic = report["optional"]["traffic"]
    assert traffic["http_invalid_contract"] == 1
    assert traffic["found"] == 6 and traffic["not_found"] == 1


def test_primary_must_not_silently_return_optional_results(monkeypatch):
    report, calls = _run(monkeypatch, [(_lead(_row()), None)])
    assert len(calls) == 2 and report["passed"] == 0
    assert report["ordinary"]["traffic"]["http_invalid_contract"] == 1
    assert report["ordinary"]["first_complete"] == 0


def test_abstention_stays_distinct_from_untrusted_secondary_payload(monkeypatch):
    report, _ = _run(
        monkeypatch, [(_reply(), _lead(_row(fact=True)))], labels={0: "insufficient_evidence"}
    )
    assert report["ordinary"]["passed"] == 1
    assert report["passed"] == 0 and report["after_optional"]["negative_with_clues"] == 0


def test_primary_failure_does_not_authorize_a_replay_on_that_protocol(monkeypatch):
    def alter(_body, mcp, related):
        if not mcp and not related:
            return httpx.Response(503, text="private-failure")

    report, calls = _run(monkeypatch, [(_reply(), _lead(_row()))], alter=alter)
    assert calls == [(0, False, False), (0, True, False), (0, True, True)]
    assert report["ordinary"]["traffic"]["http_errors"] == 1
    assert report["optional"]["traffic"]["both"] == 0
    assert report["chain_parity"] == report["after_optional"]["top10_complete"] == 0


def test_wrong_models_are_reported_on_either_protocol_only_once(monkeypatch):
    def alter(body, mcp, related):
        if mcp:
            body["results"][0]["sku"] = "Other"

    report, _ = _run(monkeypatch, [(_reply(rows=[_row()]), _lead(_row()))], alter=alter)
    for key in ("ordinary", "optional", "after_optional"):
        assert report[key]["wrong_model_first"] == report[key]["wrong_model_top10"] == 1
        assert report[key]["first_complete"] == 0


@pytest.mark.parametrize("failure", ["different_raw", "timeout", "bad_rpc", "different_gate"])
def test_each_protocol_follows_its_own_gate_and_requires_full_parity(monkeypatch, failure):
    def alter(body, mcp, related):
        if failure == "different_gate" and mcp and not related:
            body["outcome"] = "conflict"
        if related:
            if failure == "different_raw":
                body["metadata"] = {"private-nested": True if mcp else 1}
            if failure == "timeout" and not mcp:
                raise httpx.ConnectTimeout("private-error")
            if failure == "bad_rpc" and mcp:
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "isError": False,
                            "structuredContent": body,
                            "content": [{"text": "{}"}],
                        },
                    },
                )

    report, calls = _run(monkeypatch, [(_reply(), _lead(_row()))], alter=alter)
    assert report["after_optional"]["first_complete"] == report["chain_parity"] == 0
    traffic = report["optional"]["traffic"]
    assert traffic["parity"] == 0 and traffic["http_calls"] == 1
    assert traffic["mcp_calls"] == int(failure != "different_gate")
    assert traffic["http_errors"] == int(failure == "timeout")
    assert traffic["mcp_errors"] == int(failure == "bad_rpc")
    assert len(calls) == 3 + int(failure != "different_gate")


def test_cli_diagnostic_does_not_replace_the_workflow(monkeypatch):
    pairs = [
        (_reply("found", [_row(fact=True)]), _lead(_row())),
        (_reply(), _lead(_row())),
        (_reply(), _lead(_row())),
        (_reply(resolved_filters={"products": [MODEL]}), None),
        (_reply(degraded=True), None),
    ]
    labels = {2: "insufficient_evidence"}
    normal, original_calls = _run(monkeypatch, pairs, labels=labels)
    report, calls = _run(monkeypatch, pairs, labels=labels, cli=True)
    separate = report.pop("all_related")
    assert report.pop("suite") == "field"
    normal.pop("suite")
    assert report == normal
    assert calls[: len(original_calls)] == original_calls
    assert [i for i, _, _ in calls[len(original_calls) :]] == [0, 0, 1, 1]
    assert separate["positive_total"] == separate["first_with_review"] == 2
    assert separate["negative_total"] == separate["confirmed_top10"] == 0
