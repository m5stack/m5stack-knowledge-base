"""Run the pilot query mix while updating an unrelated, private progress document.

Only use prepared pilot inputs. This starts its own empty temporary library,
two identities, a loopback server and a worker. No live base URL or key is used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from time import perf_counter

import httpx

from benchmarks.replay_files import service
from benchmarks.service_load import evaluate
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from kb.importer import import_plan
from kb.worker import run


def setup(store, plans):
    bootstrap(store)
    with store.connect() as db, transaction(db):
        for collection in ("code:M5Unified", "licenses"):
            db.execute("INSERT INTO collections(id,channel) VALUES(?,'sync')", (collection,))
        allowed = ["products-docs", "datasheets", "schematics", "design-sources"]
        reader = Policy(
            name="reader",
            scopes=["search", "files.read"],
            search_collections=["products-docs"],
            files_collections=allowed,
        )
        writer = Policy(
            name="editor",
            scopes=["write", "search", "files.read"],
            search_collections=["progress"],
            files_collections=["progress"],
            write_docs=[{"collection": "progress", "doc_key": "probe"}],
        )
        grants = [
            {"Authorization": "Bearer " + issue(db, policy, actor="local")["token"]}
            for policy in (reader, writer)
        ]
    registered = sum(item["registered"] for plan in plans for item in import_plan(store, plan))
    counts = run(store, once=True)
    assert not counts.get("failed"), "Pilot parsing failed"
    return *grants, registered


async def updates(store, writer, seconds, rate):
    last = None
    start = perf_counter()
    count = 0
    for i in range(int(seconds * rate)):
        await asyncio.sleep(max(0, start + (i + 0.25) / rate - perf_counter()))
        marker = f"progressrevision{i + 1}"
        response = await writer.put(
            "/api/v1/collections/progress/docs/probe",
            json={"markdown": marker, "expected_revision": i},
        )
        receipt = response.raise_for_status().json()
        assert receipt["revision"] == i + 1
        pending = await writer.post("/api/v1/search", json={"q": last or marker})
        assert pending.raise_for_status().json()["results"] == []
        assert await asyncio.to_thread(run, store, once=True) == {"ready": 1}
        hit = await writer.post("/api/v1/search", json={"q": marker})
        (result,) = hit.raise_for_status().json()["results"]
        citation = result["citation"]
        assert (citation["asset_id"], citation["revision"]) == (receipt["asset_id"], i + 1)
        raw = await writer.get(citation["links"]["original"])
        assert raw.raise_for_status().text == marker
        last = marker
        count += 1
    return count


async def run_mix(store, url, grants, seconds, qps, rate):
    read, edit, registered = grants
    async with (
        httpx.AsyncClient(base_url=url, headers=read, trust_env=False) as reader,
        httpx.AsyncClient(base_url=url, headers=edit, trust_env=False) as writer,
    ):
        report, writes = await asyncio.gather(
            evaluate(reader, seconds=seconds, qps=qps, concurrency=8, warmup=0),
            updates(store, writer, seconds, rate),
        )
        denied = await reader.post("/api/v1/search", json={"q": "probe", "collections": ["progress"]})
        assert denied.status_code == 403
        report.update(
            registered=registered,
            progress_revisions=writes,
            updates_per_second=rate,
            writer_readbacks=writes,
            denied_unrelated=denied.status_code,
            transport="loopback",
        )
        return report


def exercise(plans, seconds, qps, rate):
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        grants = setup(store, plans)
        with service(store, live=True) as http:
            return asyncio.run(run_mix(store, http.base_url, grants, seconds, qps, rate))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", type=Path, nargs="+")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--qps", type=int, default=50)
    parser.add_argument("--updates-per-second", type=int, default=2)
    args = parser.parse_args()
    if min(args.qps, args.seconds, args.updates_per_second) < 1:
        parser.error("Expected positive duration and rates")
    result = exercise(args.plans, args.seconds, args.qps, args.updates_per_second)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
