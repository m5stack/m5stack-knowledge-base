"""Find files, then retrieve an explicitly selected, SHA-256 pinned original.

Set BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE. See docs/FETCH.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import tempfile
from pathlib import Path

import httpx

FILES = "/api/v1/files"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA = re.compile(r"[a-f0-9]{64}")
FIELDS = (
    "asset_id",
    "revision",
    "collection",
    "filename",
    "kind",
    "product",
    "sku",
    "role",
    "subject",
    "hardware_version",
    "version",
    "locale",
    "commit",
    "availability",
    "size_bytes",
    "sha256",
)


class Failure(Exception):
    """Only fixed labels and numeric statuses may reach the terminal."""

    def __init__(self, label, status=None):
        self.report = {"error": label}
        if type(status) is int and 100 <= status <= 599:
            self.report["status"] = status


def client():
    url = httpx.URL(os.environ["BASE_URL"])
    if url.userinfo or url.query or url.fragment or not url.host:
        raise ValueError
    if url.scheme != "https" and not (
        url.scheme == "http" and url.host in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError
    token = Path(os.environ["KB_TOKEN_FILE"]).read_text(encoding="ascii").strip()
    if not token or not token.isprintable() or " " in token:
        raise ValueError
    return httpx.Client(
        base_url=url,
        trust_env=False,
        follow_redirects=False,
        verify=ssl.create_default_context(cafile=os.getenv("KB_CA_FILE") or None),
        headers={"Authorization": "Bearer " + token, "Accept-Encoding": "identity"},
        timeout=30,
    )


def checked(response):
    if response.status_code != 200:
        raise Failure("http_error", response.status_code)
    return response


def metadata(http, mcp, tool, arguments):
    if not mcp:
        if tool == "find_files":
            return checked(http.post(FILES + "/search", json=arguments)).json()
        return checked(http.get(FILES + "/" + arguments["asset_id"])).json()
    response = http.post(
        "/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    packet = checked(response).json()
    if packet["jsonrpc"] != "2.0" or packet.get("id") != 1 or "error" in packet:
        raise Failure("rpc_error")
    result = packet["result"]
    body = result["structuredContent"]
    if result["isError"] is not False:
        raise Failure("tool_error", body.get("status"))
    return body


def citation_source(cite):
    """Keep only the fields needed to confirm and read this one source line."""
    if (
        not isinstance(cite, dict)
        or not ID.fullmatch(cite["asset_id"])
        or not ID.fullmatch(cite["doc_id"])
        or not SHA.fullmatch(cite["sha256"])
        or not all(type(cite[k]) is int for k in ("revision", "line_start", "line_end"))
        or not 1 <= cite["revision"] <= 2**63 - 1
        or not 1 <= cite["line_start"] == cite["line_end"]
    ):
        raise Failure("invalid_response")
    return {k: cite[k] for k in ("doc_id", "asset_id", "revision", "sha256", "line_start", "line_end")}


def shared_sources(row):
    """Keep only distinct product bindings and the immutable line coordinates."""
    sources = row.get("source_citations", [])
    if not isinstance(sources, list) or len(sources) > 100:
        raise Failure("invalid_response")
    result = []
    seen = {k: set() for k in ("product", "sku", "asset_id")}
    for source in sources:
        cite = citation_source(source["citation"])
        for name, known in seen.items():
            value = cite[name] if name == "asset_id" else source[name]
            if not isinstance(value, str) or not value.strip() or value.casefold() in known:
                raise Failure("invalid_response")
            known.add(value.casefold())
        result.append({"product": source["product"], "sku": source["sku"], "citation": cite})
    if (
        result
        and "source_citation" in row
        and (len(result) != 1 or result[0]["citation"] != citation_source(row["source_citation"]))
    ):
        raise Failure("invalid_response")
    return result


def find(http, args):
    query = {k: v for k, v in vars(args).items() if k not in {"command", "mcp"} and v is not None}
    body = metadata(http, args.mcp, "find_files", query)
    if (
        body["outcome"] not in {"found", "ambiguous", "not_found"}
        or type(body["total"]) is not int
        or not isinstance(body["results"], list)
        or body["total"] < len(body["results"])
    ):
        raise Failure("invalid_response")
    result = {"outcome": body["outcome"], "total": body["total"], "results": []}
    for key in ("clarification", "next_cursor"):
        if body.get(key):
            if not isinstance(body[key], str):
                raise Failure("invalid_response")
            result[key] = body[key]
    if body.get("degraded"):
        result["degraded"] = True
    for row in body["results"]:
        item = {key: row[key] for key in FIELDS if key in row}
        if (
            not ID.fullmatch(item["asset_id"])
            or item["availability"] not in {"available", "reference_only", "unavailable"}
            or any(type(v) not in (str, int, type(None)) for v in item.values())
            or (item["availability"] == "available" and not SHA.fullmatch(item["sha256"]))
        ):
            raise Failure("invalid_response")
        if "source_unavailable" in row:
            if (
                row["source_unavailable"] is not True
                or "source_citation" in row
                or row.get("source_citations")
            ):
                raise Failure("invalid_response")
            item["source_unavailable"] = True
        if "source_citation" in row:
            item["source_citation"] = citation_source(row["source_citation"])
        if sources := shared_sources(row):
            item["source_citations"] = sources
        result["results"].append(item)
    return result


def save(response, output, expected, size):
    """Verify the staged bytes, then create the destination without replacement."""
    checked(response)
    if response.headers.get("X-Content-SHA256", expected) != expected:
        raise Failure("digest_mismatch")
    if response.headers.get("Content-Length", str(size)) != str(size):
        raise Failure("size_mismatch")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".kb-") as tmp:
        for chunk in response.iter_raw():
            if tmp.tell() + len(chunk) > size:
                raise Failure("size_mismatch")
            tmp.write(chunk)
        tmp.flush()
        os.fsync(tmp.fileno())
        if os.fstat(tmp.fileno()).st_size != size:
            raise Failure("size_mismatch")
        tmp.seek(0)
        if hashlib.file_digest(tmp, "sha256").hexdigest() != expected:
            raise Failure("digest_mismatch")
        # A competing file, directory or dangling symlink wins the race.
        os.link(tmp.name, output, follow_symlinks=False)


def get(http, args):
    if os.path.lexists(args.output):
        raise Failure("output_exists")
    asset = metadata(http, args.mcp, "get_original_file", {"asset_id": args.asset_id})
    if asset["asset_id"] != args.asset_id:
        raise Failure("identity_mismatch")
    if asset["availability"] != "available":
        raise Failure("not_available")
    if asset["sha256"] != args.sha256:
        raise Failure("digest_mismatch")
    size = asset["size_bytes"]
    path = f"{FILES}/{args.asset_id}/original"
    if type(size) is not int or size < 0 or asset["links"]["original"] != path:
        raise Failure("invalid_response")
    with http.stream("GET", path) as response:
        save(response, args.output, args.sha256, size)
    return {"outcome": "verified", "asset_id": args.asset_id, "sha256": args.sha256, "size_bytes": size}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Use --help to check arguments.\n")


def parse(argv):
    protocol = Parser(add_help=False)
    protocol.add_argument(
        "--mcp", action="store_true", default=argparse.SUPPRESS, help="Use MCP for query and metadata"
    )
    parser = Parser(description=__doc__, parents=[protocol])
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("find", parents=[protocol], help="Show candidates without downloading")
    search.add_argument("--q", default="")
    search.add_argument("--filters", type=json.loads, default={}, metavar="JSON")
    search.add_argument("--selection", choices=("one", "list"))
    search.add_argument(
        "--collection", dest="collections", action="append", help="Repeat for each collection"
    )
    search.add_argument("--evidence-collection", dest="evidence_collections", action="append")
    search.add_argument("--limit", type=int)
    search.add_argument("--cursor")
    search.add_argument("--include-history", action="store_true")
    fetch = commands.add_parser(
        "get", parents=[protocol], help="Save a verified original at a new path"
    )
    fetch.add_argument("--asset-id", required=True)
    fetch.add_argument("--sha256", "--expected-sha256", required=True, type=str.lower)
    fetch.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    args.mcp = getattr(args, "mcp", False)
    if args.command == "find":
        if not isinstance(args.filters, dict) or not (args.q.strip() or args.filters):
            parser.error("Provide a query or filters")
    else:
        if not ID.fullmatch(args.asset_id) or not SHA.fullmatch(args.sha256):
            parser.error("Provide the asset ID and full SHA-256")
        if os.path.basename(args.output) in {"", ".", ".."}:
            parser.error("Provide an output filename")
        args.output = Path(args.output)
    return args


def main(argv=None):
    args = parse(argv)
    try:
        http = client()
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        print(json.dumps({"error": "invalid_configuration"}), file=sys.stderr)
        return 2
    try:
        with http:
            result = find(http, args) if args.command == "find" else get(http, args)
    except Failure as exc:
        error = exc.report
    except FileExistsError:
        error = {"error": "output_exists"}
    except OSError:
        error = {"error": "output_error"}
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        error = {"error": "transport_error"}
    except (ValueError, LookupError, TypeError, AttributeError):
        error = {"error": "invalid_response"}
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(error), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
