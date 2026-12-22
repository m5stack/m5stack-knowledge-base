"""Conservative cautions tied to printed lines, never to an assumed device state."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import protocol_passages as pp
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_ADDRESS = re.compile(r"\b0x[0-9a-f]{1,8}\b", _FLAGS)
_PARAMETER = re.compile(r"(?:返回参数|应答参数|response parameter)\s*:\s*([a-z]\w*)[.。]?", _FLAGS)
_FRAME = re.compile(
    r"response frame\s*:\s*aa 55\s*\|\s*0x04\s*\|\s*0x00\s*\|\s*[a-z]\w*\s*\|\s*"
    r"(0x[0-9a-f]{2})\s*\|\s*([a-z]\w*)\s*\|\s*crc\s*\|\s*55 aa",
    _FLAGS,
)
_EXAMPLE = re.compile(r"示例|例子|举例|\b(?:example|sample|demo)\b", _FLAGS)
_VERSION = re.compile(r"\b(v\d+(?:\.\d+)*)\s*(?:版(?:本)?(?:的)?)?\s*固件", _FLAGS)
_SCOPE = re.compile(r"\b([a-z]+\d[\w.]*)\s*固件.{0,8}(?:另[一有]|不适用|不兼容|不支持)", _FLAGS)
_CONDITIONAL = re.compile(
    r"模式|条件|版本|固件|仅在|仅限|适用|若|选择|废止|弃用|旧版|新版|已删除|[vV]\d|\b(?:mode|when|if|deprecated)\b",
    _FLAGS,
)
_RESERVED = re.compile(r"未定义(?:地址|区间)?|保留地址|保留区|\breserved\b", _FLAGS)


@dataclass(frozen=True)
class Notice:
    outcome: str
    reason: str
    detail: str
    rows: tuple


def _order(text, selected):
    if not re.search(r"颜色|色彩|灯珠|顺序|rgb|[rgb]\s*[,、/]\s*[rgb]", text, _FLAGS):
        return None
    compared = {}
    wanted = set(_ADDRESS.findall(text))
    for row in selected:
        if _CONDITIONAL.search(row.row["scope"]):
            continue
        for line in row.row["snippet"].splitlines():
            spans = pp._HEX_RANGE.findall(fold(line))
            orders = {m for m in pp._CHANNELS.findall(fold(line)) if len(set(m)) == 3}
            if (
                len(spans) != 1
                or len(orders) != 1
                or _EXAMPLE.search(line)
                or _CONDITIONAL.search(line)
            ):
                continue
            # Require the very same printed address interval in both passages.
            span = spans[0]
            if wanted and not wanted.intersection(span):
                continue
            order = next(iter(orders))
            if span in compared and compared[span][0] != order:
                return Notice(
                    "conflict",
                    "channel_order",
                    "同一段寄存器地址列出了不同的颜色顺序，请核对两处原文和实际固件。",
                    (compared[span][1], row),
                )
            compared[span] = (order, row)
    return None


def _parameter(text, rows):
    codes = set(_ADDRESS.findall(text))
    if len(codes) != 1 or not re.search(r"应答|回复|返回|响应|解析|response", text, _FLAGS):
        return None
    # Compare only an explicitly labelled, single-byte response in the same
    # parsed subsection under an exact Cmd heading. Multiple fields, arrays
    # and request frames cannot be compared as a single response parameter.
    parents = {row.group for row in rows if row.command in codes}
    if len(parents) != 1:
        return None
    params = {}
    for row in rows:
        if row.group not in parents or row.command not in codes:
            continue
        body = fold(row.row["snippet"])
        if m := _PARAMETER.fullmatch(body):
            params[row.section] = (m[1], row)
        if (frame := _FRAME.fullmatch(body)) and frame[1] in codes and row.section in params:
            name, printed = params[row.section]
            if name != frame[2]:
                return Notice(
                    "conflict",
                    "response_field",
                    "同一指令的返回参数名称与应答帧字段不同，请核对协议原文和实际回包。",
                    (printed, row),
                )
    return None


def reserved(row, addresses):
    """Only a register slot can be reserved. A data byte or bit name cannot establish this."""
    for clause in re.split(r"[。；;，,\n]", fold(row.row["snippet"])):
        if not _RESERVED.search(clause) or _EXAMPLE.search(clause):
            continue
        if re.search(r"位|字节|bit|byte|掩码|数据值|取值|[a-z]flag", clause):
            continue
        if row.table:
            key = row.cells[0] if row.cells else ""
            if not _ADDRESS.fullmatch(key) and not pp._HEX_RANGE.fullmatch(key):
                continue
            if not re.search(r"未定义地址|保留地址|保留区|[|]\s*(?:reserved|保留)\s*[|]", clause):
                continue
        elif not re.search(r"地址|寄存器", clause):
            continue
        else:
            key = clause
        if not pp._HEX_RANGE.search(key) and len(_ADDRESS.findall(key)) != 1:
            continue
        if addresses.intersection(_ADDRESS.findall(key)) or pp._contained(
            key, {int(t, 16) for t in addresses}, ()
        ):
            return True
    return False


def _relevant(text, line, codes):
    if _EXAMPLE.search(line):
        return False
    if codes and not codes.intersection(_ADDRESS.findall(line)):
        return False
    # Avoid moving an exception to a sibling mode or AT command.
    if any(
        a in text and b in line and a not in line
        for a, b in (
            ("主动", "被动"),
            ("被动", "主动"),
            ("单路", "多路"),
            ("多路", "单路"),
            ("新版", "旧版"),
            ("旧版", "新版"),
        )
    ):
        return False
    names = set(re.findall(r"at\+[\w]+", text, re.ASCII))
    return not names or bool(names.intersection(re.findall(r"at\+[\w]+", line, re.ASCII)))


def review(text, rows, selected):
    """Resolve support and disagreement before the caller's limit is applied."""
    text = fold(text)
    if _EXAMPLE.search(text):
        return None
    primary = [p for p in selected if not _EXAMPLE.search(p.row["scope"])]
    if problem := _order(text, primary) or _parameter(text, rows):
        return problem
    addresses = set(_ADDRESS.findall(text))
    versions = set(_VERSION.findall(text))
    for row in primary:
        if addresses and reserved(row, addresses):
            return Notice(
                "insufficient_evidence",
                "reserved_address",
                "指定地址落在保留或未定义范围，不能从相邻寄存器推断默认值或读写方式。",
                (row,),
            )
        for line in re.split(r"[。；;，,\n]", fold(row.row["snippet"])):
            if not _relevant(text, line, addresses):
                continue
            if (
                addresses
                and versions.intersection(_VERSION.findall(line))
                and re.search(
                    r"固件\s*(?:没有|不支持|无此|未提供)\s*(?:寄存器|命令|指令|地址)?\s*0x", line
                )
            ):
                return Notice(
                    "insufficient_evidence",
                    "firmware_scope",
                    "原文明确限制了这版固件的可用功能，请先核对版本。",
                    (row,),
                )
            if any(v in pp._terms(text) for v in _SCOPE.findall(line)):
                return Notice(
                    "insufficient_evidence",
                    "firmware_scope",
                    "所问固件使用另一套命令或超出本文适用范围，请核对该版本的协议。",
                    (row,),
                )
            if re.search(r"当前(?:的|值|设置|配置|参数)|现在的|目前的|这台|二手", text) and re.search(
                r"不代表.{0,10}当前|以.{0,32}(?:读回|查询返回)为准", line
            ):
                return Notice(
                    "insufficient_evidence",
                    "readback",
                    "出厂默认值无法确认此设备的当前配置，请从设备读回。",
                    (row,),
                )
            if re.search(r"固定|提前|保证|毫秒|延迟", text) and re.search(
                r"以实际固件.{0,6}为准", line
            ):
                return Notice(
                    "insufficient_evidence",
                    "device_behavior",
                    "原文要求按实际固件行为核对，无法据此保证该时序。",
                    (row,),
                )
    return None
