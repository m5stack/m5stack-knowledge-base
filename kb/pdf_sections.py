"""Page-local PDF reading structure. All labels are anchored in the original text.

The ranges are inclusive, relative to the physical page and numbered from one.
They describe where to read, never replace the immutable extraction or citation.
"""

from __future__ import annotations

import re
import unicodedata

from .parsers import MAX_SNIPPET
from .titles import MAX_TITLE

# Prefer a conservative vocabulary to guessing from upper case alone: schematics
# and pin maps contain many standalone signal names and assembly annotations.
_MAJOR = re.compile(
    r"(?:general |functional |product )?description|overview|features|applications|"
    r"(?:functional |system )?block diagram|(?:pin|pad) (?:assignments?|descriptions?|functions?|configuration|layout)|"
    r"pinout|(?:absolute )?maximum ratings|recommended operating conditions|"
    r"(?:dc |ac |static |dynamic )?(?:electrical|optical|timing|switching) characteristics|"
    r"typical (?:application(?: circuit)?|performance characteristics)|application information|"
    r"(?:mechanical|package|outline) (?:dimensions?|information|drawing)|ordering information|"
    r"timing diagrams?|power (?:on|off) sequence|register (?:map|list|definitions?|descriptions?)|"
    r"(?:command|instruction) (?:set|table|descriptions?|list)|(?:revision|change) history|"
    r"(?:产品|功能|系统)?(?:概述|简介|特点|特性)|功能框图|引脚(?:功能|配置|说明|定义|描述)|"
    r"管脚(?:定义|说明)|电气(?:特性|参数)|绝对最大额定值|推荐工作条件|典型应用(?:电路)?|"
    r"(?:外形|机械|封装|结构)尺寸(?:图)?|(?:通信|通讯)协议|寄存器(?:列表|说明|定义|映射|描述)|"
    r"(?:命令|指令)(?:集|格式|列表|说明)|时序图|版本历史",
    re.IGNORECASE,
)
_MINOR = re.compile(
    r"power supply|(?:read|write|test|execution|set) command|examples?|syntax|"
    r"parameter descriptions?|response|return values?|(?:参数|命令|指令)说明|"
    r"(?:读取|设置|查询|测试|写入)命令|返回值|(?:使用|代码|命令)?示例|供电电源",
    re.IGNORECASE,
)
_NUMBERED = re.compile(
    r"(?:(?:chapter|section)\s+)?([0-9]{1,2}(?:\.[0-9]{1,2}){0,3})(?:[.)、]\s*|\s+|(?=[\u3400-\u9fff]))"
    r"([A-Za-z\u3400-\u9fff].*)",
    re.IGNORECASE,
)
_CHAPTER = re.compile(
    r"第[一二三四五六七八九十百零〇0-9]+([章节篇])\s*[:：]?\s*\S+|[一二三四五六七八九十]+、\s*\S+"
)
# Match entire titles only. Do not promote table rows, measurements, running
# page numbers or contents entries to sections.
_NOT_TITLE = re.compile(
    r"(?:\.\s*){3}|…|[|=;；。！？!?{}<>]|://|[.，,]$|^(?:page\s*\d|第\s*\d+\s*页)|"
    r"^\d+\s+of\s+\d+$|^\d+(?:\.\d+)?\s*(?:[fpnumkmgμ]?(?:[avwfs]|hz|Ω|ohm)|[cm]?m[23]?|°c|db)\b|"
    r"^\d+\s+(?:vcc|vdd|vss|gnd|gpio\d*|nc|scl|sda|rx[d]?|tx[d]?|[a-z0-9]+_\w+|[a-z]+\d+)\b",
    re.IGNORECASE,
)
_COMMAND = re.compile(r"AT[+^][A-Z][\w-]*(?:\s+[-–:]?\s*[A-Za-z\u3400-\u9fff].*)?", re.IGNORECASE)
_REGISTER = re.compile(
    r"(?:[A-Z][A-Z0-9_]{1,31}\s+)?(?:Register|寄存器)\s*0x[\da-fA-F]{1,4}(?:\s+.+)?|"
    r"[A-Z][A-Z0-9_]{1,31}\s*\(0x[\da-fA-F]{1,4}\)"
)
_CAPTION = re.compile(
    r"^(fig(?:ure)?\.?|图|table|表)\s*\d+(?:[.\-–]\d+)*(?:[.:：、 ]|(?=[\u3400-\u9fff])|$)",
    re.IGNORECASE,
)
_COMMAND_LINE = re.compile(r"^AT[+^][\w-]+[?=]")
_CODE = re.compile(
    r"^(?:\+[A-Z0-9_]+:|#(?:define|include)\b|(?:def|import|class|void|u?int(?:8|16|32|64)?"
    r"(?:_t)?|float|char|return|static|unsigned)\s+|from \w+ import |(?:for|while|if)\s*\(|"
    r"//|[{}]|\w+\s*\([^)]*\)\s*[{;]|\w+\s*=\s*\w+.*;)"
)
_COLUMN = re.compile(
    r"\b(?:pin|pad|no|name|parameter|symbol|type|i/o|description|function|value|unit|"
    r"min|typ|max|condition|address|register|offset|field|bit|access|reset|default|r/w|"
    r"command|response|syntax|range|number|test|item|code|mode|data|direction|label|location)s?\b|"
    r"引脚|管脚|序号|编号|名称|信号|符号|类型|描述|功能|说明|参数|单位|条件|"
    r"最小值?|最大值?|典型值?|默认值?|复位值?|寄存器|地址|偏移|位域?|读写|权限|命令|响应",
    re.IGNORECASE,
)
_ROW = re.compile(r"^(?:[|+\-~]?\d|[A-Z][A-Z0-9_/.-]*\b|[|—-])|\||\t|\s{2,}")
_NOTE = re.compile(r"^(?:notes?\b|注(?:意|释)?[:：]|说明[:：]|备注[:：])", re.IGNORECASE)
_HAN_GAP = re.compile(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])")


