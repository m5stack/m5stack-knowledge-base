"""Look up coordinated requests in one current, literal specification table.

Field translations identify column labels, never values. Match the whole
request: do not turn an unknown third requirement into an answer for two.
"""

from __future__ import annotations

import re
from collections import defaultdict

from . import technical
from .parsers_facts import requested_keys
from .source_evidence import FLAGS

# A field can be requested even when it is absent. This is necessary to
# distinguish a one-sided match from a complete specification.
_FIELDS = (
    (r"包装尺寸|package dimensions?", "包装尺寸"),
    (r"产品尺寸|外形尺寸|整机尺寸|(?:overall |product )?dimensions?", r"(?:产品|外形|整机)尺寸"),
    (r"净重|产品重量|net weight", "产品重量|产品净重|净重"),
    (r"毛重|gross weight", "包装重量|毛重"),
    (r"供电电压|电源电压|(?:power )?supply voltage(?: range)?", "供电电压|电源电压"),
    (r"宽电压输入范围|输入电压(?:范围)?|input voltage(?: range)?", "宽电压输入范围|输入电压(?:范围)?"),
    (r"电池容量|battery capacity", "(?:内置)?(?:锂)?电池(?:容量)?"),
    (r"显示屏(?:规格)?|display specifications?", "显示屏|屏幕"),
    (r"(?:屏幕|图像)?分辨率|resolution|pixel count", "(?:屏幕|图像)?分辨率"),
    (r"图像格式|image formats?", "图像格式"),
    (r"色温|colou?r temperature", "色温"),
    (r"光通量|luminous flux(?: in lumens)?", "光通量"),
    (r"峰值亮度|peak brightness(?: in nits)?", "峰值亮度"),
    (r"刷新(?:率|频率)|refresh rates?", "刷新率|刷新频率"),
    (r"传感器(?:型号)?|sensor(?: model)?", "传感器|传感器型号"),
    (r"通信接口|通讯接口|communication interfaces?", "通[信讯]接口"),
    (r"I2C\s*地址|I2C address", "I2C 地址|I2C地址|通[信讯]接口"),
    (r"[拓扩]展接口|expansion (?:ports?|connectors?)", "[拓扩]展接口"),
    (r"音频编解码(?:器|芯片)|audio codec", "音频编解码(?:器|芯片)"),
    (r"音频输出接口|audio output (?:jack|port)", "音频输出接口"),
    (r"存储接口|storage interface", "存储接口"),
    (r"工作温度(?:范围)?|operating temperature(?: range)?", "工作温度(?:范围)?"),
    (r"空载速度|no[- ]load speed", "空载速度"),
    (r"堵转电流|stall current", "堵转电流"),
    (
        r"(?:单个?|每个?)引脚(?:最大)?(?:能)?灌(?:多少)?电流|(?:max(?:imum)? )?sink current per pin",
        "(?:单个?|每个?)引脚最大灌电流",
    ),
    (
        r"(?:单个?|每个?)引脚(?:最大)?(?:能)?拉(?:多少)?电流|(?:max(?:imum)? )?source current per pin",
        "(?:单个?|每个?)引脚最大拉电流",
    ),
    (r"键位数量|按键数量|(?:how many |number of )keys", "键位数量|按键数量"),
    (r"(?:键盘)?扫描频率|(?:keyboard )?scan rate", "键盘扫描频率|扫描频率"),
    (r"采样率|采样频率|sampl(?:e|ing) rate", "采样率|采样频率"),
    (r"供电方式|power supply type", "供电方式"),
    (r"推子行程|滑动行程|slider travel|fader travel", "推子行程|滑动行程"),
    (r"单联电阻(?:阻值)?|single[- ]gang resistance", "单联电阻"),
    (r"动作时间|operate time", "(?:线圈)?动作时间"),
    (r"释放时间|release time", "(?:线圈)?释放时间"),
    (r"MCU(?:\s*型号)?", "MCU"),
    (r"(?:内部|内置)?闪存|(?:internal )?flash(?: memory)?", "闪存|Flash"),
    (r"以太网速率|ethernet speeds?", "网口|以太网速率"),
)
_FIELDS = tuple(
    (re.compile(r"(?<![a-z0-9])(?:" + q + r")(?![a-z0-9])", FLAGS), re.compile(label, FLAGS))
    for q, label in _FIELDS
)

