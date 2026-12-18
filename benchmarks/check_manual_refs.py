"""Replay the 11 initial, 21 single-product and 14 shared component manual leads.

    python -m benchmarks.check_manual_refs SINGLE/plan.json SHARED/plan.json --docs DOCS
    python -m benchmarks.check_manual_refs SINGLE/plan.json SHARED/plan.json --docs DOCS --live

The default is a fresh temporary library. --loopback exercises TCP as well.
--live requires the configured reader. The plans are checked before connecting.
No PDF link is followed and no network request is made to a document host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from kb.client.fetch_original import ID, citation_source, client
from kb.db import canonical, digest
from kb.importer import read_git
from ops.expand_manual_references import CATALOG, CATALOG_SHA, PILOT_SHA
from ops.prepare_pilot import DOCS, LIMIT, PAGE

from .check_drawing_refs import (
    SETUP_ERRORS,
    Case,
    Limited,
    Run,
    absent,
    denied,
    isolated,
    line_ok,
    one,
    reference,
    require,
    valid,
)

SINGLE = "73c499bad8b224520fe2486dc072b2bbcfb4c57ce29f369732dff84270700951"
SHARED = "8041e0bf40a12eb58dc06e0a99dc73f28adab22f3ae799ee25c57b58ac332aae"
LINK = re.compile(r"- \[([^]]+)\]\((https://[^)]+)\)")
# Board, component, natural-language role, fact key and specification line.
ROLES = {
    ("K128", "AXP2101"): ("管供电的芯片", "pmic", 75),
    ("K128", "BMI270"): ("IMU", "imu", 77),
    ("K128", "BM8563"): ("RTC", "rtc", 79),
    ("U235", "LSM6DS3TR-C"): ("IMU", "imu", 59),
    ("A014-C-V13", "LMD4020T261-OAC23"): ("麦克风", "microphone", 53),
    ("U082", "OV3660"): ("图像传感器", "camera", 42),
    ("U082-F", "OV3660"): ("图像传感器", "camera", 50),
    ("U082-X", "OV3660"): ("图像传感器", "camera", 49),
}


@dataclass(frozen=True)
class Manual:
    source: str
    entry: dict
    pages: tuple[Case, ...]


def reviewed(path, expected):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(digest(canonical(data)) == expected)
    (group,) = data["sources"]
    require(group["source_rev"] == DOCS and group["connector"] == "references")
    require(group["collection"] == "datasheets" and "root" not in group)
    return group


def pilot(raw):
    require(hashlib.sha256(raw).hexdigest() == PILOT_SHA)
    lines = raw.decode("utf-8-sig").splitlines()
    entries = []
    for n in range(312, 323):
        label, url = LINK.fullmatch(lines[n - 1]).groups()
        entries.append(
            {
                "path": "K128/" + Path(unquote(urlsplit(url).path)).name,
                "reference_only": True,
                "metadata": {
                    "product": "CoreS3",
                    "sku": "K128",
                    "subject": label,
                    "kind": "datasheet",
                    "role": "component",
                    "evidence_path": PAGE,
                    "evidence_line": n,
                },
            }
        )
    return {
        "source": "CoreS3 component references",
        "source_rev": DOCS,
        "connector": "references",
        "collection": "datasheets",
        "entries": entries,
    }


def evidence(binding, entry, raw):
    sha = hashlib.sha256(raw).hexdigest()
    require(binding.get("evidence_sha256", PILOT_SHA) == sha)
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    n = binding["evidence_line"]
    require(type(n) is int and 1 <= n <= len(lines))
    label, url = LINK.fullmatch(lines[n - 1]).groups()
    require(Path(unquote(urlsplit(url).path)).name == Path(entry["path"]).name)
    require(
        re.fullmatch(
            re.escape(entry["metadata"]["subject"]) + r"(?:[ \t-]+(?:datasheet|数据手册))?",
            label,
            re.ASCII | re.IGNORECASE,
        )
    )
    require(next(s for s in reversed(lines[: n - 1]) if s.startswith("#")) == "## 数据手册")
    offset = sum(len(line) + 1 for line in lines[: n - 1])
    return Case(binding, sha, lines[n - 1] + ("\n" if n < len(lines) else ""), offset, len(text)), url


def preflight(single, shared, docs):
    first, second = reviewed(single, SINGLE), reviewed(shared, SHARED)
    raw = read_git(docs, DOCS, CATALOG, LIMIT)
    require(hashlib.sha256(raw).hexdigest() == CATALOG_SHA)
    public = {
        "static" + row["link"] + ".md": (row["name"], row["sku"])
        for row in json.loads(raw)["Products"]
        if row["public"] is True
    }
    require(len(public) == 661)
    groups = [pilot(read_git(docs, DOCS, PAGE, LIMIT)), first, second]

    def inspect(pair):
        source, entry = pair
        require(entry["reference_only"] is True and "sha256" not in entry)
        meta = entry["metadata"]
        pages, links = [], set()
        for binding in meta.get("product_sources", [meta]):
            path = binding["evidence_path"]
            require(public[path] == (binding["product"], binding["sku"]))
            page, url = evidence(binding, entry, read_git(docs, DOCS, path, LIMIT))
            pages.append(page)
            links.add(url)
        (link,) = links
        return Manual(source, entry, tuple(pages)), link

    items = [(g["source"], entry) for g in groups for entry in g["entries"]]
    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = list(pool.map(inspect, items))
    cases = [row for row, _ in rows]
    require(len({url for _, url in rows}) == len(cases) == 46)
    require(sum(len(m.pages) for m in cases) == 83)
    require(sum(len(m.pages) > 1 for m in cases) == 14)
    require(
        ROLES.keys()
        <= {(p.entry["sku"], m.entry["metadata"]["subject"]) for m in cases for p in m.pages}
    )
    return {"sources": groups}, cases


def cited(cite, page):
    pin = citation_source(cite)
    return (
        pin["sha256"] == page.sha
        and pin["line_start"] == page.entry["evidence_line"]
        and cite["collection"] == "products-docs"
        and cite["source_rev"] == DOCS
        and bool(cite["parser_version"])
    )


def matches(row, case, *, page=None, asset=None):
    meta = case.entry["metadata"]
    if not (
        reference(row)
        and row["source"] == case.source
        and row["source_rev"] == DOCS
        and row["collection"] == "datasheets"
        and row["role"] == "component"
        and row["kind"] == "datasheet"
        and row["filename"] == Path(case.entry["path"]).name
        and row.get("path", case.entry["path"]) == case.entry["path"]
        and ID.fullmatch(row["asset_id"])
        and ID.fullmatch(row["doc_id"])
        and (asset is None or row["asset_id"] == asset)
        and row["revision"] == row["current_revision"] >= 1
        and not {"hardware_version", "version", "product_sources"}.intersection(row)
        and all(row.get(k) == meta.get(k) for k in ("subject", "product", "sku"))
        and row.get("related_products", []) == meta.get("related_products", [])
    ):
        return False
    if len(case.pages) == 1:
        return (
            "source_citations" not in row
            and row["evidence_collection"] == "products-docs"
            and row.get("evidence_path", meta["evidence_path"]) == meta["evidence_path"]
            and row["evidence_line"] == meta["evidence_line"]
            and cited(row["source_citation"], case.pages[0])
        )
    if any(k.startswith("evidence_") for k in row):
        return False
    expected = (page,) if page else case.pages
    actual = row["source_citations"]
    return (
        len(actual) == len(expected)
        and len({s["citation"]["asset_id"] for s in actual}) == len(expected)
        and all(
            set(source) == {"product", "sku", "citation"}
            and all(source[k] == p.entry[k] for k in ("product", "sku"))
            and cited(source["citation"], p)
            for source, p in zip(actual, expected, strict=True)
        )
        and (row["source_citation"] == actual[0]["citation"] if page else "source_citation" not in row)
    )


def hop_ok(result, page, part, role):
    _, key, line = role
    (fact,) = result["evidence"]
    origin = fact["citation"]
    link = one(result)["source_citation"]
    return (
        result["trace"]
        == [
            {"step": "catalog", "outcome": "not_found"},
            {"step": "facts", "outcome": "found"},
            {"step": "component", "outcome": "found"},
        ]
        and fact["type"] == "fact"
        and fact["key"] == key
        and fact["product"] == page.entry["product"]
        and re.search(
            r"(?<![a-z0-9_-])" + re.escape(part) + r"(?![a-z0-9_-])",
            fact["value"],
            re.IGNORECASE | re.ASCII,
        )
        and origin["line_start"] == origin["line_end"] == line
        and all(
            origin[k] == link[k]
            for k in ("collection", "source_rev", "doc_id", "asset_id", "revision", "sha256")
        )
    )


class Manuals(Run):
    def assess(self, case):
        part = case.entry["metadata"]["subject"]
        filename = Path(case.entry["path"]).name

        def filtered(**values):
            return {"collections": ["datasheets"], "filters": {"subject": part, **values}}

        neutral = self.pair("find_files", filtered())
        self.score("part", neutral, lambda res: matches(one(res), case))
        first = next((one(res) for res in neutral if valid(lambda r: matches(one(r), case), res)), None)
        aid = first["asset_id"] if first else None
        for name, args in [("filename", {"q": filename}), ("part_question", {"q": part + " 数据手册"})]:
            pair = self.pair("find_files", args)
            self.score(name, pair, lambda res: one(res) == first)
        for key in ("hardware_version", "version"):
            self.score("wrong_" + key, self.pair("find_files", filtered(**{key: "v999.999"})), absent)
        detail = self.pair("get_original_file", {"asset_id": aid} if aid else None)
        self.score("detail", detail, lambda row: row == first and matches(row, case))
        safe = first and all(row == first for row in detail)
        self.score("download_410", [self.request(denied, aid) if safe else False], bool)
        for i, page in enumerate(case.pages):
            model, sku = page.entry["product"], page.entry["sku"]
            other = (
                case.pages[(i + 1) % len(case.pages)].entry["sku"]
                if len(case.pages) > 1
                else "KB-NO-OTHER-SKU"
            )
            self.score(
                "mixed_identity", self.pair("find_files", filtered(product=model, sku=other)), absent
            )

            def right(result, page=page):
                return aid and matches(one(result), case, page=page, asset=aid)

            for field, name in [("product", model), ("sku", sku)]:
                for kind, params in [
                    ("filter", filtered(**{field: name})),
                    ("question", {"q": f"找 {name} 的 {part} 数据手册"}),
                ]:
                    self.score(field + "_" + kind, self.pair("find_files", params), right)
                if role := ROLES.get((sku, part)):
                    pair = self.pair("find_files", {"q": f"找 {name} 的{role[0]}手册"})
                    self.score(
                        field + "_hop",
                        pair,
                        lambda r, page=page, role=role: right(r) and hop_ok(r, page, part, role),
                    )
            if first:
                cite = (
                    first["source_citations"][i]["citation"]
                    if len(case.pages) > 1
                    else first["source_citation"]
                )
                args = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
                args.update(line=cite["line_start"], limit=len(page.text))
            else:
                args = cite = None
            self.score(
                "source_line",
                self.pair("read", args),
                lambda data, page=page, cite=cite: line_ok(data, page, cite),
            )


def evaluate(http, cases, *, rpm=0):
    run = Manuals(http, rpm)
    for run.number, case in enumerate(cases, 1):
        run.assess(case)
    return {
        "status": "FAIL" if run.failed or not cases else "PASS",
        "records": len(cases),
        "shared": sum(len(c.pages) > 1 for c in cases),
        "bindings": sum(len(c.pages) for c in cases),
        "products": len({p.entry["product"] for c in cases for p in c.pages}),
        "passed": len(cases) - len(run.failed),
        "requests": run.requests,
        "checks": run.checks,
        "failed_rows": run.failed,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("single", type=Path)
    parser.add_argument("shared", type=Path)
    parser.add_argument("--docs", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--loopback", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--rpm", type=int, help="Limit requests per minute (default live 1200)")
    args = parser.parse_args(argv)
    try:
        require(args.rpm is None or 1 <= args.rpm <= 6000)
        plan, cases = preflight(args.single, args.shared, args.docs)
        if args.live:
            with client() as http:
                report = evaluate(http, cases, rpm=args.rpm or 1200)
        else:
            report = isolated(
                args.docs,
                plan,
                cases,
                loopback=args.loopback,
                rpm=args.rpm or 0,
                check_cases=evaluate,
                with_search=True,
            )
    except Limited:
        report = {"status": "ERROR", "error": "rate_limit"}
    except SETUP_ERRORS + (StopIteration,):
        report = {"status": "ERROR", "error": "input_or_service"}
    print(json.dumps(report, sort_keys=True))
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
