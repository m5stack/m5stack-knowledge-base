"""Only a confirmed local action can change a bound serving policy."""

import json
import sys
from contextlib import ExitStack

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb import cli, review_policy
from kb.app import create_app
from kb.db import Store, canonical, generation
from kb.recovery import backup, restore
from kb.review_policy import configure

PDF = "KB_PDF_REVIEW_FILE"
GUIDE = "KB_GUIDE_REVIEW_FILE"


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_HOME", str(tmp_path / "db"))
    monkeypatch.delenv(PDF, raising=False)
    monkeypatch.delenv(GUIDE, raising=False)
    Store.from_env().migrate()

    def load(pdf="source_only", guide="wrong_product"):
        for name, mode, values in (
            (PDF, pdf, {"b" * 64: "approved", "a" * 64: pdf}),
            (GUIDE, guide, {"ja/例.md": {"b" * 64: "approved", "a" * 64: guide}}),
        ):
            if mode:
                path = tmp_path / name
                path.write_text(json.dumps(values), encoding="utf-8")
                monkeypatch.setenv(name, str(path))
            else:
                monkeypatch.delenv(name, raising=False)
        return Store.from_env()

    return load


def bind(store):
    plan = configure(store)
    return configure(store, plan["head"], plan["candidate"])


def test_legacy_preview_and_atomic_cli_binding(library, tmp_path, monkeypatch, capsys):
    def command(*args):
        monkeypatch.setattr(sys, "argv", ["kb", "review-policy", *args])
        cli.main()
        return json.loads(capsys.readouterr().out)

    assert command()["candidate"] is None
    with TestClient(create_app()) as client:
        assert client.get("/healthz").status_code == 200
    store = library()
    plan = command()
    assert plan == configure(store) and plan["head"] == "unbound"
    assert "a" * 64 not in str(plan) and "例" not in str(plan)
    with store.connect() as db:
        before = generation(db)
    for name in (PDF, GUIDE):
        moved = tmp_path / (name + ".json")
        moved.write_text(canonical(json.loads((tmp_path / name).read_bytes())), encoding="utf-8")
        monkeypatch.setenv(name, str(moved))
    applied = command("--expect", "unbound", "--apply", plan["candidate"])
    assert applied["loaded"] == applied["bound"] == plan["loaded"]
    assert applied == bind(store)
    with store.connect() as db:
        assert generation(db) == (before.catalog + 1, before.index)
        assert (
            db.execute("SELECT count(*) FROM audit WHERE action='review-policy.bind'").fetchone()[0]
            == 1
        )
    with TestClient(create_app()) as client:
        monkeypatch.setattr(review_policy, "_loaded", lambda _: pytest.fail("per-request hashing"))
        assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("missing", [(None, None), (None, "wrong_product"), ("source_only", None)])
