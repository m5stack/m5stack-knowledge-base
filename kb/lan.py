"""Opt-in, direct-network access to a fixed set of published sources.

A guest is derived from the connection on each request. It is neither a
shared API key nor a session. Never reuse it for an explicit, invalid identity.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network
from urllib.parse import urlsplit

from . import pdf_text
from .access import Identity, Policy
from .db import canonical, check, digest

_PRIVATE = tuple(ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
_FORWARDED = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip")
_READ = re.compile(
    r"/api/v1/(?:me|center|integrations/skill\.zip|files(?:/[a-zA-Z0-9_-]+(?:/original)?)?"
    r"|docs/[a-zA-Z0-9_-]+/revisions/[1-9][0-9]*/text)/?"
)
_POST = {"/api/v1/files/search", "/api/v1/search", "/api/v1/facts", "/mcp"}


class Reader(Identity):
    def recheck(self, db):
        # A new collection or a switch to an upload channel must never opt in
        # by accident. Recheck even between retrieval and model egress.
        allowed = {r[0] for r in db.execute("SELECT id FROM collections WHERE channel='sync'")}
        check(
            self.policy.collections() <= allowed - {pdf_text.COLLECTION},
            403,
            "Published collection unavailable",
        )


def _values(name):
    return tuple(sorted({part.strip() for part in os.getenv(name, "").split(",") if part.strip()}))


def _authority(value):
    parsed = urlsplit("//" + value)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.netloc != value
        or not re.fullmatch(r"[a-zA-Z0-9.\-:\[\]]+", value)
        or value.endswith(":")
        or parsed.port == 0
    ):
        raise ValueError("Expected a host and optional port")
    return value.lower()


@dataclass(frozen=True)
class Access:
    networks: tuple[IPv4Network | IPv6Network, ...]
    hosts: frozenset[str]
    reader: Reader

    @classmethod
    def from_env(cls, store):
        networks = tuple(ip_network(cidr, strict=True) for cidr in _values("KB_LAN_NETWORKS"))
        hosts = frozenset(_authority(h) for h in _values("KB_LAN_HOSTS"))
        collections = list(_values("KB_LAN_COLLECTIONS"))
        if not any((networks, hosts, collections)):
            return None
        if not all((networks, hosts, collections)):
            raise ValueError("Set explicit LAN networks, hosts and published collections together")
        for net in networks:
            local = net.num_addresses == 1 and net.network_address.is_loopback
            if not local and not any(net.version == n.version and net.subnet_of(n) for n in _PRIVATE):
                raise ValueError("Expected a private LAN subnet or a single loopback address")
        policy = Policy(
            name="公司内网",
            scopes=["files.read", "search", "text.read"],
            files_collections=collections,
            search_collections=collections,
            text_collections=collections,
        )
        version = int(digest(canonical(collections))[:15], 16)
        reader = Reader("lan-reader", version, policy)
        with store.connect() as db:
            reader.recheck(db)
        return cls(networks, hosts, reader)

    def peer(self, request) -> IPv4Address | IPv6Address | None:
        headers = request.headers
        if (
            not request.client
            or len(headers.getlist("host")) != 1
            or headers["host"].lower() not in self.hosts
            or any(name in headers for name in _FORWARDED)
        ):
            return None
        try:
            address = ip_address(request.client.host)
        except ValueError:
            return None
        if isinstance(address, IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if address.is_unspecified or address.is_multicast:
            return None
        return address if any(address in n for n in self.networks) else None

    def authorize(self, store, method, path):
        # Fail closed for new endpoints, including future read-like POSTs.
        check(
            (method == "GET" and _READ.fullmatch(path))
            or (method == "POST" and path.removesuffix("/") in _POST),
            403,
            "This network allows read-only access",
        )
        with store.connect() as db:
            self.reader.recheck(db)
        return self.reader
