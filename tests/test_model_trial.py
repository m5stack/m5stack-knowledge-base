"""No provider credentials or external requests are required for these tests."""

import json
import math

import httpx
import pytest

from benchmarks import model_trial as trial


def candidates():
    a = {"id": ("a", 2, 2), "text": "宽度 | 20mm", "label": "宽度"}
    b = {"id": ("a", 3, 3), "text": "重量 | 7g", "label": "重量"}
    case = {
        "id": "sample",
        "q": "A1 多重",
        "expect": "specification",
        "answer": "do not send gold",
        "evidence": [{"line": 3, "sha256": "a", "key_values": ["7g"]}],
    }
    row = {
        "product": "Alpha",
        "sku": "A1",
        "q": case["q"],
        "short": "多重",
        "facts": [a, b],
        "direct": [a],
    }
    return case, row


def fake(request):
    assert request.url.host == "aihubmix.com"
    assert b"do not send gold" not in request.content
    body = json.loads(request.content)
    if request.url.path == "/v1/embeddings":
        assert body["model"] == trial.EMBED and body["dimensions"] == 768
        assert sorted(body["input"]) == sorted(["多重", "宽度", "重量"])
        return httpx.Response(
            200,
            json={
                "model": trial.EMBED,
                "usage": {"prompt_tokens": 17, "completion_tokens": 0},
                "data": [
                    {"index": idx, "embedding": [1.0 if label == "宽度" else -1.0] + [0.0] * 767}
                    for idx, label in reversed(list(enumerate(body["input"])))
                ],
            },
        )
    assert request.url.path == "/v1/systemone"
    assert body["model"] == trial.JUDGE
    state = json.loads(body["state"])
    assert state["product"] == "Alpha" and state["sku"] == "A1"
    return httpx.Response(
        200,
        json={
            "model": "typesafe/jev-1.16-20261216",
            "usage": {"input_tokens": 100, "output_tokens": 25},
            "answers": {
                "best": {
                    "type": "choice",
                    "choice": "c1" if len(state["evidence"]) > 1 else "none",
                    "confidence": 0.65,
                }
            },
        },
    )


def test_trial_scoped_selection_and_isolated_costs():
    case, row = candidates()
    with httpx.Client(base_url=trial.SERVICE, transport=httpx.MockTransport(fake)) as client:
        model = trial.Trial(client)
        result = trial.evaluate([(case, row), (dict(case, id="unbound"), None)], model)
    assert result["call_counts"] == {trial.EMBED: 1, trial.JUDGE: 2}
    assert result["bound"] == 1 and not result["degraded"]
    assert result["totals"]["labels"]["first"] == 1
    assert result["totals"]["combined"]["first"] == 0
    assert result["totals"]["combined"]["complete"] == 1
    assert result["totals"]["combined_jev"]["first"] == 1
    assert result["totals"]["direct_jev"]["complete"] == 0
    assert result["items"][1]["groups"] == {}
    assert all(
        k not in json.dumps(result, ensure_ascii=False) for k in ("Alpha", "多重", "7g", "do not send")
    )
    assert trial.fixture()["counts"]["questions"] == 27


@pytest.mark.parametrize(
    "bad", ["timeout", "unknown", "overspend", "wrong_width", "nonfinite", "redirect"]
)
def test_invalid_or_unavailable_provider_preserves_direct_results(monkeypatch, bad):
    case, row = candidates()
    if bad == "overspend":
        monkeypatch.setattr(trial, "MAX_BYTES", 8)

    def broken(request):
        if bad == "timeout":
            raise httpx.TimeoutException("timeout")
        if bad == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.invalid/"})
        data = fake(request).json()
        if bad == "unknown" and "answers" in data:
            data["answers"]["best"]["choice"] = "unlisted"
        elif bad == "wrong_width":
            data["data"][0]["embedding"].pop()
        elif bad == "nonfinite":
            return httpx.Response(200, content=b'{"model":NaN}')
        return httpx.Response(200, json=data)

    with httpx.Client(base_url=trial.SERVICE, transport=httpx.MockTransport(broken)) as client:
        result = trial.evaluate([(case, row)], trial.Trial(client))
    assert result["degraded"]
    assert result["totals"]["direct"] == trial.evaluate([(case, row)], None)["totals"]["direct"]
    assert "direct_jev" not in result["totals"]
    assert len(result["calls"]) <= 2
    assert len(result["calls"]) == 0 if bad == "overspend" else True


@pytest.mark.parametrize(
    "values", [[0.0] * 768, [1], [1] * 767 + [True], [1] * 767 + [math.inf], [math.nan] * 768]
)
def test_invalid_embeddings_rejected(values):
    with pytest.raises(ValueError):
        trial.vector(values)


def test_offline_and_empty_sets_do_not_call_provider():
    case, row = candidates()
    model = trial.Trial(None)
    assert model.choose(row, []) is None
    result = trial.evaluate([(case, None)], model)
    assert not result["calls"]
    assert not trial.evaluate([(case, row)], None)["remote"]
