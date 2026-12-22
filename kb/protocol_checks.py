"""Check selected protocol statements against comparable declarations in one revision."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import protocol_passages as pp
from .parsers_facts import fold

_FLAGS = re.ASCII | re.IGNORECASE
_RANGE = re.compile(r"^0x[\da-f]{1,8}$", _FLAGS)
_SENSOR = re.compile(r"^(?:获取|读取)\s*([a-z][a-z\d_-]*\d)\s*(?:测量)?温(?:湿)?度(?:$|、)", _FLAGS)
_PID = re.compile(r"\b[\da-f]{2}\s+[\da-f]{2}\b", _FLAGS)
_COUNT = re.compile(r"的前\s*(\d{1,6})\s*字节(?:[;。]|$)")
_REASON = re.compile(r"(?:error:)?(error\s+[a-z]+(?:\s+[a-z]+)*)", _FLAGS)
_CLEAR = re.compile(r"向\s*([a-z]\w{1,39})\s*写\s*0\s*(?:可|会)[^;。]{0,26}?释放中断", _FLAGS)
_REQUIRE = re.compile(r"必须向\s*([a-z]\w{1,39})\s*写\s*0\s*才会释放", _FLAGS)
_CONDITION = re.compile(
    r"版本|模式|固件|设备\d|通道\s*\d|仅当|仅限|如果|示例|举例|假设|旧版|错误用法|例外|废止"
)


@dataclass(frozen=True)
class Notice:
    outcome: str
    reason: str
    detail: str
    rows: tuple


def _columns(rows):
    # Use parser-verified paired cells only. No columns guessed from position
    # across different header schemas or separate sections.
    headers = {}
    for p in rows:
        if p.table:
            continue
        if p.row["snippet"].startswith("|"):
            headers[p.row["line_start"]] = pp._cells(p.row["snippet"])
    return [
        (p, headers[p.table]) for p in rows if p.cells and len(p.cells) == len(headers.get(p.table, ()))
    ]


def _length(text, columns, selected):
    for p, header in columns:
        if (
            p not in selected
            or header != ("地址", "名称", "长度", "权限", "说明")
            or _CONDITION.search(p.row["scope"] + p.cells[-1])
            or not re.fullmatch(r"\d{1,6}", p.cells[2])
        ):
            continue
        span = pp._HEX_RANGE.fullmatch(p.cells[0])
        note = _COUNT.search(p.cells[-1])
        if not (span and note and all(a in pp._terms(text) for a in span.groups())):
            continue
        length = int(p.cells[2])
        if int(span[2], 16) - int(span[1], 16) + 1 == length and length != int(note[1]):
            return Notice(
                "conflict",
                "column_length",
                "该行长度列与地址范围一致，说明中写的字节数却不同。请核对数据跨越的地址和实际实现。",
                (p,),
            )
    return None


def _repeated_code(text, columns):
    for code in _PID.findall(text):
        duplicate = [
            p
            for p, h in columns
            if h == ("描述", "pid/fid", "值")
            and p.cells[1] == " ".join(code.split())
            and not _CONDITION.search(p.row["scope"])
        ]
        if len(duplicate) != 2:
            continue
        a, b = duplicate
        if (
            a.cells[0] == b.cells[0]
            or a.cells[2] == b.cells[2]
            or a.row["scope"].partition(" › ")[0] != b.row["scope"].partition(" › ")[0]
        ):
            continue
        if all(
            any(word in text and len(word) >= 2 for word in pp._terms(p.cells[0])) for p in duplicate
        ):
            return Notice(
                "conflict",
                "parameter_code",
                "不同小节把同一组 PID/FID 分配给两项功能，取值说明也不同。请核对命令类别、设备版本与厂商说明。",
                (a, b),
            )
    return None


def _error(text, columns):
    keys = {}
    for p, h in columns:
        if h != ("返回", "含义") or _CONDITION.search(p.row["scope"]):
            continue
        if (m := _REASON.fullmatch(p.cells[0])) and re.search(
            rf"\b{re.escape(m[1])}\b(?!\s+[a-z])", text, _FLAGS
        ):
            keys.setdefault((p.table, p.cells[0]), {})[p.cells[1]] = p
    for meanings in keys.values():
        if len(meanings) > 1:
            return Notice(
                "insufficient_evidence",
                "return_code",
                "同一表格为该返回码列出多种原因，不能单凭它确定哪一种。请核对命令参数和原始回包。",
                tuple(meanings.values())[:5],
            )
    return None


def _sources(text, columns):
    if not ("温度" in text and "命令" in text) or re.search(
        r"采样率|阈值|告警|气压|湿度|海拔|0x|\b[a-z]+\d+", text, _FLAGS
    ):
        return None
    groups = {}
    for p, h in columns:
        if h[:2] != ("cmd", "指令名称") or not _RANGE.fullmatch(p.cells[0]):
            continue
        if (match := _SENSOR.match(p.cells[1])) and any("temp_low" in s for s in p.cells[2:]):
            groups.setdefault(p.table, {})[match[1]] = p
    for group in groups.values():
        if len(group) > 1 and len({p.cells[0] for p in group.values()}) > 1:
            return Notice(
                "ambiguous",
                "context",
                "同一协议有多个传感器可以返回温度，请先选择传感器，再按对应命令读取。",
                tuple(group.values())[:5],
            )
    return None


def _unmapped(text, rows, columns):
    direction = bool(re.search(r"(?:顺|逆)时针", text))
    valid = "有效" in text and "标志" in text and re.search(r"等于|必须|取值|置[为成]?", text)
    if not (direction or valid):
        return None
    joined = "\n".join(p.row["snippet"] for p in rows)
    if direction and not re.search(r"时针|\b(?:cw|ccw)\b", joined, _FLAGS):
        for p, h in columns:
            if "direction" in p.cells and "转向" in p.cells[-1] and "0/1" in p.cells[-1]:
                return Notice(
                    "insufficient_evidence",
                    "value_mapping",
                    "原文给出了转向取值，所引说明没有说明哪个值对应顺时针。请核对方向定义。",
                    (p,),
                )
    if valid:
        for p, h in columns:
            if len(p.cells) != 3 or p.cells[1:] != ("data_valid", "数据有效标志"):
                continue
            mentions = [part for part in rows if part != p and "有效标志" in part.row["snippet"]]
            if not mentions or any(
                re.search(r"(?:有效标志|data_valid).{0,15}(?:[01]|非零|true|false)", line, _FLAGS)
                for line in joined.splitlines()
            ):
                continue
            return Notice(
                "insufficient_evidence",
                "value_mapping",
                "原文标出了数据有效位，所引行没有给出有效值的编码。请核对实际报文定义。",
                (p, mentions[0]),
            )
    return None


def _interrupt(text, rows):
    names = set(re.findall(r"\b[a-z]\w*_\w+\b", text, _FLAGS))
    if len(names) != 2:
        return None
    for p in rows:
        if _CONDITION.search(p.row["scope"]):
            continue
        for line in fold(p.row["snippet"]).splitlines():
            if names != set(_CLEAR.findall(line)):
                continue
            for other in rows:
                if _CONDITION.search(other.row["scope"]):
                    continue
                for note in fold(other.row["snippet"]).splitlines():
                    need = _REQUIRE.search(note)
                    if "int" in note and need and need[1] in names and not _CONDITION.search(note):
                        return Notice(
                            "conflict",
                            "release_condition",
                            "同一协议一处列出两种释放中断的方法，另一处把其中一种写成必要条件。请核对原文和固件。",
                            (p, other),
                        )
    return None


def inspect(text, rows, selected):
    if "保存" in text and "亮度" in text and not re.search(r"rgb|指示灯|\bled\b|背光", text, _FLAGS):
        for p in selected:
            if not p.cells or p.cells[0] not in text or not _RANGE.fullmatch(p.cells[0]):
                continue
            options = re.findall(r"写\s*(\d+)\s*保存\s*(led|rgb)\b", fold(p.row["snippet"]), _FLAGS)
            if len({v for v, _ in options}) > 1 and len({name for _, name in options}) > 1:
                return Notice(
                    "ambiguous",
                    "context",
                    "同一地址可分别保存指示灯和 RGB 配置。请先确认要保存哪种灯的亮度。",
                    (p,),
                )
    if "中断" in text and "释放" in text:
        return _interrupt(text, rows)
    if not (re.search(r"字节|error |时针|有效|温度", text, _FLAGS) or _PID.search(text)):
        return None
    columns = _columns(rows)
    return (
        ("字节" in text and _length(text, columns, selected))
        or _repeated_code(text, columns)
        or ("error " in text and _error(text, columns))
        or _sources(text, columns)
        or _unmapped(text, rows, columns)
    )
