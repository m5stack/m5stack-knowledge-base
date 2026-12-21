"""Replay a fixed documentation-center benchmark, emitting only aggregate counts.

Run with PYTHONPATH=. and --snapshot DIR (center.json and pages/). --offline
only checks the local source and fixture. Otherwise BASE_URL and KB_TOKEN_FILE
select the service. --lan-readonly uses the guest HTTPS client instead.
--implicit removes the collection filter, retaining the same expected sources.

Ranks are unmodified search rows, including multiple passages on a page. A hit
requires the exact reviewed language/path, snapshot and digest. A direct hit
contains the entire inclusive evidence span. Each matching row independently
gets one fixed read per protocol, anchored at its own citation, never the gold
line. A read hit requires every character through the last evidence line.
Other-language siblings are counted separately without judging their content.

Search agreement covers outcome, total, ordered citations and supplied snippets.
Read agreement covers the pinned source, text, cursor and line coordinates.
Failures stay in the denominator. Exit 1 indicates a protocol/transport failure,
2 indicates setup or source validation failure. Retrieval quality is reported
as counts without imposing a passing threshold.
"""

from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import httpx

from kb.client.fetch_original import (
    ID,
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    lan_option,
    metadata,
    verify_reader,
)

CASES = Path(__file__).with_name("center-cases.json")
FROZEN = "abe5bad2046f75d9612947eb6b131cf616af5b6483770f12a12afde30e13d630"
CENTER = "docs-center"
TOP, BEFORE, LIMIT = 5, 8, 2400
LANGUAGES = ("en", "ja", "zh_CN")
IDENTITY = ("collection", "path", "source_rev", "sha256", "doc_id", "asset_id", "revision")
RANGE = ("line_start", "line_end")
ABSTAIN = ("not_found", "insufficient_evidence")
BAD_DATA = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
METRICS = (
    "positive",
    "page_at_1",
    "page_at_5",
    "direct_at_1",
    "direct_at_5",
    "read_at_1",
    "read_at_5",
    "read_only_at_5",
    "sibling_only_at_5",
    "negative",
    "negative_abstained",
    "negative_found",
    "negative_other",
    "protocol_error_cases",
)


def require(condition):
    if not condition:
        raise ValueError


def digest(data):
    return hashlib.sha256(data).hexdigest()


def frozen_cases():
    data = CASES.read_bytes()
    require(digest(data) == FROZEN)
    return json.loads(data)


@dataclass(frozen=True)
class Page:
    sha256: str
    line_count: int
    text: str | None  # retain only the reviewed pages


@dataclass(frozen=True)
class Snapshot:
    source_rev: str
    pages: dict[str, Page]


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def verify_snapshot(root, suite):
    manifest = json.loads((root / "center.json").read_bytes())
    require(manifest["format"] == "center-v1" and manifest["target"] == suite["source_rev"])
    rows = manifest["pages"]
    pairs = sorted((row["path"], row["sha256"]) for row in rows)
    require(len(rows) == len({path for path, _ in pairs}) == suite["pages"])
    require(
        digest(json.dumps(pairs, separators=(",", ":")).encode()) == suite["paths_and_digests_sha256"]
    )

    selected = {case["path"] for case in suite["cases"]}
    absent = [normalized(c["absent"]) for c in suite["cases"] if "absent" in c]
    directory = (root / "pages").resolve(strict=True)
    pages = {}
    for row in rows:
        file = (directory / row["path"]).resolve(strict=True)
        require(file.is_relative_to(directory))
        raw = file.read_bytes()
        require(digest(raw) == row["sha256"])
        text = raw.decode("utf-8")
        haystack = normalized(json.dumps(row, ensure_ascii=False) + "\n" + text)
        require(not any(term in haystack for term in absent))
        path = "static/" + row["path"]
        count = text.count("\n") + int(not text.endswith("\n"))
        pages[path] = Page(row["sha256"], count, text if path in selected else None)

    for case in suite["cases"]:
        page = pages[case["path"]]
        start, end = case["lines"]
        require(1 <= start <= end <= page.line_count)
        evidence = "\n".join(page.text.split("\n")[start - 1 : end])
        require(evidence.strip() and digest(evidence.encode()) == case["evidence_sha256"])
    return Snapshot(manifest["target"], pages)


