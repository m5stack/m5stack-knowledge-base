"""Exercise the installed-project command surface against a disposable HTTPS LAN."""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys

import pytest
from fastapi.responses import JSONResponse, RedirectResponse

from kb.access import revoke
from kb.app import create_app
from kb.db import transaction
from tests.test_agent_setup import DRAWING, QUESTION, Trial, https_service

LAN = "--lan-readonly"
ME = "/api/v1/me"


@pytest.fixture
def service(tmp_path, monkeypatch):
    trial = Trial(tmp_path)
    trial.seen = []
    trial.failure = None
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
        monkeypatch.setenv("KB_LAN_HOSTS", f"127.0.0.1:{listener.getsockname()[1]}")
        monkeypatch.setenv("KB_LAN_COLLECTIONS", "schematics,products-docs")
        app = create_app(trial.store)

        @app.middleware("http")
        async def capture(request, call_next):
            path = request.url.path
            if path == "/healthz":
                return await call_next(request)
            body = await request.body()
            auth = any(
                key in request.headers for key in ("authorization", "proxy-authorization", "cookie")
            )
            leaked = b"lan_readonly" in body or "lan_readonly" in request.query_params
            trial.seen.append((path, auth, leaked))
            if path == ME:
                if trial.failure == "redirect":
                    return RedirectResponse("/not-allowed")
                if trial.failure == "personal":
                    return JSONResponse({"guest": False, "name": "editor"})
            response = await call_next(request)
            # Even an unsolicited cookie must not appear on the next request.
            if not auth:
                response.set_cookie("kb_session", "invalid", secure=True)
            return response

        with https_service(app, tmp_path, listener=listener) as (trial.url, trial.ca):
            yield trial


def invoke(trial, *args, stdin="", code=0, env=None):
    result = subprocess.run(
        [sys.executable, "-m", "kb.cli", *args],
        env=trial.env("editor") if env is None else env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    text = result.stdout + result.stderr
    assert not any(k["token"] in text for k in trial.keys.values())
    assert all(private not in text for private in (str(trial.root), trial.url, "Traceback"))
    assert result.returncode == code, text
    assert not (result.stderr if not code or (args[0] == "query" and code == 1) else result.stdout)
    return json.loads(text)


@pytest.mark.parametrize("mcp", [False, True], ids=["http", "mcp"])
def test_published_query_find_read_and_pinned_download(service, mcp):
    mode = [LAN, *(["--mcp"] if mcp else [])]
    env = service.env()
    env.pop("KB_TOKEN_FILE")
    filters = json.dumps(DRAWING["filters"])
    combined = invoke(
        service,
        "query",
        *mode,
        QUESTION["q"],
        "--facts",
        "--retrieval",
        "local",
        "--collection",
        "products-docs",
        "--files",
        DRAWING["q"],
        "--file-collection",
        "schematics",
        "--file-filters",
        filters,
        env=env,
    )
    assert combined["content"]["results"][0]["value"] == "12MB"
    assert combined["content"]["retrieval"]["route"] == "local"
    read = invoke(service, "read", "--from-query", "1", *mode, stdin=json.dumps(combined))
    assert read["citation"]["asset_id"] == combined["content"]["results"][0]["citation"]["asset_id"]
    assert "12MB" in read["text"]
    files = invoke(
        service,
        "find",
        "--q",
        DRAWING["q"],
        "--collection",
        "schematics",
        "--filters",
        filters,
        *mode,
        env={**env, "KB_TOKEN_FILE": str(service.root / "absent")},
    )
    assert files == combined["files"]
    (item,) = files["results"]
    target = service.root / "chosen.pdf"
    args = [
        "get",
        *mode,
        "--asset-id",
        item["asset_id"],
        "--sha256",
        item["sha256"],
        "--output",
        target,
    ]
    receipt = invoke(service, *args)
    assert receipt["outcome"] == "verified" and receipt["sha256"] == item["sha256"]
    assert target.read_bytes() == service.assets["a02"][2]
    assert not target.stat().st_mode & 0o077
    assert invoke(service, *args, code=1)["error"] == "output_exists"
    assert any(path.endswith("/original") for path, _, _ in service.seen)
    assert any(path == "/mcp" for path, _, _ in service.seen) == mcp
    assert not any(auth or leak for _, auth, leak in service.seen)


@pytest.mark.parametrize("mcp", [False, True], ids=["http", "mcp"])
def test_unpublished_data_denied_even_with_an_inherited_key(service, mcp):
    mode = [LAN, *(["--mcp"] if mcp else [])]
    result = invoke(
        service,
        "query",
        QUESTION["q"],
        *mode,
        "--retrieval",
        "local",
        "--files",
        DRAWING["q"],
        "--file-collection",
        "datasheets",
        code=1,
    )
    assert result["content"]["outcome"] == "found"
    assert result["files"]["outcome"] == "denied" and result["files"]["status"] == 403
    assert (
        invoke(service, "find", *mode, "--q", "hidden", "--collection", "rules", code=1)["status"]
        == 403
    )
    _, meta, data = service.assets["a04"]
    assert (
        invoke(service, "read", *mode, "--doc-id", meta["doc_id"], "--revision", "1", code=1)["status"]
        == 404
    )
    output = service.root / "hidden"
    assert (
        invoke(
            service,
            "get",
            *mode,
            "--asset-id",
            meta["asset_id"],
            "--sha256",
            hashlib.sha256(data).hexdigest(),
            "--output",
            output,
            code=1,
        )["status"]
        == 404
    )
    assert not output.exists() and not any(p.endswith("/original") for p, _, _ in service.seen)
    assert not any(auth or leak for _, auth, leak in service.seen)


def test_no_implicit_guest_or_retry_after_personal_revocation(service):
    env = service.env()
    key = env.pop("KB_TOKEN_FILE")
    for args in (
        ["query", QUESTION["q"]],
        ["find", "--q", DRAWING["q"]],
        ["read", "--doc-id", "d", "--revision", "1"],
        ["get", "--asset-id", "a", "--sha256", "0" * 64, "--output", service.root / "unused"],
    ):
        config = invoke(service, *args, code=2, env={**env, "LAN_READONLY": "1"})
        assert config["error"] == "invalid_configuration"
        assert "KB_TOKEN_FILE" in config["hint"] and LAN in config["hint"]
    assert not service.seen
    args = ["query", QUESTION["q"], "--facts"]
    personal = {**env, "KB_TOKEN_FILE": key}
    assert invoke(service, *args, env=personal)["content"]["outcome"] == "found"
    with service.store.connect() as db, transaction(db):
        revoke(db, "test", service.keys["reader"]["id"])
    rejected = invoke(service, *args, code=1, env=personal)
    assert rejected["content"]["outcome"] == "denied" and rejected["content"]["status"] == 401
    assert service.seen == [("/api/v1/facts", True, False)] * 2


def test_guest_requires_verified_https_and_a_real_guest_before_forwarding(service):
    args = ["find", LAN, "--q", DRAWING["q"]]
    assert (
        invoke(service, *args, code=2, env={**service.env(), "BASE_URL": "http://localhost"})["error"]
        == "invalid_configuration"
    )
    assert (
        invoke(service, *args, code=1, env={**service.env(), "KB_CA_FILE": ""})["error"]
        == "transport_error"
    )
    assert not service.seen
    service.failure = "personal"
    assert invoke(service, *args, code=1)["error"] == "unexpected_lan_identity"
    service.failure = "redirect"
    assert invoke(service, *args, code=1)["status"] == 307
    assert service.seen == [(ME, False, False)] * 2
