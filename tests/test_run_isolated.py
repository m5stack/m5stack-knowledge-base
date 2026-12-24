"""Only generated documents, a synthetic vector cache and an in-process ASGI app."""

import hashlib
import json
import os
from types import SimpleNamespace

import httpx
import pytest

from benchmarks import run_isolated as runner
from kb import models, ranking, semantic, vectors
from kb.db import canonical, digest
from tests.test_models import DOC, PRODUCTS, seed


@pytest.fixture
def panel(store, admin, tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setenv("KB_HOME", str(shared))
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", PRODUCTS)
    monkeypatch.setenv("KB_LAN_HOSTS", "previous.invalid")
    monkeypatch.setenv("KB_EMBEDDING", "1")
    monkeypatch.setenv("KB_JEV", "1")
    monkeypatch.setattr(vectors, "refresh", lambda *_: pytest.fail("unexpected vector build"))
    runtime = models.Runtime
    transport = httpx.MockTransport(lambda *_: pytest.fail("unexpected provider call"))
    monkeypatch.setattr(
        models, "Runtime", lambda root, settings: runtime(root, settings, transport=transport)
    )
    seed(store, source_rev=runner.comparison.FROZEN)
    signature = [("Board Seven", "D-007", "sample.md", digest(DOC))]
    lock = tmp_path / "synthetic.json"
    lock.write_text(json.dumps({"snapshot_sha256": digest(canonical(signature))}))
    monkeypatch.setattr(runner, "PAGES", 1)
    monkeypatch.setattr(runner.pairs, "QUESTIONS", lock)
    monkeypatch.setattr(runner.pairs, "FROZEN", hashlib.sha256(lock.read_bytes()).hexdigest())
    with store.connect(index=True) as idx:
        keys = {r[0] for r in idx.execute("SELECT text_hash FROM titles")}
    vectors.put(shared, [(key, [1.0] + [0.0] * 767) for key in keys])
    state = tmp_path / "state"
    args = [
        "--live",
        "--isolated-home",
        str(store.root),
        "--bundle",
        str(tmp_path),
        "--state-dir",
        str(state),
        "--run-id",
        "private-name",
    ]
    return SimpleNamespace(shared=shared, state=state, args=args, store=store)


def test_runs_in_order_with_one_scoped_client_and_retains_first_report(panel, monkeypatch, capsys):
    calls = []
    original = semantic._unjudged, ranking.pool

    def compare(client, bundle, state, strategy, jobs, *, retry, run_id):
        store = client.app.state.store
        assert store.root == panel.store.root and store.models.root == panel.shared
        assert str(client.base_url).rstrip("/") == "https://kb-test.internal"
        assert run_id == "private-name" and jobs == 2
        assert state == panel.state / f"{strategy}.sqlite"
        assert all(os.environ[name] == value for name, value in runner.LAN.items())
        assert (semantic._unjudged != original[0]) == (strategy in ("vector", "hybrid"))
        assert (ranking.pool != original[1]) == (strategy == "vector")
        cfg = store.models.settings
        calls.append((strategy, cfg.strategy, cfg.embedding, cfg.judge, client, store.models))
        result = client.post("/api/v1/search", json={"q": "Board Seven", "retrieval": "local"})
        assert result.status_code == 200 and result.json()["retrieval"]["route"] == "local"
        return {
            "strategy": strategy,
            "products": {"passed": 295 if retry else 240},
            "suites": {"pairs": {"passed": 28}},
        }

    monkeypatch.setattr(runner.comparison, "run", compare)
    assert runner.main(panel.args) == 1
    assert [row[:4] for row in calls] == [
        ("local", "legacy", True, True),
        ("legacy", "legacy", True, True),
        ("lexical_jev", "legacy", False, True),
        ("hybrid_jev", "hybrid_jev", True, True),
        ("vector", "legacy", True, False),
        ("hybrid", "legacy", True, False),
    ]
    assert len({row[4:] for row in calls}) == 1
    assert calls[0][-1].http.is_closed
    assert runner.main([*panel.args, "--retry"]) == 0
    assert os.environ["KB_LAN_HOSTS"] == "previous.invalid"
    assert (semantic._unjudged, ranking.pool) == original
    log = capsys.readouterr().out
    assert len(log.splitlines()) == 12 and "private-name" not in log and str(panel.shared) not in log
    for strategy in runner.ORDER:
        for phase, passed in (("first", 240), ("latest", 295)):
            filename = panel.state / f"{strategy}.{phase}.json"
            assert filename.stat().st_mode & 0o077 == 0
            summary = json.loads(filename.read_text())
            assert summary["products"]["passed"] == passed
            assert summary["title_coverage"]["embedded"] > 0
            assert summary["title_coverage"]["pending"] == 0


@pytest.mark.parametrize(
    "failure",
    ["same", "alias", "hardlink", "count", "revision", "signature", "models", "pending", "index"],
)
def test_validation_precedes_every_model_and_query(panel, monkeypatch, capsys, failure):
    monkeypatch.setattr(models, "Runtime", lambda *_: pytest.fail("unexpected runtime"))
    if failure == "same":
        panel.args[2] = str(panel.shared)
    elif failure == "alias":
        alias = panel.shared.parent / "alias"
        alias.symlink_to(panel.shared)
        panel.args[2] = str(alias)
    elif failure == "hardlink":
        os.link(panel.store.root / "manifest.sqlite", panel.shared / "manifest.sqlite")
    elif failure == "count":
        monkeypatch.setattr(runner, "PAGES", 661)
    elif failure == "revision":
        monkeypatch.setattr(runner.comparison, "FROZEN", "0" * 40)
    elif failure == "signature":
        monkeypatch.setattr(runner, "digest", lambda *_: "0" * 64)
    elif failure == "models":
        monkeypatch.setenv("KB_JEV", "0")
    elif failure == "pending":
        monkeypatch.setattr(vectors, "lookup", lambda *_: {})
    elif failure == "index":
        with panel.store.connect(index=True) as idx:
            idx.execute("DELETE FROM title_seals")
    assert runner.main(panel.args) == 2
    assert not panel.state.exists()
    assert json.loads(capsys.readouterr().out) == {"error": "isolated_comparison_failed"}


def test_must_opt_in_without_argument_abbreviations(panel):
    for args in (panel.args[1:], ["--li", *panel.args[1:]]):
        with pytest.raises(SystemExit) as exc:
            runner.main(args)
        assert exc.value.code == 2


def test_checkpoint_and_protocol_path_with_protected_local_evidence(panel, monkeypatch, capsys):
    from tests.test_measure_retrieval import synthetic

    data = synthetic()
    case = data["cases"][0]
    case["q"] = "Board Seven 产品重量是多少？"
    sample = runner.comparison.Question("semantic", 1, case, data)
    monkeypatch.setattr(runner.comparison, "questions", lambda bundle: [sample])
    assert runner.main(panel.args) == 1
    for strategy in runner.ORDER:
        assert (panel.state / f"{strategy}.sqlite").is_file()
        report = json.loads((panel.state / f"{strategy}.first.json").read_text())
        assert report["strategy"] == strategy
        assert report["executed"] == report["products"]["parity"] == 1
        assert report["products"]["http"]["local"] == report["products"]["mcp"]["local"] == 1
        assert report["products"]["errors"] == report["products"]["retryable"] == 0
    assert runner.main([*panel.args, "--retry"]) == 1
    for strategy in runner.ORDER:
        report = json.loads((panel.state / f"{strategy}.latest.json").read_text())
        assert report["attempts"] == 1 and report["executed"] == 0
    assert case["q"] not in capsys.readouterr().out
