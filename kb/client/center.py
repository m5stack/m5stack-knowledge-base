"""Discover the current documentation center categories and synchronization status."""

from __future__ import annotations

import json
import re
from datetime import datetime

import httpx

from . import handbook
from .fetch_original import (
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    guard_output,
    lan_option,
    metadata,
    verify_reader,
)


def directory(data, collection="docs-center"):
    if data["collection"] != collection:
        raise Failure("invalid_response")
    result = {"collection": data["collection"]}
    for k in ("total", "indexed", "redacted", "catalog_generation", "index_generation"):
        n = data[k]
        if type(n) is not int or n < 0:
            raise Failure("invalid_response")
        result[k] = n
    if max(result["indexed"], result["redacted"]) > result["total"]:
        raise Failure("invalid_response")
    if "held_for_review" in data:
        held = data["held_for_review"]
        if type(held) is not int or not 0 <= held <= result["total"] - result["indexed"]:
            raise Failure("invalid_response")
        result["held_for_review"] = held
    if "with_notices" in data:
        count = data["with_notices"]
        if type(count) is not int or not 0 <= count <= result["total"] - result.get(
            "held_for_review", 0
        ):
            raise Failure("invalid_response")
        result["with_notices"] = count
    for k, pattern in (
        ("source_rev", r"[0-9a-f]{40}(?:[0-9a-f]{24})?"),
        ("coverage_sha256", r"[0-9a-f]{64}"),
    ):
        v = data[k]
        if v is not None and not re.fullmatch(pattern, v):
            raise Failure("invalid_response")
        result[k] = v
    published = data.get("published_at")
    if published is not None:
        if not isinstance(published, str) or not published.isprintable():
            raise Failure("invalid_response")
        try:
            parsed = datetime.fromisoformat(published)
        except ValueError:
            raise Failure("invalid_response") from None
        if not parsed.tzinfo:
            raise Failure("invalid_response")
    result["published_at"] = published
    result["facets"] = {}
    categories = ["locale", "role", "family"]
    if collection == "product-languages":
        categories.append("series")
    for k in categories:
        bucket = data["facets"][k]
        if (
            not isinstance(bucket, dict)
            or any(not name.isprintable() or type(n) is not int or n < 1 for name, n in bucket.items())
            or sum(bucket.values()) != result["total"]
        ):
            raise Failure("invalid_response")
        result["facets"][k] = bucket
    if collection == handbook.COLLECTION:
        result["criteria"] = handbook.counts(data.get("criteria"))
    return result


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False, prog="kb center")
    parser.add_argument("--mcp", action="store_true", help="Use MCP for the selected directory")
    sources = parser.add_mutually_exclusive_group()
    for option, collection, help_text in (
        ("--internal", "internal-docs", "Inspect internal services and tutorials"),
        ("--languages", "product-languages", "Inspect English and Japanese product pages"),
        ("--handbook", handbook.COLLECTION, "Inspect embedded documentation and test review counts"),
    ):
        sources.add_argument(
            option, action="store_const", dest="collection", const=collection, help=help_text
        )
    lan_option(parser)
    args = parser.parse_args(argv)
    try:
        http = client(lan_readonly=args.lan_readonly)
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(args.lan_readonly)
    try:
        with http as connection:
            if args.lan_readonly:
                verify_reader(connection)
            if args.collection:
                query = {"mode": "catalog", "collections": [args.collection]}
                raw = (
                    metadata(connection, True, "search", query)
                    if args.mcp
                    else checked(connection.post("/api/v1/search", json=query)).json()
                )
                result = directory(raw["catalog"], args.collection)
            else:
                raw = (
                    metadata(connection, True, "docs_center", {})
                    if args.mcp
                    else checked(connection.get("/api/v1/center")).json()
                )
                result = directory(raw)
            guard_output(connection, result)
    except Failure as exc:
        result = exc.report
    except (OSError, httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        result = {"error": "transport_error"}
    except (ValueError, LookupError, TypeError, AttributeError):
        result = {"error": "invalid_response"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int("error" in result)
