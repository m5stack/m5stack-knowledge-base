"""Deterministic labels and comparison rules. Only cited rows supply values."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from decimal import Decimal

from . import packaging


def fold(s: str | None) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold().strip()


# A bus such as I2S, an ESP32S3 or a component like WPN3012H2R2MT
# contains digits and letters, but none states a running time.
_DURATION = re.compile(
    r"(?<![a-z0-9_.年月])(?!\d{1,2}S\s*(?:锂|电池|航模|LiPo|battery|pack|磷酸))"
    r"(?:\d+(?:\.\d+)?|\.\d+|[一二两三四五六七八九十百千万半]{1,12}|数)\s*"
    r"(?:个?小时|分钟|秒钟?|天|周|个月|日|"
    r"(?:hours?|hrs?|h|minutes?|mins?|seconds?|secs?|s|days?|weeks?|months?)(?![a-z0-9_]))",
    re.IGNORECASE | re.ASCII,
)
_OTHER_INTERVAL = re.compile(
    r"充电|充满|按住|长按|按键|开机时间|启动时间|延时|间隔|超时|"
    r"\b(?:charging|charge time|hold|press|timeout|delay|interval)\b",
    re.IGNORECASE | re.ASCII,
)
_RUNNING = re.compile(
    r"续航|可用|可使用|能用|连续|工作|运行|待机|坚持|维持|撑|"
    r"\b(?:battery life|run ?time|runs?|lasts?|standby|operat(?:e|es|ing))\b",
    re.IGNORECASE | re.ASCII,
)


def has_duration(text, *, field=False):
    """Reject unrelated intervals, including a bare heading with no reading."""
    for clause in re.split(r"[\n。！？；;]|(?<!\d)\. ", text):
        # A minute abbreviated "m" needs an explicit duration field.
        if not _DURATION.search(clause) and not (
            field and re.search(r"(?<![\w.])\d+(?:\.\d+)?\s*m\b", clause, re.ASCII)
        ):
            continue
        if not _OTHER_INTERVAL.search(clause) or _RUNNING.search(clause):
            return True
    return False


# A key is the meaning of a *cell*. A query can request more than one key.
# Compound names before simpler ones. Neither synonyms nor the question can
# populate a missing value.
_LABELS = {
    "gross_weight": r"毛重|(?:含)?包装重量|gross weight|package weight|shipping weight",
    "product_weight": r"产品(?:重量|净重)|单品重量|整机重量|裸机重量|净重|重量|(?:product |net )?weight",
    "package_size": r"包装尺寸|package (?:size|dimensions?)",
    "dimensions": r"产品尺寸|单品尺寸|外形尺寸|整机尺寸|尺寸|(?:product )?(?:size|dimensions?)",
    "runtime": r"续航(?:时间|时长|能力)?|电池续航(?:时间|时长)?|battery life|runtime",
    "battery_capacity": r"(?:内置|可拆卸)?(?:锂)?电池(?:容量(?:大小)?)?|(?:built.in )?battery(?: capacity)?",
    "pmic": r"电源管理(?:芯片|单元|IC)?|PMIC|PMU|power management(?: IC| chip| unit)?",
    "camera": r"(?:内置)?摄像头(?:模组|传感器)?|相机|图像传感器|camera(?: sensor)?|image sensor",
    "microphone": r"(?:数字|模拟|内置|MEMS|PDM)?\s*(?:麦克风|咪头|MIC|microphones?)",
    "audio_codec": r"音频(?:编码芯片|解码芯片|编解码器|芯片)|audio codec",
    "imu": r"(?:[六九69][ -]?(?:轴|axis)\s*)?(?:IMU|姿态传感器|运动传感器|惯性测量单元|陀螺仪)",
    "soc": r"主控(?:制器|芯片|模组)?(?:\s*SoC)?|处理器|SoC|CPU|main (?:controller|processor)(?: SoC)?|processor",
    "mcu": r"MCU|微控制器",
    "flash": r"(?:板载|内置|SPI )?(?:Flash(?:\s*闪存)?|闪存)(?:容量| storage| memory)?",
    "psram": r"PSRAM|伪静态随机存储器",
    "sram": r"SRAM",
    "ram": r"RAM|内存",
    "display": r"(?:[\w .-]*?(?:LCD|OLED|TFT|E-Ink|屏幕|显示屏|display|screen)|显示|屏幕显示)",
    "wifi": r"wi[ -]?fi(?: \d)?|无线网络|无线通信|WLAN",
    "bluetooth": r"蓝牙|bluetooth|BLE",
    "keyboard": r"键盘|keyboard",
    "key_count": r"键位数量|按键数量|键数|key count|number of keys",
    "buttons": r"按键|buttons?",
    "speaker": r"扬声器|喇叭|speaker",
    "rtc": r"RTC|实时时钟",
    "magnetometer": r"(?:三轴)?磁力计|磁罗盘|magnetometer",
    "sensitivity": r"灵敏度|sensitivity",
    "voltage": r"输入电压|input voltage",
    "temperature": r"工作温度(?:范围)?|operating temperature(?: range)?",
    "current": r"工作电流|operating current",
    "standby_current": r"待机(?:工作)?电流|(?:standby|idle) current",
}
LABELS = {key: re.compile(rule, re.IGNORECASE) for key, rule in _LABELS.items()}
_QUESTIONS = {
    **packaging.CUES,
    "runtime": r"续航|(?:用|顶|撑|坚持|工作|运行|待机)(?:多久|多长时间|(?:多少|几)个?小时|(?:多少|几)分钟)|使用时长|battery life|run ?time|how long.*(?:battery|charge)",
    "battery_capacity": r"电池(?:容量|多大|有多大)?|多少毫安时|battery(?: capacity)?",
    "pmic": r"电源管理|管供电|负责供电|供电管理|电源芯片|\bpmic\b|\bpmu\b|power management",
    "camera": r"摄像头|相机|拍照|图像传感器|camera|image sensor",
    "microphone": r"麦克风|咪头|话筒|麦克|\bmic\b|microphones?",
    "audio_codec": _LABELS["audio_codec"],
    "imu": r"imu\b|姿态传感器|运动传感器|惯性测量单元|陀螺仪",
    "soc": r"主控|处理器|(?<![a-z])soc\b|processor|main controller",
    "cpu": r"\bcpu\b",
    "mcu": r"(?<![a-z])mcu\b|微控制器",
    "flash": r"闪存|flash",
    "psram": r"psram",
    "sram": r"(?<![a-z])sram",
    "ram": r"(?<![a-z])ram\b|内存",
    "display": r"显示屏|屏幕|显示器|显示尺寸|几寸屏|多大屏|lcd|oled|display|screen",
    "wifi": r"wi[ -]?fi|无线(?:连接|网络|通信|通讯)|wlan",
    "bluetooth": r"蓝牙|bluetooth|(?<![a-z])ble\b|无线连接",
    "keyboard": r"键盘|keyboard",
    "key_count": r"键位数量|按键数量|键数|(?:多少|几)个?(?:按键|键位|键)|how many keys|number of keys",
    "speaker": r"扬声器|喇叭|speaker",
    "rtc": r"(?<![a-z])rtc\b|实时时钟",
    "magnetometer": r"磁力计|磁罗盘|magnetometer",
    "sensitivity": r"灵敏度|sensitivity",
    "voltage": r"输入电压|input voltage",
    "temperature": r"工作温度|operating temperature",
    "current": r"工作(?:时|中)?(?:吃|用|需要|消耗)?(?:多少|多大)?电流|operating current|(?:^\s*的?|[、，,和及与])\s*电流",
    "standby_current": r"待机(?:时|工作)?(?:吃|用|需要|消耗)?(?:多少|多大)?电流|(?:standby|idle) current",
}
QUESTIONS = {key: re.compile(rule, re.IGNORECASE | re.ASCII) for key, rule in _QUESTIONS.items()}

# 仅用于识别问句中字段的边界，不改变原表的字段含义或数值约束。
FIELD_MODIFIER = re.compile(
    r"(?:(?:实际|实测|额定|标称|典型|最[大小]|可用|有效|内置|外置|板载|总计?|各自|分别)的?"
    r"|(?:actual|exact|precise|respective|rated|nominal|typical|minimum|maximum|total|"
    r"measured|listed|specified|published|stated|documented|official|physical|overall|standard|approximate|"
    r"internal|external|embedded|integrated|on-?board|built-in|usable|available|installed)\b)\s*",
    re.ASCII,
)


def key_for(label: str) -> str:
    label = fold(label)
    for key, regex in LABELS.items():
        if regex.fullmatch(label):
            return key
    return label


def field_key(stored_key: str, attribute: str) -> str:
    """Distinguish processor cores from a chip in existing local-6 indexes."""
    if stored_key == "soc" and fold(attribute) == "cpu":
        return "cpu"
    return stored_key


def requested_keys(q: str, attribute: str) -> list[str]:
    if attribute:
        return [field_key(key_for(attribute), attribute)]
    keys = packaging.requested(fold(q))
    if packaging.assembly(q):
        if "product_weight" not in keys and not packaging.paired_parts(q):
            keys.append("product_weight")
        q = packaging.without_parts(q)
    keys.extend(k for k, rx in QUESTIONS.items() if k not in packaging.CUES and rx.search(q))
    for specific, generic in [
        ("runtime", "battery_capacity"),
        ("key_count", "keyboard"),
        ("standby_current", "current"),
        ("sensitivity", "microphone"),
        ("psram", "ram"),
        ("sram", "ram"),
    ]:
        if specific not in keys or generic not in keys:
            continue
        # Suppress a generic word only when it describes the more specific
        # request. "电池能用多久" asks for runtime alone, whereas "电池容量和续航"
        # explicitly asks for two independently supported values.
        parts = re.split(r"[、，,；;和及与&/]|(?a:\band\b)", q, flags=re.IGNORECASE)
        if not any(QUESTIONS[generic].search(p) and not QUESTIONS[specific].search(p) for p in parts):
            keys.remove(generic)
    if "microphone" in keys and re.search(
        r"(?:几|多少)[个颗路]|多少\s*(?:只|枚)?\s*(?:麦克风|咪头|话筒)|数量|how many|number of",
        q,
        re.IGNORECASE,
    ):
        keys[keys.index("microphone")] = "microphone_count"
    return keys


# A component identifier or a decimal can end in digits immediately
# before a component name. Those digits are not a quantity.
_COUNT_START = r"(?<![a-z0-9_./+-])"
_MIC_COUNT = re.compile(
    rf"(双|单|{_COUNT_START}(?:[一二三四五六七八九\d]+(?:\s*[个颗路])?|dual|single|two|\d+\s*[x×]?))"
    r"[\s-]*(?:模拟|数字|MEMS|PDM|I2S)?\s*(?:麦克风|microphones?|MIC\b)",
    re.IGNORECASE,
)
_KEY_COUNT = re.compile(_COUNT_START + r"\d+\s*(?:个?键(?:位|键盘)?|[- ]?keys?\b)", re.IGNORECASE)
_BUTTON_COUNT = re.compile(_COUNT_START + r"\d+\s*个?(?:按键|buttons?\b)", re.IGNORECASE)
_MODEL = re.compile(
    r"(?<![a-z0-9])(?=[a-z0-9-]*\d)[a-z]{1,12}[\w.-]*\d[\w.-]*", re.IGNORECASE | re.ASCII
)
_MEASUREMENT = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(kg|mg|g|mAh|Ah|MB|KB|GB|mV|V|mA|A|h|小时|分钟)")


def _identity(item: dict):
    """Only normalize equivalent units or explicitly comparable device models."""
    value = item["value"]
    key = item["key"]
    match = _MEASUREMENT.fullmatch(value)
    if item["unit"] and not match and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
        match = _MEASUREMENT.fullmatch(value + item["unit"])
    if match:
        factor, unit = {
            "kg": (1000, "g"),
            "mg": (Decimal("0.001"), "g"),
            "Ah": (1000, "mAh"),
            "V": (1000, "mV"),
            "A": (1000, "mA"),
            "h": (60, "分钟"),
            "小时": (60, "分钟"),
        }.get(match[2], (1, match[2]))
        return Decimal(match[1]) * factor, unit
    if key in {"soc", "cpu", "mcu", "imu", "camera", "pmic", "microphone", "rtc", "magnetometer"}:
        model = _MODEL.search(value.split("@")[0]) or _MODEL.search(value)
        return fold(model[0]) if model else None
    if key == "microphone_count":
        if item.get("_ask_condition") == "count":
            return None
        count = _MIC_COUNT.search(item.get("matched_condition") or value)
        if count:
            return {"双": "2", "单": "1", "dual": "2", "single": "1", "two": "2"}.get(
                fold(count[1]), fold(count[1]).strip("颗个路 x×")
            )
    # Free-form descriptions, tests and multilingual prose are not directly comparable.
    return None


def _cell_signature(item):
    # Only coalesce a repeated comparison on the same original. Other
    # sources, other conditions and different literal values remain visible.
    return (
        item["citation"]["asset_id"],
        item["product"],
        item["key"],
        item.get("matched_key"),
        item["condition"],
        item["unit"],
        item["value"],
    )


def choose_facts(
    items: list[dict], keys: list[str], q: str, *, assembly=None
) -> tuple[list[dict], bool]:
    """Keep competing sources. A comparison table cannot overwrite a product spec."""
    candidates = []
    for item in items:
        stored = field_key(item["key"], item["attribute"])
        if stored != item["key"]:
            item = {**item, "key": stored}
        key = item.get("matched_key", item["key"])
        if assembly and (key == "product_weight" or key not in keys):
            if not packaging.mass_row(item, assembly):
                continue
            key = "product_weight"
        value = item["value"]
        # The raw-label fallback can find 重量 inside an accessory question.
        # Do not let it bypass the subject selected above.
        if q and not keys and key in packaging.CUES:
            continue
        if item["origin"] == "comparison" and value in {"✅", "❌", "✓", "✗"} and keys:
            continue
        if (
            key in {"microphone", "audio_codec"}
            and "microphone_count" in keys
            and _MIC_COUNT.search(value)
        ):
            item["key"] = key = "microphone_count"
        if key in {"keyboard", "buttons"} and "key_count" in keys:
            # A pin number, or a reset button beside a keyboard, is not
            # evidence of the number of keys on the keyboard itself.
            buttons = key == "keyboard" or ("键盘" not in q and "keyboard" not in fold(q))
            if _KEY_COUNT.search(value) or (buttons and _BUTTON_COUNT.search(value)):
                key = "key_count"
        if (
            key == "current"
            and "standby_current" in keys
            and re.search(r"待机|\b(?:standby|idle)\b", item["condition"] or "", re.IGNORECASE)
        ):
            key = "standby_current"
        if keys and key not in keys and not (key == "mcu" and "soc" in keys):
            continue
        if (
            key == "microphone"
            and re.search("型号|料号|model", q, re.IGNORECASE)
            and not _MODEL.search(value)
        ):
            continue
        if (
            key == "display"
            and re.search("分辨率|resolution", q, re.IGNORECASE)
            and not re.search(r"\d\s*[×xX*]\s*\d", value)
        ):
            continue
        if key == "runtime" and not has_duration(value + (item["unit"] or ""), field=True):
            continue
        # A frequency band alone cannot establish a requested protocol generation.
        if (
            key == "wifi"
            and (gen := re.search(r"wi[- ]?fi\s*(\d+[a-z]?)", q, re.IGNORECASE))
            and not re.search(
                r"wi[- ]?fi\s*" + re.escape(gen[1]) + r"(?![a-z0-9])", value, re.IGNORECASE
            )
        ):
            continue
        if key != item["key"]:
            item["matched_key"] = key
        elif key == "mcu" and "soc" in keys and "mcu" not in keys:
            item["matched_key"] = "soc"
        candidates.append(item)
    if "soc" in keys and "mcu" not in keys:
        # A separate MCU on a board with a declared main SoC is not its main controller.
        has_soc = {x["citation"]["asset_id"] for x in candidates if x["key"] == "soc"}
        candidates = [
            x for x in candidates if x["key"] != "mcu" or x["citation"]["asset_id"] not in has_soc
        ]
    if any(x["origin"] == "comparison" for x in candidates):
        primary = {_cell_signature(x) for x in candidates if x["origin"] == "spec"}
        candidates = [
            x for x in candidates if x["origin"] != "comparison" or _cell_signature(x) not in primary
        ]
    groups = defaultdict(set)
    conflicts = set()
    for x in candidates:
        if not x["product"]:
            continue
        identity = _identity(x)
        if identity is not None:
            group = (
                fold(x["product"]),
                x["hardware_version"],
                x["version"],
                x["key"],
                fold(x["condition"]),
            )
            groups[group].add(identity)
            if len(groups[group]) > 1:
                conflicts.add(group)
    return candidates, bool(conflicts)
