"""Offer exact declaration citations when a multi-part question went unanswered."""

import re
import unicodedata

from . import knowledge, uiflow

# Only built-in namespaces. An external unit, similarly named class, or a
# board-specific example cannot establish the behavior of the built-in API.
_TOPICS = {
    "speaker": "hardware/speaker",
    "mic": "hardware/mic",
    "imu": "hardware/imu",
    "power": "system/power",
    "display": "hardware/display",
    "rtc": "hardware/rtc",
    "touch": "hardware/touch",
    "lcd": "hardware/display",
    "time": "system/time",
    "ntptime": "system/ntptime",
    "player": "system/audio.player",
    "recorder": "system/audio.recorder",
    "rgb": "hardware/rgb",
}
_REFERENCES = {
    "hardware.sdcard": ("hardware/sdcard", "hardware.SDCard configures"),
    "hardware.rtc": ("hardware/rtc", "hardware.RTC class"),
    "hardware.ir": ("hardware/ir", "class IR("),
    "hardware.rgb": ("hardware/rgb", "class RGB("),
    "audio.player": ("system/audio.player", "class audio.Player("),
    "audio.recorder": ("system/audio.recorder", "class audio.Recorder("),
    "network.sta_if": ("system/wlan.sta", "network.STA_IF (station"),
    "network.ap_if": ("system/wlan.ap", "network.AP_IF (access"),
    "m5.lcd.fonts": ("hardware/display", "available through M5.Lcd.FONTS"),
    "m5.display.fonts": ("hardware/display", "available through M5.Lcd.FONTS"),
    "boot_option": ("get-started/startup", "default UiFlow2 boot.py reads boot_option"),
}
_REFERENCE = re.compile(
    r"(?<![\w./])(" + "|".join(map(re.escape, _REFERENCES)) + r")(?!\w)",
    re.ASCII | re.IGNORECASE,
)
_STARTUP = re.compile(
    r"开机|上电|重启|启动|起動|再起動|\b(?:boots?|startup|auto[ -]?run|reboot|launcher|auto[ -]?start|power[ -]?on)\b",
    re.ASCII | re.IGNORECASE,
)
_CALL = re.compile(
    r"(?<![\w./])(?:M5\.)?(" + "|".join(_TOPICS) + r")\.([a-z_]\w*)(?![\w.]|/)",
    re.ASCII | re.IGNORECASE,
)
_BLOCK = re.compile(
    r"排除|不要|除了|文件名|下载|教程链接|附件|原理图|数据手册|固件版本|"
    r"\b(?:arduino|esp[-_ ]?idf|uiflow1|except|excluding|without|instead of|"
    r"files?|download|pdf|cpp|schematic|datasheet|https?)\b",
    re.ASCII | re.IGNORECASE,
)


def requested(q):
    text = unicodedata.normalize("NFKC", q)
    if not uiflow.names_v2(text) or _BLOCK.search(text):
        return []
    calls = [(owner.lower(), method.lower()) for owner, method in _CALL.findall(text)]
    calls.extend(("", name.lower()) for name in _REFERENCE.findall(text))
    if _STARTUP.search(text) and re.search(
        r"\b(?:main\.py|boot\.py|app\.run)\b", text, re.ASCII | re.IGNORECASE
    ):
        calls.append(("", "boot_option"))
    return list(dict.fromkeys(calls))[:6]


def _match(row, owner, method):
    if not owner:
        return _REFERENCES[method][1] in row["snippet"]
    head, sep, _ = row["heading"].partition("(")
    if not sep or not row["snippet"].startswith("### " + row["heading"]):
        return False
    # Free functions in these single-namespace pages omit the module prefix.
    if owner in {"time", "ntptime"}:
        return head.lower() == method
    if owner in {"display", "lcd"}:
        return head.lower() in {method, "m5.display." + method}
    symbol = owner + "." + method
    return head.lower() in {symbol, "m5." + symbol}


def leads(idx, assets, calls):
    """A declaration is a lead, never proof of board compatibility or argument values."""
    pages = {
        asset["path"]: asset
        for asset in assets
        if asset["collection"] == "uiflow2-docs" and asset.get("role") in {"api_reference", "tutorial"}
    }
    seen = set()
    for owner, method in calls:
        topic = _TOPICS[owner] if owner else _REFERENCES[method][0]
        path = "static/zh_CN/uiflow2-docs/" + topic + ".md"
        page = pages.get(path)
        if not page:
            continue
        for row in idx.execute(
            "SELECT * FROM chunks WHERE asset_id=? ORDER BY line_start", (page["asset_id"],)
        ):
            if not _match(row, owner, method):
                continue
            if row["id"] in seen:
                break
            seen.add(row["id"])
            item = knowledge._passage(page, row, 1.0, {})
            item.update(review_required=True)
            yield page, item
            break
