"""Local technical terminology and in-row conditions for scoped product questions.

Rules describe properties, never products or values. The query can narrow
which cell or operating point is relevant, but cannot create evidence.
"""

from __future__ import annotations

import re
from decimal import Decimal

from .parsers_facts import fold

FLAGS = re.IGNORECASE | re.ASCII

# Short labels on product sheets often mean more than their literal wording.
# Each cue must be substantiated by the corresponding type of original cell.
_TERMS = {
    "measurement_period": (
        r"测量周期|采样间隔|间隔多久.{0,6}(?:量|测)|(?:多少|几)(?:毫)?秒.{0,3}(?:采|量|测|读).{0,2}(?:回|次)",
        r"(?:测量|测距|检测|采集|采样|刷新)(?:周期|间隔)|measurement (?:period|interval)",
    ),
    "sampling_rate": (
        r"采样(?:速率|频率)|(?:每秒|一秒).{0,10}(?:采|测|读).{0,5}(?:几次|多少次)|sampling rate",
        r"(?:最大|最高)?(?:采样|采集)(?:速率|频率|率)|(?:maximum )?sampling (?:rate|frequency)",
    ),
    "supply": (
        r"(?:电源|供电).{0,18}(?:几伏|多少伏).{0,10}(?:几安|多少安)|(?:几伏|多少伏)[、，, ]*(?:几安|多少安)",
        r"(?:输入|工作)?电源(?:输入|要求)?|供电(?:要求)?|power supply",
    ),
    "dc_input": (
        r"(?:直流|(?<![a-z])DC)\s*(?:输入|供电|电源).{0,15}(?:电压|多少伏|几伏|范围)",
        r"(?:DC|直流)\s*(?:输入|供电|电源)电压(?:范围)?|DC input voltage",
    ),
    "light_range": (
        r"照度.{0,6}(?:量程|范围|上限|下限)|(?:勒克斯|lux).{0,9}(?:范围|上限|最[高低])|(?:多少|几)(?:勒克斯|lux)",
        r"(?:光照强度|照度|光照)(?:检测|测量)?(?:范围|量程)",
    ),
    "target_temperature": (
        r"被测(?:物|量|目标).{0,6}温度|测(?:量)?.{0,6}多冷.{0,6}多热|测温范围|目标温度",
        r"(?:被测(?:量)?(?:物体|对象|物)?|测量对象|目标)温度(?:范围)?|测温范围|object temperature(?: range)?",
    ),
    "sensor_temperature": (
        r"(?:探头|传感器).{0,12}(?:工作|环境|待在|承受).{0,8}温度",
        r"(?:传感器|探头)(?:自身)?工作温度(?:范围)?|sensor operating temperature",
    ),
    "snr": (
        r"信噪比|(?:信号|声音).{0,9}(?:底噪|噪声).{0,9}(?:分贝|dB)|\bSNR\b|signal.to.noise",
        r"(?:数字|模拟|麦克风|音频|MIC\s*)?信噪比|(?:microphone )?(?:SNR|signal.to.noise ratio)",
    ),
    "gain": (
        r"(?:可编程|信号|放大)增益|(?:信号|读数).{0,5}放大.{0,12}(?:倍|档)|增益.{0,8}(?:倍|档|选择|设置)",
        r"(?:可编程|模拟|数字)?增益(?:倍率|设置)?|(?:programmable )?gain",
    ),
    "brightness_steps": (
        r"(?:明暗|亮度|彩灯|灰度|调亮|调暗).{0,18}(?:几级|多少级|几档|多少档|级数)|灰度调节",
        r"(?:LED\s*)?(?:灯珠)?(?:灰度|亮度)(?:调节|等级|级数|级别)?",
    ),
    "load_point": (
        r"(?:负载|载重|带动|带着|\d+\s*(?:千克|克|kg|g)).{0,38}(?:转速|每分钟.{0,6}转|rpm|电机电流|多少毫安)|(?:负载|空载)(?:特性|转速|电流)",
        r"(?:电机|额定)?负载(?:测试|特性|参数)?|load(?: characteristics)?",
    ),
    "headset_standard": (
        r"(?:(?:耳机|耳麦).{0,12}(?:美标|国标|标准|线序))|(?:CTIA|OMTP).{0,8}(?:耳机|耳麦)",
        r"(?:耳机|耳麦)(?:接口)?(?:标准|线序)(?:切换)?",
    ),
    "bus_address": (
        r"(?:i2c|iic|总线).{0,18}(?:地址|十六进制|从机号)|(?:地址|十六进制).{0,12}(?:i2c|iic)",
        r"(?:通信|通讯)(?:接口|方式|协议)|(?:I2C|IIC)(?:\s*通信)?\s*(?:从机)?地址|I2C address",
    ),
    "axis_output": (
        r"(?:左右.{0,5}前后|前后.{0,5}左右|[xy]\s*轴|摇杆).{0,15}(?:读|数值|输出|范围|量程)",
        r"[xX]\s*[、,/和]\s*[yY]\s*轴(?:偏移)?(?:输出值|输出范围|读数)|摇杆(?:偏移|输出)(?:范围|值)",
    ),
    "push_output": (
        r"(?:向下按|往下按|按下|z\s*轴).{0,8}(?:读|输出|数值|返回)",
        r"(?:z\s*轴|摇杆|中间)?按键(?:输出|返回|读数)(?:值)?",
    ),
    "stick_angle": (
        r"(?:摇杆|操纵杆|手柄).{0,25}(?:推偏|偏转|角度|几度|多少度)",
        r"(?:操纵杆|摇杆)(?:各方向)?(?:最大|偏转)?角度",
    ),
    "gas_accuracy": (
        r"(?:二氧化碳|co2|ppm).{0,20}(?:误差|偏差|精度)|(?:误差|偏差|精度).{0,15}(?:ppm|co2|二氧化碳)",
        r"(?:CO2|二氧化碳)\s*(?:采样|测量|检测)?(?:精度|误差|准确度)",
    ),
    "measurement_current": (
        r"电流.{0,15}(?:能测|最多.{0,6}安|量程|检测范围)|(?:能测|测到|测量范围).{0,8}(?:安|电流)|测(?:量)?几安",
        r"电流(?:测量|检测|采集)?(?:范围|量程)|可测电流范围|current measurement range",
    ),
    "battery_energy": (
        r"瓦时|瓦特小时|(?<![a-z])m?Wh(?![a-z])",
        r"(?:电池|电芯)(?:能量|容量|电量)|battery energy",
    ),
}
TERMS = {k: (re.compile(a, FLAGS), re.compile(b, FLAGS)) for k, (a, b) in _TERMS.items()}


