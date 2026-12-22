"""Evidence-only routing for contextual questions about one published protocol."""

from __future__ import annotations

import re
from itertools import zip_longest

from . import catalog, command_tables, protocol_identity, protocol_review, protocols
from . import protocol_passages as pp
from .parsers_facts import fold

_FLAGS = re.ASCII | re.IGNORECASE
_SKIP = re.compile(
    r"产品页|英文|日文|说明书|手册|教程|脚本|下载|安装|附件|原图|源码|引脚定义|接线|链接|原理|购买|"
    r"开发板|套件清单|供电|订购|资料包|包装|产品(介绍|参数|规格)|目录|命令词|开发环境|测试(方法|标准|规范)|"
    r"接入指南|管理员|密钥|密码|代理|服务(?!器地址)|示例|\.md\b|\.pdf\b|"
    r"\b(?:micropython|arduino|idf|sdk|mcp|api|tutorial|example|sample|datasheet|download|python)\b",
    _FLAGS,
)
_CUE = re.compile(
    r"0x[\da-f]+|at\+|(?:读写|寄存器|时序|低字节|高字节|字节|帧|缓冲区?|应答|回包|串口|通信失败|"
    r"轮询|通讯失败|唤醒|休眠|清零|上报|位宽|中断|波特率|空字符|连续读|连读|按键状态|"
    r"限速|读到|读回|回读|掉电|断电|重启|占空比|切回|符号键|像素|滚动字幕|灯闪|双击间隔|软启停|"
    r"就读|状态回|回车|换行|转向|方向写|阈值|数据有效|有效标志|判断.{1,10}有效|默认地址|地址会|解码|"
    r"参数写|错误码|触发状态|(?:加热|通道).{0,15}数据|\b[0-9a-f]{2}\s+[0-9a-f]{2}\b|"
    r"(?:写到|写哪|写入|读哪|要读|要写|怎么读|怎么写|写.{0,12}=|参数表|最高位|最低位|长按|短按)|"
    r"校验|定时器|(?:修改|更改|保存|写入|改|配置|设置).{0,12}地址|[78]\s*位.{0,9}地址|"
    r"地址.{0,14}(?:保存|重启|改|配置|设置|写入)|数据格式|触发|返回|清除|触发标志|置\s*[01]|"
    r"偏移|除以|换算|生效|命令码|指令码|模式|灯效|指令|协议|(?:发|设置|查询|完整|输入|指定|配套).{0,12}命令|数据.{0,6}顺序|哪几位)|"
    r"\b(?:cmd|irq|gpio\d+|rgb\d+|uart\d+|adc|pwm|crc|tx|rx|i2c|baud|fifo|ready|btn|interrupt|response|register|"
    r"frame|payload|offset|opcode|byte|bytes|command|ack)\b",
    _FLAGS,
)
_NATURAL = re.compile(
    r"[?？,，。]|怎么|如何|多少|几个|什么|能否|何时|是否|怎样|哪[个几一条]|后面|分别|"
    r"有什么|哪些|哪个|只看|要不要|默认|怎样|读到|写入|设置|不能|可以|后又|重启|配置|"
    r"\b(?:how|which|when|what|does|should|after|before)\b",
    _FLAGS,
)
_SIMPLE = re.compile(
    r"(?:的?\s*(?:通信|控制)?协议\s*(?:的|中|里)?\s*)?(?:默认|出厂|设备|从机|通信)?\s*"
    r"(?:地址|波特率|寄存器地址(?:宽度)?|命令列表|帧格式|端口|接口|寄存器一览|协议)"
    r"(?:\s*(?:是多少|是什么|为多少|有哪些|有多少))?[?。]?",
    _FLAGS,
)
_TYPED = re.compile(
    r"(?:寄存器|指令|命令)\s*(?:[a-z][\w+.-]*|[“「])|\b(?:register|command)\s+[a-z]", _FLAGS
)
_DECLARATION = re.compile(
    r"^(?:请问|帮我|查找|的|控制|通信|通讯|协议|\s|\b(?:please|the|protocol)\b)*"
    r"(?:寄存器|指令|命令|\bregisters?\b|\bcommands?\b)(?!\s*0x)",
    _FLAGS,
)
_DISALLOW = re.compile(
    r"(?:^| )(?:(?:set|get|print|write)\s+|[a-z0-9_]+(?:表格?|组|章节?)(?:中|里))", _FLAGS
)
_MALFORMED = re.compile(r"(?:0x(?![\da-f]{1,8}(?![\w.+-]))|at\+(?![a-z][\w]*(?![\w.+-])))", _FLAGS)
_OBSERVED = re.compile(
    r"(?:读到|读出|读回|收到|返回|[两三四五六七八\d]+个?字节)\s*(?:的?值)?\s*(?:分别)?\s*(?:为|是|:)?\s*"
    r"(?P<value>(?:0x[\da-f]{2}(?:\s*[,、 ]\s*0x[\da-f]{2}){0,7}|[\da-f]{2}(?:\s+[\da-f]{2}){1,7}))"
    r"(?![\w.+-]|\s*(?:寄存器|地址|指令|命令))",
    _FLAGS,
)
_REPORT = re.compile(
    r"\b(0x[0-9a-f]{1,8})\s*(?:返回|读到|读出|读回)\s*(?:的?值)?\s*(?:为|是|:)?\s*"
    r"(0x[0-9a-f]{1,8}|\d{1,9})(?![\w.])",
    _FLAGS,
)
_WRITE_DATA = re.compile(
    r"写入?\s*(?:数值|数据|值)?\s*(0x[\da-f]{1,2})\s*(?:到|至|给)\s*(?:寄存器|地址)?\s*0x[\da-f]+\b",
    _FLAGS,
)
_CONNECTORS = pp.word_set(
    "i am a an the this it is does are to at what which when how can i should will of and or for if my after "
    "before from on in that than be do no yes mode as with use using send read write input output value data returns "
    "is set needs return get change does hard need turn address bit bits different have start stop protocol "
    "please each without more only firmware version configuration device default module old command register"
)


