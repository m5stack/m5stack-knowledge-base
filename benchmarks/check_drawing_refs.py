"""Check pinned schematic leads against Git in an isolated library or a deployed reader.

    python -m benchmarks.check_drawing_refs PLAN --docs DOCS --loopback
    python -m benchmarks.check_drawing_refs PLAN --docs DOCS --live [--rpm 1200]

Default: temporary in-process service. --loopback: temporary local TCP service.
--live: read-only BASE_URL, KB_TOKEN_FILE and optional KB_CA_FILE. Use a reader
with files.read on schematics and text.read on products-docs. No linked PDF is
fetched. A lead must have no download link and its original endpoint must deny it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb import worker
from kb.access import Policy, bootstrap, issue
from kb.client.fetch_original import ID, Failure, checked, citation_source, client, metadata
from kb.db import Store, canonical, digest, transaction
from kb.importer import import_plan, read_git
from ops import prepare_drawing_refs as refs
from ops import product_sync

from .replay_files import Difference, service

# Canonical JSON digest of the reviewed reference-only plan. Formatting is immaterial.
PLAN = "dd72ae1654528ef95e9090de628eee2b552141e5ea3c93f6cc76f51dcc52bae9"
API = "/api/v1"
ERRORS = (Failure, httpx.HTTPError, LookupError, TypeError, ValueError, AttributeError)
SETUP_ERRORS = ERRORS + (Difference, HTTPException, OSError, sqlite3.Error, subprocess.SubprocessError)


@dataclass(frozen=True)
class Case:
    entry: dict
    sha: str
    text: str
    offset: int
    length: int


def require(condition):
    if not condition:
        raise ValueError("Unexpected reference evidence")


def evidence(entry, raw):
    meta = entry["metadata"]
    name, number = meta["product"], meta["evidence_line"]
    require(entry["reference_only"] is True and meta["kind"] == "schematic_pdf")
    sha = hashlib.sha256(raw).hexdigest()
    require(meta["evidence_sha256"] == sha)
    filename = Path(entry["path"]).name
    require(entry["path"] == meta["sku"] + "/" + filename and filename.endswith(".pdf"))
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    require(lines[0] == "# " + name and 3 <= number <= len(lines))
    require(
        re.fullmatch(
            r'<span class="product-sku">SKU: ?' + re.escape(meta["sku"]) + r"</span>", lines[2]
        )
    )
    require(lines[number - 3] == "## 原理图" and not lines[number - 2])
    line = lines[number - 1]
    require(
        re.fullmatch(
            r"- \["
            + re.escape(name)
            + r" *原理图 *PDF\]\(https://m5stack-doc\.oss-cn-shenzhen\.aliyuncs\.com/"
            + r"[0-9]+/"
            + re.escape(filename)
            + r"\)",
            line,
        )
    )
    offset = sum(len(s) + 1 for s in lines[: number - 1])
    return Case(
        entry,
        sha,
        line + ("\n" if number < len(lines) else ""),
        offset,
        len(text),
    )


def preflight(plan, docs):
    """Verify only paths in the reviewed public catalog before opening any reader connection."""
    data = json.loads(plan.read_text(encoding="utf-8"))
    require(digest(canonical(data)) == PLAN)
    (source,) = data["sources"]
    require(source["source_rev"] == refs.DOCS and source["connector"] == "references")
    raw = read_git(docs, refs.DOCS, refs.CATALOG, refs.LIMIT)
    public = {
        "static" + row["link"] + ".md": row
        for row in json.loads(raw)["Products"]
        if row["public"] is True
    }
    require(len(public) == 661 and len(source["entries"]) == 110)

    def load(entry):
        meta = entry["metadata"]
        path = meta["evidence_path"]
        page = public[path]
        require(
            (page["name"], page["sku"], page["series"])
            == (meta["product"], meta["sku"], meta["series"])
        )
        return evidence(entry, read_git(docs, refs.DOCS, path, refs.LIMIT))

    with ThreadPoolExecutor(max_workers=6) as pool:
        cases = list(pool.map(load, source["entries"]))
    require(len({c.sha for c in cases}) == len(cases))
    return data, cases


def matches(row, case):
    meta = case.entry["metadata"]
    return (
        row["collection"] == "schematics"
        and row["source_rev"] == refs.DOCS
        and row["source"] == refs.SOURCE
        and row["filename"] == Path(case.entry["path"]).name
        and row.get("path", case.entry["path"]) == case.entry["path"]
        and all(
            row.get(k) == meta.get(k)
            for k in (
                "product",
                "subject",
                "sku",
                "series",
                "role",
                "kind",
                "version",
                "hardware_version",
            )
        )
        and ID.fullmatch(row["asset_id"])
        and ID.fullmatch(row["doc_id"])
        and row["revision"] == row["current_revision"] >= 1
    )


def reference(row):
    return (
        row["availability"] == "reference_only"
        and "evidence_sha256" not in row
        and row["sha256"] is None
        and row["size_bytes"] is None
        and row["parse_status"] == "skipped"
        and "links" not in row
    )


def cited(row, case):
    meta = case.entry["metadata"]
    cite = row["source_citation"]
    pin = citation_source(cite)
    return (
        row["evidence_collection"] == cite["collection"] == "products-docs"
        and row.get("evidence_path", meta["evidence_path"]) == meta["evidence_path"]
        and pin["line_start"] == row["evidence_line"] == meta["evidence_line"]
        and pin["sha256"] == case.sha
        and cite["source_rev"] == refs.DOCS
        and bool(cite["parser_version"])
    )


def line_ok(data, case, cite):
    actual = data["citation"]
    return (
        data["text"] == case.text
        and data["offset"] == case.offset
        and data["total"] == case.length
        and all(
            actual[k] == cite[k]
            for k in (
                "collection",
                "doc_id",
                "asset_id",
                "revision",
                "line_start",
                "line_end",
                "source_rev",
                "sha256",
                "parser_version",
            )
        )
    )


def one(result):
    require(result["outcome"] == "found" and result["total"] == 1 and not result["next_cursor"])
    (row,) = result["results"]
    return row


def absent(result):
    return (
        result["outcome"] == "not_found"
        and result["results"] == []
        and result["total"] == 0
        and not result["next_cursor"]
    )


def queries(case):
    meta = case.entry["metadata"]
    base = {"filename": Path(case.entry["path"]).name}

    def filtered(**kwargs):
        return {"collections": ["schematics"], "filters": {**base, **kwargs}}

    yield "filename", filtered()
    if "version" in meta:
        yield "filename_version", filtered(version=meta["version"])
    yield "sku", {"q": f"找一下 {meta['sku']} 的原理图"}
    yield "product", {"q": f"{meta['product']} 原理图"}
    yield "wrong_version", filtered(version="v999.999")
    yield "wrong_hardware", filtered(hardware_version=meta.get("version", "v1.0"))


def call(http, mcp, tool, args):
    if not mcp and tool == "read":
        path = f"{API}/docs/{args['doc_id']}/revisions/{args['revision']}/text"
        query = {k: v for k, v in args.items() if k not in ("doc_id", "revision")}
        return checked(http.get(path, params=query)).json()
    return metadata(http, mcp, tool, args)


def denied(http, identifier):
    # Both protocols ultimately use this one protected HTTP byte stream. Do not follow any link.
    with http.stream("GET", f"{API}/files/{identifier}/original") as response:
        if response.status_code == 429:
            raise Limited
        return (
            response.status_code == 410
            and response.headers.get("content-type", "").startswith("application/json")
            and "content-disposition" not in response.headers
            and "x-content-sha256" not in response.headers
        )


class Limited(Exception):
    pass


def valid(check, data):
    try:
        return data is not None and bool(check(data))
    except ERRORS:
        return False


class Run:
    def __init__(self, http, rpm):
        self.http = http
        self.spacing = 60 / rpm if rpm else 0
        self.last = 0
        self.requests = 0
        self.checks = {}
        self.failed = {}

    def request(self, fn, *args):
        delay = self.last + self.spacing - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()
        self.requests += 1
        try:
            return fn(self.http, *args)
        except Failure as error:
            if error.report.get("status") == 429:
                raise Limited from None
            if error.report.get("status") == 401:
                # Do not retry an expired or withdrawn credential for the remaining catalog.
                raise
        except ERRORS:
            pass
        return None

    def pair(self, tool, args):
        if args is None:
            return [None, None]
        return [self.request(call, protocol, tool, args) for protocol in (False, True)]

    def score(self, name, pair, check):
        counts = self.checks.setdefault(name, Counter())
        counts["total"] += 1
        verdicts = {"http": valid(check, pair[0])}
        if len(pair) == 2:
            verdicts.update(mcp=valid(check, pair[1]), same=pair[0] is not None and pair[0] == pair[1])
        counts.update(verdicts)
        if not all(verdicts.values()):
            self.failed.setdefault(self.number, []).append(name)

    def assess(self, case):
        found = [[], []]
        for name, query in queries(case):
            pair = self.pair("find_files", query)
            if name.startswith("wrong_"):
                self.score(name, pair, absent)
                continue
            self.score(name, pair, lambda obj: matches(one(obj), case))
            for group, result in zip(found, pair):
                group.append(one(result) if valid(one, result) else None)

        # Only a correctly bound lead can be used for the shared GET or to locate the page.
        def bound(row):
            return matches(row, case) and reference(row)

        target = next((r for group in found for r in group if valid(bound, r)), None)
        args = {"asset_id": target["asset_id"]} if target else None
        detail = self.pair("get_original_file", args)
        self.score(
            "detail", detail, lambda row: matches(row, case) and row["asset_id"] == target["asset_id"]
        )
        for group, row in zip(found, detail):
            group.append(row)
        self.score(
            "same_asset", found, lambda rows: all(row == target and row is not None for row in rows)
        )
        self.score("reference_only", found, lambda rows: all(reference(row) for row in rows))
        self.score("source_citation", found, lambda rows: all(cited(row, case) for row in rows))
        cite = target["source_citation"] if valid(lambda r: cited(r, case), target) else None
        args = None
        if cite:
            args = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
            args.update(line=cite["line_start"], limit=len(case.text))
        self.score("source_line", self.pair("read", args), lambda data: line_ok(data, case, cite))
        # Do not probe a mismatched document or an endpoint claiming to contain a real PDF.
        safe = target and all(valid(bound, r) and r["asset_id"] == target["asset_id"] for r in detail)
        ok = self.request(denied, target["asset_id"]) if safe else False
        self.score("download_410", [ok], bool)


def evaluate(http, cases, *, rpm=0):
    run = Run(http, rpm)
    for run.number, case in enumerate(cases, 1):
        run.assess(case)
    return {
        "status": "FAIL" if run.failed or not cases else "PASS",
        "records": len(cases),
        "passed": len(cases) - len(run.failed),
        "requests": run.requests,
        "checks": run.checks,
        "failed_rows": run.failed,
    }


def isolated(docs, plan, cases, *, loopback=False, rpm=0, check_cases=evaluate, with_search=False):
    """Replay a preflighted reference plan in a fresh public product library."""
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        store = Store(folder / "state")
        bootstrap(store)
        bundle = folder / "bundle"
        require(product_sync.prepare(bundle, docs, refs.DOCS)["selected"] == 661)
        preview = product_sync.refresh(store, bundle)
        require(not preview["blocked"])
        require(
            product_sync.refresh(store, bundle, expected=preview["preview_sha256"])["published"] == 661
        )
        # Use the exact reviewed plan, independent of later changes to the input file.
        pinned = folder / "plan.json"
        pinned.write_text(canonical(plan), encoding="utf-8")
        imported = list(import_plan(store, pinned))
        require(sum(row["references"] for row in imported) == len(cases))
        require(all(row["changed"] == row["references"] for row in imported))
        require(worker.run(store, once=True) == {"ready": 661})
        policy = Policy(
            name="reference verification",
            scopes=["files.read", "text.read"] + (["search"] if with_search else []),
            search_collections=["products-docs"] if with_search else [],
            files_collections=["products-docs", *sorted({r["collection"] for r in imported})],
            text_collections=["products-docs"],
        )
        with store.connect() as db, transaction(db):
            token = issue(db, policy, actor="local")["token"]
        with service(store, loopback) as http:
            http.headers["Authorization"] = "Bearer " + token
            return check_cases(http, cases, rpm=rpm)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument(
        "--docs", type=Path, required=True, help="Local Git clone with pinned public pages"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--loopback", action="store_true", help="Run the isolated service over TCP")
    mode.add_argument(
        "--live", action="store_true", help="Use the configured reader, without importing"
    )
    parser.add_argument("--rpm", type=int, help="Request ceiling for one identity (default live 1200)")
    args = parser.parse_args(argv)
    try:
        require(args.rpm is None or 1 <= args.rpm <= 6000)
        plan, cases = preflight(args.plan, args.docs)
        if args.live:
            with client() as http:
                report = evaluate(http, cases, rpm=args.rpm or 1200)
        else:
            report = isolated(args.docs, plan, cases, loopback=args.loopback, rpm=args.rpm or 0)
    except Limited:
        report = {"status": "ERROR", "error": "rate_limit"}
    except SETUP_ERRORS:
        # Git, client and parser errors can carry paths or transport information.
        report = {"status": "ERROR", "error": "input_or_service"}
    print(json.dumps(report, sort_keys=True))
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
