"""Interpret natural-language UIFlow hardware questions within authorized API pages."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from . import uiflow_lookup, uiflow_methods, uiflow_terms
from .originals import BINARY_TYPES, TEXT_TYPES
from .parsers import PARSER_VERSION
from .parsers_facts import fold

# Match the words in the request and in the visible method declarations with
# the same grammar. The published heading supplies the class and full spelling.
_TOPICS = {
    "imu": r"\b(?:imu|accelerometer|acceleration|gyro(?:scope)?|magnetometer)\b|加速度|陀螺仪|磁力计",
    "button": r"\bbuttons?\b|按钮|按键",
    "speaker": r"\bspeaker\b|扬声器|喇叭",
    "mic": r"\bmic(?:rophone)?\b|麦克风",
    "rtc": r"\brtc\b|实时时钟",
    "display": r"\b(?:display|screen)\b|屏幕|显示屏",
    "touch": r"\btouch\b|触摸|触点",
    "i2c": r"\bi2c\b",
}
_KEY = re.compile(
    r"(?<![\w.])(?:m5\.)?btn\s*([a-z0-9_]+)\b"
    r"|(?:\bbutton|按键|按钮)\s*([abc])\b|\b([abc])\s*(?:键|按键|按钮)",
    re.ASCII | re.IGNORECASE,
)
_LEAF = re.compile(r"\b[a-z]+[A-Z][a-zA-Z0-9_]*\b", re.ASCII)
_QUALIFIED = re.compile(r"(?<![\w.])([a-z_]\w*(?:\.[a-z_]\w*)+)(?!\w|\.\w)", re.ASCII | re.IGNORECASE)
# Unit is usually an external peripheral, but a numbered controller can
# include that word. Keep the *entire* label as a mandatory matrix lookup.
_NUMBERED_UNIT = re.compile(r"\bunit\s+(?=[a-z0-9_-]*[0-9])[a-z][a-z0-9_-]*\b", re.ASCII)
_RATING = re.compile(
    r"功耗|重量|电流|供电|电压|规格|精度|量程|灵敏度|\b(?:voltage|wattage|accuracy|dimensions?|range|sensitivity)\b",
    re.ASCII,
)
_OTHER = re.compile(
    r"外接|扩展|模块|单元|示例|例程|积木|文件|下载|教程|文档中心|固件|安装|服务|原件|原理图|接线|"
    r"图片|相册|图纸|尺寸|功率|引脚|板卡|烧录|上传|兼容|端口|手册|"
    r"\b(?:units?|external|modules?|hats?|examples?|samples?(?!\s+rate)|blocks?|files?|download|tutorials?|"
    r"firmware|installation|install|services?|support(?:ed|s)?|photos?|pictures?|gallery|schematics?|"
    r"datasheets?|specs?|specifications?|power|voltage|dimensions?|pinout|pins?|gpio|ports?|arduino)\b",
    re.ASCII,
)
# Any other ASCII words, including unknown controller suffixes, remain a
# constraint. A product-free match must never drop an unrecognized model.
_PROSE = frozenset(
    """a an the and or of in on for from as at by with to into using use built internal m5stack
    i we me my how do does can may you it please if whether which what when that tell tells get gives
    returns return check test detect read set change adjust find call method methods api
    determine let know indicate should see rising falling attach detach
    function functions code micropython board controller different difference distinguish between
    vs compare than state is was has been just now currently current still being already event
    events edge transition changes changed each single double twice click clicks clicked clicking press presses pressing pressed
    short long held hold holding down release released up callback callbacks register remove not
    cancel add confirmed confirm confirming unregister data type enabled detected present available
    acceleration accelerometer gyro gyroscope angular velocity magnetometer magnetic field
    volume level ratio percentage master sound playing playback stop audio record recording sampling
    sample rate utc time date local zone timezone string text draw rectangle filled fill outline
    rotation rotate clear width height horizontal vertical resolution count number points point touch coordinate coordinates scan
    addresses address devices device bus write initialize initialization main loop update poll refresh""".split()  # noqa: SIM905
)
_VERSION = re.compile(
    r"(?<![a-z0-9_.])uiflow\s*2(?:\.0)?(?![a-z0-9_]|\.[a-z0-9_])", re.ASCII | re.IGNORECASE
)
_RELEASE = re.compile(
    r"(?<![a-z0-9_.])uiflow\s*v?(\d+(?:\.\d+)*)(?![a-z0-9_]|\.[a-z0-9_])", re.ASCII | re.IGNORECASE
)
_CALL = re.compile(
    r"(?:(?:中|的)?\s*(?:api|方法|(?:如何|怎么|怎样)?(?:调用|使用)|查询)\s*"
    r"|how\s+(?:to|do\s+i)\s+(?:call|use)\s+)?"
    r"([a-z_]\w*(?:\.[a-z_]\w*)+)(?:\s*\([^()\n]*\))?"
    r"(?:\s*的?\s*(?:用法|参数(?:有哪些)?|返回值|(?:怎么|如何|怎样)(?:使用|调用|用)|方法|说明|"
    r"(?:需要|应该|要)?传(?:入)?(?:什么|哪些)参数))?",
    re.ASCII | re.IGNORECASE,
)
_FILE_LIKE_APIS = frozenset(
    {"atomicstepmotorbase.step", "detectionresult.h", "qrcode.h", "response.json"}
)
_BOARD_QUERY_WORD = re.compile(
    r"pins?|pinout|gpio|sda|scl|ports?|porta|boards?|controllers?|supports?|supported|"
    r"m5ui|lvgl|usb|device|firmware|packages?|capabilities|a|which|what|are|on|does|by|in|"
    r"compatible|with|default"
)
_BOARD_QUERY_ZH = re.compile(
    r"开发板|板卡|主机|控制器|板型|支持|兼容|内置|预装|哪些|哪个|几个|什么|是否|默认|"
    r"端口|接口|引脚|引腳|管脚|脚位|映射|编号|分配|板卡能力|固件包|可以|怎么|多少|"
    r"请问|查询|设置|分别|[的下有是和与在中吗呢用]"
)


def _board_reference(text: str) -> str | None:
    """Match the board port pin and firmware package tables, leaving other domains alone."""
    text = text.casefold()
    if re.search(
        r"文档中心|服务|网络|蓝牙|端口(?:号|\s*\d+)|教程|示例|例程|接线|文件|下载|安装|烧录|升级|原理图|规格|供电|电压|电流|功率"
        r"|\b(?:services?|network|tcp|udp|https?|tutorials?|examples?|wiring|download|install|"
        r"flash|schematics?|power|voltage|current|bluetooth|wi-?fi|port\s*(?:\d+|number))\b",
        text,
        re.ASCII,
    ) or set(re.findall(r"\.(\w+)\b", text, re.ASCII)) & (BINARY_TYPES | TEXT_TYPES):
        return None
    if re.search(
        r"引脚|引腳|管脚|脚位|端口|接口\s*[abc]\b"
        r"|\b(?:pins?|pinouts?|gpio\d*|sda|scl|ports?(?:[\s_-]*[abc])?)\b",
        text,
        re.ASCII,
    ):
        return "pins"
    if re.search(r"板卡能力|固件包|\b(?:board capabilities|firmware packages?)\b", text, re.ASCII):
        return "packages"
    if re.search(
        r"支持|兼容|内置|预装|\b(?:supports?|supported|compatible)\b", text, re.ASCII
    ) and re.search(
        r"开发板|板卡|主机|控制器|板型|\b(?:boards?|controllers?|m5ui|lvgl|usb\.device)\b",
        text,
        re.ASCII,
    ):
        return "support"
    return None


def names_v2(q: str) -> bool:
    return bool(_VERSION.search(unicodedata.normalize("NFKC", q))) and not unsupported_release(q)


def explicit(q: str) -> bool:
    """Recognize an explicit UIFlow2 API, board table or operation before tutorial routing.

    This is only an intent signal. Callers must independently restrict the
    caller's collections, filters and visible revisions.
    """
    text = unicodedata.normalize("NFKC", q).strip().rstrip("?。!").strip()
    if not names_v2(text):
        return False
    # A positional argument question can need a worked explanation from
    # another guide. Keep that guide eligible alongside the API manual.
    if re.search(r"[a-z_]\w*(?:\.[a-z_]\w*)+", text, re.ASCII | re.IGNORECASE) and re.search(
        r"第\s*[一二三四五六七八九十0-9]+\s*个?\s*(?:入参|参数)"
        r"|\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
        r"\d+(?:st|nd|rd|th))\s+(?:argument|param(?:eter)?)\b",
        text,
        re.ASCII | re.IGNORECASE,
    ):
        return False
    return _api_intent(_VERSION.sub(" ", text).strip())


def unsupported_release(q):
    return any(v not in ("2", "2.0") for v in _RELEASE.findall(unicodedata.normalize("NFKC", q)))


def unsupported_api(q):
    """A request for another API release cannot use v2 or incidental product mentions."""
    text = unicodedata.normalize("NFKC", q).strip().rstrip("?。!").strip()
    return unsupported_release(text) and _api_intent(_RELEASE.sub(" ", text).strip())


def _api_intent(query):
    if bounds := uiflow_lookup.parameter_request(query):
        if bounds["owner"]:
            return True
        query = bounds["method"]
    if call := _CALL.fullmatch(_wrapper(query)):
        name = call[1].casefold()
        suffix = name.rsplit(".", 1)[-1]
        return name in _FILE_LIKE_APIS or suffix not in TEXT_TYPES | BINARY_TYPES | {
            "com",
            "org",
            "net",
            "cn",
        }
    if re.search(
        r"(?<![a-z0-9_.])[a-z_]\w*(?:\.[a-z_]\w*)+\s*\([^()\n]{0,128}\)",
        query,
        re.ASCII | re.IGNORECASE,
    ) and not re.search(
        r"文档中心|服务|教程|下载|文件|烧录|安装|从哪里|怎么找|找不到|https?://", query, re.IGNORECASE
    ):
        return True
    return (
        _operation(query) is not None
        or _board_reference(query) is not None
        or uiflow_methods.request(query) is not None
        or uiflow_lookup.intent(query)
    )


def numeric_example(text):
    """A question about one concrete call can be answered by its printed example."""
    matches = re.findall(
        r"\b[a-z_]\w*(?:\.[a-z_]\w*)*\.(\w+)\(\s*(-?(?:0x[\da-f]+|\d+(?:\.\d+)?))\s*\)",
        text,
        re.IGNORECASE | re.ASCII,
    )
    if len(matches) != 1:
        return None
    method, value = matches[0]
    return re.compile(
        r"\b" + re.escape(method) + r"\(\s*" + re.escape(value) + r"\s*\)", re.IGNORECASE | re.ASCII
    )


def _wrapper(text):
    return re.sub(r"\s+(?:in|with|on)$", "", text.strip(), flags=re.ASCII | re.IGNORECASE)


def declaration(text, required):
    """Retain spelling through polite wrappers, without dropping model constraints."""
    call = _CALL.fullmatch(_wrapper(text))
    if not call or fold(call[1]) not in required:
        return None
    if required == [fold(call[1])]:
        return call[1]
    # A literal bus address in a numeric argument list is not a board name.
    # Model names next to a call, including a mixed argument list, stay bound.
    number = r"(?:0x[0-9a-f]{1,8}|[0-9]+)"
    if re.search(rf"\(\s*{number}(?:\s*,\s*{number})*\s*\)", fold(text)) and all(
        code == fold(call[1]) or re.fullmatch(r"0x[0-9a-f]{1,8}", code) for code in required
    ):
        return call[1]
    return None


@dataclass(frozen=True)
class Focus:
    pages: dict
    method: str

    def priority(self, row):
        """Prefer the localized explanation under the named declaration."""
        term = self.method.casefold()
        header = term in fold(row["heading"])
        snippet = fold(row["snippet"])
        zh = self.pages[row["asset_id"]].get("locale") == "zh_CN"
        title_only = snippet.startswith("#") and "\n" not in snippet
        return not (header or term in snippet), not zh, not header, title_only


@dataclass(frozen=True)
class BoardRow:
    pages: dict
    model: str
    section: str
    chinese: bool
    i2c: bool
    method: str = ""

    def matches(self, row, owner=None):
        """Require an exact controller label within the table's first cell."""
        page = self.pages[row["asset_id"]]
        return bool(
            page.get("family") == "quick-reference"
            and page.get("role") == "reference"
            and row["heading"].startswith(self.section)
            and (cell := re.match(r"- (?:Board|开发板): ([^|]+)\|", row["snippet"]))
            and self.model in {fold(v).replace(" ", "") for v in cell[1].split(",")}
            and (not self.i2c or ("| SCL:" in row["snippet"] and "| SDA:" in row["snippet"]))
        )

    def priority(self, row):
        """Boost only a matching first cell. Never infer package support or pin values."""
        if self.matches(row):
            page = self.pages[row["asset_id"]]
            return (False, self.chinese != (page.get("locale") == "zh_CN"))
        return (True,)