def _reported(text):
    if "固件" in text and (m := _REPORT.search(text)):
        return m[1], int(m[2], 16 if m[2].startswith("0x") else 10)


def possible(text):
    return bool(
        len(text) <= 512
        and _CUE.search(text)
        and _NATURAL.search(text)
        and not (
            _SKIP.search(text)
            or re.search(r"芯片.{0,5}型号|采用.*芯片|音频解码芯片", text)
            or protocols._OTHER.search(
                text.replace("服务器地址", "地址") if "AT+" in text.upper() else text
            )
        )
    )


def _specific(rest):
    text = fold(rest).strip()
    # A table cell query requires its selector and the printed header.
    # Contextual results cannot establish a cell, even on an empty match.
    if (
        protocols._request(text)
        and not re.search(
            r"上电|开机|电压|取值范围|可用范围|多路|实际|重启|保存|偏移|每路|写什么|改.{0,6}地址|改地址|"
            r"权限表|读.{0,2}改.{0,2}写|从机地址.{0,10}(?:变|独立|单独)",
            text,
        )
        and not _reported(text)
    ):
        return False
    if _SIMPLE.fullmatch(text) or _DISALLOW.search(text) or _MALFORMED.search(text):
        return False
    if _TYPED.search(text) or _DECLARATION.match(text):
        return False
    if len(set(command_tables._IDENTIFIER.findall(text))) > 1 and not re.search(
        r"还是|必须|是否.{0,14}或", text
    ):
        return False
    if text.isascii() and not re.search(
        r"0x|at\+|register|interrupt|byte|frame|after|before|when|\bif\b|cmd|opcode|payload", text
    ):
        return False
    return bool(_CUE.search(text) and len(text.strip("。? ")) >= 5)


