"""Check explicit current readings in power cells on the reviewed product snapshot.

This is a source-derived regression, not independent evaluation. Compare
HTTP with MCP, check the chosen condition and unit, and read back the line.
Never print a query, page contents, URL, access key or document identifier.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import httpx
from fastapi import HTTPException

from kb.client.fetch_original import Failure, client
from kb.client.query import evidence
from ops.product_sync import LIMIT, Bundle, _bytes

from .check_cells import SNAPSHOT, _read, fingerprint
from .check_counts import PairError, paired
from .check_identity import REVISION

OBSERVATIONS = "7b3978e61ceb4bc3106846ace4254d93ff497a47bfc2cad9808b43915926c8e2"


def readings(folder, pages):
    """Extract readings from raw Markdown without using the service's parsers."""
    for index, page in enumerate(pages):
        source = _bytes(folder, page, LIMIT).decode("utf-8-sig")
        for line, raw in enumerate(source.splitlines(), 1):
            cells = [s.strip() for s in raw.strip().strip("|").split("|")]
            if len(cells) != 2 or cells[0] not in ("工作功耗", "待机功耗", "功耗测试", "功耗"):
                continue
            label, value = cells
            parts = re.split(r"(?i)<br\s*/?>|；|;", value)
            for state in ("工作", "待机"):
                if label.startswith(state) and len(parts) == 1:
                    quantity = segment = parts[0].strip()
                elif label in ("功耗", "功耗测试") and value.count(state) == 1:
                    named = [
                        p.strip()
                        for p in parts
                        if re.match(r"^\s*" + state + r"(?:状态|电流|模式|功耗)?\s*[:：]", p)
                    ]
                    if len(named) != 1:
                        continue
                    segment = named[0]
                    quantity = re.split("[:：]", segment, maxsplit=1)[1].strip()
                else:
                    continue
                amps = re.findall(r"(\d+(?:\.\d+)?)\s*(mA|uA|μA|µA|A)(?![a-zA-Z])", quantity)
                volts = re.findall(r"(\d+(?:\.\d+)?)\s*V(?![a-zA-Z])", quantity)
                if len(amps) != 1 or len(volts) > 1 or re.sub(r"DC|[\d./@ \tVmAµμu]", "", quantity):
                    continue
                number, unit = amps[0]
                yield {
                    "id": f"a{index}",
                    "line": line,
                    "state": state,
                    "attr": label,
                    "raw_line": hashlib.sha256(raw.encode()).hexdigest(),
                    "voltage": volts[0] if volts else "",
                    "value": number,
                    "unit": unit,
                    "segment": segment,
                }


def probes(case):
    state = case["state"]
    unit = "微安" if case["unit"] in ("μA", "uA", "µA") else "毫安"
    mismatch = "毫安" if unit == "微安" else "微安"
    positive = {
        "plain": f"{state}电流是多少",
        "spoken": f"{state}时用多少{unit}",
        "typed": f"{state}模式下的电流有多大",
    }
    if volt := case["voltage"]:
        positive["point"] = f"在 {volt} V 供电时的{state}电流是多少{unit}"
    unsupported = {
        "prefix": f"{state}电流多少{mismatch}",
        "voltage": f"在 9.71 V 供电时的{state}电流是多少",
        "limit": f"最大{state}电流是多少",
        "connector": f"经 USB-C 供电时{state}电流多少",
        "load": f"在 80% 负载下{state}电流是多少",
        "capacity": f"{state}电流有多少毫安时",
        "partial": f"仅屏幕{state}电流多少",
        "model": f"Z90-T99 {state}电流是多少",
    }
    return positive, unsupported


def compact(text):
    return re.sub(r"\s+", "", text)


