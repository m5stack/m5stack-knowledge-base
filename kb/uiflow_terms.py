"""Directional operation and property words shared by UIFlow reference pages.

None of these terms supplies an answer. They are used to compare a question
with a *printed* method name and the first explanatory paragraph for that name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .parsers_facts import fold

# Normalize the small reusable vocabulary of identifiers. Keep axes, bits,
# units, directions and types distinct. Unknown English words keep their
# spelling and can still match verbatim within a named page.
_SAME = {
    "status": "state states",
    "position": "pos",
    "length": "len",
    "align": "alignment",
    "offset": "offsets compensation",
    "percentage": "percent",
    "character": "char characters",
    "bandwidth": "bw",
    "draw": "drawing",
    "number": "num",
    "frequency": "freq",
    "address": "addr",
    "temperature": "temp",
    "voltage": "volt",
    "current": "amp",
    "command": "cmd commands",
    "interrupt": "irq",
    "callback": "cb callbacks handler handlers",
    "button": "btn buttons",
    "background": "bg",
    "animation": "anim",
    "parameter": "params parameters param",
    "measurement": "measure measuring measurements",
    "digital": "digit",
    "text": "str string strings",
    "pixel": "px pixels",
    "opacity": "opa",
    "maximum": "max",
    "minimum": "min",
    "option": "options",
    "column": "col columns",
    "row": "rows",
    "increment": "increments",
    "receive": "rx recv received receiving reception",
    "send": "tx sent sending transmit transmission",
    "done": "completed complete finished",
    "firmware": "fw",
    "version": "ver",
    "pulse": "pulsewidth",
    "clockwise": "cw",
    "single": "specific individual",
    "network": "networks",
    "led": "leds lamp lamps",
    "counterclockwise": "ccw",
    "satellite": "satellites",
    "configuration": "config",
    "connection": "connected connections",
    "client": "clients",
    "server": "servers",
    "device": "devices",
    "register": "reg registers",
    "coil": "coils",
    "volume": "vol",
    "record": "recording",
    "play": "playing playback",
    "charge": "charging",
    "enabled": "active",
    "trigger": "trig triggered",
    "control": "ctrl",
    "threshold": "thresh thresholds",
    "coefficient": "coeff",
    "buffer": "buf",
    "rotate": "rotary rotation knob",
    "accelerometer": "accel acceleration",
    "gyro": "gyroscope",
    "gradient": "grad",
    "channel": "channels",
    "indicator": "indicators",
    "point": "points",
    "fault": "faults",
    "previous": "last",
    "readback": "feedback",
    "alarm": "alarms",
    "color": "colour colours colors",
    "topic": "topics",
    "value": "values",
    "axis": "axes",
    "count": "counts counter",
    "success": "successful successfully",
    "increase": "increases increasing",
    "vibration": "vibrate vibrator haptic",
    "locate": "fix location",
    "holding": "held",
    "pressed": "pressing",
    "different": "diff",
    "degree": "degrees",
}
_ALIASES = {v: k for k, values in _SAME.items() for v in values.split()}

# Longest phrase first. For example, a sampling rate is not a sample count,
# and a charge current is not the current state of charge.
_GLOSS = {
    "状态": "status",
    "开关状态": "status",
    "固态": "solid",
    "设备信息": "deviceinfo",
    "同一个": "same",
    "相同": "same",
    "不同": "different",
    "软启动": "soft start",
    "低通": "low pass",
    "射频": "rf",
    "总线": "bus",
    "数据点": "point",
    "光标": "cursor",
    "中点": "midpoint",
    "中央": "midpoint",
    "指南针": "compass",
    "罗盘": "compass",
    "转动": "rotate",
    "旋钮": "rotate",
    "个数": "count",
    "时间间隔": "interval",
    "数据回读": "readback",
    "实际回读": "readback",
    "按着": "pressed",
    "按住": "holding",
    "长按": "long press",
    "按下不放": "holding",
    "连按两下": "double click",
    "双击": "double click",
    "零偏": "offset",
    "增加": "increase",
    "转过": "rotate",
    "几格": "increment",
    "接着放": "play",
    "控制器": "controller",
    "序列": "series",
    "时间": "time",
    "日期": "date",
    "时区": "time zone",
    "标志": "flag",
    "标志位": "flag",
    "报警": "alarm",
    "告警": "alarm",
    "告警窗口": "alarm window threshold",
    "报警窗口": "alarm window threshold",
    "模型": "model",
    "网线": "ethernet cable",
    "以太网": "ethernet",
    "闹钟": "alarm",
    "休眠": "sleep",
    "睡眠": "sleep",
    "长度": "length",
    "偏移量": "offset",
    "偏移": "offset",
    "样式": "style",
    "对齐": "align",
    "批量": "batch",
    "绘制": "draw",
    "按下": "pressed",
    "字符": "character",
    "前导码": "preamble",
    "蜂鸣器": "buzzer",
    "信号": "signal",
    "类型": "type",
    "解码": "decode",
    "响应": "response",
    "百分比": "percentage",
    "波特率": "baudrate",
    "会话": "session",
    "密钥": "key",
    "启动音": "startup tone",
    "启动提示音": "startup tone",
    "指示": "indicator",
    "渐变": "gradient",
    "占位符": "placeholder",
    "密码": "password",
    "用户": "user",
    "权限": "permission",
    "特征": "characteristic",
    "频道": "channel",
    "随机": "random",
    "看门狗": "watchdog",
    "唤醒": "wakeup",
    "点列表": "point list",
    "不透明度": "opacity",
    "收包": "receive",
    "发包": "send",
    "发射": "send",
    "发射功率": "output power",
    "故障": "fault",
    "错误": "error",
    "风扇": "fan",
    "范围限制": "limit",
    "量程": "range",
    "红色通道": "red channel",
    "格式": "format",
    "小数": "decimal",
    "增减": "increment",
    "模式": "mode",
    "参数": "parameter",
    "当前": "current_state",
    "原始": "raw",
    "原始值": "raw",
    "平均": "average",
    "滤波": "filter",
    "系数": "coefficient",
    "补偿": "compensation",
    "校准": "calibration",
    "增益": "gain",
    "分辨率": "resolution",
    "采样率": "sampling rate",
    "采样频率": "sampling rate",
    "速率": "rate",
    "阈值": "threshold",
    "触发": "trigger",
    "使能": "enabled",
    "中断": "interrupt",
    "检测": "detection",
    "回调": "callback",
    "单击": "click",
    "事件": "event",
    "按键": "button",
    "按钮": "button",
    "开关": "switch",
    "限位": "limit",
    "继电器": "relay",
    "单个": "single",
    "单路": "single",
    "多个": "multiple",
    "多路": "multiple",
    "全部": "all",
    "所有": "all",
    "同时": "together",
    "每个": "each",
    "数字": "digital",
    "模拟": "analog",
    "输入": "input",
    "输出": "output",
    "输入值": "input value",
    "输出值": "output value",
    "引脚": "pin",
    "管脚": "pin",
    "端口": "port",
    "通道": "channel",
    "地址": "address",
    "设备": "device",
    "序列号": "serial",
    "固件版本": "firmware version",
    "硬件版本": "hardware version",
    "固件": "firmware",
    "版本号": "version",
    "寄存器": "register",
    "保持寄存器": "holding register",
    "线圈": "coil",
    "离散": "discrete",
    "内存": "memory",
    "缓冲区": "buffer",
    "缓存区": "buffer",
    "字节": "byte",
    "数据": "data",
    "配置": "configuration",
    "温度": "temperature",
    "气压": "pressure",
    "压力": "pressure",
    "压强": "pressure",
    "湿度": "humidity",
    "距离": "distance",
    "海拔": "altitude",
    "海拔高度": "altitude",
    "经度": "longitude",
    "纬度": "latitude",
    "卫星": "satellite",
    "心率": "heart rate",
    "血氧饱和度": "spo2",
    "血氧": "spo2",
    "光照": "light",
    "照度": "lux",
    "电阻": "resistance",
    "气体": "gas",
    "内部": "internal",
    "外部": "external",
    "热电偶": "thermocouple",
    "电压": "voltage",
    "电流": "current",
    "功率": "power",
    "电源": "power",
    "充电": "charge",
    "电池": "battery",
    "是否充满": "charge done",
    "充满": "charge done",
    "充电完成": "charge done",
    "充电结束": "charge done",
    "电量": "battery level",
    "背光": "backlight",
    "指示灯": "led",
    "灯珠": "led",
    "舵机": "servo",
    "电机": "motor",
    "马达": "motor",
    "振动": "vibration",
    "震动": "vibration",
    "编码器": "encoder",
    "计数": "count",
    "增量": "increment",
    "目标": "target",
    "位置": "position",
    "速度": "speed",
    "转速": "rpm",
    "角度": "angle",
    "旋转": "rotate",
    "方向": "direction",
    "顺时针": "clockwise",
    "逆时针": "counterclockwise",
    "增大": "increase",
    "加大": "increase",
    "占空比": "duty",
    "脉冲": "pulse",
    "脉宽": "pulse",
    "频率": "frequency",
    "带宽": "bandwidth",
    "扩频因子": "sf",
    "同步字": "syncword",
    "发送": "send",
    "发完": "send done",
    "接收": "receive",
    "收到": "receive",
    "广播": "broadcast",
    "清洁": "cleaning",
    "自动": "auto",
    "定时": "timer",
    "间隔": "interval",
    "延时": "delay",
    "延迟": "delay",
    "时间戳": "timestamp",
    "成功": "success",
    "上一次": "previous",
    "上次": "previous",
    "超时": "timeout",
    "连续": "continuous",
    "测量": "measurement",
    "准备好": "ready",
    "就绪": "ready",
    "音量": "volume",
    "音频": "audio",
    "上一首": "previous audio",
    "下一首": "next audio",
    "新卡": "new card",
    "卡片": "card",
    "连续测量模式": "continuous mode",
    "已发送": "send done",
    "音乐": "audio",
    "播放": "play",
    "录音": "record",
    "上一": "previous",
    "下一": "next",
    "音调": "tone",
    "屏幕": "display",
    "显示屏": "display",
    "清屏": "display",
    "触点": "touch",
    "详情": "detail",
    "详细": "detail",
    "信息": "info",
    "颜色": "color",
    "亮度": "brightness",
    "补光灯": "fill light",
    "绿色": "green",
    "蓝色": "blue",
    "红色": "red",
    "红灯": "red led",
    "绿灯": "green led",
    "蓝灯": "blue led",
    "像素": "pixel",
    "背景": "background",
    "边框": "border",
    "半径": "radius",
    "阴影": "shadow",
    "动画": "animation",
    "圆弧": "arc",
    "矩形": "rect",
    "三角形": "triangle",
    "线段": "line",
    "图片": "image",
    "宽度": "width",
    "高度": "height",
    "大小": "size",
    "尺寸": "size",
    "坐标": "position",
    "列数": "column count",
    "行数": "row count",
    "列号": "column",
    "行号": "row",
    "单元格": "cell",
    "文本输入框": "textarea",
    "输入框": "textarea",
    "文本框": "textarea",
    "选项": "option",
    "选中": "selected",
    "最大": "maximum",
    "最高": "maximum",
    "最小": "minimum",
    "最低": "minimum",
    "上限": "maximum",
    "下限": "minimum",
    "范围": "range",
    "文字": "text",
    "字符串": "text",
    "文本": "text",
    "浮点": "float",
    "整数": "int",
    "字样": "text",
    "字体": "font",
    "数量": "count",
    "总数": "count",
    "列表": "list",
    "联网": "connection",
    "连接": "connection",
    "连上": "connection",
    "客户端": "client",
    "服务端": "server",
    "服务器": "server",
    "报告": "report",
    "键盘": "keyboard",
    "网络": "network",
    "状态码": "status code",
    "重量": "weight",
    "命令字": "command word",
    "命令编号": "command number",
    "命令": "command",
    "速率限制": "rate limit",
    "定点": "fixed",
    "加速度": "accelerometer",
    "陀螺仪": "gyro",
    "角速度": "gyro",
    "磁场": "magnetic",
    "温湿度": "temperature humidity",
}
_SEGMENT = re.compile(r"[a-z0-9]+|" + "|".join(sorted(_GLOSS, key=len, reverse=True)))
_SPLIT = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_")
_ADDRESS = re.compile(
    r"(?<![a-z0-9])(gpio|pin|channel|port|引脚|通道|端口)\s*[-_#:]?\s*(\d+)\b", re.ASCII
)
_COMMON = frozenset(("data", "current_state", "info", "device", "configuration", "each"))


def name_parts(value):
    """Title constituents without synonym expansion or dropping digits."""
    value = re.sub(r"(?i)v(?=\d)", " v", value)
    return re.findall(r"[a-z]+|\d+|\+", _SPLIT.sub(" ", value).casefold())


def words(text):
    # Keep a number attached to its port. A timeout or another pin in the
    # same sentence must not establish the requested channel number.
    text = _ADDRESS.sub(lambda m: " " + _GLOSS.get(m[1], m[1]) + m[2] + " ", fold(text))
    text = re.sub(r"\bread\s+back\b", "readback", text, flags=re.ASCII)
    text = re.sub(r"\bdevice\s+info(?:rmation)?\b", "deviceinfo", text, flags=re.ASCII)
    text = re.sub(r"\balarm window\b", "alarm window threshold", text, flags=re.ASCII)
    return (
        frozenset(
            _ALIASES.get(v, v)
            for part in _SEGMENT.findall(text)
            for v in _GLOSS.get(part, part).split()
        )
        - _COMMON
    )


@lru_cache(maxsize=2048)
def words_in_name(name):
    """Cache only lexical normalization of identifier spellings, never a binding or a request."""
    return words(re.sub(r"\b(tx|rx)(done|ready)\b", r"\1 \2", _SPLIT.sub(" ", name)))


def grams(text):
    # Do not reward overlaps crossing a query verb and a noun. For example
    # 读取电流 and 获取电池电流 share 取电, but that is not evidence of a battery.
    text = re.sub("读取|获取|查询|设置|写入|读出|返回", " ", text)
    return set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text)) - {
        "方法",
        "什么",
        "函数",
        "如何",
        "哪个",
        "一下",
        "怎么",
        "这个",
        "一个",
        "使用",
        "指定",
        "数据",
        "可以",
        "调用",
        "当前",
    }


_VERBS = {
    "callback": r"回调|触发.{0,6}函数",
    "resume": r"继续播放|恢复播放|暂停.+(?:继续|接着)|恢复录音|继续录音",
    "previous": r"上一(?:首|个|段|曲|页)",
    "next": r"下一(?:首|个|段|曲|页)",
    "pause": r"暂停",
    "restart": r"重启|重新启动",
    "reset": r"重置|复位|归零",
    "remove": r"去掉|移除|删除|取消|去除",
    "clear": r"清空|清除|清零|清屏",
    "toggle": r"切换|翻转|反转",
    "add": r"添加|插入|新增",
    "scan": r"扫描|搜寻",
    "save": r"保存|存入",
    "deinit": r"反初始化|释放资源",
    "init": r"初始化",
    "disable": r"关掉|关闭|禁用|断电|切断|停用|关停|断开",
    "enable": r"打开|开启|启用|上电|接通|合上",
    "stop": r"停止|结束连续|退出连续|停下|停掉",
    "start": r"开始|启动|一直收|连续收|持续收",
    "draw": r"画(?:一|个|三|矩|线|圆|图)|绘制",
    "fill": r"填充|填成|填满|(?:所有|全部).{0,12}同一.{0,2}颜色",
    "once": r"(?:响|震|振动|震动)一(?:声|次|下)",
    "tare": r"去皮",
    "refresh": r"刷新",
    "subscribe": r"订阅",
    "unsubscribe": r"取消订阅|退订",
    "publish": r"发布",
    "broadcast": r"广播",
    "set": r"设置|设定|调整|调节|改[成为变]|更改|修改|[么何样想要]改|控制|操作|写|更换|配置|想只调|指定.+控制",
    "get": r"读|查询|检查|判断|确认|查看|检测|获取|拿到|得到|取得|获得|返回|回读|知道|[么何想能]看|[么何]查|[么何样]取|有没有|是否|是不是|从哪",
    "send": r"发送|发出",
    "receive": r"接收|收取",
    "record": r"录音|录制|录到",
    "play": r"播放",
    "connect": r"连接",
}
_VERBS = {k: re.compile(v) for k, v in _VERBS.items()}
_REQUEST = re.compile(r"调用|怎么|怎样|如何|什么|哪个|哪条|哪里|接口|函数|方法|\bapi\b", re.ASCII)
_COMBINED = re.compile(
    r"第[一二三四五六七八九十百两]+(?:个|路|号|组)|分别|以及|同时.*(?:和|与)|"
    r"(?:读取|获取|读出).{0,16}(?:并|和|同时|再|然后|之后)(?:写|设|改|清)|读写|输入(?:和|与|、)输出|"
    r"(?:设置|修改|写入).{0,16}(?:再|并|和|然后|之后)(?:查|读|获取)|不支持|无法|不是要|不要|而非|不想|不允许"
)
_NEGATED = re.compile(r"(?:别|不|禁止|无需)(?:能|必|应|该|需要|应该|可以|再|要|会)?$")


_DIRECTION = re.compile(
    r"(?P<get>获取|查询|读取|查看|检查|判断|确认|[能以哪么何]查|怎么读|如何读|读出|取出|回读|是否|是不是|有没有|获得|[开关]了没)"
    r"|(?P<set>设置|修改|调整|写入|更改|[么何里哪](?:改|调|设))"
    r"|(?P<enable>开启|启用|打开)|(?P<disable>关闭|禁用|关掉)"
)
_SWITCH_STATE = re.compile(
    r"(?:是否|是不是|有没有|已|判断|查看|检查|确认).{0,4}(开启|打开|启用|关闭|禁用)"
    r"|(开启|打开|启用|关闭|禁用)(?:状态|了吗|了没|没有)"
    r"|(开|关)(?:着(?:的)?吗|了没|着没|的还是[开关]的)"
)


def action(text):
    # In e.g. "read the current configuration", words such as configuration,
    # control and enable describe the object, not a command to change it.
    if "退订" in text or "取消订阅" in text:
        return "unsubscribe"
    if lead := _DIRECTION.search(text):
        if lead.lastgroup in {"enable", "disable"} and _SWITCH_STATE.search(text):
            return "get"
        if lead.lastgroup == "set" and "回调" in text:
            return "callback"
        return lead.lastgroup
    if _SWITCH_STATE.search(text):
        return "get"
    return next((k for k, v in _VERBS.items() if v.search(text)), "")


def asked(text):
    return _REQUEST.search(text) or action(text)


# Keep the same command vocabulary for declaration and request. A word such
# as "read" supplies a direction, and cannot be discarded as English filler.
_VERB_ALIASES = {
    "read": "get",
    "check": "get",
    "return": "get",
    "tell": "get",
    "know": "get",
    "retrieve": "get",
    "list": "get",
    "write": "set",
    "adjust": "set",
    "configure": "set",
    "change": "set",
    "modify": "set",
    "update": "set",
    "begin": "start",
    "end": "stop",
    "delete": "remove",
    "insert": "add",
    "empty": "clear",
    "silence": "disable",
    "activate": "enable",
    "deactivate": "disable",
    "poll": "detect",
    "swap": "toggle",
}
_OPERATIONS = set(_VERBS) | {
    "detect",
    "hide",
    "show",
    "feed",
    "disconnect",
    "reconnect",
    "release",
    "load",
    "calibrate",
    "flush",
}
_DECLARATION_VERBS = _VERB_ALIASES | {
    "is": "get",
    "has": "get",
    "readinto": "get",
    "readfrom": "get",
    "readline": "get",
    "isconnected": "get",
    "available": "get",
    "writeto": "set",
    "on": "enable",
    "off": "disable",
    "unset": "remove",
    "recv": "receive",
    "rx": "receive",
    "tx": "send",
}
_EN_ACT = {k: k for k in _OPERATIONS} | _VERB_ALIASES
_EN_ACT.update({k + "s": v for k, v in _EN_ACT.items()})
_EN_STOP = frozenset(
    """a an the this that on off how why when which what where who do does can could would
    should i my you your we me if whether want need please is are was were be been being has have
    any just as and to of into at with in from by for using use without than it its makes
    method methods function functions call calls command api widget ui m5ui lvgl
    micropython m5stack currently now still then after before""".split()  # noqa: SIM905
)
_EN_ASK = re.compile(
    r"\b(?:how (?:do|does|can|to|should|could|would|many)|(?:can|could|should|do) i|"
    r"what(?:'s)?|which|(?:method|function|call|api|handler|callback)s?)\b",
    re.ASCII | re.IGNORECASE,
)
_EN_SWITCH = re.compile(r"\b(?:turns?|switch(?:es)?)\b(?:\s+\w+){0,5}?\s+(on|off)\b", re.ASCII)
_EN_DEVICE = re.compile(
    r"\b(?:reset|restart|reboot|power (?:on|off)|get .+ running|(?:turn|switch) (?:on|off)|"
    r"(?:do|can|to) (?:i )?(?:turn|switch))\b|\bknow (?!if\b|whether\b)",
    re.ASCII,
)
_EN_STATE = re.compile(
    r"^(?:is|are|has|does)\b.*?\b(?:enabled|disabled|ready|charging|connected|playing|pressed|available|"
    r"(on|off)(?=\s*(?:[?!.]|$|(?:on|for|with)\b)))\b",
    re.ASCII | re.IGNORECASE,
)
_EN_REJECT = re.compile(
    r"\b(?:not|never|rather|except|instead|without|unless|unsupported|troubleshoot|power supply|url)\b|"
    r"\b(?:and|then|or)\s+(?:reads?|writes?|gets?|sets?|enables?|disables?|turns?|switch(?:es)?|on|off)\b|"
    r"\b(?:from|to|for) (?:on|of|from)\b|\b(?:on/off|off/on|read/write|write/read)\b",
    re.ASCII,
)


def class_terms(names):
    """Remove query grammar only when the limited declaration search is crowded."""
    return names - _EN_STOP - _EN_ACT.keys()


def english_request(text, *, component=False):
    """Avoid claiming an ordinary product question from the presence of a verb alone."""
    status = _EN_STATE.search(text.strip())
    if not status and not _EN_ASK.search(text):
        return False
    names = {part.casefold() for part in re.findall(r"\b[A-Z0-9]\w+", text, re.ASCII)}
    plain = fold(text)
    # A capitalized board alone does not turn a power-up / installation
    # question into an API request. Require a named component or method.
    device = _EN_DEVICE.search(plain)
    if (
        not component
        and not re.search(r"\b(?:class|api|methods?|functions?|m5ui|lvgl)\b", plain, re.ASCII)
        and (
            not class_terms(names)
            or device
            and not set(plain[: device.start()].split()) & _EN_ACT.keys()
        )
    ):
        return False
    return bool(
        status
        or set(_SEGMENT.findall(plain)) & _EN_ACT.keys()
        or re.search(
            r"\b(?:turns?|switch(?:es)?|handler|callback|how many|whether)\b",
            text,
            re.ASCII | re.IGNORECASE,
        )
    )


def _command(leaf, prose):
    split = _SPLIT.sub(" ", leaf).casefold().split()
    first = split[0] if split else ""
    if first in {"tx", "rx", "receive", "send", "frame"} and split[-1] in {"timestamp", "length"}:
        return "get"
    verb = _DECLARATION_VERBS.get(first, first)
    if verb in {"get", "remove"}:
        return verb
    if "callback" in split or "cb" in split or (first == "on" and len(split) > 1):
        return "callback"
    if first not in _OPERATIONS and split and split[-1] in {"on", "off"}:
        return _DECLARATION_VERBS[split[-1]]
    if first == "set":
        if len(split) == 2 and split[1] in {"publish", "subscribe", "unsubscribe", "tare"}:
            return split[1]
        if len(split) > 2 and split[1] == "continuous" and split[2] in {"stop", "start"}:
            return split[2]
    if (
        first in {"set", "power", "turn"}
        and len(split) > 1
        and split[1] in {"on", "off", "enable", "disable", "stop", "start"}
    ):
        return _DECLARATION_VERBS.get(split[1], split[1])
    if verb in _OPERATIONS:
        return verb
    if split and split[-1] in {"read", "write"}:
        return _DECLARATION_VERBS[split[-1]]
    if re.match(
        r"(?i)^(?:returns?|gets?|retrieves?|check|read|tell|获取|返回|读取|检测|检查|判断|指示)", prose
    ):
        return "get"
    # Some APIs use a noun for the whole name, e.g. a configurable mode.
    # Require the actual leading verb; parameter descriptions cannot infer it.
    if re.match(r"(?i)^(?:(?:sets?|configures?|enable or disable)\b|设置|配置|启用或禁用)", prose):
        return "set"
    return ""


# Only reject an explicit incompatible description. Missing translations
# are not errors, and an explanation mentioning both sides can be valid.
_CONTRASTS = (
    {"longitude", "latitude", "altitude"},
    {"width", "height"},
    {"column", "row"},
    {"minimum", "maximum"},
    {"color", "point"},
    {"red", "green", "blue"},
    {"send", "receive"},
    {"input", "output"},
    {"previous", "next"},
    {"temperature", "humidity", "pressure"},
    {"internal", "external"},
    {"digital", "analog"},
    {"clockwise", "counterclockwise"},
    {"frequency", "duty"},
    {"angle", "speed"},
    {"same", "different"},
    {"float", "int", "text"},
)
_FIRST_VERB = re.compile(
    r"^(?:(?P<get>读取|获取|查询|返回|检查|(?:get|read|check|return)s?\b)"
    r"|(?P<set>设置|写入|(?:set|write)s?\b)"
    r"|(?P<enable>开启|启用|(?:enable|turn on)s?\b)"
    r"|(?P<disable>关闭|禁用|(?:disable|turn off)s?\b))",
    re.ASCII,
)
_OPPOSITE = {"get": "set", "set": "get", "enable": "disable", "disable": "enable"}


def conflict(leaf, prose, printed=None, explanation=None):
    if not prose.strip():
        return False
    line = fold(prose).splitlines()[0]
    if (
        (verb := _FIRST_VERB.match(line))
        and _command(leaf, "") == _OPPOSITE[verb.lastgroup]
        and not re.search(r"或|并|\b(?:or|and)\b", line, re.ASCII)
    ):
        return True
    name = words_in_name(leaf) if printed is None else printed
    body = words(line) if explanation is None else explanation
    return any(
        len(named := name & group) == 1 and len(said := body & group) == 1 and named != said
        for group in _CONTRASTS
    )


@dataclass(frozen=True)
class Need:
    verb: str
    fields: frozenset[str]
    pairs: set[str]
    bare: bool
    phrase: tuple[str, ...] = ()


_CURRENT_ADJECTIVE = re.compile(
    r"\bcurrent\s+(?!(?:in|of|at|on|by|to|from|for|and|or|with|using|through)\b)(?=[a-z])",
    re.ASCII | re.IGNORECASE,
)
_QUANTITIES = {"current", "voltage", "power", "temperature", "humidity", "pressure", "weight"}
_FORMATS = {"text", "raw", "float", "int", "byte", "decimal"}
_SETTINGS = {
    "mode",
    "model",
    "coefficient",
    "offset",
    "threshold",
    "range",
    "calibration",
    "gain",
    "limit",
    "maximum",
    "minimum",
}


def _english_need(text):
    if _EN_REJECT.search(text):
        return None
    text = re.sub(r"\bwhat's\b", "what", text)
    text = re.sub(r"\bhow many\b", "get count", text)
    text = re.sub(r"\bstop subscribing\b", "unsubscribe", text)
    # "is the output off" and "check whether the output is off" are
    # state questions. Keep the bit, not the preposition in "read X on Y".
    text = re.sub(
        r"\b(?:is|are) (?:currently |still )?(?:(?:switched|turned) )?(on|off)\b"
        r"(?=\s*(?:[?!.]|$|(?:on|for|with)\b))",
        lambda match: "is enabled" if match[1] == "on" else "is disabled",
        text,
    )
    phrase = tuple(v for v in re.findall(r"[a-z0-9]+", text) if v not in _EN_STOP)
    text = _CURRENT_ADJECTIVE.sub("", text)
    text = re.sub(r"\b(?:actual\s+)?(\w+(?:\s+\w+)?)\s+back\b", r"\1 readback", text)
    state = _EN_STATE.search(text.strip())
    if (
        not state
        and (switch := _EN_SWITCH.search(text))
        and not (set(text[: switch.start()].split()) & _EN_ACT.keys())
    ):
        middle = switch[0].split()[1:-1]
        command = "enable" if switch[1] == "on" else "disable"
        text = text[: switch.start()] + " ".join([command, *middle]) + text[switch.end() :]
    tokens = re.findall(r"[a-z0-9]+", text)
    if state and state[1]:
        tokens = [w for w in tokens if w not in {"turned", "switched"}]
    verbs = [(i, _EN_ACT[w]) for i, w in enumerate(tokens) if w in _EN_ACT]
    if state:
        if verbs and verbs[0][1] == "get":
            del tokens[verbs[0][0]]
        verb = "get"
    elif ("callback" in tokens or "handler" in tokens) and not (verbs and verbs[0][1] == "get"):
        if set(tokens) & {"delete", "remove", "unregister", "detach", "cancel"}:
            return None
        verb = "callback"
        tokens = [w for w in tokens if w not in {"register", "set", "add"}]
    elif verbs:
        index, verb = verbs[0]
        del tokens[index]
    elif set(tokens) & {"is", "has", "whether", "are", "does"}:
        verb = "get"
    else:
        return None
    fields = words(" ".join(w for w in tokens if w not in _EN_STOP))
    if state and state[1]:
        fields |= {"enabled" if state[1] == "on" else "disabled"}
    if "button" in fields and "currently" in tokens and "down" in fields:
        fields = (fields - {"down"}) | {"status"}
    return Need(verb, fields, set(), not fields, phrase)


def need(text):
    # "Max" adjoining a product is an edition. In the middle of a noun
    # phrase ("the max speed") it can only match a printed maximum.
    text = re.sub(r"(\bthe(?: \w+){0,2} )max(?= \w)", r"\1maximum", text, flags=re.ASCII)
    if re.search(
        r"\b(?:pro|lite|plus|max|mini|adv|v\d+(?:\.\d+)*)\b|专业版|改进款|未发布|未知",
        text,
        re.ASCII,
    ):
        return None
    if not re.search(r"[\u3400-\u9fff]", text):
        return _english_need(text)
    if _VERBS["remove"].search(text):
        text = re.sub(r"不(?:想)?要了", "", text)
    if _COMBINED.search(text) or not asked(text):
        return None
    # "How do I write the code" is a wrapper, not a request to call write().
    text = re.sub(r"(?:代码)?(?:怎么|如何)写(?=[?。!]|$)", "怎么做", text)
    verb = action(text)
    if verb and any(_NEGATED.search(text[: m.start()]) for m in _VERBS[verb].finditer(text)):
        return None
    both = _VERBS["enable"].search(text) and _VERBS["disable"].search(text)
    if both and not (verb in {"get", "set"} and re.search(r"还是|/|或", text)):
        return None
    fields = words(text.replace("模式下", "")) - {
        "api",
        "micropython",
        "m5stack",
        "uiflow",
        "m5ui",
        "lvgl",
    }
    if not fields and re.search("当前值|数值|的值|取值", text):
        fields = frozenset({"value"})
    if not fields and re.search("多少度(?!电)", text):
        fields = frozenset({"degree"})
    if "按钮" not in text and re.search("指定键|某个键", text):
        fields |= {"key"}
    if re.search(r"按着.{0,2}(?:没松开|不放)", text):
        fields = (fields - {"pressed"}) | {"holding"}
    if re.search(r"显示的字(?!体)|字的内容", text):
        fields |= {"text"}
    if verb == "callback" and "函数" in text:
        fields = (fields - {"trigger"}) | {"callback"}
    if state := _SWITCH_STATE.search(text):
        fields -= {"status"}
        switch = state[1] or state[2] or state[3]
        fields |= {"disabled" if switch in {"关闭", "禁用", "关"} else "enabled"}
    elif both:
        fields |= {"enabled"}
    if verb == "callback" and re.search(r"移除|删除|取消|注销|禁用|不注册", text):
        return None
    # A generic read(), enable() etc. alone says nothing about an unknown
    # object in the question. Permit a bare operation only if it was asked.
    bare = False
    if not fields and verb:
        rest = _REQUEST.sub("", _VERBS[verb].sub("", text))
        bare = not re.sub(r"请问|数据|设备|一下|这个|它|的|能|要|里|在|了|呢|吗|[\s?。，]", "", rest)
    return Need(verb, fields, grams(text), bare)


def score(need, leaf, prose, owner, intro="", annotation=""):
    """A declaration and its own prose must support the whole operation."""
    command = _command(leaf, prose)
    binary_setting = (
        command == "set"
        and need.verb in {"enable", "disable"}
        and re.search(r"(?i)enable or disable|set whether|启用或禁用|设置是否", prose)
    )
    if need.verb and need.verb != command and not binary_setting:
        return None
    printed = words_in_name(leaf)
    # "the current mode" says nothing about electrical current.
    explanation = words(_CURRENT_ADJECTIVE.sub("", prose))
    if annotation:
        explanation |= words(_CURRENT_ADJECTIVE.sub("", annotation))
    if need.fields & {"enabled", "disabled"}:
        for state, pattern in (("enabled", "已?启用|开启|打开"), ("disabled", "关闭|禁用")):
            if re.search(pattern, prose):
                explanation |= {state}
        if (
            command == "get"
            and "status" in printed
            and re.search(
                r"\b(?:bool(?:ean)?|true|false)\b|布尔", prose + " " + annotation, re.IGNORECASE
            )
        ):
            explanation |= need.fields & {"enabled", "disabled"}
        if command == "get":
            explanation |= {v + "d" for v in printed & {"enable", "disable"}}
    if "degree" in need.fields and re.search(r"°|摄氏|华氏", prose):
        explanation |= {"degree"}
    subject = words_in_name(owner)
    qualifiers = printed - {"get", "read", "check", "is", "has", "set", "write", need.verb} - subject
    # A threshold or calibration coefficient is not a reading of the
    # underlying quantity. Require the extra setting to have been requested.
    if command == "get" and need.fields & _QUANTITIES and (qualifiers & _SETTINGS) - need.fields:
        return None
    # A bare request for electric current cannot be answered by the
    # "current <other property>" convention in identifiers either.
    if "current" in need.fields and "current" in printed:
        parts = _SPLIT.sub(" ", leaf).casefold().split()
        if "current" in parts:
            tail = words(" ".join(parts[parts.index("current") + 1 :]))
            if tail - need.fields - _FORMATS - {"value", "readback"}:
                return None
    # Describing another side of a connection in the same sentence does
    # not make a dedicated input reader into an output reader.
    if any(
        need.fields & group and printed & group and not need.fields & printed & group
        for group in _CONTRASTS
    ):
        return None
    if (
        "current" in need.phrase
        and not need.fields & {"voltage", "power", "current"}
        and printed & {"voltage", "power"}
        and "current" not in printed
    ):
        return None
    # A rate in a sensor's name and a different rate in a setter do not
    # establish the requested compound property.
    if (need.fields - printed - explanation) & subject and qualifiers - need.fields - {
        "value",
        "status",
    }:
        return None
    supported = printed | explanation | subject
    missing = need.fields - supported
    if missing == {"count"} and need.fields & {"increment", "rotate"} and "value" in supported:
        missing = frozenset()
    if missing and not (
        missing <= {"encoder", "button", "motor", "channel", "sensor", "distance"}
        and missing <= words(intro)
        and need.fields & printed
    ):
        return None
    matches = need.fields & printed
    pairs = need.pairs & grams(prose)
    if not need.fields and not pairs and not need.bare:
        return None
    if need.bare and need.verb in {"get", "set"} and leaf not in {"read", "write", "get", "set"}:
        return None
    if (
        need.bare
        and need.phrase
        and any(
            _DECLARATION_VERBS.get(part, part) not in {need.verb, "turn", "power"}
            for part in qualifiers
        )
    ):
        return None
    if not (matches or pairs or need.fields & explanation or need.verb and not need.fields):
        return None
    if command == "get" and need.fields and need.fields <= {"send", "receive", "previous"}:
        return None
    extra_format = (printed - need.fields) & _FORMATS
    if (printed - need.fields) & {"error", "fault", "random"}:
        return None
    if conflict(leaf, prose, printed, explanation):
        return None
    # A distinctive phrase in the first paragraph can disambiguate similar
    # names. A lone common bigram must not outrank a matched property name.
    return (
        not binary_setting,
        bool(need.phrase and tuple(name_parts(leaf)) == need.phrase),
        max(0, len(pairs) - 1),
        len(matches),
        not annotation,
        bool(qualifiers and qualifiers <= need.fields),
        -len(extra_format),
        len(pairs),
        len(need.fields & explanation),
    )
