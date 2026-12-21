"""Verify original spec rows when a refresh retained unchanged page revisions.

python -m benchmarks.check_revision_labels OLD NEW --offline
python -m benchmarks.check_revision_labels OLD NEW --lan-readonly --all-readable --sample 32

OLD and NEW are sealed products-v1 folders. A current release, a SKU, and an
individual published page are distinct identities. No server output is used
to choose the expected revision. The historical check_labels benchmark and
its frozen pass/fail criteria are separate and unchanged.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from itertools import zip_longest
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import ID, Failure, client, verify_profile
from kb.db import canonical
from ops.product_sync import LIMIT, Bundle, Page, _bytes

from .check_cells import SNAPSHOT, fingerprint
from .check_identity import COLLECTION, REVISION
from .check_labels import TEMPLATE, fields

CURRENT = "2df258bc9e08b7063ee52190fc33a96e592513c4"
CURRENT_SNAPSHOT = "cf31ee66904027d49f6d428bf8ca0735f3ef639ea7d8108bf50511cae95aea5d"
# Pin the full manifests too, including parents, series and entry ordering.
MANIFESTS = {
    REVISION: "2c1ae50fb67e69af29db94a410711f4012c8cfdac7cd75b48e91db18ef26e995",
    CURRENT: "d88e310dc8d48a9d1d2afcf198037f4b46a8bec8cc205294a1f8107efbd4f9ac",
}


def digest(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Field:
    line: int
    label: str
    value: str
    section: int


@dataclass(frozen=True)
class Guide:
    entry: int
    page: Page
    revision: str
    title: str
    title_line: int
    source: str
    rows: tuple[Field, ...]


def _load(folder, revision):
    raw = (folder / "products.json").read_bytes()
    if digest(raw) != MANIFESTS[revision]:
        raise ValueError("Unexpected manifest")
    bundle = Bundle.model_validate_json(raw)
    snapshot = SNAPSHOT if revision == REVISION else CURRENT_SNAPSHOT
    if (
        bundle.target != revision
        or bundle.parents != ([] if revision == REVISION else [REVISION])
        or len(bundle.pages) != 661
        or len({p.path for p in bundle.pages}) != 661
        or fingerprint(bundle.pages) != snapshot
    ):
        raise ValueError("Wrong product snapshot")
    return bundle.pages


def guide(entry, page, previous, source):
    if page.path != previous.path:
        raise ValueError("Unexpected page order")
    revision = REVISION if page == previous else CURRENT
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    first = next(i for i, text in enumerate(lines, 1) if text.startswith("# "))
    heading = re.sub(r"<!--.*?-->", "", lines[first - 1][2:])
    title = unicodedata.normalize("NFC", " ".join(heading.split()))
    sections = [n for n, s in enumerate(lines, 1) if s.strip() == "## 规格参数"]
    rows = tuple(
        Field(line, label, value, max(n for n in sections if n < line))
        for line, label, value in fields(source)
    )
    if rows and not first < rows[0].line:
        raise ValueError("Unexpected title position")
    return Guide(entry, page, revision, title, first, source, rows)


def corpus(old, new):
    before, after = _load(old, REVISION), _load(new, CURRENT)
    pages = []
    for entry, (a, b) in enumerate(zip(before, after, strict=True), 1):
        original = _bytes(old, a, LIMIT)
        latest = _bytes(new, b, LIMIT)
        data = original if a == b else latest
        pages.append(guide(entry, b, a, data.decode("utf-8-sig")))
    if (
        Counter(p.revision for p in pages) != {REVISION: 614, CURRENT: 47}
        or Counter(p.revision for p in pages for _ in p.rows) != {REVISION: 6754, CURRENT: 715}
        or sum(bool(p.rows) for p in pages) != 660
        or len({f.label for p in pages for f in p.rows}) != 1466
    ):
        raise ValueError("Coverage changed")
    return pages


def sample(pages, n):
    """Alternate refreshed and retained pages, one field per page before revisiting it."""
    if not 1 <= n <= sum(len(p.rows) for p in pages):
        raise ValueError("Invalid sample size")
    groups = [
        [p for p in pages if p.revision == revision and p.rows] for revision in (CURRENT, REVISION)
    ]
    # Interleave both editions with a stable order unrelated to the search engine.
    for group in groups:
        group.sort(key=lambda p: ("/" not in p.page.sku, digest(p.page.path)))
    order = [p for pair in zip_longest(*groups) for p in pair if p]
    selected = Counter()
    for i in range(max(len(p.rows) for p in order)):
        for p in order:
            if i < len(p.rows):
                selected[p.entry] += 1
                n -= 1
                if not n:
                    return [
                        replace(a, rows=a.rows[: selected[a.entry]]) for a in order if selected[a.entry]
                    ]
    raise ValueError("Empty sample")


def manifest(pages):
    """Public source-side evidence only. Never include live replies, URLs or authorization data."""
    for p in pages:
        lines = p.source.split("\n")
        for f in p.rows:
            yield {
                "entry": p.entry,
                "path": p.page.path,
                "sha256": p.page.sha256,
                "source_rev": p.revision,
                "product": p.page.product,
                "sku": p.page.sku,
                "title": p.title,
                "title_line": p.title_line,
                "section_line": f.section,
                "line": f.line,
                "line_sha256": digest(lines[f.line - 1]),
                "label": f.label,
                "value": f.value,
                "question": TEMPLATE.format(product=p.page.product, label=f.label),
            }


def summary(pages):
    return {
        "benchmark": "revision_aware_labels",
        "snapshots": {REVISION: SNAPSHOT, CURRENT: CURRENT_SNAPSHOT},
        "template": TEMPLATE,
        "pages": len(pages),
        "pages_with_fields": sum(bool(p.rows) for p in pages),
        "without_fields": [p.entry for p in pages if not p.rows],
        "pages_by_revision": dict(Counter(p.revision for p in pages)),
        "fields_by_revision": dict(Counter(p.revision for p in pages for _ in p.rows)),
        "total": sum(len(p.rows) for p in pages),
        "distinct_labels": len({f.label for p in pages for f in p.rows}),
        "cases_sha256": digest("".join(canonical(x) + "\n" for x in manifest(pages))),
    }


class Budget:
    """Pace starts across both protocols and all reads. Never catch up after a delay."""

    def __init__(self, count, clock=time.monotonic, pause=time.sleep):
        if not 1 <= count < 60:
            raise ValueError("Use 1 to 59 requests per second")
        self.rate = count
        self.clock = clock
        self.pause = pause
        self.next = None
        self.calls = 0

    def wait(self):
        now = self.clock()
        while self.next is not None and now < self.next:
            self.pause(self.next - now)
            now = self.clock()
        self.next = now + 1 / self.rate
        self.calls += 1


def authorize(http, budget, lan):
    budget.wait()
    profile = http.get("/api/v1/me").raise_for_status().json()
    if lan:
        verify_profile(profile)
    elif profile.get("guest"):
        raise Failure("unexpected_guest")
    for scope, key in (("search", "search_collections"), ("text.read", "text_collections")):
        grant = profile.get(key)
        if (
            not isinstance(profile.get("scopes"), list)
            or scope not in profile["scopes"]
            or not isinstance(grant, list)
            or COLLECTION not in grant
        ):
            raise Failure("missing_product_access")


def pair(http, budget, body):
    budget.wait()
    left = http.post("/api/v1/search", json=body).raise_for_status().json()
    budget.wait()
    request_id = budget.calls
    packet = (
        http.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": request_id,
                "params": {"name": "search", "arguments": body},
            },
        )
        .raise_for_status()
        .json()
    )
    if packet.get("jsonrpc") != "2.0" or packet.get("id") != request_id or "error" in packet:
        raise Failure("invalid_rpc_reply")
    result = packet["result"]
    if result.get("isError") is not False:
        raise Failure("mcp_tool_error")
    right = result["structuredContent"]
    if canonical(right) != canonical(json.loads(result["content"][0]["text"])):
        raise Failure("invalid_mcp_text")
    return left if canonical(left) == canonical(right) else None


def _pin(cite, page):
    if (
        cite.get("collection") == COLLECTION
        and cite.get("source_rev") == page.revision
        and cite.get("sha256") == page.page.sha256
        and cite.get("sku") == page.page.sku
        and ID.fullmatch(cite.get("doc_id", ""))
        and ID.fullmatch(cite.get("asset_id", ""))
        and type(cite.get("revision")) is int
        and cite["revision"] > 0
    ):
        return {k: cite[k] for k in ("asset_id", "doc_id", "revision")}
    return None


def assess(result, p, f):
    if result is None:
        return "protocol_difference", None
    if result.get("degraded"):
        return "degraded", None
    route = result.get("retrieval", {})
    if not (
        route.get("requested") == route.get("route") == "local"
        and route.get("judge") is False
        and route.get("embedding") is False
    ):
        return "wrong_route", None
    outcome = result.get("outcome")
    if outcome in {"conflict", "ambiguous", "not_found", "insufficient_evidence"}:
        return outcome, None
    if outcome != "found" or not result.get("results"):
        return "malformed", None
    row = result["results"][0]
    cite = row["citation"]
    if row.get("product") != p.page.product or row.get("sku") != p.page.sku:
        return "identity", None
    pin = _pin(cite, p)
    if not pin:
        return "wrong_source", None
    if cite.get("line_start") != f.line or cite.get("line_end") != f.line or cite.get("column") != 2:
        return "wrong_position", None
    if (
        row.get("type") != "fact"
        or row.get("origin") != "spec"
        or row.get("attribute") != f.label
        or row.get("value") != f.value
        or row.get("snippet") != f.label + " | " + f.value
    ):
        return "different_cell", None
    expected = {
        "document": p.title,
        "document_line": p.title_line,
        "source": "h1",
        "section": "规格参数",
        "section_line": f.section,
        "field": f.label,
    }
    title = " › ".join(dict.fromkeys((p.title, "规格参数", f.label)))
    if row.get("title") != title or row.get("title_source") != expected:
        return "wrong_title", None
    return "first_cell", pin


def verify_text(http, budget, p, pin):
    """Check the title, source table and all intervening text in one bounded read per page."""
    end = p.rows[-1].line
    prefix = "\n".join(p.source.split("\n")[:end])
    if not 1 <= len(prefix) <= 16000:
        raise ValueError("Unsupported source range")
    result = pair(http, budget, {"read": {**pin, "line": 1, "limit": len(prefix)}})
    if result is None:
        return "read_parity"
    section = result["read"]
    cite = section["citation"]
    if (
        result.get("outcome") != "found"
        or _pin(cite, p) != pin
        or cite.get("line_start") != 1
        or cite.get("line_end") != end
        or section.get("offset") != 0
        or section.get("total") != len(p.source)
        or section.get("text") != prefix
    ):
        return "read_mismatch"
    return "verified"


def evaluate(http, pages, *, rate=48, lan=False, all_readable=False):
    start = time.monotonic()
    budget = Budget(rate)
    authorize(http, budget, lan)
    results, verified, reads = Counter(), Counter(), Counter()
    misses = []
    for p in pages:
        if not p.rows:
            continue
        labels = []
        for f in p.rows:
            body = {"q": TEMPLATE.format(product=p.page.product, label=f.label), "retrieval": "local"}
            if not all_readable:
                body["collections"] = [COLLECTION]
            reason, pin = assess(pair(http, budget, body), p, f)
            labels.append((f.line, reason, pin))
        pins = [pin for _, _, pin in labels if pin]
        if not pins:
            state = "no_verified_cell"
        elif any(pin != pins[0] for pin in pins):
            state = "mixed_revisions"
        else:
            state = verify_text(http, budget, p, pins[0])
        reads[state] += 1
        for line, reason, pin in labels:
            if pin and state != "verified":
                reason = state
            results[reason] += 1
            if reason != "first_cell":
                misses.append({"entry": p.entry, "line": line, "reason": reason})
            else:
                verified[p.revision] += 1
    return {
        **summary(pages),
        "mode": "verified_search_and_read",
        "scope": "all_readable" if all_readable else COLLECTION,
        "retrieval": "local",
        "protocols": ["http", "mcp"],
        "requests_per_second": rate,
        "requests": budget.calls,
        "elapsed_s": round(time.monotonic() - start, 3),
        "counts": dict(results),
        "read_pages": dict(reads),
        "passed_by_revision": dict(verified),
        "passed": results["first_cell"],
        "other": misses,
    }


def write(path, text):
    with open(path, "x", encoding="utf-8", opener=lambda file, flags: os.open(file, flags, 0o600)) as f:
        f.write(text)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument(
        "--offline", action="store_true", help="Verify the source set without any connection"
    )
    parser.add_argument("--sample", type=int, help="Deterministic sample across both source revisions")
    parser.add_argument(
        "--lan-readonly", action="store_true", help="Anonymous HTTPS with verified guest permission"
    )
    parser.add_argument(
        "--all-readable", action="store_true", help="Search without a collection filter"
    )
    parser.add_argument(
        "--requests-per-second", type=int, default=48, choices=range(1, 60), metavar="1-59"
    )
    parser.add_argument(
        "--manifest", type=Path, help="New JSONL source evidence file, one row per question"
    )
    parser.add_argument("--output", type=Path, help="New JSON report file")
    args = parser.parse_args(argv)
    try:
        if any(p and p.exists() for p in (args.output, args.manifest)) or (
            args.output and args.output == args.manifest
        ):
            raise FileExistsError
        pages = corpus(args.old, args.new)
        if args.sample is not None:
            pages = sample(pages, args.sample)
        if args.manifest:
            write(args.manifest, "".join(canonical(r) + "\n" for r in manifest(pages)))
        if args.offline:
            report = {**summary(pages), "mode": "source_only"}
        else:
            with client(lan_readonly=args.lan_readonly) as http:
                report = evaluate(
                    http,
                    pages,
                    rate=args.requests_per_second,
                    lan=args.lan_readonly,
                    all_readable=args.all_readable,
                )
        data = json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            write(args.output, data)
        else:
            sys.stdout.write(data)
        return int(not args.offline and report["passed"] != report["total"])
    except (
        Failure,
        HTTPException,
        OSError,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        StopIteration,
        httpx.HTTPError,
        httpx.InvalidURL,
    ) as exc:
        error = "invalid_inputs_or_response"
        if isinstance(exc, Failure):
            error = exc.report["error"]
        elif isinstance(exc, httpx.HTTPStatusError):
            error = "request_status_" + str(exc.response.status_code)
        elif isinstance(exc, FileExistsError):
            error = "output_exists"
        print(json.dumps({"error": error}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