_VERSION = re.compile(
    r"\bv?(\d+(?:\.\d+)*)\s*(?:版(?:本)?(?:的)?)?\s*固件|固件\s*(?:版本)?\s*v?(\d+(?:\.\d+)*)\b", _FLAGS
)
_PORT = re.compile(r"^(?:uart|spi|i2c)\d+$")
_WEAK = pp.word_set(
    "状态 数据 触发 中断 主机 设备 查询 清除 默认 控制 设置 返回 表示 模式 指令 协议 读到 低位 "
    "读取 条件 时序 取值 读出 选择 字节 写入 获取 回复 参数 回应 测量 开启 关闭 上电 需要 开机 "
    "修改 固件 启动 数值 说明 哪个 用于 命令 收到 串口 应答 态字 个字 的状 据会 回哪 会返 答数 字段 节数"
)


def _other_subject(terms, rows):
    """Require a named operation when the question includes a subject beyond the opcode."""
    content = {w for w in terms - pp._COMMON - _WEAK if not w.isascii() and not w.startswith("=")}
    content -= {"怎么", "后的", "当前", "的状", "固定", "多少", "周期"}
    return len(content) >= 3 and not any(content & row.literal for row in rows)


def _command_scope(rows, commands, text):
    """An AT parameter described exclusively in another command is not evidence."""
    own = [row for row in rows if row.literal & commands]
    if not own or not commands <= set().union(*(p.literal for p in own)):
        return []
    # A setting or time unit rejected in the exact lookup cannot be
    # supplied by another row mentioning the same transport.
    if checks := tuple(command_tables._qualifiers(text)):
        own = [p for p in own if all(pattern.search(p.row["snippet"]) for pattern in checks)]
        if not own:
            return []
    if "生效" in text and "服务器地址" in text and any("生效" in p.row["snippet"] for p in own):
        return own
    foreign = [
        p for p in rows if not p.literal & commands and any(w.startswith("at+") for w in p.literal)
    ]
    # A command's parameters may be expanded into region-specific
    # sub-tables below a reference in the same section.
    linked = {p.section for p in own if not p.table and p.section}
    labels = {t for t in pp._terms(text) if pp._LABEL.fullmatch(t)}
    if (
        not checks
        and labels
        and any(
            p.table and p.section in linked and p.cells and p.cells[0].isdigit() and p.context & labels
            for p in rows
        )
    ):
        return [p for p in rows if p.section in linked or p.literal & commands]
    for phrase in re.findall(r"[\u3400-\u9fff]{3,}", text):
        for i in range(len(phrase) - 2):
            word = phrase[i : i + 3]
            if any(p.table and word in p.row["snippet"] for p in foreign) and not any(
                word in p.row["snippet"] for p in own
            ):
                return []
    if checks:
        return own
    return [r for r in rows if not any(t.startswith("at+") for t in r.literal) or commands & r.literal]


