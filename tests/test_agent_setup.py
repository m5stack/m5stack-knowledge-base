"""Install only the Skill in a disposable home and exercise a real TLS KB via MCP."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.responses import RedirectResponse, Response
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from benchmarks.replay_files import FIXTURE, seed
from kb.access import Policy, issue, revoke
from kb.app import create_app
from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run

SKILL = Path(__file__).resolve().parents[1] / "skills" / "m5stack-knowledge-base"
QUESTION = {"q": "DemoBoard 的 Flash 多大"}
DRAWING = {"q": "DemoBoard 原理图", "filters": {"hardware_version": "v2.0"}}
READER = ["facts", "find_files", "get_original_file", "list_files", "read", "search"]


def certificate(root):
    # cryptography comes with the locked MCP SDK. No global trust-store changes.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test KB")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
        .sign(key, hashes.SHA256())
    )
    crt, pem = root / "test.crt", root / "test.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return crt, pem


@contextmanager
def https_service(app, root, *, listener=None):
    crt, key = certificate(root)
    config = uvicorn.Config(
        app,
        access_log=False,
        log_config=None,
        ws="none",
        lifespan="off",
        ssl_certfile=str(crt),
        ssl_keyfile=str(key),
    )
    # LAN guest policy needs the exact authority before create_app runs.
    with listener or socket.socket() as sock:
        if listener is None:
            sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            url = f"https://127.0.0.1:{sock.getsockname()[1]}"
            assert httpx.get(
                url + "/healthz", verify=ssl.create_default_context(cafile=crt), trust_env=False
            ).is_success
            yield url, crt
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


class Trial:
    def __init__(self, root):
        self.root = root
        installed = root / "home" / ".agents" / "skills" / SKILL.name
        shutil.copytree(SKILL, installed)
        self.script = installed / "scripts" / "mcp_client.py"
        self.profile = root / "agent.json"
        self.store = Store(root / "service")
        self.keys, self.assets = seed(self.store, json.loads(FIXTURE.read_text()))
        with self.store.connect() as db, transaction(db):
            for role in ["reader", "editor"]:
                policy = Policy(
                    name=role,
                    scopes=["search", "text.read", "files.read"]
                    + (["write"] if role == "editor" else []),
                    files_collections=["schematics", "datasheets"],
                    search_collections=["products-docs"],
                    text_collections=["products-docs"],
                    write_collections=["progress"] if role == "editor" else [],
                )
                self.keys[role] = issue(db, policy, actor="fixture")
            path = "demo.md"
            body = "## 规格参数\n|项目|参数|\n|---|---|\n| Flash | 12MB |\n"
            publish(
                db,
                "products-docs",
                "sample",
                {"path": path, "product": "DemoBoard", "sku": "TEST-B"},
                stage(self.store, path, body.encode()),
            )
        run(self.store, once=True)
        for role in ("reader", "editor", "admin"):
            token = root / role
            token.write_text(self.keys[role]["token"] + "\n")
            token.chmod(0o600)

    def env(self, role="reader"):
        return {
            "BASE_URL": self.url,
            "KB_CA_FILE": str(self.ca),
            "KB_TOKEN_FILE": str(self.root / role),
        }

    def invoke(self, *args, stdin="", env=None, code=0):
        p = subprocess.run(
            [sys.executable, "-I", "-S", self.script, *args],
            check=False,
            cwd=self.root,
            capture_output=True,
            text=True,
            input=stdin,
            env=self.env() if env is None else env,
            timeout=15,
        )
        data = p.stdout + p.stderr
        assert not any(x["token"] in data for x in self.keys.values())
        assert str(self.root) not in data and self.url not in data
        assert p.returncode == code, data
        assert not (p.stdout if code else p.stderr)
        if args[-1] == "stdio" and not code:
            return [json.loads(line) for line in p.stdout.splitlines()]
        return json.loads(data)

    def agent(self, *args, **kwargs):
        return self.invoke("--profile", self.profile, *args, env={}, **kwargs)


@pytest.fixture
def live(tmp_path):
    trial = Trial(tmp_path)
    with https_service(create_app(trial.store), tmp_path) as (trial.url, trial.ca):
        yield trial


def test_check_and_standalone_query_read_and_get(live):
    info = live.invoke("check", "--save-profile", live.profile)
    assert info["server"]["name"] == SKILL.name and info["tools"] == READER
    assert info["protocol"] == "2025-11-25"
    assert json.loads(live.profile.read_text()) == live.env()
    assert live.profile.stat().st_mode & 0o077 == 0
    assert live.agent("check") == info
    assert live.invoke("--profile", live.profile, "check", env=live.env("editor")) == info
    assert live.invoke("check", "--save-profile", live.profile, code=1) == {"error": "output_exists"}
    assert live.invoke("check", env=live.env("admin"))["tools"] == []
    live.profile.chmod(0o644)
    assert live.agent("check", code=2)["error"] == "private_file_required"
    live.profile.chmod(0o600)
    assert live.invoke("check", env=live.env("editor"))["tools"] == sorted(
        READER + ["write_document", "get_write_job"]
    )

    def call(tool, args, code=0):
        return live.agent("call", tool, stdin=json.dumps(args, ensure_ascii=False), code=code)

    found = call("facts", QUESTION)
    assert found["outcome"] == "found" and found["results"][0]["value"] == "12MB"
    cite = found["results"][0]["citation"]
    pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
    assert "12MB" in call("read", {**pin, "line": cite["line_start"]})["text"]
    assert call("read", {**pin, "asset_id": "other"}, code=1) == {"error": "tool_error", "status": 409}
    assert call("find_files", {"q": DRAWING["q"]})["outcome"] == "ambiguous"
    assert call("find_files", {"q": "DemoBoard", "collections": ["rules"]}, code=1)["status"] == 403
    row = call("find_files", DRAWING)["results"][0]
    original = live.assets["a02"][2]
    assert row["sha256"] == hashlib.sha256(original).hexdigest()
    output = live.root / "my file.pdf"
    get = ["get", "--asset-id", row["asset_id"], "--sha256", row["sha256"], "--output", output]
    receipt = live.agent(*get)
    assert receipt == {
        "outcome": "verified",
        "size_bytes": len(original),
        "sha256": row["sha256"],
        "asset_id": row["asset_id"],
    }
    assert output.read_bytes() == original and not output.stat().st_mode & 0o077
    assert live.agent(*get, code=1)["error"] == "output_exists"
    get[-1] = live.root / "other"
    get[4] = "0" * 64
    assert live.agent(*get, code=1)["error"] == "digest_mismatch"
    get[2] = live.assets["a08"][1]["asset_id"]
    assert live.agent(*get, code=1)["error"] == "not_available"
    assert not get[-1].exists() and not list(live.root.glob(".m5kb-*"))


def test_configuration_tls_and_revocation(live):
    env = live.env()
    assert (
        live.invoke("check", env={**env, "KB_CA_FILE": ""}, code=1)["error"]
        == "certificate_verification_failed"
    )
    for url in (
        "http://example.invalid",
        "https://user@example.invalid",
        live.url + "/mcp",
        live.url + "?query",
    ):
        assert live.invoke("check", env={**env, "BASE_URL": url}, code=2)["error"] in {
            "https_required",
            "use_service_root",
        }
    wrong = live.root / "other-credential"
    wrong.write_text("unrelated-service")
    wrong.chmod(0o600)
    assert (
        live.invoke("check", env={**env, "KB_TOKEN_FILE": str(wrong)}, code=2)["error"]
        == "invalid_credential"
    )
    path = live.root / "reader"
    path.chmod(0o644)
    assert live.invoke("check", code=2)["error"] == "private_file_required"
    path.chmod(0o600)
    with live.store.connect() as db, transaction(db):
        revoke(db, "fixture", live.keys["reader"]["id"])
    assert live.invoke("check", "--save-profile", live.profile, code=1) == {
        "error": "http_error",
        "status": 401,
    }
    assert not live.profile.exists()


def test_real_sdk_https_and_stdio_parity(live):
    async def run_sessions():
        params = StdioServerParameters(
            command=sys.executable, args=["-I", "-S", str(live.script), "stdio"], env=live.env()
        )
        async with (
            httpx.AsyncClient(
                verify=ssl.create_default_context(cafile=live.ca),
                trust_env=False,
                headers={
                    "Authorization": "Bearer " + live.keys["reader"]["token"],
                    "X-M5KB-Response": "compact",
                },
            ) as http,
            streamable_http_client(live.url + "/mcp", http_client=http) as (rx, tx, _),
            ClientSession(rx, tx) as direct,
            stdio_client(params) as (input_stream, output_stream),
            ClientSession(input_stream, output_stream) as bridge,
        ):
            assert await direct.initialize() == await bridge.initialize()
            assert await direct.list_tools() == await bridge.list_tools()
            await bridge.send_ping()

            async def both(tool, args, denied=False):
                first = await direct.call_tool(tool, args)
                mirrored = await bridge.call_tool(tool, args)
                assert mirrored == first and first.isError == denied
                return first.structuredContent

            assert (await both("facts", QUESTION))["results"][0]["value"] == "12MB"
            citation = (await both("search", QUESTION))["results"][0]["citation"]
            fields = {k: citation[k] for k in ["asset_id", "doc_id", "revision"]}
            assert "12MB" in (await both("read", {**fields, "line": citation["line_start"]}))["text"]
            await both("list_files", {"collection": "schematics", "path": ""})
            row = (await both("find_files", DRAWING))["results"][0]
            meta = await both("get_original_file", {"asset_id": row["asset_id"]})
            assert meta["sha256"] == row["sha256"]
            data = (await http.get(live.url + meta["links"]["original"])).raise_for_status().content
            assert data == live.assets["a02"][2]
            assert (await both("list_files", {"collection": "rules"}, True))["status"] == 403
            with live.store.connect() as db, transaction(db):
                revoke(db, "test", live.keys["reader"]["id"])
            with pytest.raises(McpError) as denied:
                await bridge.list_tools()
            assert denied.value.error.data == {"error": "http_error", "status": 401}

    asyncio.run(run_sessions())


def test_editor_writes_once_and_conflict_is_preserved(live):
    doc = {"collection": "progress", "doc_key": "notes", "expected_revision": 0, "markdown": "测试进度"}

    def invoke(role, tool, args, code=0):
        return live.invoke("call", tool, env=live.env(role), stdin=json.dumps(args), code=code)

    assert invoke("reader", "write_document", doc, 1)["status"] == 403
    receipt = invoke("editor", "write_document", doc)
    assert receipt["revision"] == 1
    assert invoke("editor", "write_document", doc, 1)["status"] == 409
    job = invoke("editor", "get_write_job", {"job_id": receipt["job_id"]})
    assert job["revision"] == 1


def test_stdio_parse_and_rpc_errors_keep_line_boundaries(live):
    requests = [
        "not json",
        "x" * (1 << 20),
        "[]",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 0, "method": "unknown"}),
        json.dumps({"jsonrpc": "2.0", "id": "probe", "method": "ping"}),
    ]
    replies = live.invoke("stdio", stdin="\n".join(requests) + "\n")
    assert [msg.get("error", {}).get("code") for msg in replies] == [
        -32700,
        -32600,
        -32600,
        -32601,
        None,
    ]
    assert replies[-1] == {"jsonrpc": "2.0", "id": "probe", "result": {}}


def test_negotiated_header_and_unsupported_redirect(tmp_path):
    trial = Trial(tmp_path)
    app = create_app(trial.store)
    seen = []
    redirect = False

    @app.middleware("http")
    async def observe(request, call_next):
        if request.url.path != "/healthz":
            seen.append((request.url.path, request.headers.get("mcp-protocol-version")))
            if redirect and request.url.path == "/mcp":
                return RedirectResponse("/unexpected")
        return await call_next(request)

    with https_service(app, tmp_path) as (trial.url, trial.ca):
        protocol = trial.invoke("check")["protocol"]
        assert seen == [("/mcp", None), ("/mcp", protocol), ("/mcp", protocol)]
        seen.clear()
        redirect = True
        assert trial.invoke("check", code=1) == {"error": "http_error", "status": 307}
        assert seen == [("/mcp", None)]


def test_download_detects_changed_bytes_before_publish(tmp_path):
    trial = Trial(tmp_path)
    app = create_app(trial.store)
    _, receipt, original = trial.assets["a02"]
    digest = hashlib.sha256(original).hexdigest()

    @app.middleware("http")
    async def damaged_download(request, call_next):
        if request.url.path.endswith("/original"):
            return Response(
                content=bytes([original[0] ^ 1]) + original[1:],
                headers={"X-Content-SHA256": digest},
            )
        return await call_next(request)

    with https_service(app, tmp_path) as (trial.url, trial.ca):
        path = trial.root / "download.pdf"
        result = trial.invoke(
            "get",
            "--asset-id",
            receipt["asset_id"],
            "--sha256",
            digest,
            "--output",
            path,
            code=1,
        )
        assert result == {"error": "digest_mismatch"}
        assert not path.exists() and not list(tmp_path.glob(".m5kb-*"))


def test_skill_reports_uncertain_write_without_replay(live, monkeypatch):
    from kb import request_audit

    dispatch = request_audit.dispatch
    writes = []

    async def observe(writer, store, actor, action, code, fields):
        if action == "mcp.write_document":
            writes.append(code)
            return False
        return await dispatch(writer, store, actor, action, code, fields)

    monkeypatch.setattr(request_audit, "dispatch", observe)
    doc = {"collection": "progress", "doc_key": "notes", "expected_revision": 0, "markdown": "测试进度"}
    error = live.invoke("call", "write_document", env=live.env("editor"), stdin=json.dumps(doc), code=1)
    assert error["error"] == "write_outcome_unknown" and error["status"] == 503
    assert "Do not resubmit" in error["hint"] and writes == [200]