def citation(raw, source, implicit):
    """Check every returned center row, including distractors."""
    require(isinstance(raw, dict))
    for key in ("doc_id", "asset_id"):
        require(ID.fullmatch(raw[key]))
    require(isinstance(raw["collection"], str) and raw["collection"])
    require(all(type(raw[k]) is int for k in ("revision", *RANGE)))
    require(1 <= raw["revision"] < 2**63 and 1 <= raw["line_start"] <= raw["line_end"])
    if raw["collection"] == CENTER:
        page = source.pages[raw["path"]]
        require(raw["source_rev"] == source.source_rev and raw["sha256"] == page.sha256)
        require(raw["line_end"] <= page.line_count)
    else:
        require(implicit)
    return {k: raw.get(k) for k in (*IDENTITY, *RANGE)}


def search_result(body, source, implicit):
    outcome, rows, total = body["outcome"], body["results"], body["total"]
    require(outcome in ("found", "ambiguous", "conflict", *ABSTAIN))
    require(isinstance(rows, list) and len(rows) <= TOP and type(total) is int and total >= len(rows))
    require(outcome not in ("found", "conflict") or rows)
    require(outcome != "not_found" or total == 0)
    require(body.get("degraded", False) is False)
    if "retrieval" in body:
        route = body["retrieval"]
        require(route["requested"] == route["route"] == "local")
        require(route["embedding"] is False and route["judge"] is False)
    hits = [citation(row["citation"], source, implicit) for row in rows]
    snippets = [row.get("snippet") for row in rows]
    require(all(value is None or isinstance(value, str) for value in snippets))
    return outcome, total, hits, snippets


def read_result(body, source, hit):
    """Check the returned coordinates against original characters, including the final partial line."""
    cite = citation(body["citation"], source, False)
    require(all(cite[k] == hit[k] for k in IDENTITY))
    text = source.pages[hit["path"]].text
    chunk, offset, total, following = (body[k] for k in ("text", "offset", "total", "next_offset"))
    require(type(total) is int and total == len(text) and type(offset) is int and 0 <= offset < total)
    require(chunk == text[offset : offset + LIMIT])
    stop = offset + len(chunk)
    require(following is None if stop == total else type(following) is int and following == stop)
    require(offset == 0 or text[offset - 1] == "\n")
    start = text.count("\n", 0, offset) + 1
    end = start + chunk[:-1].count("\n")
    require((cite["line_start"], cite["line_end"]) == (start, end))
    # The read API may trim leading context to keep the anchor inside its limit.
    require(max(1, hit["line_start"] - BEFORE) <= start <= hit["line_start"] <= end)
    return cite, offset, stop, chunk


def pair(protocol, kind, fetch, validate):
    """Attempt both transports. Keep errors as fixed counters, never service-provided strings."""
    protocol[kind + "_pairs"] += 1
    valid = []
    for mcp in (False, True):
        prefix = kind + ("_mcp" if mcp else "_http")
        try:
            valid.append(validate(fetch(mcp)))
        except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, OSError):
            protocol[prefix + "_transport_error"] += 1
        except Failure:
            protocol[prefix + "_request_error"] += 1
        except BAD_DATA:
            protocol[prefix + "_invalid"] += 1
    if len(valid) != 2:
        return None
    if valid[0] != valid[1]:
        protocol[kind + "_disagree"] += 1
        return None
    protocol[kind + "_agree"] += 1
    return valid[0]


def read_pair(http, protocol, source, hit):
    args = {k: hit[k] for k in ("doc_id", "asset_id", "revision")}
    args.update(line=hit["line_start"], before=BEFORE, limit=LIMIT)

    def fetch(mcp):
        if mcp:
            return metadata(http, True, "read", args)
        url = f"/api/v1/docs/{hit['doc_id']}/revisions/{hit['revision']}/text"
        params = {k: v for k, v in args.items() if k not in ("doc_id", "revision")}
        return checked(http.get(url, params=params)).json()

    return pair(protocol, "read", fetch, lambda body: read_result(body, source, hit))


