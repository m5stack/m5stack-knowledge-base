"""Replay the frozen non-Core holdout on a private loopback server.

Run from the project root with an authorized local product Git checkout:
    uv run python -m benchmarks.check_held_out ../nuxt-m5-docs > held-out-report.json

This checks the original documents against the gold labels first, imports all
661 public product pages into a new temporary store, then issues the same raw
questions to REST and MCP. No deployment, device or model is needed. Exit 1
denotes retrieval misses. Exit 2 denotes setup or source verification failure.

To query an existing HTTPS deployment instead, set BASE_URL, KB_TOKEN_FILE
and optionally KB_CA_FILE. Use a search grant scoped to products-docs for a
comparable run. The client sends only question strings and the result limit.
    uv run python -m benchmarks.check_held_out --live > held-out-live.json

A fact requires the exact product, SKU, immutable source, table coordinates,
complete cell and summary, plus an explicit unit where the fixture specifies
one. Passages are reported separately. A negative requires an indexed product
and explicit insufficient evidence without results. Top-five recovery does
not turn an incorrect first result into a pass.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import httpx

from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from kb.importer import Source, sync
from kb.worker import run as work

if __package__:
    from .check_facts import run as run_service
    from .replay_files import service
else:
    from check_facts import run as run_service
    from replay_files import service

FIXTURE = Path(__file__).with_name("held-out-products.json")
LOCK = "da66673402a0eaa4286c379df190c9b2288cd882a1575426ff57bed900215ead"
DOCS = Path(__file__).resolve().parents[2] / "nuxt-m5-docs"


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("Frozen fixture or source check failed")


def load(path=FIXTURE):
    raw = path.read_bytes()
    require(sha(raw) == LOCK)
    return json.loads(raw)


def verify_source(data, product, raw):
    """Verify the gold independently, without the service's parser or output."""
    name = product["name"]
    s = data["sources"][name]
    require(s["sha256"] == sha(raw) and product["public"] is True)
    require(s["sku"] == product["sku"] and s["series"] == product["series"])
    require(s["path"] == "static" + product["link"] + ".md")
    text = raw.decode("utf-8-sig")
    lines = text.splitlines()
    require(lines[0] == "# " + s["title"])
    require(lines[s["section_line"] - 1] == "## " + s["section"])
    table = lines[s["header_line"] - 1 : s["table_end"]]
    require(sha("\n".join(table)) == s["raw_table_sha256"])
    for c in data["cases"]:
        if c["product"] != name:
            continue
        if c["expect"] == "insufficient_evidence":
            require(sha(lines[c["context_line"] - 1]) == c["context_sha256"])
            require(not re.search(c["absence_pattern"], text, re.IGNORECASE))
            continue
        require(s["header_line"] + 1 < c["line"] <= s["table_end"])
        line = lines[c["line"] - 1]
        require(sha(line) == c["raw_line_sha256"])
        cells = line.split("|")
        cell = cells[c["column"]].strip()
        require(cells[1].strip() == c["attribute"] and sha(cell) == c["raw_cell_sha256"])
        visible = " ".join(re.sub(r"<br\s*/?>", " / ", cell, flags=re.IGNORECASE).split())
        require(sha(visible) == c["visible_cell_sha256"] and c["answer"] in visible)
        require(c["unit"] is None or c["unit"] in visible)


def stage(docs, dest, data):
    """Use immutable Git blobs only. Never read untracked files or fetch missing blobs."""

    def blob(path):
        return subprocess.check_output(
            [
                "git",
                "--no-replace-objects",
                "-C",
                str(docs),
                "cat-file",
                "blob",
                data["source_rev"] + ":" + path,
            ],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )

    catalog = blob(data["catalog"]["path"])
    require(sha(catalog) == data["catalog"]["sha256"])
    seen = set()
    entries = []
    dest.mkdir(mode=0o700)
    for product in json.loads(catalog)["Products"]:
        if product.get("public") is not True:
            continue
        name = product["name"]
        path = "static" + product["link"] + ".md"
        require(path.startswith("static/zh_CN/") and ".." not in Path(path).parts)
        raw = blob(path)
        if name in data["sources"]:
            verify_source(data, product, raw)
            seen.add(name)
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(raw)
        meta = {
            "product": name,
            "sku": product["sku"],
            "series": product["series"],
            "locale": "zh_CN",
            "role": "guide",
        }
        entries.append({"path": path, "sha256": sha(raw), "metadata": meta})
    require(len(entries) == 661 and seen == data["sources"].keys())
    return Source(
        source="Public product guides",
        collection=data["collection"],
        source_rev=data["source_rev"],
        root=".",
        entries=entries,
    )


def classify(data, case, row):
    """Return only static diagnostic labels, never API-supplied private data."""
    expected = data["sources"][case["product"]]
    cite = row.get("citation") or {}
    if row.get("product") != case["product"]:
        return "wrong_product"
    if row.get("sku") != expected["sku"] or cite.get("sku") != expected["sku"]:
        return "wrong_sku"
    if not (
        cite.get("collection") == data["collection"]
        and cite.get("source_rev") == data["source_rev"]
        and cite.get("sha256") == expected["sha256"]
        and cite.get("asset_id")
        and cite.get("doc_id")
        and type(cite.get("revision")) is int
        and cite["revision"] > 0
    ):
        return "wrong_source"
    if case["expect"] == "insufficient_evidence":
        return "unsupported_fact" if row.get("type") == "fact" else "unverified_lead"
    snippet = " ".join(row.get("snippet", "").split())
    if row.get("type") == "passage":
        if (
            cite["line_start"] <= case["line"] <= cite["line_end"]
            and case["attribute"] in snippet
            and case["answer"] in snippet
        ):
            return "passage_only"
        return "unrelated_passage"
    if row.get("type") != "fact" or row.get("attribute") != case["attribute"]:
        return "wrong_attribute"
    if not (
        cite.get("line_start") == case["line"] == cite.get("line_end")
        and cite.get("column") == case["column"]
        and cite.get("header_line") == expected["header_line"]
    ):
        return "wrong_cell"
    value = " ".join(row.get("value", "").split())
    if sha(value) != case["visible_cell_sha256"] or case["answer"] not in value:
        return "wrong_value_or_condition"
    if snippet != case["attribute"] + " | " + value:
        return "wrong_summary"
    if case["unit"] and row.get("unit") != case["unit"]:
        return "wrong_unit" if row.get("unit") else "missing_unit"
    return "fact"


