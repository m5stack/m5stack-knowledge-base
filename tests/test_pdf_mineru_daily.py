"""Synthetic scheduler tests. The transport and catalogue are always disconnected."""

import fcntl
import json
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from ops import pdf_mineru_daily as daily

TOKEN = "synthetic-daily"
TODAY = date(2026, 12, 26)


@pytest.fixture
def job(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "cache"
    token = tmp_path / "private"
    token.write_text(TOKEN)
    token.chmod(0o600)
    j = SimpleNamespace(
        cache=dest,
        token=token,
        ledger=dest / "daily-ledger.json",
        state=dest / "daily-status.json",
        pending=dest / "pending.json",
        assets={},
        day=TODAY,
        batches=[],
        fail=set(),
        clients=[],
    )

    def add(pages, *, ocr=False):
        h = f"{len(j.assets) + 1:064x}"
        j.assets[h] = {"sha256": h, "media": {"pages": pages, "ocr_pages": [1] if ocr else []}}
        return h

    def run(limit=20, used=0, *, apply=True, exit_code=None, scope=None):
        args = [str(dest), "--pages", str(limit), "--used-today", str(used), "--token-file", str(token)]
        if scope:
            args.extend(["--scope", str(scope)])
        if apply:
            args.append("--apply")
        if exit_code is None:
            daily.main(args)
        else:
            with pytest.raises(SystemExit) as stopped:
                daily.main(args)
            assert stopped.value.code == exit_code
        logs = capsys.readouterr()
        assert TOKEN not in logs.out + logs.err and str(tmp_path) not in logs.out + logs.err
        assert all(h not in logs.out for h in j.assets)
        events = [json.loads(s) for s in logs.out.splitlines()]
        return events[-1]

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        j.clients.append(kwargs)
        return nullcontext(None)

    def batch(client, key, store, assets, cache):
        assert key == TOKEN and cache == dest
        print("simulated library log " + TOKEN)
        hashes = [a["sha256"] for a in assets]
        assert 1 <= len(hashes) <= 8
        j.batches.append(hashes)
        ledger = json.loads(j.ledger.read_bytes())
        assert ledger["date"] == j.day.isoformat()
        for a in assets:
            h = a["sha256"]
            assert ledger["attempts"][h] == a["media"]["pages"]
            if h not in j.fail:
                daily.pdf_mineru.persist(cache, a, {})

    store = SimpleNamespace(connect=lambda: nullcontext(None))
    monkeypatch.setattr(daily, "Store", SimpleNamespace(from_env=lambda: store))
    monkeypatch.setattr(daily, "_today", lambda: j.day)
    monkeypatch.setattr(daily.httpx, "Client", client)
    monkeypatch.setattr(daily.pdf_mineru, "inventory", lambda *_: j.assets)
    monkeypatch.setattr(daily.pdf_mineru, "batch", batch)
    monkeypatch.setattr(daily.pdf_mineru, "collect", lambda *_: pytest.fail("Unexpected resume"))
    j.run, j.add = run, add
    return j


def test_plan_has_no_side_effects_or_token_dependency(job):
    job.token.unlink()
    job.add(1)
    job.add(3)
    s = job.run(3, used=2, apply=False)
    assert s["state"] == "dry_run" and s["remaining_files"] == 2 and s["remaining_pages"] == 4
    assert s["planned_batch_files"] == 1 and s["available_pages"] == 1
    assert not job.cache.exists() and not job.clients
    job.cache.mkdir()
    job.pending.write_text("not touched")
    assert job.run(apply=False)["pending"]
    assert list(job.cache.iterdir()) == [job.pending] and not job.clients


def test_ledger_reuses_reservations_resets_next_day_and_keeps_private_counts(job):
    large = job.add(5)
    first = job.add(3, ocr=True)
    tiny = job.add(1)
    s = job.run(7, used=3)
    assert job.batches == [[first, tiny]]
    assert s["state"] == "quota" and s["used_pages"] == 7 and s["remaining_pages"] == 5
    assert s["success_files"] == 2 and s["success_pages"] == 4
    assert s == json.loads(job.state.read_bytes())
    for path in job.cache.iterdir():
        assert not path.stat().st_mode & 0o077 and TOKEN not in path.read_text()
    for amount in (0, 1, 3):
        assert job.run(7, used=amount)["available_pages"] == 0
    assert job.run(7, used=6)["used_pages"] == 10
    assert len(job.clients) == 1
    job.day += timedelta(days=1)
    s = job.run(7)
    assert s["state"] == "complete" and s["available_pages"] == 2
    assert s["success_files"] == 1 and s["cached_files"] == 3 and s["cached_pages"] == 9
    assert job.batches == [[first, tiny], [large]]
    assert job.run()["success_files"] == 0
    assert len(job.clients) == 2


def test_single_page_included_batch_cap_and_oversized_accounting(job):
    for _ in range(19):
        job.add(1)
    job.add(501)
    s = job.run(300)
    assert [len(b) for b in job.batches] == [8, 8, 3]
    assert s["state"] == "oversize" and s["oversize_files"] == 1 and s["oversize_pages"] == 501
    assert s["remaining_files"] == 1 and s["remaining_pages"] == 501
    assert s["success_files"] == 19 and s["available_pages"] == 281
    assert job.run(800)["state"] == "complete"


@pytest.mark.parametrize(
    "change",
    [
        {"pages": 6},
        {"sha256": "c" * 64},
        {"model": "wrong"},
        {"hints": None},
        {"hints": {"4": []}},
        {"hints": {"2": [{"text": "foo"}]}},
    ],
)
def test_stale_or_invalid_cache_is_not_counted_as_parsed(job, change):
    job.cache.mkdir()
    h = job.add(3)
    other = job.add(2)
    daily.pdf_mineru.persist(job.cache, job.assets[other], {})
    bad = {"sha256": h, "pages": 3, "model": daily.pdf_mineru.MODEL, "hints": {}} | change
    (job.cache / (h + ".json")).write_text(json.dumps(bad))
    s = job.run()
    assert job.batches == [[h]] and s["state"] == "complete" and s["cached_files"] == 2
    assert s["success_pages"] == 3


def test_provider_failure_waits_until_tomorrow_even_with_unused_budget(job):
    h = job.add(3)
    job.add(2)
    job.fail.add(h)
    s = job.run()
    assert s["state"] == "retry_tomorrow" and s["failed_files"] == 1 and s["failed_pages"] == 3
    assert s["cached_pages"] == 2 and s["used_pages"] == 5
    job.fail.clear()
    assert job.run()["state"] == "retry_tomorrow"
    assert len(job.batches) == 1
    job.day += timedelta(days=1)
    assert job.run()["state"] == "complete"
    assert job.batches[-1] == [h]


def test_crash_before_upload_never_refunds_or_repeats_today(job, monkeypatch):
    h = job.add(3)

    def interrupted(*_):
        assert json.loads(job.ledger.read_text())["attempts"] == {h: 3}
        raise RuntimeError(TOKEN)

    monkeypatch.setattr(daily.pdf_mineru, "batch", interrupted)
    s = job.run(exit_code=1)
    assert s["state"] == "error" and s["failed_files"] == 1 and s["error"] == "RuntimeError"
    assert job.run()["state"] == "retry_tomorrow"
    assert len(job.clients) == 1


def test_resume_revalidates_live_scope_and_skips_cached_parts(job, monkeypatch):
    old = job.add(2)
    other = job.add(3)
    h = job.add(201)

    def interrupted(client, key, store, assets, cache):
        daily.pdf_mineru.persist(cache, job.assets[other], {})
        job.pending.write_text(
            json.dumps(
                {"batch": "synthetic-batch", "keys": {"d0": old, "d1": other, "d2": h, "d2p200": h}}
            )
        )
        raise RuntimeError(TOKEN)

    monkeypatch.setattr(daily.pdf_mineru, "batch", interrupted)
    assert job.run(206, exit_code=1)["pending"]
    del job.assets[old]

    def resume(client, key, batch, pending, cache):
        assert batch == "synthetic-batch" and key == TOKEN
        assert pending == {"d2": job.assets[h], "d2p200": job.assets[h]}
        daily.pdf_mineru.persist(cache, job.assets[h], {})
        job.pending.unlink()

    monkeypatch.setattr(daily.pdf_mineru, "collect", resume)
    s = job.run(206)
    assert s["used_pages"] == 206 and s["success_pages"] == 201 and s["state"] == "complete"
    assert not s["pending"]


def test_cached_only_pending_never_opens_client(job):
    job.cache.mkdir()
    h = job.add(4)
    daily.pdf_mineru.persist(job.cache, job.assets[h], {})
    job.pending.write_text(json.dumps({"batch": "synthetic-batch", "keys": {"d0": h}}))
    assert job.run()["state"] == "complete"
    assert not job.clients and not job.pending.exists()


def test_invalid_private_file_and_overspend_stop_before_upload(job):
    job.add(3)
    job.token.chmod(0o644)
    assert job.run(exit_code=1)["used_pages"] == 0
    assert job.run(3, used=4)["state"] == "quota"
    assert not job.clients


def test_ledger_damage_or_clock_rollback_fails_closed(job):
    job.add(2)
    job.run()
    raw = job.ledger.read_bytes()
    job.day -= timedelta(days=1)
    assert job.run(exit_code=1)["state"] == "error"
    assert job.ledger.read_bytes() == raw
    job.day = TODAY
    for data in (b"{", raw.replace(b": 2", b": -2"), raw.replace(b"{", b'{"date":null,', 1)):
        job.ledger.write_bytes(data)
        assert job.run(exit_code=1)["state"] == "error"
        assert job.ledger.read_bytes() == data
    assert len(job.clients) == 1


def test_busy_lock_prevents_parallel_submission(job):
    job.add(1)
    job.cache.mkdir()
    with (job.cache / "daily.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert job.run()["state"] == "busy"
        assert not job.clients and not job.ledger.exists()


def test_crossing_midnight_stops_new_uploads_but_allows_result_downloads(job, monkeypatch):
    for _ in range(10):
        job.add(1)
    original = daily.pdf_mineru.batch

    def cross(*args):
        original(*args)
        job.day += timedelta(days=1)
        guard = job.clients[0]["event_hooks"]["request"][0]
        guard(SimpleNamespace(method="GET"))
        for method in ("POST", "PUT"):
            with pytest.raises(RuntimeError):
                guard(SimpleNamespace(method=method))

    monkeypatch.setattr(daily.pdf_mineru, "batch", cross)
    s = job.run()
    assert s["state"] == "day_changed" and s["remaining_files"] == 2 and len(job.batches) == 1


def test_prior_day_failures_are_deferred_behind_untried_documents(job):
    bad = job.add(5, ocr=True)
    good = job.add(4)
    job.fail.add(bad)
    assert job.run(5)["failed_files"] == 1
    job.day += timedelta(days=1)
    assert job.run(5)["success_pages"] == 4
    job.fail.clear()
    job.day += timedelta(days=1)
    assert job.run(5)["state"] == "complete"
    assert job.batches == [[bad], [good], [bad]]


def test_previous_checkpoint_partially_recovered_then_expired(job, monkeypatch):
    cached = job.add(3)
    retry = job.add(2)
    original = daily.pdf_mineru.batch

    def interrupted(*_):
        job.pending.write_text(
            json.dumps({"batch": "synthetic-batch", "keys": {"d0": cached, "d1": retry}})
        )
        raise ValueError(TOKEN)

    def expired(*_):
        daily.pdf_mineru.persist(job.cache, job.assets[cached], {})
        raise ValueError(TOKEN)

    monkeypatch.setattr(daily.pdf_mineru, "batch", interrupted)
    assert job.run(5, exit_code=1)["failed_pages"] == 5
    monkeypatch.setattr(daily.pdf_mineru, "collect", expired)
    monkeypatch.setattr(daily.pdf_mineru, "batch", original)
    job.day += timedelta(days=1)
    s = job.run(5)
    assert s["recovery_error"] == "ValueError" and not s["pending"]
    assert s["state"] == "complete" and s["used_pages"] == 2 and s["success_pages"] == 5
    assert job.batches == [[retry]]
    assert (job.cache / "stale-pending.json").is_file()


def test_transient_get_preserves_pending_without_repeated_upload(job, monkeypatch):
    h = job.add(2)
    original = daily.pdf_mineru.batch

    def interrupted(*_):
        job.pending.write_text(json.dumps({"batch": "synthetic-batch", "keys": {"d0": h}}))
        raise ValueError(TOKEN)

    def timeout(*_):
        raise daily.httpx.ReadTimeout(TOKEN)

    monkeypatch.setattr(daily.pdf_mineru, "batch", interrupted)
    assert job.run(exit_code=1)["pending"]
    other = job.add(1)
    monkeypatch.setattr(daily.pdf_mineru, "collect", timeout)
    monkeypatch.setattr(daily.pdf_mineru, "batch", original)
    assert job.run(exit_code=1)["pending"]
    s = job.run()
    assert s["state"] == "retry_tomorrow" and s["used_pages"] == 3 and not s["pending"]
    assert s["recovery_error"] == "ReadTimeout" and s["failed_files"] == 1
    assert job.batches == [[other]]
    job.day += timedelta(days=1)
    assert job.run()["state"] == "complete"
    assert job.batches == [[other], [h]]


def test_supervisor_kills_during_collect_do_not_block_later_runs(job, monkeypatch):
    job.cache.mkdir()
    h = job.add(1)
    job.pending.write_text(json.dumps({"batch": "synthetic-batch", "keys": {"d0": h}}))

    def killed(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(daily.pdf_mineru, "collect", killed)
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            job.run()
        assert job.pending.exists()
        job.day += timedelta(days=1)
    s = job.run()
    assert s["recovery_error"] == "RecoveryExhausted"
    assert s["state"] == "complete" and job.batches == [[h]]


def test_incomplete_split_keeps_charge_and_never_collects_partial_file(job, monkeypatch):
    h = job.add(201)
    original = daily.pdf_mineru.batch

    def interrupted(*_):
        job.pending.write_text(json.dumps({"batch": "synthetic-batch", "keys": {"d0": h}}))
        raise ValueError(TOKEN)

    monkeypatch.setattr(daily.pdf_mineru, "batch", interrupted)
    assert job.run(210, exit_code=1)["pending"]
    monkeypatch.setattr(daily.pdf_mineru, "batch", original)
    s = job.run(210)
    assert s["recovery_error"] == "IncompleteUpload" and s["used_pages"] == 201
    assert not s["pending"] and s["failed_pages"] == 201 and len(job.clients) == 1
    job.day += timedelta(days=1)
    assert job.run(210)["state"] == "complete" and job.batches == [[h]]


def test_invalid_checkpoint_does_not_reset_charge_or_block_unrelated_work(job):
    h = job.add(3)
    good = job.add(1)
    job.fail.add(h)
    assert job.run(3)["failed_files"] == 1
    job.pending.write_bytes(b"{")
    s = job.run(4)
    assert s["state"] == "retry_tomorrow" and s["recovery_error"] == "JSONDecodeError"
    assert s["used_pages"] == 4 and job.batches == [[h], [good]]
    assert (job.cache / "stale-pending.json").read_bytes() == b"{"


def test_frozen_scope_intersects_current_public_inventory(job, tmp_path):
    first, second, new = job.add(3), job.add(1), job.add(1)
    scope = tmp_path / "scope.json"
    scope.write_text(json.dumps({first: 3, second: 2, "d" * 64: 2}))
    state = job.run(scope=scope)
    assert job.batches == [[first]] and new not in job.batches[0]
    assert state["state"] == "withheld" and state["withheld_files"] == 2
    scope.write_text("[]")
    assert job.run(scope=scope, exit_code=1)["state"] == "error"
