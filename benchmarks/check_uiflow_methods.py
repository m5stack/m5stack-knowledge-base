"""Paired public UIFlow2 lookups. The suite never executes device code.

Run with BASE_URL, KB_CA_FILE if needed and either --lan-readonly or KB_TOKEN_FILE:
    python -m benchmarks.check_uiflow_methods --live --lan-readonly

--live opts in to automatic routing (may consume JEV quota). Each question runs
locally first, then automatically. Report only case numbers and fixed labels.
A local control must preserve the original answer, even if it was a refusal.
"""

from __future__ import annotations

import argparse
import json

import httpx

from kb.client import fetch_original as api

API = "uiflow2-docs"
# Expected labels are used by the scorer only. The synthetic addresses and
# private-name examples exercise the egress policy without real identifiers.
CASES = (
    ("gap", "UIFlow2 I2C 怎么拿总线上所有应答设备的地址列表？", "I2C.scan"),
    ("direct", "UIFlow2 I2C 如何扫描总线设备的地址？", "I2C.scan"),
    ("direct", "UIFlow2 ToFUnit 怎么获取距离？", "ToFUnit.get_distance"),
    ("direct", "UIFlow2 ScalesUnit 如何查看按钮的状态？", "ScalesUnit.get_button_status"),
    ("direct", "UIFlow2 Button.isPressed()", "Button.isPressed"),
    ("direct", "UIFlow2 ADC.read_u16()", "ADC.read_u16"),
    ("local", "I2C 怎么拿总线上所有应答设备的地址列表？", ""),
    ("local", "UIFlow2 I2C 如何扫描 0x10 到 0x65 的设备地址？", ""),
    ("local", "UIFlow2 I2C 怎么拿上一次扫描的设备地址列表？", ""),
    ("local", "UIFlow2 I2C 怎么拿设备地址并写入数据？", ""),
    ("local", "UIFlow2 I2C 怎么拿内网设备地址列表？", ""),
    ("local", "UIFlow2 I2C 怎么拿设备地址 user@example.org？", ""),
    ("local", "UIFlow2 MissingUnit 怎么拿传感器的温度？", ""),
    ("local", "UIFlow2 I2C 怎么拿 UART 设备的地址列表？", ""),
)


def _pair(http, q, mode):
    body = {"q": q, "collections": [API], "retrieval": mode, "limit": 1}
    result = api.checked(http.post("/api/v1/search", json=body)).json()
    if result != api.metadata(http, True, "search", body):
        raise api.Failure("protocol_mismatch")
    route = result["retrieval"]
    if result.get("degraded") or route["requested"] != mode or route["embedding"] is not False:
        raise api.Failure("unexpected_route")
    return result


def _local(data):
    meta = data["retrieval"]
    return meta["route"] == "local" and meta["judge"] is False


def _declaration(data, expected):
    if data["outcome"] != "found" or len(data["results"]) != 1:
        return False
    row = data["results"][0]
    cite = row["citation"]
    return (
        row["heading"].removeprefix("说明 · ").partition("(")[0] == expected
        and row["snippet"].strip()
        and cite["collection"] == API
        and cite["asset_id"]
        and cite["doc_id"]
        and cite["revision"] > 0
        and 0 < cite["line_start"] <= cite["line_end"]
    )


def assess(kind, method, local, auto):
    if not _local(local):
        return False
    if kind == "gap":
        return bool(
            local["outcome"] == "insufficient_evidence"
            and not local["results"]
            and auto["retrieval"]["judge"] is True
            and auto["retrieval"]["reason"] == "method_candidate"
            and _declaration(auto, method)
            and method + "(" in auto["results"][0]["snippet"]
            and auto["results"][0]["review_required"] is True
        )
    return bool(
        _local(auto)
        and local["outcome"] == auto["outcome"]
        and local["results"] == auto["results"]
        and (kind == "local" or _declaration(auto, method))
    )


def evaluate(http):
    rows = []
    for n, (kind, q, method) in enumerate(CASES, 1):
        local = _pair(http, q, "local")
        auto = _pair(http, q, "auto")
        rows.append({"case": n, "kind": kind, "passed": assess(kind, method, local, auto)})
    return {"passed": sum(row["passed"] for row in rows), "total": len(rows), "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    api.lan_option(parser)
    args = parser.parse_args()
    try:
        with api.client(lan_readonly=args.lan_readonly) as http:
            if args.lan_readonly:
                api.verify_reader(http)
            report = evaluate(http)
    except api.Failure as exc:
        print(json.dumps(exc.report))
        return 2
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError, OSError):
        print(json.dumps({"error": "configuration_or_response"}))
        return 2
    print(json.dumps(report))
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