def score_case(http, source, case, implicit, protocol):
    negative = "absent" in case
    scores = {"negative" if negative else "positive"}
    query = {"q": case["q"], "retrieval": "local", "limit": TOP}
    if not implicit:
        query["collections"] = [CENTER]

    def fetch(mcp):
        if mcp:
            return metadata(http, True, "search", query)
        return checked(http.post("/api/v1/search", json=query)).json()

    found = pair(protocol, "search", fetch, lambda body: search_result(body, source, implicit))
    if found is None:
        return scores | {"protocol_error_cases"}
    outcome, total, hits, _ = found
    if negative:
        if outcome in ABSTAIN and total == 0:
            return scores | {"negative_abstained"}
        return scores | {"negative_found" if outcome == "found" else "negative_other"}
    if outcome != "found":
        return scores

    path = case["path"]
    siblings = {path.replace(f"static/{case['lang']}/", f"static/{lang}/", 1) for lang in LANGUAGES} - {
        path
    }
    first, last = case["lines"]
    text = source.pages[path].text
    lines = text.split("\n")
    evidence_start = sum(len(line) + 1 for line in lines[: first - 1])
    evidence_stop = evidence_start + len("\n".join(lines[first - 1 : last]))
    sibling = False
    for rank, hit in enumerate(hits, 1):
        if hit["collection"] != CENTER:
            continue
        if hit["path"] != path:
            sibling |= hit["path"] in siblings
            continue
        scores.add("page_at_5")
        if rank == 1:
            scores.add("page_at_1")
        if hit["line_start"] <= first and hit["line_end"] >= last:
            scores.add("direct_at_5")
            if rank == 1:
                scores.add("direct_at_1")

        window = read_pair(http, protocol, source, hit)
        if window is None:
            scores.add("protocol_error_cases")
            continue
        _, start, stop, _ = window
        if start <= evidence_start and evidence_stop <= stop:
            scores.add("read_at_5")
            if rank == 1:
                scores.add("read_at_1")
    if sibling and "page_at_5" not in scores:
        scores.add("sibling_only_at_5")
    if "read_at_5" in scores and "direct_at_5" not in scores:
        scores.add("read_only_at_5")
    return scores


def evaluate(http, source, cases, implicit=False):
    protocol = Counter(search_pairs=0, search_agree=0, read_pairs=0, read_agree=0)
    overall = Counter(dict.fromkeys(METRICS, 0))
    languages = {lang: overall.copy() for lang in LANGUAGES}
    categories = {name: overall.copy() for name in sorted({case["category"] for case in cases})}
    for case in cases:
        result = score_case(http, source, case, implicit, protocol)
        for counts in (overall, languages[case["lang"]], categories[case["category"]]):
            counts.update(result)
    return {
        "scope": "implicit" if implicit else CENTER,
        "window": {"line": "line_start", "before": BEFORE, "limit": LIMIT},
        "overall": overall,
        "by_language": languages,
        "by_category": categories,
        "protocol": protocol,
    }


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--snapshot", type=Path, required=True, help="Directory containing center.json and pages/"
    )
    parser.add_argument(
        "--offline", action="store_true", help="Check fixture and source without a service"
    )
    parser.add_argument("--implicit", action="store_true", help="Omit collections in both search calls")
    lan_option(parser)
    args = parser.parse_args(argv)
    if args.offline and (args.implicit or args.lan_readonly):
        parser.error("offline mode takes no client options")

    try:
        suite = frozen_cases()
        source = verify_snapshot(args.snapshot, suite)
    except (OSError, RuntimeError, *BAD_DATA):
        print('{"error":"fixture_or_snapshot_invalid"}', file=sys.stderr)
        return 2
    cases = suite["cases"]
    summary = {
        "fixture_sha256": FROZEN,
        "source_rev": source.source_rev,
        "pages_verified": len(source.pages),
        "cases_verified": len(cases),
        "negative_controls": sum("absent" in c for c in cases),
    }
    if args.offline:
        print(json.dumps(summary, sort_keys=True))
        return 0

    try:
        http = client(lan_readonly=args.lan_readonly)
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(args.lan_readonly)
    try:
        with http:
            if args.lan_readonly:
                verify_reader(http)
            summary.update(evaluate(http, source, cases, args.implicit))
    except (Failure, OSError, httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, *BAD_DATA):
        print('{"error":"client_or_preflight_failed"}', file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return int(bool(summary["overall"]["protocol_error_cases"]))


if __name__ == "__main__":
    sys.exit(main())