_JOIN = re.compile(r"(?:和|以及|[与及、，,？?]|分别|\b(?:and|both)\b)", FLAGS)
_TOPIC = re.compile(
    r"行程|电阻|动作时间|释放时间|尺寸|重量|[毛净]重|温度|电压|电流|接口|格式|频率|显示屏|分辨率|速[度率]|色温|电池容量|采样率|"
    r"\b(?:formats?|voltage|dimensions?|resolution|rates?|current[s]?|power|"
    r"capacity|weight|connectors?|brightness|temperature|codec|flash|keys|microamps?|speed)\b",
    FLAGS,
)
_ORDER = re.compile(r"顺序|先后|\b(?:order|sequence)\b", FLAGS)
_COMMON_ADDRESS = re.compile(
    r"地址.{0,4}(?:一样|相同|重复|冲突)|(?:相同|一样|重复|同一?).{0,6}地址|"
    r"\b(?:identical|same|duplicate)\b.{0,14}\baddresses?\b",
    FLAGS,
)
_STOP = re.compile(
    r"\b(?:what|which|how|many|much|the|a|an|are|is|and|both|can|does|do|"
    r"its|it|they|of|with|on|in|for|at|built|into|supports?|supported|listed|specified|"
    r"use[ds]?|draws?|have|has|include[ds]?|specs?|specifications?|please|tell|me|show)\b|"
    r"多少|多大|什么|哪些|哪[个款种颗]|规格(?:表|参数)?|参数|各自|分别|请问|请查|查询|想知道|"
    r"线圈|以及|各|里|的|和|与|及|是|为|有|上|在|下|时|板载|板上|支持|列出|标注|标称|用|几|"
    r"[\s?？:：。!！,，、;；()（）]+|[.](?!\d)",
    FLAGS,
)


def interested(q):
    return bool(
        (_ORDER.search(q) and _COMMON_ADDRESS.search(q)) or (_JOIN.search(q) and _TOPIC.search(q))
    )


