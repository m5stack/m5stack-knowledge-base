"""Resolve a spoken operation on a named UIFlow class without widening its scope."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby

from . import uiflow_terms as terms
from .parsers import PARSER_VERSION
from .parsers_facts import fold
from .uiflow_methods import _EXCLUDE, _HEADING, _WIDGET, _WIDGETS, MethodFocus

_NAME = re.compile(r"[a-z0-9]+(?:[_.+-][a-z0-9]+)*\+*", re.ASCII)
_ACCESSORIES = {"unit", "module", "hat", "base", "cap", "chain", "stamp"}
_EDITIONS = {"pro", "plus", "mini", "adv", "lite", "max", "+"}
_EXTENSION = re.compile(
    r"\b(?:unit|module|hat|base|cap|chain|stamp)\b|(?<=[a-z0-9])(?:unit|module|hat|base|cap|chain)\b"
    r"|\b(?:unit|module|hat|base|cap|chain|stamp)(?=[a-z0-9_])",
    re.ASCII,
)
_BLOCK = re.compile(
    r"文件|引导|入门|安装|教程|文档中心|操作系统|接线|适配|型号|量程|(?<!累计)耗电|供电|功耗|规格|价格|"
    r"(?:功能|使用|操作|入门)指南(?!针)|(?:连接|接入|外接)\s*(?:[0-9.]+\s*v\s*)?电源|"
    r"数据表|说明书|使用说明|上手|用途|有什么用|工程|例子|画册|尺寸图|实物图|配图|产品图|下载|示例|"
    r"服务(?:端|器)?(?:的)?(?:地址|端口|网址|链接)|"
    r"\b(?:examples?|files?|support|supported|installation|downloads?|tutorials?|schematics?|external|"
    r"guides?|get(?:ting)? started|docs?|documentation|pinouts?|compatible|wiring|specifications?|"
    r"datasheets?|dimensions?|prices?|product (?:pictures?|photos?|images?)|diagrams?|pcb|3d models?|"
    r"portal|credentials?|api keys?|website|service (?:url|address|port))\b|"
    r"\.[a-z_]\w*\s*\(|\.(?:pdf|step|stp|dwg|png|gif|jpg|webp|zip|json|bin|h|cpp)\b",
    re.ASCII,
)
_UI = re.compile(r"\b(?:m5ui|lvgl)\b", re.ASCII)
_WIDGET_NAMES = (
    ("buttonmatrix", re.compile("按钮矩阵|按键矩阵")),
    ("tabview", re.compile("标签页|选项卡")),
    ("keyboard", re.compile("键盘")),
    ("led", re.compile("指示灯")),
    ("line", re.compile("折线|线条")),
    ("list", re.compile("列表")),
    ("menu", re.compile("菜单")),
    ("msgbox", re.compile("消息框|弹窗")),
    ("page", re.compile("页面")),
    ("scale", re.compile("刻度")),
    ("spinbox", re.compile("微调框")),
    ("spinner", re.compile("加载动画")),
    ("win", re.compile("窗口")),
)
_CONTROLS = {name for name, _ in (*_WIDGETS, *_WIDGET_NAMES)}
_CONTROL = re.compile(r"\bm5[ _-]?(?:" + "|".join(sorted(_CONTROLS)) + r")\b", re.ASCII)


# Hard constraints are matched within the selected declaration only. In
# particular, a class name, a different method or an example showing a unit
# conversion cannot establish the units returned by a method.
_NUMBER = r"(?:0x[0-9a-f]+|[-+]?\d+(?:\.\d+)?)"
_BOUNDS = re.compile(
    rf"(?<![\w.])({_NUMBER})\s*(?:到|至|to|through|\.\.|[-~–])\s*({_NUMBER})(?!\w|\.\d)",
    re.ASCII,
)
_BETWEEN = re.compile(rf"\bbetween ({_NUMBER}) and ({_NUMBER})(?!\w|\.\d)", re.ASCII)
_DOUBLE = re.compile(r"\b(?:exactly )?(?:two|2) clicks?\b", re.ASCII)
_NO_ARGUMENT = re.compile(
    r"\b(?:with no|without(?: passing)?(?: any)?) (?:arguments?|parameters?|args?)\b|不(?:传入?|带)(?:任何)?参数(?:时)?",
    re.ASCII,
)
_QUALIFIERS = tuple(
    re.compile(pattern, re.ASCII)
    for pattern in (
        _NO_ARGUMENT.pattern,
        r"摄氏|°\s*c\b|\bcelsius\b",
        r"华氏|°\s*f\b|\bfahrenheit\b",
        r"开[尔氏](?:文|度)?|\bkelvin\b",
        r"英寸|\binch(?:es)?\b",
        r"厘米|公分|\b(?:cm|centimet(?:er|re)s?)\b",
        r"毫米|\b(?:mm|millimet(?:er|re)s?)\b",
        r"微米|\b(?:um|μm|micromet(?:er|re)s?)\b",
        r"(?<![毫厘微纳千公])米(?:为单位|数)|\b(?:in m|met(?:er|re)s)\b",
        r"百帕|\b(?:hpa|hectopascals?)\b",
        r"\bpsi\b|磅每平方英寸",
        r"\bmph\b|英里每小时",
        r"分贝|\b(?:db|decibels?)\b",
        r"绝对|\babsolute\b",
        r"相对|\brelative\b",
        r"无符号|\bunsigned\b",
        r"有符号|\bsigned\b",
        r"负数|负值|\bnegative\b",
        r"中位数|\bmedian\b",
        r"平均|\b(?:average|mean)\b",
        r"最[大高]|(?<![a-z0-9])max(?:imum)?(?![a-z0-9])",
        r"最[小低]|(?<![a-z0-9])min(?:imum)?(?![a-z0-9])",
        r"求和|相加|总和|\b(?:summed|sum)\b",
        r"(?:多|两|不同)个?(?:不同)?(?:地址|设备|器件|传感器)|\b(?:multiple|two|different) (?:devices|addresses|sensors)\b",
        r"同时|\b(?:simultaneously|concurrently)\b",
        r"自动|\bautomatic(?:ally)?\b",
        r"过零|零点交叉|\bzero[ -]crossing\b",
        r"每个任务|\b(?:per|every|each) task\b",
        r"历史|以前|之前的|曾经|过去|\b(?:history|historical|past)\b",
        r"上(?:一)?次|\b(?:previous|last)\b",
        r"持续时间|时长|\bduration\b",
        r"定时|每隔|\b(?:timed|every)\b",
        r"周期性|\bperiodic(?:ally)?\b",
        r"等一会儿?|\bafter a (?:short delay|certain amount of time)\b",
        r"城市|城镇|\b(?:city|cities|town)\b",
        r"地理位置|所在地|所在位置|\b(?:location|geolocation)\b",
        r"经度|经纬度|\blongitude\b",
        r"纬度|\blatitude\b",
        r"室内|\bindoor",
        r"室外|\boutdoor",
    )
)
_COUNT = r"[零一二两三四五六七八九十百千\d]+"
_EXACT = re.compile(
    r"(?:上|前|下)(?:一|个|一个)?(?:周|月|年|天|星期|小时|分钟)|昨天|昨日|明年|去年|"
    r"(?:上午|下午|凌晨|中午|晚上)|(?:每|按)(?:秒|分钟|小时|天|周|月)|"
    r"(?:左|右)(?:上|下)角|指定(?:地址|区域|高度|房间)|街道|"
    r"(?:失败|故障|失效|出错|断电|断网|离线|未连接|没连上)(?:[之以]?[前后]|时)|"
    rf"第\s*{_COUNT}\s*(?:个|路|号|组|行|列|排|帧|项|条|台)|"
    rf"{_COUNT}\s*(?:毫秒|秒钟?|分钟|小时|天|周|个月|位(?:数据|采样)?|点钟)|"
    r"[二两三四五六七八九十百千\d]+(?:次|下)(?!一)|"
    r"\b(?:last|previous|next) (?:time|hour|week|month|day|year|minute)\b|"
    r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)[ -]*"
    r"(?:bits?|milliseconds?|seconds?|minutes?|hours?|days?|weeks?|months?|clicks?)\b",
    re.ASCII,
)
_PLACE = re.compile(
    r"(?:设置|获取|查询|读取|修改|来自|位于)(?!设备|本地|当前|系统|内部|传感器)"
    r"([\u3400-\u9fff]{2,12})的(?:本地|当地)?(?:时区|天气|当地时间)"
)
_EXAMPLE = re.compile(r"例如|举例|示例|\b(?:example|for instance|e\.g\.)|~~~|```", re.ASCII)
_NEGATIVE = re.compile(
    r"(?:不支持|并非|不(?:会|能|可|是)|仅限|需(?:要)?(?:自行|手动)?换算)|"
    r"\b(?:cannot|doesn't|never|not|unsupported|instead of|rather than|manually convert|conversion required)\b",
    re.ASCII,
)


def without_operands(text):
    """Remove recognized operands from board matching only, retaining model suffixes."""
    return _DOUBLE.sub("double click", _BOUNDS.sub(" ", _BETWEEN.sub(" ", text)))


def qualifiers(text):
    text = terms.DOUBLE_CLICK.sub(" two clicks ", fold(text))
    return (
        {p for p in _QUALIFIERS if p.search(text)}
        | set(_BOUNDS.findall(text))
        | set(_BETWEEN.findall(text))
        | set(_PLACE.findall(text))
        | {re.sub(r"[ -]", "", term) for term in _EXACT.findall(text)}
    )


def qualifiers_supported(question, evidence_text):
    """Check explicit constraints against one selected declaration and its own prose."""
    required = qualifiers(question) if isinstance(question, str) else question
    if not required:
        return True
    prose = _EXAMPLE.split(fold(evidence_text), 1)[0]
    # Check the method, never the owner's name or a parameter, for
    # modifiers printed as separate words in snake_case or camelCase.
    declaration = evidence_text.removeprefix("### ")
    title = _HEADING.match(declaration)
    if _NO_ARGUMENT in required and (
        not title or not re.match(r"\(\s*(?:\[\w+\])?\s*\)", declaration[title.end() :], re.ASCII)
    ):
        return False
    if title:
        prose += " " + " ".join(terms.name_parts(title[2]))
    if re.search(r"双击|\bdouble[ -]click(?:ed)?\b", prose, re.ASCII):
        prose += " two clicks"
    return not _NEGATIVE.search(prose) and required <= qualifiers(prose)


def intent(text, *, scoped=False):
    """Require an operation question. The caller supplies the explicit UIFlow scope."""
    if not 2 <= len(text) <= 180:
        return False
    english = not re.search(r"[\u3400-\u9fff]", text)
    if english and not terms.english_request(text, component=component(text), scoped=scoped):
        return False
    text = fold(text)
    # A firmware property can be a register exposed by a device API.
    # Keep the property in the actual query and continue excluding files,
    # flashing guides and download requests from operation lookup.
    # A predicate about whether data is ready for a download is an
    # operation query. Leave ordinary requests for downloads untouched.
    if not english and re.search("判断|确认|检查", text):
        text = re.sub(r"(数据(?:是否)?(?:已|已经)?准备好了?)下载", r"\1", text)
    safe = text.replace("服务器", "").replace("服务端", "")
    if english:
        safe = re.sub(
            r"\b(?:firmware (?:version|checksum|hash|id)|sample rate)\b", "", safe, flags=re.ASCII
        )
        # Raw sensor samples can be the object of a read. Example programs
        # still belong to ordinary source search, including "sample code".
        safe = re.sub(
            r"\b\d+[ -]*bit samples?\b(?! (?:code|program|project)\b)", "", safe, flags=re.ASCII
        )
        if re.search(r"\b(?:ready|readiness)\b", text, re.ASCII) and not re.search(
            r"\b(?:code|script|program|project)s?\b", text, re.ASCII
        ):
            safe = re.sub(r"\bsample\b", "", safe, flags=re.ASCII)
        if terms.raw_samples(text):
            safe = re.sub(r"\bsamples\b", "", safe, flags=re.ASCII)
    else:
        safe = re.sub("固件(?:版本|编号|哈希|校验和)", "", safe)
        safe = re.sub(r"(?:哪个|什么|哪条)(?:函数|方法|接口|api)支持", "哪个方法", safe)
        if re.search(r"版(?!本)", text) and not (
            component(text) or widget(text) or re.search("接口|函数|方法", text)
        ):
            return False
    if (
        _BLOCK.search(text)
        or _EXCLUDE.search(safe)
        or (re.search("开机|关机", text) and not component(text))
    ):
        return False
    return bool(
        (english or terms.asked(text) or (scoped and terms.oral(text)))
        and re.search(r"[a-z][\w.+-]+", text, re.ASCII)
    )


def component(text):
    return bool(_EXTENSION.search(fold(text)))


def widget(text):
    """A named M5UI component may refer to a button or display of its own."""
    plain = fold(text)
    return bool(_WIDGET.search(plain) or _CONTROL.search(plain))


def declared_target(text):
    """Keep the named owner in 'which method … on Class?' above a property name."""
    plain, omitted = _NO_ARGUMENT.subn(" ", fold(text))
    target = re.search(r"\bon (?:class )?([a-z][\w.]{1,62}\w)\s*[?!.]?\s*$", plain, re.ASCII)
    if omitted:
        # "With no arguments" describes the call, not a board suffix.
        subject = re.search(
            r"\b(?:which|what)\s+([a-z]\w{2,})\s+(?:method|function|call)\b|"
            r"^([a-z]\w{2,})\s*(?=[\u3400-\u9fff])",
            plain,
            re.ASCII,
        )
        if subject:
            return subject[1] or subject[2]
        if target:
            return target[1]
    if target and terms.verbatim_action(plain):
        return target[1]
    return ""


def _compact(value):
    return re.sub(r"[-_ ()]", "", value)


@lru_cache(maxsize=1024)
def _titles(family, subject):
    # Only a pure normalization of a title, never its visibility, contents or
    # associated asset. Every request still starts at the current permission set.
    value = re.split(r"\s+--+|\s+·", fold(subject))[0].removeprefix("class ")
    label = _compact(value)
    names = {label}
    if family in _ACCESSORIES:
        if label.endswith(family):
            names.add(family + label.removesuffix(family))
        if label.startswith(family):
            names.add(label.removeprefix(family) + family)
    if family == "hardware":
        names.add("m5." + label)
    return frozenset(names)


def _widget(text):
    if (
        not _UI.search(text)
        or re.search(r"\bm5(?!ui\b)\w+", text, re.ASCII)
        or _CONTROLS.intersection(_NAME.findall(text))
    ):
        return text
    # Treat one explicitly named control as the subject. Its properties
    # still have to be proved by that control's own reference.
    labels = [
        (m.start(), -len(m[0]), item, m.end())
        for item, pat in (*_WIDGETS, *_WIDGET_NAMES)
        if (m := pat.search(text))
    ]
    if not labels:
        return text
    start, _, name, end = min(labels)
    if re.search(r"和|与|、|以及", text) and len(labels) > 1:
        return text
    return text[:start] + " m5" + name + " " + text[end:]


def _spans(text):
    # Preserve complete contiguous names. Unknown versions and extra labels
    # remain in the question; no prefix or fuzzy substring is an identity.
    parts = list(_NAME.finditer(text))
    for i, a in enumerate(parts):
        for b in parts[i : i + 7]:
            value = text[a.start() : b.end()]
            if re.search(r"[^a-z0-9 .+_()的-]", value):
                break
            yield _compact(value.replace("的", "")), a.start(), b.end()


def _by_class(db, allowed, text, min_length, exact, *, spelling=""):
    """For names different from the page's title, require the actual class in a heading."""
    names = {
        m[0]
        for m in _NAME.finditer(text)
        if len(_compact(m[0])) > min_length and re.fullmatch(r"[a-z][\w.]{2,64}", m[0], re.ASCII)
    }
    names -= {"uiflow", "api", "m5ui", "micropython", "m5stack", "lvgl", *_ACCESSORIES}
    if names & exact:
        names &= exact
    if len(names) > 4:
        names = terms.class_terms(names)
    if not 1 <= len(names) <= 4:
        return []
    tokens = {re.sub(r"[._]+", " ", word) for word in names}
    expr = "heading : (" + " OR ".join('"' + v + '"' for v in sorted(tokens)) + ")"
    rows = db.execute(
        """SELECT c.asset_id, c.heading FROM chunks_fts
           JOIN chunks c ON c.id=chunks_fts.rowid JOIN extracted e ON c.asset_id=e.asset_id
           WHERE chunks_fts MATCH ? AND c.asset_id IN (SELECT value FROM json_each(?))
             AND e.parser=? AND c.snippet GLOB '### *' LIMIT 513""",
        (expr, json.dumps(list(allowed)), PARSER_VERSION),
    ).fetchall()
    if len(rows) > 512:
        return []
    hits = set()
    for row in rows:
        m = _HEADING.match(row["heading"])
        if m and m[1] and (owner := fold(m[1])) in names:
            if spelling and m[1] != spelling:
                return []
            hits.add((row["asset_id"], owner))
    return sorted(hits)


