"""Three paced, sequential readers for a frozen products-v3 library.

Only the validated query bodies and opaque response fingerprints survive
preflight. Neither is part of the report. The main workload owns its clock.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections import Counter
from time import perf_counter
from typing import NamedTuple

import httpx

if __package__:
    from .service_timing import timing
else:
    from service_timing import timing

UIFLOW = (
    ("UIFlow2 I2C 如何扫描总线设备的地址？", "I2C.scan"),
    ("UIFlow2 ToFUnit 怎么获取距离？", "ToFUnit.get_distance"),
    ("UIFlow2 ScalesUnit 如何查看按钮的状态？", "ScalesUnit.get_button_status"),
    ("UIFlow2 Button.isPressed()", "Button.isPressed"),
    ("UIFlow2 QRCodeModule.set_continuous_decode_delay", "QRCodeModule.set_continuous_decode_delay"),
    ("UIFlow2 ADC.read_u16()", "ADC.read_u16"),
)
INTERNAL = (
    "知识库 MCP 接入",
    "怎么用知识库查看原理图？",
    "文档中心里如何下载 Skill？",
    "怎么使用设备测试中心？",
    "怎样使用离线产品资料？",
    "内部服务入口在哪里？",
)
ENGLISH = "K128 英文产品页 Flash"
SHA256 = "c5fc0f7ed75a3fcabda3f82b8df61b665b2817af78ea50b3e418ec24126c19e2"
RATES = {"uiflow": 12, "internal": 10, "read": 18}
PROTOCOLS = ("http", "mcp")


class Failure(Exception):
    """Only fixed failure labels may reach the report."""


class Probe(NamedTuple):
    args: dict
    fingerprint: bytes


def _query(q):
    return {"q": q, "retrieval": "local", "limit": 5}


async def _request(send, protocol, seq, args):
    try:
        async with asyncio.timeout(10):
            return await send(protocol, seq, args)
    except (TimeoutError, httpx.TimeoutException):
        raise Failure("timeout") from None
    except (httpx.HTTPError, OSError):
        raise Failure("transport") from None


def _decode(response, protocol, seq):
    """Also verify the text mirror consumed by MCP clients without structured output."""
    if response.status_code != 200:
        raise Failure(f"http_{response.status_code}")
    try:
        packet = response.json()
        if protocol == "mcp":
            if (
                packet["jsonrpc"] != "2.0"
                or type(packet["id"]) is not int
                or packet["id"] != seq
                or "error" in packet
            ):
                raise Failure("rpc_error")
            result = packet["result"]
            if result["isError"] is not False:
                raise Failure("tool_error")
            body = result["structuredContent"]
        else:
            body = packet
        if not isinstance(body, dict):
            raise Failure("response_schema")
        data = json.dumps(
            body, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        )
        if protocol == "mcp" and result["content"] != [{"type": "text", "text": data}]:
            raise Failure("text_mismatch")
        return body, hashlib.sha256(data.encode()).digest()
    except (LookupError, ValueError, TypeError, RecursionError):
        raise Failure("response_schema") from None


def _local(body, read):
    if read:
        return "retrieval" not in body
    meta = body.get("retrieval")
    return (
        isinstance(meta, dict)
        and meta.get("requested") == meta.get("route") == "local"
        and meta.get("embedding") is False
        and meta.get("judge") is False
    )


def _verify(body, args, collection, source_rev, method):
    if not _local(body, "read" in args):
        raise Failure("local_retrieval_unconfirmed")
    if body.get("outcome") != "found" or body.get("degraded"):
        raise Failure("missing_evidence")
    try:
        row = body["read"] if "read" in args else body["results"][0]
        cite = row["citation"]
        if not (
            cite["collection"] == collection
            and all(isinstance(cite[k], str) and cite[k].strip() for k in ("doc_id", "asset_id"))
            and type(cite["revision"]) is int
            and cite["revision"] > 0
            and type(cite["line_start"]) is int
            and type(cite["line_end"]) is int
            and 0 < cite["line_start"] <= cite["line_end"]
            and re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", cite["source_rev"])
            and re.fullmatch("[0-9a-f]{64}", cite["sha256"])
        ):
            raise Failure("invalid_citation")
        if method and not re.search(r"(?<!\w)" + re.escape(method) + r"(?!\w)", row["heading"]):
            raise Failure("wrong_method")
        if collection == "internal-docs" and body["retrieval"].get("reason") != "internal_docs":
            raise Failure("wrong_route")
        if collection == "product-languages" and (
            cite["source_rev"] != source_rev or cite["sha256"] != SHA256 or cite["line_start"] != 82
        ):
            raise Failure("wrong_source")
        pin = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
        if "read" in args and (
            any(args["read"][k] != value for k, value in pin.items())
            or not re.fullmatch(r"\s*\|\s*Flash\s*\|\s*16\s*MB\s*\|\s*", row["text"].splitlines()[0])
        ):
            raise Failure("wrong_read")
        return pin
    except (LookupError, TypeError, AttributeError):
        raise Failure("response_schema") from None


async def prepare(send, source_rev):
    """Prove both transports, model exclusion and evidence before applying load."""

    async def pair(args, collection, method=None):
        expected = None
        for protocol in PROTOCOLS:
            response = await _request(send, protocol, -1, args)
            body, fingerprint = _decode(response, protocol, -1)
            pin = _verify(body, args, collection, source_rev, method)
            if expected is not None and expected != fingerprint:
                raise Failure("protocol_mismatch")
            expected = fingerprint
        return Probe(args, expected), pin

    groups = {name: [] for name in RATES}
    for q, method in UIFLOW:
        probe, _ = await pair(_query(q), "uiflow2-docs", method)
        groups["uiflow"].append(probe)
    for q in INTERNAL:
        probe, _ = await pair(_query(q), "internal-docs")
        groups["internal"].append(probe)
    _, pin = await pair(_query(ENGLISH), "product-languages")
    read, _ = await pair({"read": {**pin, "line": 82, "limit": 1400}}, "product-languages")
    groups["read"].append(read)
    return groups


async def _reader(send, name, probes, start, seconds, percentiles):
    rate = RATES[name]
    target = math.ceil(seconds * rate)
    stop = start + seconds
    due = start
    errors = Counter()
    protocols = Counter()
    samples, lateness, application, audit = [], [], [], []
    in_window = verified = 0
    for n in range(target):
        if due >= stop:
            break
        await asyncio.sleep(max(0.0, due - perf_counter()))
        sent = perf_counter()
        if sent >= stop:
            break
        # Rebase on the actual start. Slow responses never build up a backlog.
        lateness.append(max(0.0, sent - due))
        due = sent + 1 / rate
        protocol = PROTOCOLS[n % 2]
        protocols[protocol] += 1
        # Shift the second rotation by one so each query uses both protocols.
        cycle, pos = divmod(n, len(probes))
        probe = probes[(pos + cycle % 2) % len(probes)]
        seq = -(1 + n * len(RATES) + tuple(RATES).index(name))
        try:
            response = await _request(send, protocol, seq, probe.args)
        except Failure as exc:
            received = perf_counter()
            errors[str(exc)] += 1
        else:
            received = perf_counter()
            app, writing = timing(response)
            if app is not None and writing is not None:
                application.append(app)
                audit.append(writing)
            try:
                body, fingerprint = _decode(response, protocol, seq)
                if not _local(body, "read" in probe.args):
                    raise Failure("local_retrieval_unconfirmed")
                verified += 1
                if fingerprint != probe.fingerprint:
                    raise Failure("response_changed")
            except Failure as exc:
                errors[str(exc)] += 1
        in_window += received <= stop
        samples.append(received - sent)

    # Require two full rotations as well as a meaningful fraction of the rate.
    minimum = max(2 * len(probes), math.ceil(0.9 * seconds * rate))
    return {
        "target_qps": rate,
        "target": target,
        "minimum": minimum,
        "sent": len(samples),
        "protocols": dict(protocols),
        "completed_in_window": in_window,
        "completed_qps": round(in_window / seconds, 3),
        "errors": errors.total(),
        "failures": dict(errors),
        "local_verified": bool(samples) and verified == len(samples),
        "service_ms": percentiles(samples),
        "start_lag_ms": percentiles(lateness),
        "server_timed": len(application),
        "server_app_ms": percentiles(application),
        "server_audit_ms": percentiles(audit),
        # One slow request delays the following start. Include every sent
        # request, including any response arriving after the window ends.
        "service_over_period": sum(t > 1 / rate for t in samples),
        "service_overrun_mean_ms": (
            round(1000 * math.fsum(max(0.0, t - 1 / rate) for t in samples) / len(samples), 3)
            if samples
            else None
        ),
        "audit_over_period": sum(t > 1 / rate for t in audit),
        "passed": in_window >= minimum and not errors,
    }


async def measure(send, groups, start, seconds, percentiles):
    async with asyncio.TaskGroup() as group:
        jobs = {
            name: group.create_task(_reader(send, name, groups[name], start, seconds, percentiles))
            for name in RATES
        }
    readers = {name: job.result() for name, job in jobs.items()}
    return {"passed": all(r["passed"] for r in readers.values()), "groups": readers}
