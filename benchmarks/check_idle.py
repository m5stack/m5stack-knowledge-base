"""Replay HTTP connection reuse around the 5 s client pool expiry.

Use a dedicated short-lived identity, BASE_URL, KB_TOKEN_FILE and optional
KB_CA_FILE. No retries. Each pair uses its own default HTTPX connection pool.
"""

import asyncio
import json
import os
import ssl
from collections import Counter
from pathlib import Path

import httpx


async def sample(url, headers, context, delay):
    async with httpx.AsyncClient(
        base_url=url, verify=context, trust_env=False, headers=headers
    ) as client:
        try:
            first = await client.get("/api/v1/me")
            first.raise_for_status()
            await asyncio.sleep(delay)
            second = await client.get("/api/v1/me")
            second.raise_for_status()
            if first.extensions["network_stream"] is second.extensions["network_stream"]:
                return "reused"
            return "reconnected"
        except httpx.HTTPError as exc:
            return type(exc).__name__


async def probe():
    url = httpx.URL(os.environ["BASE_URL"])
    if url.username or url.password or url.query or url.fragment or not url.host:
        raise ValueError
    if url.scheme != "https" and not (
        url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError
    context = ssl.create_default_context(cafile=os.getenv("KB_CA_FILE") or None)
    token = Path(os.environ["KB_TOKEN_FILE"]).read_text().strip()
    if not token or not token.isascii() or not token.isprintable():
        raise ValueError
    headers = {"Authorization": "Bearer " + token}
    counts = Counter()
    for _ in range(2):
        pairs = (sample(url, headers, context, 4.990 + i * 0.00025) for i in range(36))
        counts.update(await asyncio.gather(*pairs))
    return {
        "total": counts.total(),
        "passed": counts["reused"] + counts["reconnected"],
        "pairs": counts,
    }


if __name__ == "__main__":
    try:
        result = asyncio.run(probe())
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        print(json.dumps({"error": "Check configuration"}))
        raise SystemExit(2) from None
    print(json.dumps(result, indent=2))
    raise SystemExit(int(result["passed"] != result["total"]))