def unsupported_capability(db, assets, text):
    """A named class alone is not evidence for an unrecognized capability."""
    if not 3 <= len(text) <= 180:
        return False
    question = text.strip()
    match = re.match(
        r"(?:(?i:can|could|does|will)\s+(?i:the\s+)?([A-Z]\w{2,63})\s+\S|"
        r"(?:请问\s*)?(?:这个\s*)?([A-Z]\w{2,63})\s*(?:类\s*)?"
        r"(?:[vV]?\d+(?:\.\d+)*\s*)?不?(?:能|可以|可不可以|会|具有|具备)\s*\S)",
        question,
        re.ASCII,
    )
    if not match:
        return False
    plain = fold(question)
    if (
        _BLOCK.search(plain)
        or _EXCLUDE.search(plain)
        or re.search(r"产品|应用场景|开机|关机|\b(?:products?|applications?|power)\b", plain, re.ASCII)
        or intent(question, scoped=True)
    ):
        return False
    # Only the exact, visible class in a declaration counts. A page title,
    # an example, or a differently spelled model cannot claim a product query.
    name = match[1] or match[2]
    visible = {
        sid: asset
        for sid, asset in assets.items()
        if asset["collection"] == "uiflow2-docs" and asset.get("role") == "api_reference"
    }
    return bool(visible and _by_class(db, visible, fold(name), 0, set(), spelling=name))