def _anchors(rows, text):
    """Keep typed selectors bound to the cited source, without deriving field values."""
    text = fold(text)
    terms = pp._terms(text)
    codes = set(protocol_review._ADDRESS.findall(text))
    firmware = {a or b for a, b in _VERSION.findall(text)}
    ports = {s for s in terms if _PORT.fullmatch(s)}
    if firmware and not firmware <= {
        a or b for p in rows for a, b in _VERSION.findall(p.row["scope"] + " " + p.row["snippet"])
    }:
        return []
    if firmware:

        def applicable(p):
            for field in ("scope", "snippet"):
                mentioned = {a or b for a, b in _VERSION.findall(p.row[field])}
                if mentioned and mentioned.isdisjoint(firmware):
                    return False
            return True

        rows = [p for p in rows if applicable(p)]
    if "已废止" not in text:
        rows = [p for p in rows if "已废止" not in p.row["snippet"]]
    if ports:
        rows = [r for r in rows if ports & (r.literal | r.context)]
    if wanted := pp.buttons(text):
        keys = {"#btn" + name for name in wanted}
        rows = [r for r in rows if keys & (r.literal | r.context)]
    if commands := {w for w in terms if w.startswith("at+")}:
        rows = _command_scope(rows, commands, text)
    if protocols._DEFAULT.search(text) and not re.search(r"取值范围|可用范围", text) and not codes:
        return []
    if codes:
        reported = _reported(text)
        if reported:
            # A firmware note may state the default for a newly exposed
            # setting in that same note. Never infer one from another row.
            rows = [
                p
                for p in rows
                if not p.table
                and codes <= p.literal
                and any(
                    _reported(line) == reported and ("默认" not in text or "默认" in line)
                    for line in fold(p.row["snippet"]).splitlines()
                )
            ]
        reserved = [r for r in rows if protocol_review.reserved(r, codes, text)]
        if reserved and len(codes) == 1:
            return reserved
        if (
            not reported
            and protocols._DEFAULT.search(text)
            and not re.search(r"取值范围|可用范围", text)
        ):
            return []
        # A byte value is not an address interval. Never expand a value range
        # to supply a register that was absent from the text.
        if not codes <= set().union(*(p.literal for p in rows)):
            return []
        own = [p for p in rows if p.command in codes]
        if own:
            if pp._CMD.search(text) and _other_subject(terms, own):
                return []
            rows = [r for r in rows if not r.command or r.command in codes]
            if pp._CMD.search(text):
                rows = [r for r in rows if r.command in codes or (r.cells and r.cells[0] in codes)]
    if not rows:
        return []
    words = {w for w in terms if w.isascii() and (w[:1].isalpha() or w.startswith(("0x", "@")))}
    printed = set().union(*(p.literal for p in rows))
    if "回车" in text and "enter" in printed:
        words -= {"cr", "lf"}
    if words - printed - _CONNECTORS:
        return []
    shared = terms & printed - pp._COMMON - _WEAK
    if not (
        any(not w.startswith("=") and not w.isdigit() for w in shared)
        or {"=address", "=change"} <= shared
        or {"=rgb", "=mode"} <= shared
        or {"=write", "=byte", "控制"} <= (terms & printed)
        or {"=address", "=default"} <= (terms & printed)
        or {"i2c", "=read", "=status"} <= (terms & printed)
        or ("=direction" in shared and "时针" in text)
    ):
        return []
    return rows


def _observations(rest):
    """Separate captured payloads from selectors, only following an explicit read verb."""
    text = fold(rest)
    if _reported(text) and (report := _REPORT.search(text)):
        # Retain the exact observed number for comparison without adding
        # a second address selector for a hexadecimal payload.
        return rest[: report.start(2)] + str(_reported(text)[1]) + rest[report.end(2) :], ""
    if written := _WRITE_DATA.search(text):
        return rest[: written.start(1)] + " " + rest[written.end(1) :], ""
    if seen := _OBSERVED.search(text):
        if protocol_review._ADDRESS.search(text[: seen.start()]) or re.search(
            r"(?:从|来自)\s*(?:寄存器|地址)?\s*0x[\da-f]+\b", text[seen.end() :], re.ASCII
        ):
            # The preceding register, never a byte read from it, is the selector.
            return rest[: seen.start("value")] + " " + rest[seen.end("value") :], ""
        if protocol_review._ADDRESS.fullmatch(seen["value"]):
            return rest, seen["value"]
    return rest, ""


def _mode_definition(text, available, selected):
    """A named prerequisite may be enumerated only by the paired mode command."""
    if not re.search(r"(?:切到|切成|需要|换到|几号|哪个|哪种).{0,7}模式", text):
        return
    for index, p in enumerate(selected[:4]):
        if not p.command or "模式不匹配" not in p.row["snippet"]:
            continue
        name = re.search(r"需要(?:配置|设置)([\u3400-\u9fff]{2,12}模式)", p.row["snippet"])
        if not name:
            continue
        matches = []
        for target in available:
            if not target.command or target.command == p.command:
                continue
            if target.row["scope"].partition(" › ")[0] != p.row["scope"].partition(" › ")[0]:
                continue
            if not re.search(r"(?:设置|获取|读取).{0,15}模式", target.row["scope"]):
                continue
            if match := re.search(
                rf"^-\s*(\d+)\s*[:：]\s*{re.escape(name[1])}\s*$", target.row["snippet"], re.MULTILINE
            ):
                matches.append((match[1], target))
        if matches and len({v for v, _ in matches}) == 1:
            linked = matches[0][1]
            if linked not in selected:
                linked.score = p.score * 0.9
                selected.insert(index + 1, linked)
                del selected[12:]
        return


