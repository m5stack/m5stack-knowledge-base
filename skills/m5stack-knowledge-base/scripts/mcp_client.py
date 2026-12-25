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
BASE_TOOLS = {"facts", "search", "read", "find_files", "list_files", "get_original_file"}
READ_TOOLS = BASE_TOOLS | {"docs_center"}
READ_SCOPES = {"search", "text.read", "files.read"}
LAN_METHODS = {"initialize", "notifications/initialized", "ping", "tools/list", "tools/call"}
# Union of read-tool input fields, exact file filters and date range endpoints.
# Do not forward arbitrary transport fields in tool arguments or nested filters.
READ_FIELDS = frozenset(
    [
        "asset_id",
        "attribute",
        "author",
        "before",
        "collection",
        "collections",
        "criteria",
        "important",
        "status",
        "commit",
        "context_chars",
        "cursor",
        "detail",
        "doc_date",
        "doc_id",
        "evidence_collections",
        "ext",
        "family",
        "filename",
        "files",
        "filters",
        "from",
        "hardware_version",
        "include_history",
        "kind",
        "limit",
        "line",
        "locale",
        "mode",
        "offset",
        "page",
        "path",
        "path_in_repo",
        "product",
        "q",
        "read",
        "related",
        "repo",
        "retrieval",
        "revision",
        "role",
        "selection",
        "series",
        "sku",
        "source",
        "subject",
        "to",
        "version",
    ]
)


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


def settings(profile, lan_readonly=False):
    # A saved mode is a deliberate choice. Never infer it from a missing,
    # malformed or revoked token, or an inherited environment mode variable.
    names = {"BASE_URL", "KB_CA_FILE"}
    if profile is None:
        if not lan_readonly:
            names.add("KB_TOKEN_FILE")
        config = {key: os.environ[key] for key in names if os.getenv(key)}
        if lan_readonly:
            config["LAN_READONLY"] = True
    else:
        config = json.loads(private_file(profile))
    require(isinstance(config, dict), "invalid_configuration")
    guest = config.get("LAN_READONLY") is True
    require(not lan_readonly or guest, "incompatible_profile")
    names.add("LAN_READONLY" if guest else "KB_TOKEN_FILE")
    require(not config.keys() - names and "BASE_URL" in config, "invalid_configuration")
    require(guest or "KB_TOKEN_FILE" in config, "invalid_configuration")
    require(
        all(isinstance(v, str) and v for k, v in config.items() if k != "LAN_READONLY"),
        "invalid_configuration",
    )
    return config


def save_profile(path, config):
    require(path.is_absolute(), "use_absolute_paths")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(encode(config) + b"\n")


def hello_params(version):
    return {
        "protocolVersion": version,
        "capabilities": {},
        "clientInfo": {"name": "m5kb-skill", "version": "2.3"},
    }


def read_arguments(value):
    if isinstance(value, dict):
        require(value.keys() <= READ_FIELDS, "invalid_arguments")
        for item in value.values():
            read_arguments(item)
    elif isinstance(value, list):
        for item in value:
            read_arguments(item)


def readonly_packet(packet):
    # Rebuild the envelope. In particular, never relay caller headers,
    # client metadata, capabilities or _meta to the LAN service.
    method = packet["method"]
    require(method in LAN_METHODS, "lan_readonly")
    params = packet.get("params", {})
    require(isinstance(params, dict), "invalid_arguments")
    clean = {"jsonrpc": "2.0", "method": method}
    if "id" in packet:
        clean["id"] = packet["id"]
    if method == "initialize":
        version = params.get("protocolVersion", PROTOCOL)
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", version), "invalid_arguments")
        clean["params"] = hello_params(version)
    elif method == "tools/call":
        tool = params.get("name")
        require(isinstance(tool, str) and tool in READ_TOOLS, "lan_readonly")
        args = params.get("arguments", {})
        require(isinstance(args, dict), "expected_json_object")
        read_arguments(args)
        clean["params"] = {"name": tool, "arguments": args}
    return clean


