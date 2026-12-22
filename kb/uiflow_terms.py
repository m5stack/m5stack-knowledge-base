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
    "rect": "rectangle",
    "round": "rounded",
    "ellipse": "elliptical",
    "detection": "detected",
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
    "estimate": "estimated estimation",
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
    "accumulated": "cumulative",
    "receive": "rx recv received receiving reception",
    "send": "tx sent sending transmit transmission",
    "done": "completed complete finished",
    "firmware": "fw",
    "version": "ver",
    "pulse": "pulsewidth",
    "clockwise": "cw",
    "single": "specific individual one particular",
    "multiple": "several multi",
    "two": "both",
    "all": "entire every whole",
    "network": "networks",
    "led": "leds lamp lamps",
    "counterclockwise": "ccw",
    "satellite": "satellites",
    "configuration": "config",
    "connection": "connect connected connections",
    "disconnection": "disconnect disconnected disconnections",
    "client": "clients",
    "server": "servers",
    "device": "devices",
    "register": "reg registers",
    "coil": "coils",
    "volume": "vol",
    "record": "recording recordings",
    "click": "clicks clicked",
    "int": "integer",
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
    "value": "values reading readings",
    "modifier": "modifiers",
    "preserve": "preserving preserved",
    "reset": "resets resetting",
    "open": "opening",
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
    "mm": "millimeters millimetres millimeter millimetre",
    "cm": "centimeters centimetres centimeter centimetre",
    "ms": "milliseconds millisecond",
    "ma": "milliamps milliamperes",
    "mv": "millivolts millivolt",
    "display": "screen screens",
    "shown": "showing displayed",
    "visible": "visibility",
}
_ALIASES = {v: k for k, values in _SAME.items() for v in values.split()}