def properties(q, keys):
    """Add specific technical requests and remove words merely qualifying them."""
    text = fold(q)
    if re.search(r"长\s*[、，,和x× ]*\s*宽\s*[、，,和x× ]*\s*高", text):
        keys.append("package_size" if "包装" in text else "dimensions")
    if re.search(r"(?:待机|standby).{0,16}(?:毫安(?!时)|微安|ma\b|ua\b)", text, FLAGS):
        keys.append("standby_current")
    if re.search(r"(?:能用|可以用|能撑|连续工作|能坚持).{0,3}(?:几天|多少天|几日|几个月)", text):
        keys.append("runtime")
    for code, (cue, _) in TERMS.items():
        if cue.search(text):
            keys.append(code)
    supersedes = {
        "snr": {"microphone", "microphone_count"},
        "sensor_temperature": {"temperature"},
        "supply": {"voltage", "current"},
        "dc_input": {"voltage"},
        "load_point": {"current", "product_weight"},
        "measurement_current": {"current"},
        "battery_energy": {"battery_capacity"},
    }
    remove = set()
    for code in keys:
        remove.update(supersedes.get(code, ()))
    if "runtime" in keys and not re.search(r"电池容量|毫安时|battery capacity", text):
        remove.add("battery_capacity")
    if "runtime" in keys and photo_task(text):
        remove.update({"camera", "wifi"})
    if tare(text):
        remove.update({"product_weight", "gross_weight"})
    if "snr" in keys and re.search(r"(?:几|多少)[个颗只路]|数量|how many", text):
        remove.discard("microphone_count")
    return [k for k in dict.fromkeys(keys) if k not in remove]


def label_key(item, keys):
    """Return a canonical request key while retaining the raw label and value."""
    label = fold(item["attribute"])
    for key in keys:
        if key not in TERMS or not TERMS[key][1].fullmatch(label):
            continue
        if key == "bus_address":
            if not re.search(r"\bi(?:2|i)c\b", label + " " + fold(item["value"]), FLAGS):
                continue
            if not re.search(r"\b0x[a-f0-9]{1,4}\b", item["value"], FLAGS):
                continue
        if key == "supply" and not (
            _CURRENT.search(item["value"]) and re.search(r"\d\s*[mμ]?V\b", item["value"], FLAGS)
        ):
            continue
        if key == "battery_energy" and not re.search(
            r"\d\s*m?Wh\b", item["value"] + " " + (item["unit"] or ""), FLAGS
        ):
            continue
        return key
    return None