def _spaced_owner(text):
    """Join one title-cased identifier only. A version is never an optional word."""
    groups = re.findall(r"(?<![\w.+-])[A-Z]\w{1,31}(?:[ \t]+[A-Z]\w{1,31})+(?![\w.+-])", text, re.ASCII)
    if len(groups) != 1:
        return ""
    parts = groups[0].split()
    if len(parts) > 4 or any(
        fold(p) in _EDITIONS or re.fullmatch(r"(?:v|rev)\d+", fold(p)) for p in parts
    ):
        return ""
    joined = "".join(parts)
    return joined if re.search("[a-z]", joined) else ""


def _source(asset):
    return asset.get("source_rev"), asset.get("path_in_repo") or (
        asset.get("family"),
        asset.get("subject"),
    )


# Capture pasted signatures and calls, including tuple defaults, so a range
# question cannot fall through to a lexical hit on a worked example.
_QUALIFIED_CALL = (
    r"(?P<method>[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+)"
    r"(?:\s*\((?P<arguments>[^()]*(?:\([^()]*\)[^()]*)*)\))?(?![\w.])"
)
_INLINE_CALL = re.compile(rf"(?<![\w.]){_QUALIFIED_CALL}", re.ASCII)
_RANGE_CUE = re.compile(
    r"取值|范围|最[大小]值|上限|下限|哪些值|什么值|有(?:什么|哪些)限制|"
    r"\b(?:(?:valid|allowed|parameter) range|range (?:of|for)|minimum|maximum|allowed values)\b",
    re.ASCII | re.IGNORECASE,
)
# Restrict omitted methods to a single class-like spelling. A bare noun or
# an all-caps hardware abbreviation is not enough to redirect a question.
_CLASS = r"(?P<owner>(?=[A-Z]\w*[a-z])(?=[A-Z]\w*[A-Z])[A-Z]\w{2,63})(?![\w.])"
_TARGET = rf"(?:{_QUALIFIED_CALL}|{_CLASS})"
_FIELD = r"(?P<field>[a-z]\w{0,47})(?!\w)"
_ASK_RANGE = re.compile(
    _TARGET
    + r"\s*(?:的|中|里)?\s*(?:(?:支持|可以)?(?:把|将)|参数)?\s*"
    + _FIELD
    + r"\s*(?:参数)?\s*的?\s*"
    r"(?:(?:取值|有效)?范围(?:是什么|是多少)?|最[大小]值(?:是多少)?|有哪些取值|有(?:哪些|什么)限制|"
    r"(?:最[多少])?(?:能不能|能否|能|可以?|允许|支持)?"
    r"(?:填入?|传入?|写(?:入|成)?|设(?:置)?[为成]|取|(?=哪些值|什么值))\s*"
    r"(?:哪些值|什么值|多少|几|负数|[-+]?\d+)\s*吗?)",
    re.ASCII,
)
_EN_RANGE = re.compile(
    r"(?i:what is the (?:valid |allowed )?range (?:of|for) )"
    + _FIELD
    + r"(?i: (?:in|for|on) )"
    + _TARGET,
    re.ASCII,
)
_RANGE = re.compile(
    rf"({_NUMBER})\s*(?:~|到|至|to|\.\.|-|–)\s*({_NUMBER})|"
    rf"\[\s*({_NUMBER})\s*,\s*({_NUMBER})\s*\]|"
    rf"({_NUMBER}(?:\s*[,、]\s*{_NUMBER}){{2,}}(?:\s*,?\s*(?:or|and|或|和)\s*{_NUMBER})?)",
    re.ASCII,
)
_PARAMETER = re.compile(
    r"^-\s+(?:param:?(?:\s+\w+)?|Parameter)\s+(\w+)(?:\s*\([^)]+\))?\s*[:：]\s*(.+)", re.ASCII
)


