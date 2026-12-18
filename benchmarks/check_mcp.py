"""Exercise the Python MCP client handshake and compare live pilot results with HTTP."""

import asyncio
import hashlib
import json
import os
import ssl
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    base = os.environ["BASE_URL"].rstrip("/")
    if not base.startswith("https://") and httpx.URL(base).host not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        raise ValueError("Use HTTPS")
    token = Path(os.environ["KB_TOKEN_FILE"]).read_text().strip()
    ctx = ssl.create_default_context(cafile=os.getenv("KB_CA_FILE"))
    async with (
        httpx.AsyncClient(
            base_url=base, trust_env=False, verify=ctx, headers={"Authorization": "Bearer " + token}
        ) as http,
        streamable_http_client(base + "/mcp", http_client=http) as (rx, tx, _),
        ClientSession(rx, tx) as mcp,
    ):
        hello = await mcp.initialize()
        tools = {tool.name: tool for tool in (await mcp.list_tools()).tools}
        names = sorted(tools)
        assert {
            "find_files",
            "list_files",
            "get_original_file",
            "search",
            "read",
            "facts",
        } <= set(names)
        assert not any("admin" in name for name in names)
        profile = (await http.get("/api/v1/me")).raise_for_status().json()
        allowed = set(profile["write_collections"])
        allowed.update(g["collection"] for g in profile["write_docs"] + profile["write_prefixes"])
        writable = "write" in profile["scopes"] and any(
            c["id"] in allowed and c["channel"] == "upload" for c in profile["collections"]
        )
        assert ("write_document" in names) == ("get_write_job" in names) == writable
        for name, tool in tools.items():
            assert tool.annotations.readOnlyHint == (name != "write_document")

        async def call(name, params):
            replied = await mcp.call_tool(name, params)
            assert not replied.isError and replied.structuredContent is not None
            return replied.structuredContent

        total = 0
        for source in ("queries-13.json", "synonym-queries.json"):
            for q in json.loads(Path(__file__).with_name(source).read_text()):
                args = {"q": q["query"], "limit": 100 if q["id"] == "q9" else 5}
                result = await call("search", args)
                expected = (await http.post("/api/v1/search", json=args)).json()
                assert result == expected, q["id"]
                total += 1
        result = await call("facts", {"q": "CoreS3 的 Flash 多大"})
        row = result["results"][0]
        assert row["value"] == "16MB"
        ref = row["citation"]
        doc = await call("read", {"doc_id": ref["doc_id"], "revision": ref["revision"], "limit": 16000})
        assert "16MB" in doc["text"].splitlines()[ref["line_start"] - 1]
        clue = await call("find_files", {"q": "找 CoreS3 管供电的芯片手册"})
        assert clue["results"][0]["subject"] == "AXP2101"
        assert clue["results"][0]["availability"] == "reference_only"
        assert "links" not in clue["results"][0]
        assert clue["evidence"][0]["citation"]["line_start"] == 75
        files = await call("find_files", {"q": "找一下 K128 的原理图"})
        asset = files["results"][0]
        directory = await call("list_files", {"collection": "schematics", "path": "K128"})
        assert any(r["asset_id"] == asset["asset_id"] for r in directory["results"])
        fixed = await call("get_original_file", {"asset_id": asset["asset_id"]})
        assert fixed["sha256"] == asset["sha256"]
        raw = (await http.get(fixed["links"]["original"])).raise_for_status().content
        assert hashlib.sha256(raw).hexdigest() == asset["sha256"]
        print(
            json.dumps(
                {
                    "protocol": hello.protocolVersion,
                    "tools": names,
                    "questions_equal": total,
                    "flash_line": ref["line_start"],
                    "manual_lines": [75, clue["results"][0]["evidence_line"]],
                    "download_bytes": len(raw),
                    "download_sha256": asset["sha256"],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
