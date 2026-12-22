"""Bind an operation to a unique declaration on an authorized UIFlow2 reference page."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import uiflow_terms
from .parsers import PARSER_VERSION
from .parsers_facts import fold


def _patterns(entries):
    return [(term, re.compile(pattern, re.ASCII)) for term, pattern in entries.items()]


def _terms(patterns, text):
    return {word for word, pattern in patterns if pattern.search(text)}


# These describe the user's request. A component must also be the actual
# subject of an admitted page, and the operation must match its declaration.
_WIDGETS = _patterns(
    {
        "button": "按钮|按键",
        "label": "标签",
        "slider": "滑块|滑条",
        "switch": "开关",
        "canvas": "画布",
        "dropdown": "下拉",
        "roller": "滚轮",
        "checkbox": "复选框",
        "textarea": "输入框|文本框",
        "chart": "图表|折线图",
        "table": "表格",
        "calendar": "日历",
        "image": "图片|图像",
        "bar": "进度条",
        "arc": "圆弧",
    }
)
_PROPERTIES = _patterns(
    {
        "text": "文字|文本|标题|字样|字符串",
        "selected": "选中|选定|当前选项",
        "color": "颜色|字体色|[红蓝绿黄紫白黑灰橙]色",
        "bg": "背景|底色",
        "font": "字体|字号",
        "size": "大小|尺寸|字号",
        "width": "宽度",
        "height": "高度",
        "length": "长度",
        "alignment": "对齐|居中",
        "minimum": "最小|下限",
        "maximum": "最大|上限",
        "value": "数值|当前值|取值|的值|最[大小]值",
        "range": "范围|上下限",
        "option": "选项",
        "count": "数量|总数",
        "px": "像素",
        "opacity": "不透明度|透明度",
        "draw": "批量绘|批量画|批量提交",
        "pin": r"引脚|管脚|\bgpio\b",
        "freq": "频率",
        "bandwidth": "带宽",
        "antenna": "天线",
        "delay": "延时|延迟|等一会|等待时间|间隔",
        "timeout": "超时",
        "preamble": "前导码",
        "status": "状态|是否成功|是否完成",
        "power": "功率",
        "output": "输出|发射功率|发送功率",
        "callback": "回调",
        "timestamp": "时间戳",
        "tx": r"发送|发完|发包|发射|\btx\b",
        "rx": r"接收|收到|收包|收取|\brx\b",
        "battery": "电池|电量",
        "level": "剩余|剩下|电量|百分之|百分比|还剩",
        "charge": "充电",
        "current": "电流",
        "voltage": "电压",
        "deep": "深度睡眠|深睡|深度休眠",
        "light": "浅睡|浅度休眠|轻度睡眠",
        "sleep": "睡眠|休眠|深睡|浅睡",
    }
)
_VERBS = _patterns(
    {
        "get": "读取|读出|获取|获得|拿到|取出|查询|查看|判断|检查|[么何样想][读查]|[么何样]取|返回|还剩|百分之几",
        "set": "设置|设定|修改|改变|调整|调节|[么何样要想]改|改成|注册|写入",
        "start": "开始|启动|连续收|一直收|持续收",
        "stop": "(?:停止|结束)(?!之?后)",
        "add": "添加|插入|新增",
        "clear": "清空|清除",
    }
)
_ALIAS = {
    "transmit": "tx",
    "send": "tx",
    "receive": "rx",
    "recv": "rx",
    "frequency": "freq",
    "bw": "bandwidth",
    "str": "text",
    "string": "text",
    "opa": "opacity",
    "pixel": "px",
    "btn": "button",
    "options": "option",
    "min": "minimum",
    "max": "maximum",
    "begin": "start",
    "end": "stop",
    "read": "get",
    "write": "set",
}
_EXCLUDE = re.compile(
    r"教程|文档|下载|文件|示例|例程|原件|固件|安装|服务|手册|接线|烧录|烧写|外接|规格|原理图|"
    r"工程|积木|图纸|资料|兼容|支持|哪个型号|运行报错|\.m5f2\b|\.py\b|https?://|"
    r"\b(?:blocks?|files?|examples?|samples?|tutorials?|firmware|download|manual|arduino)\b",
    re.ASCII,
)
_FAMILY = re.compile(r"\b(stamp|module|unit|hat|base)\b", re.ASCII)
_CLASS = re.compile(
    r"\b(Stamp|Module|Unit|Hat|Base)(?=[A-Z])|(?<=[a-z0-9])(Unit|Module|Hat|Base)\b", re.ASCII
)
_WIDGET = re.compile(
    r"\b(?:m5ui|lvgl|m5(?:" + "|".join(w for w, _ in _WIDGETS) + r"))\b",
    re.ASCII,
)
_CALL = re.compile(r"\b([a-z_]\w*(?:\.[a-z_]\w*)+)\b", re.ASCII)
_HEADING = re.compile(r"^(?:说明\s*·\s*)?(?:(\w+(?:\.\w+)*)\.)?([a-zA-Z_]\w*)\s*(?=\(|$)", re.ASCII)
_WORDS = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*\+*")
_LANGUAGE = frozenset({"api", "micropython", "m5stack", "m5ui", "lvgl", "tx", "rx", "gpio"})
_POWER = re.compile(r"电量|电池|充电|休眠|睡眠|深睡|浅睡|\bpower\b", re.ASCII)
_INDEX = r"编号|序号|索引|下标|\bindex\b"
_STRING = r"文字|字样|文本|字符串|\b(?:str|string|text)\b"


def _compact(text):
    return "".join(_WORDS.findall(fold(text)))


@dataclass(frozen=True)
class Request:
    family: str
    identity: str
    terms: frozenset
    verb: str
    board: str = ""
    literal: str = ""
    conditions: tuple[str, ...] = ()


def request(query):
    """Keep model tokens intact. Ordinary calls and tutorial/file requests stay on their own paths."""
    text = fold(query)
    if not text or len(text) > 180 or _EXCLUDE.search(text):
        return None
    camera = re.search(r"相机|摄像头|\bcamera\b", text, re.ASCII)
    calls = _CALL.findall(text)
    if calls and not (camera and len(calls) == 1 and calls[0].startswith("camera.")):
        return None
    if not calls and not re.search(r"[\u3400-\u9fff]", text):
        return None
    extension = _FAMILY.search(text) or _CLASS.search(query)
    widget = _WIDGET.search(text)
    if not (widget or extension or camera or _POWER.search(text)):
        return None
    ids = "".join(v for v in _WORDS.findall(_CALL.sub(" ", text)) if v not in _LANGUAGE)
    verbs = _terms(_VERBS, text)
    if not (verbs or calls or re.search(r"方法|函数|调用|怎么|如何|怎样|\bapi\b", text, re.ASCII)):
        return None
    terms = _terms(_PROPERTIES, text)
    board = literal = ""
    conditions = ()
    if widget:
        family = "m5ui"
        # A contrast is not a request for both properties. Only consume a
        # complete, explicit string/index contrast; reject other negations.
        if contrast := re.fullmatch(r"(.+?)(?:而不是|而非)(.+?)[?。!]*", text):
            wanted, excluded = contrast.groups()
            if any(
                re.search(first, wanted, re.ASCII) and re.fullmatch(second, excluded, re.ASCII)
                for first, second in ((_STRING, _INDEX), (_INDEX, _STRING))
            ):
                text = wanted
                terms = _terms(_PROPERTIES, wanted)
        widgets = _terms(_WIDGETS, text)
        if len(widgets) == 1:
            owner = "m5" + widgets.pop()
            ids = owner if ids in ("", owner) else ""
        elif widgets:
            ids = ""
        if "selected" in terms:
            terms.discard("option")
            # A selected item can mean its position or its displayed text.
            # A generic selector name alone cannot establish the return type.
            if re.search(_INDEX, text, re.ASCII):
                if "text" in terms:
                    ids = ""
                conditions += (_INDEX,)
            if "text" in terms:
                conditions += (_STRING,)
        if "range" in terms:
            terms -= {"minimum", "maximum", "value"}
    elif extension:
        family = fold(extension[0])
        if re.search(r"发射功率|发送功率", text):
            terms.discard("tx")
        # Two opposite directions need an explicit temporal relation.
        if {"rx", "tx"} <= terms and re.search(
            r"(?:发送|发完|发包|发射|\btx\b).*?后.*?(?:接收|收包|\brx\b)", text, re.ASCII
        ):
            terms.add("after")
            if "delay" in terms and "让" in text:
                verbs.add("set")
        elif {"tx", "rx"} <= terms:
            ids = ""
    elif camera:
        family = "advanced"
        plain = _CALL.sub(" ", text)
        if calls:
            # An explicit buffer must be documented on this board. Other
            # argument lists cannot silently become an unqualified lookup.
            plain = re.sub(r"\(\s*(?:into\s*=\s*[a-z_]\w*)?\s*\)", " ", plain, flags=re.ASCII)
            literal = calls[0].partition(".")[2]
        board = re.sub(
            r"\b(?:camera|rgb565|into|api|m5stack|micropython)\b",
            " ",
            plain,
            flags=re.ASCII,
        )
        board = _compact(board)
        if calls and not board:
            return None
        ids = "" if "(" in plain else "camera"
        terms = _terms(_CAMERA, text)
        if re.search(r"复用|重复使用|\binto\b", text, re.ASCII):
            conditions += (r"\binto\b",)
        if re.search(r"\brgb565\b", text, re.ASCII):
            conditions += (r"\brgb565\b",)
    else:
        if not (
            verbs
            or re.search(
                r"方法|函数|调用|代码|程序|进入.{0,2}(?:睡眠|休眠|深睡|浅睡)|\bapi\b", text, re.ASCII
            )
        ):
            return None
        family, board, ids = (
            "system",
            _compact(re.sub(r"\bpower\b", " ", text, flags=re.ASCII)),
            "power",
        )
        if "charge" in terms:
            terms.discard("battery")
    if not (terms or literal):
        return None
    if len(verbs) > 1 or re.search(
        r"未知|版|新款|并且|以及|分别|不要|不是|而非|不想|不需要|不注册|取消注册",
        text,
    ):
        ids = ""
    return Request(family, ids, frozenset(terms), next(iter(verbs), ""), board, literal, conditions)


_CAMERA = _patterns(
    {
        "snapshot": r"快照|复用|重复使用|\binto\b|图像对象",
        "capture": r"原始字节|原始数据|字节流|原始像素",
        "hmirror": "水平镜像|左右翻转",
        "vflip": "垂直翻转|上下翻转",
        "framesize": "帧大小|分辨率",
    }
)


def _matches(req, owner, leaf):
    if req.literal:
        if fold(leaf) != req.literal:
            return False
        if not req.terms:
            return True
    split = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_", " ", leaf)
    words = [_ALIAS.get(w, w) for w in split.casefold().split()]
    if "after" in req.terms and "rx after tx" not in " ".join(words):
        return False
    verb = words.pop(0) if words and words[0] in {"get", "set", "start", "stop", "add", "clear"} else ""
    if req.verb != verb:
        # A timestamp can be a getter without a get_ prefix. An imperative
        # send() must never satisfy an enquiry about an earlier transmission.
        readable = req.terms & {"timestamp", "length", "pin", "snapshot", "capture"} or req.terms == {
            "rx"
        }
        if verb or req.verb != "get" or not readable:
            return False
    if req.family == "m5ui":
        words = [w for w in words if "m5" + w != fold(owner)]
    return set(words) == req.terms


def _subjects(req, title):
    if req.family in {"advanced", "m5ui", "system"}:
        return {_compact(title)}
    name = _compact(title)
    # Catalog titles can put the family at either end.
    if name.endswith(req.family):
        return {name, req.family + name.removesuffix(req.family)}
    return {name}


def _labels(text):
    return {
        _compact(v)
        for v in re.split(r"\band\b|[,/和与、]", text, flags=re.ASCII)
        if re.fullmatch(r"[\w .+-]+", v, re.ASCII)
    }


def _boards(title):
    marker = re.fullmatch(r"(.+?)\s*(?:camera|摄像头|相机)", fold(title))
    if not marker:
        return set()
    return _labels(marker[1])


def _platform(req, leaf, snippet):
    """An unqualified base model cannot match a longer sibling in the same sentence."""
    line = fold(snippet)
    if re.search(r"不支持|不可用|无法|\b(?:no|not|unsupported|except)\b", line, re.ASCII):
        return False
    if intro := re.match(r"(?:on |for |在\s*)([^,:]{1,90}),", line):
        return req.board in _labels(intro[1].removesuffix("上"))
    model, _, action = line.partition(" ")
    return model == req.board and action.strip(".。") == fold(leaf)


def _owners(db, sid, subject, family, names, sections):
    """Accept an abbreviated class only if the introduction also names its subject."""
    classes = {
        _compact(m[1]) for s in sections if (m := re.match(r"^class (\w+)\b", s["heading"], re.ASCII))
    }
    if len(classes) != 1 or classes <= names:
        return names
    owner = next(iter(classes))
    if not owner.startswith(family):
        return names
    terms = set(_WORDS.findall(fold(subject)))
    for row in db.execute(
        "SELECT snippet FROM chunks WHERE asset_id=? AND line_start<=16 ORDER BY line_start LIMIT 16",
        (sid,),
    ):
        words = _WORDS.findall(fold(row["snippet"]))
        if words and words[0] == owner and terms <= set(words[1:]):
            return names | classes
    return names


@dataclass(frozen=True)
class MethodFocus:
    pages: dict
    method: str
    rows: dict

    def matches(self, row, _owner=None):
        return (row["asset_id"], row["line_start"]) in self.rows

    def priority(self, row):
        return self.rows[row["asset_id"], row["line_start"]]


def bind(db, assets, req):
    """Resolve only inside named current pages. Never scan unrelated bodies or infer an API."""
    missing = MethodFocus({}, "", {})
    if not req.identity:
        return missing
    targets = {}
    for sid, a in assets.items():
        if (
            a.get("family") != req.family
            or a.get("role") != "api_reference"
            or a.get("collection") != "uiflow2-docs"
        ):
            continue
        names = _subjects(req, a.get("subject", ""))
        if any(n and req.identity.endswith(n) for n in names):
            targets[sid] = names
    if not targets or len(targets) > 6:
        return missing
    choices = []
    for sid, names in targets.items():
        sections = db.execute(
            """SELECT c.line_start, c.heading, c.snippet FROM chunks c JOIN extracted e USING(asset_id)
               WHERE c.asset_id=? AND e.parser=? AND c.snippet GLOB '#*' ORDER BY c.line_start LIMIT 513""",
            (sid, PARSER_VERSION),
        ).fetchall()
        if len(sections) > 512:
            return missing
        if (
            req.family == "advanced"
            and not req.board
            and any(s["snippet"].startswith("## ") and _boards(s["heading"]) for s in sections)
        ):
            return missing
        extension = req.family not in {"advanced", "m5ui", "system"}
        if extension:
            owners = _owners(db, sid, assets[sid]["subject"], req.family, names, sections)
        labels = set()
        for i, row in enumerate(sections):
            heading = row["heading"]
            if row["snippet"].startswith(("# ", "## ")):
                labels = _boards(heading)
            match = _HEADING.match(heading)
            if not match:
                continue
            owner, leaf = match.groups()
            if not owner:
                if req.family != "advanced" or "(" not in heading:
                    continue
                owner = req.identity
            if not extension and fold(owner).removeprefix("m5.") != req.identity:
                continue
            if extension and _compact(owner) not in owners:
                continue
            if req.identity not in names and req.identity.removeprefix(_compact(owner)) not in names:
                continue
            if req.family == "advanced" and req.board and req.board not in labels:
                continue
            if not _matches(req, owner, leaf):
                continue
            start = row["line_start"]
            end = sections[i + 1]["line_start"] if i + 1 < len(sections) else 2**62
            evidence = db.execute(
                """SELECT line_start,snippet FROM chunks WHERE asset_id=? AND line_start>=?
                     AND line_start<? AND heading=? ORDER BY line_start LIMIT 32""",
                (sid, start, end, heading),
            ).fetchall()
            if evidence:
                opening = evidence[0]["snippet"].partition("\n")[2]
                if not opening and len(evidence) > 1:
                    opening = evidence[1]["snippet"]
                if uiflow_terms.conflict(leaf, opening):
                    continue
            if req.board and req.family == "system":
                evidence = [e for e in evidence if _platform(req, leaf, e["snippet"])]
            if req.conditions:
                evidence = [
                    e
                    for e in evidence
                    if all(re.search(c, fold(e["snippet"]), re.ASCII) for c in req.conditions)
                ]
            if evidence:
                choices.append((sid, owner + "." + leaf, start, evidence))
    if len({v[1] for v in choices}) != 1 or len({assets[v[0]].get("locale") for v in choices}) != len(
        choices
    ):
        return missing
    pages = {}
    rows = {}
    for sid, method, start, evidence in choices:
        pages[sid] = assets[sid]
        for e in evidence:
            line = e["line_start"]
            rows[sid, line] = (pages[sid].get("locale") != "zh_CN", line == start, line)
    return MethodFocus(pages, choices[0][1], rows)