def _board_focus(assets, text, target):
    if re.search(r"[\u3400-\u9fff]", _BOARD_QUERY_ZH.sub("", text)):
        return None
    # Removing the question words leaves the complete board label, including
    # suffixes such as ADV. Unknown text prevents a row from being promoted.
    words = re.findall(r"[a-z0-9]+", _VERSION.sub(" ", text.casefold()))
    i2c = target == "pins" and "i2c" in words
    if i2c:
        words.remove("i2c")
    model = "".join(w for w in words if not _BOARD_QUERY_WORD.fullmatch(w))
    if model:
        section = "Board Port Pins" if target == "pins" else "Firmware Packages"
        return BoardRow(assets, model, section, bool(re.search(r"[\u3400-\u9fff]", text)), i2c)
    # The English overviews include the full controller lists. The excerpts
    # may contain just the translated introductions. The package table only
    # compares selected controllers and must not stand for all supported ones.
    if target == "packages" and ("固件包" in text or "firmware" in words):
        family, subject, phrase = "quick-reference", "Board Capabilities", "Firmware Packages"
    elif target != "support":
        return None
    elif {"m5ui", "lvgl"}.intersection(words):
        family, subject, phrase = "m5ui", "M5UI", "Supported Controllers"
    elif set(words).isdisjoint({"usb", "device"}):
        family, subject, phrase = "get-started", "Get Started", "supports the following boards"
    else:
        return None
    pages = {
        sid: a
        for sid, a in assets.items()
        if a.get("family") == family
        and a.get("subject") == subject
        and a.get("locale") == "en"
        and a.get("role") in {"api_reference", "tutorial", "reference"}
    }
    return Focus(pages, phrase) if pages else None