# Longest phrase first. For example, a sampling rate is not a sample count,
# and a charge current is not the current state of charge.
_GLOSS = {
    "状态": "status",
    "毫米": "mm",
    "厘米": "cm",
    "毫秒": "ms",
    "毫安": "ma",
    "毫伏": "mv",
    "千瓦时": "kwh",
    "度电": "kwh",
    "累计": "accumulated",
    "累计用电量": "accumulated energy",
    "累计耗电量": "accumulated energy",
    "累计电量": "accumulated energy",
    "能量": "energy",
    "电费": "electricity cost",
    "断开连接": "disconnection",
    "断线": "disconnection",
    "完成": "done",
    "故障码": "fault code",
    "终止": "termination",
    "索引": "index",
    "十进制": "decimal",
    "基线": "baseline",
    "参考": "reference",
    "快速": "fast",
    "运动": "motion",
    "周围": "ambient",
    "回复": "response",
    "保留": "preserve",
    "重置": "reset",
    "复位": "reset",
    "水泵": "pump",
    "回波": "echo",
    "非阻塞": "nonblocking",
    "阻塞": "blocking",
    "文字标签": "label",
    "标题": "title",
    "逆时针方向": "counterclockwise",
    "顺时针方向": "clockwise",
    "存在状态": "presence status",
    "刻度线": "line",
    "列宽": "column width",
    "行高": "row height",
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
    "朝向": "heading",
    "航向角": "heading",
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
    "单击": "single click",
    "单次": "single",
    "转换": "conversion",
    "上报": "report",
    "上传": "upload",
    "松开": "released",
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
    "高电平": "high level",
    "低电平": "low level",
    "拉高": "high level",
    "拉低": "low level",
    "电平": "level",
    "模拟": "analog",
    "输入": "input",
    "输出": "output",
    "极性": "polarity",
    "反相": "invert",
    "输入值": "input value",
    "输出值": "output value",
    "引脚": "pin",
    "管脚": "pin",
    "端口": "port",
    "通道": "channel",
    "地址": "address",
    "设备": "device",
    "序列号": "serial",
    "固件哈希": "firmware hash",
    "固件校验和": "firmware checksum",
    "固件编号": "firmware id",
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
    "换行符": "newline",
    "数据": "data",
    "配置": "configuration",
    "温度": "temperature",
    "色温": "color temperature",
    "开尔文": "kelvin",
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
    "周期性": "periodic",
    "测量": "measurement",
    "准备好": "ready",
    "就绪": "ready",
    "音量": "volume",
    "声音": "sound",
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
    "画面": "display",
    "页面": "page",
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
    "椭圆弧": "ellipse arc",
    "椭圆": "ellipse",
    "圆角": "round",
    "矩形": "rect",
    "三角形": "triangle",
    "线段": "line",
    "线条": "line",
    "线宽": "line width",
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
# Only de-pluralize ordinary words with a known singular. Do not stem
# arbitrary class names, pins, codes, or directions from the question.
for _word in {v for phrase in _GLOSS.values() for v in phrase.split()}:
    if len(_word) >= 4 and _word.isalpha() and not _word.endswith(("s", "ed", "ing")):
        _ALIASES.setdefault(_word + "s", _ALIASES.get(_word, _word))

_SEGMENT = re.compile(r"[a-z0-9]+|" + "|".join(sorted(_GLOSS, key=len, reverse=True)))
_SPLIT = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_")
_ADDRESS = re.compile(
    r"(?<![a-z0-9])(gpio|pin|channel|port|引脚|通道|端口)\s*[-_#:]?\s*(\d+)\b", re.ASCII
)
_COMMON = frozenset(("data", "current_state", "info", "device", "configuration", "each"))
_BATCH = re.compile(
    r"\b((?:read|send|write|receive|retrieve)s? |fetch(?:es)? )"
    r"(?:a |the )?(?:specified|requested) number of (?=\w+s\b)",
    re.ASCII,
)
_NUMBER_OF = re.compile(r"\bnumber of\b(?! (?:a|an|the)\b)", re.ASCII)
_COUNT_ZH = re.compile(
    r"(?:多少|(?<![好这那某前后])几)(?P<noun>个|项|条|列|行|帧|路|次|颗|组|字节|选项|通道)"
)
_QUANTIFIER = re.compile(
    r"(?<![每另这那哪同上下])(?:一个|一颗|一条)|单个|单路|多个|多路|所有|全部|"
    r"(?<![过更许很较])多重?|两个|"
    r"\b(?:single|one|specific|individual|particular|several|multiple|multi|all|every|entire|whole|two|both)\b",
    re.ASCII,
)


DOUBLE_CLICK = re.compile(
    r"(?:点击?|连按)了?(?:两|二|2)(?:次|下)|\b(?:click(?:ed)? twice|2 clicks)\b", re.ASCII
)


def numbered_field(text):
    """Keep the pin number as a required part of a method request."""
    return bool(_ADDRESS.search(fold(text)))


def raw_samples(text):
    return bool(
        re.search(r"\b(?:api|method|function|call)\b", text, re.ASCII)
        and re.search(
            r"\b(?:(?:read|get|retrieve|return)s?|fetch(?:es)?) (?:the )?raw (?:\w+ )?samples\b",
            text,
            re.ASCII,
        )
        and not re.search(r"\b(?:code|script|program|project)s?\b", text, re.ASCII)
    )


def _quantities(text, fields):
    """Pair a quantifier with its own object, not an unrelated value.

    In a request for one LED, 'all LEDs with one color' proves the wrong
    scope. Preserve the pair even when both words occur in the same sentence.
    """
    pairs = set()
    for marker in _QUANTIFIER.finditer(text):
        noun = text[marker.end() :].lstrip(" \t")
        noun = re.sub(r"^\d+[ \t]+", "", noun)
        for _ in range(2):  # also allow an adjective, e.g. "all RGB LEDs"
            part = _SEGMENT.match(noun)
            if not part:
                break
            target = _GLOSS.get(part[0], part[0]).rsplit(" ", 1)[-1]
            target = _ALIASES.get(target, target)
            if target in fields:
                token = _GLOSS.get(marker[0], marker[0])
                if token == "两个":
                    token = "two"
                elif token.startswith("多"):
                    token = "multiple"
                pairs.add(("single" if token.startswith("一") else _ALIASES.get(token, token), target))
                break
            if part[0] in _EN_STOP or not noun[part.end() :].startswith(" "):
                break
            noun = noun[part.end() :].lstrip(" \t")
    return frozenset(pairs)


def name_parts(value):
    """Title constituents without synonym expansion or dropping digits."""
    value = re.sub(r"(?i)v(?=\d)", " v", value)
    return re.findall(r"[a-z]+|\d+|\+", _SPLIT.sub(" ", value).casefold())


def words(text):
    # Keep a number attached to its port. A timeout or another pin in the
    # same sentence must not establish the requested channel number.
    text = _ADDRESS.sub(lambda m: " " + _GLOSS.get(m[1], m[1]) + m[2] + " ", fold(text))
    text = re.sub(r"\bread\s+back\b", "readback", text, flags=re.ASCII)
    text = re.sub(r"\bnon[- ]blocking\b", "nonblocking", text, flags=re.ASCII)
    text = re.sub(
        r"\b(?:invoke|run|trigger|fire)s? (?=(?:(?:the|a) )?(?:callback|handler)s?\b)",
        "trigger ",
        text,
        flags=re.ASCII,
    )
    text = DOUBLE_CLICK.sub(" double click ", text)
    # Preserve component order. A layout written with separators is not
    # interchangeable with the same three widths in a different order.
    text = re.sub(
        r"\b(rgb|bgr) (?:colou?r )?(?:in )?(\d)-(\d)-(\d) (?=format\b)",
        r"\g<0>\1\2\3\4 ",
        text,
        flags=re.ASCII,
    )
    text = re.sub(r"\bdevice\s+info(?:rmation)?\b", "deviceinfo", text, flags=re.ASCII)
    text = re.sub(r"\balarm window\b", "alarm window threshold", text, flags=re.ASCII)
    # A line terminated by a newline is distinct from the delimiter itself.
    # Outside that context 一行 may refer to a table row.
    if "一行数据" in text and ("读" in text or "返回" in text):
        # 行数 in 一行数据 is not a request for a row count.
        text = text.replace("一行数据", " line data ")
    elif "换行符" in text and "一行" in text:
        text += " line"
    text = _BATCH.sub(r"\1multiple ", text)
    text = _NUMBER_OF.sub("count", text)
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
    "cancel": r"取消",
    "remove": r"去掉|移除|删除|去除",
    "clear": r"清空|清除|清零|清屏|清掉|擦掉|擦除",
    "select": r"选择|切换(?:到|成|为|至)|转到",
    "toggle": r"切换|翻转|反转",
    "add": r"添加|插入|新增|加上|加个|加一个",
    "rotate": r"(?:逆|顺)时针(?:方向)?转",
    "create": r"新建|创建",
    "align": r"对齐",
    "scan": r"扫描|搜寻",
    "save": r"保存|存入",
    "deinit": r"反初始化|释放.{0,6}资源",
    "init": r"初始化",
    "disconnect": r"断开连接",
    "close": r"(?:关闭|关掉)(?=.{0,10}(?:连接|套接字))",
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
    "set": r"设置|设定|设成|拉高|拉低|调整|调节|改(?=[\u3400-\u9fff])|更改|修改|更新|[么何样想要]改|控制|操作|写|更换|配置|想只调|指定.+控制|在哪[里儿]?(?:设|调|改)(?!用)",
    "get": r"读|查询|检查|判断|确认|查看|检测|获取|拿到|得到|取得|获得|返回|回读|知道|[么何想能]看|[么何]查|[么何样]取|有没有|是否|是不是|从哪",
    "send": r"发送|发出|发一个|发个",
    "receive": r"接收|收取",
    "record": r"录音|录制|录到",
    "play": r"播放|播出|播一下",
    "hide": r"隐藏",
    "connect": r"连接",
}
_VERBS = {k: re.compile(v) for k, v in _VERBS.items()}
_REQUEST = re.compile(r"调用|怎么|怎样|如何|什么|哪个|哪条|哪里|接口|函数|方法|\bapi\b", re.ASCII)
_COMBINED = re.compile(
    r"第[一二三四五六七八九十百两]+(?:个|路|号|组|行|列|排|帧|项)|分别|以及|同时.*(?:和|与)|"
    r"(?:^|[\s,，])除了|以外|除非|仅当|仅限|只限|只在.{1,24}(?:时|前|后|期间)|只有.{0,16}才|条件下|情况下|前提下|"
    r"(?:如果|假如|若)(?!想|要|我|需要|希望|只是|打算)|(?:失败|错误|离线|断开)时|"
    r"(?<!有)(?:未|没|没有|不)(?:被|再|自动)?(?:开启|打开|启用|关闭|禁用|关掉)|"
    r"(?:读取|获取|读出).{0,16}(?:并|和|同时|再|然后|之后)(?:写|设|改|清)|读写|输入(?:和|与|、)输出|"
    r"(?:设置|设定|调整|改|写入).{0,16}(?:再|并|和|然后|之后)(?:查|看|读|获取|判断|验证|检查)|"
    r"(?:设置|设定|调整|改|写入).{0,16}后.{0,6}(?:怎么办|是否|会怎样|会发生)|"
    r"(?:保存|存入).{0,24}(?:之前|之后|随后|再|[前后时](?:如何|怎么|怎样|能否|是否))|"
    r"(?:未|没(?:有)?)(?:就绪|准备好)|"
    r"(?:就绪|准备好)了?(?:写入|保存|下载)|"
    r"(?:开始|停止|就绪|准备好).{0,16}(?:后|并|再)(?:再|继续)?(?:写入|保存|发送|上传|重启)|"
    r"不支持|无法|不是要|不要|而非|不想|不允许|"
    r"(?:并且?|随后|然后|之后再|顺便|顺带|(?:做完|完成|执行|成功|结束)再)"
    r"(?:停用|启用|关闭|打开|清除|取消|删除|获取|读取|写入|修改|设置|更改|恢复|重启)"
)
_ALTERNATIVE = re.compile(
    r"不(?:打算|希望|愿意|考虑|采用|使用|调用|依赖|用(?:这|那|此|该|原))|"
    r"(?:避免|拒绝|禁止|无需)(?:再|继续|使用|调用|采用)|替代(?:实现|方案|方法|写法)"
)
_DENIED_EFFECT = re.compile(
    r"\b(?:without|never|not|cannot)\s+(?:reset(?:s|ting)?|preserv(?:e|ing))\b|"
    r"(?:不(?:会|再|需|要|能|需要)?|无需)(?:重置|复位|保留)",
    re.ASCII,
)
_QUESTION_PREFIX = re.compile(
    r"(?:想|要|希望|需要|帮我)?(?:知道|了解|告诉我|看看|看一下|查一下)"
    r"(?:应该|要|该|能|可以|需要|得)?(?=怎样|怎么|如何|在哪[里儿]?|"
    r"(?:调|用|调用)?(?:哪一?[个条]|什么)(?:函数|方法|接口|api)|"
    r"(?:设置|写入|修改|调整|更改|设定|启用|禁用)(?![的了好完过后]).{1,24}(?:函数|方法|接口|api))"
)
_NEGATED = re.compile(r"(?:别|不|禁止|无需)(?:能|必|应|该|需要|应该|可以|再|要|会)?$")


_DIRECTION = re.compile(
    r"(?P<get>获取|查询|读取|查看|检查|判断|确认|[能以哪么何]查|怎么读|如何读|读出|取出|回读|是否|是不是|有没有|获得|[开关]了没)"
    r"|(?P<set>设置|拉高|拉低|修改|调整|写入|更改|换掉|[么何里哪](?:改|调|设))"
    r"|(?P<enable>开启|启用|打开)|(?P<disable>关闭|禁用|关掉)"
)
_SWITCH_STATE = re.compile(
    r"(?:是否|是不是|有没有|已|判断|查看|检查|确认).{0,4}(开启|打开|启用|关闭|禁用)"
    r"|(开启|打开|启用|关闭|禁用)(?:状态|了吗|了没|没有)"
    r"|(开|关)(?:着(?:的)?吗|了没|着没|的还是[开关]的)"
)
_LEAD = re.compile(r"(?:请|帮我|想|要|希望|需要|打算|怎么|怎样|如何|能否|可以)(?:先|直接|单独|只)?")