def _bounds(text):
    # Match printed numbers only. Never convert units or interpret a list
    # as a continuous interval. The citation still shows the original line.
    return tuple(
        ("values", *re.findall(_NUMBER, values)) if values else (low or a, high or b)
        for low, high, a, b, values in _RANGE.findall(fold(text))
    )


def parameter_request(text):
    """Use the same complete question to choose the manual and to locate its evidence."""
    if len(text) > 180:
        return None
    text = " ".join(text.split()).rstrip("?。!").strip()
    return _ASK_RANGE.fullmatch(text) or _EN_RANGE.fullmatch(text)


def _pasted_range(text):
    # Quoted code, politeness or extra qualifiers may prevent a complete
    # parse. A range cue outside the call can prompt clarification only.
    if "(" not in text or not _RANGE_CUE.search(text):
        return False
    for call in _INLINE_CALL.finditer(text):
        if (call["arguments"] or "").strip():
            prose = text[: call.start()] + " " + text[call.end() :]
            if _RANGE_CUE.search(prose) and not _BLOCK.search(fold(prose)):
                return True
    return False


@dataclass(frozen=True)
class ParameterFocus:
    pages: dict
    method: str
    headers: set
    parameters: dict
    clarification: str = ""

    def matches(self, row, _owner=None):
        return row["id"] in self.parameters or row["id"] in self.headers

    def priority(self, row):
        return row["id"] in self.headers, self.pages[row["asset_id"]].get("locale") == "zh_CN"