def _words(name):
    """Split an API leaf at word boundaries without broadening class-name matches."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", name).casefold()


def _action(subject, phrase):
    """Identify a requested operation or the meaning of a declared method name."""

    def has(pattern):
        return bool(re.search(pattern, phrase, re.ASCII))

    if subject == "button":
        if has(r"时长|多久|几秒|多长时间|三次|三击|\b(?:duration|triple)\b"):
            return None
        if has(r"更新|刷新|轮询|\b(?:update|refresh|poll)\b"):
            return "update"
        if has(r"回调|\bcallbacks?\b"):
            return (
                "remove callback"
                if has(r"移除|取消|删除|注销|\b(?:remove|cancel|unregister|detach)\b")
                else "callback"
            )
        if has(r"双击|连按两次|\b(?:double|twice|(?:two|2) clicks?)\b"):
            return "double"
        if has(r"单击|点击一次|单次点击|\bsingle\b"):
            return "single"
        if has(r"短按|点击|\bclick"):
            return "click"
        if has(r"长按|按住|\b(?:long|held|hold|holding)\b"):
            return (
                "holding" if has(r"按住|正在|还在|仍|处于|状态|\b(?:holding|still|being)\b") else "hold"
            )
        event = has(r"刚|事件|瞬间|变成|变为|转为|按下时|释放时|\b(?:was|just|event|edge|transition)\b")
        if has(r"松开|释放|\b(?:release[ds]?|up)\b") and not has(r"(?:变成|变为|转为)按下|to pressed"):
            state = has(r"当前|现在|处于|状态|\b(?:is|currently|state)\b")
            return "released" if state and not event else "release event"
        if has(r"未按下|(?<!有)没(?:有)?(?:被)?按下|\bnot pressed\b"):
            return "released"
        if has(r"按下|按着|\b(?:press(?:es|ed|ing)?|down)\b"):
            return "press event" if event else "pressed"
    if subject == "imu":
        if has(r"陀螺仪|角速度|\b(?:gyro\w*|angular velocity)\b"):
            return "gyro"
        if has(r"磁力计|磁场|\bmag\w*\b"):
            return "magnetic"
        if has(r"加速度|\baccel\w*\b"):
            return "acceleration"
        if has(r"检测|探测到|识别到|可用|启用|\b(?:enabled|detected|present|available)\b"):
            return "enabled"
        if has(r"型号|类型|\btype\b"):
            return "type"
    head = uiflow_terms.requested(phrase)
    write = (
        head == "set"
        or head != "get"
        and has(r"设置|设定|调整|调节|修改|改成|写入|\b(?:set|adjust|change|write)\b")
    )
    read = (
        head == "get"
        or not write
        and has(
            r"读取|获取|查询|查看|读出|当前|返回|拿到|获得|[么何样想][读查]|\b(?:get|read|returns?|current|check)\b"
        )
    )
    if subject == "speaker":
        if has(r"通道|声道|频道|\bchannel"):
            return None
        if has(r"音量|\bvolume\b"):
            scale = " percentage" if has(r"百分比|百分之|比例|比值|percentage|\bratio\b") else ""
            return ("volume" if read else "set volume") + scale
        if has(r"停止|\bstop\b"):
            return "stop"
        if has(r"正在播放|\bis playing\b"):
            return "playing"
    if subject == "mic" and not has(r"\b(?:wav|file)\b"):
        if has(r"采样率|\bsampl(?:e|ing) rate\b"):
            return "read rate" if read else "set rate"
        if has(r"正在录音|录音状态|在录音吗|\bis recording\b"):
            return "recording"
        if has(r"录音|录制|\brecord\b"):
            return "record"
    if subject == "rtc":
        if has(r"(?:用户|rtc)\s*(?:内存|存储区)|\bmemory\b"):
            return "memory"
        if has(r"时区|\btime ?zone\b"):
            return "zone"
        if has(r"时间|日期|\b(?:time|date|datetime)\b"):
            return "local" if has(r"本地|当地|\blocal\b") else "utc"
    if subject == "display":
        if has(r"文字|文本|字符串|标题|\b(?:text|string)\b") and has(r"宽|\bwidth\b"):
            return "set text width" if write else "text width"
        if has(r"字体高度|字高|\bfont height\b"):
            return "set font height" if write else "font height"
        if has(r"电子墨水|电子纸|墨水屏|\bepd\b"):
            if has(r"模式|\bmode\b"):
                return "epd mode" if read else "set epd mode"
            if has(r"是否|是不是|判断|\bis\b"):
                return "is epd"
        if has(r"清空|清除|清屏|\bclear\b"):
            return "clear"
        # Physical display size and pixel resolution are separate questions.
        # Only bind explicit accessors or a request to obtain the value in code.
        if has(
            r"^(?:width|height)$|方法|函数|获取|读取|查询|\b(?:api|method|function|get|read|returns?)\b"
        ) and not has(r"文字|文本|字体|字符串|\b(?:font|text|string)\b"):
            width = has(r"水平分辨率|宽度|\b(?:width|horizontal resolution)\b")
            height = has(r"垂直分辨率|高度|\b(?:height|vertical resolution)\b")
            if width != height:
                return "width" if width else "height"
        if has(r"旋转|\brotat"):
            return "rotation" if read else "set rotation"
        if has(r"矩形|\brect(?:angle)?\b") and not has(r"圆角|\bround"):
            return "fill" if has(r"填充|实心|\bfill") else "outline"
        if has(r"文字|字符串|文本|\b(?:string|draw text)\b") and not has(
            r"宽度|高度|颜色|大小|字号|\b(?:width|height|color|size)\b"
        ):
            return "string"
    if subject == "touch":
        if has(r"数量|总数|几个|多少|\b(?:count|number)\b"):
            return "count"
        axes = set(re.findall(r"\b[xy]\b", phrase, re.ASCII))
        if len(axes) == 1:
            return next(iter(axes))
    if subject == "i2c":
        if has(r"扫描|搜索地址|\bscan\b"):
            return "scan"
        if has(r"寄存器|\b(?:mem|register)\b"):
            if has(r"读|\bread"):
                return "read register"
            if has(r"写|\bwrite"):
                return "write register"
    return None


@dataclass(frozen=True)
class Operation:
    subject: str
    actions: frozenset[str] = frozenset()
    chinese: bool = False
    key: str = ""
    board: str = ""
    literal: str = ""


def _controller(text, topic):
    """Keep all non-prose words, including one-letter suffixes after a model.

    The result can only match against a full first cell in the requested
    class's own controller matrix. X and Y are axes only for touch queries.
    """
    text = re.sub(_TOPICS[topic], " ", text.casefold(), flags=re.ASCII)
    if topic == "display":
        text = re.sub(r"\bepd\b", " ", text, flags=re.ASCII)
    if topic == "touch":
        text = re.sub(_TOPICS["display"] + r"|\b[xy]\b", " ", text, flags=re.ASCII)
    if topic == "imu":
        # These describe the result or the detection phase, not a controller.
        # A board name and all of its suffixes still have to match the table.
        text = re.sub(r"\b(?:all|axes|tuple|during|startup|boot|sensor)\b", " ", text, flags=re.ASCII)
    if topic == "button":
        text = re.sub(r"\bin progress\b", " ", text, flags=re.ASCII)
    if topic == "i2c":
        text = re.sub(r"\b(?:a )?(?:(?:given|specified) )?number of bytes\b", " ", text, flags=re.ASCII)
    words = re.findall(r"[a-z0-9]+", uiflow_lookup.without_operands(text))
    model = []
    previous = -2
    for i, word in enumerate(words):
        prose = word in _PROSE or (word.endswith("s") and word[:-1] in _PROSE)
        if prose and not (word == "a" and previous == i - 1):
            continue
        model.append(word)
        previous = i
    return "".join(model)


def _comparison(raw, phrase):
    identifiers = re.findall(r"\b(?:is|was)[A-Z]\w*\b", raw, re.ASCII)
    if identifiers:
        # Explicit identifiers must occur verbatim in one explanatory passage.
        return frozenset(identifiers) if len(set(identifiers)) >= 2 else frozenset()
    features = {
        label
        for regex, label in (
            (r"单击|single", "single"),
            (r"双击|double", "double"),
            (r"短按|short", "click"),
        )
        if re.search(regex, phrase, re.ASCII)
    }
    # A named transition and the ongoing state may refer to the same key.
    # Keep both meanings, then require one passage to explain them together.
    state = re.search(r"状态|当前|持续|正在|\b(?:state|currently|still)\b", phrase, re.ASCII)
    for pattern, event, ongoing in (
        (r"按下|(?<!long )(?<!short )\bpress(?:ed)?\b", "press event", "pressed"),
        (r"松开|释放|\brelease[ds]?\b", "release event", "released"),
        (r"长按|按住|\b(?:long press|hold|held|holding)\b", "hold", "holding"),
    ):
        if re.search(pattern, phrase, re.ASCII):
            features.add(event)
            if state:
                features.add(ongoing)
    return frozenset(features) if len(features) >= 2 else frozenset()


def _operation(text):
    raw = unicodedata.normalize("NFKC", text)
    phrase = fold(raw)
    keys = {"btn" + (m[1] or m[2] or m[3]) for m in _KEY.finditer(phrase)}
    if _OTHER.search(_NUMBERED_UNIT.sub(" ", phrase)) or _RATING.search(phrase):
        return None
    topics = {topic for topic, pattern in _TOPICS.items() if re.search(pattern, phrase, re.ASCII)}
    if keys:
        topics.add("button")
    if topics == {"touch", "display"} and re.search(
        r"触点|坐标|\btouch (?:points?|coordinates?)\b", phrase, re.ASCII
    ):
        topics.remove("display")
    if len(topics) != 1:
        return None
    topic = topics.pop()
    # A class prefix in prose is a subject, not an explicit method name.
    raw = re.sub(rf"(?<![\w.])m5\.({topic})(?![\w.(])", r"\1", raw, flags=re.ASCII | re.IGNORECASE)
    compare = topic == "button" and re.search(
        r"区别|不同|区分|比较|按下\s*(?:与|和|或|、)\s*(?:松开|释放)"
        r"|(?:单击|双击|短按|长按)\s*(?:和|或|与|、)\s*(?:单击|双击|短按|长按)"
        r"|\b(?:compare|different|difference|distinguish|vs|press and release)\b"
        r"|\b(?:single|double|long|short)(?:[ -](?:click|press))? (?:and|or) (?:single|double|long|short)\b",
        phrase,
        re.ASCII,
    )
    calls = [name for name in _QUALIFIED.findall(raw) if not _KEY.fullmatch(name)]
    rest = _KEY.sub(" ", _QUALIFIED.sub(" ", raw))
    leaves = _LEAF.findall(rest)
    board = _controller(_LEAF.sub(" ", rest), topic)
    literal = ""
    # Bare class calls have a strict, independent identifier retrieval path.
    # Resolve an instance alias or a board qualifier only inside this topic.
    if calls:
        owners = [name.rsplit(".", 1)[0] for name in calls]
        if any(not _KEY.fullmatch(o) and fold(o).removeprefix("m5.") != topic for o in owners):
            return None
        if not compare:
            if len(calls) != 1 or not (keys or board) or (not keys and re.search(r"\(\s*[^)\s]", raw)):
                return None
            literal = calls[0].rsplit(".", 1)[1]
    elif leaves and not compare:
        if len(leaves) != 1:
            return None
        literal = leaves[0]
    if compare:
        actions = _comparison(raw, phrase)
    else:
        action = _action(topic, _words(raw))
        if (
            topic in {"imu", "button"}
            and not (topic == "imu" and action == "enabled")
            and re.search(r"初始化|启动|\binitializ", phrase, re.ASCII)
        ):
            action = "initialize"
        if not (
            action
            or keys
            or literal
            or re.search(r"方法|函数|\b(?:api|method|function)\b", phrase, re.ASCII)
        ):
            return None
        actions = frozenset([action]) if action else frozenset()
    if (
        len(keys) > 1
        or (board and "版" in phrase)
        or re.search(r"未知(?:型号|主机|机型|开发板)", phrase)
        or (
            topic in {"speaker", "mic", "display", "i2c"}
            and not literal
            and re.search(r"读取|读出|获取|查询|读写|\b(?:get|read)\b", phrase, re.ASCII)
            and re.search(r"设置|设定|调整|修改|写入|读写|\b(?:set|write)\b", phrase, re.ASCII)
        )
    ):
        return Operation(topic)
    return Operation(
        topic,
        actions,
        bool(re.search(r"[\u3400-\u9fff]", phrase)),
        next(iter(keys), ""),
        board,
        literal,
    )


def _matrix(lines):
    """Read the controller matrix in the RST grid retained by the API importer."""
    header = None
    for i, line in enumerate(lines, 1):
        if header and line.startswith("#"):
            break
        note = re.match(r"^- Controller: ([^|]+)\| [^|]*? path: .*?\x60M5\.(\w+)\x60", line)
        if note:
            yield i, fold(note[1]), {"peripheral": fold(note[2])}
        if not (line.strip().startswith("|") and line.strip().endswith("|")):
            continue
        cells = [fold(c) for c in line.strip()[1:-1].replace("|S|", "yes").split("|")]
        if cells[0] == "controller":
            header = cells
        elif header and len(cells) == len(header):
            yield i, cells[0], dict(zip(header[1:], cells[1:], strict=True))


def _supported(op, cells):
    if "peripheral" in cells:
        return cells["peripheral"] == op.subject
    if op.subject == "button":
        if op.key:
            return cells.get(op.key) == "yes"
        return any(v == "yes" for k, v in cells.items() if k.startswith("btn"))
    if op.subject == "imu":
        sensor = "magnetometer" if "magnetic" in op.actions else "accelerometer"
        return any(
            sensor in k and v not in ("", "none", "-", "n/a", "?", "unknown", "not supported")
            for k, v in cells.items()
        )
    return "yes" in cells.values()


def _supporting_row(db, pages, op):
    """Resolve qualifiers from visible pages only. A blank cell never proves support."""
    if not (op.board or op.key):
        return pages, None
    evidence = []
    seen = set()
    for sid in pages:
        source = db.execute(
            "SELECT substr(text,1,16384) FROM extracted WHERE asset_id=? AND parser=?",
            (sid, PARSER_VERSION),
        ).fetchone()
        if not source:
            continue
        text = source[0]
        if op.key and re.search(rf"\b{re.escape(op.key)}\b", text.casefold(), re.ASCII):
            seen.add(pages[sid].get("source_rev"))
        if not op.board:
            continue
        for i, name, cells in _matrix(text.splitlines()):
            if op.board in {re.sub(r"[ -]", "", part) for part in re.split("[/,]", name)}:
                if not _supported(op, cells):
                    return {}, None
                evidence.append((sid, i))
    if op.board:
        if len(evidence) != 1:
            return {}, None
        seen = {pages[evidence[0][0]].get("source_rev")}
    # A localized explanation may accompany the original support table
    # only when they belong to the same published revision.
    eligible = {sid: page for sid, page in pages.items() if page.get("source_rev") in seen}
    return eligible, evidence[0] if evidence else None


_DECL = re.compile(
    r"^(?:说明\s*·\s*)?(?:M5\.)?([a-z_]\w*)\.([a-z_]\w*)\s*(?=\(|$)", re.ASCII | re.IGNORECASE
)


@dataclass(frozen=True)
class OperationFocus:
    pages: dict
    op: Operation
    evidence: tuple | None
    required: frozenset = frozenset()

    @property
    def method(self):
        # Include table labels so that the support row can be returned alongside
        # the actual method. The row check below is mandatory, not a ranking hint.
        return f"{self.op.subject} {self.op.key} {self.op.board} controller"

    def support(self, row):
        return bool(
            self.evidence
            and row["asset_id"] == self.evidence[0]
            and row["line_start"] <= self.evidence[1] <= row["line_end"]
        )

    def limitation(self, row):
        # Some keys report only click events through a power controller.
        # Never bury their published limitations beneath the generic class API.
        return bool(
            self.op.key
            and not self.op.literal
            and self.op.actions & {"pressed", "released", "press event", "release event", "holding"}
            and any(
                re.search(rf"\b{re.escape(self.op.key)}\b", part, re.ASCII)
                and re.search(r"无法通过|reports only|cannot tell", part)
                for part in fold(row["snippet"]).split("* ")
            )
        )

    def matches(self, row, owner=None):
        op = self.op
        if self.required and not uiflow_lookup.qualifiers_supported(self.required, row["snippet"]):
            return False
        if self.limitation(row):
            return True
        if self.support(row):
            return True
        if len(op.actions) > 1:
            snippet = row["snippet"]
            # A different key's restrictions or an if-statement mentioning
            # both calls do not explain a difference in meaning.
            keys = re.findall(r"\bbtn\w+\b", snippet.casefold(), re.ASCII)
            if (keys and op.key not in keys) or re.search(
                r"(?m)^(?:if |elif |while |print\()", snippet
            ):
                return False
            words = re.findall(r"\b([a-zA-Z_]\w*)\s*\(", snippet, re.ASCII)
            # A method description sometimes refers to the other operation
            # in its body and names its own operation only in the heading.
            decl = _DECL.match(row["heading"])
            if decl and fold(decl[1]) == op.subject:
                words.append(decl[2])
            return op.actions <= set(words) or op.actions <= {
                _action(op.subject, _words(w)) for w in words
            }
        if op.actions == {"initialize"}:
            return "m5.begin(" in fold(row["heading"] + " " + row["snippet"])
        if op.actions == {"update"}:
            return "m5.update(" in fold(row["snippet"])
        decl = _DECL.match(row["heading"])
        if not decl or fold(decl[1]) != op.subject:
            return False
        if op.literal:
            return decl[2] == op.literal
        return _action(op.subject, _words(decl[2])) in op.actions

    def priority(self, row):
        declaration = row["snippet"].startswith("#")
        chinese = self.pages[row["asset_id"]].get("locale") == "zh_CN"
        preferred = not self.op.literal and self.op.chinese
        return (
            not self.limitation(row),
            declaration != bool(self.op.literal),
            chinese != preferred,
            row["line_start"],
        )


@dataclass(frozen=True)
class _QualifiedMethod(uiflow_methods.MethodFocus):
    required: frozenset

    def matches(self, row, owner=None):
        return super().matches(row, owner) and uiflow_lookup.qualifiers_supported(
            self.required, row["heading"] + " " + row["snippet"]
        )


def _declared_method(db, assets, req, text):
    """Keep explicit qualifiers on the platform, widget and return-type paths."""
    guide = uiflow_methods.bind(db, assets, req)
    # The dedicated TX→RX trigger route already requires a declaration
    # for reception after transmission. Keep any additional timing clause.
    if "after" in req.terms:
        text = re.sub(r"后自动(?=接收|收包)", "后", text)
    required = uiflow_lookup.qualifiers(text)
    if required and guide.pages:
        return _QualifiedMethod(guide.pages, guide.method, guide.rows, frozenset(required))
    return guide


def operation_focus(db, assets, q):
    """Bind explicit actions to published hardware references after authorization."""
    q = unicodedata.normalize("NFKC", q)
    if not all(
        a["collection"] == "uiflow2-docs" or a.get("role") == "license" for a in assets.values()
    ):
        return None
    # An explicitly restricted API collection is already unambiguous. The
    # cross-collection router still requires the UIFlow2 marker in explicit().
    marker = _VERSION.search(q)
    named = marker or (
        not _RELEASE.search(q) and all(a["collection"] == "uiflow2-docs" for a in assets.values())
    )
    text = _VERSION.sub(" ", q)
    if named and (bounds := uiflow_lookup.parameter_bounds(db, assets, text)):
        return bounds
    if named and uiflow_lookup.unsupported_capability(db, assets, text):
        return uiflow_methods.MethodFocus({}, "", {})
    if not marker and not re.search(r"[\u3400-\u9fff]", q) and not (named and uiflow_lookup.intent(q)):
        return None
    op = _operation(text)
    if named and not _CALL.fullmatch(_wrapper(text.strip().rstrip("?。!"))):
        req = uiflow_methods.request(text)
        hardware = (
            op
            and (op.actions or op.literal or op.key)
            and not (
                (req and req.family == "m5ui")
                or (not op.key and (uiflow_lookup.widget(text) or uiflow_lookup.declared_target(text)))
            )
        )
        accessory = uiflow_lookup.component(text) and not (op and op.key)
        if req and (req.conditions or req.family == "advanced" or "after" in req.terms):
            return _declared_method(db, assets, req, text)
        if req and req.family == "system" and req.board and not accessory:
            # An explicit class can own an energy or battery reading. Require
            # the entire name in the matched declaration before taking it
            # in place of a board-specific Power note.
            if (
                req.identity
                and "电量" in text
                and uiflow_lookup.intent(text, scoped=True)
                and (reading := uiflow_lookup.bind(db, assets, text))
                and reading.pages
                and fold(reading.method.rpartition(".")[0]) == req.board
            ):
                return reading
            if "累计" in text:
                return uiflow_methods.MethodFocus({}, "", {})
            return _declared_method(db, assets, req, text)
        # A GPIO qualifier on a method must not erase the operation (or
        # the number). Give the board route only actual board-table questions.
        if (accessory or not hardware) and uiflow_lookup.intent(text, scoped=True):
            board = None if accessory or uiflow_terms.numbered_field(text) else _board_reference(text)
            if not (board and _board_focus(assets, text, board)) and (
                guide := uiflow_lookup.bind(db, assets, text)
            ):
                return guide
        if req and not (hardware and op.subject == "button" and (op.key or op.board)):
            return _declared_method(db, assets, req, text)
    if (_KEY.search(q) or re.search(_TOPICS["button"], fold(q), re.ASCII)) and _RATING.search(fold(q)):
        return OperationFocus({}, Operation("button"), None)
    if not op:
        return None
    pages = {
        sid: a
        for sid, a in assets.items()
        if a["collection"] == "uiflow2-docs"
        and a.get("family") == "hardware"
        and a.get("role") == "api_reference"
        and fold(a.get("subject")) == op.subject
    }
    if not pages and not (op.key or op.board):
        return None
    if (not op.actions and not op.literal) or uiflow_terms.compound_request(text):
        return OperationFocus({}, op, None)
    pages, evidence = _supporting_row(db, pages, op)
    return OperationFocus(pages, op, evidence, frozenset(uiflow_lookup.qualifiers(text)))


def focus(assets, text, required):
    if any(a["collection"] != "uiflow2-docs" for a in assets.values()):
        return None
    board = _board_reference(text)
    return _board_focus(assets, text, board) if board else None
