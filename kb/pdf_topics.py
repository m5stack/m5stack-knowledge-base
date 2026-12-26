"""Conservative subject lookup on already identified technical PDFs.

This is a passage locator, never a source of values. Only words in an
authorized physical page can support it. Model, command and register names
are required verbatim. Quoted phrases and numbered pages bypass it entirely.
"""

from __future__ import annotations

import re

from . import pdf_query

# Ordinary technical vocabulary. These are retrieval cues, not assertions
# about which part or signal a particular product uses.
_LABELS = (
    ("电压", "voltage"),
    ("电流", "current"),
    ("供电", "电源", "power"),
    ("温度", "temperature"),
    ("输出", "output"),
    ("稳压器", "调节器", "regulator"),
    ("功耗", "power consumption"),
    ("低功耗", "low power"),
    ("时钟", "clock"),
    ("频率", "frequency"),
    ("时序", "timing"),
    ("上电", "power on"),
    ("断电", "power off"),
    ("复位", "reset"),
    ("地址", "address"),
    ("寄存器", "register"),
    ("校验和", "checksum"),
    ("函数", "function", "return", "void", "def"),
    ("中断", "interrupt"),
    ("波特率", "baud rate"),
    ("校准", "calibration"),
    ("引脚", "管脚", "pin"),
    ("封装", "package"),
    ("接地", "gnd", "ground"),
    ("亮度", "brightness"),
    ("颜色", "color", "colour"),
    ("指示灯", "led"),
    ("红色", "red"),
    ("蓝色", "blue"),
    ("绿色", "green"),
    ("看门狗", "watchdog", "wdt"),
    ("按键", "button", "key"),
    ("麦克风", "mic", "microphone"),
    ("扬声器", "speaker", "spk"),
    ("音频", "audio"),
    ("天线", "antenna"),
    ("风扇", "fan", "fans"),
    ("心跳", "heartbeat", "heart beat", "heartbeats"),
    ("应答", "响应", "ack", "acknowledgement", "acknowledgment"),
    ("闪存", "flash"),
    ("惯性传感器", "惯性测量单元", "imu"),
    ("尺寸", "外形图", "dimension", "dimensions", "dimensional", "size"),
    ("冷启动", "cold start"),
    ("热启动", "hot start"),
    ("卫星导航", "gnss"),
    ("启动", "start"),
    ("接收", "receive"),
    ("连接", "connect", "connection"),
    ("串口", "uart", "serial"),
    ("读操作", "read", "reads", "reading"),
    ("写操作", "write", "writes", "writing"),
    ("擦除", "erase", "erasing"),
    ("命令", "指令", "command", "commands"),
    ("语法", "格式", "syntax", "format"),
    ("切换", "switching", "switches", "changing"),
    ("状态", "status"),
    ("传感器", "sensor", "sensors"),
)
_CONTEXT = re.compile(
    r"如何|怎样|怎么|是否|什么|哪个|哪条|需要|能不能|多少个?|用来|用哪|我想|"
    r"应该|确认|介绍|给出|专门|支持|具体|讲解|查找|提供|实现|相关|"
    r"操作|说明|手册|使用|这个|下面|通过|分别|参数|例子|示例|曲线|方法|格式|用哪条|"
    r"语言|应用|执行|语法|对应|两个|部分|电路|图纸|信号|芯片|元件|功能"
)
_GENERIC = re.compile(
    r"plots?|figures?|examples?|covers?|graphs?|curves?|details?|vs|versus|options?|after|"
    r"commands?|steps?|configure|functions?|application|notes?|frame|description|"
    r"table|code|syntax|pins?|to|from|exactly|form|format|limits?|diagram|section|sample"
)
_FORMS = {
    "reads": ("read", "reads", "reading"),
    "writes": ("write", "writes", "writing"),
    "writing": ("write", "writes", "writing"),
    "erasing": ("erase", "erases", "erasing"),
}
_CONTEXT_ONLY = re.compile(
    r"芯片|示例|例子|指令|语法|命令|控制|曲线|电路|接口|信号|引脚|数字|尺寸|年版|"
    r"封装|机械|设置|参数|按键|天线|定义|位号|框图|启动|固件|对应|设备|开始|名称|实现|语言"
)
CONTENTS = re.compile(
    r"\.{5,}|…{3,}|(?:^|\n)\s*(?:目录|(?:table of )?contents)\b|(?:\. ){5,}\.?\s*\d+\b",
    re.IGNORECASE,
)
_INTRO = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:产品概述|产品介绍|简介|概览|overview\b|"
    r"introduction\b|features\b|general description\b)",
    re.IGNORECASE,
)
_PLOT = re.compile(r"曲线|关系图|随.{1,16}变化|\b(?:plots?|graphs?|curves?|versus|vs)\b", re.ASCII)
_CAPTION = re.compile(
    r"\b(?:vs\.\s*|(?:vs|versus)\s+)\w|随.{1,16}变化|关系曲线|曲线图|特性曲线",
    re.IGNORECASE | re.ASCII,
)
_FIGURE = re.compile(
    r"图\s*\d|\bfig(?:ure)?\.?\s*\d|\btypical (?:performance )?characteristics\b|"
    r"典型特性|[（(]\s*(?:℃|°\s*[cf])\s*[）)]",
    re.IGNORECASE | re.ASCII,
)
_DRAWING = re.compile(
    r"外形尺寸|尺寸图|机械尺寸|\b(?:outline|overall|mechanical|package)\s+dimensions?\b|"
    r"\bdimensional drawing\b",
    re.IGNORECASE | re.ASCII,
)
# A numbered, standalone outline drawing can name its component on the
# specification sheet. A mention of another part's dimensions cannot.
_OUTLINE = (
    r"(?:^|(?<![a-z0-9])\d+(?:\.\d+)*[.)]\s*)"
    r"(?:外观尺寸图|外形尺寸图|outline dimensions?\b)"
)
_FRAME = re.compile(
    r"0x[a-f0-9]{2}\b|\b(?:[0-9a-f]{2}[ \t]+){3,}[0-9a-f]{2}\b|帧格式|命令格式|指令格式|报文格式",
    re.IGNORECASE | re.ASCII,
)