def _key(text):
    return _HAN_GAP.sub("", " ".join(unicodedata.normalize("NFKC", text).split()))


def _anchors(lines, hints):
    """Require an unambiguous whole-line match on this page, including wrapped titles."""
    if not isinstance(hints, list) or not hints:
        return {}
    levels = {}
    for hint in hints[:256]:
        if not isinstance(hint, dict):
            continue
        text, level = hint.get("text"), hint.get("level")
        if isinstance(text, str) and len(text) <= 256 and type(level) is int and 1 <= level <= 4:
            levels.setdefault(_key(text), set()).add(level)
    matches = {}
    for i, line in enumerate(lines):
        if not line or len(line) > MAX_TITLE:
            continue
        for width in (1, 2):
            if width == 2 and (
                i + 1 == len(lines) or not lines[i + 1] or len(lines[i + 1]) > MAX_TITLE
            ):
                continue
            key = _key(" ".join(lines[i : i + width]))
            if key in levels and len(levels[key]) == 1:
                matches[key] = None if key in matches else (i, width, next(iter(levels[key])))
    result = {}
    for match in matches.values():
        if match:
            pos, width, level = match
            result[pos] = min(result.get(pos, (width, level)), (width, level))
    return result


def _title(text, suggested):
    if not 2 <= len(text) <= MAX_TITLE or not any(c.isalpha() for c in text) or _NOT_TITLE.search(text):
        return None
    key = text.rstrip(":：")
    if number := _NUMBERED.fullmatch(key):
        path = tuple(number[1].split("."))
        # Bare value/description pairs (0 Disabled, 1 Enabled) and pin
        # lists are common. A single unpunctuated number needs other evidence.
        if (
            not suggested
            and len(path) == 1
            and re.match(r"^\d+\s", key)
            and not (_MAJOR.fullmatch(number[2]) or _MINOR.fullmatch(number[2]))
        ):
            return None
        if re.search(r"\s\d{3,4}$", number[2]) and not suggested:
            return None
        return len(path), path
    if chapter := _CHAPTER.match(key):
        return (2 if chapter[1] == "节" else 1), ()
    if suggested:
        return suggested, ()
    if _MAJOR.fullmatch(key):
        return 1, ()
    if _COMMAND.fullmatch(key) or _REGISTER.fullmatch(key):
        return 2, ()
    if _MINOR.fullmatch(key):
        return 3, ()
    return None


