"""Replay count, grouping, and part-number regressions against the approved pilot.

These are development regressions, not a blind score. Each negative is
paired with a positive source control on the same installed product page.
No personal data, answers, access keys, or service addresses are printed.
"""

import argparse
import hashlib
import json
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import Failure, checked, client, metadata
from ops.product_sync import LIMIT, Bundle, _bytes

from .check_cells import SNAPSHOT, _read, fingerprint
from .check_identity import COLLECTION, REVISION

# Source row, lookup phrase, required token, unsupported questions, operation.
KEYS = (
    "待机模式下有几个键位",
    "每路有几个键位",
    "输入有几个键位",
    "每通道有几个键位",
    "低温环境下有几个按键",
    "how many keys per channel",
)
MIC = ("有几个麦克风",)
CHANNELS = ("每个通道有几个节点", "每通道有几个节点")
NODES = ("每路有几个节点",)
CASES = {
    "Atom CAN": (50, "节点", "110", NODES, "search"),
    "Atomic CAN Base": (44, "节点", "110", NODES, "search"),
    "Unit CAN": (47, "节点", "110", NODES, "search"),
    "Unit ID": (53, "密钥储存", "16", ("每路有几个密钥储存",), "search"),
    "Unit CardKB": (33, "键位数量", "50", KEYS, "search"),
    "Unit CardKB v1.1": (39, "键位数量", "50", KEYS, "search"),
    "AI Pyramid-Pro": (89, "麦克风", "ES7210", MIC, "facts"),
    "AI Pyramid": (88, "麦克风", "ES7210", MIC, "facts"),
    "Fire": (80, "麦克风", "BSE3729", MIC, "facts"),
    "Fire v2.6": (90, "麦克风", "BSE3729", MIC, "facts"),
    "Fire v2.7": (91, "麦克风", "BSE3729", MIC, "facts"),
    "M5GO IoT Kit": (80, "麦克风", "BSE3729", MIC, "facts"),
    "M5GO IoT Kit v2.6": (104, "麦克风", "BSE3729", MIC, "facts"),
    "M5GO IoT Kit v2.7": (109, "麦克风", "BSE3729", MIC, "facts"),
    "Module13.2 RCA": (45, "通道", "CVBS", CHANNELS, "facts"),
    "Module GPS v2.0": (54, "通道", "50", CHANNELS, "facts"),
    "Module GPS v2.1": (57, "通道", "50", CHANNELS, "facts"),
    "Unit GPS SMA": (49, "通道", "50", CHANNELS, "facts"),
    "Unit GPS v1.1": (47, "通道", "50", CHANNELS, "facts"),
    "CoreS3": (81, "有几个麦克风", "双麦克风", ("每通道有几个麦克风",), "search"),
}


def paired(http, mode, product, query):
    request = {"q": f"{product} {query}", "collections": [COLLECTION]}
    if mode == "facts":
        request["filters"] = {"product": product}
    direct = checked(http.post("/api/v1/" + mode, json=request)).json()
    other = metadata(http, True, mode, request)
    if direct != other or direct.get("degraded"):
        raise ValueError("Unequal or degraded response")
    return direct


def replay(http, folder):
    plan = Bundle.model_validate_json((folder / "products.json").read_bytes())
    if plan.target != REVISION or fingerprint(plan.pages) != SNAPSHOT:
        raise ValueError("Expected the reviewed product snapshot")
    pages = {p.product: p for p in plan.pages}
    failures = []
    absent, positive = 0, 0
    for index, (product, (line, query, marker, negatives, mode)) in enumerate(CASES.items(), 1):
        page = pages[product]
        expected = _bytes(folder, page, LIMIT).decode("utf-8-sig").splitlines()[line - 1]
        if marker not in expected:
            raise ValueError("Review source fixture")
        result = paired(http, mode, product, query)
        first = next(iter(result["results"]), {})
        citation = first.get("citation", {})
        if (
            result["outcome"] == "found"
            and marker in first.get("snippet", "")
            and citation.get("source_rev") == REVISION
            and citation.get("sha256") == page.sha256
            and citation.get("line_start") == citation.get("line_end") == line
        ):
            ref = {k: citation[k] for k in ("asset_id", "doc_id", "revision")}
            raw = _read(http, ref, line, 800)
            if raw and raw["text"].splitlines()[0] == expected:
                positive += 1
            else:
                failures.append([index, "read"])
        else:
            failures.append([index, "control"])
        for i, question in enumerate(negatives, 1):
            result = paired(http, mode, product, question + "?")
            if (
                result["outcome"] == "insufficient_evidence"
                and not result["results"]
                and result["total"] == 0
            ):
                absent += 1
            else:
                failures.append([index, i])
    return {
        "status": "FAIL" if failures else "PASS",
        "source_rev": REVISION,
        "snapshot_sha256": SNAPSHOT,
        "fixture_sha256": hashlib.sha256(json.dumps(CASES, separators=(",", ":")).encode()).hexdigest(),
        "protocols": ["http", "mcp"],
        "controls": len(CASES),
        "controls_verified": positive,
        "unsupported": sum(len(case[3]) for case in CASES.values()),
        "correctly_absent": absent,
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    options = parser.parse_args()
    try:
        with client() as service:
            report = replay(service, options.bundle)
    except (ValueError, LookupError, TypeError, Failure, HTTPException, httpx.HTTPError, OSError):
        report = {"status": "ERROR", "error": "service_or_input"}
    print(json.dumps(report, indent=2))
    raise SystemExit({"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]])
