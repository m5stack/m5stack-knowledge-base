"""Exercise the standalone reader over TLS, with disposable identities and protocol clients."""

from __future__ import annotations

import asyncio
import io
import json
import runpy
import socket
import ssl
import sys
from zipfile import ZipFile

import httpx
import pytest
from fastapi.responses import JSONResponse
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from kb import catalog, mcp
from kb.app import create_app
from kb.db import transaction
from kb.handbook import Criteria
from tests.test_agent_setup import DRAWING, QUESTION, READER, SKILL, Trial, https_service
from tests.test_integration_archive import NAME, ROUTE, verify

LAN = "--lan-readonly"
MARKER = "local-only-canary"
GUEST = {
    "id": "lan-reader",
    "name": "公司内网",
    "guest": True,
    "scopes": ["files.read", "text.read", "search"],
}


@pytest.fixture
def lan(tmp_path, monkeypatch):
    """Exercise the direct-peer policy. Capture requests before application auth."""
    trial = Trial(tmp_path)
    trial.profile = tmp_path / "lan-readonly.json"
    trial.seen = []
    trial.wait_header = None
    trial.policy = None
    trial.extra_tool = False
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
        monkeypatch.setenv("KB_LAN_HOSTS", f"127.0.0.1:{sock.getsockname()[1]}")
        monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,schematics")
        app = create_app(trial.store)

        @app.middleware("http")
        async def observe(request, call_next):
            path = request.url.path
            if path == "/healthz":
                return await call_next(request)
            body = await request.body()
            credentials = any(h in request.headers for h in ("authorization", "cookie", "x-api-key"))
            trial.seen.append((path, credentials, MARKER.encode() in body))
            # Only the negative test overrides replies. Never add a server-side key.
            if trial.wait_header is not None and path == "/mcp":
                return JSONResponse(
                    {"detail": MARKER}, status_code=429, headers={"Retry-After": trial.wait_header}
                )
            if trial.policy is not None and path == "/api/v1/me":
                return JSONResponse(trial.policy)
            if trial.extra_tool and path == "/mcp" and body:
                packet = json.loads(body)
                if packet["method"] == "tools/list":
                    tools = [{"name": n, "annotations": {"readOnlyHint": True}} for n in READER]
                    tools.append({"name": "write_document"})
                    return JSONResponse(
                        {"jsonrpc": "2.0", "id": packet["id"], "result": {"tools": tools}}
                    )
            return await call_next(request)

        with https_service(app, tmp_path, listener=sock) as (trial.url, trial.ca):
            yield trial


@pytest.fixture
def from_zip(lan):
    response = httpx.get(
        lan.url + ROUTE, verify=ssl.create_default_context(cafile=lan.ca), trust_env=False
    )
    archive = verify(response)
    with ZipFile(io.BytesIO(archive)) as package:
        package.extractall(lan.root / "extracted")
    lan.script = lan.root / "extracted" / NAME / "scripts" / "mcp_client.py"


def unpublish(lan):
    with lan.store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET channel='upload' WHERE id='schematics'")


def test_read_field_allowlist_covers_the_published_schemas():
    bridge = runpy.run_path(str(SKILL / "scripts" / "mcp_client.py"))
    names = set(catalog._FIELDS) | {"from", "to", "detail"}
    names.update(Criteria.model_fields)
    for name in READER:
        names.update(mcp.TOOLS[name][1].model_fields)
    assert names == bridge["READ_FIELDS"]


@pytest.mark.usefixtures("from_zip")
def test_explicit_guest_profile_ignores_inherited_keys_and_verifies_download(lan):
    env = {**lan.env("editor"), "M5KB_BEARER": MARKER, "HTTP_COOKIE": MARKER}
    info = lan.invoke(LAN, "check", "--save-profile", lan.profile, env=env)
    assert info["guest"] is True and info["name"] == GUEST["name"]
    assert info["tools"] == READER
    assert json.loads(lan.profile.read_text()) == {
        "BASE_URL": lan.url,
        "KB_CA_FILE": str(lan.ca),
        "LAN_READONLY": True,
    }
    assert not lan.profile.stat().st_mode & 0o077
    assert (
        lan.invoke(LAN, "check", "--save-profile", lan.profile, env=env, code=1)["error"]
        == "output_exists"
    )
    assert lan.invoke("--profile", lan.profile, "check", env={**env, "BASE_URL": MARKER}) == info
    assert lan.agent(LAN, "check") == info
    found = lan.agent("call", "find_files", stdin=json.dumps(DRAWING))["results"][0]
    output = lan.root / "guest.pdf"
    args = ["get", "--asset-id", found["asset_id"], "--sha256", found["sha256"], "--output", output]
    assert lan.invoke(LAN, *args, env=env)["outcome"] == "verified"
    assert output.read_bytes() == lan.assets["a02"][2] and not output.stat().st_mode & 0o077
    assert lan.agent(*args, code=1)["error"] == "output_exists"
    assert any(path.endswith("/original") for path, _, _ in lan.seen)
    assert not any(auth or leaked for _, auth, leaked in lan.seen)
    lan.profile.chmod(0o644)
    assert lan.agent("check", code=2)["error"] == "private_file_required"


