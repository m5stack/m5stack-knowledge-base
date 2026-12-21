import asyncio
from argparse import Namespace

import httpx
import pytest

from benchmarks.replay_files import service
from benchmarks.service_load import Sample, summary, timing


def test_load_guest_does_not_reuse_cookies_or_tokens(monkeypatch):
    from benchmarks import service_load

    profile = {
        "id": "lan-reader",
        "name": "公司内网",
        "scopes": ["files.read", "search", "text.read"],
        "guest": True,
    }
    seen = []

    def handle(request):
        seen.append(request.url.path)
        assert not {"cookie", "authorization"} & set(request.headers)
        return httpx.Response(200, json=profile, headers={"Set-Cookie": "session=unsafe; Path=/"})

    async def measure(client, **options):
        await client.post("/mcp")
        return {"passed": True}

    original = httpx.AsyncClient
    monkeypatch.setenv("BASE_URL", "https://kb.example")
    monkeypatch.setenv("KB_TOKEN_FILE", "does-not-exist")
    monkeypatch.delenv("KB_CA_FILE", raising=False)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **opts: original(transport=httpx.MockTransport(handle), **opts)
    )
    monkeypatch.setattr(service_load, "evaluate", measure)
    args = Namespace(lan_readonly=True, concurrency=2)
    assert asyncio.run(service_load.main(args))["identity"] == "lan-reader"
    assert seen == ["/api/v1/me", "/mcp"]
    profile["scopes"].append("write")
    with pytest.raises(ValueError):
        asyncio.run(service_load.main(args))
    monkeypatch.setenv("BASE_URL", "http://localhost")
    with pytest.raises(ValueError):
        asyncio.run(service_load.main(args))
    assert seen == ["/api/v1/me", "/mcp", "/api/v1/me"]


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