def assess(body, page, case):
    if body["outcome"] != "found" or not body["results"]:
        return body["outcome"]
    item = body["results"][0]
    cite = item["citation"]
    point = compact(case["segment"])
    if (
        item.get("product") != page.product
        or item.get("sku") != page.sku
        or cite.get("sha256") != page.sha256
        or cite.get("source_rev") != REVISION
        or cite["line_start"] != case["line"]
        or point not in compact(item["snippet"])
    ):
        return "wrong_source"
    if item["type"] != "fact" or item.get("review_required"):
        return "passage"
    if (
        item.get("origin") != "spec"
        or cite.get("column") != 2
        or cite["line_end"] != case["line"]
        or item["attribute"] != case["attr"]
        or item.get("matched_key", item["key"])
        != {"待机": "standby_current", "工作": "current"}[case["state"]]
        or point != compact(item.get("matched_condition") or item["value"])
        or item["unit"] != case["unit"]
        or case["value"] + case["unit"] not in compact(item["snippet"])
        or body.get("coverage", {}).get("missing_attributes")
    ):
        return "unverified_condition"
    # The public CLI intentionally projects a subset of the service
    # response. It must still preserve the meaning of the chosen reading.
    visible = evidence(item)
    if (
        any(visible.get(k) != item.get(k) for k in ("key", "matched_key", "unit", "matched_condition"))
        or not cite.get("header_line")
        or visible["citation"].get("header_line") != cite["header_line"]
    ):
        return "incomplete_client_evidence"
    return "verified"


def replay(http, folder, *, rate=None):
    bundle = Bundle.model_validate_json((folder / "products.json").read_bytes())
    if bundle.target != REVISION or fingerprint(bundle.pages) != SNAPSHOT:
        raise ValueError("Expected the reviewed product snapshot")
    cases = list(readings(folder, bundle.pages))
    digest = hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if digest != OBSERVATIONS:
        raise ValueError("Review changed source observations")
    outcomes, verified, errors = Counter(), Counter(), []
    negatives, denied, readbacks = 0, 0, set()
    for index, case in enumerate(cases, 1):
        page = bundle.pages[int(case["id"][1:])]
        expected, unsupported = probes(case)
        for label, prompt in expected.items():
            body = paired(http, "search", page.product, prompt + "？", rate=rate)
            reason = assess(body, page, case)
            if reason == "verified":
                cite = body["results"][0]["citation"]
                key = (cite["asset_id"], cite["revision"], case["line"])
                if key not in readbacks:
                    ref = {k: cite[k] for k in ("asset_id", "doc_id", "revision")}
                    doc = _read(http, ref, case["line"], 1500)
                    if (
                        not doc
                        or hashlib.sha256(doc["text"].splitlines()[0].encode()).hexdigest()
                        != case["raw_line"]
                    ):
                        raise ValueError("Source mismatch")
                    readbacks.add(key)
                verified[label] += 1
            else:
                errors.append([index, label, reason])
            outcomes[reason] += 1
        for label, prompt in unsupported.items():
            negatives += 1
            body = paired(http, "search", page.product, prompt + "？", rate=rate)
            if body["outcome"] in ("insufficient_evidence", "not_found") and not body["results"]:
                denied += 1
            else:
                errors.append([index, label, body["outcome"]])
    return {
        "status": "PARTIAL" if errors else "PASS",
        "protocols": ["http", "mcp"],
        "max_pairs_per_second": rate,
        "source_rev": REVISION,
        "snapshot_sha256": SNAPSHOT,
        "observations_sha256": digest,
        "observations": len(cases),
        "pages": len({c["id"] for c in cases}),
        "read_back_lines": len(readbacks),
        "positive": outcomes.total(),
        "positive_outcomes": dict(outcomes),
        "verified_forms": dict(verified),
        "unsupported": negatives,
        "correctly_absent": denied,
        "misses": errors,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--pairs-per-second", type=int, choices=range(1, 41), metavar="1-40")
    options = parser.parse_args()
    try:
        with client() as service:
            report = replay(service, options.bundle, rate=options.pairs_per_second)
    except PairError as exc:
        report = {"status": "ERROR", "error": str(exc)}
    except (ValueError, LookupError, TypeError, Failure, HTTPException, httpx.HTTPError, OSError):
        report = {"status": "ERROR", "error": "service_or_input"}
    print(json.dumps(report, indent=2))
    raise SystemExit({"PASS": 0, "PARTIAL": 1, "ERROR": 2}[report["status"]])
