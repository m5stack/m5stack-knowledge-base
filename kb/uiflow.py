"""Interpret common Chinese UIFlow hardware questions within authorized API pages."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .originals import BINARY_TYPES, TEXT_TYPES
from .parsers_facts import fold

# These are names from the programming guide, never answers. Use them only
# when a published page identifies the corresponding built-in peripheral.
_TOPICS = {
    "imu": (
        r"\bimu\b|加速度|陀螺仪|磁力计",
        (
            ("初始化|启动|启用", "M5.begin"),
            ("检测|是否可用", "IMU.isEnabled"),
            ("型号|类型", "IMU.getType"),
            ("陀螺仪|角速度", "IMU.getGyro"),
            ("磁力计|磁场", "IMU.getMag"),
            ("加速度", "IMU.getAccel"),
        ),
    ),
    "button": (
        r"\bbutton\b|按钮|按键",
        (
            ("移除回调|取消回调|删除回调", "Button.removeCallback"),
            ("回调", "Button.setCallback"),
            ("双击|连按两次", "Button.wasDoubleClicked"),
            ("单击|点击一次", "Button.wasSingleClicked"),
            ("按住|正在长按", "Button.isHolding"),
            ("长按", "Button.wasHold"),
            ("松开|释放", "Button.wasReleased"),
            ("按下", "Button.isPressed"),
        ),
    ),
    "speaker": (
        r"\bspeaker\b|扬声器|喇叭",
        (("(?:读取|获取|查询).*音量", "Speaker.getVolume"), ("音量", "Speaker.setVolume")),
    ),
    "mic": (r"\bmic\b|麦克风", (("录音|录制", "Mic.record"),)),
    "rtc": (r"\brtc\b|实时时钟", (("时区", "RTC.timezone"), ("时间|日期", "RTC.datetime"))),
    "display": (r"\bdisplay\b|屏幕|显示屏", (("文字|字符串|文本", "M5.Display.drawString"),)),
    "i2c": (r"\bi2c\b", (("扫描|搜索地址", "I2C.scan"),)),
}
_WORDS = set(_TOPICS) | {"acceleration", "accelerometer", "getaccel", "api"}
_VERSION = re.compile(r"(?<![a-z0-9_.])uiflow\s*2(?:\.0)?(?![a-z0-9_.])", re.ASCII | re.IGNORECASE)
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


def explicit(q: str) -> bool:
    """Recognize an explicit UIFlow2 API, board table or operation before tutorial routing.

    This is only an intent signal. Callers must independently restrict the
    caller's collections, filters and visible revisions.
    """
    text = unicodedata.normalize("NFKC", q).strip().rstrip("?。!").strip()
    marker = _VERSION.search(text)
    if not marker:
        return False
    query = (text[: marker.start()] + " " + text[marker.end() :]).strip()
    if call := _CALL.fullmatch(query):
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
    return _operation(query) is not None or _board_reference(query) is not None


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


def declaration(text, required):
    """Retain spelling through polite wrappers, without dropping model constraints."""
    call = _CALL.fullmatch(text)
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


def _operation(text):
    if not re.search(r"[\u3400-\u9fff]", text):
        return None
    if re.search(r"外接|扩展|模块|单元|示例|例程|积木|文件|下载|教程|文档中心|固件|安装|服务", text):
        return None
    if set(re.findall(r"[a-z][\w.]*", text.casefold(), re.ASCII)) - _WORDS:
        return None
    matches = [
        (subject, actions)
        for subject, (pattern, actions) in _TOPICS.items()
        if re.search(pattern, text, re.ASCII | re.IGNORECASE)
    ]
    if len(matches) != 1:
        return None
    subject, actions = matches[0]
    method = next((identifier for cue, identifier in actions if re.search(cue, text)), None)
    return (subject, method) if method else None


def focus(assets, text, required):
    """Never convert an explicit peripheral, distinct model or file request to built-in hardware."""
    target = _operation(text)
    board = None if target else _board_reference(text)
    if not (target or board) or any(a["collection"] != "uiflow2-docs" for a in assets.values()):
        return None
    if not target:
        return _board_focus(assets, text, board)
    if set(required) - {"i2c"}:
        return None
    subject, method = target
    pages = {
        sid: a
        for sid, a in assets.items()
        if a.get("family") == "hardware"
        and a.get("role") == "api_reference"
        and fold(a.get("subject")) == subject
    }
    return Focus(pages, method) if pages else None
