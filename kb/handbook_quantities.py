"""Exact, local evidence for measurements in an engineering requirement."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, localcontext
from functools import lru_cache
from typing import NamedTuple

# Convert by exact factors without rounding printed decimals.
# In particular a baud is not a bit/s, and a power is not an energy.
UNITS = {
    name: (base, Decimal(str(factor)))
    for base, factor, names in (
        ("s", "1e-9", "ns 纳秒"),
        ("s", "1e-6", "μs us 微秒"),
        ("s", "1e-3", "ms 毫秒"),
        ("s", 1, "s sec secs second seconds 秒 秒钟"),
        ("s", 60, "min mins minute minutes 分钟"),
        ("s", 3600, "h hr hrs hour hours 小时"),
        ("s", 86400, "day days 天"),
        ("s", 604800, "week weeks 周"),
        ("米", "1e-6", "μm um 微米"),
        ("米", "1e-3", "mm 毫米"),
        ("米", "1e-2", "cm 厘米"),
        ("米", 1, "m 米 meter meters metre metres"),
        ("米", 1000, "km 千米 公里"),
        ("m/h", 3600, "m/s 米/秒"),
        ("m/h", 1000, "km/h 公里/小时"),
        ("v", 1, "v 伏 伏特 volt volts"),
        ("v", "1e-3", "mv 毫伏"),
        ("v", "1e-6", "μv uv 微伏"),
        ("v", 1000, "kv 千伏"),
        ("a", 1, "a 安 安培 amp amps"),
        ("a", "1e-3", "ma 毫安"),
        ("a", "1e-6", "μa ua 微安"),
        ("w", 1, "w 瓦 瓦特 watt watts"),
        ("w", "1e-3", "mw 毫瓦"),
        ("w", "1e-6", "μw uw 微瓦"),
        ("w", 1000, "kw 千瓦"),
        ("w", 1000000, "megawatt megawatts 兆瓦"),
        ("ah", 1, "ah 安时"),
        ("ah", "1e-3", "mah 毫安时"),
        ("wh", 1, "wh 瓦时"),
        ("wh", "1e-3", "mwh 毫瓦时"),
        ("wh", 1000, "kwh 千瓦时"),
        ("°c", 1, "°c 摄氏度"),
        ("°f", 1, "°f 华氏度"),
        ("%", 1, "% percent"),
        ("px", 1, "px pixel pixels 像素"),
        ("px", 10000, "万像素"),
        ("px", 1000000, "mp megapixel megapixels"),
        ("fps", 1, "fps 帧/秒"),
        ("baud", 1, "baud bd 波特"),
        ("baud", 1000, "kbaud kbd 千波特"),
        ("次", 1, "次 times"),
        ("台", 1, "台"),
        ("hz", "1e-3", "millihz"),
        ("dbm", 1, "dbm"),
        ("ppm", 1, "ppm"),
        ("db", 1, "db"),
        ("lx", 1, "lx lux 勒克斯"),
        ("ω", 1, "ω ohm ohms 欧 欧姆"),
        ("ω", "1e-3", "mω mohm 毫欧 毫欧姆"),
        ("ω", "1e3", "kω kohm 千欧 千欧姆"),
        ("ω", "1e6", "megaohm 兆欧 兆欧姆"),
        ("n", 1, "n 牛顿"),
        ("n", "1e-3", "mn 毫牛顿"),
        ("n", 1000, "kn 千牛顿"),
    )
    for name in names.split()
}
for symbol, cn, exponent in (
    ("", "", 0),
    ("k", "千", 1),
    ("m", "兆", 2),
    ("g", "吉", 3),
    ("t", "太", 4),
):
    scale = 1000**exponent
    UNITS[symbol + "hz"] = UNITS[cn + "赫兹"] = "hz", scale
    for unit in ("bps", "bit/s", "bits/s"):
        UNITS[symbol + unit] = "bps", scale
        if symbol:
            UNITS[symbol + "i" + unit] = "bps", 1024**exponent
    for unit in ("b", "byte", "bytes"):
        UNITS[symbol + unit] = "bit", 8 * scale
        UNITS[symbol + unit + "/s"] = "bps", 8 * scale
        if symbol:
            UNITS[symbol + "i" + unit] = "bit", 8 * 1024**exponent
            UNITS[symbol + "i" + unit + "/s"] = "bps", 8 * 1024**exponent
    UNITS[symbol + "bit"] = UNITS[symbol + "bits"] = "bit", scale
    if symbol:
        UNITS[symbol + "ibit"] = UNITS[symbol + "ibits"] = "bit", 1024**exponent
    UNITS[cn + "字节"] = "bit", 8 * scale
    UNITS[cn + "字节/秒"] = "bps", 8 * scale
    UNITS[cn + "比特/秒"] = "bps", scale

_CN = "零〇一二两三四五六七八九"
_DIGITS = str.maketrans(_CN, "001223456789")
_NUMBER = (
    r"[+-]?(?:(?:(?<!\d,)\d{1,3}(?:,\d{3})++|\d+)(?:\.\d+)?|\.\d+)(?:e[+-]?\d{1,3})?"
    rf"|半|[{_CN}十百千万]{{1,12}}(?:点[{_CN}]+)?"
)
_UNIT = "|".join(sorted(UNITS, key=len, reverse=True))
# A hyphenated identifier is still one token. Battery pack designators
# such as "3S LiPo" describe a cell count, not a duration.
_START = r"(?<![a-zA-Z\d_.])(?<![a-zA-Z\d_]-)"
_PACK = r"(?!\d{1,2}s\s*(?:锂|电池|电芯|li[- ]?(?:ion|po)|battery|cells?|pack))"
QUANTITY = re.compile(rf"{_START}{_PACK}({_NUMBER})\s*({_UNIT})(?![a-z\d_]|/[a-z])")
_RANGE = re.compile(
    rf"{_START}([+-]?\d+(?:\.\d+)?)\s*({_UNIT})?\s*(?:~|–|—|…+|-|至|到)\s*"
    rf"([+-]?\d+(?:\.\d+)?)\s*({_UNIT})(?![a-z\d_]|/[a-z])",
    re.IGNORECASE,
)
# Only the last numeric segment is needed to preserve B/b. Never scan
# arbitrarily many separators and digits at every offset of a CSV row.
_SIZE = re.compile(rf"{_START}(\d+(?:[.,]\d+)?\s*)([kKmMgGtT]i?)?([Bb])((?:/|p)[sS])?(?![a-zA-Z0-9])")


def before_fold(text):
    # "the same device" isn't a count requirement. A cadence question
    # asks for an interval, not proof of a one-event sampling plan.
    text = re.sub(r"同一台", "同台", text)
    text = re.sub(r"(上|下|前)一次(?=[的结测显记读采])", r"\1次", text)
    text = re.sub(r"正负(?=\s*\d)", "±", text)
    text = re.sub(
        r"((?:多久|多长时间|几分钟|几秒).{0,5}(?:测量?|读[取数]?|采样?|记录|扫描|检查))一次",
        r"\1",
        text,
    )
    if not text or not re.search(r"\d|百分之", text):
        return text

    # Preserve bit/byte distinctions before the search vocabulary is case-folded.
    def size(m):
        prefix = m[2] or ""
        bit = m[3] == "b"
        return m[1] + prefix + ("bit" if bit else "byte") + ("/s" if m[4] else "")

    value = " ".join(unicodedata.normalize("NFKC", text).split()).replace("− ", "-").replace("−", "-")
    if "/" in value:
        value = re.sub(r"(?<=[a-zA-Z]) */ *([sShH])(?![a-zA-Z])", r"/\1", value)
    if "h" in value or "H" in value:
        value = re.sub(
            r"(?<![a-z])([mk]?[wa])(?: *[·⋅] *| +)h(?![a-z])", r"\1h", value, flags=re.IGNORECASE
        )
    if "b" in value or "B" in value:
        value = _SIZE.sub(size, value)
    if "MΩ" in value or "Mohm" in value:
        value = re.sub(rf"{_START}(\d+(?:\.\d+)?)\s*M(?:Ω|ohms?)(?![a-zA-Z])", r"\1 megaohm", value)
    if "MW" in value:
        value = re.sub(rf"{_START}(\d+(?:\.\d+)?)\s*MW(?![a-zA-Z])", r"\1 megawatt", value)
    if "mHz" in value:
        value = re.sub(rf"{_START}(\d+(?:\.\d+)?)\s*mHz(?![a-zA-Z])", r"\1 millihz", value)
    if "," in value:
        value = re.sub(r"(?<![a-z0-9.,])0,(\d+)(?![\d,])", r"0.\1", value, flags=re.IGNORECASE)
        value = re.sub(r"(?<![a-z0-9.,])(\d+),(\d{1,2})(?![\d,])", r"\1.\2", value, flags=re.IGNORECASE)
    if re.search(r"温度|温升|气温|temperature", value, re.IGNORECASE):
        value = re.sub(r"(\d)\s*度(?!角)", r"\1°C", value)
    # Only expand a pair marked as a resolution or explicitly unit-bearing.
    pixels = r"(?:px|pixels?|像素)"
    if re.search(r"分辨率|resolution", value, re.IGNORECASE):
        pixels += "?"
    value = re.sub(
        rf"{_START}(\d+)\s*[x×*]\s*(\d+)\s*{pixels}(?![a-z0-9])",
        r"宽度 \1 px 高度 \2 px ",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"°\s+[cC]\b", "°c", value, flags=re.ASCII)
    value = re.sub(rf"百分之\s*({_NUMBER})", r"\1%", value)
    if re.search(r"[~–—…至到-]", value):
        value = _RANGE.sub(lambda m: f"下限 {m[1]} {m[2] or m[4]} 上限 {m[3]} {m[4]}", value)
    return re.sub(
        r"(波特率|baud ?rate)(\s*(?:为|是|[:=])?\s*)(\d+(?:,\d{3})*)(?![\d.]|,\d|\s*(?:[a-z]|波特))",
        r"\1\2\3 baud",
        value,
        flags=re.IGNORECASE,
    )


def _decimal(number):
    if number == "半":
        return Decimal("0.5")
    number = number.translate(_DIGITS).replace(",", "")
    if not set(number).intersection("十百千万点"):
        return Decimal(number)
    whole, _, fraction = number.partition("点")
    value = part = digit = 0
    for ch in whole:
        if ch == "万":
            value, part, digit = (part + digit) * 10000, 0, 0
        elif ch in "十百千":
            part += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
            digit = 0
        else:
            digit = int(ch)
    return Decimal(str(value + part + digit) + "." + fraction)


def measure(match):
    base, factor = UNITS[match[2]]
    with localcontext() as ctx:
        ctx.prec = len(match[1]) + 20
        return _decimal(match[1]) * factor, base


# A field is bound to its own value. Prefer the nearest label of each kind:
# a heading for one channel cannot override another explicitly named channel.
_FIELDS = tuple(
    re.compile("|".join(f"(?P<f{i}>{pattern})" for i, pattern in enumerate(group)), re.ASCII)
    for group in (
        (r"输入|\binput\b", r"输出|\boutput\b"),
        ("充电", "放电"),
        ("待机|standby", "关机|掉电", "开机", "睡眠|休眠", "工作状态"),
        ("恒流", "恒压"),
        ("平均|均值|average|mean", "峰峰|peak.to.peak", "峰值|peak"),
        ("环境温度|ambient", "表面温度|surface", "芯片温度", "储存|存储温度", "工作温度"),
        ("写入|写速|write", "读取|读速|read"),
        ("接收|下行|下载|download|receive", "发送|上行|上传|upload|transmit"),
        ("丢包率|packet loss", "收包率", "误码率", "成功率", "有效包率", "湿度|humidity"),
        ("重连", "配对", "响应", "脉宽|脉冲宽度", "延时|延迟|latency", "间隔|interval", "超时|timeout"),
        ("误差|偏差|精度|error", "高度|height", "宽度|width", "长度|length"),
        ("纹波|ripple", "压降", "过压", "欠压"),
        ("满载", "空载", "轻载"),
        ("衰减|attenuation", "增益|gain"),
        ("tcp", "udp"),
        (r"蓝牙|\bble\b", "wifi", "以太网"),
    )
)
_RAIL = re.compile(r"\b(?:[ad]?(?:vdd|vss)|vcc|vbat|vbus)[a-z0-9]*\b", re.ASCII)
_CHANNEL = re.compile(r"(?:通道|channel|ch)\s*([a-z]|\d{1,3})(?![a-z0-9])", re.ASCII)
_BOUND = re.compile(
    r"(?P<le><=|≤|≦|小于等于|不(?:得|能|应当?|可以?|允许)?(?:超过|大于|高于)|至多|最多|at most|up to|not? (?:more|higher) than|less than or equal to)"
    r"|(?P<ge>>=|≥|≧|大于等于|不(?:得|能|应当?|可以?|允许)?(?:少于|低于|小于)|至少|最少|at least|not? (?:less|lower) than|greater than or equal to)"
    r"|(?P<lt><|小于|少于|低于|less than|below)"
    r"|(?P<gt>>|超过|大于|高于|more than|greater than|above)"
    r"|(?P<max>上限|最高|最大|\bmax(?:imum)?\b)"
    r"|(?P<min>下限|最低|最小|\bmin(?:imum)?\b)"
    r"|(?P<eq>恰好|正好|等于|必须为|固定为|exactly|==)|(?P<tol>±|\+/-)",
    re.ASCII,
)
_AFTER = re.compile(r"^\s*(?:(?P<le>以下|以内|之内)|(?P<ge>以上))")
_BREAK = re.compile(r"[;。?|,、]|!(?!=)|\.(?=\s)|并且|同时|\band\b", re.ASCII)
_SENTENCE = re.compile(r"[;。!?|]|(?<!e\.g)\.(?=\s)")
_EXAMPLE = re.compile(r"示例|例如|举例|样例|比如|举个例|为例|(?<!比)例:|example|e\.g\.|for instance")
_NEGATED = re.compile(r"并非|(?<!是)不是|而非|不等于|禁止使用|不应为|≠|!=|not equal")
_OPTION = re.compile(
    r"非强制|非要求|仅[供作]参考|for reference only|参考值|可选|建议|推荐|典型|假设|不(?:要求|规定|强制|作为)|"
    r"optional|suggested|recommended|typical|not required"
)
_MUST = re.compile(
    r"必须|强制|要求|规定|验收|门槛|达标|限值|统一|合格|标准|判据|must|require|shall|limit"
)
_ALL = re.compile(r"所有(?:型号|机型|产品|设备)|全部(?:型号|机型|产品|设备)|一律|统一限定|all models")
_ASK = re.compile(
    r"多少|多大|百分之几|几(?:秒|分钟|小时|天|台|次|米|瓦|度)|多久|多长|阈值|上限|下限|限值|\bhow (?:much|many|long|fast|far|hot)\b",
    re.ASCII,
)
_KINDS = tuple(
    (re.compile(label), units)
    for label, units in (
        ("(?<!成)功率|功耗|瓦|power|watts?", "w dbm"),
        ("电流", "a"),
        ("电压|压降|纹波", "v"),
        ("容量", "bit ah wh"),
        ("文件大小|附件大小|存储容量|字节|bytes?", "bit"),
        ("电池容量|安时", "ah wh"),
        ("温度|温升|摄氏度|temperature|how hot", "°c °f"),
        ("时长|延迟|重连时间", "s"),
        ("距离|测距|高度|毫米|多少米|how far", "米"),
        ("百分比|百分之几|多少%|丢包率|收包率|成功率|湿度|percent", "%"),
        ("分辨率|像素|pixel", "px"),
        ("帧率|fps", "fps"),
        ("波特率|baud", "baud"),
        ("照度|光照|lux", "lx"),
        ("阻值|电阻|阻抗", "ω"),
        ("拔脱力|插拔力|拉力|推力|多少力|多大力", "n"),
        ("吞吐|读速|写速|读写速度|带宽|throughput", "bps"),
        ("速度|速率|how fast", "bps m/h"),
    )
)


# Require compatible dimensions only for a field directly naming the
# quantity. In "功率测试 12 min" the duration describes a test, not power.
_DIMENSION = {
    "电压": {"v"},
    "电流": {"a"},
    "功率": {"w", "dbm"},
    "成功率": {"%"},
    "温度": {"°c", "°f"},
    "时长": {"s"},
    "文件大小": {"bit"},
    "上传速度": {"bps"},
    "下载速度": {"bps"},
    "吞吐": {"bps"},
    "帧率": {"fps"},
}
_NAMED_VALUE = re.compile(
    r"(" + "|".join(_DIMENSION) + r")(?:\s|为|是|须|必须|要求|限制?值|阈值|[:=])*$"
)


class _Fact(NamedTuple):
    value: Decimal | None
    unit: str
    fields: frozenset
    bound: str | None
    example: bool
    optional: bool


def _fact(value, unit, left, right, example=False):
    fields = set()
    if unit.startswith("°"):
        fields.add(("rise", bool(re.search("温升|temperature rise", left))))
    for group, pattern in enumerate(_FIELDS):
        matches = list(pattern.finditer(left))
        if matches:
            fields.add((group, matches[-1].lastgroup))
    for name, pattern in (("rail", _RAIL), ("channel", _CHANNEL)):
        if ids := pattern.findall(left):
            fields.add((name, ids[-1]))
    bounds = list(_BOUND.finditer(left))
    post = _AFTER.match(right)
    bound = post.lastgroup if post else bounds[-1].lastgroup if bounds else None
    return _Fact(
        value,
        unit,
        frozenset(fields),
        bound,
        bool(example or _EXAMPLE.search(left + right)),
        bool(_OPTION.search(left + right)),
    )


def _facts(text, subject=""):
    subject = _fact(None, "", subject, "").fields if subject else ()
    points = list(QUANTITY.finditer(text))
    example = False
    for i, point in enumerate(points):
        start = points[i - 1].end() if i else 0
        end = points[i + 1].start() if i + 1 < len(points) else len(text)
        prefix = text[start : point.start()]
        left = _BREAK.split(prefix)[-1]
        if _SENTENCE.search(prefix) or re.search("正式|实际要求|判定标准", left):
            example = False
        example = example or _EXAMPLE.search(_SENTENCE.split(prefix)[-1])
        suffix = text[point.end() : end]
        if re.match(r"^\s*,\s*(?:仅[供作是为]|示例而已|example only|for reference only)", suffix):
            suffix = suffix.lstrip(" ,")
        right = _BREAK.split(suffix, maxsplit=1)[0]
        # A trailing label belongs to this value only when there isn't
        # another value in the same clause to which it may belong.
        if _NEGATED.search(left):
            continue
        value, unit = measure(point)
        label = _NAMED_VALUE.search(_BOUND.sub("", left[-40:]))
        relative = unit in {"%", "ppm"} and re.search(r"±|\+/-", left)
        if label and unit not in _DIMENSION[label[1]] and not relative:
            continue
        if end == len(text) or right != suffix:
            left += " " + right
        fact = _fact(value, unit, left, right, example)
        if subject:
            # The named feature can give a channel its context. It never
            # provides a number and cannot replace an explicit field.
            claimed = {group for group, _ in fact.fields}
            inherited = {pair for pair in subject if pair[0] not in claimed}
            fact = fact._replace(fields=fact.fields | inherited)
        yield fact


@lru_cache(maxsize=256)
def _needs(query):
    required = list(_facts(query))
    # An unrecognised unit immediately following an explicit bound cannot
    # silently turn a numeric claim into an ordinary keyword search.
    unparsed, count = QUANTITY.subn("#", query)
    if len(required) != count:  # Never drop a negated or dimensionally inconsistent claim.
        return None
    if any(re.match(r"\s*[:=]?\s*[+-]?\d", unparsed[m.end() :]) for m in _BOUND.finditer(unparsed)):
        return None
    if not _ASK.search(query):
        return required
    for part in _BREAK.split(query):
        if not _ASK.search(part) or QUANTITY.search(part):
            continue
        # An explicitly unspecified limit is not a request for a number.
        if re.search(r"(?:未|没(?:有)?)(?:设|规|确)?定(?:上限|下限|阈值)", part) and not re.search(
            r"多少|多大|几|多久", part
        ):
            continue
        if re.search(r"多久|多长时间|(?:几|多少)\s*(?:秒|毫秒|分钟|小时|天|周)|how long", part):
            required.append(_fact(None, "s", part, ""))
        else:
            for label, units in _KINDS:
                if label.search(part):
                    required.append(_fact(None, units, part, ""))
    return required


def _matches(need, fact, must):
    if fact.unit not in need.unit.split() or need.value is not None and need.value != fact.value:
        return False
    if not need.fields <= fact.fields or fact.example and not need.example:
        return False
    if fact.optional and not need.optional and (must or need.bound):
        return False
    if not need.bound or need.bound == fact.bound:
        return True
    if not fact.bound:
        return need.value is None or need.bound == "eq"
    return (need.bound == "max" and fact.bound in ("lt", "le")) or (
        need.bound == "min" and fact.bound in ("gt", "ge")
    )


def _deferred_limit(need, query, passage):
    # The source may delegate a bound to a project specification.
    # It can answer which limit governs, never its numeric value.
    if need.value is not None or need.fields or need.bound not in ("max", "min"):
        return False
    if "bps" not in need.unit or not re.search("按哪|按什么|依哪|以哪|按谁", query):
        return False
    word = "下限" if need.bound == "min" else "上限"
    return bool(
        re.search(
            r"(吞吐|速率|带宽)[^。!?]{0,24}(?:确认书|规格书|任务书|合同|协议书)[^。!?]{0,10}" + word,
            passage,
        )
    )


def supports(query, passage, *, subject=""):
    needs = _needs(query)
    if needs is None:
        return False
    if not needs:
        return True
    if _ALL.search(query) and not _ALL.search(passage):
        return False
    facts = list(_facts(passage, subject))
    must = _MUST.search(query)
    return all(
        any(_matches(need, fact, must) for fact in facts) or _deferred_limit(need, query, passage)
        for need in needs
    )