def test_no_implicit_downgrade_or_mixed_profile(lan):
    env = lan.env()
    env.pop("KB_TOKEN_FILE")
    assert (
        lan.invoke("check", env={**env, "LAN_READONLY": "1"}, code=2)["error"]
        == "invalid_configuration"
    )
    for payload in (
        env,
        {**env, "LAN_READONLY": 1},
        {**env, "LAN_READONLY": "true"},
        {**lan.env("editor"), "LAN_READONLY": True},
    ):
        lan.profile.write_text(json.dumps(payload))
        lan.profile.chmod(0o600)
        assert lan.agent("check", code=2)["error"] == "invalid_configuration"
    lan.profile.write_text(json.dumps(lan.env("editor")))
    assert lan.agent(LAN, "check", code=2)["error"] == "incompatible_profile"
    assert not lan.seen
    invalid = lan.root / "invalid"
    invalid.write_text("kb_invalid")
    invalid.chmod(0o600)
    assert lan.invoke("check", env=lan.env("invalid"), code=1) == {"error": "http_error", "status": 401}
    assert lan.seen == [("/mcp", True, False)]
    personal = lan.invoke("check", env=lan.env("editor"))
    assert "guest" not in personal and "write_document" in personal["tools"]


def test_rate_hint_is_numeric_and_does_not_replay_a_request(lan, from_zip):
    for hint in ("3", "60", "61", MARKER, "7, 4", "-1"):
        lan.wait_header = hint
        lan.seen.clear()
        failure = lan.invoke(LAN, "check", env=lan.env(), code=1)
        expected = {"error": "http_error", "status": 429}
        if hint in ("3", "60"):
            expected["retry_after_seconds"] = int(hint)
        assert failure == expected
        assert [entry[0] for entry in lan.seen].count("/mcp") == 1


def test_lan_tls_server_identity_and_tool_contract_fail_closed(lan):
    def failure(env):
        return lan.invoke(LAN, "check", "--save-profile", lan.profile, env=env, code=1)["error"]

    assert failure({**lan.env(), "KB_CA_FILE": ""}) == "certificate_verification_failed"
    assert lan.invoke(LAN, "check", env={**lan.env(), "BASE_URL": "http://127.0.0.1"}, code=2) == {
        "error": "https_required"
    }
    for change in (
        {"guest": False},
        {"id": "personal"},
        {"name": "editor"},
        {"scopes": [*GUEST["scopes"], "write"]},
    ):
        lan.policy = {**GUEST, **change}
        assert failure(lan.env()) == "unexpected_lan_identity"
    assert all(path == "/api/v1/me" for path, _, _ in lan.seen)
    lan.policy = None
    lan.extra_tool = True
    assert failure(lan.env()) == "unexpected_lan_tools"
    unpublish(lan)
    assert failure(lan.env()) == "http_error"
    assert not lan.profile.exists()


def test_bridge_does_not_relay_callers_transport_metadata_or_write_methods(lan):
    def rpc(method, **params):
        return {
            "jsonrpc": "2.0",
            "method": method,
            "id": 9,
            "headers": {"Authorization": MARKER},
            "params": {"_meta": {"cookie": MARKER}, **params},
        }

    packets = [
        rpc("initialize", clientInfo={"name": MARKER}),
        rpc("tools/call", name="search", arguments=QUESTION),
        rpc("tools/call", name="write_document", arguments={"markdown": MARKER}),
        rpc("tools/call", name="get_write_job"),
        rpc("tools/call", name="applicable_rules"),
        rpc("unknown/mutate"),
        rpc("tools/call", name="facts", arguments={"filters": {"Authorization": MARKER}}),
        rpc("tools/call", name="facts", arguments={"headers": {"Cookie": MARKER}}),
    ]
    replies = lan.invoke(LAN, "stdio", stdin="".join(json.dumps(p) + "\n" for p in packets))
    assert replies[1]["result"]["structuredContent"]["outcome"] == "found"
    assert [r["error"]["data"]["error"] for r in replies[2:]] == ["lan_readonly"] * 4 + [
        "invalid_arguments"
    ] * 2
    assert lan.seen == [("/api/v1/me", False, False), ("/mcp", False, False), ("/mcp", False, False)]
    lan.seen.clear()
    rejected = lan.invoke(LAN, "call", "write_document", stdin=json.dumps({"markdown": MARKER}), code=1)
    assert rejected["error"] == "lan_readonly"
    assert not lan.seen