def _remove_subject(q, asset):
    for name in [asset["product"], *(asset.get("sku") or "").split("/")]:
        if name:
            q = re.sub(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", " ", q, flags=FLAGS)
    return q


def _tables(doc):
    """Index only ordinary two-column rows. No neighbouring variants."""
    heading = ""
    table = None
    fence = None
    for pos, line in enumerate(doc.lines, 1):
        if mark := re.match(r"^\s*(`{3,}|~{3,})", line):
            table = None
            if fence is None:
                fence = mark[1]
            elif mark[1].startswith(fence):
                fence = None
            continue
        if fence:
            continue
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
        if not line.startswith("|") or heading not in {"规格参数", "规格", "产品参数"}:
            table = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2:
            table = None
            continue
        label, value = cells
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            table = defaultdict(list)
            yield table
        elif table is not None and label:
            table[label].append((pos, value))


def _usable(value):
    return (
        value
        and len(value) <= 512
        and not re.fullmatch(
            r"[-. /?–—]+|(?:tbd|n[/ ]?a|unknown|none|nc|待定|暂无|未提供)", value, FLAGS
        )
        and not re.search(r"<(?!br\s*/?>)|\[\[|!\[", value, FLAGS)
    )


def _fields(rest, table):
    wanted = []
    for cue, label in _FIELDS:
        if not cue.search(rest):
            continue
        rest = cue.sub(" ", rest)
        wanted.append(label)
    if not 2 <= len(wanted) <= 3 or _STOP.sub("", rest):
        return None
    selections = []
    for label in wanted:
        hits = [(key, row) for key, rows in table.items() if label.fullmatch(key) for row in rows]
        if len(hits) > 1:
            return None
        if not hits:
            selections.append(None)
            continue
        _, (pos, value) = hits[0]
        valid = _usable(value)
        if "I2C" in label.pattern:
            valid = valid and re.search(r"I2C.*0x[\da-f]{1,2}\b", value, FLAGS)
        if "电池" in label.pattern:
            valid = valid and re.search(r"\d\s*m?Ah\b", value, FLAGS)
        if "网口" in label.pattern:
            valid = valid and re.search(r"\d+\s*(?:M|G|mbps|gbps)\b", value, FLAGS)
        selections.append(pos if valid else None)
    return selections


_STATES = (
    (r"待机|\b(?:standby|idle)\b", "待机"),
    (r"休眠|睡眠|\bsleep\b", "(?:休眠|睡眠)"),
    (r"连续读取|\bcontinuous(?:ly)? read(?:ing|s)?\b", "连续读取"),
    (r"工作|运行|\b(?:operating|working|active)\b", "(?:工作|运行)"),
)
_CURRENT = re.compile(r"电流|\b(?:currents?|microamps?|milliamps?)\b", FLAGS)
_POINT = re.compile(r"(?<![\w./+-])\d+(?:\.\d+)?\s*(?:m?V\b|毫伏|伏)", FLAGS)


def _points_in_value(value, units):
    if not _usable(value) or re.search(r"[~±]|不含|不包括|除外|外接", value, FLAGS):
        return
    for segment in re.split(r"<br\s*/?>", value, flags=FLAGS):
        if len(re.findall(r"\d\s*" + units + r"\b", segment, FLAGS)) != 1:
            continue
        points = technical.points(segment)
        if len(points) <= 1:
            yield segment, points


def _intensities(rest, table, request, units):
    """Require independent support for both brightness or duty settings."""
    target = re.search(
        r"(?P<subject>白灯|红灯|蓝灯|绿灯|背光|LED|RGB|PWM)\s*(?:亮度|占空比)?", rest, FLAGS
    )
    levels = re.findall(r"(?<![.\d])(\d{1,3})\s*%", rest)
    if (
        not target
        or len(request) > 1
        or len(levels) != 2
        or len(set(levels)) != 2
        or not all(0 <= int(x) <= 100 for x in levels)
    ):
        return None
    rest = rest.replace(target[0], " ")
    rest = re.sub(r"\d{1,3}\s*%|工作|\boperating\b", " ", rest, flags=FLAGS)
    if _STOP.sub("", rest):
        return None
    selection = []
    conditions = set()
    for level in levels:
        matches = []
        for key, rows in table.items():
            if key not in {"工作电流", "工作功耗"}:
                continue
            for pos, value in rows:
                for cell, points in _points_in_value(value, units):
                    if request and request != points:
                        continue
                    if target[1].casefold() in cell.casefold() and re.findall(
                        r"(\d+(?:\.\d+)?)\s*%", cell
                    ) == [level]:
                        matches.append(pos)
                        conditions.add(frozenset(points))
        if len(matches) > 1:
            return None
        selection.append(matches[0] if matches else None)
    if len(conditions) <= 1:
        return list(dict.fromkeys(selection))
    return None


def _states(rest, table):
    if not _CURRENT.search(rest):
        return None
    request = technical.points(rest)
    if len(request) > 2 or any(k != "voltage" for k, _ in request):
        return None
    units = r"[μµu]A" if re.search("microamps?", rest, FLAGS) else r"(?:[µμum]?A)"
    if re.search("milliamps?", rest, FLAGS):
        units = "mA"
    rest = _POINT.sub(" ", _CURRENT.sub(" ", rest))
    rest = re.sub(r"(?:状态|模式)|\b(?:mode|state|during)\b", " ", rest, flags=FLAGS)
    if rest.count("%") > 1:
        return _intensities(rest, table, request, units)
    # Percentages and operating roles constrain the active row. A current
    # measured in another role, or at another duty cycle, cannot be substituted.
    duty = re.findall(r"\bPWM\s*(\d{1,3})\s*%", rest, FLAGS)
    roles = re.findall(r"基站|从机|主机", rest)
    if len(duty) + len(roles) > 1:
        return None
    rest = re.sub(r"\bPWM\s*\d{1,3}\s*%|(?:作为)?(?:基站|从机|主机)", " 工作 ", rest, flags=FLAGS)
    states = []
    for cue, state in _STATES:
        if re.search(cue, rest, FLAGS):
            states.append(state)
            rest = re.sub(cue, " ", rest, flags=FLAGS)
    if _STOP.sub("", rest) or len(states) not in (1, 2):
        return None
    if len(request) == 2:
        if len(states) != 1 or roles or duty:
            return None
        targets = [(states[0], {point}) for point in sorted(request)]
    elif len(states) == 2:
        targets = [(state, request) for state in states]
    else:
        return None

    selection = []
    conditions = set()
    for state, voltage in targets:
        active = state == _STATES[-1][1]
        matches = []
        for key, rows in table.items():
            if not re.fullmatch(state + "(?:电流|功耗)", key):
                continue
            for pos, value in rows:
                for cell, points in _points_in_value(value, units):
                    if voltage and voltage != points:
                        continue
                    if active and duty:
                        if not re.search(r"\bPWM\s*" + duty[0] + r"\s*%", cell, FLAGS):
                            continue
                    elif "%" in cell:
                        continue
                    if active and roles:
                        if roles[0] not in cell:
                            continue
                    elif re.search(r"基站|从机|主机", cell):
                        continue
                    matches.append(pos)
                    conditions.add(frozenset(points))
        if len(matches) > 1:
            return None
        selection.append(matches[0] if matches else None)
    if len(request) == 2 or len(conditions) <= 1:
        return list(dict.fromkeys(selection))
    return None


def _order(src, doc, rest):
    # Order matters for colliding bus addresses. A description that mentions
    # multiplexing but omits the sequencing instruction is not sufficient.
    if not (_ORDER.search(rest) and _COMMON_ADDRESS.search(rest)):
        return None
    if re.search(
        r"引脚|电[流压]|频率|示例|接线|库|源码|代码|配置|寄存器|延[迟时]|中断|"
        r"\b(?:pin|voltage|frequency|sample|example|code|driver|configure|register|delay)\b|"
        r"原理图|参数|支持几|数量|上限|版本|型号|需要多少|电阻|功耗|速率|接入几|接几个|距离|最大|最少|最低|"
        r"\b(?:how many|support|chips?|model|rate|speed|maximum|minimum|library|which|how fast)\b|"
        r"0x[0-9a-f]+|\d\s*(?:路|号|个|块)|[a-z]+\d{2,}",
        rest,
        FLAGS,
    ):
        return None
    matches = []
    for n, line in enumerate(doc.lines, 1):
        if (
            _COMMON_ADDRESS.search(line)
            and doc.heading(n) in {"操作说明", "注意事项", "使用说明"}
            and _ORDER.search(line)
            and re.search("通道|信道|channel", line, FLAGS)
            and re.search("轮询|切换|选择|选通|switch|select", line, FLAGS)
            and not re.search("不支持|不能|禁止|无法|不允许", line)
        ):
            matches.append(n)
    if len(matches) == 1:
        pos = matches[0]
        return src.result("address_order", doc.span(pos, pos), complete=True)
    return None


def lookup(src):
    if not interested(src.q):
        return None
    doc = src.single()
    if not doc:
        return None
    rest = _remove_subject(src.q, doc.asset)
    if _ORDER.search(rest):
        return _order(src, doc, rest)
    if not _JOIN.search(rest):
        return None
    # Typed facts own recognized groups, repeated measurements, conflicts,
    # and mixed fact/passage coverage. Never flatten them into plain text.
    keys = technical.properties(rest, requested_keys(rest, ""))
    grouped = len(set(keys)) > 1
    if len(_CURRENT.findall(rest)) > 1 or (
        grouped and not (_CURRENT.search(rest) and _POINT.search(rest))
    ):
        return None
    tables = list(_tables(doc))
    if len(tables) != 1:
        return None
    table = tables[0]
    chosen = _states(rest, table) or _fields(rest, table)
    if not chosen:
        return None
    if grouped:
        # A recognized request may still have *zero* typed hits, e.g. a
        # compact voltage/current cell. Keep the ordinary route whenever
        # it already has a reading or a warning about conflicting values.
        from .retrieval import search

        local = src.body.model_copy(update={"retrieval": "local"})
        native = search(src.store, src.db, src.user, local, "search")
        if native.get("results") or native["outcome"] not in {"insufficient_evidence", "not_found"}:
            return None
    spans = [doc.span(n, n) if n else None for n in chosen]
    return src.result("paired_specs", *spans, complete=all(spans))
