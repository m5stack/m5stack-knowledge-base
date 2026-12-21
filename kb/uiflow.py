"""Interpret common Chinese UIFlow hardware questions within authorized API pages."""

from __future__ import annotations

import re
from dataclasses import dataclass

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


def focus(assets, text, required):
    """Never convert an explicit peripheral, distinct model or file request to built-in hardware."""
    if not re.search(r"[\u3400-\u9fff]", text) or set(required) - {"i2c"}:
        return None
    if re.search(r"外接|扩展|模块|单元|示例|例程|积木|文件|下载|教程", text):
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
    if not method or any(a["collection"] != "uiflow2-docs" for a in assets.values()):
        return None
    pages = {
        sid: a
        for sid, a in assets.items()
        if a.get("family") == "hardware"
        and a.get("role") == "api_reference"
        and fold(a.get("subject")) == subject
    }
    return Focus(pages, method) if pages else None