def _header(lines, i):
    """Recognize column labels, even when extraction prints each cell on its own line."""
    if len(lines[i]) > MAX_TITLE or _MAJOR.fullmatch(lines[i]) or _MINOR.fullmatch(lines[i]):
        return 0
    labels = set()
    size = 0
    width = 0
    for j in range(i, min(i + 8, len(lines))):
        s = lines[j]
        size += len(s) + 1
        if not s or size > MAX_TITLE:
            break
        names = _COLUMN.findall(s)
        if not names:
            break
        if _COLUMN.sub("", s.replace("(s)", "")).strip(" .:：#\t|/-()（）"):
            break
        labels.update(name.casefold() for name in names)
        if len(labels) >= 3 or (
            j == i
            and len(labels) >= 2
            and not re.fullmatch(r"(?:pin|pad)\s+(?:no\.?|number)", s, re.IGNORECASE)
        ):
            width = j - i + 1
    return width


def _ambiguous_row(key, header, heading):
    """Do not interpret a row index or a command name in a table as a section."""
    if not header:
        return False
    if _COMMAND.fullmatch(key):
        return bool(re.search(r"command|命令|指令", header, re.IGNORECASE))
    depth, path = heading
    if depth != 1 or not path:
        return False
    number = _NUMBERED.fullmatch(key.rstrip(":："))
    return number and key[0].isdigit() and not _MAJOR.fullmatch(number[2])


def _breadcrumb(stack):
    labels = []
    for _, _, text in reversed(stack):
        if len(" › ".join([text, *labels])) > MAX_TITLE:
            break
        labels.insert(0, text)
    return " › ".join(labels)


def segment(pages: list[str], hints: dict[int, list[dict]] | None = None) -> list[dict]:
    """Produce ordered, non-overlapping ranges. Single long lines remain whole."""
    output = []
    for page, body in enumerate(pages, 1):
        lines = [s.strip() for s in body.split("\n")]
        anchors = _anchors(lines, hints.get(page) if isinstance(hints, dict) else None)
        stack = []
        header = caption = ""
        i = 0
        current = None
        length = 0
        while i < len(lines):
            line = lines[i]
            if not line:
                current = None
                header = caption = ""
                i += 1
                continue
            width = 1
            kind = "paragraph"
            label = _breadcrumb(stack)
            split = False
            span, level = anchors.get(i, (1, None))
            text = " ".join(lines[i : i + span])
            key = _key(text) if len(text) <= MAX_TITLE else ""
            if (cap := _CAPTION.match(line)) and not re.search(r"(?:\.\s*){3}|…", line):
                header = ""
                split = True
                if cap[1].lower() in ("table", "表"):
                    kind = "table"
                    caption = line if len(line) <= MAX_TITLE else ""
                else:
                    kind = "figure"
                    caption = ""
            elif cols := _header(lines, i):
                width = cols
                header = " ".join(lines[i : i + cols])
                kind = "table"
                split = True
            elif _COMMAND_LINE.match(line):
                header = caption = ""
                kind = "code"
                split = True
            elif _CODE.match(line) or (
                current
                and current["kind"] == "code"
                and (line in ("OK", "ERROR") or line.endswith((";", "}")))
            ):
                header = caption = ""
                kind = "code"
            elif (heading := _title(key, level)) and (
                level or not _ambiguous_row(key, header, heading)
            ):
                width = span
                depth, path = heading
                while stack and (
                    stack[-1][0] >= depth
                    or (path and stack[-1][1] and path[: stack[-1][0]] != stack[-1][1])
                ):
                    stack.pop()
                stack.append((depth, path, text))
                label = _breadcrumb(stack)
                split = True
                header = caption = ""
            elif (
                header
                and not _NOTE.match(line)
                and (_ROW.search(line) or (len(line) < 48 and not line.endswith((".", "。"))))
            ):
                kind = "table"
            else:
                header = caption = ""
            if kind == "table" and caption:
                label = _breadcrumb([*stack, (4, (), caption)])
            size = sum(len(s) for s in lines[i : i + width]) + width - 1
            if split or not current or current["kind"] != kind or length + size + 1 > MAX_SNIPPET:
                current = {
                    "page": page,
                    "first": i + 1,
                    "last": i + width,
                    "heading": label,
                    "kind": kind,
                    "header": header,
                }
                output.append(current)
                length = size
            else:
                current["last"] = i + width
                length += size + 1
            i += width
    return output