class Client:
    def __init__(self, config, *, search_only=False):
        self.guest = config.get("LAN_READONLY") is True
        self.search_only = search_only
        self.verified = False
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
                not self.guest
                and target.scheme == "http"
                and self.host in {"127.0.0.1", "::1", "localhost"},
                "https_required",
            )
        self.auth = None
        if not self.guest:
            token = private_file(Path(config["KB_TOKEN_FILE"])).decode("ascii").strip()
            require(re.fullmatch(r"kb_[a-zA-Z0-9_-]+", token), "invalid_credential")
            self.auth = "Bearer " + token
        self.version = None
        self.compact = False

    @contextmanager
    def request(self, path, body=None):
        # No redirects, environment proxies, session cookies or retries (writes may have committed).
        if self.context:
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=45, context=self.context)
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=45)
        headers = {"Accept-Encoding": "identity", "User-Agent": "m5kb-skill/2.3"}
        if self.compact:
            headers["X-M5KB-Response"] = "compact"
        if self.auth:
            headers["Authorization"] = self.auth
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
                    problem = Failure("http_error", response.status)
                    if (
                        response.status == 503
                        and response.getheader("X-KB-Error") == "write_outcome_unknown"
                    ):
                        problem = Failure("write_outcome_unknown", 503)
                        problem.report["hint"] = (
                            "Check state before any further write. Do not resubmit."
                        )
                    if response.status == 429:
                        delay = response.getheader("Retry-After", "")
                        if re.fullmatch(r"[1-9]|[1-5][0-9]|60", delay):
                            problem.report["retry_after_seconds"] = int(delay)
                    raise problem
                yield response
        except ssl.SSLCertVerificationError:
            raise Failure("certificate_verification_failed") from None
        except (http.client.HTTPException, OSError):
            raise Failure("transport_error") from None
        finally:
            conn.close()

    def verify_guest(self):
        with self.request("/api/v1/me") as response:
            require(
                response.status == 200 and response.headers.get_content_type() == "application/json"
            )
            data = response.read(MAX_REPLY + 1)
            require(len(data) <= MAX_REPLY, "response_too_large")
        identity = json.loads(data)
        require(
            isinstance(identity, dict)
            and identity.get("guest") is True
            and identity.get("id") == "lan-reader"
            and identity.get("name") == "公司内网"
            and isinstance(identity.get("scopes"), list)
            and all(isinstance(s, str) for s in identity["scopes"])
            and set(identity["scopes"]) == READ_SCOPES,
            "unexpected_lan_identity",
        )
        self.verified = True

    def exchange(self, packet):
        method = packet["method"]
        if self.search_only:
            require(method in LAN_METHODS, "search_only")
            if method == "tools/call":
                params = packet.get("params")
                require(isinstance(params, dict) and params.get("name") == "search", "search_only")
        if self.guest or self.search_only:
            packet = readonly_packet(packet)
            if self.guest and not self.verified:
                self.verify_guest()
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
        if self.guest and method == "tools/list" and "result" in reply:
            tools = reply["result"]["tools"]
            require(
                isinstance(tools, list)
                and len(tools) == len({t["name"] for t in tools})
                and {t["name"] for t in tools} in (BASE_TOOLS, READ_TOOLS)
                and all(t["annotations"]["readOnlyHint"] is True for t in tools)
                and not reply["result"].get("nextCursor"),
                "unexpected_lan_tools",
            )
        if self.search_only and method == "tools/list" and "result" in reply:
            # Limit what the model sees and what it can actually call. Keep
            # the full upstream read-only policy check above for LAN clients.
            result = reply["result"]
            only = [t for t in result["tools"] if t["name"] == "search"]
            require(not result.get("nextCursor") and len(only) <= 1, "unexpected_tools")
            if only:
                require(only[0]["annotations"]["readOnlyHint"] is True, "unexpected_tools")
            reply["result"] = {"tools": only}
        return reply

    def rpc(self, method, params, number):
        packet = {"jsonrpc": "2.0", "method": method, "params": params, "id": number}
        reply = self.exchange(packet)
        require("result" in reply, "rpc_error")
        return reply["result"]

    def initialize(self):
        hello = self.rpc("initialize", hello_params(PROTOCOL), 1)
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
        notice = item.get("distribution_notice")
        require(notice in (None, "intranet_only"), "not_available")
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
        receipt = {"outcome": "verified", "asset_id": asset_id, "sha256": expected, "size_bytes": size}
        if notice:
            receipt["distribution_notice"] = notice
        return receipt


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
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--lan-readonly",
        action="store_true",
        help="Use the HTTPS LAN reader without sending a key or cookies",
    )
    parser.add_argument(
        "--profile", type=Path, help="Private JSON profile instead of environment settings"
    )
    parser.add_argument(
        "--search-only",
        action="store_true",
        help="Expose only search for questions, file lookup, catalog and pinned reads",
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
        config = settings(args.profile, args.lan_readonly)
        client = Client(config, search_only=args.search_only)
        code = 1
        if args.search_only:
            require(
                args.command != "get" and (args.command != "call" or args.name == "search"),
                "search_only",
            )
        if args.command == "stdio":
            client.compact = True
            stdio(client)
            return 0
        if client.guest and args.command == "call":
            require(args.name in READ_TOOLS, "lan_readonly")
        server = client.initialize()
        if args.command == "check":
            tools = client.rpc("tools/list", {}, 2)["tools"]
            result = {
                "server": server,
                "protocol": client.version,
                "tools": sorted(t["name"] for t in tools),
            }
            if client.guest:
                result.update(guest=True, name="公司内网")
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
