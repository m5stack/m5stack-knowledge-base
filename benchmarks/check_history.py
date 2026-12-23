"""Replay the actual CoreS3 correction on private, disposable loopback servers.

From the project root, with the complete Git history available locally, run
    uv run python -m benchmarks.check_history ../nuxt-m5-docs > history-report.json

The only input is a Git checkout. No KB_HOME, live service URL, credentials,
checkout changes or remote Git operations are required. The report contains
public source coordinates and check results only. A failed check exits nonzero.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from fastapi import HTTPException

from kb import recovery, worker
from kb.access import bootstrap
from kb.db import Store
from kb.importer import Source, sync

if __package__:
    from .replay_files import service
else:
    from replay_files import service

DOCS = Path(__file__).resolve().parents[2] / "nuxt-m5-docs"
PATH = "static/zh_CN/core/CoreS3.md"
COLLECTION = "products-docs"
API = "/api/v1"
ADMIN = API + "/admin"


@dataclass(frozen=True)
class SourceCell:
    commit: str
    sha256: str
    line: int
    weight: str


BEFORE = SourceCell(
    "f220c37bf1bf00fcd0df225e50c2d9c97c3baaed",
    "8999d636e68bbe5695bc1966079593d31b3fc69712a3a4acd86a4bd7726576fc",
    82,
    "72.7g",
)
AFTER = SourceCell(
    "e830c604d4ee559671055d51969cf223fb280722",
    "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046",
    83,
    "78.2g",
)


class Mismatch(Exception):
    """Only locally defined check names may be used as diagnostics."""


def require(ok, code):
    if not ok:
        raise Mismatch(code)


def sources(docs):
    """Check parentage, bytes and cells independently of the connector and parser."""

    def git(*args):
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(docs), *args],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        require(result.returncode == 0, "local_history_unavailable")
        return result.stdout

    require(
        git("show", "-s", "--format=%P", AFTER.commit).decode().strip() == BEFORE.commit, "git_parent"
    )
    originals = {}
    for cell in (BEFORE, AFTER):
        raw = git("cat-file", "blob", f"{cell.commit}:{PATH}")
        require(hashlib.sha256(raw).hexdigest() == cell.sha256, "git_digest")
        row = raw.decode().splitlines()[cell.line - 1].split("|")
        require([part.strip() for part in row] == ["", "产品重量", cell.weight, ""], "git_cell")
        originals[cell.commit] = raw
    return originals


class Replay:
    def __init__(self, store, originals, report):
        self.store = store
        self.originals = originals
        self.report = report
        self.admin = {"Authorization": "Bearer " + bootstrap(store)["token"]}
        self.pins = []
        self.snapshot = None
        self.rpc_id = 0

    def grant(self):
        response = self.client.post(
            ADMIN + "/keys",
            headers=self.admin,
            json={
                "name": "history-reader",
                "scopes": ["search", "files.read", "text.read"],
                "search_collections": [COLLECTION],
                "files_collections": [COLLECTION],
                "text_collections": [COLLECTION],
            },
        )
        require(response.status_code == 201, "reader_grant")
        self.reader = {"Authorization": "Bearer " + response.json()["token"]}

    def both(self, name, args, status=200):
        """Require the same outcome and data on REST and MCP for every read."""
        if name == "read":
            url = f"{API}/docs/{args['doc_id']}/revisions/{args['revision']}/text"
            res = self.client.get(
                url, headers=self.reader, params={"offset": args["offset"], "limit": args["limit"]}
            )
        elif name == "get_original_file":
            res = self.client.get(API + "/files/" + args["asset_id"], headers=self.reader)
        else:
            endpoint = "files/search" if name == "find_files" else name
            res = self.client.post(API + "/" + endpoint, headers=self.reader, json=args)
        require(res.status_code == status, "http_" + name)
        body = res.json()
        self.rpc_id += 1
        rpc = self.client.post(
            "/mcp",
            headers={**self.reader, "Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": self.rpc_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        )
        require(rpc.status_code == 200, "mcp_status")
        packet = rpc.json()
        require(packet["jsonrpc"] == "2.0" and packet["id"] == self.rpc_id, "mcp_envelope")
        result = packet["result"]
        data = result["structuredContent"]
        require(result["isError"] is (status != 200), "mcp_outcome")
        require(json.loads(result["content"][0]["text"]) == data, "mcp_projection")
        if status == 200:
            require(body == data, "parity_" + name)
        else:
            require(data == {**body, "status": status} and set(body) == {"detail"}, "denial_" + name)
        self.report["paired_checks"] += 1
        return body

    def ingest(self, docs, cell, sku):
        metadata = {"product": "CoreS3", "series": "Core", "locale": "zh_CN"}
        if sku:
            metadata["sku"] = sku
        source = Source(
            source="CoreS3 Git history",
            connector="git",
            collection=COLLECTION,
            root=".",
            source_rev=cell.commit,
            expected_snapshot=self.snapshot,
            entries=[{"path": PATH, "sha256": cell.sha256, "metadata": metadata}],
        )
        if len(self.pins) == 1:
            try:
                sync(self.store, source.model_copy(update={"expected_snapshot": None}), docs)
            except HTTPException as error:
                require(error.status_code == 409, "snapshot_conflict")
            else:
                raise Mismatch("unguarded_snapshot_change")
        result = sync(self.store, source, docs)
        require(result["changed"] == result["registered"] == 1, "publication")
        require(result["snapshot"] != self.snapshot, "snapshot_identity")
        self.snapshot = result["snapshot"]
        replay = sync(self.store, source, docs)
        require(replay["changed"] == 0 and replay["snapshot"] == self.snapshot, "idempotence")

    def rollback(self):
        url = ADMIN + "/docs/" + self.pins[0]["doc_id"] + "/rollback"
        for expected, status in [(2, 409), (3, 200)]:
            res = self.client.post(
                url, headers=self.admin, json={"revision": 1, "expected_revision": expected}
            )
            require(res.status_code == status, "rollback_status")
        receipt = res.json()
        require(receipt["status"] == "published" and receipt["revision"] == 4, "rollback_revision")
        return receipt["asset_id"]

    def pin(self, cell, sku, rollback_id):
        rows = self.both("find_files", {"filters": {"path": PATH}})
        require(
            rows["outcome"] == "found" and rows["total"] == len(rows["results"]) == 1, "current_file"
        )
        item = rows["results"][0]
        doc_id = self.pins[0]["doc_id"] if self.pins else item["doc_id"]
        aid = item["asset_id"]
        require(doc_id and aid and all(p["asset_id"] != aid for p in self.pins), "immutable_asset")
        require(rollback_id is None or rollback_id == aid, "rollback_pointer")
        pin = {
            "doc_id": doc_id,
            "asset_id": aid,
            "revision": len(self.pins) + 1,
            "collection": COLLECTION,
            "source_rev": cell.commit,
            "sha256": cell.sha256,
            "links": {"original": f"{API}/files/{aid}/original"},
        }
        if sku:
            pin["sku"] = sku
        require(pin.items() <= item.items() and item.get("sku") == sku, "current_binding")
        require(item["parse_status"] == "pending", "pending_registration")
        self.pins.append(pin)

    def lookup(self, state):
        """Check explicit facts, natural language and full text at the same pointer."""
        results = []
        pin = self.pins[-1]
        cell = BEFORE if pin["source_rev"] == BEFORE.commit else AFTER
        for name, args in (
            ("facts", {"filters": {"product": "CoreS3"}, "attribute": "product_weight"}),
            ("search", {"q": "CoreS3 机身有多沉"}),
        ):
            data = self.both(name, args)
            require(not data.get("degraded"), "unexpected_degradation")
            if state != "ready":
                require(
                    data["outcome"] == "insufficient_evidence"
                    and data["results"] == []
                    and data["total"] == 0,
                    "stale_fact",
                )
                require(
                    data["index_status"] == ({"pending": 1} if state == "pending" else {}),
                    "index_visibility",
                )
                continue
            require(
                data["outcome"] == "found" and data["total"] == len(data["results"]) == 1, "fact_count"
            )
            require(data["index_status"] == {"ready": 1}, "ready_state")
            row = data["results"][0]
            require(
                row["value"] == cell.weight and row["key"] == "product_weight" and row["unit"] == "g",
                "weight",
            )
            citation = row["citation"]
            require(
                pin.items() <= citation.items() and citation.get("sku") == pin.get("sku"),
                "fact_binding",
            )
            require(
                citation["line_start"] == citation["line_end"] == cell.line and citation["column"] == 2,
                "source_location",
            )
            results.append(row)
        if state == "ready":
            sku = self.both("facts", {"filters": {"sku": "K128"}, "attribute": "product_weight"})
            require(sku["results"] == (results[:1] if pin.get("sku") else []), "metadata_filter")
        # Search both literals. Never treat the decimal suffix of another
        # quantity (such as gross weight) as evidence of the old weight.
        for source in (BEFORE, AFTER):
            hits = self.both("search", {"q": "CoreS3 " + source.weight})
            require(not hits.get("degraded"), "full_text_degraded")
            if state != "ready":
                require(hits["results"] == [] and hits["total"] == 0, "stale_passage")
                continue
            for passage in hits["results"]:
                require(
                    passage["type"] == "passage" and pin.items() <= passage["citation"].items(),
                    "passage_binding",
                )
            if source == cell:
                require(
                    hits["outcome"] == "found"
                    and hits["results"]
                    and hits["results"][0]["citation"]["line_start"] == source.line
                    and source.weight in hits["results"][0]["snippet"],
                    "passage_location",
                )
            else:
                require(hits["total"] == 0 and not hits["results"], "old_weight_partial_match")
            results.extend(hits["results"])
        return results

    def fixed(self, pin, state="ready"):
        """Resolve the revision and asset from the original citation, even after rollback."""
        gone = state == "withdrawn"
        item = self.both("get_original_file", {"asset_id": pin["asset_id"]}, 404 if gone else 200)
        raw = self.client.get(pin["links"]["original"], headers=self.reader)
        if gone:
            require(raw.status_code == 404, "withdrawn_original")
        else:
            require(
                pin.items() <= item.items()
                and item.get("sku") == pin.get("sku")
                and item["parse_status"] == state,
                "original_binding",
            )
            require(
                raw.status_code == 200 and raw.content == self.originals[pin["source_rev"]],
                "original_bytes",
            )
        expected = self.originals[pin["source_rev"]].decode()
        offset = 0
        while True:
            args = {
                "doc_id": pin["doc_id"],
                "revision": pin["revision"],
                "offset": offset,
                "limit": 16000,
            }
            text = self.both("read", args, {"ready": 200, "pending": 409, "withdrawn": 404}[state])
            if state != "ready":
                break
            require(
                pin.items() <= text["citation"].items()
                and text["citation"].get("sku") == pin.get("sku"),
                "text_binding",
            )
            require(text["offset"] == offset and text["total"] == len(expected), "pagination")
            require(text["text"] == expected[offset : offset + 16000], "text_bytes")
            offset += len(text["text"])
            require(text["next_offset"] == (offset if offset < len(expected) else None), "next_offset")
            if offset == len(expected):
                break

    def publish(self, docs, step, cell, sku=None):
        self.report["phase"] = step
        if step == "rollback":
            rollback_id = self.rollback()
        else:
            self.ingest(docs, cell, sku)
            rollback_id = None
        self.pin(cell, sku, rollback_id)
        self.lookup("pending")
        self.fixed(self.pins[-1], "pending")
        for old in self.pins[:-1]:
            self.fixed(old)
        require(worker.run(self.store, once=True) == {"ready": 1}, "worker")
        ready = self.lookup("ready")
        self.fixed(self.pins[-1])
        self.report["events"].append(
            {
                "step": step,
                "revision": len(self.pins),
                "line": cell.line,
                "weight": cell.weight,
                "sku": sku,
                "pending_hits": 0,
                "older_pins_verified": len(self.pins) - 1,
            }
        )
        return ready

    def withdraw(self):
        self.report["phase"] = "withdraw"
        url = ADMIN + "/docs/" + self.pins[0]["doc_id"]
        for revision, status in [(3, 409), (4, 200)]:
            response = self.client.delete(url, headers={**self.admin, "If-Match": f'"{revision}"'})
            require(response.status_code == status, "withdrawal_status")
        require(response.json()["status"] == "deleted", "withdrawal_result")
        self.hidden()

    def hidden(self):
        self.lookup("withdrawn")
        rows = self.both("find_files", {"filters": {"path": PATH}, "include_history": True})
        require(rows["outcome"] == "not_found" and rows["results"] == [], "withdrawn_file")
        for pin in self.pins:
            self.fixed(pin, "withdrawn")

    def exercise(self, docs, scratch):
        with service(self.store, live=True) as client:
            self.client = client
            self.grant()
            self.publish(docs, "initial", BEFORE)
            self.publish(docs, "content_update", AFTER)
            self.publish(docs, "metadata_only", AFTER, "K128")
            expected = self.publish(docs, "rollback", BEFORE)
            self.report["phase"] = "reindex"
            res = client.post(ADMIN + "/reindex", headers=self.admin, json={"collection": COLLECTION})
            require(res.status_code == 202 and res.json() == {"queued": 1}, "reindex_queue")
            self.lookup("pending")
            require(worker.run(self.store, once=True) == {"ready": 1}, "reindex_worker")
            require(self.lookup("ready") == expected, "reindex_equivalence")
            self.report["phase"] = "rebuild"
            snapshot = scratch / "snapshot"
            backup = recovery.backup(self.store, snapshot)
            require(backup["revisions"] == 4 and backup["unique_blobs"] == 2, "deduplication")
            target = scratch / "fresh"
            result = recovery.restore(self.store, snapshot, target)
            require((result["ready"], result["history"], result["failed"]) == (1, 3, 0), "fresh_index")
            restored = Store(target)
            require(recovery.verify(restored)["indexed_revisions"] == 4, "recovered_inventory")
            with service(restored, live=True) as recovered_client:
                self.client = recovered_client
                require(self.lookup("ready") == expected, "rebuild_equivalence")
                for pin in self.pins:
                    self.fixed(pin)
            self.client = client
            self.withdraw()
            self.report["phase"] = "restore_after_withdrawal"
            target = scratch / "withdrawn"
            recovery.restore(self.store, snapshot, target)
            with service(Store(target), live=True) as recovered_client:
                self.client = recovered_client
                self.hidden()
        self.report.update(
            reindex_consistent=True,
            recovered_revisions=4,
            unique_blobs=2,
            withdrawn_revisions=4,
            resurrected_revisions=0,
        )


def run(docs: Path = DOCS):
    report = {
        "passed": False,
        "phase": "git_preflight",
        "connector": "git",
        "protocols": ["http", "mcp"],
        "transport": "loopback",
        "paired_checks": 0,
        "events": [],
        "source": PATH,
        "before": asdict(BEFORE),
        "after": asdict(AFTER),
        "reproduce": "uv run python -m benchmarks.check_history ../nuxt-m5-docs > history-report.json",
    }
    try:
        originals = sources(docs)
        report["phase"] = "temporary_service"
        with tempfile.TemporaryDirectory(prefix="kb-history-") as tmp:
            # 系统临时目录可能经由符号链接；仅规范化本次创建的私有目录。
            scratch = Path(tmp).resolve(strict=True)
            replay = Replay(Store(scratch / "primary"), originals, report)
            replay.exercise(docs, scratch)
    except Mismatch as exc:
        report["failure"] = str(exc)
    except Exception:  # noqa: BLE001
        # Raw exception details may contain temporary paths, headers or response text.
        report["failure"] = "execution_error"
    else:
        report.update(passed=True, phase="complete")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "docs", type=Path, default=DOCS, nargs="?", help="Local nuxt-m5-docs repository"
    )
    output = run(parser.parse_args().docs)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    raise SystemExit(0 if output["passed"] else 1)
