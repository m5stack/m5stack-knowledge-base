#!/usr/bin/env python3
"""Standalone client for M5Stack KB's stateless JSON /mcp endpoint (Python 3.11+)."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import ssl
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

SERVICE = "m5stack-knowledge-base"
PROTOCOL = "2025-11-25"
MAX_REQUEST = 1 << 20
MAX_REPLY = 16 << 20


class Failure(Exception):
    """Keep paths, request contents and upstream HTTP errors out of diagnostics."""

    def __init__(self, label, status=None):
        self.report = {"error": label}
        if type(status) is int and 100 <= status <= 599:
            self.report["status"] = status


def require(test, label="invalid_response"):
    if not test:
        raise Failure(label)


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def private_file(path):
    require(path.is_absolute(), "use_absolute_paths")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode), "invalid_file")
        if os.name == "posix":
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "private_file_required")
        data = stream.read(8193)
        require(0 < len(data) <= 8192, "invalid_file")
        return data


def settings(profile):
    names = {"BASE_URL", "KB_TOKEN_FILE", "KB_CA_FILE"}
    if profile is None:
        config = {key: os.environ[key] for key in names if os.getenv(key)}
    else:
        config = json.loads(private_file(profile))
    require(isinstance(config, dict) and not config.keys() - names, "invalid_configuration")
    require(all(isinstance(v, str) and v for v in config.values()), "invalid_configuration")
    return config


def save_profile(path, config):
    require(path.is_absolute(), "use_absolute_paths")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(encode(config) + b"\n")


class Client:
    def __init__(self, config):
        url = config["BASE_URL"]
        require(url.isascii() and url.isprintable() and " " not in url, "invalid_address")
        target = urlsplit(url)
        require(
            target.hostname
            and target.path in ("", "/")
            and not any(c in url for c in "@?#%\\")
            and target.port != 0,
            "use_service_root",
        )
        self.host = target.hostname
        self.port = target.port or (443 if target.scheme == "https" else 80)
        self.context = None
        if target.scheme == "https":
            ca = config.get("KB_CA_FILE")
            require(not ca or Path(ca).is_absolute(), "use_absolute_paths")
            self.context = ssl.create_default_context(cafile=ca)
        else:
            require(
                target.scheme == "http" and self.host in {"127.0.0.1", "::1", "localhost"},
                "https_required",
            )
        token = private_file(Path(config["KB_TOKEN_FILE"])).decode("ascii").strip()
        require(re.fullmatch(r"kb_[a-zA-Z0-9_-]+", token), "invalid_credential")
        self.auth = "Bearer " + token
        self.version = None

    @contextmanager
    def request(self, path, body=None):
        # No redirects, environment proxies, session cookies or retries (writes may have committed).
        if self.context:
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=45, context=self.context)
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=45)
        headers = {"Authorization": self.auth, "Accept-Encoding": "identity"}
        if body is not None:
            headers.update(
                {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
            )
            if self.version:
                headers["MCP-Protocol-Version"] = self.version
        try:
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
            with conn.getresponse() as response:
                if response.status not in (200, 202):
                    raise Failure("http_error", response.status)
                yield response
        except ssl.SSLCertVerificationError:
            raise Failure("certificate_verification_failed") from None
        except (http.client.HTTPException, OSError):
            raise Failure("transport_error") from None
        finally:
            conn.close()

    def exchange(self, packet):
        method = packet["method"]
        body = encode(packet)
        require(len(body) <= MAX_REQUEST, "request_too_large")
        with self.request("/mcp", body) as response:
            if "id" not in packet:
                require(response.status == 202)
                return None
            require(
                response.status == 200 and response.headers.get_content_type() == "application/json"
            )
            require(response.getheader("MCP-Session-Id") is None, "stateless_service_required")
            data = response.read(MAX_REPLY + 1)
            require(len(data) <= MAX_REPLY, "response_too_large")
        reply = json.loads(data)
        require(
            isinstance(reply, dict)
            and reply["jsonrpc"] == "2.0"
            and type(reply["id"]) is type(packet["id"])
            and reply["id"] == packet["id"]
            and (("error" in reply) != ("result" in reply))
        )
        if method == "initialize" and "result" in reply:
            result = reply["result"]
            require(result["serverInfo"]["name"] == SERVICE, "unexpected_service")
            require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", result["protocolVersion"]))
            self.version = result["protocolVersion"]
        return reply

    def rpc(self, method, params, number):
        packet = {"jsonrpc": "2.0", "method": method, "params": params, "id": number}
        reply = self.exchange(packet)
        require("result" in reply, "rpc_error")
        return reply["result"]

    def initialize(self):
        hello = self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "m5kb-skill", "version": "1.0"},
            },
            1,
        )
        self.exchange({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return hello["serverInfo"]

    def call(self, tool, arguments):
        require(isinstance(arguments, dict), "expected_json_object")
        result = self.rpc("tools/call", {"name": tool, "arguments": arguments}, 2)
        data = result["structuredContent"]
        if result["isError"] is not False:
            raise Failure("tool_error", data.get("status"))
        return data

    def get(self, asset_id, expected, output):
        """Match the kb get single-file contract without requiring the project wheel."""
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", asset_id), "invalid_asset")
        require(re.fullmatch(r"[0-9a-f]{64}", expected), "invalid_digest")
        require(not os.path.lexists(output), "output_exists")
        item = self.call("get_original_file", {"asset_id": asset_id})
        require(item["asset_id"] == asset_id, "identity_mismatch")
        require(item["availability"] == "available", "not_available")
        require(item["sha256"] == expected, "digest_mismatch")
        path = f"/api/v1/files/{asset_id}/original"
        size = item["size_bytes"]
        require(item["links"]["original"] == path and type(size) is int and size >= 0)
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".m5kb-") as staged:
            with self.request(path) as response:
                require(
                    response.status == 200 and response.getheader("Content-Length") == str(size),
                    "size_mismatch",
                )
                require(response.getheader("X-Content-SHA256") == expected, "digest_mismatch")
                while chunk := response.read(65536):
                    staged.write(chunk)
                    require(staged.tell() <= size, "size_mismatch")
            staged.flush()
            os.fsync(staged.fileno())
            require(staged.tell() == size, "size_mismatch")
            staged.seek(0)
            require(hashlib.file_digest(staged, "sha256").hexdigest() == expected, "digest_mismatch")
            os.link(staged.name, output, follow_symlinks=False)
        return {"outcome": "verified", "asset_id": asset_id, "sha256": expected, "size_bytes": size}


def error(identifier, code, label, details=None):
    problem = {"code": code, "message": label}
    if details:
        problem["data"] = details
    return {"jsonrpc": "2.0", "id": identifier, "error": problem}


def forward(client, line):
    try:
        packet = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return error(None, -32700, "Parse error")
    if not (
        isinstance(packet, dict)
        and packet.get("jsonrpc") == "2.0"
        and isinstance(packet.get("method"), str)
        and (
            type(packet.get("id")) in (str, int)
            or ("id" not in packet and packet["method"].startswith("notifications/"))
        )
    ):
        return error(None, -32600, "Invalid request")
    try:
        return client.exchange(packet)
    except Failure as exc:
        details = exc.report
    except (LookupError, ValueError, TypeError, RecursionError):
        details = {"error": "invalid_reply"}
    if "id" in packet:
        return error(packet["id"], -32000, "M5Stack KB request failed", details)


def stdio(client):
    # Parse and encode each message separately. stdout is reserved for MCP only.
    stream = sys.stdin.buffer
    while line := stream.readline(MAX_REQUEST + 1):
        if len(line) > MAX_REQUEST:
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_REQUEST + 1)
            reply = error(None, -32600, "Request too large")
        else:
            reply = forward(client, line)
        if reply is not None:
            sys.stdout.buffer.write(encode(reply) + b"\n")
            sys.stdout.buffer.flush()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Use --help to check arguments.\n")


def main():
    parser = Parser(description=__doc__)
    parser.add_argument(
        "--profile", type=Path, help="Private JSON profile instead of environment settings"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="Initialize MCP and list this identity's tools")
    check.add_argument("--save-profile", type=Path, help="Save connection paths to a new private file")
    commands.add_parser("stdio", help="Connect a local MCP client over standard input/output")
    call = commands.add_parser("call", help="Read a JSON object of tool arguments from stdin")
    call.add_argument("name")
    fetch = commands.add_parser("get", help="Save one selected original at a new path")
    fetch.add_argument("--asset-id", required=True)
    fetch.add_argument("--sha256", required=True, type=str.lower)
    fetch.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    code = 2
    try:
        config = settings(args.profile)
        client = Client(config)
        code = 1
        if args.command == "stdio":
            stdio(client)
            return 0
        server = client.initialize()
        if args.command == "check":
            tools = client.rpc("tools/list", {}, 2)["tools"]
            result = {
                "server": server,
                "protocol": client.version,
                "tools": sorted(t["name"] for t in tools),
            }
            if args.save_profile:
                save_profile(args.save_profile, config)
        elif args.command == "call":
            payload = sys.stdin.buffer.read(MAX_REQUEST + 1)
            require(len(payload) <= MAX_REQUEST, "request_too_large")
            result = client.call(args.name, json.loads(payload))
        else:
            result = client.get(args.asset_id, args.sha256, args.output)
        sys.stdout.buffer.write(encode(result) + b"\n")
        return 0
    except Failure as exc:
        problem = exc.report
    except FileExistsError:
        problem = {"error": "output_exists"}
    except (ValueError, LookupError, TypeError, OSError, RecursionError):
        problem = {"error": "invalid_configuration" if code == 2 else "invalid_input_or_response"}
    print(json.dumps(problem), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
