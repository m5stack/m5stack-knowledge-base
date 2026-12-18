"""Verify 92 board-specific STL files, the referring Markdown and the separate license.

    python -m benchmarks.check_structures BATCH/plan.json CORE/plan.json --docs DOCS --hardware HW
    python -m benchmarks.check_structures BATCH/plan.json CORE/plan.json --docs DOCS --hardware HW --live

The default runs against a temporary library of the reviewed inputs. --live
makes read-only requests with the configured reader after checking both pins.
No other file host, worktree content or link in a product page is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from kb import worker
from kb.access import Policy, bootstrap, issue
from kb.client.fetch_original import ID, checked, citation_source, client
from kb.db import Store, transaction
from kb.importer import Source, read_git, read_local, sync
from ops import prepare_structures as refs
from ops.prepare_pilot import DOCS, LIMIT, MECH, MECH_LICENSE, MECH_PATH, MECH_SHA

from .check_drawing_refs import SETUP_ERRORS, Case, Limited, Run, absent, line_ok, one, require, valid
from .replay_files import service

CORE_PLAN = "e6590e73979c3058deb848fef27bffff423f6fae91808f613d4ef83bf24b6a82"
LICENSE_BYTES = 1063


@dataclass(frozen=True)
class Board:
    source: str
    entry: dict
    page: Case
    count: int

    @property
    def size(self):
        return 84 + 50 * self.count


def verify_file(raw, oid, sha):
    # Independent of any value in a derived report. The Git object ID
    # includes the byte count. The approved plan independently pins SHA-256.
    require(len(raw) >= 134 and hashlib.sha256(raw).hexdigest() == sha)
    require(hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == oid)
    count = struct.unpack_from("<I", raw, 80)[0]
    require(count > 0 and 84 + count * 50 == len(raw))
    return count


def page_evidence(entry, raw):
    meta = entry["metadata"]
    require(meta["evidence_collection"] == "products-docs" and meta["evidence_source_rev"] == DOCS)
    sha = hashlib.sha256(raw).hexdigest()
    require(sha == meta["evidence_sha256"])
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    n = meta["evidence_line"]
    require(2 <= n < len(lines))
    viewer = f'  <StlItem src="https://github.com/m5stack/M5_Hardware/blob/master/{entry["path"]}" />'
    require(lines[n - 1] == viewer and lines[n - 2] == "<StlViewer>" and lines[n] == "</StlViewer>")
    offset = sum(len(s) + 1 for s in lines[: n - 1])
    return Case(entry, sha, viewer + "\n", offset, len(text))


def preflight(batch, core, docs, hardware):
    plans = []
    for path, pin in ((batch, refs.PLAN_SHA), (core, CORE_PLAN)):
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == pin)
        (group,) = json.loads(raw)["sources"]
        require(group["collection"] == "design-sources" and group["source_rev"] == MECH)
        plans.append((path.parent, group))
    tree = refs.inventory(hardware)
    raw = read_git(docs, DOCS, refs.CATALOG, LIMIT)
    require(hashlib.sha256(raw).hexdigest() == refs.CATALOG_SHA)
    public = {
        "static" + p["link"] + ".md": (p["name"], p["sku"])
        for p in json.loads(raw)["Products"]
        if p["public"] is True
    }
    require(len(public) == 661)

    def verify(item):
        folder, group, entry = item
        path, meta = entry["path"], entry["metadata"]
        model = meta["product"].replace(" ", "_")
        require(meta["license_ref"] == MECH_LICENSE and meta["role"] == "mechanical")
        require(path == f"Products/{meta['sku']}_{model}/Structures/{model}.stl")
        source = meta["evidence_path"]
        require(public[source] == (meta["product"], meta["sku"]))
        page = page_evidence(entry, read_git(docs, DOCS, source, LIMIT))
        mode, kind, oid = tree[path]
        require((mode, kind) == ("100644", "blob"))
        raw = read_local(folder / group["root"], path, LIMIT)
        count = verify_file(raw, oid, entry["sha256"])
        if path == MECH_PATH:
            require(group["source"] == "M5_Hardware" and entry["sha256"] == MECH_SHA)
        else:
            require(group["source"] == refs.SOURCE and raw == read_git(hardware, MECH, path, LIMIT))
        return Board(group["source"], entry, page, count)

    with ThreadPoolExecutor(max_workers=4) as pool:
        cases = list(pool.map(verify, ((folder, g, e) for folder, g in plans for e in g["entries"])))
    require(len(cases) == len({b.entry["sha256"] for b in cases}) == 92)
    require(sum(b.size for b in cases) == 69315728)
    require(sum(b.count for b in cases) == 1386160)
    return plans, cases


def delivered(http, row):
    # Build a relative address only from an already checked and authorized ID.
    url = "/api/v1/files/" + row["asset_id"] + "/original"
    require(row["links"]["original"] == url and ID.fullmatch(row["asset_id"]))
    with http.stream("GET", url) as res:
        checked(res)
        require(res.status_code == 200 and "no-store" in res.headers["cache-control"])
        require(res.headers["X-Content-SHA256"] == row["sha256"])
        require(int(res.headers["Content-Length"]) == row["size_bytes"])
        hasher = hashlib.sha256()
        count = 0
        for chunk in res.iter_bytes():
            count += len(chunk)
            require(count <= row["size_bytes"])
            hasher.update(chunk)
        return count == row["size_bytes"] and hasher.hexdigest() == row["sha256"]


def license_ok(row):
    return (
        row["collection"] == "licenses"
        and row["role"] == "license"
        and row["source_rev"] == MECH
        and row["sha256"] == MECH_LICENSE["sha256"]
        and row["size_bytes"] == LICENSE_BYTES
        and row["availability"] == "available"
        and row["current_revision"] == row["revision"] >= 1
        and ID.fullmatch(row["asset_id"])
    )


def matches(row, board, license):
    meta = board.entry["metadata"]
    cite = row["source_citation"]
    pin = citation_source(cite)
    return (
        row["collection"] == "design-sources"
        and row["source"] == board.source
        and row["source_rev"] == MECH
        and row["filename"] == Path(board.entry["path"]).name
        and row.get("path", board.entry["path"]) == board.entry["path"]
        and row["availability"] == "available"
        and ID.fullmatch(row["asset_id"])
        and row["revision"] == row["current_revision"] >= 1
        and ID.fullmatch(row["doc_id"])
        and row["size_bytes"] == board.size
        and row["sha256"] == board.entry["sha256"]
        and all(row[k] == meta[k] for k in ("product", "sku", "kind", "role", "subject"))
        and not {
            "hardware_version",
            "version",
            "license_ref",
            "evidence_sha256",
            "evidence_source_rev",
        }.intersection(row)
        and row["links"]["original"] == "/api/v1/files/" + row["asset_id"] + "/original"
        and all(
            row["license_file"][k] == license[k]
            for k in (
                "collection",
                "asset_id",
                "revision",
                "source_rev",
                "size_bytes",
                "sha256",
                "filename",
            )
        )
        and cite["source_rev"] == DOCS
        and cite["collection"] == row["evidence_collection"] == "products-docs"
        and pin["sha256"] == board.page.sha
        and pin["line_start"] == row["evidence_line"] == meta["evidence_line"]
    )


def queries(board):
    meta = board.entry["metadata"]
    name, sku = meta["product"], meta["sku"]
    yield "product", {"q": f"找 {name} 的结构文件"}
    yield "sku", {"q": f"找一下 {sku} 的 STL"}
    yield "filename", {"q": Path(board.entry["path"]).name}
    yield "three_d", {"q": f"找 {sku} 的 3D 模型"}
    yield "path", {"filters": {"path": board.entry["path"]}}
    yield "wrong_hardware", {"filters": {"sku": sku, "ext": "stl", "hardware_version": "v999.999"}}
    yield "wrong_version", {"filters": {"product": name, "ext": "stl", "version": "v999.999"}}
    yield "wrong_format", {"q": f"找 {sku} 的 STEP 结构文件"}
    yield "wrong_pcb", {"q": f"找 {sku} 的 PCB 工程"}
    if sku == "U170":
        for other in ("U170-433", "Unit LoRaE220-433", "Unit LoRaE220 433", "U170 433"):
            yield "wrong_variant", {"q": f"{other} 的结构文件"}


class Structures(Run):
    def license(self):
        found = self.pair(
            "find_files", {"collections": ["licenses"], "filters": {"path": MECH_LICENSE["path"]}}
        )
        self.score("license", found, lambda r: license_ok(one(r)))
        target = next((one(r) for r in found if valid(lambda obj: license_ok(one(obj)), r)), None)
        self.score("license_bytes", [self.request(delivered, target) if target else False], bool)
        return target if self.number not in self.failed else None

    def assess(self, board, notice):
        target = None
        for name, args in queries(board):
            pair = self.pair("find_files", args)
            if name.startswith("wrong_"):
                self.score(name, pair, absent)
                continue
            if target is None:
                target = next(
                    (one(r) for r in pair if valid(lambda obj: matches(one(obj), board, notice), r)),
                    None,
                )
            self.score(name, pair, lambda r, target=target: target is not None and one(r) == target)
        detail = self.pair("get_original_file", {"asset_id": target["asset_id"]} if target else None)
        self.score("detail", detail, lambda r: r == target and matches(r, board, notice))
        safe = target and all(record == target for record in detail)
        self.score("original_bytes", [self.request(delivered, target) if safe else False], bool)
        if safe:
            cite = target["source_citation"]
            args = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
            args.update(line=cite["line_start"], limit=len(board.page.text))
        else:
            args = cite = None
        self.score("source_line", self.pair("read", args), lambda data: line_ok(data, board.page, cite))


def evaluate(http, boards, *, rpm=0):
    run = Structures(http, rpm)
    run.number = 0
    notice = run.license()
    if notice:
        for run.number, board in enumerate(boards, 1):
            run.assess(board, notice)
    verified = [b for i, b in enumerate(boards, 1) if notice and i not in run.failed]
    return {
        "status": "FAIL" if run.failed or not boards else "PASS",
        "records": len(boards),
        "passed": len(verified),
        "requests": run.requests,
        "checks": run.checks,
        "verified_bytes": sum(b.size for b in verified),
        "triangles": sum(b.count for b in verified),
        "failed_rows": run.failed,
    }


def isolated(docs, hardware, plans, boards):
    with tempfile.TemporaryDirectory() as path:
        base = Path(path).resolve()
        store = Store(base / "state")
        bootstrap(store)
        with store.connect() as db, transaction(db):
            db.execute("INSERT INTO collections(id,channel) VALUES('licenses','sync')")
        license_path = base / MECH_LICENSE["path"]
        license_path.parent.mkdir()
        license_path.write_bytes(read_git(hardware, MECH, "LICENSE", LIMIT))
        sync(
            store,
            Source(
                collection="licenses",
                source="M5_Hardware",
                source_rev=MECH,
                root=str(base),
                entries=[{**MECH_LICENSE, "metadata": {"role": "license"}}],
            ),
            base,
        )
        entries = []
        for board in boards:
            meta = board.entry["metadata"]
            entries.append(
                {
                    "path": meta["evidence_path"],
                    "sha256": meta["evidence_sha256"],
                    "metadata": {"product": meta["product"], "sku": meta["sku"], "role": "guide"},
                }
            )
        sync(
            store,
            Source(
                collection="products-docs",
                source="products",
                source_rev=DOCS,
                connector="git",
                root=str(docs.resolve()),
                entries=entries,
            ),
            base,
        )
        for folder, source in plans:
            result = sync(store, Source.model_validate(source), folder)
            require(result["changed"] == len(source["entries"]))
        require(worker.run(store, once=True) == {"ready": len(boards) + 1})
        policy = Policy(
            name="structure verification",
            scopes=["files.read", "text.read"],
            files_collections=["products-docs", "design-sources", "licenses"],
            text_collections=["products-docs"],
        )
        with store.connect() as db, transaction(db):
            token = issue(db, policy, actor="local")["token"]
        with service(store, True) as http:
            http.headers["Authorization"] = "Bearer " + token
            return evaluate(http, boards)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("core", type=Path)
    parser.add_argument("--docs", type=Path, required=True)
    parser.add_argument("--hardware", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--rpm", type=int, help="Request ceiling for one live identity (default 1200)")
    args = parser.parse_args(argv)
    try:
        require(args.rpm is None or (args.live and 1 <= args.rpm <= 6000))
        plans, boards = preflight(args.batch, args.core, args.docs, args.hardware)
        if args.live:
            with client() as http:
                report = evaluate(http, boards, rpm=args.rpm or 1200)
        else:
            report = isolated(args.docs, args.hardware, plans, boards)
    except Limited:
        report = {"status": "ERROR", "error": "rate_limit"}
    except SETUP_ERRORS + (struct.error,):
        report = {"status": "ERROR", "error": "input_or_service"}
    print(json.dumps(report, sort_keys=True))
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
