"""Rank short excerpts from an authorized control protocol, including section context."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from . import knowledge, parsers, product_languages
from .parsers_facts import fold

_WORD = re.compile(r"at\+[a-z0-9_]+|0x[a-f0-9]+|[a-z][a-z0-9_]*|\d+(?:\.\d+)?|[\u3400-\u9fff]+")
_OCTETS = re.compile(r"\b[0-9a-f]{2}(?:[ \t]+[0-9a-f]{2}){2,}\b", re.ASCII)
_CHANNELS = re.compile(r"\b([rgb])\d*[,、/ ]+([rgb])\d*[,、/ ]+([rgb])\d*\b", re.ASCII)
_LAST = re.compile(r"末字节|最后(?:的|一)?(?:个)?字节|\blast byte\b", re.ASCII)
_SLOT = re.compile(r"(?:byte\s*\d+|字节\s*\d+)", re.ASCII)
_WIDTH = re.compile(r"\b(\d+)\s*(?:位|[- ]?bits?\b)", re.ASCII)
_LABEL = re.compile(r"[a-z]{2,8}[-_]?\d{2,5}[a-z]?")
_CMD = re.compile(r"\bcmd\s*[:=]?\s*(0x[\da-f]{1,8})\b", re.IGNORECASE | re.ASCII)
_FRAME = re.compile(r"^(?:response|request) frame\s*:", re.IGNORECASE | re.ASCII)
_FORMAT = re.compile(r"应答|请求|响应|回复|返回|\b(?:response|request)\b", re.IGNORECASE | re.ASCII)
_EXAMPLE = re.compile(
    r"示例|举例|例子|反例|错误用法|已废止|\b(?:example|sample|demo)s?\b", re.IGNORECASE | re.ASCII
)
_VALUE_SAMPLE = re.compile(r"(?:^|›\s*)(?:\d+(?:\.\d+)*[.、]?\s*)?示例$")
_CHAN_WORDS = re.compile(
    r"第([一二三四五六七八九十\d])路|(?:通道|马达|电机|motor|servo|out|ch|duty)\s*(\d{1,2})(?!\d)",
    re.ASCII,
)
_PIN_NAME = re.compile(r"\b(?:pin[_ ]?)?([a-z])(?:\b\s*脚|(?<=\w)_?引脚)|\bpin_([a-z])\b", re.ASCII)
_ORDINAL = "零一二三四五六七八九十"
_BUTTON = re.compile(r"\b(?:btn|button)\s*[-_ ]?\s*([a-z]|\d{1,2})\b|\b([a-z]|\d{1,2})\s*键", re.ASCII)


def buttons(text):
    return {x or y for x, y in _BUTTON.findall(text)}


def word_set(text):
    return frozenset(text.split())


_STOP = word_set(
    "一个 哪个 哪一 怎么 如何 多少 当前 时候 里的 设备 这个 那个 不能 可以 什么 哪些 一共 分别 是什么 "
    "是否 是不 这是 后面 支持 应该 只有 上面 里面 一下 那么 这一 有没有 如果 还是 协议 说明 使用 文档"
)
_COMMON = word_set(
    "0 1 00 01 02 03 指令 命令 控制 寄存 存器 模块 通信 主机 设备 读取 读出 写入 设置 配置 查询 获取 "
    "数据 操作 返回 发出 发送 模式 输出 参数 表示 长度 功能 接口 字节 说明 默认 地址 取值 范围 应答 "
    "状态 信号 通过 用于 从机 使能 方式 需要 i2c uart cmd id bit"
)
_GROUPS = (
    ("change", "修改", "更改", "改"),
    ("read", "读取", "读出", "获取", "读"),
    ("write", "写入", "设置", "写操作", "写"),
    ("response", "应答", "响应", "回复", "回包", "返回", "回一帧", "回应"),
    ("measurement", "测量", "测距"),
    ("range", "范围", "取值", "区间", "上下限", "满量程"),
    ("trigger", "触发", "启动", "开始"),
    ("interrupt", "irq", "中断"),
    ("servo", "舵机"),
    ("baud", "波特率"),
    ("length", "长度", "字节数"),
    ("byte", "字节"),
    ("channel", "通道"),
    ("status", "状态", "标志"),
    ("timer", "定时器"),
    ("single", "单路", "单个"),
    ("multiple", "多路", "多个", "全部", "所有", "各通道"),
    ("reset", "复位", "重置"),
    ("save", "保存", "存储", "掉电", "记住", "保留设置"),
    ("off", "关闭", "关掉", "禁用"),
    ("on", "开启", "打开", "使能"),
    ("address", "地址"),
    ("default", "默认", "出厂"),
    ("speed", "速度"),
    ("current", "电流"),
    ("led", "灯珠"),
    ("scroll", "滚动"),
    ("format", "格式"),
    ("mapping", "映射"),
    ("cmd", "命令码", "指令码"),
    ("command", "命令", "指令"),
    ("frame",),
    ("success", "成功"),
    ("failure", "失败"),
    ("custom", "自定义"),
    ("sleep", "休眠"),
    ("wake", "唤醒"),
    ("high", "高字节"),
    ("low", "低字节"),
    ("uart", "串口"),
    ("firmware", "固件"),
    ("version", "版本"),
    ("gpio", "引脚"),
    ("poll", "轮询"),
    ("color", "颜色", "色彩", "灯色"),
    ("rgb", "灯色", "红色", "蓝色", "绿色"),
    ("duty", "占空比"),
    ("enter", "回车"),
    ("return_value", "返回值"),
    ("brightness", "亮度"),
    ("mode", "模式"),
    ("limit", "限幅", "最大速度", "限速", "上限"),
    ("lock", "锁定"),
    ("press", "按下"),
    ("symbol", "符号"),
    ("pixel", "像素"),
    ("interval", "间隔"),
    ("event", "事件"),
    ("temperature", "温度", "温湿度"),
    ("host", "主机", "主控"),
    ("external", "外部", "主控"),
    ("internal", "内部", "另一个"),
    ("bps", "串口参数"),
    ("precondition", "否则", "必须先", "之前必须", "漏了", "少了哪"),
    ("frequency", "频率"),
    ("direction", "转向", "方向"),
    ("restart", "重启", "上电", "断电"),
    ("switch", "切换", "切回"),
    ("convert", "换算"),
    ("ma", "毫安"),
    ("us", "微秒"),
    ("formula", "千分比", "百分比", "计算公式"),
    ("time", "时间"),
    ("indicator", "指示灯", "灯闪"),
    ("flash_led", "闪烁", "怎么闪"),
    ("colororder", "颜色顺序", "顺序存储", "字节顺序"),
    ("error", "错误", "异常"),
    ("refresh", "刷新", "更新"),
)
_ALIASES = {part: "=" + group[0] for group in _GROUPS for part in group}
_PATTERNS = re.compile(
    "|".join(sorted((s for s in _ALIASES if not s.isascii()), key=len, reverse=True))
)


def _terms(text):
    text = fold(text).replace("‑", "-")
    tokens = {_ALIASES[w] for w in _PATTERNS.findall(text)}
    tokens.update("#btn" + b for b in buttons(text))
    if "主控" in text:
        tokens.add("=host")
    if "波特率" in text:
        tokens.add("=bps")
    if "温湿度" in text:
        tokens.add("温度")
    if re.search(r"\d+\s*(?:[km]?hz)\b", text, re.ASCII):
        tokens.add("=frequency")
    if re.search(r"一路.{1,24}另一路|分别设|独立设|各自设", text):
        tokens.add("=multiple")
    if "帧" in text:
        tokens.add("=frame")
    if "灯色" in text:
        tokens.add("=color")
    if "返回值" in text:
        tokens.add("返回值")
    if "等号" in text or re.search(r"[|]\s*\x60?=\x60?\s*[|]", text):
        tokens.add("=equals")
    if "p/i/d" in text:
        tokens.add("pid")
    for verb, target in re.findall(
        r"(读|写|设|查|取)(?:入|取|置|询)?\s*(?:\d+\s*[个路]?)?(像素|灯珠|通道|亮度|状态|速度|电流|温度|频率)",
        text,
    ):
        tokens.add("#" + verb + target)
    if "换算" in text or re.search(r"多少\s*(?:毫安|微秒)", text):
        tokens.add("=convert")
    if "%" in text or "‰" in text:
        tokens.add("=formula")
    for side in ("左", "右"):
        if re.search(rf"{side}(?:按?[键钮]|侧|边|还是|[?，,])", text):
            tokens.add(f"={side}")
    for ordinal, num in _CHAN_WORDS.findall(text):
        idx = _ORDINAL.index(ordinal) if ordinal and ordinal in _ORDINAL else int(ordinal or num)
        tokens.add(f"#channel{idx}")
    for key in _PIN_NAME.findall(text):
        tokens.add("#pin" + "".join(key))
    for prefix, lo, hi in _PINS.findall(text):
        if 0 <= int(hi) - int(lo) <= 64:
            tokens.update(prefix + str(n) for n in range(int(lo), int(hi) + 1))
    for order in _CHANNELS.findall(text):
        if len(set(order)) == 3:
            tokens.update({"=colororder", "=color", "#" + "".join(order)})
    tokens.update("@" + " ".join(s.split()) for s in _OCTETS.findall(text))
    tokens.update(w + "bit" for w in _WIDTH.findall(text))
    for word in _WORD.findall(text):
        if word.isascii():
            if word in _ALIASES:
                tokens.add(_ALIASES[word])
            if len(word) > 1 or word.isdigit():
                tokens.add(word)
            if "_" in word:
                tokens.update(w for w in word.split("_") if len(w) > 1)
        else:
            for i in range(len(word) - 1):
                tokens.add(word[i : i + 2])
    return tokens - _STOP


@dataclass
class Part:
    row: dict
    section: int
    group: int
    literal: frozenset[str]
    context: set[str]
    cells: tuple[str, ...]
    table: int
    last: bool
    command: str
    score: float = 0.0


@lru_cache(maxsize=8192)
def _literal(text):
    # Cache tokenization of a printed string, never caller queries, visibility
    # or query-dependent scores. A new revision is read on each request.
    return frozenset(_terms(text))


@lru_cache(maxsize=4096)
def _cells(text):
    return tuple(fold(c) for c in parsers._cells(text))


def _parts(db, asset, *, sample=""):
    # Only parser-verified headings and table boundaries on the same revision.
    sid = asset["asset_id"]
    summary = db.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=? AND length(text)<=262144",
        (sid, knowledge.PARSER_VERSION),
    ).fetchone()
    if not summary:
        return []
    code = {
        i
        for i, (raw, _, fenced) in enumerate(parsers.source_lines(summary[0].split("\n")), 1)
        if fenced or raw.startswith(("    ", "\t"))
    }
    heads = {
        n: (int(level[1:]), label, crumb)
        for n, level, label, crumb in db.execute(
            "SELECT line,source,label,breadcrumb FROM titles WHERE asset_id=? AND kind='section'",
            (sid,),
        )
    }
    tables = dict(db.execute("SELECT line,header_line FROM table_headers WHERE asset_id=?", (sid,)))
    dividers = list(product_languages.table_dividers(db, sid))
    if dividers:
        # Use the same header validity rule as an exact cell lookup.
        def uninterrupted(line, header):
            i = bisect_left(dividers, header + 2)
            return i == len(dividers) or dividers[i] > line + 1

        tables = {n: h for n, h in tables.items() if uninterrupted(n, h)}
    headers = set(tables.values())
    context = {}
    path = {}
    crumb = ""
    items = []
    for record in db.execute(
        """SELECT c.line_start,c.line_end,c.page,c.heading,c.snippet
           FROM chunks c
           WHERE c.asset_id=? ORDER BY c.line_start,c.id LIMIT 4097""",
        (sid,),
    ):
        row = dict(record)
        n = row["line_start"]
        literal = _literal(row["snippet"])
        if n in heads:
            level, label, crumb = heads[n]
            path = {i: p for i, p in path.items() if i < level}
            if level > 1:
                path[level] = (n, _literal(label), _CMD.findall(fold(label)))
        if _EXAMPLE.search(crumb) and not (
            sample
            and _VALUE_SAMPLE.search(crumb)
            and _EXAMPLE.findall(crumb) == ["示例"]
            and (
                n in headers
                or (n in tables and sample in literal and "返回值" in context.get(tables[n], ()))
            )
        ):
            continue
        command = next((v for v in reversed(path.values()) if v[2]), None)
        number = command[2][0] if command and len(command[2]) == 1 else ""
        # Some protocols print the actual wire response in a code block.
        # Only a labelled frame below a parsed command and relevant heading
        # can supply that context. Prose or fake headings in code never do.
        if not code.isdisjoint(range(n, row["line_end"] + 1)) and not (
            number and _FORMAT.search(row["heading"]) and _FRAME.match(row["snippet"])
        ):
            continue
        row["scope"] = crumb
        ids = [p[0] for p in path.values()]
        shell = set().union(*(p[1] for p in path.values()))
        if n in headers and n == row["line_end"]:
            context[n] = set(literal)
            # A short region label printed immediately above a table is
            # another retrieval cue. Never treat it as a confirmed heading.
            if items and 0 < n - items[-1].row["line_start"] <= 2:
                label = fold(items[-1].row["snippet"])
                for region in re.split(r"\s*/\s*", label):
                    if _LABEL.fullmatch(region):
                        context[n].add(region)
        header = tables.get(n, 0)
        cells = ()
        if header and n == row["line_end"]:
            shell.update(context.get(header, ()))
            cells = _cells(row["snippet"])
        items.append(
            Part(
                row,
                ids[-1] if ids else 0,
                command[0] if number else ids[min(1, len(ids) - 1)] if ids else 0,
                literal,
                shell,
                cells,
                header,
                bool(header and tables.get(n + 1) != header),
                number,
            )
        )
    return items if len(items) <= 4096 else []


def _strength(term):
    if term in _COMMON:
        return 0.40
    if term.startswith(("0x", "at+", "#")):
        return 2.8
    if term.startswith("@"):
        return 7.0
    if term in {"=enter", "=formula", "=equals", "=lock", "=flash_led"}:
        return 2.5
    if term in {"=bps", "=precondition"}:
        return 1.7
    if term.startswith("="):
        return 0.85
    if term.isdigit():
        return 0.35 if len(term) < 3 else 0.86
    if term.isascii():
        return 1.60
    return 1.0


_HEX_RANGE = re.compile(r"\b(0x[a-f\d]{1,8})\s*[-‐‑‒–—~至到]\s*(0x[a-f\d]{1,8})\b", re.ASCII)
_PINS = re.compile(r"\b(gpio|io|ch)(\d{1,3})\s*[-‐‑‒–—~至到]\s*(?:\1)?(\d{1,3})\b", re.ASCII)
_VALUE = r"(\d{1,9}(?:\.\d{1,6})?)"
_UNIT = r"(mV|V|mA|A|MHz|kHz|Hz|bps|mm|ms|μs|µs|us|s|℃|°C)"
_NUMBER = re.compile(r"(?<![\w.+\-])" + _VALUE + r"\s*" + _UNIT + r"\b", re.ASCII)
_INTERVAL = re.compile(
    r"(?<![\w.+\-])"
    + _VALUE
    + r"\s*"
    + _UNIT
    + r"?\s*[-‐‑‒–—~至到]\s*"
    + _VALUE
    + r"\s*"
    + _UNIT
    + r"\b",
    re.ASCII,
)


def _contained(snippet, hexes, values):
    # Evidence candidates only. Do not convert units or infer endpoint inclusion.
    if hexes:
        for lo, hi in _HEX_RANGE.findall(fold(snippet)):
            if any(int(lo, 16) <= n <= int(hi, 16) for n in hexes):
                return True
    if values:
        for lo, u, hi, v in _INTERVAL.findall(snippet):
            if (not u or u == v) and any(
                unit == v and float(lo) <= val <= float(hi) for val, unit in values
            ):
                return True
    return False


def _rank(items, text):
    values = [(float(num), u) for num, u in _NUMBER.findall(text)]
    text = fold(text)
    question = _terms(text)
    hexes = {int(word, 16) for word in question if word.startswith("0x") and len(word) <= 10}
    counts = Counter(term for item in items for term in question & item.literal)
    vocab = {term for item in items for term in (item.literal | item.context) & question}
    # A reserved slot can be printed only as an interval. Its interior
    # address has no literal token but still has exact numeric support.
    if not vocab and not hexes and not values:
        return []
    weight = {
        term: _strength(term) * (1 + math.log((len(items) + 2) / (counts[term] + 2))) for term in vocab
    }

    def total(words):
        return sum(weight[t] for t in sorted(words))

    def coverage(item):
        return (item.literal | item.context) & vocab

    endings = _LAST.search(text)
    bits = re.search(r"(?:[高低]?[一二两三四五六七八\d]位|哪[一几]位|(?:bit|位)[0-7])", text)
    addresses = {w for w in question if w.startswith("0x")}
    multi = len(addresses) > 1 and addresses <= {i.command for i in items}
    phrases = {
        " ".join(seg.split()) for seg in re.findall(r"[a-z][a-z0-9_]+(?: +[a-z0-9_]+)*", text, re.ASCII)
    }
    wants_code = bool({"=cmd", "=command", "寄存", "地址"} & question)
    at_commands = {s for s in question if s.startswith("at+")}
    linked = {
        part.section for part in items if part.section and not part.table and part.literal & at_commands
    }
    for item in items:
        primary = item.literal & vocab
        shell = (item.context & vocab) - primary
        item.score = total(primary) + total(shell) * 0.62
        snippet = item.row["snippet"]
        if wants_code and primary and any(t.startswith("0x") for t in item.literal):
            item.score *= 1.24
        # A payload range cannot corroborate a register lookup, even if
        # an error code in the same paragraph names its upper bound.
        interval_codes = (
            set()
            if "寄存" in question and re.search(r"数值为|掩码|错误码|地址错误|数据值", snippet)
            else hexes
        )
        if _contained(snippet, interval_codes, values):
            item.score += 22.0
        if item.cells:
            if {"=address", "=default"} <= primary and "=default" in _terms(item.cells[0]):
                item.score += 12.0
            if "=bps" in primary and "串口参数" in item.cells[0]:
                item.score += 12.0 if not re.search(r"初次|连接|主控", text) else 26.0
            if bits and re.fullmatch(r"bit\s*[0-7]", item.cells[0]):
                item.score += 8.0 if primary else 0
            if any(word in phrases and word not in _COMMON for word in item.cells[:2]):
                item.score += 10.0
            first = item.cells[0]
            if first in primary and first.startswith(("0x", "at+")):
                item.score += weight[first] * 0.9
            if first.isdigit() and first in primary and shell:
                item.score += 6.0
                if any(_LABEL.fullmatch(word) for word in shell):
                    item.score += 10.0
            if endings and item.last and _SLOT.fullmatch(first):
                item.score += 14.0
        if at_commands:
            if any(word.startswith("at+") for word in item.literal) and not at_commands & item.literal:
                item.score *= 0.35
            elif item.section in linked and not at_commands & primary:
                item.score *= 1.3
        if (
            multi
            and item.command in addresses
            and any(t.isascii() and t.isalpha() and len(t) > 2 and t not in _COMMON for t in primary)
        ):
            item.score *= 1.55
        if "=range" in primary and primary & {"=duty", "=speed", "=frequency", "=time", "=current"}:
            item.score *= 1.65
        if primary and any(w.startswith("#") and not w.isascii() for w in shell):
            item.score *= 1.65
        if primary & {"=us", "=ma"} and _INTERVAL.search(snippet):
            item.score *= 1.6
        if {"=multiple", "=frequency"} <= primary:
            item.score *= 2.0
        if {"=host", "=bps"} <= primary and re.search(r"初次|主控|连接|两种", text):
            item.score *= 2
        if (
            item.section == item.row["line_start"]
            and "cmd" not in item.literal
            and not any(t.startswith("0x") for t in item.literal)
        ):
            item.score *= 0.72
        if primary and any(
            _LABEL.fullmatch(s) and s in primary for s in re.split(r"\s*/\s*", fold(snippet))
        ):
            item.score += 14.0
    ordered = sorted((p for p in items if p.score), key=lambda p: -p.score)
    if not ordered:
        return []
    high = ordered[0].score
    chosen = []
    seen = set()

    def gain(item):
        delta = total(coverage(item) - seen) * 0.55
        if chosen and item.command:
            first = chosen[0]
            if (
                first.cells
                and first.cells[0] == item.command
                and "指令" in first.context
                and "=frame" in question
            ):
                delta += item.score * 0.6
        if (
            item.cells
            and bits
            and re.fullmatch(r"bit\s*[0-7]", item.cells[0])
            and any(p.table == item.table for p in chosen)
        ):
            delta += item.score * 0.5
        # A response code, corresponding parameter and exception often
        # occur under sibling headings in one command description.
        if (
            not item.table
            and item.group
            and any(
                part.group == item.group and not part.table and part.section != item.row["line_start"]
                for part in chosen[:2]
            )
        ):
            delta += item.score * 0.35
        return item.score + delta

    while ordered and len(chosen) < 12:
        best = max(ordered, key=gain)
        if best.score < high * 0.22:
            break
        chosen.append(best)
        ordered.remove(best)
        seen.update(coverage(best))
    return chosen


def render(db, asset, item):
    hit = knowledge._passage(asset, item.row, item.score, {})
    hit["review_required"] = True
    product_languages._table_context(db, hit)
    return hit