@pytest.mark.usefixtures("from_zip")
def test_search_only_bridge_has_one_tool_and_never_passes_through_other_calls(lan):
    one = "--search-only"
    assert lan.invoke(LAN, one, "check")["tools"] == ["search"]
    assert lan.invoke(one, "check", env=lan.env("editor"))["tools"] == ["search"]
    assert lan.invoke(one, "check", env=lan.env("admin"))["tools"] == []
    packets = [
        ("tools/list", {}),
        ("tools/call", {"name": "search", "arguments": {**QUESTION, "context_chars": 320}}),
        ("tools/call", {"name": "search", "arguments": DRAWING}),
        ("tools/call", {"name": "find_files", "arguments": DRAWING}),
        ("tools/call", {"name": "write_document", "arguments": {"markdown": MARKER}}),
        ("unknown/mutate", {}),
    ]
    data = "".join(
        json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"
        for i, (method, params) in enumerate(packets)
    )
    for args, role in (((LAN, one), "reader"), ((one,), "editor")):
        lan.seen.clear()
        replies = lan.invoke(*args, "stdio", env=lan.env(role), stdin=data)
        assert [t["name"] for t in replies[0]["result"]["tools"]] == ["search"]
        answer = replies[1]["result"]["structuredContent"]["results"][0]
        assert "12MB" in answer["context"]["text"]
        cite = answer["citation"]
        pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
        assert replies[2]["result"]["structuredContent"]["files"]["total"] == 1
        assert all(r["error"]["data"]["error"] == "search_only" for r in replies[3:])
        assert sum(p == "/mcp" for p, _, _ in lan.seen) == 3
        assert not any(marker for _, _, marker in lan.seen)
        text = lan.invoke(*args, "call", "search", env=lan.env(role), stdin=json.dumps({"read": pin}))
        assert "12MB" in text["read"]["text"]
        lan.seen.clear()
        assert (
            lan.invoke(*args, "call", "write_document", env=lan.env(role), code=1)["error"]
            == "search_only"
        )
        assert not lan.seen
    lan.extra_tool = True
    assert lan.invoke(LAN, one, "check", code=1)["error"] == "unexpected_lan_tools"


@pytest.mark.usefixtures("from_zip")
def test_guest_real_sdk_https_and_profile_stdio_parity(lan):
    lan.invoke(LAN, "check", "--save-profile", lan.profile)

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-S", str(lan.script), "--profile", str(lan.profile), "stdio"],
            env=lan.env("editor"),
        )
        async with (
            httpx.AsyncClient(
                verify=ssl.create_default_context(cafile=lan.ca),
                trust_env=False,
                headers={"X-M5KB-Response": "compact"},
            ) as http,
            streamable_http_client(lan.url + "/mcp", http_client=http) as (rx, tx, _),
            ClientSession(rx, tx) as direct,
            stdio_client(params) as (input_stream, output_stream),
            ClientSession(input_stream, output_stream) as bridge,
        ):
            assert await direct.initialize() == await bridge.initialize()
            tools = await direct.list_tools()
            assert tools == await bridge.list_tools() and sorted(t.name for t in tools.tools) == READER
            await bridge.send_ping()

            async def both(tool, args, denied=False):
                first = await direct.call_tool(tool, args)
                assert first == await bridge.call_tool(tool, args)
                assert first.isError == denied
                return first.structuredContent

            assert (await both("facts", QUESTION))["results"][0]["value"] == "12MB"
            cite = (await both("search", QUESTION))["results"][0]["citation"]
            fields = {k: cite[k] for k in ("asset_id", "doc_id", "revision")}
            assert "12MB" in (await both("read", {**fields, "line": cite["line_start"]}))["text"]
            await both("list_files", {"collection": "schematics", "path": ""})
            row = (await both("find_files", DRAWING))["results"][0]
            meta = await both("get_original_file", {"asset_id": row["asset_id"]})
            assert meta["sha256"] == row["sha256"]
            assert (await both("list_files", {"collection": "rules"}, True))["status"] == 403
            assert (await both("search", {**QUESTION, "collections": ["daily-reports"]}, True))[
                "status"
            ] == 403
            with pytest.raises(McpError) as denied:
                await bridge.call_tool("write_document", {"markdown": MARKER})
            assert denied.value.error.data == {"error": "lan_readonly"}
            unpublish(lan)
            with pytest.raises(McpError) as denied:
                await bridge.list_tools()
            assert denied.value.error.data == {"error": "http_error", "status": 403}

    asyncio.run(exercise())
    assert not any(auth or leaked for _, auth, leaked in lan.seen)