def _declaring_methods(rows, owner, field, signature):
    # A second method using the same argument also counts when its bounds
    # are missing. Never break a tie by picking the more detailed method.
    found = set()
    for row in rows:
        label = _HEADING.match(row["heading"])
        if not label or label[1] != owner:
            continue
        listed = any(
            (param := _PARAMETER.match(line)) and param[1] == field
            for line in row["snippet"].splitlines()
        )
        declared = signature.search(row["heading"])
        if listed and "(" in row["heading"] and not declared:
            # A different argument in the printed signature invalidates the
            # choice. Dropping just this method could create a false winner.
            return []
        if declared or listed:
            found.add(label[2])
    return sorted(owner + "." + name for name in found)


def _parameter_rows(db, allowed, name, field=""):
    """Limit the relevant rows, not the first methods in the whole class."""
    tokens = re.sub(r"[._]+", " ", name)
    return db.execute(
        """SELECT c.id, c.asset_id, c.heading, c.snippet, c.line_start, c.line_end FROM chunks_fts
           JOIN chunks c ON c.id=chunks_fts.rowid JOIN extracted e ON c.asset_id=e.asset_id
           WHERE chunks_fts MATCH ? AND c.asset_id IN (SELECT value FROM json_each(?))
             AND e.parser=? AND (c.snippet GLOB '### *' OR c.snippet GLOB '- *')
             AND (instr(c.heading, ?) OR instr(c.snippet, ?)) LIMIT 129""",
        (f'heading : "{tokens}"', json.dumps(list(allowed)), PARSER_VERSION, field, field),
    ).fetchall()


def parameter_bounds(db, assets, text):
    """Prefer a declared argument's own printed range over examples or adjacent arguments."""
    request = parameter_request(text)
    if not request and not _pasted_range(text):
        return None
    if not request or (request["arguments"] or "").strip():
        # A literal call may impose extra conditions. Do not silently discard
        # them or infer the admissible values from that call.
        return ParameterFocus(
            {},
            "",
            set(),
            {},
            "请用“类名.方法名 的 参数名 取值范围是多少？”重查，省略括号和示例值。"
            "若有特定条件，请保留条件并核对声明。",
        )
    method, owner, field = request["method"], request["owner"], request["field"]
    allowed = {
        sid: a
        for sid, a in assets.items()
        if a.get("collection") == "uiflow2-docs" and a.get("role") == "api_reference"
    }
    missing = (
        ParameterFocus({}, "", set(), {}, "请补充 UIFlow2 的类名.方法名和参数原名，再查取值范围。")
        if owner
        else MethodFocus({}, "", {})
    )
    headings, sources, hits = {}, set(), {}
    marked, ranges = set(), set()
    declared = structured = False
    signature = re.compile(rf"[(,]\s*\[?\*{{0,2}}{field}\s*(?=[:,=)\]])", re.ASCII)
    if owner:
        rows = _parameter_rows(db, allowed, owner, field)
        if len(rows) > 128:
            return missing
        methods = _declaring_methods(rows, owner, field, signature)
        if len(methods) != 1:
            if 2 <= len(methods) <= 4 and all(len(m) <= 96 for m in methods):
                choices = "、".join(methods)
                return ParameterFocus(
                    {},
                    "",
                    set(),
                    {},
                    "多个方法都使用这个参数。请将问题中的类名替换为完整的类名.方法名，"
                    f"保留参数名。可选 {choices}。",
                )
            return missing
        method = methods[0]
    # Recheck the entire method in every visible locale. Filtering for the
    # argument here would hide conflicting or incomplete declarations.
    rows = _parameter_rows(db, allowed, method)
    if len(rows) > 128:
        return missing
    for row in rows:
        sid, heading = row["asset_id"], row["heading"]
        label = _HEADING.match(heading)
        if not label or f"{label[1]}.{label[2]}" != method:
            continue
        if row["snippet"].startswith("### "):
            asset = allowed[sid]
            if sid in headings:
                return missing
            headings[sid] = row["id"]
            sources.add((_source(asset), row["line_start"]))
            declared |= bool(signature.search(heading))
        lines = row["snippet"].split("\n")
        for offset, line in enumerate(lines):
            if not (param := _PARAMETER.match(line)):
                continue
            structured = True
            if param[1] != field:
                continue
            if sid in marked or ("(" in heading and not signature.search(heading)):
                return missing
            marked.add(sid)
            if bounds := _bounds(param[2]):
                # The Markdown parser groups adjacent bullets. A line removed
                # by normalization would make its relative position ambiguous.
                if len(lines) != row["line_end"] - row["line_start"] + 1:
                    return missing
                ranges.add(bounds)
                hits[sid] = row["id"], row["line_start"] + offset, line
    if (
        len(sources) != 1
        or len(ranges) > 1
        or len({allowed[s].get("locale") for s in headings}) != len(headings)
    ):
        return missing
    if not hits:
        if owner:
            return missing
        # A signature may document its constraints in prose. Preserve normal
        # retrieval for that field, never substitute it for an unknown argument.
        if marked and re.search("哪些值|什么值", text):
            return None
        return None if declared and not structured else missing
    pages, lines = {}, {}
    for sid, (row_id, number, line) in hits.items():
        if sid not in headings:
            return missing
        pages[sid] = allowed[sid]
        lines[row_id] = number, line
    return ParameterFocus(pages, method, {headings[sid] for sid in pages}, lines)