_FIG_PREFIX = r"(?:(?<![a-z0-9_])fig(?:ure)?\.?|图|圖)\s*#?\s*"
_FIG_SUFFIX = r"(?![a-z0-9_+]|[.-][a-z0-9])"
_FIG_LABEL = re.compile(_FIG_PREFIX + r"(\d{1,6}(?:[.-]\d{1,6}){0,2})" + _FIG_SUFFIX, re.ASCII)
_PARAMETERS = re.compile(r"(单个|多个)参数(?:的)?(写入|读取)|(写入|读取)(单个|多个)参数")


def figure_labels(text):
    """A figure label is one operand, never 'Figure 8' plus an unrelated '3'."""
    numbers = dict.fromkeys(_FIG_LABEL.findall(text))
    labels = tuple(re.compile(_FIG_PREFIX + re.escape(n) + _FIG_SUFFIX, re.ASCII) for n in numbers)
    postings = " ".join(f"figure {n} fig{n} figure{n}" for n in numbers)
    return _FIG_LABEL.sub(" ", text), labels, postings


def parameter_commands(terms):
    """A bus name and two different parameter commands cannot satisfy one requested operation."""
    for count, action, verb, quantity in _PARAMETERS.findall("".join(terms)):
        noun, operation = (count or quantity) + "参数", action or verb
        yield re.compile(f"{noun}的?{operation}|{operation}{noun}")


def outline_request(terms):
    query = " ".join(terms)
    return "风扇" in query and "尺寸" in query


def standalone(snippet):
    return re.search(_OUTLINE, pdf_query.normalized(snippet), re.ASCII)


