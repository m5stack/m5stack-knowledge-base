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
    "offset": "offsets",
    "percentage": "percent",
    "character": "char",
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
    "callback": "cb callbacks",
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
    "done": "completed complete",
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
    "play": "playing",
    "charge": "charging",
    "enabled": "active",
    "trigger": "trig",
    "control": "ctrl",
    "threshold": "thresh",
    "buffer": "buf",
    "rotate": "rotary rotation",
    "accelerometer": "accel acceleration",
    "gyro": "gyroscope",
    "gradient": "grad",
    "channel": "channels",
    "indicator": "indicators",
    "point": "points",
    "fault": "faults",
    "previous": "last",
}
_ALIASES = {v: k for k, values in _SAME.items() for v in values.split()}

# Longest phrase first. For example, a sampling rate is not a sample count,
# and a charge current is not the current state of charge.
_GLOSS = {
    "状态": "status",
    "控制器": "controller",
    "序列": "series",
    "时间": "time",
    "日期": "date",
    "时区": "time zone",
    "标志": "flag",
    "标志位": "flag",
    "报警": "alarm",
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
    "双击": "double click",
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
    "最小": "minimum",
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
        "设置",
        "获取",
        "使用",
        "指定",
        "数据",
        "可以",
        "读取",
        "调用",
        "当前",
    }


_VERBS = {
    "callback": r"回调",
    "resume": r"继续播放|恢复播放|暂停.+继续|恢复录音|继续录音",
    "previous": r"上一(?:首|个|段|曲|页)",
    "next": r"下一(?:首|个|段|曲|页)",
    "pause": r"暂停",
    "restart": r"重启|重新启动",
    "reset": r"重置|复位",
    "remove": r"去掉|移除|删除|取消|去除",
    "clear": r"清空|清除|清零|清屏",
    "toggle": r"切换|翻转|反转",
    "add": r"添加|插入|新增",
    "scan": r"扫描|搜寻",
    "save": r"保存|存入",
    "deinit": r"反初始化|释放资源",
    "init": r"初始化",
    "disable": r"关掉|关闭|禁用|断电|切断|停用",
    "enable": r"打开|开启|启用|上电|接通",
    "stop": r"停止|结束连续|退出连续|停下",
    "start": r"开始|启动|一直收|连续收|持续收",
    "draw": r"画(?:一|个|三|矩|线|圆|图)|绘制",
    "fill": r"填充|填成|填满",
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
    r"分别|以及|同时.*(?:和|与)|(?:读取|获取|读出).{0,8}(?:并|和|同时|再)(?:写|设|改|清)|"
    r"读写|输入(?:和|与|、)输出|(?:开启|打开|启用)(?:和|与|或|、)(?:关闭|禁用)|"
    r"(?:设置|修改|写入).{0,8}(?:再|并|和)(?:查|读|获取)|不支持|无法|不是要|不要|而非|不想|不允许"
)


_DIRECTION = re.compile(
    r"(?P<get>获取|查询|读取|查看|检查|判断|确认|怎么查|如何查|怎么读|如何读|读出|回读|是否|是不是|有没有|获得)"
    r"|(?P<set>设置|修改|调整|写入|更改|怎么改|如何改)"
    r"|(?P<enable>开启|启用|打开)|(?P<disable>关闭|禁用|关掉)"
)
_SWITCH_STATE = re.compile(
    r"(?:是否|是不是|有没有|已|判断|查看|检查|确认).{0,4}(开启|打开|启用|关闭|禁用)"
    r"|(开启|打开|启用|关闭|禁用)(?:状态|了吗|了没|没有)"
)


def action(text):
    # In e.g. "read the current configuration", words such as configuration,
    # control and enable describe the object, not a command to change it.
    if lead := _DIRECTION.search(text):
        if lead.lastgroup in {"enable", "disable"} and _SWITCH_STATE.search(text):
            return "get"
        if lead.lastgroup == "set" and "回调" in text:
            return "callback"
        return lead.lastgroup
    return next((k for k, v in _VERBS.items() if v.search(text)), "")


def asked(text):
    return _REQUEST.search(text) or action(text)