def _targets(db, assets, text, exact=frozenset(), *, spelling=""):
    names = defaultdict(list)
    for name, start, end in _spans(text):
        names[name].append((start, end))
    ui = widget(text)
    target = declared_target(text)
    allowed = {
        sid: a
        for sid, a in assets.items()
        if a.get("collection") == "uiflow2-docs"
        and a.get("role") == "api_reference"
        and (not ui or a.get("family") == "m5ui")
    }
    by_title = defaultdict(list)
    for sid, a in allowed.items():
        labels = _titles(a.get("family"), a.get("subject"))
        if a.get("family") == "m5ui" and _UI.search(text):
            labels |= {name.removeprefix("m5") for name in labels}
        for name in labels:
            if target and name != _compact(target):
                continue
            if name in names and name not in {"m5ui", "lvgl", "widgets"}:
                by_title[name].append(sid)

    def without(name):
        rest = text
        for start, end in reversed(names[name]):
            prefix = re.sub(r"\bclass\s+$", "", rest[:start], flags=re.ASCII)
            rest = prefix + " " + rest[end:]
        return rest

    if target and _NO_ARGUMENT.search(text):
        declared = _by_class(db, allowed, target, 0, exact)
        return [(sid, owner, without(_compact(owner))) for sid, owner in declared]

    # A bus in the question can also be the title of an unrelated hardware
    # page. Give a longer, explicitly declared class the chance to disambiguate.
    best = max(map(len, by_title), default=0)
    if not target and (joined := _spaced_owner(spelling)):
        key = _compact(fold(joined))
        if len(key) > best and len(names.get(key, ())) == 1:
            # Spaces may split a CamelCase owner whose page describes several
            # classes. Require its complete spelling in an authorized method
            # declaration, never a substring, example or inferred acronym.
            found = _by_class(db, allowed, fold(joined), best, exact, spelling=joined)
            if found:
                if len({_source(allowed[sid]) for sid, _ in found}) != 1:
                    return []
                start, end = names[key][0]
                for name, ids in by_title.items():
                    if any(lo < start or hi > end for lo, hi in names[name]) or any(
                        allowed[sid].get("family") != "hardware" and (sid, fold(joined)) not in found
                        for sid in ids
                    ):
                        return []
                return [(sid, owner, without(key)) for sid, owner in found]
    result = []
    for sid, owner in _by_class(db, allowed, target or text, best, exact):
        result.append((sid, owner, without(_compact(owner))))
    if result:
        return result
    winners = [n for n in by_title if len(n) == best]
    if len(winners) != 1:
        return []
    name = winners[0]
    return [(sid, "", without(name)) for sid in by_title[name]]


def _page_title(asset, rows):
    # A code comment can begin with "# " too. Only accept the title when
    # the parser set that very heading, not a comment under another section.
    headings = [
        r["heading"]
        for r in rows
        if r["snippet"].startswith("# ") and r["snippet"].partition("\n")[0][2:] == r["heading"]
    ]
    if len(headings) != 1:
        return ""
    title = re.split(r"\s+·", asset.get("subject") or "")[0]
    label = headings[0]
    if asset.get("locale") == "zh_CN":
        label = label.removesuffix(" · 中文译文摘录")
    return title if fold(label) == fold(title) else ""


def _declared_driver(asset, rows, title):
    """One published product page can use a differently named driver.

    Never export that association as a new searchable product alias. Require
    the exact page title, one declared owner, and either a constructor or
    identical title words and numbers within this page.
    """
    family = asset.get("family")
    if not title:
        return ""
    translated = asset.get("locale") == "zh_CN" and any(
        r["snippet"].startswith("# ") and r["heading"].endswith(" · 中文译文摘录") for r in rows
    )
    owners = {
        m[1]
        for r in rows
        if r["snippet"].startswith("### ") and (m := _HEADING.match(r["heading"])) and m[1]
    }
    if len(owners) != 1:
        return ""
    owner = owners.pop()
    labels = {r["heading"] for r in rows if r["snippet"].startswith("## ")}
    if any(label.startswith("class ") and label != "class " + owner for label in labels):
        return ""
    # Only compare the source page and its own class spelling. Never use
    # this normalization to match a requested hardware version.
    title = re.sub(r"(?i)(v\d+)\.0\b", r"\1", title)
    version = re.search(r"v\d+\.\d", title, re.IGNORECASE)
    title = re.sub(r"(?<=\d)\.(?=\d)", "", title)
    actual, requested = terms.name_parts(owner), terms.name_parts(title)
    if (
        not version
        and {owner, "class " + owner}.intersection(labels)
        and sorted(actual) == sorted(requested)
    ):
        return owner
    if (not translated and "class " + owner not in labels) or family not in actual:
        return ""
    if set(actual) & _EDITIONS != set(requested) & _EDITIONS:
        return ""
    common = (set(actual) & set(requested)) - _EDITIONS - _ACCESSORIES
    if not any(part.isalpha() and len(part) >= 3 for part in common):
        return ""
    model = re.findall(r"\d+", title)
    if model and model != re.findall(r"\d+", owner):
        return ""
    if bool(re.search(r"v\d", owner, re.IGNORECASE)) != bool(re.search(r"v\d", title, re.IGNORECASE)):
        return ""
    constructors = {
        m[1]
        for r in rows
        if r["snippet"].startswith("### ")
        and (m := re.match(r"^(?:说明 · )?class (\w+)\(", r["heading"], re.ASCII))
    }
    if constructors == {owner}:
        return owner
    return ""


