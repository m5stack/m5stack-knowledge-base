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
    ("闪存", "flash"),
    ("惯性传感器", "惯性测量单元", "imu"),
    ("尺寸", "dimension", "dimensions"),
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
    r"plots?|figures?|examples?|covers?|graphs?|details?|vs|versus|options?|after|"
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
CONTENTS = re.compile(r"\.{5,}|…{3,}|(?:^|\n)\s*(?:目录|(?:table of )?contents)\b", re.IGNORECASE)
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

    def __init__(self, terms, clauses=()):
        required = {}
        hints = {}
        extras = []
        self.substance = False
        for index, term in enumerate(terms):
            if term.isascii():
                following = terms[index + 1] if index + 1 < len(terms) else ""
                forms = _FORMS.get(term)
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
                    required[term] = pdf_query.literal(term)
                if index and terms[index - 1].isascii():
                    hints[(terms[index - 1] + " " + term,)] = 1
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
                if names[0] in {"红色", "蓝色", "绿色"}:
                    required[names[0]] = re.compile(
                        "|".join(pdf_query.literal(v).pattern for v in names)
                    )
        if any("指令" in t or "命令" in t or t in {"command", "commands"} for t in terms) and any(
            "语法" in t or "格式" in t or t in {"syntax", "format"} for t in terms
        ):
            required["syntax"] = re.compile(r"格式|语法|\b(?:syntax|format)\b", re.ASCII)
        if any("函数" in t for t in terms):
            required["code"] = re.compile(r"函数|\b(?:function|return|def|void)\b", re.ASCII)
        self.required = tuple(required.values())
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
        hard = sum(1 << n for n, p in enumerate(self.required) if p.search(snippet))
        soft = sum(
            1 << n
            for n, (variants, _) in enumerate(self.hints)
            if any(p.search(snippet) for p in variants)
        )
        if not (hard or soft):
            return
        key = row["asset_id"], row["page"]
        if CONTENTS.search(snippet):
            self.listings.add(key)
        # Return the actual excerpt with strongest support on this page.
        best = (hard.bit_count(), soft.bit_count(), -row["id"])
        old_hard, old_soft, old_best = self.pages.get(key, (0, 0, best))
        self.pages[key] = hard | old_hard, soft | old_soft, max(best, old_best)

    def candidates(self):
        """Never substitute a title for missing page text or drop an identifier."""
        full = (1 << len(self.required)) - 1
        result = {}
        for key, (hard, soft, best) in self.pages.items():
            if hard != full:
                continue
            weight = sum(w for i, (_, w) in enumerate(self.hints) if soft & (1 << i))
            if (not full and weight < 2) or (self.substance and not weight):
                continue
            result[-best[-1]] = (key not in self.listings, (soft & self.concepts).bit_count(), weight)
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
