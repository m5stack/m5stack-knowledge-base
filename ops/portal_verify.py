"""Compare the anonymous portal at KB_PORTAL_ORIGIN with a pinned local documentation commit."""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import Parser, _anonymous
from kb.db import canonical
from kb.lan import _PRIVATE
from kb.parsers import MAX_TEXT
from ops import portal_catalog, portal_source

_INDEX_LIMIT = 4 * 1024 * 1024
_ORIGIN = re.compile(r"https?://(?:[A-Za-z0-9.-]+|\[[a-fA-F0-9:.]+\])(?::[1-9][0-9]{0,4})?/?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _client(origin):
    if not _ORIGIN.fullmatch(origin):
        raise ValueError
    url = httpx.URL(origin)
    host = url.host
    if url.port and url.port > 65535:
        raise ValueError
    addresses = []
    if ":" in host or re.fullmatch(r"[.0-9]+", host):
        address = ip_address(host)
        addresses = [address]
        if address.is_link_local or address.is_multicast or address.is_unspecified:
            raise ValueError
    elif len(host) > 253 or not all(_LABEL.fullmatch(part) for part in host.split(".")):
        raise ValueError
    headers = {"Accept-Encoding": "identity"}
    if url.scheme == "http":
        # Resolve once and connect to the validated address, preserving the virtual host.
        if not addresses:
            answers = socket.getaddrinfo(host, url.port or 80, type=socket.SOCK_STREAM)
            addresses = [ip_address(item[4][0]) for item in answers]
        if not addresses or not all(
            ip.is_loopback or any(ip in network for network in _PRIVATE) for ip in addresses
        ):
            raise ValueError
        headers["Host"] = url.netloc.decode("ascii")
        url = url.copy_with(host=str(addresses[0]))
    return httpx.Client(
        base_url=url,
        headers=headers,
        event_hooks={"request": [_anonymous]},
        trust_env=False,
        follow_redirects=False,
        timeout=6,
    )


def _read(http, path, media_type, limit, *, params=None):
    allowed = (media_type,) if isinstance(media_type, str) else media_type
    with http.stream("GET", path, params=params) as response:
        headers = response.headers
        types = headers.get_list("content-type")
        if (
            response.status_code != 200
            or len(types) != 1
            or types[0].partition(";")[0].strip().lower() not in allowed
        ):
            return None
        if headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError
        size = headers.get("content-length")
        if size is not None and (not size.isdecimal() or int(size) > limit):
            raise ValueError
        data = bytearray()
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > limit:
                raise ValueError
            data.extend(chunk)
        if size is not None and len(data) != int(size):
            raise ValueError
        return data


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _json(http, path, limit, *, params=None):
    data = _read(http, path, "application/json", limit, params=params)
    if not data:
        raise ValueError
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)


def _snapshot(docs, target):
    # Validate the entire tree before making contact. Keep only names and sizes in memory.
    pages = {}
    for path, raw in portal_source._tree(docs, target, []):
        if path is None:
            continue
        if path in pages or not path.isprintable() or re.search(r"[0-9a-fA-F]{32,}", path):
            raise ValueError
        pages[path] = len(raw)
    if not pages or len({path.casefold() for path in pages}) != len(pages):
        raise ValueError
    return pages


def _listing(http):
    rows = _json(http, "/api/files", _INDEX_LIMIT)
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("path"), str) for row in rows
    ):
        raise ValueError
    return [row["path"] for row in rows]


def _verify(http, docs, target, pages, catalog=None):
    paths = _listing(http)
    catalog_match = None
    identical = routes = 0
    # Never request a name missing from the portal or follow a link supplied by a response.
    if len(paths) == len(pages) and set(paths) == pages.keys():
        remaining = pages.copy()
        for path, raw in portal_source._tree(docs, target, []):
            if path is None:
                continue
            if remaining.pop(path) != len(raw):
                raise ValueError
            # A JSON escape can occupy up to six bytes per source byte.
            item = _json(http, "/api/content", 6 * len(raw) + 65536, params={"path": path})
            if not isinstance(item, dict) or not isinstance(item.get("content"), str):
                raise TypeError
            identical += item["content"].encode("utf-8") == raw
            html = _read(http, "/docs/" + quote(path, safe="/"), "text/html", MAX_TEXT)
            routes += bool(html and html.strip())
        if remaining:
            raise ValueError
        if catalog is not None:
            # Only the fixed same-origin module, never execute it or follow its imports.
            served = _read(
                http,
                "/catalog.js",
                ("text/javascript", "application/javascript"),
                portal_catalog._MAX_BYTES,
            )
            catalog_match = served == catalog
        # Catch additions and withdrawals during a rolling update.
        paths = _listing(http)
    matched = len(paths) == len(pages) and set(paths) == pages.keys()
    catalog_ok = catalog is None or catalog_match is True
    return {
        "ok": matched and identical == routes == len(pages) and catalog_ok,
        **({"catalog_match": catalog_match} if catalog is not None else {}),
        "files": len(pages),
        "served": len(paths),
        "inventory_match": matched,
        "identical": identical,
        "matched_routes": routes,
        "bytes": sum(pages.values()),
    }


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--docs", type=Path, required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    # HTTP client logging can include private routes and response headers.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        stage = "source"
        pages = _snapshot(args.docs, args.target)
        catalog = portal_catalog.read_bytes(portal_source._git, args.docs, args.target)
        if catalog is not None and not catalog.decode("utf-8-sig").strip():
            raise ValueError
        stage = "origin"
        with _client(os.environ["KB_PORTAL_ORIGIN"]) as http:
            stage = "response"
            result = _verify(http, args.docs, args.target, pages, catalog)
    except (
        HTTPException,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        RecursionError,
        subprocess.SubprocessError,
        httpx.HTTPError,
        httpx.InvalidURL,
        httpx.StreamError,
    ):
        print(canonical({"error": f"portal_{stage}_failed"}))
        return 2
    finally:
        logging.disable(previous)
    print(canonical(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
