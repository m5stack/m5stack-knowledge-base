"""Replay ten immutable product snapshots in disposable libraries over loopback HTTP and MCP."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import defaultdict
from pathlib import Path

from fastapi import HTTPException

from benchmarks.check_originals import evaluate
from benchmarks.replay_files import require, service
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from kb.originals import ASSET, as_asset, publish
from kb.recovery import verify
from kb.worker import run as parse
from ops.fetch_original import metadata
from ops.prepare_pilot import PAGE
from ops.product_sync import COLLECTION, prepare, refresh

# commit, eligible, added, content change, metadata-only, removed from scope
SAMPLES = {
    "weekly": [
        ("4a356fcc3b02c200fc5068aba386d62b3e8d22ea", 656, 656, 0, 0, 0),
        ("6beeab95cf4ffe54f8c44a097ccf82acb3f25dff", 658, 2, 43, 0, 0),
        ("d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810", 661, 3, 98, 0, 0),
    ],
    "adjacent": [
        ("eb89f2f0dda9efb79aa2fc82396e67b52f5d2aa8", 615, 615, 0, 0, 0),
        ("b10bf7451b4ef562495248e4e2954f28e711a8f4", 615, 0, 0, 0, 0),
        ("7268ab19aee979e7e22c0435095070dc1e565195", 617, 2, 0, 0, 0),
        ("54a5d76aad6ed705ff422e58db8a91b030d2dba5", 617, 0, 8, 0, 0),
        ("f0989e332259857bf6f48689cb4ad7e183726c0a", 615, 0, 4, 0, 2),
    ],
    "metadata": [
        ("4b637e7726d156f9f4110af91682d235835835dd", 654, 654, 0, 0, 0),
        ("7b66e6ad743e5b23a2fe017f8ace47856dd8722e", 656, 2, 0, 1, 0),
    ],
}


def current(store):
    with store.connect() as db:
        return {
            row["path"]: row
            for row in map(
                as_asset,
                db.execute(ASSET + " AND revision=current_revision AND collection=?", (COLLECTION,)),
            )
        }


def manual(store, page, folder):
    lines = (folder / "pages" / PAGE).read_text().splitlines()
    (line,) = [n for n, s in enumerate(lines, 1) if "AXP2101" in s and ".pdf" in s]
    require(line == 318, "earlier_reference")
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "datasheets",
            "sample",
            {
                "kind": "datasheet",
                "path": "AXP2101.pdf",
                "product": "CoreS3",
                "subject": "AXP2101",
                "evidence_path": PAGE,
                "evidence_line": line,
                "source_rev": page["source_rev"],
            },
            None,
        )["asset_id"]


def fetch(client, root, folder, checks, before, after):
    """Check current delivery and pinned historical bytes for each changed path."""
    groups = defaultdict(list)
    for entry in checks:
        path = entry["path"]
        groups[after[path]["source_rev"]].append({"path": path, "sha256": entry["sha256"]})
    plan = root / "approved.json"
    plan.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "collection": COLLECTION,
                        "source_rev": rev,
                        "root": str(folder / "pages"),
                        "entries": rows,
                    }
                    for rev, rows in groups.items()
                ]
            }
        )
    )
    reports = [evaluate(client, plan, mcp=flag) for flag in (False, True)]
    for r in reports:
        require(r["downloads"] == len(checks) and not r["references"], "originals")
    require(
        [r["binding_sha256"] for r in reports[0]["rows"]]
        == [r["binding_sha256"] for r in reports[1]["rows"]],
        "file identity",
    )
    old_count = 0
    for path, old in before.items():
        if after[path]["asset_id"] == old["asset_id"]:
            continue
        item = metadata(client, True, "get_original_file", {"asset_id": old["asset_id"]})
        data = client.get(item["links"]["original"]).raise_for_status().content
        require(
            item["revision"] == old["revision"]
            and item["doc_id"] == old["doc_id"]
            and hashlib.sha256(data).hexdigest() == old["sha256"],
            "historical",
        )
        old_count += 1
    return {
        "verified_per_protocol": len(checks),
        "bytes_per_protocol": reports[0]["verified_bytes"],
        "previous_downloads": old_count,
    }


def series(name, root, folder_for):
    store = Store(root / name)
    bootstrap(store)
    with store.connect() as db, transaction(db):
        reader = issue(
            db,
            Policy(
                name="sample",
                scopes=["files.read", "text.read", "search"],
                files_collections=[COLLECTION, "datasheets"],
                text_collections=[COLLECTION],
                search_collections=[COLLECTION],
            ),
            actor="local",
        )
    events = []
    with service(store, live=True) as client:
        client.headers["Authorization"] = "Bearer " + reader["token"]
        for index, (commit, size, added, changed, meta, removed) in enumerate(SAMPLES[name]):
            folder = folder_for(index, commit)
            pages = json.loads((folder / "products.json").read_text())["pages"]
            require(len(pages) == size, "catalog_size")
            before = current(store)
            preview = refresh(store, folder)
            require(before == current(store), "preview_changed_state")
            counts = preview["counts"]
            require(
                [counts.get(k, 0) for k in ("added", "content", "metadata")] == [added, changed, meta],
                "change_counts",
            )
            require(len(preview["blocked"]) == removed, "scope_removed")
            event = {
                "target": commit,
                "eligible": size,
                "counts": counts,
                "unchanged": preview["unchanged"],
                "blocked": removed,
            }
            if removed:
                require(preview["preview_sha256"] is None, "unsafe_approval")
                try:
                    refresh(store, folder, expected="0" * 64)
                except HTTPException as exc:
                    require(exc.status_code == 409, "blocked_status")
                else:
                    raise ValueError("unexpected release")
                require(
                    current(store) == before and not parse(store, once=True), "withdrawal_published"
                )
                for block in preview["blocked"]:
                    old = before[block["path"]]
                    item = metadata(client, True, "get_original_file", {"asset_id": old["asset_id"]})
                    body = client.get(item["links"]["original"]).raise_for_status().content
                    require(hashlib.sha256(body).hexdigest() == old["sha256"], "still_published")
                event.update(active=len(before), published=0, retained_checks=removed)
                events.append(event)
                continue
            result = refresh(store, folder, expected=preview["preview_sha256"])
            n = changed + added + meta
            require(result["published"] == n and result["unchanged"] == size - n, "published")
            require(parse(store, once=True) == ({"ready": n} if n else {}), "worker")
            after = current(store)
            require(len(after) == size, "current")
            checks = []
            for page in pages:
                path = page["path"]
                asset = after[path]
                require(
                    all(asset[k] == page[k] for k in ("sha256", "product", "sku", "series")), "metadata"
                )
                prev = before.get(path)
                if prev:
                    require(prev["doc_id"] == asset["doc_id"], "identity")
                    if prev["sha256"] == page["sha256"] and all(
                        prev[k] == page[k] for k in ("product", "sku", "series")
                    ):
                        require(prev == asset, "unchanged_binding")
                        continue
                    require(asset["revision"] == prev["revision"] + 1, "revision")
                require(asset["source_rev"] == commit, "commit")
                checks.append(page)
            require(len(checks) == n, "diff")
            if name == "weekly" and index == 1:
                reference = manual(store, after[PAGE], folder)
                item = metadata(client, False, "get_original_file", {"asset_id": reference})
                require(item["source_citation"]["line_start"] == 318, "reference")
            if name == "weekly" and index == 2:
                item = metadata(client, True, "get_original_file", {"asset_id": reference})
                require("source_citation" not in item and "evidence_line" not in item, "stale_line")
                require(sum(e["citations_to_review"] for e in result["changes"]) == 1, "review_count")
                question = {"q": "CoreS3 的电源管理芯片是什么"}
                http = client.post("/api/v1/facts", json=question).raise_for_status().json()
                mcp = metadata(client, True, "facts", question)
                require(http == mcp, "fact_parity")
                for found in (http, mcp):
                    require(
                        found["results"][0]["citation"]["line_start"] == 75
                        and "AXP2101" in found["results"][0]["value"],
                        "chip_line",
                    )
                event.update(old_line_hidden=318, chip_line=75)
            replay = refresh(store, folder)
            require(not replay["changes"] and not replay["blocked"], "repeat")
            event.update(
                published=n, active=len(after), **fetch(client, root, folder, checks, before, after)
            )
            events.append(event)
    return {"events": events, "verified": verify(store)}


def run(docs):
    results = {}
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for name, chain in SAMPLES.items():

            def build(index, commit, chain=chain, name=name):
                folder = root / (name + "-" + str(index))
                prepare(folder, docs, commit, [chain[index - 1][0]] if index else [])
                return folder

            results[name] = series(name, root, build)
    return {"passed": True, "transport": "loopback", "protocols": ["http", "mcp"], "series": results}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("docs", type=Path)
    print(json.dumps(run(args.parse_args().docs), indent=2))