def priority(terms, figures=(), *, explain=False):
    """Prefer a relevant caption or protocol definition over a list of titles.

    This is a tie breaker for supported evidence only. Neither a figure number
    nor a heading can make a passage qualify in the first place.
    """
    query = " ".join(terms)
    plot = _PLOT.search(query)
    drawing = "尺寸" in query or "dimensions" in terms
    packet = "心跳" in query or "ack" in terms
    captions = [
        re.compile(r"^[ \t]*" + f.pattern, re.IGNORECASE | re.MULTILINE | re.ASCII) for f in figures
    ]

    prose = (
        [
            re.compile(
                f.pattern + r"\s+(?:is|shows|illustrates|describes|depicts)\b", re.IGNORECASE | re.ASCII
            )
            for f in figures
        ]
        if explain
        else []
    )

    def order(row):
        raw = row["snippet"]
        detail = 0
        if captions:
            detail += 4 * any(c.search(raw) for c in captions)
            detail += 5 * any(p.search(raw) for p in prose)
        if plot:
            detail += 2 * bool(_CAPTION.search(raw)) + bool(_FIGURE.search(raw))
        if drawing:
            detail += 2 * bool(_DRAWING.search(raw)) + 2 * bool(standalone(raw))
        if packet:
            detail += bool(_FRAME.search(raw))
        return bool(CONTENTS.search(raw)), -detail, bool(_INTRO.search(raw))

    return order


# A port number may be printed as part of a conventional signal name.
# Only use an expansion when the question itself also names that signal.
_SIGNALS = {
    "供电": "pwr",
    "电源": "pwr",
    "数据": "data",
    "时钟": "clk",
    "发送": "tx",
    "接收": "rx",
    "复位": "rst",
    "使能": "en",
}
_ACTION = re.compile(r"^(?:设置|调整|控制|获取|更改|配置|修改|切换|调|用)")
_IDENTIFIER = re.compile(r"[0-9_+.-]")
_HAN = re.compile(r"[\u3400-\u9fff]")


