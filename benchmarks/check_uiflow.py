"""Check top-ranked UIFlow2 API references without executing device code.

Use BASE_URL, KB_TOKEN_FILE and optionally KB_CA_FILE with
    uv run python -m benchmarks.check_uiflow
    uv run python -m benchmarks.check_uiflow --mcp
Queries cover API identifiers (including the pilot IMU page) and a scoped
hardware specification with no supporting evidence.
"""

from __future__ import annotations

import argparse
import json

import httpx

if __package__:
    from .check_facts import run
else:
    from check_facts import run

REVISION = "2d611096d6fa7b8729d16129e175490e06b010c6"
# Original declaration lines and byte digests reviewed separately from API output.
CASES = {
    "ADC.read_u16": (96, "1fc0825eeb3ada700d622c12b86f2f485b0a93cf35f2e5df893522a5a98f63ee"),
    "ALS.getLightSensorData": (55, "6febc37373faa98db076cb9d0a1b15cffb0035736275a8198c0a030966244b31"),
    "Button.wasDoubleClicked": (64, "a8c80fe6e07fed185fd2b3256ea495f5a17496394bfdfb10e7714be96b035135"),
    "I2C.readfrom_mem": (69, "adb90a201d89d408c53bee8e1a17e6dc1f689873fd34ff951077e35c61c270c2"),
    "IR.rx_cb": (161, "d21e9f9db7dc25e2c04e428f5c045e8bcd079b935e1d5553b643953a795ca0a6"),
    "RTC.datetime": (40, "74a7c4b57dc534a6207be3b571b8dc1802682d6f357c6413988fd1b2248d88f0"),
    "Rotary.get_rotary_value": (71, "f786619f737445264f33bc700e63bec07b5cf38995b898c86c87983a5c71aa24"),
    "SCD40.set_start_periodic_measurement": (
        72,
        "5f27d13477ea48498870d25b229130ced76c64e56b2845ce763fe6f19e6db67c",
    ),
    "Speaker.setVolume": (173, "def2de7652f59d0e29ba91a7444b84fe032484a9ea7a046435a5f5163a6846c2"),
    "UART.readline": (190, "623dbb57d2d7532e5af61ec6979b7e9c4219940633475ffb10890d87af5e5293"),
    "WDT.feed": (80, "81b3c3a4a7a30cc3b5e8f9614062f5c97ae79a3f3164f680e5a653d4041b6a56"),
    "HIDHost.devices": (102, "af1ed73953b63c77054eb14b1482db8ff5078f5bcdd76866e02695eec439e1be"),
    "IMU.getAccel": (145, "e95ffc6642b3c787f90a00e064659249394b99da3f47290292bf92a2c475aea0"),
}
BY_DIGEST = {"IMU.getAccel", "HIDHost.devices"}
ABSENT = "Button.wasDoubleClickedMissing"
UNRELATED = "ESP32-S3 支持 Wi-Fi 6 吗"


def assess(method, data):
    if data.get("degraded"):
        return False
    if method == UNRELATED:
        return (
            data["outcome"] == "insufficient_evidence" and data["total"] == 0 and data["results"] == []
        )
    if method == ABSENT:
        return data["outcome"] == "not_found" and data["total"] == 0 and data["results"] == []
    if data["outcome"] != "found" or len(data["results"]) != 1:
        return False
    row = data["results"][0]
    cite = row["citation"]
    line, digest = CASES[method]
    return bool(
        row["type"] == "passage"
        and row["product"] == "UIFlow2"
        and method + "(" in row["snippet"]
        and cite["collection"] == "uiflow2-docs"
        and cite["line_start"] == cite["line_end"] == line
        and cite["source_rev"] == (digest if method in BY_DIGEST else REVISION)
        and cite["sha256"] == digest
        and cite["asset_id"]
        and cite["doc_id"]
        and type(cite["revision"]) is int
        and cite["revision"] > 0
    )


def evaluate(client, *, mcp=False):
    rows = []
    for i, method in enumerate([*CASES, ABSENT, UNRELATED], 1):
        body = {"q": "UIFlow2 " + method, "limit": 1}
        if method == UNRELATED:
            body = {"q": method, "collections": ["uiflow2-docs"], "limit": 1}
        result = "FAIL"
        try:
            if mcp:
                payload = {
                    "jsonrpc": "2.0",
                    "id": i,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": body},
                }
                packet = (
                    client.post(
                        "/mcp", json=payload, headers={"Accept": "application/json, text/event-stream"}
                    )
                    .raise_for_status()
                    .json()
                )
                if packet["id"] != i or packet["jsonrpc"] != "2.0" or packet["result"]["isError"]:
                    raise ValueError
                data = packet["result"]["structuredContent"]
                if data != json.loads(packet["result"]["content"][0]["text"]):
                    raise ValueError
            else:
                data = client.post("/api/v1/search", json=body).raise_for_status().json()
            if assess(method, data):
                result = {ABSENT: "NOT_FOUND", UNRELATED: "INSUFFICIENT"}.get(method, "DOC_ONLY")
        except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
            pass
        row = {"identifier": method, "result": result}
        if result == "DOC_ONLY":
            row["line"] = CASES[method][0]
            row["sha256"] = CASES[method][1]
        rows.append(row)
    return {
        "protocol": "mcp" if mcp else "http",
        "documentation_revision": REVISION,
        "total": len(rows),
        "passed": sum(row["result"] != "FAIL" for row in rows),
        "top1_documents": sum(row["result"] == "DOC_ONLY" for row in rows),
        "cases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp", action="store_true", help="Check the MCP search tool")
    args = parser.parse_args()
    raise SystemExit(run(lambda client, _: evaluate(client, mcp=args.mcp)))
