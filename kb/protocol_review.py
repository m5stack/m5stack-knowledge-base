"""Conservative cautions tied to printed lines, never to an assumed device state."""

from __future__ import annotations

import re
from itertools import pairwise

from . import protocol_checks, protocols
from . import protocol_passages as pp
from .parsers_facts import fold
from .protocol_checks import Notice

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
_SCOPE = re.compile(
    r"\b([a-z]+\d[\w.]*)\s*固件.{0,8}(?:另[一有](?:套|一套)?(?:命令集|协议)|"
    r"(?:不适用|不兼容|不支持)(?:本文|本页|本协议|此协议))",
    _FLAGS,
)
_CONDITIONAL = re.compile(
    r"模式|条件|版本|固件|仅在|仅限|适用|若|选择|废止|弃用|旧版|新版|已删除|[vV]\d|\b(?:mode|when|if|deprecated)\b",
    _FLAGS,
)
_RESERVED = re.compile(r"未定义(?:地址|区间)?|保留地址|保留区|\breserved\b", _FLAGS)
_NOT_RESERVED = re.compile(
    r"(?:非|不是|不为|不再|不属于|并不|解除|取消|不可视为|不能当作|并未|不作|不视为|不应视为)"
    r".{0,8}(?:未定义|保留)|\b(?:not|no longer)\s+(?:a\s+)?reserved\b",
    _FLAGS,
)
_REGISTER_OVERVIEW = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s*)?(?:寄存器(?:总览|映射|表|说明|列表|定义)?|registers?(?: map)?)$", _FLAGS
)
_MODIFY = re.compile(r"(?:建议|推荐|要求|必须|应当|请)\s*(?:按|使用|采用|进行)?\s*读[ -]改[ -]写")
_NEGATION = re.compile(r"不要|不能|不建议|不应|不可|不必|无需|禁止|错误|反例|不支持")
_ACTION = re.compile(r"(设置|获取|读取|写入)([\u3400-\u9fff]{2,24})\s*[-–—:]\s*cmd\b", _FLAGS)
_FIELD_TITLE = re.compile(r"^\d+[.、]\s*([a-z]\w{1,30}):?\s+([\u3400-\u9fff]{2,24})", _FLAGS)
_TIMING = re.compile(r"(\d+)\s*[-~–—]\s*(\d+)\s*\(\s*(\d+)\s*(ms|s)\s*[-~–—]\s*(\d+)\s*\4\s*\)")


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


def _parents(scope):
    """Compare a table with an operation only within the same enclosing subject."""
    return tuple(name for name in scope.split(" › ")[:-1] if not _REGISTER_OVERVIEW.fullmatch(name))


def _access_sequence(text, rows):
    """A write-only slot and an instruction to read that slot before writing."""
    codes = set(_ADDRESS.findall(text))
    if len(codes) != 1 or not re.search(r"先读|读改写|读.改.写|权限表", text):
        return None
    address = next(iter(codes))
    headers = {p.row["line_start"]: p for p in rows}
    declared = None
    advice = None
    for p in rows:
        if address not in p.literal or _CONDITIONAL.search(p.row["scope"]):
            continue
        if p.cells and p.cells[0] == address and p.table in headers:
            header = pp._cells(headers[p.table].row["snippet"])
            if len(header) != len(p.cells) or header[0] not in protocols._FIELDS["address"]:
                continue
            access = [
                c for k, c in zip(header, p.cells, strict=True) if k in protocols._FIELDS["access"]
            ]
            if len(access) != 1 or access[0] not in {"w", "只写", "write only", "write-only"}:
                return None
            declared = p
        elif not p.table:
            for line in p.row["snippet"].splitlines():
                line = fold(line)
                if (
                    not (_NEGATION.search(line) or _CONDITIONAL.search(line) or _EXAMPLE.search(line))
                    and _MODIFY.search(line)
                    and re.search(rf"先读(?:取)?\s*{address}\b", line, re.ASCII)
                ):
                    advice = p
    if declared and advice and _parents(declared.row["scope"]) == _parents(advice.row["scope"]):
        return Notice(
            "conflict",
            "access_sequence",
            "权限表标为只写，操作说明却要求先读同一地址。请核对适用版本及固件实现。",
            (declared, advice),
        )
    return None


def _parameter_interval(text, rows):
    """Compare one named field in matching set/get sections, with identical units."""
    if not re.search(r"一致|相同|对得上|矛盾|冲突|前后|读回|取值范围", text):
        return None
    terms = pp._terms(text)
    printed = {}
    for p in rows:
        scope = fold(p.row["scope"])
        action = _ACTION.search(scope)
        if not p.command or not action or _CONDITIONAL.search(scope):
            continue
        direction = "read" if action[1] in {"获取", "读取"} else "write"
        lines = fold(p.row["snippet"]).splitlines()
        for label, value in pairwise(lines):
            title = _FIELD_TITLE.match(label)
            timing = _TIMING.fullmatch(value.strip())
            if not title or title[1] not in terms or not timing or _EXAMPLE.search(label):
                continue
            ancestor = scope[: action.start()].rpartition("›")[0].strip()
            key = (ancestor, action[2], title[1], title[2], timing[1], timing[2], timing[4])
            pair = printed.setdefault(key, {})
            if direction in pair:
                return None
            pair[direction] = (p, (int(timing[3]), int(timing[5])))
    for pair in printed.values():
        if len(pair) != 2:
            continue
        (first, a), (second, b) = pair["write"], pair["read"]
        if a != b and first.command != second.command:
            return Notice(
                "conflict",
                "parameter_interval",
                "同一参数的设置和读回说明列出了不同的时间范围，请核对两节原文和实际固件。",
                (first, second),
            )
    return None


