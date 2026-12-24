"""Synthetic replay of both controls. Use real search with a mock embedding provider."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from benchmarks.rank_controls import _ranked, controls
from kb import models, ranking, semantic, vectors
from kb.app import create_app
from tests.test_models import PRODUCTS, seed, settings
from tests.test_semantic import SOURCE, Probe, ask


def _case():
    body = SimpleNamespace(attribute="", limit=1)
    ctx = {"keys": [], "literal": False, "scoped": True, "unknown": [], "rest": "connector details"}
    result = {
        "outcome": "not_found",
        "results": [],
        "total": 0,
        "resolved_filters": {},
        "retrieval": semantic.local("auto", ""),
    }
    return result, body, ctx


def _candidate(number, text="connector details", product="Board"):
    return ranking.Candidate(
        {
            "type": "passage",
            "snippet": text,
            "product": product,
            "citation": {"asset_id": product, "line_start": number, "line_end": number},
        },
        label="Section",
        ranks={"title": number},
        cosine=1 / number,
    )


def test_ranked_follows_pool_order_and_retains_native_scores():
    result, body, ctx = _case()
    choices = [_candidate(2), _candidate(1)]
    choices[0].ranks.update(fts=1)
    _ranked(result, body, ctx, choices)
    (hit,) = result["results"]
    assert result["outcome"] == "found" and result["total"] == 2
    assert hit["citation"] == choices[0].row["citation"] and hit["review_required"]
    assert hit["scores"] == {"rrf": round(choices[0].rrf, 6), "title_cosine": 0.5}
    assert "review_required" not in choices[0].row
    assert "support" not in result["retrieval"]


def test_never_infer_a_product_or_promote_a_partial_comparison():
    result, body, ctx = _case()
    choices = [_candidate(1), _candidate(2, product="Other")]
    ctx["scoped"] = False
    _ranked(result, body, ctx, choices)
    assert not result["results"]
    ctx["scoped"] = True
    result["resolved_filters"]["products"] = ["Board", "Other"]
    _ranked(result, body, ctx, choices)
    assert not result["results"]
    body.limit = 2
    _ranked(result, body, ctx, choices)
    assert result["outcome"] == "found" and result["total"] == 2


def test_incomplete_fields_preserve_facts_and_require_visible_proof():
    result, body, ctx = _case()
    ctx.update(keys=["flash", "psram"], rest="Flash and PSRAM")
    fact = {
        "type": "fact",
        "key": "flash",
        "product": "Board",
        "citation": _candidate(1).row["citation"],
    }
    coverage = {"members": ["Board"], "missing_attributes": {"Board": ["psram"]}}
    result.update(outcome="insufficient_evidence", results=[fact], coverage=coverage, total=1)
    choices = [_candidate(2, "PSRAM: 8 MB")]
    _ranked(result, body, ctx, choices)
    assert result["outcome"] == "insufficient_evidence" and result["results"] == [fact]
    body.limit = 2
    _ranked(result, body, ctx, [_candidate(2, "Optional PSRAM: 8 MB")])
    assert result["coverage"] == coverage and result["results"] == [fact]
    _ranked(result, body, ctx, choices)
    assert result["outcome"] == "found" and result["structured_coverage"] == coverage
    assert result["results"][0] == fact and result["results"][1]["review_required"]
    before = deepcopy(result)
    ctx["literal"] = True
    _ranked(result, body, ctx, [_candidate(4)])
    assert result == before


def test_context_restores_normal_search_on_failure():
    before = (semantic._unjudged, ranking.pool)
    with pytest.raises(ValueError), controls("vector"):
        assert ranking.pool.keywords == {"title_only": True}
        raise ValueError
    assert before == (semantic._unjudged, ranking.pool)
    with pytest.raises(ValueError), controls("legacy"):
        pytest.fail("invalid control")


@pytest.mark.parametrize("strategy", ["vector", "hybrid"])
def test_search_real_headers_and_measurements_without_judge(store, tmp_path, admin, key, strategy):
    probe = Probe()
    cfg = replace(settings(tmp_path), judge=False)
    runtime = models.Runtime(store.root, cfg, transport=httpx.MockTransport(probe))
    seed(store, SOURCE)
    headers = key(scopes=["search"], search_collections=[PRODUCTS])
    assert vectors.refresh(store, runtime)["embedded"] > 0
    probe.requests.clear()
    with TestClient(create_app(replace(store, models=runtime)), headers=headers) as client:
        original = ask(client)
        with controls(strategy):
            body = ask(client)
            assert body["outcome"] == "found" and body["retrieval"]["embedding"]
            assert not body["retrieval"]["judge"]
            (row,) = body["results"]
            assert row["review_required"] and "12.6mA" in row["snippet"]
            assert "DC 5V" in row["table_header"]
            assert row["citation"]["header_line"] < row["citation"]["line_start"]
            assert "jev" not in row["scores"] and "title_cosine" in row["scores"]
            miss = ask(client, "Board Seven 在 12 V 下调到 PX7 档，电流是多少？")
            assert miss["outcome"] == "insufficient_evidence" and not miss["results"]
        assert ask(client) == original
    assert all(req["model"] == models.EMBEDDING for req in probe.requests)


def test_only_hybrid_uses_lexical_nomination_when_cosine_prefers_different_row(monkeypatch):
    title = _candidate(1, "switch").row
    lexical = _candidate(2, "connector").row
    catalog = {ranking.point(r): r for r in (title, lexical)}
    nodes = [
        SimpleNamespace(kind="field", sid="Board", key=i, line=i, label=label)
        for i, label in ((1, "switch"), (2, "connector"))
    ]
    requested = []

    def search(*args, **kwargs):
        requested.append(True)
        return [lexical], 1

    idx = SimpleNamespace(execute=lambda *_: ())
    monkeypatch.setattr(ranking.knowledge, "_passages", search)
    monkeypatch.setattr(ranking, "_raw_candidates", lambda *_: catalog)
    for strategy, top in (("vector", title), ("hybrid", lexical)):
        with controls(strategy):
            choices = ranking.pool(
                idx, {"Board": {}}, "connector", [], [lexical], nodes, {1: 0.85, 2: 0.3}
            )
            result, body, ctx = _case()
            semantic._unjudged(result, body, ctx, choices)
            assert result["results"][0]["citation"] == top["citation"]
            assert result["results"][0]["snippet"] == top["snippet"]
            if strategy == "vector":
                assert not requested and all(set(c.ranks) == {"title"} for c in choices)
            else:
                assert requested == [True]
                assert set(choices[0].ranks) == {"fts", "local", "literal", "title"}