class Topics:
    """Accumulate bounded evidence for one query in one snapshot."""

    def __init__(self, terms, clauses=(), figures=()):
        required = {}
        hints = {}
        extras = []
        self.substance = False
        self.priority = priority(terms, figures)
        labels = (*figures, *parameter_commands(terms))
        self.label_mask = (1 << len(labels)) - 1
        self.outline = outline_request(terms)
        query = " ".join(terms)
        self.descriptor = None
        self.identified = set()
        for index, term in enumerate(terms):
            if term.isascii():
                following = terms[index + 1] if index + 1 < len(terms) else ""
                forms = _FORMS.get(term)
                if term == "regulator" and following == "output" and _PLOT.search(query):
                    # A regulator's characteristic curves frequently label
                    # this axis by the electrical quantity. Require the
                    # component type in this same original and both axes
                    # on the cited page.
                    self.descriptor = pdf_query.literal(term)
                    forms = ("regulator", "output voltage")
                    hints[("regulator output", "output voltage")] = 2
                if term.isdigit() and following.startswith(("端口", "接口", "通道", "引脚")):
                    names = {
                        label + term
                        for concept, label in _SIGNALS.items()
                        if any(concept in t for t in terms)
                    }
                    forms = [term, *sorted(names)]
                if forms:
                    extras.extend(forms)
                    required[term] = re.compile("|".join(pdf_query.literal(v).pattern for v in forms))
                elif _IDENTIFIER.search(term) or (len(term) > 1 and not _GENERIC.fullmatch(term)):
                    required[term] = pdf_query.word(term)
                if index and terms[index - 1].isascii():
                    phrase = terms[index - 1] + " " + term
                    if not any(phrase in group for group in hints):
                        hints[(phrase,)] = 1
                continue
            for part in _CONTEXT.split(term):
                if len(part) >= 2:
                    if len(_CONTEXT_ONLY.sub("", part)) >= 2:
                        self.substance = True
                    hints[(part,)] = min(6, len(part)) if len(part) >= 3 else 1
                    for i in range(len(part) - 1):
                        hints[(part[i : i + 2],)] = 1
        if len(clauses) > 1:
            # In a coordinated query each arm must have printed support,
            # even when only one of them contains a Latin part number.
            for position, words in enumerate(clauses):
                if any(word in required for word in words):
                    continue
                arm = [
                    part
                    for word in words
                    if not word.isascii()
                    for part in _CONTEXT.split(word)
                    if len(part) >= 2
                ]
                if arm:
                    # The noun closest to the conjunction is the named
                    # target. Action verbs and a terminal suffix can vary.
                    anchor = arm[0] if position else arm[-1]
                    noun = _ACTION.sub("", anchor).removesuffix("端")
                    if len(noun) >= 2:
                        anchor = noun
                    required[anchor] = pdf_query.literal(anchor)
        for names in _LABELS:
            if any(name in token for name in names if _HAN.search(name) for token in terms):
                hints[names] = 2
                if names[0] in {"红色", "蓝色", "绿色", "心跳", "风扇"} or (
                    names[0] == "尺寸" and "风扇" in query
                ):
                    required[names[0]] = re.compile(
                        "|".join(pdf_query.literal(v).pattern for v in names)
                    )
        if not self.descriptor and "风扇" in required and "尺寸" in required:
            self.descriptor = required["风扇"]
            required["风扇"] = re.compile(self.descriptor.pattern + "|" + _OUTLINE, re.ASCII)
            hints[("外形尺寸", "外观尺寸图", "outline dimension", "outline dimensions")] = 2
        if any("指令" in t or "命令" in t or t in {"command", "commands"} for t in terms) and any(
            "语法" in t or "格式" in t or t in {"syntax", "format"} for t in terms
        ):
            required["syntax"] = re.compile(r"格式|语法|\b(?:syntax|format)\b", re.ASCII)
        if any("函数" in t for t in terms):
            required["code"] = re.compile(r"函数|\b(?:function|return|def|void)\b", re.ASCII)
        self.required = (*labels, *required.values())
        self.hints = [
            (tuple(pdf_query.literal(v) for v in names), weight)
            for names, weight in list(hints.items())[:48]
        ]
        # Bigrams overlap heavily. Count the number of distinct requested
        # subjects before comparing lexical weights across languages.
        self.concepts = sum(
            1 << i
            for i, names in enumerate(list(hints)[:48])
            if len(names) > 1 and not _CONTEXT_ONLY.fullmatch(names[0])
        )
        extras.extend(v for names in hints if len(names) > 1 for v in names)
        self.postings = " ".join(dict.fromkeys(extras))
        self.pages = {}
        self.listings = set()

    def observe(self, row, snippet):
        """Count each signal once per sheet, not once per repeated header."""
        if self.descriptor and self.descriptor.search(snippet):
            self.identified.add(row["asset_id"])
        hard = sum(1 << n for n, p in enumerate(self.required) if p.search(snippet))
        soft = sum(
            1 << n
            for n, (variants, _) in enumerate(self.hints)
            if any(p.search(snippet) for p in variants)
        )
        if not (hard or soft):
            return
        key = row["asset_id"], row["page"]
        listing, detail, intro = self.priority(row)
        if listing:
            self.listings.add(key)
        # Return the actual excerpt with strongest support on this page.
        best = (
            self.outline and bool(standalone(snippet)),
            (hard & self.label_mask).bit_count(),
            hard.bit_count(),
            -detail,
            soft.bit_count(),
            not intro,
            -row["id"],
        )
        old_hard, old_soft, old_best = self.pages.get(key, (0, 0, best))
        self.pages[key] = hard | old_hard, soft | old_soft, max(best, old_best)

    def candidates(self):
        """Never substitute a title for missing page text or drop an identifier."""
        full = (1 << len(self.required)) - 1
        result = {}
        drawings = set()
        for key, (hard, soft, best) in self.pages.items():
            if hard != full or (self.descriptor and key[0] not in self.identified):
                continue
            weight = sum(w for i, (_, w) in enumerate(self.hints) if soft & (1 << i))
            if (not full and weight < 2) or (self.substance and not weight):
                continue
            if best[0] and key not in self.listings:
                drawings.add(-best[-1])
            result[-best[-1]] = (key not in self.listings, (soft & self.concepts).bit_count(), weight)
        # A supported standalone component drawing outranks descriptions of
        # its blade, housing or fasteners even if they repeat more terms.
        if drawings:
            return drawings
        if not result:
            return set()
        # When several distinct technical subjects coincide, avoid letting
        # a repeated product descriptor hide another matching detail page.
        detail, coverage, high = max(result.values())
        if coverage >= 2:
            return {
                sid
                for sid, (body, subjects, score) in result.items()
                if body == detail and subjects == coverage and score * 2 >= high
            }
        # A lone mapped word should never displace stronger literal evidence.
        high = max(score for body, _, score in result.values() if body == detail)
        return {
            sid for sid, (body, _, score) in result.items() if body == detail and score * 4 >= high * 3
        }
