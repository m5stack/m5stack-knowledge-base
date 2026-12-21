"""Only the dedicated serving process opts into the measured allocation threshold."""

import gc
import sys

import pytest

from kb import cli


def launch(monkeypatch, store):
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setattr(sys, "argv", ["kb", "serve"])
    cli.main()


@pytest.mark.parametrize("value", [None, "7000"])
def test_server_threshold_is_scoped_to_uvicorn(monkeypatch, store, admin, value):
    baseline = gc.get_threshold()
    if value is None:
        monkeypatch.delenv("KB_SERVER_GC_THRESHOLD", raising=False)
    else:
        monkeypatch.setenv("KB_SERVER_GC_THRESHOLD", value)
    calls = []

    def serve(app, **options):
        calls.append(gc.get_threshold())
        raise RuntimeError("server stopped")

    monkeypatch.setattr(cli.uvicorn, "run", serve)
    with pytest.raises(RuntimeError, match="server stopped"):
        launch(monkeypatch, store)
    assert gc.get_threshold() == baseline
    assert calls == [baseline if value is None else (int(value), *baseline[1:])]


@pytest.mark.parametrize("value", ["0", "-1", "huge", "20000001", ""])
def test_invalid_threshold_never_disables_collection(monkeypatch, store, admin, value):
    baseline = gc.get_threshold()
    monkeypatch.setenv("KB_SERVER_GC_THRESHOLD", value)
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: pytest.fail("started server"))
    with pytest.raises(SystemExit) as exc:
        launch(monkeypatch, store)
    assert exc.value.code == 2
    assert gc.get_threshold() == baseline