def tare(text):
    return re.search(
        r"去皮|清零|(?:盒子|容器|盘子|袋子|包装|重量).{0,6}(?:扣掉|扣除)|(?:扣掉|扣除).{0,10}(?:重量|皮重)",
        text,
    ) and not re.search(r"净重|机身|产品重量|自重", text)


def hints(text):
    """Expand terminology only for passage recall, never for asset selection."""
    extra = []
    if tare(text):
        # A tare operation is unrelated to the device's own weight.
        text = re.sub("包装重量|重量|皮重|多重|按键|按钮", " ", text)
        extra.append("去皮 清零")
    for cue, synonyms in (
        (r"可调电阻|电位器", "电位器 阻值"),
        (r"慢半拍|响应慢|响应时间|滞后|延时|延迟", "响应 延迟"),
        (r"输入.{0,5}(?:断|开路)", "开路 接收器"),
    ):
        if re.search(cue, text):
            extra.append(synonyms)
    return " ".join([text, *extra])


# Only ratings at a terminal model boundary form a family. Do not interpret
# arbitrary prefixes, unrelated board names or unknown hardware revisions.
_RATING = re.compile(r"(.+?[a-z0-9])-\d+(?:\.\d+)?(?:A|mA|V|W|kg|mm|MHz)", FLAGS)


def rated_family(catalog, q, *, selected=False):
    if not re.search(r"[a-z]", q, FLAGS):
        return [], q
    groups = {}
    normalized = fold(q)
    for asset in catalog:
        name = asset.get("product")
        if name and (m := _RATING.fullmatch(name)) and fold(m[1]) in normalized:
            groups.setdefault(m[1], set()).add(name)
    for prefix, options in sorted(groups.items(), key=lambda pair: -len(pair[0])):
        expr = r"(?<![a-z0-9_.+/-])" + re.escape(prefix) + r"(?![a-z0-9_.+/-])"
        if (len(options) > 1 or selected) and re.search(expr, q, FLAGS):
            return sorted(options, key=fold), re.sub(expr, " ", q, flags=FLAGS)
    return [], q


_NUMBER = r"(?<![0-9a-z.+-])([+-]?\d+(?:\.\d+)?)"
_POINT = re.compile(_NUMBER + r"\s*(千克|公斤|克|毫伏|伏特?|kg|g|mV|V)(?![a-z0-9])", FLAGS)
_PORT = re.compile(r"(?<![a-z0-9])(?:Grove|RS[- ]?485|CAN|USB(?:-C)?|PoE)(?![a-z0-9])", FLAGS)
_CURRENT = re.compile(r"\d\s*(?:mA|μA|µA|A)(?![a-z])", FLAGS)


def points(text):
    result = set()
    text = re.sub(r"\bDC(?=[+-]?\d)", " ", fold(text).replace("−", "-"), flags=FLAGS)
    for number, unit in _POINT.findall(text):
        unit = fold(unit)
        if unit in {"千克", "公斤", "kg", "克", "g"}:
            result.add(("mass", Decimal(number) * (1000 if unit in {"千克", "公斤", "kg"} else 1)))
        else:
            result.add(("voltage", Decimal(number) * (1 if unit in {"mv", "毫伏"} else 1000)))
    return result


def ports(text):
    return {re.sub(r"[- ]", "", fold(port)) for port in _PORT.findall(text) if port != "can"}


def _segments(value):
    """Separate operating points while preserving in-point 'volts / milliamps'."""
    start = 0
    for separator in re.finditer(r"\s+/\s+|[；;]", value):
        before = value[start : separator.start()]
        if (
            "/" in separator[0]
            and re.search(r"\d\s*m?V$", before, FLAGS)
            and re.match(r"\d+(?:\.\d+)?\s*(?:mA|μA|µA|A)\b", value[separator.end() :], FLAGS)
        ):
            continue
        yield before
        start = separator.end()
    yield value[start:]