def requested(text):
    # Prefer the head of a request to a later noun. For example, in
    # "想查当前配置" or "怎么保存设置", 配置 and 设置 name the object.
    for marker in _LEAD.finditer(text):
        rest = text[marker.end() :]
        if re.match(r"(?:从|在)哪[里儿]?(?:设|调|改)(?!用)", rest):
            return "set"
        if rest.startswith(("查", "看", "取得")):
            return "get"
        for kind, pattern in _VERBS.items():
            if pattern.match(rest):
                return kind
    return ""


def action(text):
    # In e.g. "read the current configuration", words such as configuration,
    # control and enable describe the object, not a command to change it.
    if "退订" in text or "取消订阅" in text:
        return "unsubscribe"
    if re.match(r"^\s*(?:请问[,，]?\s*)?(?:目前|现在|当前)[^,，。?]{1,48}是(?:什么|多少|啥)", text):
        return "get"
    head = requested(text)
    if not head and re.search(
        r"(?:按键|按钮)(?:现在|目前|当前|正在|刚刚|刚才)?(?:被|已)?(?:按下|松开|释放|单击|双击)(?:了|着)?吗[?。!]*$",
        text,
    ):
        return "get"
    if head == "draw" and ("填充" in text or "实心" in text):
        return "fill"
    if head == "set" and "回调" in text:
        return "callback"
    if head == "get":
        return "get"
    if "是否" in text and re.search(r"(?:把|将).+(?:改|设成)|(?:哪里|如何|想|要|怎么)(?:改|设)", text):
        return "set"
    if head and not (head in {"enable", "disable"} and _SWITCH_STATE.search(text)):
        return head
    if lead := _DIRECTION.search(text):
        if lead.lastgroup in {"enable", "disable"} and _SWITCH_STATE.search(text):
            return "get"
        if lead.lastgroup == "set" and "回调" in text:
            return "callback"
        return lead.lastgroup
    if _SWITCH_STATE.search(text):
        return "get"
    return next((k for k, v in _VERBS.items() if v.search(text)), "")


# A request to take a reading can use 取 on its own. Keep the complete
# object and qualifiers. Arithmetic, cancellation and the compound verbs
# 获取 or 读取 have distinct meanings and must not be split at their suffix.
_SHORT_READ = re.compile(
    r"(?P<lead>(?:想|要|需|得|能|可以|能否|(?:在|从)哪[儿里]?|哪[儿里])(?:直接|单独|只)?)取"
    r"(?![消得件回代舍值样]|下(?!一个))|"
    r"(?:(?<![获读选提截存])取|拿出)(?=[上下]一个)|"
    r"(?:的读数)?用(?:哪[个条]|什么)(?:方法|函数|接口)取(?=\s*(?:[?？。!]|$))"
)
_NOT_A_READ = re.compile(
    r"(?<![获读选提截存])取(?:反|模(?![式拟型块])|整(?![个体]))|"
    r"(?:不(?:用|要|想|需|需要)|避免|无需|禁止|别)(?:再|直接)?取(?!消)"
)
_READ_AS = re.compile(r"([上下]一个[^,?]{0,16})读成(?!功)")


def oral(text):
    """Additional wording for a previously restricted UIFlow lookup only."""
    return _SHORT_READ.search(text) or _NOT_A_READ.search(text) or "反相" in text


_LATENCY = re.compile(r"(?:几|多少)毫?秒|多久")


def asked(text):
    return (
        _REQUEST.search(text)
        or action(text)
        or (_LATENCY.search(text) and re.search("长按|单击|双击|按下|松开|触发", text))
    )


