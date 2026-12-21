"""Synthetic benchmark plumbing, deliberately independent of the held-out questions."""

import json

import httpx
import pytest

from benchmarks import check_pairs as pairs
from kb.db import digest
from ops.product_sync import Page

SOURCE = "## 规格参数\n| 规格 | 参数 |\n|---|---|\n| 间距 | 2mm |\n| 长度 | A:6mm<br>B:8mm |"
REV = "1" * 40
PAGE = Page(product="Demo", sku="D1", series="mock", path="demo.md", sha256=digest(SOURCE))


def _example(partial=False):
    entry = {
        "product": PAGE.product,
        "sku": PAGE.sku,
        "lang": "en",
        "q": "Demo pitch and " + ("width?" if partial else "length in position B?"),
        "kind": "partial" if partial else "conditions",
        "evidence": [{"line": 4, "label": "间距", "value": "2mm"}],
    }
    if partial:
        entry["missing"] = {"field": "width", "cues": ["宽度"]}
    else:
        entry["evidence"].append(
            {"line": 5, "label": "长度", "value": "A:6mm<br>B:8mm", "focus": "B:8mm"}
        )
    return entry


def test_frozen_checks_and_no_default_requests(monkeypatch, capsys):
    case = pairs._case(PAGE, SOURCE, _example())
    with pytest.raises(ValueError):
        pairs._case(PAGE, "\n" + SOURCE, _example())
    with pytest.raises(ValueError):
        pairs._case(PAGE, SOURCE + "\n宽度为 3mm", _example(True))
    assert digest(pairs.QUESTIONS.read_text(encoding="utf8")) == pairs.FROZEN
    monkeypatch.setattr(pairs, "client", lambda: pytest.fail("offline contacted a service"))
    monkeypatch.setattr(pairs, "corpus", lambda _: (REV, [case]))
    assert pairs.main(["."]) == 0
    summary = capsys.readouterr().out
    assert json.loads(summary)["mode"] == "offline"
    assert case.q not in summary
    for options in (["--live"], ["--retrieval", "auto"]):
        with pytest.raises(SystemExit):
            pairs.main([".", *options])


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "missing",
        "claim",
        "empty",
        "product",
        "revision",
        "line",
        "read",
        "condition",
        "parity",
        "degraded",
        "route",
        "projected",
        "wrong_projection",
        "projection_read",
    ],
)
def test_exact_pair_and_partial(fault):
    partial = fault in {"missing", "claim", "empty"}
    case = pairs._case(PAGE, SOURCE, _example(partial))
    ref = {
        "collection": pairs.COLLECTION,
        "source_rev": REV,
        "sha256": PAGE.sha256,
        "sku": PAGE.sku,
        "doc_id": "d",
        "asset_id": "a",
        "revision": 1,
    }
    rows = []
    for n, name, value in [(4, "间距", "2mm"), (5, "长度", "A:6mm / B:8mm")]:
        cite = dict(ref, column=2, line_start=n, line_end=n)
        rows.append(
            {
                "type": "fact",
                "origin": "spec",
                "product": PAGE.product,
                "sku": PAGE.sku,
                "attribute": name,
                "value": value,
                "snippet": f"{name} | {value}",
                "citation": cite,
            }
        )
    if partial:
        rows = rows[:1] if fault != "empty" else []
    elif fault == "product":
        rows[1]["product"] = "Other"
    elif fault == "revision":
        rows[1]["citation"]["revision"] = 2
    elif fault == "line":
        rows[1]["citation"]["line_end"] += 1
    elif fault in {"projected", "wrong_projection", "projection_read"}:
        rows[1].update(
            type="passage",
            snippet="| 长度 | A:6mm / B:8mm |" if fault != "wrong_projection" else "| 长度 | A:6mm |",
        )
    else:
        rows[1]["matched_condition"] = "A:6mm" if fault == "condition" else "B:8mm"

    def respond(request):
        mcp = request.url.path == "/mcp"
        if mcp:
            call = json.loads(request.content)["params"]
            tool, args = call["name"], call["arguments"]
        elif request.url.path == "/api/v1/search":
            tool, args = "search", json.loads(request.content)
        else:
            assert request.url.path == "/api/v1/docs/d/revisions/1/text"
            tool, args = "read", request.url.params
        if tool == "read":
            n = int(args["line"])
            line = SOURCE.splitlines()[n - 1]
            assert int(args["limit"]) == len(line)
            result = {
                "text": line
                if fault != "read" and not (fault == "projection_read" and n == 5)
                else "other",
                "offset": SOURCE.index(line),
                "total": len(SOURCE),
                "citation": dict(ref, line_start=n, line_end=n),
            }
        else:
            assert tool == "search"
            assert args == {"q": case.q, "retrieval": "auto", "collections": [pairs.COLLECTION]}
            result = {
                "retrieval": {"requested": "local" if fault == "route" else "auto"},
                "results": rows,
                "total": len(rows),
                "outcome": "insufficient_evidence" if partial and fault != "claim" else "found",
            }
            if mcp and fault == "parity":
                result["other"] = "extra"
            if fault == "degraded":
                result["degraded"] = "index_unavailable"
        if mcp:
            result = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"isError": False, "structuredContent": result},
            }
        return httpx.Response(200, json=result)

    with httpx.Client(base_url="https://test.invalid", transport=httpx.MockTransport(respond)) as http:
        summary = pairs.evaluate(http, [case], REV, "search", "auto")
    assert summary["passed"] == int(fault in {"ok", "missing"})
    assert summary["display_passed"] == int(fault in {"ok", "missing", "projected"})
    if fault == "projected":
        for counts in summary["protocols"].values():
            assert counts["verified_lines"] == 1 and counts["display_verified_lines"] == 2
    assert summary["protocols"]["mcp"]["partial_claimed_found"] == int(fault == "claim")
    assert case.q not in json.dumps(summary)
    if fault == "parity":
        assert summary["protocol_parity"] == 0
        assert all(p["passed"] == 1 for p in summary["protocols"].values())