def conditioned(row, q):
    """Choose a single, intact operating point. Never join two lines to meet a condition."""
    requested = points(q)
    port = ports(q)
    segments = list(_segments(row["value"]))
    if (
        len(segments) > 1
        and sum(bool(_CURRENT.search(s) or re.search("rpm|转速", s, FLAGS)) for s in segments) < 2
    ):
        # A slash may separate voltage and current, not two operating points.
        segments = [row["value"]]
    context = row.get("condition") or ""
    eligible = []
    for part in segments:
        text = part + " " + context
        if not requested.issubset(points(text)) or not port.issubset(ports(text)):
            continue
        if any(
            term in q and term not in text
            for term in ("空载", "接收", "发送", "发射", "按键模式", "休眠", "关闭模式", "电池供电")
        ):
            continue
        if ("转速" in q or "每分钟" in q or "rpm" in fold(q)) and not re.search(
            r"rpm|转速|转/分", text, FLAGS
        ):
            continue
        if (
            re.search("电流|毫安|微安", q)
            and not _CURRENT.search(text)
            and row.get("unit") not in {"A", "mA", "µA", "μA"}
        ):
            continue
        eligible.append(part.strip())
    if not eligible:
        return False, False
    if len(segments) > 1:
        if len(eligible) == 1:
            row["matched_condition"] = eligible[0]
        else:
            return True, True
    return True, False


def scoped_identifiers(unknown, keys):
    """Only relax a token if the corresponding typed match will require it again."""
    accepted = set()
    if "bus_address" in keys:
        accepted.update(("i2c", "iic"))
    if "gas_accuracy" in keys:
        accepted.add("co2")
    if set(keys).intersection({"load_point", "standby_current", "current"}):
        accepted.update(("rs485", "rs-485", "grove", "usb", "usb-c", "poe", "can"))
    result = []
    for word in unknown:
        if fold(word) in accepted:
            continue
        if "gas_accuracy" in keys and re.fullmatch(r"\d+(?:\.\d+)?ppm", word, FLAGS):
            continue
        if set(keys).intersection({"load_point", "standby_current", "current"}) and re.fullmatch(
            r"dc\d+(?:\.\d+)?m?v", word, FLAGS
        ):
            continue
        result.append(word)
    return result


def photo_task(q):
    return bool(re.search(r"拍照|拍摄|拍.{0,6}(?:张|次)|每.{0,6}一张", q))


_SCHEDULE = re.compile(
    r"每(?:隔)?\s*(半|一|\d+(?:\.\d+)?)?\s*(小时|分钟|秒|天)"
    r"\s*(?:醒来|唤醒)?\s*(?:拍照|拍摄|拍)?\s*(一|\d+)\s*(?:张|次)"
)


def _schedule(text):
    matches = _SCHEDULE.findall(text)
    if len(matches) != 1:
        return None
    interval, unit, count = matches[0]
    return {"": "1", "一": "1", "半": "0.5"}.get(interval, interval), unit, count.replace("一", "1")


def supports_runtime(q, snippet):
    """Support a quoted workload only in a single matching sentence.

    A battery capacity and a separate sentence about radio capabilities
    cannot establish the running time of a periodically uploading camera.
    """
    if not photo_task(q):
        return True
    schedule = _schedule(q)
    if not schedule:
        return False
    for sentence in re.split(r"[。！？；;\n]", snippet):
        if schedule != _schedule(sentence):
            continue
        if not re.search(
            r"(?:续航|持续运行|连续工作|可工作|可用|能用)\s*(?:约)?[一二三四五六七八九十半\d.]+\s*(?:个月|周|天|小时|分钟)",
            sentence,
        ):
            continue
        if not re.search(r"拍照|拍摄|拍.{0,4}张", sentence):
            continue
        if any(
            bool(re.search(marker, q, FLAGS)) != bool(re.search(marker, sentence, FLAGS))
            for marker in (r"上传|发送|传输|联网|无线网|wi-?fi", r"录像|视频", r"补光|闪光灯")
        ):
            continue
        return True
    return False


def covers_concentration(db, row, q):
    text = fold(q).replace("−", "-")
    readings = re.findall(_NUMBER + r"\s*ppm\b", text, FLAGS)
    if re.search(r"\d\s*(?:[,~至–-]|\.\.)\s*\d+\s*ppm", text, FLAGS):
        return False
    if not readings:
        return True
    ranges = db.execute(
        "SELECT attribute,value FROM facts WHERE asset_id=? AND origin='spec'",
        (row["citation"]["asset_id"],),
    )
    for label, value in ranges:
        if re.fullmatch(r"(?:co2|二氧化碳)\s*(?:检测|测量)?(?:量程|范围)", fold(label), FLAGS):
            interval = re.fullmatch(
                r"\s*(\d+(?:\.\d+)?)\s*(?:ppm)?\s*[~～至–-]\s*(\d+(?:\.\d+)?)\s*ppm\s*", value, FLAGS
            )
            if interval:
                low, high = map(Decimal, interval.groups())
                return all(low <= Decimal(n) <= high for n in readings)
    return False