def subject(current, text):
    """Resolve the scope of a passage question before inspecting any protocol text."""
    target = protocol_identity.resolve(current, text)
    if not target or not _specific(target.rest) or len(target.assets) > 6:
        return None
    return target


def lookup(store, current, body):
    target = subject(current, body.q)
    if not target:
        return None
    filters = {**target.filters, **body.filters}
    if any(not catalog._equal(k, filters[k], v) for k, v in target.filters.items()):
        return None
    assets = catalog.filter_assets(list(target.assets), filters, False)
    if len(assets) != len(target.assets):
        return None
    groups = []
    problem = None
    rest, sample = _observations(target.rest)
    if re.search(r"切回|切换|切成", rest):
        # The requested destination is part of a mode-switching question.
        rest += "".join(" " + m[0] for m, _ in protocol_identity._buses(body.q) if not m["port"])
    with store.connect(index=True) as db:
        for asset in assets:
            available = pp._parts(db, asset, sample=sample)
            rows = available
            if sample and any(r.cells and r.cells[0] == sample and "返回值" in r.context for r in rows):
                rows = [r for r in rows if not protocol_review.reserved(r, {sample})]
            rows = _anchors(rows, rest)
            if not rows:
                continue
            selected = pp._rank(rows, rest)
            if codes := set(protocol_review._ADDRESS.findall(fold(rest))):
                # A label in a glossary or another table is weaker than an
                # exact register or the declared Cmd in the same ancestor.
                selected.sort(key=lambda r: not (r.literal & codes or r.command in codes))
                if not (_VERSION.search(rest) or pp._CMD.search(rest) or _PORT.search(rest)):
                    _mode_definition(rest, available, selected)
            if selected:
                if len(assets) == 1 and (problem := protocol_review.review(rest, rows, selected)):
                    must = list(problem.rows)
                    selected = must + [p for p in selected if p not in must]
                groups.append((asset, selected))
        if not groups:
            if _VERSION.search(target.rest) or re.search(r"\b0x|\bat\+|\bcmd\b", target.rest, _FLAGS):
                return {
                    "outcome": "insufficient_evidence",
                    "results": [],
                    "total": 0,
                    "resolved_filters": filters,
                }
            return None
        # Asset ids are local to a particular import. Keep the same protocol
        # order when replaying an authorized set in another instance.
        groups.sort(key=lambda g: (g[0].get("path", ""), g[0]["sha256"]))
        matches = [
            (a, p)
            for step in zip_longest(*(g[1] for g in groups))
            for (a, _), p in zip(groups, step, strict=True)
            if p is not None
        ]
        hits = [pp.render(db, a, p) for a, p in matches[: body.limit]]
    result = {
        "resolved_filters": filters,
        "results": hits,
        "total": len(matches),
        "outcome": "found",
        "protocol_review": "context",
    }
    if problem:
        result.update(
            outcome=problem.outcome, protocol_review=problem.reason, clarification=problem.detail
        )
    scoped = bool(target.title_product and not body.filters)
    compared = target.comparison and len(groups) == len(assets) and body.limit >= len(assets)
    if scoped:
        filters["product"] = target.title_product
    if target.clarify and problem and not scoped:
        result["clarification"] = "请先确认候选协议的型号和版本。" + result["clarification"]
    elif target.clarify and not (scoped or compared):
        result.update(
            outcome="ambiguous",
            clarification="请确认完整型号、硬件版本、芯片或总线。不同协议里的设置不能互用。",
        )
    return result
