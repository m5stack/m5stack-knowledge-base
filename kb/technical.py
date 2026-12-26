"""Local technical terminology and in-row conditions for scoped product questions.

Rules describe properties, never products or values. The query can narrow
which cell or operating point is relevant, but cannot create evidence.
"""

from __future__ import annotations

import re
from decimal import Decimal

from .packaging import ACCESSORY, WEIGHING_CAPACITY, weighing
from .parsers_facts import fold

FLAGS = re.IGNORECASE | re.ASCII

# Short labels on product sheets often mean more than their literal wording.
# Each cue must be substantiated by the corresponding type of original cell.
_POWER_LABEL = r"(?:工作|待机|休眠|睡眠|运行)功耗"
_TERMS = {
    "ambient_temperature": (
        r"工作环境温度|环境工作温度|环境温度(?:范围|限制)|ambient (?:operating )?temperature",
        r"(?:工作)?环境(?:工作)?温度(?:范围)?|ambient (?:operating )?temperature",
    ),
    "load_temperature": (
        r"(?:空载|满载|带载|负载).{0,20}(?:工作温度|机身温度|温度)|工作温度.{0,12}(?:空载|满载)",
        r".{0,16}(?:满载|空载|负载|带载).{0,8}温度(?:范围)?",
    ),
    "weighing_resolution": (
        (
            r"(?:称重|称量|重量|质量)(?:的|测量)?(?:分度值|分辨率|分辨力|最小刻度)"
            r"|(?:最小|最少|最低|多小).{0,6}(?:分辨|区分|辨别).{0,14}(?:克|毫克|重量|质量|\bmg\b)"
            r"|\b(?:weighing|weight|mass) (?:resolution|readability)\b"
        ),
        (
            r"(?:称重|称量|质量|重量|最小|实际)?(?:分度值|分辨率|分辨力|最小刻度)"
            r"|(?:(?:weighing|mass|weight) )?(?:resolution|readability)"
        ),
    ),
    "dark_current": (
        r"暗电流|\bdark[ -]current\b",
        r"(?:图像传感器|传感器|光电二极管)?暗电流|(?:(?:image )?sensor )?dark[ -]current",
    ),
    "camera_angle": (
        r"(?:摄像头|相机|图像传感器|\bcamera\b).{0,52}(?:视角|视场角|\bfov\b|field of view)",
        r"(?:摄像头|镜头|相机)?(?:视角|视场角)|(?:camera )?(?:field of view|fov)",
    ),
    "temperature_accuracy": (
        r"(?:测温|温度测量)的?(?:误差|精度|准确度)|\btemperature measurement accuracy\b",
        r"(?:物体|目标)?(?:测温|温度|测量|温度测量)(?:误差|精度|准确度)|temperature (?:measurement )?accuracy",
    ),
    "weighing_capacity": (
        WEIGHING_CAPACITY,
        (
            r"称[重量](?:范围|量程|能力|[上下]限)|最大可?称[重量](?:重量|量程)?|最大可?称重?"
            r"|(?:重量|质量)(?:测量)?(?:量程|范围)|(?:weight|mass) range"
            r"|(?:weight measurement|weighing) (?:capacity|range)"
        ),
    ),
    "payload": (
        (
            r"(?:能夹|夹起|抓取|抓起|举起|提起|吊起|抬起|负重|承重|负载质量|有效载荷).{0,20}(?:多重|重量|多少|几克|几公斤|上限|最大)"
            r"|(?:多重|多少克|几公斤|多大).{0,12}(?:能夹|抓取|负重|承重|载荷)|(?:最大|额定)(?:负重|承重|载荷)"
            r"|(?:最大|额定)?负载(?:重量|能力|多重|多少克)|最大负载(?:$|[?。])"
            r"|\bpayload\b|\b(?:load|weight) capacity\b|\b(?:weight|heavy).{0,32}\b(?:lift|carry|support)\b"
        ),
        r"(?:额定|允许|最大|实际|有效)?(?:承重|负重|负载质量|负载能力|载重|抓取重量|夹持重量|载荷|负载|payload)(?:范围|上限)?",
    ),
    "force": (
        r"(?:拉脱|脱开|拉力|吸力|夹持力|推力|保持力).{0,16}(?:牛顿|多少牛|多大|几牛|多少\s*n\b)|(?:多少|几)牛顿",
        r"(?:额定|最小|最大)?(?:拉脱力|拉力|吸力|夹持力|推力|保持力|脱开力|脱离力)",
    ),
    "peak_duration": (
        (
            r"(?:(?:峰值|过载|瞬时|最大)(?:输出)?(?:功率|电流|电压|负载)"
            r"|(?:\d\s*(?:[mk]?[wav]|毫安|安培?|瓦特?|伏特?)(?:的)?\s*|(?:功率|电流|电压|负载)(?:的)?)"
            r"(?:峰值|过载|瞬时)).{0,42}(?:维持|保持|持续|坚持|时长|(?:几|多少)(?:毫|微)?秒|多长时间|多久)"
        ),
        r"(?:最大|输出)?(?:峰值|过载|瞬时)?(?:输出)?(?:功率|电流|电压|负载)(?:时长|持续时间|保持时间)?",
    ),
    "connector": (
        r"(?:公头|母头|公口|母口|公插|母插|公母)",
        r"(?:通[讯信]|连接)(?:方式|接口|类型)|(?:[a-z0-9-]+\s*)?接口(?:类型|规格|形式)?|连接器(?:类型|规格|型号)?",
    ),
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
    "sensor_gain_steps": (
        r"^(?:请问\s*)?的?\s*传感器的?增益(?:有|支持|可选)?(?:哪几档|多少档|几档|哪些档位)\s*[?。!]*$",
        r"传感器增益(?:倍率|设置)?",
    ),
    "io_expansion_count": (
        r"^(?:请问\s*)?的?\s*(?:能|可以|可)?[拓扩]展\s*(?:几|多少)\s*路\s*i/?o\s*[?。!]*$",
        r"i/?o\s*[拓扩]展(?:数量|路数)",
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
        r"通[信讯](?:接口|方式|协议)|(?:I/?O\s*[拓扩]展芯片\s*)?(?:I2C|IIC)(?:\s*通[信讯])?\s*(?:从机)?地址(?:范围|配置)?|(?:通信|通讯)?地址(?:配置|范围)?|I2C address",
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
    "accessory_size": (
        rf"(?:{ACCESSORY}).{{0,22}}(?:尺寸|大小|多大|直径|宽度|长度|公差)",
        r".{1,18}(?:规格|尺寸|大小|直径|宽度|长度)",
    ),
    "radio_distance": (
        r"通[信讯]距离|传输距离|传[输送]?.{0,5}多远|传输范围",
        r"(?:无线|红外)?(?:稳定|最远|最大|有效)?(?:通[信讯]|传输|收发)(?:有效)?(?:距离|范围)(?:\s*\([^)]{1,64}\))?",
    ),
    "startup_time": (
        r"(?:启动|重捕捉|首次定位).{0,12}(?:时间|时长|多久|几秒|多少秒|多少毫秒)",
        r"(?:(?:GPS|GNSS|北斗)\s*)?(?:首次定位|[冷热温]?启动|定位|捕获|重捕捉)(?:时间|时长)|time to first fix",
    ),
    "operating_power": (_POWER_LABEL, _POWER_LABEL),
    "mode_current": (
        r"(?:显示|亮度|rgb|灯光|关灯|开灯|熄灯|发光|背光|led|数码管).{0,24}(?:电流|多少毫安|多少微安)",
        r"(?:工作|显示|运行)(?:电流|功耗)|current consumption",
    ),
    "sleep_current": (
        r"(?:休眠|睡眠|睡着|深睡).{0,22}(?:电流|多少微安|多少毫安)",
        r"(?:深度)?(?:休眠|睡眠|深睡)(?:模式|状态)?(?:功耗|电流)(?:\s*\([^)]{1,48}\))?|sleep current",
    ),
    "read_current": (
        r"(?:连续|持续|一直)(?:读取|读数|采样|测量).{0,20}(?:电流|多少微安|多少毫安)",
        r"(?:连续|持续)(?:读取|读数|采样|测量)(?:模式)?(?:功耗|电流)",
    ),
    "distance_error": (
        r"(?:测距|距离|[ds]s-twr).{0,16}(?:误差|精度|偏差)",
        r"(?:测距|测量|距离)(?:误差|偏差|精度|准确度)",
    ),
    "accuracy": (
        r"(?<!高)精度|准确度|测量误差",
        r"(?:检测|测量|压力|气压|传感器|定位|温度|湿度|电流|电压)?(?:相对|绝对)?(?:精度|准确度|误差)(?:正负|范围)?",
    ),
    "sensitivity": (
        r"灵敏度|\bsensitivity\b",
        r"(?:(?:GPS|GNSS|LoRa|BLE|FSK|麦克风|红外)\s*)?(?:典型|最小|最大)?(?:接收端?)?灵敏度|sensitivity",
    ),
    "command_count": (
        r"(?:命令词|内置命令|语音命令|词库).{0,20}(?:上限|容量|多少|几条|数量)|(?:多少|几)条.{0,6}命令",
        r"(?:语音|内置|支持)?(?:命令词|指令词|命令|词库)(?:上限|数量|容量|条数)",
    ),
    "output_voltage": (
        r"输出电压|输出.{0,6}(?:几伏|多少伏)|(?:满载|空载).{0,10}电压",
        r"(?:直流|DC\s*)?输出电压(?:范围)?(?:\s*\([^)]*\))?",
    ),
    "bus_type": (
        r"(?:什么|哪种|哪个|哪条|哪个类型的|什么类型的)总线|(?:通信|通讯)总线|总线类型",
        r"通[讯信](?:接口|总线|协议|方式)|总线类型|communication interface",
    ),
    "package_contents": (
        r"(?:[每一]个?[包盒套袋箱]|包装内).{0,15}(?:数量|多少(?!\s*(?:千?克|公斤|k?g\b|毫米|mm\b))|几个|几只|几件)|(?:几个|多少)(?:装|个一包)",
        r"(?:每包|包装|套装|装箱)数量",
    ),
}
TERMS = {k: (re.compile(a, FLAGS), re.compile(b, FLAGS)) for k, (a, b) in _TERMS.items()}
CAPACITY_LABELS = ("电池规格", "电池电量", "电芯容量", "battery specifications")
_PLUG = re.compile(r"\b(?:d[bse][- ]?\d{1,2}|rj[- ]?\d{1,2}|usb[- ]?[abc]|type[- ]?c)\b", FLAGS)
_LEVEL = re.compile(
    r"(?<![a-z0-9_.+-])([+−-]?\d+(?:\.\d+)?)\s*([mk]?[wav]|瓦特?|毫瓦|千瓦|安培?|毫安|伏特?|毫伏)(?![a-z])",
    FLAGS,
)
_MEASURED = {
    "ambient_temperature",
    "load_temperature",
    "weighing_capacity",
    "weighing_resolution",
    "dark_current",
    "camera_angle",
    "temperature_accuracy",
    "payload",
    "force",
    "peak_duration",
    "connector",
}


def has_capacity(item):
    value = item["value"] + " " + (item.get("unit") or "")
    return re.search(r"\d\s*(?:m?A[·⋅ ]?h\b|毫?安时)", value, FLAGS) is not None


_LINK_CONDITIONS = tuple(
    re.compile(pattern, FLAGS)
    for pattern in (
        r"最大|最远|上限",
        r"稳定",
        r"有效",
        r"红外",
        r"室内",
        r"室外",
        r"空旷|开阔",
        r"发射|发送",
        r"接收",
        r"\bAP\b",
        r"\bBLE\b|低功耗蓝牙",
        r"经典蓝牙",
        r"\bP2P\b",
        r"\bFSK\b",
    )
)
_RADIO_SETTING = re.compile(r"(?<![a-z0-9_.])\d+(?:\.\d+)?\s*(?:[kmg]?hz|[kmg]?bps|°)(?![a-z])", FLAGS)


def _distance(row, q):
    """A qualified distance belongs to the stated link, direction and test."""
    conditions = [pattern for pattern in _LINK_CONDITIONS if pattern.search(q)]
    settings = {v.replace(" ", "") for v in _RADIO_SETTING.findall(fold(q))}
    context = row["attribute"] + " " + (row.get("condition") or "")
    parts = re.split(r"[,，;；]|\s+/\s+", row["value"])
    matches = []
    for part in parts:
        evidence = context + " " + part
        # A cell can start with a frequency, so its inferred unit must not
        # turn a printed distance such as "430m" into "430mMHz".
        length = r"\d\s*(?:[cmk]?m(?![a-z])|公里|千米|米)"
        if not re.search(length, part, FLAGS) and not (
            re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", part)
            and re.search(length, part + (row.get("unit") or ""), FLAGS)
        ):
            continue
        if not all(pattern.search(evidence) for pattern in conditions):
            continue
        actual = {v.replace(" ", "") for v in _RADIO_SETTING.findall(fold(evidence))}
        if settings <= actual:
            matches.append(part.strip())
    if len(parts) > 1 and len(matches) == 1 and (conditions or settings):
        row["matched_condition"] = matches[0]
    return bool(matches)


def _address(q, item):
    label = fold(item["attribute"])
    value = fold(item["value"])
    chip = r"i/?o\s*[拓扩]展芯片"
    if bool(re.search(chip, label)) != bool(re.search(chip, fold(q))):
        return False
    if not re.search(r"\bi(?:2|i)c\b", label + " " + value, FLAGS):
        return False
    if "拨码" in q and "拨码" not in label + value:
        return False
    if "默认" in q and "默认" not in label + value:
        return False
    if re.search(r"范围|区间|可调|可设|配置|可选|哪些", q):
        return bool(
            re.search(r"\b0x[a-f0-9]{1,4}\s*[~至–—-]\s*0x[a-f0-9]{1,4}\b", value, FLAGS)
            or len(set(re.findall(r"\b0x[a-f0-9]{1,4}\b", value, FLAGS))) > 1
        )
    return bool(re.search(r"\b0x[a-f0-9]{1,4}\b", value, FLAGS))


def _levels(text):
    units = {
        "瓦": "w",
        "瓦特": "w",
        "千瓦": "kw",
        "毫瓦": "mw",
        "伏": "v",
        "伏特": "v",
        "毫伏": "mv",
        "安": "a",
        "安培": "a",
        "毫安": "ma",
    }
    return {(Decimal(n.replace("−", "-")), units.get(u, u)) for n, u in _LEVEL.findall(fold(text))}


def _measured(key, q, item):
    """Check the unit and the experiment in one row. A related quantity is not a substitute."""
    label = fold(item["attribute"])
    context = label + " " + fold(item.get("condition"))
    value = fold(item["value"])
    row = context + " " + value
    if key == "temperature_accuracy":
        # A generic accuracy label needs a temperature-valued accuracy,
        # not just the ambient temperature in parentheses.
        return bool(re.search(r"\d\s*(?:°\s*[cf]\b|摄氏度)", value.split("(")[0], FLAGS))
    if key == "camera_angle":
        return bool(re.search(r"\d\s*(?:°(?!\s*[cf]\b)|度|degrees?\b)", value, FLAGS))
    if key == "weighing_resolution":
        return bool(re.search(r"\d\s*(?:[mk]?g\b|毫克|千克|公斤|克)(?!\s*[/·])", value, FLAGS))
    if key == "dark_current":
        # The sensor part number and operating current do not measure dark current.
        return bool(
            re.search(
                r"\d\s*(?:[fpnμµum]?a\b|[飞皮纳微毫]?安培?|e[-−⁻]?\s*/\s*(?:pixel/)?s\b)",
                value,
                FLAGS,
            )
        )
    if key in {"ambient_temperature", "load_temperature"}:
        if key == "load_temperature" and any(
            term in q and term not in row for term in ("空载", "满载", "室温")
        ):
            return False
        if (
            key == "ambient_temperature"
            and "范围" in q
            and not re.search(r"\d.{0,6}(?:[~至–—-]|\.\.)\s*[-+−]?\d", value)
        ):
            return False
        return bool(re.search(r"\d\s*°\s*[cf]\b|\d\s*摄氏度", value, FLAGS))
    if key == "connector":
        if not re.search(r"[公母](?:头|口|插|座|端)|\b(?:fe)?male\b", row, FLAGS):
            return False
        return set(_PLUG.findall(fold(q))) <= set(_PLUG.findall(row))
    if key in {"payload", "weighing_capacity"}:
        # A single endpoint cannot establish the opposite bound.
        if key == "weighing_capacity":
            lower = re.search(r"下限|最[小轻少]|\b(?:minimum|lower|lightest)\b", q, FLAGS)
            if (lower and re.search(r"上限|最大", label)) or (not lower and "下限" in label):
                return False
        # A test mass for an RPM measurement or a motor torque is not a payload rating.
        if key == "payload" and not re.search(
            r"承重|负重|载重|载荷|负载能力|抓取重量|夹持重量|负载质量|最大负载|payload", row
        ):
            return False
        return bool(
            re.search(
                r"\d\s*(?:kg\b|g\b|千克|公斤|克)(?!\s*(?:[.·⋅×*/]|c?m\b|力|厘米|米))", value, FLAGS
            )
        )
    if key == "force":
        if any(
            name in q and name not in row
            for name in ("推力", "拉力", "拉脱", "吸力", "夹持力", "保持力")
        ):
            return False
        return bool(re.search(r"\d\s*(?:m?n\b|牛顿?)(?!\s*(?:[.·⋅×*/]|[cm]?m\b|米))", value, FLAGS))
    if key == "peak_duration":
        if any(metric in q and metric not in row for metric in ("电流", "功率", "电压", "负载")):
            return False
        levels = _levels(q)
        positive = []
        parts = list(_segments(item["value"]))
        for segment in parts:
            evidence = context + " " + fold(segment)
            if not levels <= _levels(evidence):
                continue
            if any(term in q and term not in evidence for term in ("峰值", "过载", "瞬时", "最大")):
                continue
            if re.search(r"\d\s*(?:[mμ]?s\b|秒|毫秒|分钟|小时)", segment, FLAGS):
                positive.append(segment.strip())
        if len(positive) == 1 and len(parts) > 1:
            item["matched_condition"] = positive[0]
        elif len(positive) > 1:
            item["_ask_condition"] = True
        return bool(positive)
    return False


CURRENT_STATES = {
    "current": r"(?<!待机)工作(?!温度)|运行|\b(?:working|operating|active)\b",
    "standby_current": r"待机|\b(?:standby|idle)\b",
    "sleep_current": r"休眠|睡眠|深睡|\bsleep\b",
}
_STATE = "(?:" + "|".join(CURRENT_STATES.values()) + ")"
_STATE_SUFFIX = r"(?:\s*(?:模式|状态|mode|state))?(?:时|下|中)?的?"
_CURRENT_NOUN = r"(?:电流(?!传感器|检测器|芯片|模块)|\bcurrents?\b)"
_SHARED_CURRENT = re.compile(
    rf"(?:{_STATE}{_STATE_SUFFIX}(?:\s*{_CURRENT_NOUN})?\s*(?:以及|[、和与及/&，,]|\band\b)\s*){{1,2}}"
    rf"{_STATE}{_STATE_SUFFIX}\s*(?:各自|分别|各)?(?:消耗|需要|用)?(?:多少|多大)?{_CURRENT_NOUN}",
    FLAGS,
)


def paired_currents(text):
    """Only expand states coordinated around an explicit current measurement."""
    if "电流" not in text and "current" not in text.casefold():
        return ()
    if not (group := _SHARED_CURRENT.search(text)):
        return ()
    keys = tuple(k for k, rx in CURRENT_STATES.items() if re.search(rx, group[0], FLAGS))
    return keys if len(keys) > 1 else ()


def properties(q, keys):
    """Add specific technical requests and remove words merely qualifying them."""
    text = fold(q)
    keys = list(keys)
    # An example peripheral attached to a host is not itself a requested part.
    # Require a named connector and an explicit port question after the setup.
    setup = re.search(r"(?:连接|插上|接入|要接|准备接|外接)[^。？!?]{0,48}[，,；;]", text)
    if setup and re.search(
        r"(?:usb(?:[- ]?[abc])?|type[- ]?c|hdmi|ethernet|rj45|网口).{0,14}(?:口|接口|端口)",
        text[setup.end() :],
        FLAGS,
    ):
        for topic, cue in (("keyboard", "键盘"), ("display", "显示器"), ("camera", "摄像头")):
            if topic in keys and cue in setup[0] and cue not in text[setup.end() :]:
                keys.remove(topic)
    if re.search(
        r"(?:带载|装上|换上|装了|带着|挂上|负载|占空比).{0,35}(?:转速|转每分|每分钟多少转|rpm)", text
    ):
        keys.append("load_point")
    if re.search(r"(?:待机|standby).{0,16}(?:毫安(?!时)|微安|ma\b|ua\b)", text, FLAGS):
        keys.append("standby_current")
    if re.search(r"(?:能用|可以用|能撑|连续工作|能坚持).{0,3}(?:几天|多少天|几日|几个月)", text):
        keys.append("runtime")
    for code, (cue, _) in TERMS.items():
        if code == "weighing_capacity":
            if weighing(text):
                keys.append(code)
        elif cue.search(text) and (code != "operating_power" or has_operating_condition(text)):
            keys.append(code)
    # A wiring or coexistence question mentions a property without asking
    # for the product's own numeric value. Retain any separately requested
    # capacity or address. Descriptive retrieval must check the original terms.
    if (
        "bus_address" in keys
        and re.search(r"(?:同一?|相同|相似|一样)地址|地址(?:相同|一样|重复|冲突)", text)
        and not re.search(r"默认地址|地址(?:是|为|有|多少|范围|是多少)|十六进制", text)
    ):
        keys.remove("bus_address")
    if (
        "battery_capacity" in keys
        and re.search(r"充电.{0,12}(?:接口|端口|接头|插口)|(?:接口|端口|接头|插口).{0,12}充电", text)
        and not re.search(r"容量|多少|多大|毫安时|mah|续航|多久", text)
    ):
        keys.remove("battery_capacity")
    # "电池供电" can qualify a reading without asking for battery capacity.
    # Keep a second, independently named battery or capacity question.
    if (
        "battery_capacity" in keys
        and re.search(r"电流|功耗|微安|毫安|\bcurrent\b|power consumption", text, FLAGS)
        and _SUPPLY.search(text)
        and not re.search(
            r"电池|容量|毫安时|\bbattery\b|capacity|\bm?ah\b", _SUPPLY.sub(" ", text), FLAGS
        )
    ):
        keys.remove("battery_capacity")
    supersedes = {
        "payload": {"product_weight", "gross_weight"},
        "force": {"product_weight", "gross_weight"},
        "ambient_temperature": {"temperature"},
        "load_temperature": {"temperature"},
        "peak_duration": {"current", "voltage", "output_voltage", "runtime"},
        "weighing_resolution": {"product_weight", "gross_weight", "resolution"},
        "dark_current": {"camera", "current"},
        "camera_angle": {"camera"},
        "temperature_accuracy": {"accuracy"},
        "connector": {"bus_type"},
        "snr": {"microphone", "microphone_count"},
        "sensor_temperature": {"temperature"},
        "sensor_gain_steps": {"gain"},
        "supply": {"voltage", "current"},
        "dc_input": {"voltage"},
        "load_point": {"current", "product_weight"},
        "measurement_current": {"current"},
        "battery_energy": {"battery_capacity"},
        "distance_error": {"accuracy"},
        "gas_accuracy": {"accuracy"},
        "sleep_current": {"current"},
        "read_current": {"current"},
        "mode_current": {"current"},
    }
    remove = set()
    for code in keys:
        remove.update(supersedes.get(code, ()))
    # A shared noun can name several independent readings. A specific
    # sleep-current cue must not suppress a separately requested active value.
    if states := paired_currents(text):
        keys.extend(states)
        remove.difference_update(states)
    if "runtime" in keys:
        if re.search(r"电池.{0,5}容量|容量.{0,4}电池|毫安时|battery capacity", text):
            keys.append("battery_capacity")
        else:
            remove.add("battery_capacity")
    if "runtime" in keys and photo_task(text):
        remove.update({"camera", "wifi"})
    if tare(text):
        remove.update({"product_weight", "gross_weight"})
    if "snr" in keys and re.search(r"(?:几|多少)[个颗只路]|数量|how many", text):
        remove.discard("microphone_count")
    if "payload" in keys or "weighing_resolution" in keys:
        if re.search("自重|自身|自己|产品重量|整机重量|机身重量|净重|net weight", text):
            remove.discard("product_weight")
        if re.search("毛重|包装重量|gross weight|shipping weight", text):
            remove.discard("gross_weight")
    if "weighing_resolution" in keys and not re.search(
        r"量程|范围|[上下]限|最大|最多|capacity|range", text
    ):
        remove.add("weighing_capacity")
    if "radio_distance" in keys and not re.search(r"wi-?fi|无线网络", text):
        # The word 无线通信 in 无线通信距离 does not require a second
        # specification about the Wi-Fi standard.
        remove.add("wifi")
    return [k for k in dict.fromkeys(keys) if k not in remove]


SPEC_OPTIONS = {"sensor_gain_steps", "io_expansion_count"}


def option_value(key, item):
    """Compare explicit counts and gain options without altering their printed forms."""
    if item["origin"] != "spec" or item["condition"] or item["unit"]:
        return
    value = fold(item["value"])
    if key == "io_expansion_count":
        if count := re.fullmatch(r"([1-9][0-9]{0,3})\s*路?", value):
            return int(count[1])
    elif key == "sensor_gain_steps":
        # A single default multiplier is not a list of available gains.
        levels = set()
        for level in re.split(r"\s*[,、/]\s*", value):
            if not (amount := re.fullmatch(r"(\d+(?:\.\d+)?)\s*[x×倍]", level)):
                return
            levels.add(Decimal(amount[1]))
        if len(levels) > 1 and min(levels) > 0:
            return frozenset(levels)


def label_key(item, keys, q):
    """Return a canonical request key while retaining the raw label and value."""
    label = fold(item["attribute"])
    for key in keys:
        if key not in TERMS or not TERMS[key][1].fullmatch(label):
            continue
        if key in _MEASURED and not _measured(key, q, item):
            continue
        if key in SPEC_OPTIONS and option_value(key, item) is None:
            continue
        if key == "gain":
            selected = re.findall(r"(传感器|模拟|数字)的?增益", q)
            if any(mode not in label for mode in selected):
                continue
        if key == "accuracy":
            # Never replace a scoped relative or absolute metric by another.
            modes = {term for term in ("相对", "绝对") if term in q}
            if (modes and not any(m in label for m in modes)) or ("定位" in q and "定位" not in label):
                continue
            if (
                modes
                and "典型" in q
                and "典型" not in label + item["value"] + (item.get("condition") or "")
            ):
                continue
            quantities = r"压力|气压|温度|湿度|电流|电压"
            if (subject := re.match(quantities, label)) and subject[0] not in q:
                continue
        if key == "accessory_size" and not any(
            subject in label for subject in re.findall(ACCESSORY, q)
        ):
            continue
        if key == "operating_power" and label not in fold(q):
            continue
        if key in {"mode_current", "sleep_current", "read_current"}:
            if not has_current(item):
                continue
            if "实测" in q and "实测" not in item["value"] + (item["condition"] or ""):
                continue
        if key == "bus_type" and not _BUS.search(item["value"]):
            continue
        if key == "startup_time":
            # A device boot time cannot supply a receiver's time to first fix.
            modes = set(re.findall(r"\b(?:gps|gnss)\b|北斗", fold(q), FLAGS))
            if not modes.issubset(re.findall(r"\b(?:gps|gnss)\b|北斗", label, FLAGS)):
                continue
        if key == "distance_error" and not protocol_matches(q, item):
            continue
        if key == "radio_distance" and not _distance(item, q):
            continue
        if key == "bus_address" and not _address(q, item):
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
    # A request for the weight remaining after unpacking is distinct
    # from instructions to tare a container on a scale.
    if re.search(r"扣(?:掉|除)(?:外?包装|纸盒|盒子?)(?:之|以)?后", text) and not re.search(
        r"去皮|清零|称重|按钮|按键", text
    ):
        return False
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


# A terminal rating can form a family. For numbered variants, also require
# an explicit mention that the numeric suffix is incomplete.
_RATING = re.compile(r"(.+?[a-z0-9])-\d+(?:\.\d+)?(?:A|mA|V|W|kg|mm|MHz)", FLAGS)
_NUMBERED = re.compile(r"((?:Unit|Hat|Module|Base|Atom|Stamp) [a-z]{2,})\d{1,4}", FLAGS)
_INCOMPLETE = re.compile(
    r"(?:后面|后缀|尾号|数字|编号).{0,8}(?:看不清|不确定|忘了|不知道|不记得|缺了|磨掉|掉了|缺失)|只(?:记得|看得清)"
)


def incomplete_name(text):
    return bool(
        _INCOMPLETE.search(text)
        and re.search(r"\b(?:Unit|Hat|Module|Base|Atom|Stamp)\s+[a-z]{2,}\b", text, FLAGS)
    )


def rated_family(catalog, q, *, selected=False):
    if not re.search(r"[a-z]", q, FLAGS):
        return [], q
    groups = {}
    normalized = fold(q)
    partial = bool(_INCOMPLETE.search(q))
    for asset in catalog:
        name = asset.get("product")
        if (
            name
            and (m := _RATING.fullmatch(name) or (partial and _NUMBERED.fullmatch(name)))
            and fold(m[1]) in normalized
        ):
            groups.setdefault(m[1], set()).add(name)
    for prefix, options in sorted(groups.items(), key=lambda pair: -len(pair[0])):
        expr = r"(?<![a-z0-9_.+/-])" + re.escape(prefix) + r"(?![a-z0-9_.+/-])"
        if (len(options) > 1 or selected) and re.search(expr, q, FLAGS):
            return sorted(options, key=fold), re.sub(expr, " ", q, flags=FLAGS)
    return [], q


_NUMBER = r"(?<![0-9a-z.+-])([+-]?\d+(?:\.\d+)?)"
_POINT = re.compile(_NUMBER + r"\s*(千克|公斤|克|毫伏|伏特?|kg|g|mV|V)(?![a-z0-9])", FLAGS)
_PORT = re.compile(r"(?<![a-z0-9])(?:Grove|GPIO|RS[- ]?485|CAN|USB(?:-C)?|PoE)(?![a-z0-9])", FLAGS)
_CURRENT_UNITS = {"A", "mA", "µA", "μA", "uA"}
_OTHER_READING = re.compile(r"rpm|转速|\d\s*(?:[mμµu]?W\b|[毫微]?瓦)", FLAGS)
_CURRENT = re.compile(r"\d\s*[mμµu]?A(?![a-z])", FLAGS)
_BUS = re.compile(r"\b(?:RS[- ]?(?:232|485)|CAN|I[2I]C|UART|SPI|I2S|USB|LIN|Modbus)\b", FLAGS)
_INTERFACE = re.compile(r"(?:USB[- ]?[ABC]|Type[- ]?C|PoE|HDMI|RJ45|DP|Ethernet|NFC)", FLAGS)


def has_current(item):
    return bool(_CURRENT.search(item["value"]) or item.get("unit") in _CURRENT_UNITS)


def interface_word(word):
    return _BUS.fullmatch(word) or _INTERFACE.fullmatch(word)


_METHOD = re.compile(r"\b(?:SS|DS)-TWR\b", FLAGS)


def protocol_matches(q, item):
    methods = set(_METHOD.findall(fold(q)))
    if "单边" in q:
        methods.add("ss-twr")
    if "双边" in q:
        methods.add("ds-twr")
    if not methods:
        return True
    parts = list(_segments(item["value"]))
    matched = []
    for method in methods:
        values = [
            part
            for part in parts
            if method in _METHOD.findall(fold(part + " " + (item["condition"] or "")))
            and re.search(r"\d\s*(?:m|cm|mm|米|厘米|毫米|%)(?![a-z])", part, FLAGS)
        ]
        if not values:
            return False
        matched.extend(values)
    if len(parts) > 1 and len(matched) == 1:
        item["matched_condition"] = matched[0].strip()
    return True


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


# A voltage does not identify the power source. A mention of a light or
# loss does not say whether it was enabled or included in the reading.
_EXTERNAL = r"(?:外(?:部|接|置)(?:直流|交流)?(?:电源|供电)|\bexternal (?:power|supply)\b)"
_SUPPLY = re.compile(
    rf"(?P<disconnected>(?:未接|断开|无|不使用|不用|without )\s*{_EXTERNAL})"
    rf"|(?P<external>{_EXTERNAL})"
    r"|(?P<no_battery>(?:不使用|不用|非|不|未使用)电池供电|\bnot battery[- ]powered\b)"
    r"|(?P<battery>电池供电|(?:使用|靠|用)电池(?:时|工作|运行)|\b(?:on battery|battery[- ]powered|powered by (?:the )?battery)\b)",
    FLAGS,
)
_LIGHT = r"(?:灯光|背光|照明|(?:白|彩|指示|rgb\s*|led\s*)?灯|\b(?:rgb|leds?|lights?|backlight)\b)"
_LIGHTING = re.compile(
    rf"(?P<off>(?:关闭|关掉|熄灭|禁用|[未不](?:开启|打开|开)|关|熄|switch off|turn off)\s*{_LIGHT}"
    rf"|{_LIGHT}\s*(?:关闭|关掉|熄灭|全灭|不亮|未开启|off|disabled))"
    rf"|(?P<on>全亮|(?:打开|开启|点亮|开|启用|switch on|turn on)\s*{_LIGHT}"
    rf"|{_LIGHT}\s*(?:开启|打开|点亮|on|enabled))",
    FLAGS,
)
_LOSS = re.compile(
    r"(?:(?P<excluded>不(?:包括|包含|含|计入|计|算)|扣除|扣掉|去除|除去|排除|忽略|\b(?:without|excluding|minus)\b)"
    r"|(?P<included>包括|包含|含|计入|算上|\b(?:with|including)\b))"
    r"[^,，;；。|/()]{0,18}(?:损耗|\bloss(?:es)?\b)",
    FLAGS,
)
_OPERATING = (_SUPPLY, _LIGHTING, _LOSS)


def has_operating_condition(query: str) -> bool:
    """Single-valued current fields also need explicit operating qualifiers."""
    return any(pattern.search(query) for pattern in _OPERATING)


def operating_matches(query: str, evidence: str) -> bool:
    """Require each stated condition in the same observation, with its polarity."""
    for pattern in _OPERATING:
        requested = {m.lastgroup for m in pattern.finditer(query)}
        if requested and requested != {m.lastgroup for m in pattern.finditer(evidence)}:
            return False
    return True


def _segments(value):
    """Separate operating points while preserving in-point 'volts / milliamps'."""
    start = 0
    for separator in re.finditer(r"\s+/\s+|[；;]", value):
        before = value[start : separator.start()]
        if (
            "/" in separator[0]
            and re.search(r"\d\s*m?V$", before, FLAGS)
            and re.match(r"\d+(?:\.\d+)?\s*[mμµu]?A\b", value[separator.end() :], FLAGS)
        ):
            continue
        yield before
        start = separator.end()
    yield value[start:]


def _percentages(text):
    values = {Decimal(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*%", text)}
    for word in re.findall(r"([一二三四五六七八九十])成", text):
        values.add(Decimal("零一二三四五六七八九十".index(word) * 10))
    return values


_SENSITIVITY_MODE = re.compile(
    r"(?<![a-z0-9])(?:gps|gnss|lora|ble|fsk)(?![a-z0-9])|麦克风|红外|接收|"
    r"高(?:速率|速)模式|低(?:速率|速)模式|最小|最大|典型",
    FLAGS,
)


_SIGNAL_STATE = re.compile(r"[冷热温]启动|跟踪|重?捕捉")


def _sensitivity(row, q):
    """A signal and its operating point must occur in the same measurement."""
    qualifiers = set(_SENSITIVITY_MODE.findall(fold(q)))
    states = set(_SIGNAL_STATE.findall(q))
    common = fold(row["attribute"] + " " + (row.get("condition") or ""))
    segments = [
        part
        for point in _segments(row["value"])
        for part in re.split(r"[,，]\s*(?=(?:[冷热温]启动|跟踪|重?捕捉|[高低]速率模式)\s*[:：])", point)
    ]
    matches, found = [], set()
    for part in segments:
        evidence = common + " " + fold(part)
        if not qualifiers <= set(_SENSITIVITY_MODE.findall(evidence)):
            continue
        available = set(_SIGNAL_STATE.findall(evidence))
        if states and not states & available:
            continue
        found.update(available)
        matches.append(part)
    if not matches or not states <= found:
        return False, False
    if len(segments) > 1 and len(matches) == 1:
        row["matched_condition"] = matches[0].strip()
    return True, len(matches) > max(1, len(states))


def state_condition(row, q, key):
    """Require every stated mode in this row, preserving one or several matches."""
    if key == "sensitivity":
        return _sensitivity(row, q)
    modes = [state for state in ("冷启动", "热启动", "温启动", "跟踪", "重捕捉") if state in q]
    if key == "mode_current":
        modes = [("brightness", value) for value in _percentages(q)]
        if re.search("全开|都开满|全部开启", q):
            modes.append(("all", None))
    segments = list(_segments(row["value"]))
    if key == "startup_time":
        segments = [s for p in segments for s in re.split(r"[,，]\s*(?=[冷热温]启动|重捕捉)", p)]
        if not modes and len(segments) > 1:
            return True, True
    if not modes:
        if key == "mode_current" and has_operating_condition(q):
            return conditioned(row, q)
        return True, key == "mode_current" and len(segments) > 1
    matches = set()
    ambiguous = False
    for mode in modes:
        relevant = []
        for part in segments:
            text = part + " " + (row.get("condition") or "")
            if key == "mode_current":
                if not operating_matches(q, row["attribute"] + " " + text):
                    continue
                if not points(q).issubset(points(text)) or not _CURRENT.search(text):
                    continue
                if mode[0] == "all":
                    if not re.search("全开|全部开启", text):
                        continue
                    if "rgb" in fold(q) and "rgb" not in fold(text):
                        continue
                elif (
                    mode[1] not in _percentages(text)
                    or re.search("显示|数码管|屏幕|背光", q)
                    and not re.search("数码管|显示|屏幕|背光", text)
                ):
                    continue
            elif mode not in text + row["attribute"]:
                continue
            relevant.append(part.strip())
        if not relevant:
            return False, False
        if len(relevant) > 1:
            ambiguous = True
        matches.update(relevant)
    if len(matches) == 1 and len(segments) > 1:
        row["matched_condition"] = next(iter(matches))
    return True, ambiguous


def conditioned(row, q):
    """Choose a single, intact operating point. Never join two lines to meet a condition."""
    requested = points(q)
    port = ports(q)
    segments = list(_segments(row["value"]))
    if (
        len(segments) > 1
        and sum(bool(_CURRENT.search(s) or _OTHER_READING.search(s)) for s in segments) < 2
    ):
        # A slash may separate voltage and current, not two operating points.
        segments = [row["value"]]
    context = row.get("condition") or ""
    # State labels are independently matched by key. A shared voltage or
    # port still qualifies both readings, but "休眠" cannot qualify 工作.
    modes = q
    if "休眠" in q and row.get("matched_key", row.get("key")) in paired_currents(q):
        modes = _SHARED_CURRENT.sub("", q)
    eligible = []
    for part in segments:
        text = part + " " + context
        if not requested.issubset(points(text)) or not port.issubset(ports(text)):
            continue
        if not operating_matches(q, row["attribute"] + " " + text):
            continue
        if any(
            term in modes and term not in text + row["attribute"]
            for term in ("空载", "接收", "发送", "发射", "按键模式", "休眠", "关闭模式")
        ):
            continue
        if re.search(r"装上|装了|换上|带载|挂上", q) and ("空载" in text or not requested):
            continue
        if ("转速" in q or "每分钟" in q or "转每分" in q or "rpm" in fold(q)) and not re.search(
            r"rpm|转速|转/分", text, FLAGS
        ):
            continue
        if (
            re.search("电流|毫安|微安", q)
            and not _CURRENT.search(text)
            and row.get("unit") not in _CURRENT_UNITS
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
    if "sensitivity" in keys:
        accepted.update(("lora", "gps", "gnss", "fsk", "ble"))
    if "startup_time" in keys:
        accepted.update(("gps", "gnss"))
    if "bus_address" in keys:
        accepted.update(("i2c", "iic"))
    if "connector" in keys:
        accepted.update(fold(w) for w in unknown if _PLUG.fullmatch(w))
    if "peak_duration" in keys:
        accepted.update(fold(w) for w in unknown if _LEVEL.fullmatch(w))
    if "gas_accuracy" in keys:
        accepted.add("co2")
    if "distance_error" in keys:
        accepted.update(("ss-twr", "ds-twr"))
    regulated = set(keys).intersection(
        {"load_point", "standby_current", "current", "sleep_current", "read_current"}
    )
    if regulated:
        accepted.update(("rs485", "rs-485", "grove", "gpio", "usb", "usb-c", "poe", "can"))
    if "radio_distance" in keys:
        accepted.update(("p2p", "fsk", "ap", "ble"))
        accepted.update(fold(w) for w in unknown if _RADIO_SETTING.fullmatch(w))
    result = []
    for word in unknown:
        if fold(word) in accepted:
            continue
        if "gas_accuracy" in keys and re.fullmatch(r"\d+(?:\.\d+)?ppm", word, FLAGS):
            continue
        if regulated and re.fullmatch(r"dc\d+(?:\.\d+)?m?v", word, FLAGS):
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
        duration = r"[一二三四五六七八九十半\d.]+\s*(?:个月|周|天|小时|分钟)"
        if not re.search(
            r"(?:续航|持续运行|连续工作|可工作|可用|能用)\s*(?:约)?"
            + duration
            + "|"
            + duration
            + r"(?:以上|左右)?的?续航",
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


def prose_query(q, keys):
    """Only admit passage proofs for well-defined combinations of requested properties."""
    wanted = set(keys)
    if wanted == {"package_contents"}:
        return "包装内容 包装清单 包含 套装内容"
    if wanted == {"soc", "bus_type"}:
        return "微处理器 处理器 主控 总线 通信"
    if "runtime" in wanted and wanted <= {"runtime", "battery_capacity"} and photo_task(q):
        return "定时拍照 连续工作 续航 每小时 每分钟 拍摄"
    return None


def supports_prose(row, keys, q, owner):
    snippet = row["snippet"]
    if "package_contents" in keys:
        if not owner or not re.search(r"包装内容|包装清单|套装内容|包含", row["heading"]):
            return False
        return bool(
            re.search(
                r"(?:^|\n)\s*(?:[-*]\s*)?\d+\s*[×x*]\s*" + re.escape(owner) + r"(?![a-z0-9_+./-])",
                snippet,
                FLAGS,
            )
        )
    if "bus_type" in keys:
        # Both the processor identifier and the bus must be named in
        # the same source paragraph, with a communication statement.
        processor = r"\b[a-z][a-z0-9_-]*\d[a-z0-9_-]*\b"
        label = r"(?:微处理器|处理器|主控(?:芯片)?|MCU)"
        return any(
            _BUS.search(line)
            and re.search("通信|通讯|总线", line)
            and re.search(
                processor + r"\s*" + label + "|" + label + r"\s*(?:为|是|采用|使用)?\s*" + processor,
                line,
                FLAGS,
            )
            for line in snippet.splitlines()
        )
    if "runtime" in keys:
        return supports_runtime(q, snippet) and (
            "battery_capacity" not in keys
            or bool(
                re.search(
                    r"(?:\d+(?:\.\d+)?\s*m?Ah\s*(?:锂)?电池|电池.{0,8}\d+(?:\.\d+)?\s*m?Ah)",
                    snippet,
                    FLAGS,
                )
            )
        )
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