def assess(data, case, response):
    rows = response["results"]
    classes = [classify(data, case, r) for r in rows]
    outcome = response["outcome"]
    if response.get("degraded"):
        status = "degraded"
    elif not rows:
        if case["expect"] == "fact":
            status = "miss"
        elif outcome != "insufficient_evidence" or response["total"] != 0:
            status = "implicit_miss"
        elif (
            response["resolved_filters"].get("product") != case["product"]
            or response["index_status"].get("ready", 0) < 1
        ):
            status = "unbound_abstention"
        else:
            status = "abstention"
    else:
        status = classes[0]
        if status == "fact" and outcome != "found":
            status = "unexpected_outcome"
    report = {"result": status}
    if rows:
        cite = rows[0].get("citation") or {}
        if type(cite.get("line_start")) is int:
            report["first_line"] = cite["line_start"]
        if "fact" in classes:
            report["fact_rank"] = classes.index("fact") + 1
        if "passage_only" in classes:
            report["passage_rank"] = classes.index("passage_only") + 1
        report["exact_cell_and_summary"] = classes[0] in {"fact", "missing_unit", "wrong_unit"}
    return report


def request(client, q, number, protocol):
    args = {"q": q, "limit": 5}
    if protocol == "http":
        return client.post("/api/v1/search", json=args).raise_for_status().json()
    packet = (
        client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": number,
                "method": "tools/call",
                "params": {"name": "search", "arguments": args},
            },
        )
        .raise_for_status()
        .json()
    )
    require(packet["id"] == number and packet["jsonrpc"] == "2.0")
    result = packet["result"]
    require(result["isError"] is False)
    body = result["structuredContent"]
    require(body == json.loads(result["content"][0]["text"]))
    return body


def summarize(cases, protocol):
    outcomes = [r[protocol] for r in cases]
    counts = Counter(r["result"] for r in outcomes)
    return {
        "passed": counts["fact"] + counts["abstention"],
        "top1_facts": counts["fact"],
        "top5_facts": sum("fact_rank" in r for r in outcomes),
        "exact_cell_and_summary": sum(r.get("exact_cell_and_summary", False) for r in outcomes),
        "explicit_abstentions": counts["abstention"],
        "wrong_items": sum(counts[k] for k in ("wrong_product", "wrong_sku", "wrong_source")),
        "outcomes": dict(sorted(counts.items())),
    }


def evaluate(client, data):
    cases = []
    for number, case in enumerate(data["cases"], 1):
        row = {"id": case["id"], "expected": case["expect"]}
        if "line" in case:
            row["expected_line"] = case["line"]
        bodies = []
        for protocol in ("http", "mcp"):
            try:
                result = request(client, case["q"], number, protocol)
                row[protocol] = assess(data, case, result)
                bodies.append(result)
            except httpx.HTTPError:
                row[protocol] = {"result": "transport_error"}
            except (ValueError, LookupError, TypeError, AttributeError):
                row[protocol] = {"result": "invalid_response"}
        row["parity"] = len(bodies) == 2 and bodies[0] == bodies[1]
        cases.append(row)
    return {
        "fixture_sha256": LOCK,
        "source_rev": data["source_rev"],
        "products": len(data["sources"]),
        "series": len({s["series"] for s in data["sources"].values()}),
        "total": len(cases),
        "target_counts": dict(Counter(r["expected"] for r in cases)),
        "passed": sum(r["parity"] and r["http"]["result"] in {"fact", "abstention"} for r in cases),
        "parity": sum(r["parity"] for r in cases),
        "http": summarize(cases, "http"),
        "mcp": summarize(cases, "mcp"),
        "cases": cases,
    }


def replay(docs=DOCS):
    data = load()
    with tempfile.TemporaryDirectory(prefix="held-out-") as tmp:
        root = Path(tmp)
        plan = stage(docs, root / "pages", data)
        store = Store(root / "state")
        bootstrap(store)
        imported = sync(store, plan, root / "pages")
        require(imported["changed"] == 661 and work(store, once=True) == {"ready": 661})
        with store.connect() as db, transaction(db):
            reader = issue(
                db,
                Policy(name="holdout", scopes=["search"], search_collections=[data["collection"]]),
                actor="local",
            )
        with service(store, live=True) as client:
            client.headers["Authorization"] = "Bearer " + reader["token"]
            result = evaluate(client, data)
        return {**result, "corpus_ready": imported["registered"], "transport": "loopback"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docs", type=Path, nargs="?", help="Authorized local nuxt-m5-docs checkout")
    parser.add_argument("--live", action="store_true", help="Use the service configured by BASE_URL")
    args = parser.parse_args(argv)
    if args.live:
        if args.docs is not None:
            parser.error("The local Git checkout applies only to isolated replay")
        return run_service(lambda client, _: evaluate(client, load()))
    try:
        report = replay(args.docs or DOCS)
    except Exception:  # noqa: BLE001
        print(
            json.dumps({"error": "Check the frozen fixture, local Git objects and temporary service"})
        )
        return 2
    print(json.dumps(report, indent=2))
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
