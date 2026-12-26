"""Bounded, product-local refinement of search results.

The structured resolver owns model names, known properties and operating
points. This pass handles less common labels and full-text questions on a
single approved product page. No vocabulary or statistics from other pages
participate. Neither a title hit nor the user's numbers supply evidence.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from itertools import pairwise

from . import technical
from .parsers import PARSER_VERSION
from .parsers_facts import _COUNT_START, QUESTIONS, choose_facts, fold, requested_keys

_MAX_FACTS = 64
_MAX_CHUNKS = 256
_POOL = 32
_TOPICS = {"camera", "microphone", "speaker", "display", "imu", "soc", "mcu", "bluetooth", "wifi"}
_SKIP = re.compile(
    "示例|版本历史|历史版本|变更记录|下载|引脚|原理图|对比|教程|代码|固件|pinout|changelog|example"
)
_FILL = re.compile(
    "请问|帮我|查询|分别|各自|具体|可以|能够|支持|是什么|是多少|有多少|多少|有多大|怎么样|情况下|模式下|"
    "工作时(?!间)|时候|的|[ \t]+"
)
_SAME = (
    (r"通訊|通讯", "通信"),
    (r"上下限", "范围"),
    (r"(?:测量|检测|采集)(?:的)?(?:量程|范围)|量程", "量程"),
    (r"最快|最高|最多", "最大"),
    (r"最慢|最低|最少", "最小"),
    (r"(?:不应|不得|不能|不宜|不)超过|至多", "≤"),
    (r"(?:不应|不得|不能|不宜|不)低于|至少", "≥"),
    (r"发射时|发送时", "发射"),
    (r"接收时", "接收"),
    (r"充电时|放电时|输出时|输入时", lambda m: m[0][:-1]),
    (r"摄氏度|℃", "°c"),
    (r"([内外])(?:面|侧|边)", r"\1部"),
    (r"上行(?:和|与|、)下行|下行(?:和|与|、)上行", "上下行"),
    (r"([上下])行速度", r"\1行速率"),
    # End-to-end displacement is travel, distinct from a knob or shaft length.
    (
        r"(?:从头到尾|从一端到另一端|到底)(?:能|可|可以)?(?:滑动?|移动|推)(?:多远|多少距离)",
        "行程是多少",
    ),
)
_ASK = re.compile(
    "多少|多大|多长|多高|多快|多远|多宽|多厚|多深|多久|几[个路级档度位秒瓦安伏米种台次]|"
    "上限|下限|阈值|数量|个数|范围|量程|峰值|额定值|最大值|最小值|分辨率|频率|时延|阻值|精度|误差"
)
_CLAUSE = re.compile(r"(?<!饱)和|与|以及|还有(?!多少|几)|[、;；]")
_FIELD_QUESTION = re.compile(r"多少|多大|多高|多宽|多长|几[个路档台瓦安伏米]")
_FOCUS = re.compile(r"([\u3400-\u9fff]{2})(?:是|为|有|各|要)?(?:多少|多大|多长|多宽|多高)")
_COUNT = re.compile(r"(?:几|多少)\s*([个路级档种台次])\s*([\u3400-\u9fff]{2})?")
_COUNT_FIELD = re.compile(r"数量|个数|(?<![参系指常])数(?=[是为有]?(?:多少|几)|[?。!]|$)")
_QUANTITY = re.compile(r"数量|个数|(?:接口|端口|引脚|插槽)数(?!据|字)")
_INTEGER = _COUNT_START + r"\d+"
_COUNT_VALUE = re.compile(_INTEGER + r"\s*(?=$|[个组路条台次位档级件种枚只颗键]|按键)")
_PER = re.compile(
    r"(?:每一?|单)(?:通道|信道|端口|接口|模块|模组|节点|[路组排侧行列层次秒帧板]|"
    r"(?:个|条|台|根|只)[\u3400-\u9fff]{1,8}?(?=有|含|的|上|内|能|可|支持|最多|最大|几|多少))"
    r"|每(?:分钟|小时|天)|(?a:\b(?:per|each)[ -]+[a-z0-9_-]+\b)"
)
_COUNT_MODE = re.compile(r"低功耗|高功耗|低温|高温|常温|休眠|开机|断电|关机|省电|节能")
_FEATURE = re.compile(
    r"间距|直径|厚度|宽度|高度|边长|阻抗|阻值|分辨率|采样率|刷新率|精度|误差|阈值|"
    r"时延|延迟|容量|错误率|灵敏度|截止频率"
)
_DIMENSION = re.compile(r"边长|厚度|中心距|宽度|直径|半径|周长|间距|孔径|长度")
_LINEAR = re.compile(r"\d\s*(?:[kcmμ]?m|[厘毫微千]?米)(?![a-z])(\s*(?:/|每)\s*[a-zμ秒分时小])?")
_SPEED = re.compile(r"速度|速率|每秒|每分|每小时")
_VERSION = re.compile(r"哪(?:个|一|种)?版本|版本(?:号|是|为|多少|几|$|\?)|(?:多少|几)\s*(?:代|版)")
_MODE = re.compile(
    "空载|满载|额定|峰值|平均|典型|连续|瞬时|待机|休眠|深睡|发射|接收|充电|放电|输入|输出|"
    "相对|绝对|开路|短路|关断|存储温度|工作温度|温度|湿度|气压|海拔|上行|下行|内部|外部"
)
_NUMBER = r"(?<![a-z0-9_.])[-+±−]?\d+(?:\.\d+)?"
_VALUE = re.compile(_NUMBER)
_PROTOCOL = re.compile(r"(?<![a-z0-9_])[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*(?![a-z0-9_])")
_SYMBOL = re.compile(
    r"[kmg]?hz|fps|[kmg]?bps|baud|[kμmn]?v|[μmn]?a|[kmμ]?w|db[mv]?|[μmcnk]?m|[mμn]?s|"
    r"[km]?ohms?|[km]?g|[kmh]?pa|m?ah|m?wh|rpm"
)
_LITERAL = re.compile(r"(?<![a-z0-9_-])(?:[kmg]?bit/s|" + _SYMBOL.pattern + r")(?![a-z0-9_-])")
_NAMED_MODE = re.compile(r"(?:^|[,，\s])(?:在|处于|使用)?([\u3400-\u9fff]{2,6})模式(?:下|时)")
_SPOKEN_UNITS = {
    "伏": "v",
    "千伏": "kv",
    "毫伏": "mv",
    "微伏": "μv",
    "安": "a",
    "毫安": "ma",
    "微安": "μa",
    "瓦": "w",
    "千瓦": "kw",
    "毫瓦": "mw",
    "微瓦": "μw",
    "秒": "s",
    "毫秒": "ms",
    "微秒": "μs",
    "米": "m",
    "毫米": "mm",
    "厘米": "cm",
    "赫兹": "hz",
    "千赫兹": "khz",
    "兆赫兹": "mhz",
    "吉赫兹": "ghz",
}
_SPOKEN = re.compile(r"(?:多少|几|单位[是为]?)\s*(" + "|".join(_SPOKEN_UNITS) + r")(?!时)")
_PAIR = re.compile(r"(?<![a-z0-9.])(\d{2,5})\s*[x×*]\s*(\d{2,5})(?![a-z0-9.])")
_MULTIPLE = re.compile(_INTEGER + r"\s*[x×](?![a-z]|\s*\d)")
_PORT = r"(?:接口|连接器|端口|插槽|针脚|引脚)"
_CONNECTOR = re.compile(_PORT + r"(?:的|各|每路|总共|有|一共|\s)*(?:数量|个数|数(?!据|字)|几个|多少个)")
_PIECES = re.compile(
    _INTEGER + r"\s*(?:[个组路条台次档级件种枚只颗键]|按键|通道|信道|接口|端口|插槽|针脚|引脚)"
)
_POSTFIX = re.compile(r"(?<![a-z0-9])(?:x|×|\\?\*)\s*\d+(?=\s*(?:$|[()，,、；;/]))")
_CJK = re.compile(r"[\u3400-\u9fff]+")
_BASIC = {
    "模块",
    "数据",
    "设备",
    "系统",
    "测量",
    "检测",
    "规格",
    "参数",
    "功能",
    "接口",
    "工作",
    "使用",
    "有效",
    "产品",
    "控制",
    "芯片",
    "范围",
    "最高",
    "最大",
    "最小",
    "支持",
    "多少",
    "信号",
}

# The right column is evidence syntax, never a conversion or a guessed unit.
_DATA_RATE = r"[kmg]?b(?:it)?(?:ps|\s*/\s*s)|baud"
_DATA_READING = re.compile(_NUMBER + r"\s*(?:" + _DATA_RATE + r")(?![a-z])")
_IMAGE_RATE = re.compile(r"(?:图片|图像|视频)传输(?:速率|速度)$")
_FRAMES = re.compile(_NUMBER + r"\s*(?:fps|帧\s*/\s*秒)")


def frame_rate(label, value):
    return _IMAGE_RATE.search(label) and _FRAMES.fullmatch(value.strip())


def rate_supported(item):
    """A format list such as RGB565 is not a transfer rate."""
    label = item["attribute"]
    if not label.endswith(("传输速率", "传输速度")):
        return True
    reading = _reading(item["value"] + " " + (item.get("unit") or ""))
    if _DATA_READING.search(reading):
        return True
    if _IMAGE_RATE.search(label):
        return bool(_FRAMES.fullmatch(reading.strip()))
    # Some sources give separate uplink and downlink readings without a
    # unit. Leave their interpretation to the directional checks.
    return not _FRAMES.fullmatch(reading.strip())


_UNITS = [
    (re.compile(question), re.compile(_NUMBER + r"\s*(?:" + unit + r")(?![a-z])"))
    for question, unit in (
        (r"频率|主频|刷新率|赫兹", r"[kmg]?hz|[千兆吉]?赫兹"),
        (r"采样率", r"[kmg]?(?:hz|sps|sa/s)|[千兆吉]?赫兹"),
        (r"帧率", r"fps|帧|hz"),
        (r"每秒.{0,5}帧|帧每秒", r"fps|帧"),
        (r"电压|几伏|多少伏", r"[kmμ]?v(?:rms)?|[微毫千]?伏特?"),
        (r"电流|微安|毫安(?!时)|几安", r"[mμn]?a|毫安(?!时)|微安|安培"),
        (r"功率|几瓦|多少瓦(?!时)", r"[kmμ]?w|dbm|[微毫千]?瓦(?!时)"),
        (r"阻值|阻抗|欧姆", r"[km]?ω|[km]?ohms?|千欧|欧姆|k"),
        (
            rf"距离|行程|{_DIMENSION.pattern}|多长|多宽|多厚|多深|厘米|毫米|几米",
            r"(?:k|c|m|μ)?m|[厘毫微千]?米|公里",
        ),
        (r"脉宽|延迟时间|响应时间|时延|计时周期|毫秒|微秒", r"[mμn]?s|[毫微纳]?秒"),
        (r"温度|摄氏度|°c", r"°[cf]|度"),
        (r"湿度", r"%(?:\s*rh)?"),
        (
            r"波特率|比特率|(?:传输|上行|下行|读写|读取|写入)(?:速率|速度)",
            _DATA_RATE,
        ),
        (r"视场角|角度|几度", r"°|度"),
        (
            r"分辨率",
            r"[x×*]\s*\d+|mp|megapixels?|dpi|像素|-?bits?|位|°c|[mμ]?[vatm]|%|[mhk]?pa|μg/m3",
        ),
    )
]


def _normalize(text):
    text = fold(text)
    # NFKC folds µ to μ. Accept the ASCII micro prefix only on unit tokens.
    text = re.sub(r"(?<![a-z_])u(?=[avsm](?![a-z0-9_]))", "μ", text)
    for expr, replacement in _SAME:
        text = re.sub(expr, replacement, text)
    return text


def _requirements(text):
    # A quantity used only to describe a component (e.g. a temperature sensor)
    # is not necessarily the measurement asked for.
    trimmed = text.rstrip(" ?!？。！")
    # In a connector name "high resolution" modifies the signal, not
    # the dimension requested. A separate resolution query still needs units.
    trimmed = re.sub(r"[高低]分辨率(?=[\u3400-\u9fff]{0,10}" + _PORT + ")", "", trimmed)
    # “多长” after an explicit time noun doesn't request a length.
    trimmed = re.sub(r"(时间|时长|周期|持续|时延|延迟|间隔)[有是为]?多长", r"\1多久", trimmed)
    requested = bool(_ASK.search(trimmed))
    units = []
    metrics = [
        (match, unit)
        for term, unit in _UNITS
        if (match := term.search(trimmed)) and (requested or match.end() == len(trimmed))
    ]
    for metric, unit in metrics:
        # A compound such as 温度探头响应时间 asks for a time. A conjunction
        # or a new clause starts a separate demand and must not suppress it.
        if any(
            metric.end() <= later.start() <= metric.end() + 6
            and re.fullmatch(r"[^\s,，。?、和与及/;；]*", trimmed[metric.end() : later.start()].strip())
            for later, _ in metrics
        ):
            # Keep the subject even though its physical unit isn't requested.
            units.append(re.compile(re.escape(metric[0])))
            continue
        # An error may be specified in the measured unit or as a ratio.
        if re.match(r"[\u3400-\u9fff]{0,4}(?:误差|精度|偏差)", trimmed[metric.end() :]):
            units.append(re.compile(re.escape(metric[0])))
            unit = re.compile(unit.pattern + "|" + _NUMBER + r"\s*(?:%|ppm\b)")
        units.append(unit)
    # A literal unit is a constraint on the number in the source. It is
    # neither a part number nor a request to convert between SI prefixes.
    for match in _LITERAL.finditer(trimmed):
        # A bare port letter such as A is not necessarily an ampere.
        if len(match[0]) > 1 or re.search(r"(?:多少|几|单位[是为]?)\s*$", trimmed[: match.start()]):
            units.append(re.compile(_NUMBER + r"\s*" + re.escape(match[0]) + r"(?![a-z])"))
    for name in _SPOKEN.findall(trimmed):
        units.append(re.compile(_NUMBER + r"\s*(?:" + name + "|" + _SPOKEN_UNITS[name] + r")(?![a-z])"))
    return units, requested or bool(units)


def _compact(text):
    return _FILL.sub("", _normalize(text))


def _words(text):
    """Distinct local cues. A repeated pair of characters counts only once."""
    words = set(_PROTOCOL.findall(text))
    for part in _CJK.findall(text):
        for length in (2, 3, 4):
            words.update(part[i : i + length] for i in range(len(part) - length + 1))
    return words - _BASIC


def _parts(text):
    return {
        w
        for w in _PROTOCOL.findall(_LITERAL.sub(" ", text))
        if len(w) >= 2 and w not in {"is", "of", "the", "and"} and not _SYMBOL.fullmatch(w)
    }


def _has_parts(text, evidence):
    """Two named interfaces may be joined in the source, e.g. A-B.

    A single identifier must still match as a whole. A source naming
    USB-C therefore does not prove USB-A or an unspecified USB revision.
    """
    wanted = _parts(text)
    actual = _parts(evidence)
    if wanted <= actual:
        return True
    if len(wanted) < 2:
        return False
    for term in tuple(actual):
        pair = term.split("-")
        if len(pair) == 2 and all(p in wanted for p in pair):
            actual.update(pair)
    return wanted <= actual


def _subjects(query):
    """An acronym is a subject, not evidence of the requested behavior."""
    identifiers = _parts(query)
    if identifiers and len(_words(_compact(query)) - identifiers) > 1:
        return identifiers
    return set()


def _versioned(parts, evidence):
    """Require the named interface and its actual version next to one another."""
    return bool(parts) and all(
        re.search(
            r"(?<![a-z0-9_.+-])" + re.escape(part) + r"\s*(?:v(?:ersion)?\s*)?\d+(?:\.\d+)+\b",
            evidence,
            re.ASCII,
        )
        for part in parts
    )


def _contains(text, label):
    if label not in text:
        return False
    # Adjoining Han characters delimit an identifier even without spaces.
    before = r"(?<![a-z0-9_])" if label[0].isascii() else ""
    after = r"(?![a-z0-9_])" if label[-1].isascii() else ""
    return bool(re.search(before + re.escape(label) + after, text))


def count_scopes(text):
    """Constraints shared by typed counts, unfamiliar fields and source sentences."""
    terms = {word.replace("每一", "每") for word in _PER.findall(text)}
    terms.update(_COUNT_MODE.findall(text))
    modes = list(_MODE.finditer(text))
    terms.update(_NAMED_MODE.findall(text))
    for state, target in _SWITCH.findall(text):
        if match := re.match(r"(.+?)(?=的?情况下|时|后|下)", target):
            terms.add(state + match[1])
    # In a coordinated request each direction needs its own observation.
    # Shared operating conditions remain mandatory for both directions.
    points = set(technical._LEVEL.findall(_reading(text)))
    alternatives = set()
    if re.search("各|分别", text):
        for left, right in pairwise(modes):
            if _CLAUSE.fullmatch(text[left.end() : right.start()].strip()):
                alternatives.update((left[0], right[0]))
    terms.update(m[0] for m in modes if m[0] not in alternatives)
    return [terms | {m} for m in alternatives] or [terms], points


def in_count_scope(evidence, terms, points):
    text = evidence.replace("每一", "每")
    return all(re.search(r"(?<![不未非无])" + re.escape(s), text) for s in terms) and (
        not points or points <= set(technical._LEVEL.findall(evidence))
    )


def asks_count(text):
    # Events per second can be reported as a frequency in prose. Keep
    # those on the rate path, distinct from counting physical items.
    match = _COUNT.search(text)
    return bool(_QUANTITY.search(text) or (match and match[1] != "次"))


def _printed_total(part, connector):
    # A baud rate, protocol version, bit width or display resolution isn't
    # a unit count. Naked integers need an explicit quantity field.
    part = re.sub(r"\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?(?![a-z0-9])", " ", part)
    if _MULTIPLE.search(part) or _POSTFIX.search(part):
        return True
    if re.search(r"(?:数量|个数|通道数|端口数|引脚数|接口数|插槽数)[\s:|为是]*\d+\s*$", part):
        return True
    if connector:
        return re.search(
            _INTEGER + rf"\s*(?:(?:个|路|组|根)\s*(?:$|[\w .+-]{{0,16}}{_PORT})|{_PORT})", part
        )
    return _PIECES.search(part)


def _counted(text, evidence, counts):
    # A total elsewhere in the sentence cannot establish a per-unit count.
    scopes, points = count_scopes(text)
    parts = re.split("[,，;；。、\n]", evidence) if any(scopes) or points else [evidence]
    amounts = []
    connector = _CONNECTOR.search(text)
    for part in parts:
        if connector or (not counts and _QUANTITY.search(text)):
            if _printed_total(part, connector):
                amounts.append(part)
            continue
        if not counts:
            if _COUNT_VALUE.search(part):
                amounts.append(part)
            continue
        if all(
            re.search(_INTEGER + r"\s*" + classifier + r"\s*" + noun, part)
            or (classifier == "个" and not noun and _MULTIPLE.search(part))
            or (classifier == "个" and noun and re.search(_INTEGER + r"\s*" + noun, part))
            for classifier, noun in counts
        ):
            amounts.append(part)
    return all(any(in_count_scope(part, terms, points) for part in amounts) for terms in scopes)


def _technical(text, evidence, units, *, exact_label=False, capacity=False):
    if not set(_PAIR.findall(text)) <= set(_PAIR.findall(evidence)):
        return False
    if not set(_MODE.findall(text.replace("上下行", ""))) <= set(_MODE.findall(evidence)):
        return False
    if any(mode not in evidence for mode in _NAMED_MODE.findall(text)):
        return False
    if not _has_parts(text, evidence):
        return False
    if _VERSION.search(text) and _parts(text) and not _versioned(_parts(text), evidence):
        return False
    if not all(pattern.search(evidence) for pattern in units):
        return False
    # Several measurements use Hz. A clock speed by itself doesn't document
    # a requested rate of events, even when the device name is an exact hit.
    if re.search(r"[kmg]?hz|赫兹", evidence) and any(
        metric not in evidence and metric.removesuffix("率") + "速率" not in evidence
        for metric in re.findall(r"(?:刷新率|帧率|[\u3400-\u9fff]{2}率)", text)
        if not metric.endswith(("频率", "功率"))
    ):
        return False
    counts = _COUNT.findall(text)
    scoped_field = _COUNT_FIELD.search(text) and (
        _PER.search(text)
        or _COUNT_MODE.search(text)
        or _SWITCH.search(text)
        or technical._LEVEL.search(text)
    )
    if (counts or scoped_field or _QUANTITY.search(text)) and not _counted(text, evidence, counts):
        return False
    question = re.sub(r"分别|各自|的数值(?=[是为]?多少)", "", text)
    if not (exact_label or counts or units or capacity or _QUANTITY.search(text)) and any(
        focus not in evidence for focus in _FOCUS.findall(question)
    ):
        return False
    if any(term not in evidence for term in re.findall("阈值|误差|精度", text)):
        return False
    if ("范围" in text or "量程" in text) and not re.search(
        r"范围|量程|\d.{0,10}(?:[~–—至-]|\.\.).{0,5}\d", evidence
    ):
        return False
    for bound, synonym, sign in (("最大", "上限", "≤<"), ("最小", "下限", "≥>")):
        if (
            (bound in text or synonym in text)
            and bound not in evidence
            and synonym not in evidence
            and not (capacity and bound == "最大" and not re.search("平均|典型|最小", evidence))
            and not re.search(f"[{sign}]" + r"|\d.{0,5}[~–至].{0,5}\d", evidence)
        ):
            return False
    return True


def _measurements(value):
    """Preserve source substrings for alternatives, including counts in parentheses."""
    for part in technical._segments(value):
        group = re.fullmatch(r"(.+?)\s*[(（]([^()（）]+)[）)]", part)
        if group and _MULTIPLE.search(fold(group[1])):
            children = re.split(r"\s*\+\s*", group[2])
            if len(children) > 1 and all(_MULTIPLE.search(fold(x)) for x in children):
                yield group[1]
                yield from children
                continue
        pieces = re.split(r"[,，]", part)
        if len(pieces) > 1 and all(_VALUE.search(fold(x)) for x in pieces):
            yield from pieces
        else:
            yield part


def _reading(text):
    # DC and AC often touch the first digit. Keep model numbers indivisible.
    return re.sub(
        r"(?<![a-z0-9])(?:dc|ac)(?=[+-]?\d+(?:\.\d+)?\s*[kμm]?[vaw](?![a-z]))",
        r"\g<0> ",
        _normalize(text),
    )


_SWITCH = re.compile(
    r"(未开启|未启用|没开|关闭|关掉|关了|禁用|不带|开启|启用|打开|开了|开着|带)([\u3400-\u9fff]{1,6})"
)
_STATE = re.compile(r"(不带|不含|禁用|关闭|无|带|含|开启|启用|有)([\u3400-\u9fff]{1,6})")


_ON = {"带", "含", "有", "开启", "启用", "打开", "开了", "开着"}


def resolution_grade(label, value):
    """A verbatim order of magnitude, never an inferred number of metres."""
    return bool(
        re.fullmatch(r"(?:距离|测距|位移|长度|线性|空间|位置)?分辨率", label)
        and re.fullmatch(r"(?:[厘毫微纳]米|[cmμn]m)\s*级(?:别)?", fold(value))
    )


def count_options(label, value):
    """Require the same counted noun twice, plus two states of the same feature."""
    field = re.fullmatch(r"([\u3400-\u9fff]{2,12}?)(?:数量|个数|数)", label)
    if not field or not re.search(r"[（(]", value):
        return None
    pieces = list(_measurements(value))
    if len(pieces) != 2:
        return None
    pair = {}
    feature = None
    for part in pieces:
        match = re.fullmatch(
            r"\d+\s*(?:个|路|组)?\s*" + re.escape(field[1]) + r"\s*\(([^()]+)\)", fold(part)
        )
        state = match and _STATE.fullmatch(match[1])
        if not state or len(state[2]) < 2 or (feature and feature != state[2]):
            return None
        feature = state[2]
        enabled = state[1] in _ON
        pair[enabled] = part.strip()
    return (field[1], feature, pair) if len(pair) == 2 else None


def _count_choice(question, label, options):
    """Select only a fully named state, with no extra operating constraints."""
    stem, feature, pair = options
    question = re.sub(r"^(?:请问|请告诉我|想问一下)?(?:如果|若|当)?", "", question)
    switch = r"(?:在)?(未开启|未启用|没有|没开|关闭|关掉|关了|禁用|不带|不含|无|开启|启用|打开|开了|开着|带|有|含)"
    # An effects switch on an audio count may also be called 音效. A
    # shared final character alone cannot establish the same feature.
    name = r"(?:效果|音效)" if feature == "效果" and re.search("音|声", stem) else re.escape(feature)
    state = switch + name + r"(?:的?(?:模式|状态))?(?:的情况下|的时候|之后|以后|后|时|下)?的?,?"
    modal = r"(?:还|仍然|仍)?(?:可以|能够|可|能)?(?:同时)?"
    amount = r"(?:多少|几)(?:个)?"
    tail = rf"(?:是|为)?{modal}(?:有|达到|达)?(?:{amount}|什么)?"
    subject = re.escape(stem)
    prompt = (
        rf"(?:最大)?(?:{re.escape(label)}|{subject}上限){tail}"
        rf"|{subject}(?:有|为|是){amount}"
        rf"|(?:最大)?{modal}(?:最大)?(?:有|支持|达到|达|播放|提供)?{amount}{subject}"
    )
    prompt = "(?:" + prompt + ")"
    match = re.fullmatch(state + prompt, question) or re.fullmatch(
        re.escape(label) + state + tail, question
    )
    if not match:
        return None
    selected = pair[match[1] in _ON]
    if re.search(r"(?:多少|几)个", question) and not re.match(
        r"\d+\s*个?\s*" + re.escape(stem), fold(selected)
    ):
        # A group of items is not one item.
        return None
    return selected


def _switch_states(parts, text):
    """A state can select a value only when the table itself gives both alternatives."""
    states = {}
    for pos, part in enumerate(parts):
        for state, name in _STATE.findall(part):
            enabled = state in _ON
            states.setdefault(name, {}).setdefault(enabled, set()).add(pos)
    for name, choices in states.items():
        if len(choices) != 2:
            continue
        for state, target in _SWITCH.findall(text):
            # A shortened compound may end where the formal term begins,
            # but an arbitrary common character isn't sufficient.
            short = re.split("以后|之后|时|后|下", target)[0]
            if target.startswith(name) or (len(short) >= 2 and short.endswith(name[0])):
                return choices[state in _ON]
        return set()
    return None


def _capacity(text, label, value):
    """Match a counted noun to an actual count column and a number with that noun."""
    stem = re.sub(r"(?:数量|个数|数)$", "", label)
    return bool(
        stem != label
        and len(stem) >= 2
        and stem in text
        and re.search(r"\d+\s*(?:个|路|组)?\s*" + re.escape(stem), value)
    )


def _fact_support(row, text, units, quantitative, *, exact_label=False):
    """Require evidence within a single original cell and operating condition."""
    label = _compact(row["attribute"])
    context = _normalize(row["attribute"] + " " + (row.get("condition") or ""))
    subjects = _subjects(text)
    parts = [part.strip() for part in _measurements(row["value"])]
    if len(parts) > 1:
        # A combined heading cannot assign the second direction to both values.
        context = re.sub("上下行|内外部|输入输出", "", context)
    options = count_options(label, row["value"]) if len(parts) > 1 else None
    if options:
        if not units and not row.get("condition") and not row.get("unit"):
            question = re.sub(r"\s+", "", text).strip("。,?!").removeprefix("的")
            if re.fullmatch(re.escape(label) + r"(?:是什么|是啥|有哪些|是多少|有多少|多少)", question):
                # A count heading can use 数, 数量 or 个数. The noun already
                # occurs alongside both numbers, so keep both states visible.
                row["_ask_condition"] = True
                return True
            if selected := _count_choice(question, label, options):
                row["matched_condition"] = selected
                return True
        # A shortened state name can refer to a different option. Preserve
        # ambiguity rather than matching an unsupported qualifier by prefix.
        choices = set()
    else:
        choices = _switch_states(parts, text) if len(parts) > 1 else None
    matched = []
    for pos, segment in enumerate(parts):
        if choices and pos not in choices:
            continue
        value = _reading(segment + " " + (row.get("unit") or ""))
        if quantitative and not _VALUE.search(value):
            continue
        evidence = context + " " + value
        if (
            subjects
            and not asks_count(text)
            and (_words(text) & _words(evidence)) <= subjects
            and not (_VERSION.search(text) and _versioned(subjects, value))
            and not (len(subjects) >= 2 and _has_parts(text, label) and "接口" in label)
        ):
            continue
        if _technical(
            text, evidence, units, exact_label=exact_label, capacity=_capacity(text, label, value)
        ):
            matched.append(segment)
    if "上下行" in text and not all(direction in "".join(matched) for direction in ("上行", "下行")):
        return False
    if len(parts) > 1 and len(matched) == 1:
        if options:
            # The explicit state check above failed. A classifier or a
            # qualifier appearing in just one half cannot select it by itself.
            return False
        row["matched_condition"] = matched[0]
    if choices == set() and len(matched) > 1:
        row["_ask_condition"] = True
    return bool(matched)


def _conflicting(facts):
    """Compare simple scalars only within an identical raw label, unit and condition."""
    values = {}
    for row in facts:
        if (
            (selected := row.get("matched_condition"))
            and (options := count_options(_compact(row["attribute"]), row["value"]))
            and (amount := re.match(r"(\d+)\s*([^()]+)\(", fold(selected)))
        ):
            # Compare the requested state only. A different value in the
            # other state does not make this one conflicting.
            stem, feature, pair = options
            state = feature, selected == pair[True]
            # Omitted and explicit 个 both count individual items.
            classifier = amount[2].strip().removesuffix(stem).strip().removeprefix("个")
            group = (row["attribute"], row.get("condition"), state, classifier)
            count = Decimal(amount[1])
            if values.setdefault(group, count) != count:
                return True
        m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*([a-zA-ZμµΩ°%]+)?", row["value"])
        if m and (unit := m[2] or row.get("unit")):
            group = (row["attribute"], row.get("condition"), unit)
            number = Decimal(m[1])
            if values.setdefault(group, number) != number:
                return True
    return False


def _shared_pair(clauses, labels):
    """Resolve 'AB and CD' as 'ABD and ACD' only with two unique printed labels.

    Neither arbitrary prefix dropping nor a shared unit proves a common subject.
    Leave the interrogative tail on both clauses to enforce the same unit and bound.
    """
    left, right = clauses
    stem = _compact(left)
    if not 4 <= len(stem) <= 46 or not _CJK.fullmatch(stem):
        return
    right = right.strip().removeprefix("的")
    pairs = set()
    for first in labels:
        if not first.startswith(stem):
            continue
        suffix = first[len(stem) :]
        if len(suffix) < 2:
            continue
        # Keep two or more characters for both the subject and each qualifier.
        for second in labels:
            if second == first or not second.endswith(suffix):
                continue
            for offset in range(2, min(len(stem), len(second) - len(suffix)) - 1):
                tail = second[offset:]
                if second.startswith(stem[:offset]) and right.startswith(tail):
                    pairs.add((first, second, right[len(tail) :]))
    if len(pairs) == 1:
        first, second, tail = pairs.pop()
        return [(label + tail, {label}) for label in (first, second)]


def _label_groups(text, labels):
    """Bind coordinated measurements to separate rows before validating units.

    A shared suffix may be restored only when both complete labels exist in
    this table, e.g. X and Y followed by the same measurement name.
    """
    clauses = _CLAUSE.split(text)
    if len(clauses) == 1 and "," in text:
        # Only split a comma between self-contained questions. A leading
        # clause can specify the operating condition for all that follows.
        parts = text.split(",")
        if all(_FIELD_QUESTION.search(p) and _words(_compact(p)) for p in parts):
            clauses = parts
    if not 1 < len(clauses) <= 4:
        clauses = [text]
    groups = []
    for clause in clauses:
        query = _compact(clause)
        bounds = re.findall(r"最大|最小|平均|典型|额定|峰值", query)
        unqualified = query
        for bound in bounds:
            unqualified = unqualified.replace(bound, "")
        hits = {label for label in labels if _contains(query, label) or _contains(unqualified, label)}
        for bound in bounds:
            hits.update(
                label
                for label in labels
                if label.startswith(bound)
                and len(label) >= 4
                and _contains(unqualified, label[len(bound) :])
            )
        groups.append(
            (
                clause,
                {
                    label
                    for label in hits
                    if not any(label != other and label in other for other in hits)
                },
            )
        )
    if (
        len(groups) == 2
        and not any(hits for _, hits in groups)
        and (shared := _shared_pair(clauses, labels))
    ):
        return shared
    for i in range(len(groups) - 2, -1, -1):
        clause, hits = groups[i]
        next_hits = groups[i + 1][1]
        if hits or len(next_hits) != 1:
            continue
        next_label = next(iter(next_hits))
        prefix = _compact(clause)
        recovered = [
            label
            for label in labels
            for n in range(2, min(len(label), len(next_label)))
            if next_label.endswith(label[-n:]) and len(label[:-n]) >= 2 and prefix.endswith(label[:-n])
        ]
        if len(recovered) == 1:
            groups[i] = (recovered[0], set(recovered))
    named = set().union(*(hits for _, hits in groups))
    if len(named) == 1 and len(groups) > 1:
        common = next(iter(named))
        for i, (clause, hits) in enumerate(groups):
            qualifier = _compact(clause).rstrip("?!？。！值")
            if not hits and (qualifier in ("最大", "最小") or _MODE.fullmatch(qualifier)):
                groups[i] = (qualifier + common, named)
    return groups


def _related(text, label, row):
    """Find an omitted or abbreviated label using both sides of a real spec row."""
    value = _normalize(row["value"])
    if _capacity(text, label, value):
        return True
    if _PAIR.search(text):
        return bool(set(_PAIR.findall(text)) & set(_PAIR.findall(value)))
    if _COUNT.search(text) and _MULTIPLE.search(value):
        # An interface name and a count in the same row can bind “X 口” to
        # “X 接口”. The direction and count are checked again per segment.
        return bool(_parts(text) & _parts(label + " " + value))
    words = _words(text)
    shared = words & _words(value)
    # E.g. the full compound can be in the value while the header describes
    # its type. An isolated common bigram or a mode alone cannot qualify.
    if _MODE.search(text) and any(len(w) >= 4 and _CJK.fullmatch(w) for w in shared):
        return True
    return bool(
        re.search(r"规格|类型|型号|参数|哪种|什么", text)
        and words & _words(label)
        and any(len(w) >= 3 and _CJK.fullmatch(w) for w in shared)
    )


def _labels(db, scope, text, keys):
    from .knowledge import _fact_results

    # Reuse the authoritative projection (including exact owner, origin,
    # unit, conditions and original cell coordinates), not FTS table text.
    facts, _ = _fact_results(db, scope, [], "")
    table = {}
    for row in facts:
        if row["origin"] != "spec":
            continue
        label = _compact(row["attribute"])
        if not 2 <= len(label) <= 48 or label in _BASIC:
            continue
        if keys and not QUESTIONS[keys[0]].search(row["attribute"]):
            continue
        table.setdefault(label, []).append(row)
    selected = {}
    missing = []
    ambiguous = False
    groups = _label_groups(text, table)
    for clause, labels in groups:
        units, quantitative = _requirements(clause)
        if not labels and not keys and quantitative:
            # A qualified suffix (e.g. "接收频率" within a longer label)
            # must identify just one column with no additional mode. The
            # original clause still controls literal units, bounds and scope.
            focus = _compact(re.split(r"(?:[是为有]?多少|有?多大|有?多长)", clause, maxsplit=1)[0])
            focus = focus.strip("?!？。！").removesuffix("范围")
            if len(focus) >= 3:
                longer = [label for label in table if label.endswith(focus) and _contains(label, focus)]
                if len(longer) == 1 and not set(_MODE.findall(longer[0])) - set(_MODE.findall(clause)):
                    labels = set(longer)
        fuzzy = not labels and not keys
        supported = []
        compact = _compact(clause).rstrip("?!？。！")
        for label in table if fuzzy else sorted(labels):
            valid = []
            for source in table[label]:
                if fuzzy and not _related(clause, label, source):
                    continue
                row = dict(source)
                if _fact_support(row, clause, units, quantitative, exact_label=compact == label):
                    if (
                        len(groups) > 1
                        and row.get("matched_condition")
                        and count_options(label, row["value"])
                        and (
                            any(not names for _, names in groups)
                            or sum(label in names for _, names in groups) > 1
                        )
                    ):
                        # The first clause can name the opposing state without
                        # repeating the counted noun. Keep the full cell visible.
                        row.pop("matched_condition")
                        row["_ask_condition"] = True
                    valid.append(row)
            if len({row["condition"] for row in valid}) > 1:
                ambiguous = True
            supported.extend(valid)
        if (labels or quantitative) and not supported:
            missing.append(clause)
        for row in supported:
            ambiguous |= row.pop("_ask_condition", False)
            coord = row["citation"]["line_start"], row["citation"]["column"]
            previous = selected.get(coord)
            if previous and previous.get("matched_condition") != row.get("matched_condition"):
                row.pop("matched_condition", None)
            selected[coord] = row
    # A coordinated request can name two modes of one row in separate clauses.
    # Avoid highlighting just the first one as the answer to the entire request.
    if len(groups) > 1 and len(selected) == 1:
        row = next(iter(selected.values()))
        match = _normalize(row.get("matched_condition"))
        value = _normalize(row["value"])
        if match and any(
            w in value and w not in match for w in re.findall(r"(?=([\u3400-\u9fff]{2}))", text)
        ):
            row.pop("matched_condition", None)
    return (
        [selected[coord] for coord in sorted(selected)],
        missing,
        ambiguous,
        facts,
        len(groups),
    )


_CONTINUATION = re.compile(r"^\s*(?:约为?|大约|为|相当于|达到|低至|高达|约等于|典型值为|≈)\s*[+-]?\d")


def _statements(snippet, quantitative):
    for sentence in re.split(r"[。！？；;\n]", snippet):
        if re.match(r"^\\?#[>!?+]", sentence):
            sentence = sentence.partition("|")[2] or sentence
        if not sentence or "|" in sentence or sentence.startswith("#"):
            continue
        # Don't borrow a measurement from the next interface or operating
        # point. A single value may still rely on an introductory clause.
        points = (
            [clause for point in technical._segments(sentence) for clause in re.split("[,，]", point)]
            if quantitative
            else []
        )
        interfaces = {
            word
            for part in points
            for word in _parts(_normalize(part))
            if technical.interface_word(word)
        }
        if len(interfaces) > 1 or sum(bool(_VALUE.search(_reading(p))) for p in points) > 1:
            for i, part in enumerate(points):
                yield part
                # A value-led continuation can quantify the preceding noun,
                # even if its clause mentions an angle or model number.
                # Never join a new port, subject, or operating mode.
                if (
                    i
                    and _CONTINUATION.match(part)
                    and not _parts(_normalize(part))
                    and not _MODE.search(part)
                    and not re.search("另一|其他|其它|对应的?是.{0,8}(?:设备|型号|接口)", part)
                ):
                    yield points[i - 1] + "，" + part
        else:
            yield sentence


def _passage_score(query, rows, units, quantitative, keys):
    """Rank by distinct, locally rare phrases in one affirmative source sentence."""
    words = _words(_FILL.sub(" ", _normalize(technical.hints(query))))
    subjects = _subjects(query)
    # A shared substring such as 接口 does not tie a count of network
    # ports to a question about the number of video interface chips.
    counted = re.fullmatch(r"(.{2,})(?:数量|个数)[?。!]*", _compact(query)) if not keys else None
    stats = Counter()
    candidates = []
    for rank, row in enumerate(rows):
        if row["type"] != "passage" or _SKIP.search(fold(row.get("heading"))):
            continue
        seen = set()
        for sentence in _statements(row["snippet"], quantitative):
            if keys and not QUESTIONS[keys[0]].search(sentence):
                continue
            text = _reading(sentence)
            if counted and counted[1] not in _compact(text):
                continue
            hits = words & _words(text)
            seen |= hits
            if hits <= subjects or not _technical(query, text, units):
                continue
            if quantitative and (
                not _VALUE.search(text) or re.search("暂无|未知|未测|不提供|待确认", text)
            ):
                continue
            if len(words) > 1 and len(hits) < 2 and max(map(len, hits)) < 3:
                continue
            candidates.append((rank, hits))
        stats.update(seen)
    scores = {}
    for rank, hits in candidates:
        score = sum(len(word) / stats[word] for word in sorted(hits))
        scores[rank] = max(scores.get(rank, 0), score)
    return sorted(scores, key=lambda i: (-scores[i], i))


_COUNT_PHRASE = re.compile(
    r"([\u3400-\u9fff]{0,16}?)(?:一共|总共|总计)?(?:有|配有|带有|能支持|支持)?"
    r"(?:几|多少)([个路])([\u3400-\u9fff]{2,16})?"
)
_COUNT_LABEL = re.compile(r"([\u3400-\u9fff]{2,16}?)(?:数量|个数)(?:是多少|是什么|多少)?")
_COUNT_QUALIFIER = re.compile(r"不|未|没有|[和与及或]|排除|模式|状态|最大|最小|最多|最少|每")
_COUNT_SUFFIX = re.compile(r"(?:数量|个数|(?<![参系指常])数)$")
_SIMPLE_COUNT = re.compile(
    # A parenthesis may list terminal labels. Do not admit arbitrary
    # prose, since it could limit this reading to one option or mode.
    rf"(\d{{1,9}})\s*(?:个|路|通道|[x×]\s*(?:\([a-z ,、/-]{{2,36}}{_PORT}\))?)?"
)


def count_noun(query):
    """An unqualified count, preserving the entire noun on either side of 几个/几路."""
    text = re.sub(r"\s+", "", fold(query)).strip("?!。").removeprefix("请问").removeprefix("的")
    if match := _COUNT_PHRASE.fullmatch(text):
        before, measure, after = match.groups("")
        if before and after and after != "通道":
            return None
        noun = before.removesuffix("的") + after
        if measure == "路" and not noun.endswith("通道"):
            noun += "通道"
    elif match := _COUNT_LABEL.fullmatch(text):
        noun = match[1].removesuffix("的")
    else:
        return None
    if (
        len(noun) < 2
        or noun in _BASIC
        or _MODE.fullmatch(noun)
        or _FEATURE.search(text)
        or _COUNT_MODE.search(text)
        or _SWITCH.search(text)
        or _COUNT_QUALIFIER.search(text)
    ):
        return None
    return noun


def _count_fields(noun, facts):
    """A printed count must describe this exact noun, including its qualifiers."""
    rows = []
    totals = {}
    qualified = False
    conflict = False
    for row in facts:
        label = _normalize(row["attribute"]).replace(" ", "").removeprefix("支持")
        stem = _COUNT_SUFFIX.sub("", label)
        if stem == label or not stem.endswith(noun):
            continue
        prefix = stem.removesuffix(noun)
        if _MODE.fullmatch(prefix):
            qualified = True
        # Only 通道 can be left implicit by the classifier 路. A
        # generic channel request must still distinguish competing rows.
        elif prefix and (
            noun != "通道"
            or any(
                pattern.search(prefix)
                for pattern in (_MODE, _PER, _COUNT_MODE, _SWITCH, _COUNT_QUALIFIER)
            )
        ):
            return [], False
        value = fold(row["value"])
        if (
            row["unit"]
            or row["condition"]
            or not (amount := _SIMPLE_COUNT.fullmatch(value))
            or (not noun.endswith("通道") and re.search("路|通道", value))
        ):
            return [], False
        total = int(amount[1])
        conflict |= totals.setdefault(stem, total) != total
        rows.append(row)
    # A lone qualified count cannot supply a total. Several can be
    # displayed together for clarification before applying the page limit.
    return ([], False) if qualified and len(totals) == 1 else (rows, conflict)


def names_count_field(db, page, rest, noun):
    """Resolve a field-like second name only with its own current specification row."""
    from . import literal, product_pages
    from .knowledge import _fact_results

    if product_pages._shared_page(db, page):
        return False
    scope = {page["asset_id"]: page}
    table = literal._labels(db, scope)
    if not table:
        return False
    # Counts such as 双麦克风 need no separate 数量 field. Reuse the
    # typed quantity checks only for a complete, unqualified component.
    keys = requested_keys(rest, "")
    if (keys == ["microphone_count"] and QUESTIONS["microphone"].fullmatch(noun)) or (
        keys == ["key_count"] and QUESTIONS["key_count"].fullmatch("几个" + noun)
    ):
        rows, _ = _fact_results(db, scope, keys, rest)
        return any(row["origin"] == "spec" for row in rows)
    fields, _ = _count_fields(noun, (row for group in table.values() for row in group))
    return bool(fields)


def _type_fields(query, facts):
    """Resolve a grammatical head against an actual printed field, for review only."""
    text = query.strip(" ?。!").removeprefix("的").strip()
    # A setup phrase before 哪种 can share words with other rows (e.g. a
    # power supply's voltage). Only the complete following noun names the type.
    match = re.search(r"(?:哪一?种|什么类型的)([\u3400-\u9fff]{2,16})$", text)
    if not match or _parts(text) or _FEATURE.search(text) or _SWITCH.search(text):
        return []
    noun = match[1]
    if noun in _BASIC or _MODE.fullmatch(noun):
        return []
    fields = []
    for row in facts:
        if row["origin"] != "spec":
            continue
        label = _normalize(row["attribute"]).replace(" ", "").removeprefix("支持")
        if not label.endswith((noun + "类型", noun + "种类")):
            continue
        if (
            label[:-2] != noun
            or row["condition"]
            or fields
            or re.search("暂无|未知|待确认", row["value"])
        ):
            return []
        fields.append(row)
    return fields


def _table_excerpts(query, pool, facts, units, quantitative, *, nominal=None):
    """Preserve relevant FTS hits when the question paraphrases a field.

    A measurement in a two-column specification can be worth reading
    without establishing a unique attribute mapping. Do not use arbitrary
    Markdown or comparison columns as a surrogate for a product spec.
    """
    by_line = {
        (row["citation"]["asset_id"], row["citation"]["line_start"]): row
        for row in facts
        if row["origin"] == "spec" and row["citation"]["column"] == 2
    }
    wanted = _words(_FILL.sub(" ", query)) - _subjects(query)
    parts = _parts(query)
    axes = set(_FEATURE.findall(query)) | set(_DIMENSION.findall(query))
    short = re.search(r"多([长宽高厚深])", query)
    if not wanted and len(parts) < 2 and not _VERSION.search(query):
        return []
    # If the request names a component documented by a different row,
    # a shared measurement name must not silently change that component.
    anchors = {
        word
        for row in by_line.values()
        for word in wanted & _words(_normalize(row["attribute"]))
        if len(word) == 2
        and _CJK.fullmatch(word)
        and not (_MODE.fullmatch(word) or _FEATURE.fullmatch(word))
    }
    if nominal and not quantitative:
        # Demote setup words only when they occur exclusively in labels
        # about this noun. Another named component remains mandatory.
        noun = _normalize(nominal[0]["attribute"])[:-2].removeprefix("支持").strip()
        labels = [_normalize(row["attribute"]) for row in by_line.values()]
        anchors = {w for w in anchors if any(w in label and noun not in label for label in labels)}
    candidates = []
    cues = []
    for hit in pool:
        loc = hit["citation"]
        if (
            hit["type"] != "passage"
            or loc["line_start"] != loc["line_end"]
            or _SKIP.search(fold(hit["heading"]))
        ):
            continue
        row = by_line.get((loc["asset_id"], loc["line_start"]))
        if not row or row["attribute"] not in hit["snippet"] or row["value"] not in hit["snippet"]:
            continue
        label = _normalize(row["attribute"])
        shared = wanted & _words(label)
        # Generic fields may spell out a feature only in their values.
        value = _reading(row["value"])
        if nominal and row not in nominal:
            continue
        if not anchors <= _words(label + " " + value):
            continue
        phrases = wanted & _words(value)
        if not all(axis in label + value for axis in axes):
            continue
        # Linear units alone do not establish the requested axis. In
        # particular, a rate in mm/s isn't evidence of a width in mm.
        if short and (length := _LINEAR.search(value)):
            if (length[1] or _SPEED.search(label)) and not (short[1] == "高" and _SPEED.search(query)):
                continue
            printed = _DIMENSION.findall(label) + re.findall("高度|深度", label)
            if printed and not any(short[1] in axis for axis in printed):
                continue
        # A mode alone ("输入", "空载", etc.) is not the requested property.
        distinct = any(not _MODE.fullmatch(w) for w in shared | {w for w in phrases if len(w) >= 3})
        if not distinct and not (
            (len(parts) > 1 and _has_parts(query, label))
            or (_VERSION.search(query) and _versioned(parts, value))
            or (units and set(_MODE.findall(query)) & set(_MODE.findall(value)))
        ):
            continue
        check = dict(row)
        # In a free-text request the words next to 多少 can be discourse
        # rather than the attribute. A complete field, or a distinct field
        # phrase with a compatible quantity, is enough to show the row.
        # Retain literal identifiers, dimensions and state checks per value.
        focus = _contains(_compact(query), _compact(label)) or (
            distinct and (len(shared | phrases) > 1 or any(len(w) >= 3 for w in shared | phrases))
        )
        asked = label if nominal and quantitative else query
        if not _fact_support(check, asked, units, quantitative, exact_label=focus) or check.get(
            "_ask_condition"
        ):
            continue
        candidates.append({**hit, "review_required": True})
        cues.append(shared | phrases)
    if nominal:
        # Do not turn a truncated evidence pool into a unique answer.
        return candidates if len(candidates) == len(nominal) else []
    if quantitative and len(cues) > 1:
        # Show a single row only when it covers every phrase matched by
        # the others plus some additional words from this question. Two
        # equal or incomparable matches still require clarification.
        for i, words in enumerate(cues):
            if all(other < words for j, other in enumerate(cues) if i != j):
                return [candidates[i]]
    return candidates


def _other_fields(db, scope, source, selected, missing):
    """Match each remaining request independently using distinct cited rows."""
    from .knowledge import _passages, _terms

    taken = {r["citation"]["line_start"] for r in selected}
    excerpts = []
    for clause in missing:
        units, quantitative = _requirements(clause)
        if not quantitative or not _words(_compact(clause)):
            continue
        pool, _ = _passages(db, scope, _terms(clause), _POOL)
        rows = _table_excerpts(clause, pool, source, units, quantitative)
        if len(rows) != 1:
            continue
        (hit,) = rows
        line = hit["citation"]["line_start"]
        if line not in taken:
            excerpts.append(hit)
            taken.add(line)
    return excerpts


def refine(db, scope, rest, keys, mode, response, *, limit=20, required=(), count_page=False):
    """Refine only unambiguous product-page searches, before returning a page.

    The caller must skip unresolved identifiers, partial names, explicit
    attributes and API/procedure requests. Never broaden an established scope.
    """
    resolved = response.get("resolved_filters", {})
    if (
        mode != "search"
        or len(scope) != 1
        or not rest.strip()
        or len(rest) > 256
        or not (resolved.get("product") or resolved.get("sku"))
        or any(k in resolved for k in ("products", "series", "attribute"))
        or response.get("degraded")
        or response["outcome"] not in ("found", "not_found", "insufficient_evidence")
        or (keys and (len(keys) != 1 or keys[0] not in _TOPICS))
        or technical.tare(rest)
    ):
        return response
    sid, asset = next(iter(scope.items()))
    owner = asset.get("product")
    if not owner or asset["collection"] != "products-docs" or resolved.get("product", owner) != owner:
        return response
    text = _normalize(rest)
    if not _CJK.search(text):
        return response
    units, quantitative = _requirements(text)
    rows = response["results"]
    if keys and not quantitative:
        return response
    numeric = _VALUE.search(_PAIR.sub(" ", text))
    if numeric and any(
        r.get("type") == "fact"
        and (
            resolution_grade(_compact(r["attribute"]), r["value"])
            or count_options(_compact(r["attribute"]), r["value"])
        )
        for r in rows
    ):
        # A number in a question is not an observation. The ordinary numeric
        # fast path below must not turn a grade or a choice into a measurement.
        return {**response, "outcome": "insufficient_evidence", "total": 0, "results": []}
    if re.search(r"[a-z_]+\.[a-z_]+", text) or numeric:
        # Do not broaden literal identifiers, quantities or testing conditions.
        return response
    if (
        rows
        and rows[0]["type"] == "fact"
        and len(keys) == 1
        and all(_fact_support(dict(r), text, units, quantitative) for r in rows)
    ):
        return response
    size = db.execute(
        "SELECT num_chunks FROM extracted WHERE asset_id=? AND parser=?", (sid, PARSER_VERSION)
    ).fetchone()
    if (
        not size
        or size[0] > _MAX_CHUNKS
        or db.execute(
            "SELECT 1 FROM facts WHERE asset_id=? LIMIT 1 OFFSET ?", (sid, _MAX_FACTS)
        ).fetchone()
    ):
        return response
    labels, missing, ambiguous, source, groups = _labels(db, scope, text, keys)
    excerpts = []
    if groups > 1 and missing and not (keys or ambiguous or required or _parts(text)):
        # Do not move protocol qualifiers from one sub-question to another.
        excerpts = _other_fields(db, scope, source, labels, missing)
        if len(excerpts) == len(missing):
            missing = []
    if labels:
        facts, conflict = choose_facts(labels, [], rest)
        if required and not {fold(word) for word in required} <= {
            part for row in facts for part in _parts(fold(row["snippet"]))
        }:
            facts = []
        if facts:
            conflict |= _conflicting(facts)
            if excerpts and not conflict:
                facts.extend(excerpts)
                facts.sort(key=lambda r: r["citation"]["line_start"])
            if keys:
                for row in facts:
                    row["matched_key"] = keys[0]
            outcome = "conflict" if conflict else "insufficient_evidence" if missing else "found"
            result = {**response, "outcome": outcome, "total": len(facts), "results": facts}
            if ambiguous and outcome == "found":
                result.update(
                    outcome="ambiguous", clarification="资料列有不同测试条件，请指定需要的工况。"
                )
            return result
    if excerpts:
        return {
            **response,
            "outcome": "insufficient_evidence" if missing else "found",
            "results": excerpts,
            "total": len(excerpts),
        }
    if not keys and rows and rows[0]["type"] == "fact" and not quantitative and not _parts(text):
        return response
    from .knowledge import _passages, _terms

    nominal = []
    count_conflict = False
    lookup = text
    if groups == 1 and not (keys or required or units):
        if count_page and quantitative and (noun := count_noun(text)):
            nominal, count_conflict = _count_fields(noun, (r for r in source if r["origin"] == "spec"))
            if nominal:
                lookup = noun
        elif not quantitative:
            nominal = _type_fields(text, source)
    pool, total = rows, response["total"]
    if (
        keys
        or (not rows and asks_count(text))
        or (rows and rows[0]["type"] == "fact")
        or len(rows) < min(_POOL, response["total"])
    ):
        terms = _terms(rest + " " + lookup if lookup != text else rest)
        pool, total = _passages(db, scope, terms, max(_POOL, limit), required=required)
    # Evaluate the leading table excerpt and the best sentence before
    # pagination. A row retrieved by FTS is not an inferred fact.
    nearby = []
    if not keys and (groups == 1 or len(_parts(text)) >= 2):
        nearby = _table_excerpts(lookup, pool[:_POOL], source, units, quantitative, nominal=nominal)
    matched = _passage_score(text, pool[:_POOL], units, quantitative, keys)
    if nearby and (nominal or not matched or nearby[0]["citation"] == pool[0]["citation"]):
        result = {**response, "outcome": "found", "total": len(nearby), "results": nearby}
        if count_conflict:
            return {**result, "outcome": "conflict"}
        if len(nearby) > 1 and quantitative:
            result.update(
                outcome="ambiguous", clarification="有多行相关规格，请确认所需的字段和适用条件。"
            )
        return result
    if matched:
        ordered = [pool[i] for i in matched]
        if not quantitative:
            ordered.extend(r for i, r in enumerate(pool) if i not in matched)
        if keys:
            for row in ordered:
                row["matched_keys"] = keys
        return {
            **response,
            "outcome": "found",
            "total": len(ordered) if quantitative else total,
            "results": ordered,
        }
    if quantitative or nominal:
        return {**response, "outcome": "insufficient_evidence", "total": 0, "results": []}
    if _subjects(text) or (
        _parts(text) and not any(_parts(text) <= _parts(fold(row["snippet"])) for row in pool[:_POOL])
    ):
        return {**response, "outcome": "not_found", "total": 0, "results": []}
    return response


# Full, single-property questions only. A qualifier must also occur in
# the value, e.g. a nominal communication rate does not establish a maximum.
_TRANSLATED = (
    (
        r"(?:which|what)(?:is(?:the)?)?audiocodec(?:chip)?(?:ison|doesuse|isusedby|isusedon|on|doesituse|isused)?",
        r"音频编解码(?:芯片|器)|audiocodec",
        r"[a-z][a-z0-9-]*[0-9][a-z0-9-]*",
    ),
    (
        r"(?:の)?(?:電源電圧|供給電圧|供電電圧)(?:は)?(?:何(?:v|ボルト)|いくつ)?(?:ですか|でしょうか)?|(?:what(?:is)?(?:the)?)?supplyvoltage(?:of|for)?",
        r"供电电压|电源电压",
        r"\d+(?:\.\d+)?(?:v?[~–-]\d+(?:\.\d+)?)?v",
    ),
    (
        r"(?:最高|最大)(?:通信|通讯)(?:速率|速度)(?:是多少|为多少|多少|有多快)?",
        r"通[讯信]速率",
        r"(?:高达|最大|最高|≤|upto)\d+(?:\.\d+)?[kmg]?(?:bps|bit/s)",
    ),
    (
        r"外接dc电源(?:的)?电压范围(?:是多少|为多少|多少)?",
        r"外接dc电源(?:电压)?",
        r"\d+(?:\.\d+)?v?[~–-]\d+(?:\.\d+)?v",
    ),
)


def table_prompt(rest):
    q = re.sub(r"\s+", "", fold(rest)).removeprefix("请问").removeprefix("的").rstrip("?。")
    return next(
        ((label, value) for pattern, label, value in _TRANSLATED if re.fullmatch(pattern, q)), None
    )


def table_answer(db, page, prompt):
    """Require one primary spec cell. Return the published line, never a converted value."""
    from .knowledge import _passage

    sid = page["asset_id"]
    label, value = prompt
    rows = [
        r
        for r in db.execute("SELECT * FROM facts WHERE asset_id=? AND origin='spec'", (sid,))
        if re.fullmatch(label, re.sub(r"\s+", "", fold(r["attribute"])))
    ]
    if len(rows) != 1:
        return None
    fact = rows[0]
    if (
        fact["cell_column"] != 2
        or fact["condition"]
        or not re.fullmatch(value, re.sub(r"\s+", "", fold(fact["value"])))
    ):
        return None
    row = db.execute(
        "SELECT * FROM chunks WHERE asset_id=? AND line_start=? AND line_end=line_start",
        (sid, fact["line"]),
    ).fetchone()
    if (
        not row
        or fact["attribute"] not in row["snippet"]
        or fact["value"] not in row["snippet"]
        or _SKIP.search(row["heading"])
    ):
        return None
    hit = _passage(page, row, 1.0, {}, chunk_id=row["id"])
    hit["review_required"] = True
    return hit