def reserved(row, addresses, question=""):
    """Only a register slot can be reserved. A data byte or bit name cannot establish this."""
    for clause in re.split(r"[。；;，,\n]", fold(row.row["snippet"])):
        if not _RESERVED.search(clause) or _EXAMPLE.search(clause) or _NOT_RESERVED.search(clause):
            continue
        if (
            question
            and (edition := set(_VERSION.findall(clause)))
            and edition != set(_VERSION.findall(question))
        ):
            continue
        if re.search(r"位|字节|bit|byte|掩码|数据值|取值|[a-z]flag|地址错误|错误码|返回码", clause):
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
        if pp._HEX_RANGE.search(key):
            if pp._contained(key, {int(t, 16) for t in addresses}, ()):
                return True
            continue
        if len(matches := _ADDRESS.findall(key)) == 1 and matches[0] in addresses:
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


def _hardware_limit(text, row, addresses):
    """Readback and capability limits have to be explicit in the matching line."""
    if (
        "固件版本" in text
        and not addresses
        and len(row.cells) == 2
        and row.cells[0] == "固件版本"
        and re.fullmatch(r"[—–-]\s*\(0x[\da-f]{2}\s*可读\)", row.cells[1])
    ):
        return Notice(
            "insufficient_evidence",
            "readback",
            "文档没有填写固定的固件版本号，列出的是读回版本的寄存器。",
            (row,),
        )
    for sentence in re.split(r"[。\n]", fold(row.row["snippet"])):
        # Do not detach a warning after a semicolon from its only address.
        # With two addresses each clause has to stand on its own.
        parts = re.split(r"[；;]", sentence) if len(set(_ADDRESS.findall(sentence))) > 1 else [sentence]
        for line in parts:
            if problem := _hardware_statement(text, line, addresses, row):
                return problem
    return None


def _hardware_statement(text, line, addresses, row):
    if _relevant(text, line, addresses):
        if (
            re.search(r"成功|没写|没有写|写进去|写入失败", text)
            and addresses
            and re.search(r"读回值不(?:能)?(?:作为|代表)成功", line)
        ):
            return Notice(
                "insufficient_evidence",
                "readback",
                "文档明确说明读回值不能证明写入是否成功，请按该操作的验证方式检查。",
                (row,),
            )
        if (
            re.search(r"按下|松开|按键极性", text)
            and re.search(r"按键极性.{0,10}(?:读取|实测)确认", line)
            and (not (buttons := pp.buttons(text)) or buttons <= pp.buttons(line))
        ):
            return Notice(
                "insufficient_evidence",
                "readback",
                "原文要求上电后确认按键极性，不能直接把读到的数值当作按下或松开。",
                (row,),
            )
        if (
            re.search(r"当前|此刻|现在|反推", text)
            and re.search(r"只表示.{0,50}初始化.{0,44}(?:不表示|可修改|不能)", line)
            and any("_" in t and t in pp._terms(line) for t in pp._terms(text))
        ):
            return Notice(
                "insufficient_evidence",
                "readback",
                "该标志只记录初始化，不能确定设备当前参数，请另外读回配置。",
                (row,),
            )
        if (
            ("寄存器" in text or "怎么写" in text)
            and (missing := re.search(r"寄存器不提供([\u3400-\u9fff]{2,10}?)设置", line))
            and missing[1] in text
        ):
            return Notice(
                "insufficient_evidence",
                "device_behavior",
                "原文明确说明寄存器不提供这项设置，请核对该版本的配置方式。",
                (row,),
            )
    return None


def review(text, rows, selected):
    """Resolve support and disagreement before the caller's limit is applied."""
    text = fold(text)
    if _EXAMPLE.search(text):
        return None
    primary = [p for p in selected if not _EXAMPLE.search(p.row["scope"])]
    if problem := (
        _order(text, primary)
        or _parameter(text, rows)
        or _access_sequence(text, rows)
        or _parameter_interval(text, rows)
        or protocol_checks.inspect(text, rows, primary)
    ):
        return problem
    addresses = set(_ADDRESS.findall(text))
    versions = set(_VERSION.findall(text))
    for row in primary:
        if problem := _hardware_limit(text, row, addresses):
            return problem
        if addresses and reserved(row, addresses, text):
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
            if re.search(r"固定|提前|保证|毫秒|延迟|一定|先后顺序", text) and re.search(
                r"以实际固件.{0,6}为准", line
            ):
                return Notice(
                    "insufficient_evidence",
                    "device_behavior",
                    "原文要求按实际固件行为核对，无法据此保证该时序。",
                    (row,),
                )
    return None
