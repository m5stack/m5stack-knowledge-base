"""Run the historical 13+7 questions with only their raw wording.

Scoring is specific to the pinned products snapshot, two cited supplemental
documents, and the absence of the two queried manufacturer manuals. A matching
abstention or conflict is a passed behavior check, never an answer hit.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

if __package__:
    from .check_facts import assess, run
else:
    from check_facts import assess, run

# Hand-reviewed controller rows in the declared Core series. Retain full part
# numbers. Wireless SoCs and the secondary MCU of PowerHub are not controllers.
CONTROLLERS = {
    "Basic": (62, "ESP32-D0WDQ6-V3"),
    "Basic v2.6": (59, "ESP32-D0WDQ6-V3"),
    "Basic v2.7": (58, "ESP32-D0WDQ6-V3"),
    "CM4Stack": (69, "Broadcom BCM2711"),
    "Core Metal": (56, "ESP32-D0WDQ6-V3"),
    "Core2": (68, "ESP32-D0WDQ6-V3"),
    "Core2 For AWS": (78, "ESP32-D0WDQ6-V3"),
    "Core2 For AWS v1.3": (86, "ESP32-D0WDQ6-V3"),
    "Core2 v1.1": (73, "ESP32-D0WDQ6-V3"),
    "Core2 v1.3": (83, "ESP32-D0WDQ6-V3"),
    "CoreMatrix": (73, "ESP32-C61HR8"),
    "CoreMP135": (76, "STM32MP135DAE7"),
    "CoreP4X": (91, "ESP32-P4NRW32X"),
    "CoreS3": (68, "ESP32-S3"),
    "CoreS3 Thread BR": (72, "ESP32-S3"),
    "CoreS3-Lite": (68, "ESP32-S3"),
    "CoreS3-SE": (60, "ESP32-S3"),
    "Faces Kit": (68, "ESP32-D0WDQ6"),
    "Fire": (70, "ESP32-D0WDQ6"),
    "Fire v2.6": (79, "ESP32-D0WDQ6"),
    "Fire v2.7": (80, "ESP32-D0WDQ6"),
    "Gray": (67, "ESP32-D0WDQ6"),
    "M5GO IoT Kit": (70, "ESP32-D0WDQ6-V3"),
    "M5GO IoT Kit v2.6": (94, "ESP32-D0WDQ6-V3"),
    "M5GO IoT Kit v2.7": (99, "ESP32-D0WDQ6-V3"),
    "PowerHub": (89, "ESP32-S3-WROOM-1U-N16R8"),
    "Tab5": (104, "ESP32-P4NRW32"),
    "Tough": (78, "ESP32-D0WDQ6-V3"),
    "ToughC5": (78, "ESP32-C5HR8"),
}
SOURCE_HASHES = {
    "Cardputer": "758cd3dd4b6821767ad61475e8e497adb0614fa9061479c415bf3b376a858b99",
    "StickS3": "b0b25780b9592c28b9ccfb74cc69a4ccece1cfbe8f12fb4987df2db3eb507c8d",
    "CoreInk": "9a060502d230f40ff12f1ab7dd99458b316a8ec007fcb4730b5a050c0bc451ec",
    "Unit CamS3": "509dc959f1fb9f5b17428db1f7b9f494407b23846799f7e20a58e26b717af6ff",
    "schematic-desc": "75ba954c0a80eb799a96ad3c1e2324920f4c387e3e6a22c770d28979c2b914f8",
    "uiflow2-docs": "e95ffc6642b3c787f90a00e064659249394b99da3f47290292bf92a2c475aea0",
}
FACT_IDS = {
    "q1": "f01",
    "q2": "f05",
    "q4": "f20",
    "q5": "f07",
    "s1": "f10",
    "s3": "f01",
    "s4": "f06",
    "s5": "f02",
    "s6": "f04",
    "s7": "f08",
}
ADDITIONAL = {
    "q3": ("StickS3", 86, "imu", "BMI270"),
    "q6": ("Cardputer", 74, "keyboard", "56 按键"),
    "q13": ("CoreInk", 68, "soc", "ESP32-PICO-D4"),
}


def _cited(row, data, collection, line):
    cite = row["citation"]
    if not (
        cite.get("asset_id")
        and cite.get("doc_id")
        and type(cite.get("revision")) is int
        and cite["revision"] > 0
    ):
        return False
    if cite["collection"] != collection or not cite["line_start"] <= line <= cite["line_end"]:
        return False
    if collection != "uiflow2-docs" and (
        cite["line_start"] != cite["line_end"] or cite.get("column") != 2
    ):
        return False
    if collection in {"schematic-desc", "uiflow2-docs"}:
        return cite.get("sha256") == SOURCE_HASHES[collection]
    source = data["sources"].get(row["product"], {})
    expected = source.get("sha256") or SOURCE_HASHES.get(row["product"])
    return bool(
        expected and cite.get("source_rev") == data["source_rev"] and cite["sha256"] == expected
    )


def _member(row, data):
    model = row.get("product")
    if model not in CONTROLLERS:
        return False
    line, controller = CONTROLLERS[model]
    return (
        _cited(row, data, data["collection"], line)
        and row["key"] in {"soc", "mcu"}
        and row["value"].split("@", 1)[0].strip() == controller
    )


def _fact(row, data, case_id):
    cell = next(c for c in data["cases"] if c["id"] == case_id)
    return not assess(data, cell, {"outcome": "found", "results": [row]})


def grade(question_id, response, data):
    """Return a fixed classification and supporting ranks, never response text."""
    rows = response["results"]
    outcome = response["outcome"]
    if question_id in {"s2", "q11", "q12"}:
        return (
            "INSUFFICIENT_EVIDENCE" if outcome == "insufficient_evidence" and rows == [] else "FAIL"
        ), []
    if question_id == "q7":
        needed = {
            data["collection"]: (55, "MSM1261D4030HCPM"),
            "schematic-desc": (27, "MSM261DHP006"),
        }
        present = {}
        for rank, row in enumerate(rows, 1):
            source = row["citation"]["collection"]
            if source in needed:
                line, part = needed[source]
                if (
                    row["product"] == "Unit CamS3"
                    and part in row["value"]
                    and _cited(row, data, source, line)
                ):
                    present[source] = rank
        ok = outcome == "conflict" and present.keys() == needed.keys()
        return ("CONFLICT" if ok else "FAIL"), sorted(present.values())
    if outcome != "found":
        return "FAIL", []
    if question_id == "q9":
        matched = [i for i, x in enumerate(rows, 1) if _member(x, data)]
        complete = (
            len(rows) == len(matched) == len(CONTROLLERS)
            and {x["product"] for x in rows} == set(CONTROLLERS)
            and response["coverage"]["missing_products"] == []
        )
        return ("ENUMERATION" if complete else "FAIL"), matched
    if question_id == "q8":
        matches = [
            i for i, row in enumerate(rows, 1) if _fact(row, data, "f05") or _fact(row, data, "f20")
        ]
        comparable = {rows[i - 1]["product"] for i in matches} == {"CoreS3", "Core2"}
        return ("COMPARISON" if comparable else "FAIL"), matches
    if question_id == "q10":
        matches = [
            i
            for i, row in enumerate(rows, 1)
            if "getAccel()" in row["snippet"]
            and any(_cited(row, data, "uiflow2-docs", line) for line in (48, 56, 145))
        ]
        return ("DOC_ONLY" if matches else "FAIL"), matches
    if question_id in ADDITIONAL:
        product, line, key, value = ADDITIONAL[question_id]
        matches = [
            i
            for i, row in enumerate(rows, 1)
            if row.get("product") == product
            and row.get("key") == key
            and value in row["value"]
            and _cited(row, data, data["collection"], line)
        ]
    else:
        matches = [i for i, row in enumerate(rows, 1) if _fact(row, data, FACT_IDS[question_id])]
    return ("FACT" if matches else "FAIL"), matches


def questions():
    for fixture in ("queries-13.json", "synonym-queries.json"):
        for entry in json.loads(Path(__file__).with_name(fixture).read_text(encoding="utf-8")):
            yield entry["id"], entry["query"]


def evaluate(client, dataset):
    cases = []
    for question_id, question in questions():
        start = time.perf_counter()
        report = {"id": question_id, "result": "FAIL", "http_status": None}
        try:
            res = client.post(
                "/api/v1/search",
                json={"q": question, "limit": 100 if question_id == "q9" else 5},
            )
            report["http_status"] = res.status_code
            if res.status_code == 200:
                response = res.json()
                verdict, ranks = grade(question_id, response, dataset)
                evidence = []
                for rank in ranks:
                    cite = response["results"][rank - 1]["citation"]
                    evidence.append(
                        {
                            "rank": rank,
                            **{
                                k: cite[k]
                                for k in ("line_start", "line_end", "column", "page")
                                if type(cite.get(k)) is int
                            },
                        }
                    )
                report.update(result=verdict, evidence=evidence)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            report.update(error="transport or response")
        report["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)
        cases.append(report)
    facts = [r for r in cases if r["id"] in FACT_IDS or r["id"] in ADDITIONAL]
    return {
        "source_rev": dataset["source_rev"],
        "total": len(cases),
        "passed": sum(r["result"] != "FAIL" for r in cases),
        "behaviors": dict(Counter(r["result"] for r in cases)),
        "single_facts": {
            "total": len(facts),
            "top1": sum(r["result"] == "FACT" and r["evidence"][0]["rank"] == 1 for r in facts),
            "top5": sum(r["result"] == "FACT" for r in facts),
        },
        "cases": cases,
    }


if __name__ == "__main__":
    sys.exit(run(evaluate))