def _command(leaf, prose):
    split = _SPLIT.sub(" ", leaf).casefold().split()
    first = split[0] if split else ""
    if first in {"tx", "rx", "receive", "send", "frame"} and split[-1] in {"timestamp", "length"}:
        return "get"
    aliases = {
        "read": "get",
        "check": "get",
        "is": "get",
        "has": "get",
        "readinto": "get",
        "readfrom": "get",
        "readline": "get",
        "isconnected": "get",
        "available": "get",
        "write": "set",
        "writeto": "set",
        "on": "enable",
        "off": "disable",
        "unset": "remove",
        "delete": "remove",
        "recv": "receive",
        "rx": "receive",
        "tx": "send",
        "begin": "start",
        "end": "stop",
    }
    if ("callback" in split or "cb" in split or (first == "on" and len(split) > 1)) and first not in {
        "get",
        "remove",
        "delete",
        "unset",
    }:
        return "callback"
    if (
        first in {"set", "power"}
        and len(split) > 1
        and split[1] in {"on", "off", "enable", "disable", "stop", "start"}
    ):
        return aliases.get(split[1], split[1])
    verb = aliases.get(first, first)
    if verb in _VERBS:
        return verb
    if split and split[-1] in {"read", "write"}:
        return aliases[split[-1]]
    if re.match(
        r"(?i)^(?:returns?|gets?|retrieves?|check|read|tell|获取|返回|读取|检测|检查|判断|指示)", prose
    ):
        return "get"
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


def need(text):
    if _VERBS["remove"].search(text):
        text = re.sub(r"不(?:想)?要了", "", text)
    if (
        _COMBINED.search(text)
        or not asked(text)
        or re.search(
            r"\b(?:pro|lite|plus|max|mini|adv|v\d+(?:\.\d+)*)\b|专业版|改进款|未发布|未知",
            text,
            re.ASCII,
        )
    ):
        return None
    verb = action(text)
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
    if state := _SWITCH_STATE.search(text):
        fields -= {"status"}
        fields |= {"disabled" if (state[1] or state[2]) in {"关闭", "禁用"} else "enabled"}
    if verb == "callback" and re.search(r"移除|删除|取消|注销|禁用|不注册", text):
        return None
    # A generic read(), enable() etc. alone says nothing about an unknown
    # object in the question. Permit a bare operation only if it was asked.
    bare = False
    if not fields and verb:
        rest = _REQUEST.sub("", _VERBS[verb].sub("", text))
        bare = not re.sub(r"请问|数据|设备|一下|这个|它|的|能|要|里|在|了|呢|吗|[\s?。，]", "", rest)
    return Need(verb, fields, grams(text), bare)


def score(need, leaf, prose, owner, intro=""):
    """A declaration and its own prose must support the whole operation."""
    command = _command(leaf, prose)
    if need.verb and need.verb != command:
        return None
    printed = words_in_name(leaf)
    # "the current mode" says nothing about electrical current.
    explanation = words(re.sub(r"(?i)\bcurrent\s+(?=[a-z])", "", prose))
    if need.fields & {"enabled", "disabled"}:
        for state, pattern in (("enabled", "已?启用|开启|打开"), ("disabled", "关闭|禁用")):
            if re.search(pattern, prose):
                explanation |= {state}
    subject = words_in_name(owner)
    supported = printed | explanation | subject
    missing = need.fields - supported
    if missing and not (
        missing <= {"encoder", "button", "motor", "channel", "sensor"}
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
    if not (matches or pairs or need.fields & explanation or need.verb and not need.fields):
        return None
    if command == "get" and need.fields and need.fields <= {"send", "receive", "previous"}:
        return None
    extra_format = (printed - need.fields) & {"text", "raw", "float", "int", "byte", "decimal"}
    if (printed - need.fields) & {"error", "fault", "random"}:
        return None
    if conflict(leaf, prose, printed, explanation):
        return None
    qualifiers = printed - {"get", "read", "check", "is", "has", "set", "write"} - subject
    # A distinctive phrase in the first paragraph can disambiguate similar
    # names. A lone common bigram must not outrank a matched property name.
    return (
        max(0, len(pairs) - 1),
        len(matches),
        bool(qualifiers and qualifiers <= need.fields),
        -len(extra_format),
        len(pairs),
        len(need.fields & explanation),
    )