def _introduced(owner, asset, classes, intro):
    """A cross-reference or a compatible device is not a driver declaration."""
    family = asset.get("family")
    label = _compact(fold(owner))
    title = asset["subject"]
    parts, driver = set(terms.name_parts(title)), set(terms.name_parts(owner))
    if parts & _EDITIONS != driver & _EDITIONS or re.findall(r"\d+", title) != re.findall(
        r"\d+", owner
    ):
        return False
    if re.search(r"\b(?:not|unsupported|instead)\b|不支持|不兼容", intro, re.ASCII):
        return False
    if classes == {label} and label.startswith(family):
        title_words = set(_NAME.findall(fold(title)))
        for paragraph in intro.splitlines():
            introduction = _NAME.findall(paragraph)
            if introduction and introduction[0] == label and title_words <= set(introduction[1:]):
                return True
    if not label.endswith(family) or not any(
        word in label.removesuffix(family) for word in parts - _ACCESSORIES if len(word) >= 3
    ):
        return False
    identifiers = {w for w in driver if w.isalpha() and len(w) > 1} - _ACCESSORIES
    for name, start, end in _spans(intro):
        if name != label:
            continue
        before, after = intro[:start].strip(), intro[end:].strip()
        if (
            before in {"", "the"}
            and identifiers <= parts
            and re.match(r"(?:类|class\b)", after, re.ASCII)
        ):
            return True
        if re.fullmatch(r"(?:this is the )?driver(?: library)? (?:of|for)", before):
            return True
        if before == "这是" and re.match("的驱动(?:程序)?库", after):
            return True
    return False


def _scope(owner, asset, named, rest, classes, intro):
    """A product heading licenses that product only, not a similarly named class."""
    aliases = _titles(asset.get("family"), asset.get("subject"))
    family = asset.get("family")
    if family == "m5ui" and _compact(fold(owner)) not in aliases:
        return None
    if named:
        if family in _ACCESSORIES and _compact(named) not in aliases:
            # A shared driver named in the Pro manual is not evidence that the
            # ordinary board supports its features, or conversely.
            editions = rf"(?:pro|lite|plus|mini|adv|v\d+(?:\.\d+)*)(?=(?:{family})?$)"
            for name in aliases:
                if (
                    re.sub(editions, "", name) == _compact(named)
                    or re.sub(editions, "", _compact(named)) == name
                ):
                    return None
        return rest if fold(owner) == named else None
    spans = {name: (start, end) for name, start, end in _spans(rest)}
    if (label := _compact(fold(owner))) in spans:
        start, end = spans[label]
        return rest[:start] + " " + rest[end:]
    if family not in _ACCESSORIES:
        return rest
    if (
        label in aliases
        or label.removesuffix(family) in aliases
        or (len(label) >= 3 and label + family in aliases)
    ):
        return rest
    # A versioned heading may document an unversioned class; only this
    # exact version can use it. Never derive another product from its name.
    for name in aliases:
        if re.sub(r"v\d+(?:\.\d+)*", "", name) == label:
            return rest
    if _introduced(owner, asset, classes, intro):
        return rest
    return None


def _empty_read(prose):
    """Use only the getter clause. qualifiers_supported verifies the signature."""
    first = re.split(r"[。;；]|\.\s", fold(prose), maxsplit=1)[0]
    if not (prefix := _NO_ARGUMENT.match(first)):
        return ""
    result = first[prefix.end() :].lstrip(" ,")
    if re.match(r"(?:returns?|reads?|gets?)\b|返回|读取|获取", result, re.ASCII):
        return result
    return ""


