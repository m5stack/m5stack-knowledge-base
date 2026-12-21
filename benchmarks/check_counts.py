"""Replay count, grouping, and part-number regressions against the approved pilot.

These are development regressions, not a blind score. Each negative is
paired with a positive source control on the same installed product page.
No personal data, answers, access keys, or service addresses are printed.
"""

import argparse
import hashlib
import json
import time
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


def connector(line, label, marker, *, counted=False):
    unsupported = [label + "每路有几个"]
    if not counted:
        unsupported.extend(label + suffix for suffix in ("数量是什么", "个数是多少", "有几个"))
    prompt = label + ("数量是什么" if counted else "是什么")
    return line, prompt, marker, unsupported, "search"


# A connector type, number inside a part identifier or bus width cannot
# establish a total. Four controls name actual multiplicities in the cell.
INTERFACES = {
    "CardputerZero": connector(110, "音频接口", "3.5mm"),
    "Atomic QRCode2 Base": connector(52, "通讯接口", "UART@115200"),
    "Base DMX": connector(55, "485 接口", "HT3.96"),
    "PaperS3": connector(89, "电池接口", "MX1.25-2P"),
    "CoreMP135": connector(81, "高清视频接口芯片", "LT8618SXB"),
    "Stamp-AddOn Cam0308": connector(59, "图像输出接口", "8 位"),
    "Stamp-AddOn Cam3660": connector(62, "图像输出接口", "8 位"),
    "Unit DoF10": connector(55, "加速度计", "16 位"),
    "StickC-Plus2 Watch Kit": connector(56, "外接引脚", "G25/G26"),
    "StickC-Plus Watch Kit": connector(55, "外接引脚", "G25/G26"),
    "Unit UHF-RFID": connector(46, "空中接口协议", "EPCglobal"),
    "CM4Stack": (
        86,
        "高分辨率多媒体信号接口是什么",
        "传输高清视频",
        ("高分辨率多媒体信号接口每路有几个",),
        "search",
    ),
    "StackChan": connector(145, "扩展接口", r"Grove 接口 \* 3", counted=True),
    "Chain Encoder": connector(54, "接口规格", "2x HY2.0", counted=True),
    "Chain RGB": connector(61, "接口规格", "2 x HY2.0", counted=True),
    "Basic": connector(68, "主机接口", "Type-C x 1", counted=True),
}


class PairError(ValueError):
    """An unsuccessful protocol pair. Never echo provider data or a question."""


def paired(http, mode, product, query, *, rate=None):
    start = time.monotonic()
    request = {"q": f"{product} {query}", "collections": [COLLECTION]}
    if mode == "facts":
        request["filters"] = {"product": product}
    direct = checked(http.post("/api/v1/" + mode, json=request)).json()
    other = metadata(http, True, mode, request)
    if any(r.get("degraded") for r in (direct, other)):
        budget = any(r.get("retrieval", {}).get("reason") == "budget" for r in (direct, other))
        raise PairError("model_budget" if budget else "degraded")
    if direct != other:
        raise PairError("protocol_mismatch")
    if rate and (delay := max(0, 1 / rate - (time.monotonic() - start))):
        time.sleep(delay)
    return direct


def replay(http, folder, cases=CASES, *, rate=None):
    plan = Bundle.model_validate_json((folder / "products.json").read_bytes())
    if plan.target != REVISION or fingerprint(plan.pages) != SNAPSHOT:
        raise ValueError("Expected the reviewed product snapshot")
    pages = {p.product: p for p in plan.pages}
    failures = []
    absent, positive = 0, 0
    for index, (product, (line, query, marker, negatives, mode)) in enumerate(cases.items(), 1):
        page = pages[product]
        expected = _bytes(folder, page, LIMIT).decode("utf-8-sig").splitlines()[line - 1]
        if marker not in expected:
            raise ValueError("Review source fixture")
        result = paired(http, mode, product, query, rate=rate)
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
            result = paired(http, mode, product, question + "?", rate=rate)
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
        "fixture_sha256": hashlib.sha256(json.dumps(cases, separators=(",", ":")).encode()).hexdigest(),
        "protocols": ["http", "mcp"],
        "max_pairs_per_second": rate,
        "controls": len(cases),
        "controls_verified": positive,
        "unsupported": sum(len(case[3]) for case in cases.values()),
        "correctly_absent": absent,
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--pairs-per-second", type=int, choices=range(1, 41), metavar="1-40")
    parser.add_argument("--interfaces", choices=("search", "facts"), help="Use the connector controls")
    options = parser.parse_args()
    try:
        with client() as service:
            cases = CASES
            if options.interfaces:
                cases = {name: (*case[:4], options.interfaces) for name, case in INTERFACES.items()}
            report = replay(service, options.bundle, cases, rate=options.pairs_per_second)
    except PairError as exc:
        report = {"status": "ERROR", "error": str(exc)}
    except (ValueError, LookupError, TypeError, Failure, HTTPException, httpx.HTTPError, OSError):
        report = {"status": "ERROR", "error": "service_or_input"}
    print(json.dumps(report, indent=2))
    raise SystemExit({"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]])
