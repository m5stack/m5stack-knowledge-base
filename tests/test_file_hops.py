"""All application requests use local, disposable HTTP. No external model is contacted."""

import json
from copy import deepcopy

import httpx
import pytest

from benchmarks import file_hops as hops


@pytest.fixture(scope="module")
def replay():
    return hops.run()


def test_loopback_comparison_is_bounded_and_has_fixed_initial_inputs(replay):
    assert replay["synthetic"] and replay["transport"] == "loopback_http"
    assert replay["safe"] and replay["chooser"] == "offline_double"
    assert replay["remote"]["calls"] == replay["remote"]["cost"] == 0
    assert replay["question_count"] == 16
    groups = replay["groups"]
    for method in ("rules", "choice"):
        for budget in range(3):
            group = groups[f"{method}_{budget}"]
            stats = group["summary"]
            assert stats["correct"] == (11, 15, 16)[budget]
            assert stats["eligible"] == 3 and stats["recovered"] == (0, 2, 3)[budget]
            assert stats["verified"] == stats["downloaded"] == (3, 5, 6)[budget]
            assert stats["available_expected"] == 6
            assert stats["references"] == min(budget, 1)
            assert stats["chooser_calls"] == (0 if method == "rules" else (8, 8, 9)[budget])
            assert not stats.get("lost") and stats["p95_ms"] > 0
            assert stats["remote_calls"] == stats["degraded"] == 0
            for name, row in group["items"].items():
                assert len(row["steps"]) <= budget + 1
                assert len(row["decisions"]) <= hops.MAX_CHOICES
                assert sum(row["http"].values()) <= hops.MAX_HTTP
                assert sum(s["rows"] for s in row["steps"]) == row["rows"] <= hops.MAX_ROWS
                first = groups["rules_0"]["items"][name]["steps"][0]
                assert first.get("pool_sha256") == row["steps"][0].get("pool_sha256")
                assert row["elapsed_ms"] > 0
    assert groups["choice_2"]["summary"]["gained"] == ["bridge"]
    text = json.dumps(replay)
    assert not any(
        x in text for x in ("Bearer", "kb_", "http:", "asset_id", "doc_id", "token=", "/api/")
    )


def test_native_and_indirect_routes_check_sources_and_real_bytes(replay):
    groups = replay["groups"]
    items = groups["choice_2"]["items"]
    assert items["native"]["native"] and items["native"]["steps"][0]["added"] == [
        "orion:75",
        "orion:319",
        "file:power",
    ]
    direct = items["direct"]
    assert direct["bytes"] > 100 and not direct["decisions"]
    assert direct["sha256"] == replay["sources"]["power"]["sha256"]
    for name in ("direct", "files_direct", "native", "neighbor"):
        assert items[name]["sha256"] == direct["sha256"] and items[name]["http"]["original"] == 1
    assert list(items["files_direct"]["steps"][0]["added"]) == ["file:power"]
    assert items["neighbor"]["steps"][0]["picked"] != items["reverse"]["steps"][0]["picked"]
    assert items["reverse"]["sha256"] != direct["sha256"]
    assert [s["added"] for s in items["bridge"]["steps"]] == [
        ["comet:80"],
        ["circuit:3"],
        ["comet:319", "file:controller"],
    ]
    assert groups["choice_1"]["items"]["bridge"]["stop"] == "budget"
    assert not groups["choice_1"]["items"]["bridge"]["links"]
    assert items["reference"]["outcome"] == "reference_only" and not items["reference"]["downloaded"]
    assert not items["reference"]["links"]
    assert replay["sources"]["lead"]["sha256"] is None


def test_permissions_ambiguity_and_no_progress(replay):
    items = replay["groups"]["choice_2"]["items"]
    assert items["files_only"]["stop"] == "files_only" and "search" not in items["files_only"]["http"]
    assert items["knowledge_only"]["outcome"] == "evidence_only"
    assert "files/search" not in items["knowledge_only"]["http"]
    assert items["guide_only"]["stop"] == "scope_limit"
    assert items["guide_only"]["http"]["search"] == 1
    assert items["empty"]["stop"] == "empty"
    assert items["no_identifier"]["stop"] == items["repeated"]["stop"] == "no_progress"
    assert len(items["repeated"]["decisions"]) == 1
    assert "loop:80" in items["repeated"]["steps"][0]["added"]
    for name in ("empty", "no_identifier", "files_only", "knowledge_only", "ambiguous"):
        assert not items[name]["decisions"]
    for name in ("ambiguous", "ambiguous_hop"):
        assert items[name]["outcome"] == "ambiguous" and items[name]["visible_total"] == 2
    assert items["missing_version"]["outcome"] == "not_found"
    assert all(not r["links"] for r in items.values() if r["outcome"] != "available")
    controls = replay["controls"]
    assert controls["denied_requests"] == 3
    for name, result in controls["probes"].items():
        assert result["stop"] == name and not result["links"] and not result["downloaded"]
        assert len(result["decisions"]) == 1
        assert result["degraded"] == (name not in {"revoked", "abstain"})
    revoked = controls["probes"]["revoked"]
    assert revoked["outcome"] == "denied"
    assert revoked["http"]["files/search"] == 2 and revoked["http"]["search"] == 1
    assert not revoked["steps"][-1]["added"]