def _declarations(db, sid, asset, named, rest):
    rows = db.execute(
        """SELECT c.heading, c.line_start, substr(c.snippet,1,384) AS snippet
           FROM chunks c JOIN extracted e USING(asset_id)
           WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start LIMIT 1025""",
        (sid, PARSER_VERSION),
    ).fetchall()
    if len(rows) > 1024:
        return
    intro = "\n".join(
        fold(r["snippet"])
        for r in rows[:10]
        if r["line_start"] <= 10 and not r["snippet"].startswith(("#", "- ", "|"))
    )[:500]
    classes = {
        _compact(fold(m[1])) for r in rows if (m := re.match(r"^class (\w+)\b", r["heading"], re.ASCII))
    }
    family = asset.get("family")
    title = _page_title(asset, rows) if not named and family in _ACCESSORIES else ""
    driver = _declared_driver(asset, rows, title)
    # Some product references explicitly document an inherited API. Only a
    # direct, single-base declaration on the requested product page can link
    # those sections. A shared stem or another page cannot provide the link.
    inherited = set()
    overridden = set()
    if title:
        labels = _titles(family, title)
        bases = {r["heading"] for r in rows if r["snippet"].startswith("## ")}
        parents = {
            (m[1], m[2])
            for heading in bases
            if (m := re.fullmatch(r"class (\w+)\((\w+)\)", heading, re.ASCII))
            and {fold(m[1]), fold(m[1]) + family} & labels
            and "class " + m[2] in bases
        }
        if len(parents) == 1:
            child, parent = parents.pop()
            inherited.add(parent)
            overridden = {m[2] for r in rows if (m := _HEADING.match(r["heading"])) and m[1] == child}
    needs = {}
    rest, omitted = _NO_ARGUMENT.subn(" ", rest)
    for heading, section in groupby(rows, key=lambda r: r["heading"]):
        title, *body = section
        if not title["snippet"].startswith("### ") or not (decl := _HEADING.match(heading)):
            continue
        owner, leaf = decl.groups()
        if owner in inherited and leaf in overridden:
            continue
        if leaf.startswith("_") or leaf.isupper() or leaf.istitle():
            continue
        if not owner:
            if named or asset.get("family") not in {"software", "system"} or "(" not in heading:
                continue
            owner = ""
        if owner not in needs:
            question = _scope(owner, asset, named, rest, classes, intro)
            if question is None and ((driver and owner == driver) or owner in inherited):
                question = rest
            needs[owner] = terms.need(question) if question is not None else None
        if not (need := needs[owner]):
            continue
        # A heading without an intervening blank line shares its chunk
        # with the explanation. Do not choose a later parameter or example.
        inline = title["snippet"].partition("\n")[2].strip()
        if inline:
            explanation, prose = title, inline
        else:
            explanation = next(
                (r for r in body if not r["snippet"].startswith(("#", "- ", ">", "```"))), None
            )
            prose = explanation["snippet"] if explanation else ""
        strength = None
        if not re.search(r"placeholder|not implemented|not supported|不支持|未实现", fold(prose)):
            if omitted:
                result = _empty_read(prose)
                if (
                    omitted == 1
                    and need.verb == "get"
                    and need.fields
                    and need.fields <= terms.words(result)
                ):
                    strength = terms.score(need, leaf, result, owner, intro)
            else:
                strength = terms.score(need, leaf, prose, owner, intro)
            if (
                not omitted
                and strength is None
                and need.verb == "get"
                and not terms.conflict(leaf, prose)
            ):
                # A declared return can specify the representation omitted
                # from the opening prose. Cite that very line, never a sample.
                for detail in body:
                    if re.match(
                        r"^-\s*(?:returns?|rtype|返回值?)(?:\s+type)?\s*[:：]",
                        detail["snippet"],
                        re.IGNORECASE,
                    ):
                        strength = terms.score(need, leaf, prose, owner, intro, detail["snippet"])
                        if strength is not None:
                            explanation = detail
                            break
        yield strength, (owner + "." if owner else "") + leaf, title, explanation


def bind(db, assets, text):
    """Search only the authorized current page(s), abstaining on ties."""
    missing = MethodFocus({}, "", {})
    plain = _widget(fold(text))
    # Avoid treating the auxiliary in "how can I" as a bus name. For a
    # bounded heading search, prefer identifiers over ordinary prose terms.
    plain = re.sub(r"\b(?:how )?(?:can|could|would|should|do|may) i\b", " ", plain, flags=re.ASCII)
    exact = {
        word.casefold()
        for word in re.findall(r"\b[a-zA-Z][\w.]+", text, re.ASCII)
        if re.search(r"[A-Z0-9_.]", word[1:])
    }
    targets = _targets(db, assets, plain, exact, spelling=text)
    if not targets:
        if re.search(r"\b[a-z_]\w*\.[a-z_]\w*", plain, re.ASCII):
            return None
        return missing
    if len(targets) > 6:
        return missing
    hits = defaultdict(list)
    required = qualifiers(text)
    # A class can have separate pages for additional methods. Conversely,
    # conflicting descriptions of the same method in independent references
    # cannot be resolved just by accepting whichever prose scored higher.
    sources = defaultdict(set)
    for sid, named, rest in targets:
        a = assets[sid]
        source = _source(a)
        for weight, method, title, desc in _declarations(db, sid, a, named, rest):
            # Only the same declaration at the same line in two projections
            # verified from identical RST bytes may bridge a commit change.
            origin = (
                (a["_shared_rst"], title["heading"].removeprefix("说明 · "))
                if a.get("_shared_rst")
                else source
            )
            sources[method].add((origin, title["line_start"] if a.get("path_in_repo") else None))
            if weight is not None and qualifiers_supported(
                required, title["heading"] + " " + (desc["snippet"] if desc else "")
            ):
                hits[method].append((weight, sid, title, desc))
    if not hits:
        return missing
    best = {name: max(v[0] for v in evidence) for name, evidence in hits.items()}
    strongest = max(best.values())
    selected = [name for name, s in best.items() if s == strongest]
    if len(selected) != 1:
        return missing
    method = selected[0]
    if any(name != method and terms.name_parts(name) == terms.name_parts(method) for name in hits):
        return missing
    evidence = hits[method]
    preferred = "zh_CN" if re.search(r"[\u3400-\u9fff]", text) else "en"
    coverage = max(weight[-1] for weight, _, _, _ in evidence)
    if len({assets[sid].get("locale") for _, sid, _, _ in evidence}) != len(evidence):
        return missing
    if len(sources[method]) != 1:
        return missing
    pages, rows = {}, {}
    for weight, sid, title, desc in evidence:
        pages[sid] = a = assets[sid]
        for row in (title, desc):
            if row is not None:
                rows[sid, row["line_start"]] = (
                    row is not desc,
                    weight[-1] != coverage,
                    a.get("locale") != preferred,
                    weight != best[method],
                )
    return MethodFocus(pages, method, rows)