# Keep the same command vocabulary for declaration and request. A word such
# as "read" supplies a direction, and cannot be discarded as English filler.
_VERB_ALIASES = {
    "read": "get",
    "check": "get",
    "return": "get",
    "tell": "get",
    "know": "get",
    "retrieve": "get",
    "fetch": "get",
    "obtain": "get",
    "query": "get",
    "see": "get",
    "find": "get",
    "give": "get",
    "list": "get",
    "write": "set",
    "adjust": "set",
    "configure": "set",
    "change": "set",
    "modify": "set",
    "assign": "set",
    "tune": "set",
    "update": "set",
    "begin": "start",
    "end": "stop",
    "delete": "remove",
    "insert": "add",
    "empty": "clear",
    "silence": "disable",
    "activate": "enable",
    "deactivate": "disable",
    "swap": "toggle",
    "initialize": "init",
    "deinitialize": "deinit",
}
_OPERATIONS = set(_VERBS) | {
    "detect",
    "open",
    "show",
    "feed",
    "reconnect",
    "release",
    "load",
    "calibrate",
    "flush",
    "sleep",
    "poll",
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
_EN_ACT.update(
    {k + ("es" if k.endswith(("sh", "ch", "x", "ss")) else "s"): v for k, v in _EN_ACT.items()}
)
_EN_ACT.update({"getter": "get", "setter": "set", "queries": "get", "reports": "get"})
_EN_ACT.update(
    {
        "pick": "select",
        "picks": "select",
        "choose": "select",
        "chooses": "select",
        "inspect": "get",
        "inspects": "get",
    }
)
_EN_STOP = frozenset(
    """a an the this that on off how why when which what where who do does can could would
    should i my you your we me if whether want need please is are was were be been being has have
    any just simply directly as and to of into at with in from by for using use without than it its makes
    method methods function functions call calls let lets api widget ui m5ui lvgl
    micropython m5stack currently now still then""".split()  # noqa: SIM905
)
_EN_ASK = re.compile(
    r"\b(?:how (?:do|does|can|to|should|could|would|many)|(?:can|could|should|do|may) i|"
    r"what(?:'s)?|which|is there|(?:method|function|call|routine|api|handler|callback|getter|setter)s?)\b",
    re.ASCII | re.IGNORECASE,
)
_EN_SWITCH = re.compile(r"\b(?:turns?|switch(?:es)?)\b(?:\s+\w+){0,5}?\s+(on|off)\b", re.ASCII)
_EN_LEVEL = re.compile(r"\b(?:bring|drive)s?\b(?=[^?!.]{0,36}\b(?:high|low)\b)", re.ASCII)
_EN_CONTROL = re.compile(
    r"\b(?:what|(?:which|what) (?:method|function|call|api)) controls?\b", re.ASCII
)
_VERBATIM = re.compile(
    r"\b(?:which|what) (?:method|function|routine|api|call) (?:lets me ([a-z]{4,30})|([a-z]{4,30}s))\b",
    re.ASCII,
)
_EN_DEVICE = re.compile(
    r"\b(?:reset|restart|reboot|power (?:on|off)|get .+ running|(?:turn|switch) (?:on|off)|"
    r"(?:do|can|may|to) (?:i )?(?:turn|switch))\b|\bknow (?!if\b|whether\b)",
    re.ASCII,
)
_EN_STATE = re.compile(
    r"^(?:is|are|was|were)\b[^?!]*?\b(?:key|button)\b[^?!]*?\b(?:pressed|released|clicked|held|holding)\b|"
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


def verbatim_action(text):
    """An uncommon verb is eligible only in an explicit request for a method."""
    if m := _VERBATIM.search(text):
        word = m[1] or m[2]
        if (
            word not in _EN_STOP
            and word not in _EN_ACT
            and not (_EN_CONTROL.search(text) or _EN_SWITCH.search(text) or _EN_LEVEL.search(text))
        ):
            return word
    return ""


def english_request(text, *, component=False, scoped=False):
    """Avoid claiming an ordinary product question from the presence of a verb alone."""
    status = _EN_STATE.search(text.strip())
    if (
        not status
        and not _EN_ASK.search(text)
        and not (component and re.match(r"(?i)^\s*(?:can|could|does|is|has)\b", text))
    ):
        return False
    names = {part.casefold() for part in re.findall(r"\b[A-Z0-9]\w+", text, re.ASCII)}
    plain = fold(text)
    api = re.search(
        r"\b(?:api|methods?|functions?|getters?|setters?|calls?|routines?)\b", plain, re.ASCII
    )
    operation = re.search(
        r"\b(?:on|off)\b.*\b(?:on|with|using)\s+[A-Za-z]+\w*[a-z][A-Z]\w+", text, re.ASCII
    )
    # A capitalized board alone does not turn a power-up / installation
    # question into an API request. Require a named component or method.
    device = _EN_DEVICE.search(plain)
    if (
        not component
        and not (api or operation or re.search(r"\b(?:class|m5ui|lvgl)\b", plain, re.ASCII))
        and (
            not class_terms(names)
            or device
            and not set(plain[: device.start()].split()) & _EN_ACT.keys()
        )
    ):
        return False
    return bool(
        status
        or api
        and (component or class_terms(names))
        or component
        and re.search(r"\b(?:make|paint|recolou?r|estimate)\b", plain, re.ASCII)
        or re.search(r"\b(?:find out|look up|checking)\b", plain, re.ASCII)
        or set(_SEGMENT.findall(plain)) & _EN_ACT.keys()
        or scoped
        and re.search(r"\binvert\b", plain, re.ASCII)
        or (component or class_terms(names))
        and verbatim_action(plain)
        or _EN_LEVEL.search(plain)
        or _EN_CONTROL.search(plain)
        and (component or re.search(r"\b(?:method|function|widget|api|call)\b", plain, re.ASCII))
        or re.search(
            r"\b(?:turns?|switch(?:es)?|handler|callback|how many|whether)\b",
            text,
            re.ASCII | re.IGNORECASE,
        )
    )


def _command(leaf, prose):
    split = _SPLIT.sub(" ", leaf).casefold().split()
    first = split[0] if split else ""
    if first in {"tx", "rx", "receive", "send", "frame"}:
        if split[-1] in {"timestamp", "length"}:
            return "get"
        # A direction may qualify a state instead of commanding a transfer.
        if split[-1] in {"status", "state", "triggered", "ready", "done"} and re.match(
            r"(?i)^(?:returns?|gets?|checks?|reads?|获取|返回|读取|检测|检查|判断)", prose
        ):
            return "get"
    verb = _DECLARATION_VERBS.get(first, first)
    if verb in {"get", "remove"}:
        return verb
    if "callback" in split or "cb" in split or (first == "on" and len(split) > 1):
        return "callback"
    if first not in _OPERATIONS and split and split[-1] in {"on", "off"}:
        return _DECLARATION_VERBS[split[-1]]
    if (
        first in {"invert", "set"}
        and "invert" in split
        and re.match(r"^(?:inverts?\b|反转|反相)", fold(prose), re.ASCII)
    ):
        return "invert"
    if first == "set":
        # A setter prefix can wrap a different imperative. Check the
        # requested effect in the name and the opening of the description.
        if split[1:2] == ["save"] and re.match(
            r"^(?:saves?\b|保存|(?:将|把)[^。?，,\n]{1,48}保存[到至])", fold(prose), re.ASCII
        ):
            return "save"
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
    # A verb may follow the object in a compound name. Do not reinterpret
    # the suffix as an action without the same leading verb in this section.
    if (
        split
        and (opening := re.match(r"[a-z]+", prose.casefold()))
        and (role := _EN_ACT.get(opening[0]))
        and role == _EN_ACT.get(split[-1])
    ):
        return role
    return ""


# Only reject an explicit incompatible description. Missing translations
# are not errors, and an explanation mentioning both sides can be valid.
_CONTRASTS = (
    {"longitude", "latitude", "altitude"},
    {"width", "height"},
    {"column", "row"},
    {"minimum", "maximum"},
    {"high", "low"},
    {"left", "right"},
    {"color", "point"},
    {"red", "green", "blue"},
    {"send", "receive"},
    {"connection", "disconnection"},
    {"enabled", "disabled"},
    {"mm", "cm"},
    {"input", "output"},
    {"previous", "next"},
    {"temperature", "humidity", "pressure"},
    {"internal", "external"},
    {"digital", "analog"},
    {"clockwise", "counterclockwise"},
    {"frequency", "duty"},
    {"angle", "speed"},
    {"blocking", "nonblocking"},
    {"before", "after"},
    {"same", "different"},
    {"float", "int", "text"},
    {"pressed", "released", "holding", "click"},
    {"single", "double"},
)
_FIRST_VERB = re.compile(
    r"^(?:(?P<get>读取|获取|查询|返回|检查|(?:get|read|check|return)s?\b)"
    r"|(?P<set>设置|写入|(?:set|write)s?\b)"
    r"|(?P<enable>开启|启用|(?:enable|turn on)s?\b)"
    r"|(?P<disable>关闭|禁用|(?:disable|turn off)s?\b)"
    r"|(?P<start>开始|启动|starts?\b)|(?P<stop>停止|stops?\b))",
    re.ASCII,
)
_OPPOSITE = {
    "get": "set",
    "set": "get",
    "enable": "disable",
    "disable": "enable",
    "start": "stop",
    "stop": "start",
}


def conflict(leaf, prose, printed=None, explanation=None):
    if not prose.strip():
        return False
    line = fold(prose).splitlines()[0]
    if (
        (verb := _FIRST_VERB.match(line))
        and _command(leaf, "") == _OPPOSITE[verb.lastgroup]
        and (
            verb.lastgroup in {"start", "stop"}
            or not re.search(r"或|并|\b(?:or|and)\b", line, re.ASCII)
        )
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
    quantities: frozenset[tuple[str, str]] = frozenset()
    contextual: bool = False
    verbatim: bool = False
    untranslated: tuple[str, ...] = ()
    simple_save: bool = True
    phase: str = ""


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
    "termination",
    "baseline",
}


def _current_adjective(match):
    # Preserve coordinated nouns such as 'voltage and current coefficients'.
    terms = match.string[: match.start()].lower().rsplit(None, 2)
    if len(terms) > 1 and terms[-1] in {"and", "or"} and terms[-2] in _QUANTITIES:
        return match[0]
    return ""


def _phrase(text, verbatim=False):
    stop = _EN_STOP - {"from", "into", "to"} if verbatim else _EN_STOP
    return tuple(w for w in re.findall(r"[a-z0-9]+", text) if w not in stop)


_PRESS_EVENT = re.compile(r"刚刚|刚才|刚被|事件|瞬间|\b(?:was|were|just|transition|event)\b", re.ASCII)
_PRESS_STATE = re.compile(r"现在|当前|目前|正在|还在|状态|\b(?:currently|still|now|state)\b", re.ASCII)


def _button_phase(text, fields):
    """Do not drop the state/event distinction with the question grammar."""
    if not fields & {"pressed", "released", "holding", "click", "press"}:
        return ""
    if not fields & {"button", "key", "pressed", "released"} and not re.search(
        r"长按|按住|单击|双击", text
    ):
        return ""
    if _PRESS_EVENT.search(text):
        return "event"
    if _PRESS_STATE.search(text) or re.search(r"(?:按下|松开|释放)了吗|\b(?:is|are)\b", text, re.ASCII):
        return "state"
    return ""


def _english_operation(text):
    """Separate a question about *how* to act from a read of the named property."""
    text = re.sub(r"^\s*please[, ]+", "", text)
    text = re.sub(r"\bwhat's\b", "what", text)
    text = re.sub(r"\bwhat (?:the )?(?:routine|method|function|call|api) that\b", "what method", text)
    text = re.sub(
        r"\b(?:sample|reading|data)\s+(?:(?:on|from)\s+)?(?:is\s+)?(?:currently\s+)?ready to (?:read|collect)\b",
        "data ready",
        text,
        flags=re.ASCII,
    )
    if re.search(r"\b(?:button|key)\b", text):
        text = re.sub(r"\bheld down\b", "held", text)
        text = re.sub(r"\bam holding the (button|key) down\b", r"holding the \1", text)
    text = re.sub(r"\b(?:sample|reading|data) readiness\b", "data ready", text)
    text = re.sub(r"\b(plays? (?:a )?)plain (?=(?:tone|note|beep|sound|tune)\b)", r"\1simple ", text)
    # Only a pair of explicit modes licenses treating a choice as a
    # configuration. Keep ordinary alternatives out of the action parser.
    if re.search(r"\bcontinuous\b", text) and re.search(r"\bsingle\b", text):
        text = re.sub(r"\b(?:choose|select)(?: between)?\b", "select", text)
        text = re.sub(r"\bor (?=(?:single|continuous)\b)", "", text)
    if raw_samples(text):
        text = re.sub(r"\bsamples\b", "data", text)
    text = re.sub(r"\b(?:i['’]d like|i want|i need) to\b", "", text)
    text = re.sub(
        r"\b(?:find out|know|tell(?: me)?|see)\s+(?=how (?:to|i can|i should)\b|"
        r"(?:what|which) (?:method|function|api|call)\b)",
        "",
        text,
    )
    text = re.sub(r"\b(?:via|through) (?:an? |the )?api\b", "", text)
    text = re.sub(r"(?<=[.!?])\s*where\s+(?:do i )?start[?!.]?\s*$", "", text)
    text = re.sub(r"\bgetter (?=(?:gives|returns|gets|reads|retrieves)\b)", "method ", text)
    text = re.sub(r"\bsetter (?=(?:sets|changes|updates|writes)\b)", "method ", text)
    text = re.sub(r"\brecolou?r\b", "set color", text)
    if re.search(r"\b(?:entire|whole|all)\b", text) and re.search(r"\bcolou?r\b", text):
        text = re.sub(r"\bpaint\b", "fill", text)
    text = re.sub(r"\bestimate\b", "get estimate", text)
    # Keep a request for a new state separate from reading it back.
    text = re.sub(r"\bi (?:want|need) (?:the )?(\w+) (on|off)(?=[.?!]|$)", r"switch \1 \2", text)
    text = re.sub(r"\bgive (?!me\b|us\b)([\w ]{1,72}) a (?:new|different) value\b", r"change \1", text)
    text = re.sub(r"\bgive (?!me\b|us\b)(?:the )?(\w+) a (?:new|different) (\w+)", r"set \1 \2", text)
    text = re.sub(r"\bput (?:the )?(\w+) to sleep\b", r"sleep \1", text)
    text = re.sub(r"\bshut down\b", "stop", text)
    text = re.sub(r"\bthe proper way to\b", "", text)
    text = re.sub(r"\bget back (the|a)\b", r"get \1", text)
    text = re.sub(r"\ba few (?=\w+s\b)", "several ", text)
    text = _BATCH.sub(r"\1multiple ", text)
    text = re.sub(
        r"\b(method|function|call|routine|api) registers\b(?=[^,.?]{0,24}\b(?:callback|handler)\b)",
        r"\1 sets",
        text,
    )
    text = (
        re.sub(r"\b(?:is|are) down\b", "is pressed", text) if re.search(r"\bbuttons?\b", text) else text
    )
    text = re.sub(r"\bis there (?:an? )?(?:(?:way|method|function|call|api) (?:to|that) )?", "", text)
    # A request to make the named class act must still reproduce the
    # complete verb from both a declaration and its opening sentence.
    text = re.sub(r"^\s*make\s+([a-z]{4,30})[?!.]?\s*$", r"which method lets me \1", text)
    text = re.sub(r"\bwhat\s+(?:(?:do|can) i )?call to\b", "which function lets me", text)
    text = re.sub(r"\b(?:look up|find out|checking)\b", "retrieve", text)
    text = re.sub(r"(?<=[a-z])['’]s\b", "", text)
    text = re.sub(r"\b(?:what|which) (?:command|routine)\b", "which method", text)
    text = _EN_LEVEL.sub("set", text)
    return _EN_CONTROL.sub("set", text)


def _english_need(text):
    if _EN_REJECT.search(text):
        return None
    text = _english_operation(text)
    text, counts = re.subn(r"\bhow many\b", "count", text)
    if counts:
        text = re.sub(r"\b(?:is|are) there\b", "", text)
    text = _NUMBER_OF.sub("count", text)
    text = re.sub(r"\bstop subscribing\b", "unsubscribe", text)
    # "is the output off" and "check whether the output is off" are
    # state questions. Keep the bit, not the preposition in "read X on Y".
    text = re.sub(
        r"\b(?:is|are) (?:currently |still )?(?:(?:switched|turned) )?(on|off)\b"
        r"(?=\s*(?:[?!.]|$|(?:on|for|with)\b))",
        lambda match: "is enabled" if match[1] == "on" else "is disabled",
        text,
    )
    literal = verbatim_action(text)
    if literal:
        text = re.sub(r"\binto\b", "to", text)
    phrase = _phrase(text, literal)
    text = _CURRENT_ADJECTIVE.sub(_current_adjective, text)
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
    if literal:
        if literal not in tokens:
            return None
        verb = literal
        tokens.remove(verb)
    elif state:
        if verbs and verbs[0][1] == "get":
            del tokens[verbs[0][0]]
        verb = "get"
    elif ("callback" in tokens or "handler" in tokens) and not (
        verbs and verbs[0][1] in {"get", "poll"}
    ):
        if set(tokens) & {"delete", "remove", "unregister", "detach", "cancel"}:
            return None
        verb = "callback"
        tokens = [w for w in tokens if w not in {"register", "add"} and _EN_ACT.get(w) != "set"]
    elif verbs:
        index, verb = verbs[0]
        del tokens[index]
        if verb == "draw" and "filled" in tokens:
            verb = "fill"
    elif counts or set(tokens) & {"is", "has", "whether", "are", "does"}:
        verb = "get"
    else:
        return None
    fields = words(" ".join(w for w in tokens if w not in _EN_STOP))
    if "data" in tokens and (
        set(tokens) & {"raw", "ready"} or re.search(r"\bdata (?:to|from|into)\b", text)
    ):
        fields |= {"data"}
    if set(tokens) & {"config", "configuration"}:
        fields |= {"configuration"}
    if state and state[1]:
        fields |= {"enabled" if state[1] == "on" else "disabled"}
    if "button" in fields and "currently" in tokens and "down" in fields:
        fields = (fields - {"down"}) | {"status"}
    return Need(
        verb,
        fields,
        set(),
        not fields,
        phrase,
        _quantities(text, fields),
        verbatim=bool(literal),
        phase=_button_phase(text, fields) if verb == "get" else "",
        simple_save=verb != "save" or not re.search(r"\b(?:just|if|then|only|before|after)\b", text),
    )


def compound_request(text):
    """Do not let a single hardware action satisfy a second operation."""
    return (
        _COMBINED.search(text)
        or _ALTERNATIVE.search(text)
        or re.search(
            r"(?:并且?|之后|然后|后|同时|顺便)(?:怎么|怎样|如何)?(?:返回|清理|清空|重启|写入|设置|读取|保存|触发|发送)",
            text,
        )
    )


def _untranslated_object(text, fields):
    """An incidental match on the device alone cannot prove an unknown field."""
    text = re.sub(r"的读数用(?:什么|哪[个条])(?:方法|函数|接口)\s*[?？。!]*$", "", text)
    if fields:
        # Some of the words may only describe the owner of the property.
        # Only check a wholly untranslated possessive complement here.
        _, separator, text = text.rpartition("的")
        if not separator or _SEGMENT.search(text):
            return ()
    rest = re.sub(r"^\s*麻烦|请问|(?:从|在)哪[儿里]?|一下|[呢吗呀啊](?=[?!.]?$)", " ", text)
    # Some short verb patterns begin inside a question word (么查, 何设).
    # Separate it first, so its first character cannot join a preceding noun.
    rest = re.sub(r"(?:应?该)?(怎么|如何|怎样)", r" \1", rest)
    rest = _DIRECTION.sub(" ", rest)
    rest = _VERBS["get"].sub(" ", _VERBS["set"].sub(" ", rest))
    rest = _SEGMENT.sub(" ", _LEAD.sub(" ", _REQUEST.sub(" ", rest)))
    return tuple(re.findall(r"[\u3400-\u9fff]{2,}", rest.replace("的", " ")))


def _plain_save(text):
    """Do not turn a sequence or an unrecognized destination into a single save."""
    if re.search("只|仅|单独", text):
        return False
    text = _REQUEST.sub(" ", text).strip().removeprefix("我")
    if lead := _LEAD.match(text):
        text = text[lead.end() :]
    rest = _VERBS["save"].sub(" ", text, count=1)
    return not re.search(r"[^\s的把将和与至到用呢吗?。!、]", _SEGMENT.sub(" ", rest))


def _inversion(text):
    """Only an explicit axis or signal inversion, never arithmetic on a reading."""
    if "反" in text:
        item = _REQUEST.sub(" ", text).strip(" ?!.。").removeprefix("我").removesuffix("用")
        if lead := _LEAD.match(item):
            item = item[lead.end() :].strip()
        item = re.sub("^(?:把|将|让|设置)", "", item).strip()
        kind = r"取反|反相|反转"
        if not (m := re.fullmatch(rf"(?:{kind})(.+)|(.+?)(?:{kind})", item)):
            return None
        target = (m[1] or m[2]).strip()
    elif "invert" in text and not _EN_REJECT.search(text):
        phrase = _phrase(text)
        if phrase[:1] != ("invert",):
            return None
        target = " ".join(phrase[1:])
    else:
        return None
    if axis := re.fullmatch(r"([xyz])\s*(?:轴|axis)", target):
        fields = frozenset({axis[1], "axis"})
    elif re.fullmatch(r"(?:输入|输出)(?:极性)?|(?:input|output)(?: polarity)?", target):
        fields = words(target)
    else:
        return None
    return Need("invert", fields, grams(text), False)


def need(text):
    # "Max" adjoining a product is an edition. In the middle of a noun
    # phrase ("the max speed") it can only match a printed maximum.
    text = re.sub(r"(\bthe(?: \w+){0,2} )max(?= \w)", r"\1maximum", text, flags=re.ASCII)
    if re.search(
        r"\b(?:pro|lite|plus|max|mini|adv|v\d+(?:\.\d+)*)\b|版(?!本)|"
        r"(?:新|旧|改进|增强|升级)(?:款|型)|[一二三四五六七八九十0-9]+代(?!码)|未发布|未知",
        text,
        re.ASCII,
    ):
        return None
    if inversion := _inversion(text):
        return inversion
    if not re.search(r"[\u3400-\u9fff]", text):
        return _english_need(text)
    if _NOT_A_READ.search(text):
        return None
    if _SHORT_READ.search(text) or _READ_AS.search(text):
        # Do not turn saving, cancellation or a sequence into a single read.
        # Match standalone conjunctions, not a part of a known field name.
        if re.search(
            r"取消|保存|存入|然后|之后|随后|再|顺便|顺带|同时|以及|后(?:写|设|改|调|清)", text
        ) or re.search("[和并与]", _SEGMENT.sub("", text)):
            return None
        text = _SHORT_READ.sub(lambda m: (m["lead"] or "") + "获取", text)
        # Here the ordinal qualifies the item, rather than asking to advance.
        text = _READ_AS.sub(r"\1读取为", text)
    if _VERBS["remove"].search(text):
        text = re.sub(r"不(?:想)?要了", "", text)
    if (
        _COMBINED.search(text)
        or _ALTERNATIVE.search(text)
        or _DENIED_EFFECT.search(text)
        or not asked(text)
    ):
        return None
    # In "想知道怎么设置", 知道 introduces a question about the setter.
    # Keep it in "想知道当前设置" where 设置 names the object to be read.
    text = _QUESTION_PREFIX.sub("", text)
    # "How do I write the code" is a wrapper, not a request to call write().
    text = re.sub(r"(?:代码)?(?:怎么|如何)写(?=[?。!]|$)", "怎么做", text)
    text = re.sub(r"(哪条|哪个|什么)命令(?!字|码|编号|号|的)", r"\1方法", text)
    # A yes/no question is not a negated operation. Leave any separate
    # negation and the full property phrase for the usual evidence checks.
    text = re.sub(r"(?:能不能|可不可以)(?=读取|获取|设置|写入|检查|判断|确认|开始|停止)", "可以", text)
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
    # A qualifier alone cannot name the thing being counted or metered.
    if fields == {"accumulated"}:
        return None
    if amount := _COUNT_ZH.search(text):
        fields |= {"count"}
        if amount["noun"] in {"行", "列"}:
            fields |= {"row" if amount["noun"] == "行" else "column"}
        verb = verb or "get"
    if axis := re.search(r"(?<![执运进系序并])(行|列)的?(?:宽度|高度|索引)", text):
        fields |= {"row" if axis[1] == "行" else "column"}
    if re.search(r"一个值|一个数值", text):
        fields |= {"value"}
    if re.search(r"(?<![归清非])零(?![偏点])", text):
        fields |= {"zero"}
    if re.search(r"指示灯\s*led|led\s*指示灯", text):
        fields |= {"indicator"}
    quantities = _quantities(text, fields)
    if "配置" in text and (
        verb == "get" or re.search(r"(?:修改|更改|调整|保存|写入).{0,12}配置", text)
    ):
        fields |= {"configuration"}
    if verb == "get" and re.search(r"(?:配|配置|设定|设置)的.{0,20}参数", text):
        fields = fields - {"parameter"} | {"configuration"}
    # As a second operation ("clear and reset"), reset requires its
    # own evidence. The primary reset command already checks that verb.
    if verb == "reset":
        fields -= {"reset"}
    if verb == "hide" and re.search(r"显示(?:与|和|或)隐藏", text):
        fields |= {"visible"}
    if re.search(r"控制.{1,10}开关(?:[?,。]|$)", text) and fields - {"switch"}:
        fields = fields - {"switch"} | {"status"}
    if "转速" in text and "motor" in fields and not re.search(r"rpm|每分|转/分", text):
        fields = fields - {"rpm"} | {"speed"}
    if re.search(r"(?:写入|读取|读出|写|读)数据", text) and re.search(r"从|向|到|往", text):
        fields |= {"data"}
    if not fields and re.search("当前值|数值|的值|取值", text):
        fields = frozenset({"value"})
    if not fields and re.search("多少度(?!电)", text):
        fields = frozenset({"degree"})
    if _LATENCY.search(text):
        fields |= {"duration"}
    if "button" in fields and "释放" in text:
        fields |= {"released"}
    if "ready" in fields and "数据" in text:
        fields |= {"data"}
    if "按钮" not in text and re.search("指定键|某个键", text):
        fields |= {"key"}
    if re.search(r"按着.{0,2}(?:没(?:有)?松开|不放)", text):
        fields = (fields - {"pressed", "released", "status"}) | {"holding"}
    elif "button" in fields and re.search(
        r"(?<!有)(?:没(?:有)?|未|不是)(?:被)?(?:按下|松开|释放|单击|双击)", text
    ):
        return None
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
    contextual = False
    if not fields and verb:
        rest = _REQUEST.sub("", _VERBS[verb].sub("", text))
        bare = not re.sub(r"请问|数据|设备|一下|这个|它|的|能|要|里|在|了|呢|吗|[\s?。，]", "", rest)
        contextual = bool(
            re.search(
                rf"(?:[,，]\s*(?:接下来|现在|然后)?)(?:怎么|如何|怎样)(?:{_VERBS[verb].pattern})(?:一下)?[?。!]*\s*$",
                text,
            )
            and not re.search(r"如果|必须|没|不能|才|条件|版本|之前|之后|时候|除了|仅|只", text)
        )
    untranslated = _untranslated_object(text, fields) if verb in {"get", "set"} and not bare else ()
    return Need(
        verb,
        fields,
        grams(text),
        bare,
        quantities=quantities,
        contextual=contextual,
        untranslated=untranslated,
        phase=_button_phase(text, fields) if verb == "get" else "",
        simple_save=verb != "save" or _plain_save(text),
    )


def _forms(wanted, printed, prose=""):
    """Accept a changed grammatical form only when the matching word is present."""
    for word in wanted - printed:
        for end, other in (
            ("ibility", "ible"),
            ("ability", "able"),
            ("ated", "ation"),
        ):
            if (
                word.endswith(end)
                and len(word) - len(end) >= 3
                and word[: -len(end)] + other in printed
                and (end != "ated" or re.search(r"(?i)\bbased on\b|根据|基于|经过", prose))
            ):
                printed |= {word}
    return printed


def _same_object(need, prose):
    # Use an ordered English phrase only to rank otherwise supported
    # declarations. Naming a register to write is different from naming
    # a device to write to, even when both mention the same bus.
    if len(need.phrase) < 3 or _EN_ACT.get(need.phrase[0]) != need.verb:
        return False
    first = re.split(r"[.\n]", prose, maxsplit=1)[0].casefold()
    parts = _phrase(first)
    return (
        len(parts) == len(need.phrase)
        and _EN_ACT.get(parts[0]) == need.verb
        and parts[1:] == need.phrase[1:]
    )


def _stated_action(need, leaf, prose):
    # A new, previously unknown verb must appear independently in the
    # identifier and as the first word in its own authorized explanation.
    parts = name_parts(leaf)
    if not parts or not (first := re.match(r"([A-Za-z]+)\b", prose, re.ASCII)):
        return False
    if not need.fields and (len(parts) != 1 or need.phrase != (need.verb,)):
        return False
    root = parts[0]
    forms = {root, root + ("es" if root.endswith(("s", "sh", "ch", "x", "z")) else "s")}
    if (
        need.verb not in forms
        or first[1].lower() not in forms
        or not need.phrase
        or need.phrase[0] != need.verb
    ):
        return False
    # Preserve operand order and transfer direction, even if there is
    # only one candidate. 'X from Y' must not satisfy 'Y from X'.
    sentence = re.split(r"[.\n]", prose, maxsplit=1)[0].casefold()
    sentence = re.sub(r"\binto\b", "to", sentence)
    evidence = iter(_phrase(_NUMBER_OF.sub("count", sentence), verbatim=True)[1:])
    return all(word in evidence for word in need.phrase[1:])


_MODE_OPTIONS = re.compile(
    r"\b(?:single|continuous) ([a-z]+)\s*(?:/| or (?:\d+ for )?)(?:single|continuous) \1\b|"
    r"(?:单次|连续)([\u3400-\u9fff]{1,8})(?:/|或)(?:单次|连续)\2",
    re.ASCII,
)


def _described_action(need, command, prose):
    """A noun-like name may state its operation only in its own opening sentence."""
    if not need.verb or not need.fields or not prose:
        return False
    sentence = re.split(r"[。\n]|\.\s", prose.casefold(), maxsplit=1)[0]
    first = re.match(r"[a-z]+\b", sentence)
    role = first and _EN_ACT.get(first[0])
    if role == need.verb:
        if not command or (need.verb == "poll" and command == "detect"):
            return need.fields <= words(sentence)
        # "Start receiving ..." explicitly describes both operations.
        if need.verb == "start" and command in need.fields:
            return True
        if need.verb == "stop" and command == "deinit":
            return "release" in need.fields and "release" in words(sentence)
    if need.verb == "select" and command == "set" and {"single", "continuous"} <= need.fields:
        pair = _MODE_OPTIONS.search(sentence)
        return bool(
            pair
            and (role == "set" or sentence.startswith(("配置", "设置")))
            and "mode" in words(sentence)
            and need.fields - {"mode"} <= words(pair[0])
            and not re.search(r"\b(?:not|cannot|without|never|except|disable)\b|不|除外|禁用", sentence)
        )
    if command == role == "set":
        if need.verb == "hide":
            return bool(re.search(r"\b(?:visibility|visible)\b", sentence))
        if need.verb == "select" and need.phrase and need.phrase[0] in {"pick", "picks"}:
            return need.fields <= words(sentence)
    return False


_PIXEL_FORMAT = re.compile(r"(?:rgb|bgr)[0-9]{3}")


def score(need, leaf, prose, owner, intro="", annotation=""):
    """A declaration and its own prose must support the whole operation."""
    if need.untranslated:
        literal = prose.replace("的", "")
        if any(noun not in literal for noun in need.untranslated):
            return None
    if need.verbatim:
        if not _stated_action(need, leaf, prose):
            return None
        command = need.verb
    else:
        command = _command(leaf, prose)
    binary_setting = (
        command == "set"
        and need.verb in {"enable", "disable"}
        and re.search(r"(?i)enable or disable|set whether|启用或禁用|设置是否", prose)
    )
    # Do not assume that an on/off action selects a particular logic
    # level. Only the explicit wording of this declaration can prove it.
    level = (
        need.verb == "set"
        and command in {"enable", "disable"}
        and len(direction := need.fields & {"high", "low"}) == 1
        and re.match(r"(?i)^(?:sets?\b|将|设置)", prose)
        and "level" in (states := words(prose))
        and states & {"high", "low"} == direction
    )
    destination = (
        need.verb == "select"
        and command == "load"
        and len(need.fields) > 1
        and re.search(r"(?i)\bas (?:the )?(?:active|current)\b|作为(?:活动|当前)", prose)
    )
    if need.verb == "invert":
        # A read/write flag still answers read requests. Only an explicit
        # write in its own prose can also supply the inversion operation.
        if leaf == "invert" and re.match(
            r"^(?:(?:read|get) or set\b[^.]{1,48}\binvert\b|读取或设置[^。]{1,48}反相)",
            fold(prose),
            re.ASCII,
        ):
            command = "invert"
        if command != "invert":
            return None
    described = need.verb and need.verb != command and _described_action(need, command, prose)
    if need.verb and need.verb != command and not (binary_setting or level or destination or described):
        return None
    effects = (need.fields | {need.verb}) & {"reset", "preserve"}
    if effects and any(effects & words(m[0]) for m in _DENIED_EFFECT.finditer(prose.casefold())):
        return None
    printed = _forms(need.fields, words_in_name(leaf))
    # "the current mode" says nothing about electrical current.
    explanation = words(_CURRENT_ADJECTIVE.sub(_current_adjective, prose))
    if need.phase:
        # A click may mention both pressing and releasing. The same
        # description must not turn it into either individual transition.
        prefix = name_parts(leaf)[0]
        if need.phase == "event":
            if (
                prefix == "is"
                or _PRESS_STATE.search(fold(prose))
                or not (prefix == "was" or "event" in printed | explanation)
            ):
                return None
        elif (
            prefix == "was"
            or _PRESS_EVENT.search(fold(prose))
            or not (prefix == "is" or "status" in printed | explanation)
        ):
            return None
    nested_save = command == "save" and _SPLIT.split(leaf, maxsplit=1)[0].casefold() == "set"
    if (command == "invert" or nested_save) and re.search(
        r"\b(?:no|not|never|without|except|instead|unless|cannot)\b|不|无法|除外|例外",
        fold(prose),
        re.ASCII,
    ):
        return None
    if command == "invert":
        directions = {"x", "y", "z", "input", "output"}
        required = need.fields & directions
        if required != explanation & directions or (printed & directions) - required:
            return None
    if nested_save:
        # Saving a calibration coefficient is not saving a measurement.
        target = printed - {"set", "save"}
        if not need.simple_save or not target or not target <= need.fields & explanation:
            return None
        # Avoid implying that a combined save affects only one channel.
        if (need.fields & _QUANTITIES or "current" in need.phrase) and (
            explanation & _QUANTITIES
        ) - need.fields:
            return None
    if annotation:
        explanation |= words(_CURRENT_ADJECTIVE.sub(_current_adjective, annotation))
    explanation = _forms(need.fields, explanation, prose)
    # Usually filler, these can be the requested object themselves. Do not
    # substitute setting up an interface for writing data through it.
    if need.fields & _COMMON:
        for field, pattern in (
            ("data", r"\bdata\b|数据"),
            ("configuration", r"\bconfig(?:uration)?\b|配置"),
        ):
            if field in need.fields:
                if re.search(pattern, _SPLIT.sub(" ", leaf).casefold(), re.ASCII):
                    printed |= {field}
                if re.search(pattern, prose.casefold(), re.ASCII):
                    explanation |= {field}
    if need.fields & {"enabled", "disabled"}:
        if re.search(
            r"(?i)\bnot (?:enabled|disabled)\b|(?<!有)(?:未|没有)(?:启用|开启|禁用|关闭)", prose
        ):
            return None
        for state, pattern in (("enabled", "已?启用|开启|打开"), ("disabled", "关闭|禁用")):
            if re.search(pattern, prose):
                explanation |= {state}
        if (
            command == "get"
            and "status" in printed
            and not (printed | explanation) & {"enable", "disable", "enabled", "disabled"}
            and re.search(
                r"\b(?:bool(?:ean)?|true|false)\b|布尔", prose + " " + annotation, re.IGNORECASE
            )
        ):
            explanation |= need.fields & {"enabled", "disabled"}
        if command == "get":
            explanation |= {v + "d" for v in printed & {"enable", "disable"}}
    if "degree" in need.fields and re.search(r"(?i)°|摄氏|华氏|\b(?:celsius|fahrenheit)\b", prose):
        explanation |= {"degree"}
    subject = words_in_name(owner)
    qualifiers = printed - {"get", "read", "check", "is", "has", "set", "write", need.verb} - subject
    # The pin carrying a ready signal and the number of ready events do
    # not establish whether there is currently data available to read.
    if {"data", "ready"} <= need.fields and (
        qualifiers - need.fields - {"flag", "status", "value", "sensor"}
        or re.search(r"\bnot (?:yet )?ready\b|(?:未|没(?:有)?)(?:准备好|就绪)", fold(prose), re.ASCII)
    ):
        return None
    # A color sensor's package temperature is not its color temperature.
    if "temperature" in need.fields:
        if "color" in printed and "color" not in need.fields:
            return None
        if "color" in need.fields and not (
            {"color", "temperature"} <= printed
            or re.search(r"色温|颜色温度|\bcolou?r temperature\b", fold(prose), re.ASCII)
        ):
            return None
    layouts = {s for s in need.fields if _PIXEL_FORMAT.fullmatch(s)}
    if layouts and (
        {s for s in printed | explanation if _PIXEL_FORMAT.fullmatch(s)} != layouts
        or re.search(r"\b(?:not|without|except|instead of)\b|并非|不是", fold(prose), re.ASCII)
    ):
        return None
    # A dimension of a subpart (e.g. a border) cannot prove a request
    # about the entire object, even if both descriptions use the same words.
    if (
        command in {"get", "set"}
        and need.fields & printed & {"width", "height"}
        and qualifiers - need.fields - {"style"} - set(name_parts(owner)[-1:])
    ):
        return None
    # Do not silently switch to a command dedicated to a group of outputs.
    if command == need.verb == "set" and need.fields & _QUANTITIES:
        if (
            (qualifiers & {"all", "multiple", "two"})
            - need.fields
            - {quantifier for quantifier, _ in need.quantities}
        ):
            return None
        # Setting a sampling rate, mode or calibration that mentions a
        # measurement cannot establish a setter for that measurement.
        if need.fields <= _QUANTITIES:
            parts = _SPLIT.split(leaf)
            end = -2 if len(parts) > 1 and words_in_name(parts[-1]) & {"value", "mv", "ma"} else -1
            if not need.fields <= words_in_name(parts[end]):
                return None
    # A threshold or calibration coefficient is distinct from the underlying
    # quantity in both directions. Require the setting to have been requested.
    if (command == "get" or command == need.verb == "set") and need.fields & _QUANTITIES:
        settings = qualifiers & _SETTINGS
        if re.match(
            r"(?i)^(?:(?:get|read|return)s? (?:the )?|获取|读取|返回)(?:max(?:imum)?\b|min(?:imum)?\b|(?:允许的)?最[大小])",
            prose,
        ):
            settings |= explanation & {"maximum", "minimum"}
        if settings - need.fields:
            return None
    # A bare request for electric current cannot be answered by the
    # "current <other property>" convention in identifiers either.
    if "current" in need.fields and "current" in printed:
        if "当前" in prose and "current" not in explanation:
            return None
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
    if need.quantities:
        name = _SPLIT.sub(" ", leaf).casefold()
        first = re.split(r"[。\n]|\.\s", prose, maxsplit=1)[0]
        # "Read a specified number of bytes" supports a variable batch.
        # A command returning only a count cannot satisfy that request.
        scoped = _BATCH.sub(r"\1multiple ", first.casefold())
        evidence = _quantities(f"{name}\n{scoped}\n{annotation.casefold()}", need.fields)
        # An indefinite article can accompany a singular identifier.
        # Do not infer an explicit "single" or "all" operation this way.
        for marker, noun in need.quantities - evidence:
            addressed = noun in name.split() and re.search(
                rf"\bthe {re.escape(noun)} at (?:the )?specified (?:coordinates?|position|address)\b",
                first,
                re.ASCII | re.IGNORECASE,
            )
            if (
                marker != "single"
                or ("single" in need.fields and not addressed)
                or (
                    noun not in name.split()
                    and not re.search(rf"\ban? {re.escape(noun)}\b", first, re.ASCII | re.IGNORECASE)
                )
                or any(n == noun or m == marker for m, n in evidence)
            ):
                return None
        missing -= {marker for marker, _ in need.quantities}
    if missing == {"count"} and need.fields & {"increment", "rotate"} and "value" in supported:
        missing = frozenset()
    if missing and not (
        missing <= {"encoder", "button", "motor", "channel", "sensor", "distance", "converter"}
        and missing <= words(intro)
        and need.fields & printed
    ):
        return None
    matches = need.fields & printed
    pairs = need.pairs & grams(prose)
    # An address alone does not establish what the user intends to
    # read or write on that channel. Require an explicit property or
    # a shared description instead of guessing the channel's function.
    if (
        command in {"get", "set"}
        and need.fields
        and need.fields <= {"channel", "pin", "port"}
        and qualifiers - need.fields
        and len(pairs) < 2
    ):
        return None
    # A short action embedded in conversational context must be
    # corroborated in both the identifier and its own description.
    if (
        not need.fields
        and not pairs
        and not need.bare
        and (
            not need.contextual
            or need.verb in {"get", "set", "enable", "disable"}
            or qualifiers
            or need.verb not in printed & explanation
        )
    ):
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
    if not need.verb and not need.fields and len(pairs) < 2:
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
    # Prefer a complete declared field to a specialized variant with extra
    # qualifiers, even when its prose happens to spell the same words better.
    literal = bool(need.phrase and tuple(name_parts(leaf)) == need.phrase)
    return (
        not (binary_setting or described),
        bool(literal and prose),
        not annotation,
        _same_object(need, prose),
        literal,
        max(0, len(pairs) - 1),
        len(matches),
        bool(qualifiers and qualifiers <= need.fields <= printed and _command(leaf, "")),
        bool(need.fields and need.fields <= explanation),
        bool(qualifiers and qualifiers <= need.fields),
        -len(extra_format),
        len(pairs),
        len(need.fields & explanation),
    )