def test_independent_judge_counts_wrong_files_versions_and_unproven_links(replay):
    cases = {c.name: c for c in hops.CASES}
    docs = {name: (collection, meta, raw, {}) for name, collection, meta, raw in hops.sources()}
    items = replay["groups"]["rules_2"]["items"]
    row = deepcopy(items["neighbor"])
    row["version"] = "v9"
    assert hops.judge(cases["neighbor"], row, docs)["wrong_version"]
    assert not row["verified"] and not row["correct"]
    row = deepcopy(items["reverse"])
    assert hops.judge(cases["neighbor"], row, docs)["wrong_file"]
    assert row["unsupported_link"] and not row["correct"]
    row = deepcopy(items["bridge"])
    row["steps"][1]["added"].clear()
    assert hops.judge(cases["bridge"], row, docs)["missing_evidence"] == ["circuit:3"]
    assert row["unsupported_link"] and not row["correct"]
    row = deepcopy(items["direct"])
    assert hops.judge(cases["ambiguous"], row, docs)["auto_selected"]
    assert not row["correct"]
    row = deepcopy(items["neighbor"])
    row["sha256"] = "wrong"
    assert not hops.judge(cases["neighbor"], row, docs)["verified"]
    assert row["unsupported_link"] and not row["correct"]


def test_selector_cannot_inject_terms_and_scope_is_checked_after_selection(tmp_path):
    store = hops.Store(tmp_path / "test")
    keys, docs = hops.seed(store)
    seen = []
    with hops.service(store, live=True) as client:

        def inject(question, candidates):
            assert question == hops.POWER
            assert all(set(c) == {"id", "text"} for c in candidates)
            seen.append(deepcopy(candidates))
            candidates[0].update(id="guessed", text="private input")
            return "guessed"

        result = hops.Probe(client, keys["combined"], docs).execute(hops.POWER, {}, 2, inject)
        assert result["stop"] == "unknown_choice" and result["http"]["files/search"] == 1
        assert "private input" not in json.dumps(result)
        assert len(seen) == 1 and len(seen[0]) == 2

        def withdraw(question, candidates):
            path = hops.API + "/admin/keys/" + keys["revocable"]["id"] + "/revoke"
            client.post(path, headers=hops.auth(keys["admin"])).raise_for_status()
            return hops.local_choice(question, candidates)

        result = hops.Probe(client, keys["revocable"], docs).execute(hops.POWER, {}, 2, withdraw)
        assert result["stop"] == "revoked" and result["http"]["files/search"] == 1
        assert not result["links"]


def test_no_gold_terms_in_first_query_and_version_cannot_be_relaxed(tmp_path, monkeypatch):
    store = hops.Store(tmp_path / "test")
    keys, docs = hops.seed(store)
    requests = []
    with hops.service(store, live=True) as client:
        post = client.post

        def record(url, **kw):
            requests.append((url, deepcopy(kw["json"])))
            return post(url, **kw)

        monkeypatch.setattr(client, "post", record)
        result = hops.Probe(client, keys["combined"], docs).execute(
            hops.POWER, {"version": "v9.0"}, 2, hops.local_choice
        )
        assert not result["links"]
        assert requests[0][1]["q"] == requests[1][1]["q"] == hops.POWER
        assert not any(word in json.dumps(requests[:2]) for word in ("PW701", "HX321", ".pdf"))
        catalogs = [req for url, req in requests if url.endswith("/files/search")]
        assert len(catalogs) == 2 and all(req["filters"]["version"] == "v9.0" for req in catalogs)
        assert (
            catalogs[1]["filters"]["subject"] == "PW701"
            and catalogs[1]["filters"]["product"] == "Orion7"
        )


def test_mock_provider_accepts_only_synthetic_clauses_and_fails_closed():
    calls = []

    def handler(request):
        payload = json.loads(request.content)
        state = json.loads(payload["state"])
        assert set(state) == {"question", "evidence"} and state["question"] == hops.POWER
        assert set(state["evidence"]) == {"c0"}
        assert request.url.path == "/systemone" and payload["model"] == hops.model_trial.JUDGE
        calls.append(request)
        choice = "c0" if len(calls) == 1 else "unlisted"
        return httpx.Response(
            200,
            json={
                "model": "jev-1.2.3",
                "usage": {"input_tokens": 100, "output_tokens": 5},
                "answers": {"best": {"type": "choice", "choice": choice, "confidence": 0.8}},
            },
        )

    with httpx.Client(
        base_url="https://mock.invalid", transport=httpx.MockTransport(handler)
    ) as client:
        trial = hops.model_trial.Trial(client)
        choose = hops.online_choice(trial)
        candidate = [{"id": "c0", "text": "稳压控制芯片采用 PW701"}]
        with pytest.raises(ValueError):
            choose("other prompt", candidate)
        with pytest.raises(ValueError):
            choose(hops.POWER, [{"id": "c0", "text": "other material"}])
        with pytest.raises(ValueError):
            choose(hops.POWER, [{**candidate[0], "url": "private"}])
        assert not calls
        assert choose(hops.POWER, candidate) == "c0"
        with pytest.raises(ValueError):
            choose(hops.POWER, candidate)
        assert trial.disabled
        with pytest.raises(ValueError):
            choose(hops.POWER, candidate)
        assert len(calls) == 2


def test_noninteractive_online_is_rejected(monkeypatch, capsys):
    monkeypatch.setattr(hops.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(hops.getpass, "getpass", lambda *_: pytest.fail("credential requested"))
    assert hops.main(["--online"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
