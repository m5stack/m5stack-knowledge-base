"""Replay file-queries.json in a disposable catalog, with no parser or model.

Run `python -m benchmarks.replay_files --live` for an ephemeral loopback
server. With no flag, FastAPI serves in-process. No existing KB_HOME is opened.
The report uses only fixture IDs, never service IDs, credentials or request URLs.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote

import httpx
import uvicorn
from pypdf import PdfWriter

from kb.access import Policy, bootstrap, issue
from kb.app import create_app
from kb.db import Store, transaction
from kb.originals import blob_path, publish, stage

FIXTURE = Path(__file__).with_name("file-queries.json")
BASE = "/api/v1/files"


class Difference(Exception):
    """Only constant, public diagnostic labels are allowed here."""


def require(condition, label):
    if not condition:
        raise Difference(label)


def original(asset):
    """Small, distinct originals, including CRLF and a binary payload."""
    key = asset["asset_id"]
    if asset["availability"] == "reference_only":
        return None
    if asset["path"].endswith(".pdf"):
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": f"Synthetic fixture {key}"})
        data = io.BytesIO()
        writer.write(data)
        return data.getvalue()
    if asset["kind"] == "source_code":
        return f"// {key}\r\nint main() {{ return 0; }}\r\n".encode()
    if asset["kind"] == "design_source":
        return f'(kicad_pcb (version 20240108) (generator "fixture-{key}"))\n'.encode()
    if asset["kind"] == "firmware":
        return bytes(range(256)) + key.encode()
    return f"# 合成说明 {key}\n".encode()


def seed(store, fixture):
    credentials = {"admin": bootstrap(store)}
    expected = {}
    missing = []
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES ('code:fixture','sync')")
        for name, policy in fixture["principals"].items():
            credentials[name] = issue(db, Policy(name=name, **policy), actor="local")
        for asset in fixture["assets"]:
            key = asset["asset_id"]
            metadata = {
                k: v for k, v in asset.items() if k not in {"asset_id", "collection", "availability"}
            }
            if asset["kind"] == "source_code":
                metadata["path_in_repo"] = asset["path"]
            data = original(asset)
            blob = stage(store, asset["path"], data) if data is not None else None
            receipt = publish(db, asset["collection"], key, metadata, blob)
            expected[key] = (asset, receipt, data)
            if asset["availability"] == "unavailable":
                missing.append(blob_path(store, blob.sha256))
    # Lose one blob *after* publishing; real discovery must report unavailable.
    for path in missing:
        path.unlink()
    return credentials, expected


@contextmanager
def service(store, live):
    app = create_app(store)
    if not live:
        from fastapi.testclient import TestClient

        with TestClient(app, follow_redirects=False) as client:
            yield client
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        config = uvicorn.Config(app, access_log=False, log_config=None, lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", trust_env=False
            ) as client:
                require(client.get("/healthz").status_code == 200, "service_startup")
                yield client
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            require(not thread.is_alive(), "service_shutdown")


class Replay:
    def __init__(self, client, protocol, credentials, expected):
        self.client = client
        self.protocol = protocol
        self.auth = {
            name: {"Authorization": "Bearer " + key["token"]} for name, key in credentials.items()
        }
        self.expected = expected
        self.reverse = {receipt["asset_id"]: key for key, (_, receipt, _) in expected.items()}
        self.downloaded = {}
        self.download_count = 0
        self.total_bytes = 0
        self.rpc_id = 0

    def call(self, tool, args, principal="librarian"):
        headers = self.auth[principal]
        if self.protocol == "mcp":
            self.rpc_id += 1
            response = self.client.post(
                "/mcp",
                headers={**headers, "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": self.rpc_id,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                },
            )
            if response.status_code == 200:
                packet = response.json()
                require(packet["id"] == self.rpc_id and packet["jsonrpc"] == "2.0", "rpc_envelope")
                result = packet["result"]
                body = result["structuredContent"]
                if result.get("isError"):
                    self.no_leak(result)
                return body["status"] if result.get("isError") else 200, body
        elif tool == "find_files":
            response = self.client.post(BASE + "/search", headers=headers, json=args)
        elif tool == "list_files":
            response = self.client.get(BASE, headers=headers, params=args)
        else:
            response = self.client.get(BASE + "/" + args["asset_id"], headers=headers)
        return response.status_code, response.json()

    def denied(self, tool, args, principal, expected_status):
        status, body = self.call(tool, args, principal)
        require(status == expected_status, "denial_status")
        self.no_leak(body)

    def no_leak(self, body):
        require(
            not any(body.get(k) for k in ("results", "directories", "total", "next_cursor", "links")),
            "denial_projection",
        )
        encoded = json.dumps(body)
        require(not any(identifier in encoded for identifier in self.reverse), "denial_identifier")

    def check_record(self, row):
        key = self.reverse.get(row["asset_id"])
        require(key is not None, "asset_id")
        asset, receipt, data = self.expected[key]
        for field in (
            "collection",
            "kind",
            "product",
            "sku",
            "hardware_version",
            "version",
            "path",
            "repo",
            "commit",
            "availability",
        ):
            require(row.get(field) == asset.get(field), "metadata_" + field)
        require(row["filename"] == asset["path"].split("/")[-1], "original_filename")
        if asset.get("repo"):
            require(row["path_in_repo"] == asset["path"], "repository_path")
        require(
            row["doc_id"] == receipt["doc_id"] and row["revision"] == receipt["revision"], "revision"
        )
        require(
            row.get("sha256") == (hashlib.sha256(data).hexdigest() if data is not None else None),
            "digest",
        )
        require(row.get("size_bytes") == (len(data) if data is not None else None), "size")
        if asset["availability"] != "available":
            require(not row.get("links"), "unavailable_link")
        return key

    def download(self, row, principal):
        key = self.check_record(row)
        link = row["links"]["original"]
        require(link == f"{BASE}/{row['asset_id']}/original", "original_link")
        response = self.client.get(link, headers=self.auth[principal])
        require(response.status_code == 200, "download_status")
        require(response.content == self.expected[key][2], "byte_equality")
        require(len(response.content) == row["size_bytes"], "download_size")
        digest = hashlib.sha256(response.content).hexdigest()
        require(digest == row["sha256"], "download_hash")
        name = response.headers["Content-Disposition"].partition("filename*=UTF-8''")[2]
        require(unquote(name) == row["filename"], "download_filename")
        require("no-store" in response.headers.get("Cache-Control", ""), "download_cache")
        self.downloaded[key] = {"sha256": digest, "size_bytes": len(response.content)}
        self.download_count += 1
        self.total_bytes += len(response.content)

    def query(self, case, result):
        expected = case["expect"]
        actor = case["principal"]
        status, body = self.call("find_files", case["request"], actor)
        require(type(status) is int and 100 <= status <= 599, "status_schema")
        result["status"] = status
        require(status == expected["status"], "status")
        if status != 200:
            self.no_leak(body)
            return
        outcome = body["outcome"]
        require(outcome in {"found", "ambiguous", "not_found"}, "outcome_schema")
        result["outcome"] = outcome
        keys = sorted(self.check_record(row) for row in body["results"])
        linked = sorted(self.reverse[r["asset_id"]] for r in body["results"] if r.get("links"))
        result.update(asset_ids=keys, original_link_asset_ids=linked)
        require(outcome == expected["outcome"], "outcome")
        require(keys == sorted(expected["asset_ids"]), "asset_selection")
        require(linked == sorted(expected["original_link_asset_ids"]), "link_selection")
        require(body["total"] == len(keys), "visible_total")
        for row in body["results"]:
            if row.get("links"):
                self.download(row, actor)

    def all_originals(self):
        for asset, receipt, _ in self.expected.values():
            args = {"asset_id": receipt["asset_id"]}
            status, row = self.call("get_original_file", args)
            if asset["availability"] == "available":
                require(status == 200 and self.check_record(row) == asset["asset_id"], "detail")
                self.download(row, "librarian")
            else:
                if status == 200:
                    require(self.check_record(row) == asset["asset_id"], "missing_identity")
                else:
                    require(status == 410, "missing_status")
                path = f"{BASE}/{receipt['asset_id']}/original"
                response = self.client.get(path, headers=self.auth["librarian"])
                require(response.status_code == 410, "missing_download")
        require(len(self.downloaded) == 8, "distinct_available")

    def browse(self):
        for path, key in (("src", "a04"), ("examples", "a05")):
            status, body = self.call("list_files", {"collection": "code:fixture", "path": path})
            require(status == 200 and body["path"] == path, "directory_path")
            require([self.check_record(r) for r in body["results"]] == [key], "directory_identity")
            self.download(body["results"][0], "librarian")
        status, body = self.call("list_files", {"collection": "schematics"})
        require(status == 200 and not body["results"], "directory_root")
        require({d["path"] for d in body["directories"]} == {"DemoBoard", "DemoModule"}, "children")

    def pagination(self):
        args = {"q": "DemoBoard 原理图", "limit": 1}
        status, page = self.call("find_files", args)
        require(status == 200 and page.get("next_cursor"), "first_cursor")
        more = {**args, "cursor": page["next_cursor"]}
        status, second = self.call("find_files", more)
        require(status == 200 and not second.get("next_cursor"), "last_cursor")
        found = set()
        for body in (page, second):
            require(body["total"] == 2 and body["outcome"] == "ambiguous", "pre_page_ambiguity")
            require(len(body["results"]) == 1 and not body["results"][0].get("links"), "page_link")
            found.add(self.check_record(body["results"][0]))
        require(found == {"a01", "a02"}, "page_identity")
        self.denied("find_files", more, "schematic_reader", 409)
        self.denied("find_files", dict(more, selection="list"), "librarian", 409)

    def colloquial(self):
        # No structured hints. Exercise clarification, narrowing and explicit listing.
        for question, outcome, keys in (
            ("找一下 DemoBoard 的源文件", "ambiguous", {"a03", "a04", "a05"}),
            ("DemoBoard 的 PCB 工程", "found", {"a03"}),
            ("列出 DemoBoard 的所有资料", "found", {"a01", "a02", "a03", "a04", "a05", "a09", "a10"}),
            ("DemoBoard-Lite 原理图", "not_found", set()),
        ):
            status, body = self.call("find_files", {"q": question})
            require(status == 200 and body["outcome"] == outcome, "colloquial_intent")
            require({self.check_record(r) for r in body["results"]} == keys, "colloquial_identity")
            if outcome == "ambiguous":
                require(
                    body.get("clarification") and not any(r.get("links") for r in body["results"]),
                    "clarification",
                )
            elif len(keys) == 1:
                self.download(body["results"][0], "librarian")

    def boundaries(self):
        args = {"asset_id": self.expected["a04"][1]["asset_id"]}
        for actor, status in (("schematic_reader", 404), ("text_reader", 403)):
            self.denied("list_files", {"collection": "code:fixture"}, actor, 403)
            self.denied("get_original_file", args, actor, status)
            path = f"{BASE}/{args['asset_id']}/original"
            response = self.client.get(path, headers=self.auth[actor])
            require(response.status_code == status, "denied_original")
            self.no_leak(response.json())

    def revoke(self):
        created = self.client.post(
            "/api/v1/admin/keys",
            headers=self.auth["admin"],
            json={"name": "temporary", "scopes": ["files.read"], "files_collections": ["schematics"]},
        )
        require(created.status_code == 201, "issue_key")
        key = created.json()
        self.auth["temporary"] = {"Authorization": "Bearer " + key["token"]}
        args = {"q": "DemoBoard 原理图", "selection": "list", "limit": 1}
        status, body = self.call("find_files", args, "temporary")
        require(status == 200 and body.get("next_cursor"), "authorized_cursor")
        row = body["results"][0]
        self.download(row, "temporary")
        revoked = self.client.post(f"/api/v1/admin/keys/{key['id']}/revoke", headers=self.auth["admin"])
        require(revoked.status_code == 200, "revoke_key")
        self.denied("find_files", dict(args, cursor=body["next_cursor"]), "temporary", 401)
        response = self.client.get(row["links"]["original"], headers=self.auth["temporary"])
        require(response.status_code == 401, "revoked_link")

    def report(self, fixture):
        cases, probes = [], []

        def measure(target, name, check, *args):
            result = {"id": name, "passed": False}
            try:
                if args:
                    check(*args, result)
                else:
                    check()
                result["passed"] = True
            except Difference as error:
                result["difference"] = str(error)
            except (LookupError, TypeError, ValueError, httpx.HTTPError) as error:
                result["difference"] = type(error).__name__
            target.append(result)

        started = time.perf_counter()
        for case in fixture["cases"]:
            measure(cases, case["id"], self.query, case)
        for check in (
            self.all_originals,
            self.browse,
            self.pagination,
            self.colloquial,
            self.boundaries,
            self.revoke,
        ):
            measure(probes, check.__name__, check)
        return {
            "passed": all(r["passed"] for r in cases + probes),
            "cases_passed": sum(r["passed"] for r in cases),
            "cases": cases,
            "probes": probes,
            "downloads": self.download_count,
            "download_bytes": self.total_bytes,
            "originals": self.downloaded,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }


def run(*, live=False, http_only=False):
    raw = FIXTURE.read_bytes()
    fixture = json.loads(raw)
    protocols = ["http"] if http_only else ["http", "mcp"]
    with tempfile.TemporaryDirectory(prefix="kb-file-replay-") as scratch:
        store = Store(Path(scratch) / "isolated")
        credentials, expected = seed(store, fixture)
        with service(store, live) as client:
            results = {p: Replay(client, p, credentials, expected).report(fixture) for p in protocols}
    return {
        "synthetic": True,
        "transport": "loopback" if live else "asgi",
        "fixture_sha256": hashlib.sha256(raw).hexdigest(),
        "passed": all(result["passed"] for result in results.values()),
        "protocols": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="run a temporary loopback server")
    parser.add_argument("--http-only", action="store_true", help="skip MCP checks")
    args = parser.parse_args()
    report = run(live=args.live, http_only=args.http_only)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