def test_cannot_drop_a_binding_or_open_any_listener(library, monkeypatch, missing):
    plan = bind(library())
    store = library(*missing)
    assert configure(store)["candidate"] is None
    with pytest.raises(HTTPException, match="Missing"):
        configure(store, plan["head"], plan["candidate"])
    with pytest.raises(HTTPException, match="mismatch"):
        create_app(store)
    monkeypatch.setattr(sys, "argv", ["kb", "serve"])
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **kw: pytest.fail("opened listener"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_change_requires_both_digests_and_explicit_reversion_has_new_head(library):
    first = library()
    plan = bind(first)
    app = create_app()
    second = library("approved")
    with pytest.raises(HTTPException, match="mismatch"):
        create_app()
    with pytest.raises(HTTPException, match="changed review"):
        configure(second, plan["head"], plan["candidate"])
    with pytest.raises(HTTPException, match="both"):
        configure(second, apply=configure(second)["candidate"])
    bind(second)
    with pytest.raises(HTTPException, match="mismatch"), TestClient(app):
        pytest.fail("preloaded application used stale decisions")
    returned = bind(library())
    assert returned["bound"] == plan["bound"] and returned["head"] != plan["head"]
    with pytest.raises(HTTPException, match="policy changed"):
        configure(second, plan["head"], configure(second)["candidate"])


@pytest.mark.parametrize("flags", [[], ["--watch"], ["--status"]])
def test_missing_review_stops_title_cli_before_runtime(library, monkeypatch, flags):
    from kb import models, vectors

    bind(library())
    library(None, None)
    monkeypatch.setattr(sys, "argv", ["kb", "titles", *flags])
    monkeypatch.setattr(models, "Runtime", lambda *a: pytest.fail("created model runtime"))
    monkeypatch.setattr(vectors, "maintain", lambda *a: pytest.fail("started title watcher"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize("bad_grant", [True, False])
def test_locked_startup_rechecks_both_decisions_and_lan_before_use(
    library, monkeypatch, valid, bad_grant
):
    store = library()
    bind(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", "testserver")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "rules" if bad_grant else "products-docs")
    if not valid:
        monkeypatch.delenv(PDF)
    with ExitStack() as locks:
        writer = locks.enter_context(store.connect())
        writer.execute("PRAGMA locking_mode=EXCLUSIVE")
        writer.execute("BEGIN EXCLUSIVE")
        with TestClient(create_app(), client=("127.0.0.1", 1357)) as client:
            # A static route must not turn a database error into an unchecked startup.
            for path in ("/healthz", "/", "/api/v1/me", "/mcp"):
                assert client.get(path).status_code == 503
            locks.close()
            if valid and not bad_grant:
                assert client.get("/healthz").status_code == 200
                assert client.get("/api/v1/me").json()["guest"] is True
            else:
                for path in ("/api/v1/me", "/healthz", "/", "/mcp"):
                    result = client.get(path)
                    assert result.status_code == 503
                    assert result.json() == {"detail": "Library unavailable"}


@pytest.mark.parametrize("initial", [(None, "wrong_product"), ("source_only", None)])
def test_add_second_kind_and_roll_back_an_interrupted_switch(library, monkeypatch, initial):
    store = library(*initial)
    before = bind(store)
    assert len(before["bound"]) == 1
    both = library()
    with pytest.raises(HTTPException, match="mismatch"):
        create_app()
    with monkeypatch.context() as patch:

        def fail(*args):
            raise RuntimeError("interrupted")

        patch.setattr(review_policy, "audit", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            bind(both)
    assert configure(store) == before
    with store.connect() as db:
        assert generation(db) == (1, 0)
    assert set(bind(both)["bound"]) == {"pdf", "guide"}


def test_restore_inherits_latest_without_requiring_a_new_snapshot(library, tmp_path):
    old = tmp_path / "old"
    backup(Store.from_env(), old)
    store = library("approved", "approved")
    bind(store)
    previous = tmp_path / "previous"
    backup(store, previous)
    active = library()
    current = bind(active)
    for saved in (old, previous):
        target = tmp_path / (saved.name + "-restored")
        restore(active, saved, target)
        assert configure(Store(target)) == current
        library(None, None)
        with pytest.raises(HTTPException, match="mismatch"):
            create_app(Store(target))
        library()


def test_reject_stale_or_divergent_authority(library, tmp_path):
    first = library()
    branch = Store(tmp_path / "branch")
    branch.migrate()
    with first.connect() as live, branch.connect() as other:
        live.backup(other)
    bind(first)
    new = library("intranet_only")
    bind(new)
    archive = tmp_path / "archive"
    backup(new, archive)
    target = tmp_path / "out"
    # An unbound, older or independently edited authority must never win.
    for mode in (None, "source_only", "approved"):
        if mode:
            library(mode)
            bind(Store(branch.root))
        other = Store(branch.root)
        with pytest.raises(HTTPException, match="history diverged"):
            restore(other, archive, target)
        assert not target.exists()


def test_cold_verification_needs_no_files_but_restore_checks_them(
    library, tmp_path, monkeypatch, capsys
):
    store = library()
    bind(store)
    archive = tmp_path / "archive"
    pin = backup(store, archive)["manifest_sha256"]
    target = tmp_path / "out"
    missing = library(None, None)
    # An already loaded authority also cannot publish a target lacking its decisions.
    for authority in (missing, store):
        with pytest.raises(HTTPException, match="mismatch"):
            restore(authority, archive, target, expected=pin)
        assert not target.exists()
    monkeypatch.setenv(PDF, str(tmp_path / "offline.json"))
    monkeypatch.setenv("KB_HOME", str(target))
    monkeypatch.setattr(sys, "argv", ["kb", "verify-backup", str(archive), "--manifest-sha256", pin])
    cli.main()
    assert json.loads(capsys.readouterr().out)["pinned"] and not target.exists()


@pytest.mark.parametrize("raw", ["bad", "[]", '[{"pdf":"bad"}]', '[{"other":"' + "a" * 64 + '"}]'])
def test_corrupt_history_cannot_mean_unbound(library, raw):
    store = library()
    with store.connect() as db:
        db.execute("INSERT INTO settings VALUES(?,?)", (review_policy._KEY, raw))
    with pytest.raises(HTTPException, match="Invalid review"):
        create_app(store)
    with pytest.raises(HTTPException, match="Invalid review"):
        bind(store)
