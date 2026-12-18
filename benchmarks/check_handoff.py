"""Run a synthetic cross-client collaboration replay in an empty loopback library.

Requires the development MCP SDK. Never uses an existing server or credentials.
"""

import asyncio
import hashlib
import json
import tempfile
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from kb.access import bootstrap
from kb.db import Store
from kb.worker import run as process

from .replay_files import service

TARGET = {"collection": "progress", "doc_key": "demo-progress"}
DOCUMENT = "/api/v1/collections/progress/docs/demo-progress"
FIRST = "synthetic-start"
UPDATES = ("synthetic-mcp", "synthetic-http")


async def exercise(store, base, writer, reviewer):
    def options(headers):
        return httpx.AsyncClient(base_url=base, headers=headers, trust_env=False, timeout=15)

    async with (
        options(writer) as post,
        options(reviewer) as edit,
        streamable_http_client(base + "/mcp", http_client=post) as (rx, tx, _),
        ClientSession(rx, tx) as reporter,
        streamable_http_client(base + "/mcp", http_client=edit) as (rx2, tx2, _),
        ClientSession(rx2, tx2) as developer,
    ):

        async def call(session, name, args, expected=None):
            response = await session.call_tool(name, args)
            assert response.isError == (expected is not None)
            data = response.structuredContent
            assert data == json.loads(response.content[0].text)
            if expected:
                assert data["status"] == expected
            return data

        version = (await reporter.initialize()).protocolVersion
        assert (await developer.initialize()).protocolVersion == version
        offered = {t.name: t for t in (await reporter.list_tools()).tools}
        assert set(offered) == {"get_write_job", "write_document"}
        assert offered["get_write_job"].annotations.readOnlyHint is True
        tool = offered["write_document"]
        assert tool.annotations.readOnlyHint is False and tool.annotations.destructiveHint is True
        assert tool.inputSchema["properties"]["collection"]["enum"] == ["progress"]
        assert "expected_revision" in tool.inputSchema["required"]
        args = dict(TARGET, markdown=FIRST, expected_revision=0)
        created = await call(reporter, "write_document", args)
        assert created["revision"] == 1
        assert set(created) == {"status", "doc_id", "asset_id", "job_id", "revision"}
        job = {"job_id": created["job_id"]}
        pending = await call(reporter, "get_write_job", job)
        assert pending["status"] == "pending"
        await call(developer, "get_write_job", job, 404)
        await call(reporter, "write_document", {**args, "doc_key": "other"}, 403)
        assert process(store, once=True) == {"ready": 1}
        ready = await call(reporter, "get_write_job", job)
        assert ready["status"] == "ready" and ready["revision"] == 1
        assert ready == (await post.get("/api/v1/jobs/" + job["job_id"])).json()
        point = {"doc_id": created["doc_id"], "revision": 1}
        await call(reporter, "read", point, 403)
        initial = await call(developer, "read", point)
        assert initial["text"] == FIRST

        # The two clients write different full replacements based on the same revision.
        mcp, http = await asyncio.gather(
            developer.call_tool(
                "write_document", dict(TARGET, markdown=UPDATES[0], expected_revision=1)
            ),
            edit.put(DOCUMENT, json={"expected_revision": 1, "markdown": UPDATES[1]}),
        )
        statuses = [mcp.structuredContent["status"] if mcp.isError else 200, http.status_code]
        assert sorted(statuses) == [200, 409]
        winner = statuses.index(200)
        assert process(store, once=True) == {"ready": 1}
        point["revision"] = 2
        current = await call(developer, "read", point)
        assert current["text"] == UPDATES[winner]
        merged = current["text"] + "\n" + UPDATES[1 - winner]
        receipt = await call(
            developer, "write_document", dict(TARGET, markdown=merged, expected_revision=2)
        )
        assert receipt["revision"] == 3
        assert process(store, once=True) == {"ready": 1}
        last = await call(developer, "read", {**point, "revision": 3})
        assert last["text"] == merged
        assert (await call(developer, "read", {**point, "revision": 1}))["text"] == FIRST
        original = await call(developer, "get_original_file", {"asset_id": receipt["asset_id"]})
        link = original["links"]["original"]
        assert (await post.get(link)).status_code == 403
        data = (await edit.get(link)).raise_for_status().content
        assert data == merged.encode() and original["sha256"] == hashlib.sha256(data).hexdigest()
        return {
            "passed": True,
            "synthetic": True,
            "transport": "loopback",
            "protocol": version,
            "write_only_tools": sorted(offered),
            "own_receipt": [pending["status"], ready["status"]],
            "foreign_receipt_status": 404,
            "other_document_status": 403,
            "writer_text_status": 403,
            "writer_original_status": 403,
            "competing_statuses": {"mcp": statuses[0], "http": statuses[1]},
            "verified_revisions": [1, 2, 3],
            "merged_original_bytes": len(data),
            "merged_original_sha256": original["sha256"],
        }


def replay():
    with tempfile.TemporaryDirectory() as temp:
        store = Store(Path(temp))
        admin = {"Authorization": "Bearer " + bootstrap(store)["token"]}
        with service(store, live=True) as service_client:

            def grant(name, **policy):
                r = service_client.post(
                    "/api/v1/admin/keys",
                    headers=admin,
                    json={"name": name, "write_docs": [TARGET], **policy},
                ).raise_for_status()
                return {"Authorization": "Bearer " + r.json()["token"]}

            writer = grant("reporter", scopes=["write"])
            reviewer = grant(
                "reviewer",
                scopes=["write", "search", "files.read", "text.read"],
                search_collections=["progress"],
                files_collections=["progress"],
                text_collections=["progress"],
            )
            report = asyncio.run(
                exercise(store, str(service_client.base_url).rstrip("/"), writer, reviewer)
            )
        with store.connect() as db:
            log = json.dumps([tuple(row) for row in db.execute("SELECT * FROM audit")])
            assert all(marker not in log for marker in (FIRST, *UPDATES))
            assert "mcp.write_document" in log and "mcp.get_write_job" in log
            assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 3
        return report


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
