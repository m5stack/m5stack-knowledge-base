import httpx

from benchmarks.replay_files import service
from benchmarks.service_load import Sample, summary, timing


def test_cli_keeps_connections_past_default_client_pool_expiry(store, admin, monkeypatch):
    from kb import cli

    settings = {}
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setattr("sys.argv", ["kb", "serve"])
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: settings.update(kwargs))
    monkeypatch.setattr(cli.os, "umask", lambda mode: None)
    cli.main()
    assert 5 < settings["timeout_keep_alive"] <= 30


def test_timing_phase_boundaries_are_opt_in_and_sanitized(store, key, monkeypatch):
    user = key(scopes=["files.read"], files_collections=["products-docs"])
    uri = "/api/v1/files"
    query = {"collection": "products-docs"}
    monkeypatch.delenv("KB_SERVER_TIMING", raising=False)
    with service(store, live=True) as http:
        response = http.get(uri, params=query, headers=user)
        assert response.status_code == 200 and timing(response) == (None, None)
    monkeypatch.setenv("KB_SERVER_TIMING", "1")
    with service(store, live=True) as http:
        response = http.get(uri, params=query)
        assert response.status_code == 401 and "server-timing" not in response.headers
        response = http.get(uri, params=query, headers=user)
        assert response.status_code == 200
        app, audit = timing(response)
        assert app >= 0 and audit >= 0
        response = http.get(uri, params={"collection": "firmware"}, headers=user)
        assert response.status_code == 403 and "server-timing" not in response.headers
    bad = httpx.Response(200, headers={"server-timing": "unknown;dur=1.000, audit;dur=0.200"})
    assert timing(bad) == (None, None)


def test_timing_aggregation_keeps_all_planned_requests():
    result = summary(
        [
            Sample("sample", 0.0, 0.0, 0.01, 0.2, None, 0.045, 0.014),
            Sample("sample", 0.1, 0.1, 0.11, 0.4, "timeout"),
        ],
        1,
        0.4,
    )
    assert result["server_timed"] == 1
    assert result["server_app_ms"]["p99"] == 45
    assert result["server_audit_ms"]["p99"] == 14
    assert result["end_to_end_ms"]["p99"] == 300
    assert result["planned"] == 3 and result["correct"] == 1
    assert result["failures"] == {"timeout": 1, "client_overflow": 1}
