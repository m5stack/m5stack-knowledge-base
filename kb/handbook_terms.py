"""Recognise engineering processes, review constraints and terms used in test questions."""

from __future__ import annotations

import re
from functools import lru_cache

from . import handbook_quantities as measures
from .center import HANDBOOK
from .handbook_intent import device_question, measurement, other_task
from .parsers_facts import fold

# This high-precision first pass runs before file routing. An individual device
# specification, API usage or printed datasheet page is a separate question.
_PRIVATE = re.compile(
    r"嵌软|嵌入式(?:软件|开发)|内置固件|出厂固件|产线|产测|厂测|物料验证|样品验证|"
    r"料件验证|测试(?:固件|规范|标准|要求|用例|报告|项|条件|方法|流程|案例)|"
    r"规范|约束|达标|验收|合格|判定标准|判据|审核状态|重点(?:项|用例|测试|标准)|非重点|已确认|待核对|待确认|"
    r"\b(?:embedded[-_ ](?:software|team|handbook)|acceptance|test (?:criteria|cases?|standards?|plans?)|"
    r"factory test|production test|chip catalog)\b",
    re.IGNORECASE | re.ASCII,
)
_EXPLICIT = re.compile(
    r"嵌软|嵌入式(?:开发|软件)|\bembedded[-_ ](?:handbook|software|team)\b", re.IGNORECASE | re.ASCII
)
_REPO_FLOW = re.compile(
    r"\buiflow(?:2)?\b.{0,24}(?:适配|主仓库|合并请求|拉取请求|分支|\b(?:pr|mr|ci)\b)",
    re.IGNORECASE | re.ASCII,
)
_FLOW = re.compile(
    r"(?:软件|测试|产品).{0,12}(?:配合|协助|支持).{0,8}(?:认证|送检)|"
    r"(?:认证|送检).{0,10}(?:软件|测试|固件|配合)|"
    r"\b(?:built[- ]?in firmware|release checklist|firmware release|release procedure)\b|"
    r"内置固件|出厂固件|产线|产测|厂测|量产测试|物料验证|样品验证|测试支持|"
    r"生产测试|测试需求|生产固件|(?:烧录|测试|软件)报告|交接|邮件|日报|周报|"
    r"\bmis\b|(?:上|本|这)周工作.{0,12}(?:汇总|上报|提交)|"
    r"内置(?:控制器|程序|微控制器)|(?:模块|板载).{0,12}(?:小\s*mcu|转协议)|"
    r"(?:内部测试包|(?:内部|出厂|测试|生产).{0,10}(?:\.?bin\b|包名|命名))|"
    r"\bbin\b.{0,12}(?:命名|文件名|开头|前缀|后缀)|"
    r"(?:样品|样板).{0,20}(?:验证|测试|测完|改.{0,4}版|再测|复测)|"
    r"(?:工位|生产).{0,8}(?:屏幕|界面|配色)|"
    r"合并前|(?:库|样例|固件).{0,12}(?:发布|提测|开发|交付|官方索引)|适配.{0,16}(?:文档|示例|流程)|开发规范|"
    r"复盘|换料|换库|(?:之前|以前|教训).{0,24}经验|(?:平台|platformio|esp[- ]?idf).{0,10}(?:工程|编译命令)|"
    r"\bincoming (?:\S+ ){0,5}materials?\b|"
    r"(?:工程|工具链).{0,5}(?:配置|版本|固定)|\b(?:production test|factory (?:firmware|test)|handoff)\b",
    re.IGNORECASE | re.ASCII,
)
_CHIP = re.compile(
    r"(?:器件|芯片|触摸|墨水屏|音频|显示)方案|方案(?:库|表|目录|注记|选型)|"
    r"(?:控制器|驱动芯片).{0,10}(?:叫什[么麼]|型号|选型|手册)|"
    r"芯片(?:分类|表|类型|目录|库|手册|清单|接口|选型|与?方案|属于哪类)|"
    r"(?:查|列出).{0,24}芯片.{0,9}(?:接口|手册|类别|总线|型号)|"
    r"\b[a-z]{1,10}\d+[a-z0-9]*\b.{0,6}(?:通信口|通讯口|芯片接口)|"
    r"\bchip (?:catalog|list|table|category|interface)\b",
    re.IGNORECASE | re.ASCII,
)
_PORT = re.compile(
    r"(?:接口|总线|通信方式|通讯方式|通信类型|通讯类型|属于哪类|哪类方案|\b(?:interface|bus type)\b)",
    re.IGNORECASE | re.ASCII,
)
_CHECK = re.compile(
    r"核查|核验|检验|查验|抽验|检定|检测要求|检测方法|检测标准|"
    r"测试|怎么测|怎么检|怎么验|如何验|验证|验收|判定|合格|测哪些|测什么|检查项|复测|验什么|"
    r"\b(?:test(?:s|ing)?|verify|verification|validate|acceptance|pass criteria)\b",
    re.IGNORECASE | re.ASCII,
)
_HINT = re.compile(
    r"怎么判|要检查|怎么确认|怎么保证|测距精度|拒真率|认假率|阻抗匹配|热插拔|"
    r"跌落|抗干扰|通断|安装扭力|装配兼容|带载|驻波比|抽检|"
    r"(?:platformio|esp[- ]?idf).{0,12}(?:构建|工程|版本控制|工具链)|"
    r"\b(?:requirements?|criterion|criteria|test cases?|pass|check|ensure|during a|after a|what should|how should)\b",
    re.IGNORECASE | re.ASCII,
)
_SOURCE = re.compile(
    r"原始资料|资料来源|源站快照|原文快照|公共\s*memo|待确认项|资料快照|资料迁移|收录情况|使用哪个工具|工具包|技能目录|参考快照|整机功耗测试工具",
    re.IGNORECASE,
)
_TOOL = re.compile(
    r"(?:功耗|va[ _-]?meter).{0,36}(?:工具|skill|采样报告)|(?:工具|skill).{0,24}(?:功耗|va[ _-]?meter)|"
    r"功耗.{0,20}(?:台架|测试计划|测量|证据|汇总|采样|采集|偏差|参照|曲线|稳定段|批量|多轮|报告|优化前后|异常)|"
    r"(?:台架|单项|复算|汇总|测量边界).{0,12}功耗|"
    r"va[ _-]?meter.{0,20}(?:空载|校准|量程|分辨率|采样|负载电压)|"
    r"关机.{0,18}倒灌|(?:微安|小电流).{0,16}(?:usb|控制台)|(?:唤醒|纯睡眠).{0,14}(?:窗口|睡眠段)",
    re.IGNORECASE,
)
_OTHER = re.compile(
    r"(?a:\b(?:uiflow\s*2|micropython|mcp)\b)|(?:管理|申请).{0,10}(?:密钥|key)|知识库(?:服务|的)|"
    r"[a-z]\w*\.[a-z][a-z0-9_]*\(|\bapi\s*(?:声明|调用|用法)|\b(?:datasheet|pdf)\b.{0,10}(?:第|page)\s*\d",
    re.IGNORECASE | re.ASCII,
)


def private(q):
    return _explicit(q) or measurement(q)


def _explicit(q):
    return bool(
        _PRIVATE.search(q)
        or _FLOW.search(q)
        or _REPO_FLOW.search(q)
        or _CHIP.search(q)
        or _TOOL.search(q)
    )


_FIRMWARE_FEATURE = re.compile(
    r"(?:内置|出厂)固件\s*(?:是否|能否|能不能|可以|可不可以|有无|有没有)?\s*(?:支持|提供|实现|具备)"
)


def _feature_question(q):
    """A preinstalled feature is not a release procedure. Keep both local."""
    if not (feature := _FIRMWARE_FEATURE.search(q)):
        return False
    # Only discount the word describing installation. Other signals, such
    # as firmware delivery, certification or testing, still take precedence.
    rest = q[: feature.start()] + q[feature.start() + 2 :]
    return not (
        private(rest) or _CHECK.search(rest) or _HINT.search(rest) or re.search("认证|送检", rest)
    )


_WIRE_FIELD = re.compile(
    r"(?:串口|数据|应答|响应|返回|回复|接收|发送|协议|上报|指令)(?:数据)?(?:包|帧)|"
    r"波特率|(?:切换|切回|切成).{0,16}(?:串口|蓝牙|键盘|模式|\b(?:i2c|uart|spi)\b)|"
    r"指令.{0,10}参数|命令.{0,10}格式|寄存器|字节|回包|帧头|帧尾|返回码|指令码|0x[\da-f]+|at\+|"
    r"\b(?:packet|payload|frame|byte|register|opcode)\b",
    re.IGNORECASE | re.ASCII,
)


def _visible_packet(store, db, allowed, body):
    # Phrases like “怎么判断” and “check” can describe decoding a packet.
    # Only a specific visible protocol can take precedence over this weak cue.
    from . import media, protocol_context, protocol_identity
    from .files import by_collection
    from .retrieval import ready

    if (
        media.PROTOCOLS not in allowed
        or body.include_history
        or not _WIRE_FIELD.search(body.q)
        or re.search(
            r"测试|抽检|怎么测|检查项|复测|\btest(?:s|ing)?\b", body.q, re.IGNORECASE | re.ASCII
        )
        or not protocol_context.possible(body.q)
    ):
        return False
    pages = by_collection(store, db, [media.PROTOCOLS], indexed=True)
    current = [p for p in pages if ready(p)]
    if protocol_context.subject(current, body.q) is not None:
        return True
    # An explicit command format can be handled by a table lookup instead
    # of a passage. Still require an unambiguous visible device and bus.
    return bool(
        re.search(r"(?:指令|命令).{0,8}(?:参数|格式)", body.q)
        and protocol_identity.resolve(current, body.q) is not None
    )


def _visible_pdf_page(store, db, allowed, body):
    """A chip interface or a test command can be the text sought on a PDF page."""
    from . import media, pdf_query
    from .catalog import filter_assets, named_pdf
    from .files import by_collection
    from .retrieval import ready

    if not media.page_request(body.q):
        return False
    q, _ = pdf_query.quoted(body.q)
    if ".pdf" in q.casefold():
        sources = sorted(set(allowed) - {HANDBOOK, "daily-reports"})
        return bool(named_pdf(by_collection(store, db, sources, indexed=True), q))
    sources = sorted(set(allowed) & {media.PDFS, media.MANUALS, media.DRAWINGS})
    if not sources or private(q.replace("芯片手册", "手册")):
        return False
    # A manual can name a part only in its filename. Use the same document
    # binding as page_hits, without treating a handbook alias as a PDF owner.
    visible = by_collection(store, db, sources, indexed=True)
    rows = filter_assets(visible, {}, body.include_history)
    matches, _, _ = media.pdf_candidates([a for a in rows if ready(a)], q)
    return bool(matches)


def preferred(store, db, allowed, body):
    """Weak 'check' hints must not displace an authorized, named product."""
    if HANDBOOK not in allowed:
        return False
    if len(allowed) == 1 or getattr(body, "criteria", None) is not None:
        return True
    if (
        body.filters.keys() & {"asset_id", "path", "path_in_repo", "filename", "family"}
        and not body.collections
    ):
        from .catalog import filter_assets
        from .files import by_collection

        return bool(filter_assets(by_collection(store, db, [HANDBOOK]), body.filters))
    # A bare interface question is meaningful in either catalog. Resolve an
    # actual authorized component before routing, without guessing from a SKU.
    interface = (
        not body.collections
        and not body.filters
        and _PORT.search(body.q)
        and not (_OTHER.search(body.q) or _CHECK.search(body.q) or _FLOW.search(body.q))
        and re.search(r"[a-zA-Z][a-zA-Z_-]*\d", body.q)
    )
    intent = requested(body)
    if not (intent or interface):
        return False
    if body.collections or body.filters or _EXPLICIT.search(body.q):
        return True
    if _visible_pdf_page(store, db, allowed, body):
        return False
    if interface:
        from .files import by_collection

        text = norm(body.q)
        for a in by_collection(store, db, [HANDBOOK], indexed=True):
            if a.get("role") != "chip" or not a.get("aliases"):
                continue
            if any(
                re.search(r"\d", name) and contains(text, norm(name))
                for name in re.split(r"[/、]", a["aliases"][0])
            ):
                return True
    if not intent:
        return False
    q = body.q
    explicit = _explicit(q) and not _feature_question(q)
    # A request for a visible product attachment or command argument can
    # mention tests, specifications or constraints. Do not infer handbook
    # intent from those words when the named product is authorized.
    if explicit and not device_question(q):
        if re.search("验收|判据|审核|重点|验证|厂测|生产测试|测试标准", q):
            return True
        return not _visible_packet(store, db, allowed, body)
    if _visible_packet(store, db, allowed, body):
        return False
    if "products-docs" not in allowed:
        return True
    from .catalog import names_in_query
    from .files import by_collection

    pages = by_collection(store, db, ["products-docs"], indexed=True)
    return not names_in_query(pages, body.q)


def files_only(allowed, body):
    return HANDBOOK in allowed and (
        len(allowed) == 1
        or _EXPLICIT.search(body.q)
        or body.filters.get("source") == HANDBOOK
        or body.filters.get("repo") == HANDBOOK
    )


def filename(q):
    return bool(re.fullmatch(r"[\w./-]+\.(?:pdf|png|md)", q.strip(), re.IGNORECASE))


def requested(body):
    if getattr(body, "criteria", None) is not None:
        return True
    if body.collections:
        return set(body.collections) == {HANDBOOK}
    if body.filters.get("source") == HANDBOOK or body.filters.get("repo") == HANDBOOK:
        return True
    if body.filters.keys() - {"locale", "family", "role"}:
        return False
    q = body.q
    if _EXPLICIT.search(q):
        return True
    if _REPO_FLOW.search(q):
        return True
    if other_task(q) and not _FLOW.search(q):
        return False
    if _OTHER.search(q) and not ("规范" in q or "适配" in q):
        return False
    if _FLOW.search(q) or _CHIP.search(q) or _TOOL.search(q):
        return True
    if re.search(
        r"实现|跑一下|如何编写|示例代码|教程|仿真器|调用方法|文档中心|检测服务|测试中心|测试服务", q
    ):
        return False
    return bool(
        _CHECK.search(q)
        or _HINT.search(q)
        or measurement(q)
        or re.search(r"规范|约束|哪些标准|的标准|要求(是|有)|重点项|审核状态|产品自测|判据|出货", q)
    )


def direction(q):
    if re.search(r"物料验证|样品验证|料件验证", q):
        return "procedure"
    if measurement(q) and not _TOOL.search(q) and not _REPO_FLOW.search(q):
        return "test"
    if _SOURCE.search(q) or _TOOL.search(q):
        return "reference"
    if _CHIP.search(q) and not re.search(r"产线测|产测|生产测试", q):
        return "chip"
    if _FLOW.search(q) or _REPO_FLOW.search(q):
        return "procedure"
    if _CHECK.search(q):
        return "test"
    return None


# Vocabulary, never answers. Match complete technical names before tokenising.
_PHRASES = (
    (r"样板|样机", "样品"),
    (r"配色|颜色|色彩", "颜色"),
    (r"绿色|绿字", "颜色 绿色"),
    (r"红色|红字", "颜色 红色"),
    (r"开箱(?:体验|演示)?", "开箱 出厂"),
    (r"拔掉主电源|主电源拔掉|移除主电源", "掉电"),
    (r"后备电池|备份电池", "备用 电池"),
    (r"只靠电池|仅靠电池|只用电池|仅用电池|电池单供|电池单独(?:供电)?", "电池独立供电"),
    (r"只靠\s*usb|仅靠\s*usb|只用\s*usb|仅用\s*usb|usb\s*单独供电", "usb 独立供电"),
    (r"出错率|差错率", "错误率"),
    (r"整机输出|主机输出", "输出供电"),
    (r"冷启(?!动)|cold start", "冷启动"),
    (r"热启(?!动)|hot start", "热启动"),
    (r"接近传感器|接近探头", "接近检测"),
    (r"误拒率|被拒(?:了)?|false reject(?:ion)? rate", "拒真率"),
    (r"误识率|误通过率|false accept(?:ance)? rate", "认假率"),
    (r"断路|open circuit", "开路"),
    (r"自己跑过|自行测试|自行验证|self[- ]test", "自测"),
    (r"effective frame rate", "有效帧率"),
    (r"frame rate|fps", "帧率"),
    (r"official", "官方"),
    (r"index", "索引"),
    (r"release|releasing", "发布"),
    (r"configuration", "配置"),
    (r"defaults?", "默认"),
    (r"wi[- ]?fi|wlan|无线局域网", "wifi"),
    (r"usb[- ]?(?:type[- ]?)?c|type[- ]?c", "usbc"),
    (r"usb[- ]?a|type[- ]?a", "usba"),
    (r"m[- ]bus", "mbus"),
    (r"rs[- ]?485", "rs485"),
    (r"sub[- ]?ghz", "subghz"),
    (r"i[²2]c", "i2c"),
    (r"e[- ]?(?:ink|paper)|电子纸|水墨屏", "墨水屏"),
    (r"esp[- ]?idf", "espidf"),
    (r"蓝牙低功耗|低功耗蓝牙|蓝牙|bluetooth(?: low energy)?", "ble"),
    (r"网口|网线|有线网络|ethernet", "以太网"),
    (r"调试串口|串行口|serial port", "串口"),
    (r"蜂窝网络|蜂窝模块|移动通信|cellular", "蜂窝通信"),
    (r"摄像头|相机|camera", "摄像头"),
    (r"触控屏|触摸面板|touch ?screen", "触摸屏"),
    (r"四个角|四角|four corners", "四角"),
    (r"划边|四边|four edges", "四边"),
    (r"coordinates?", "坐标"),
    (r"drift", "漂移"),
    (r"held still|fixed point|fixed", "固定"),
    (r"finger|touch ?point", "触点"),
    (r"touch controls?|触控", "触摸"),
    (r"指示灯|发光二极管|leds?", "led"),
    (r"蜂鸣器|buzzer", "蜂鸣器"),
    (r"扩展存储|micro[- ]?sd|tf[- ]?card|tf\s*卡|sd\s*卡", "tfcard"),
    (r"生产测试|量产测试|产线测试|厂测|产测|production test", "生产测试"),
    (r"incoming materials?|materials?", "物料"),
    (r"换料|替换料", "替换料"),
    (r"更改|变更", "修改"),
    (r"研发", "开发"),
    (r"文件名|命名", "命名"),
    (r"归档|存档", "归档"),
    (r"交接邮件|email|e-mail", "邮件"),
    (r"内建固件|内置程序|built[- ]?in firmware", "内置固件"),
    (r"出厂程序|factory firmware|out[- ]of[- ]box firmware", "出厂固件"),
    (r"startup|power[- ]up", "开机"),
    (r"power[- ]off", "关机"),
    (r"motion[- ]triggered", "移动唤醒"),
    (r"interrupts?", "中断"),
    (r"release(?:d|s)?", "发布"),
    (r"checklists?", "清单"),
    (r"深度休眠|深睡眠?|deep sleep", "深度睡眠"),
    (r"电源按键|电源键|电源按钮", "按键 电源开关"),
    (r"功能键|实体键|物理键", "按键"),
    (r"拨动式|拨码式", "拨动"),
    (r"关断档|断电档", "关断档"),
    (r"一键单击|点一下|短按一下", "单击"),
    (r"连点两下|双击两下|连按两次", "双击"),
    (r"按住不放", "长按"),
    (r"段码屏|段式屏|段式液晶屏", "段式液晶"),
    (r"接触阻值", "接触电阻"),
    (r"端口电源", "端口供电"),
    (r"辅助\s*mcu", "辅助控制器"),
    (r"过压保护|过电压", "过压"),
    (r"反复拆装|重复拆装", "拆装"),
    (r"滑动", "滑移"),
    (r"通用扩展口|通用扩展接口", "通用扩展连接"),
    (r"按钮|按键|buttons?|push ?keys?", "按键"),
    (r"舵机|伺服电机|servo(?: motor)?s?", "舵机"),
    (r"马达|motors?", "电机"),
    (r"红外线|infrared", "红外"),
    (r"温度和湿度|temperature and humidity", "温湿度"),
    (r"光线强度|环境光|照度|ambient light", "光照"),
    (r"人感|人体检测|human presence", "人体感应"),
    (r"没人|没有人", "无人"),
    (r"半小时|half an hour", "30 分钟"),
    (r"hot[- ]?plug|hot[- ]?swap", "热插拔"),
    (r"recovery|recover", "恢复"),
    (r"pins?", "引脚"),
    (r"continuity", "连通性"),
    (r"通信距离|communication range", "通信距离"),
    (r"喇叭|扬声器|speakers?", "扬声器"),
    (r"麦克风|话筒|microphones?", "麦克风"),
    (r"耗电|能耗|power consumption", "功耗"),
    (r"断电|power loss|power failure", "掉电"),
    (r"开机上电|power[- ]?on", "开机"),
    (r"唤起|叫醒|wake[- ]?up|wake", "唤醒"),
    (r"电源输入|input supply|input power", "输入供电"),
    (r"电源输出|output supply|output power", "输出供电"),
    (r"接口类型|通[信讯]口|interface|bus type", "接口"),
    (r"通讯|communication", "通信"),
    (r"访问点|access points?|热点|ap", "热点"),
    (r"外观件|机壳|外壳|enclosure", "外壳"),
    (r"开关量|switches|switch", "开关"),
    (r"万向摇杆|joysticks?", "摇杆"),
    (r"距离传感器|proximity", "接近"),
    (r"麦克风录制|recording", "录音"),
    (r"广播包|advertise|advertisement|advertising|beacons?", "广播"),
    (r"scan(?:s|ned|ning)?", "扫描"),
    (r"throughput|传输速率|数据速率", "吞吐"),
    (r"抗震|shock", "振动"),
    (r"charging|charge", "充电"),
    (r"batter(?:y|ies)", "电池"),
    (r"backup", "备用"),
    (r"long press|press and hold", "长按"),
    (r"short press|单击", "短按"),
    (r"haptic|vibration", "振动"),
    (r"reconnect(?:ion)?|重新连接", "重连"),
    (r"reset", "复位"),
    (r"static|stationary", "静止"),
    (r"voltage", "电压"),
    (r"current", "电流"),
    (r"pressure", "压力"),
    (r"distance|range", "距离"),
    (r"accuracy|准确性", "精度"),
    (r"读取|读出", "读取"),
    (r"flash memory", "flash"),
    (r"signal|signals", "信号"),
    (r"drop(?:ping)?", "跌落"),
    (r"touch", "触摸"),
    (r"跌落高度", "跌落 高度"),
    (r"功率消耗|功耗", "功耗"),
    (r"全窗口|整窗(?:口)?|完整(?:工作)?窗口", "整窗"),
    (r"台架", "台架"),
    (r"验证原因|核实原因|验证假设", "核实原因"),
    (r"可靠度|稳定程度", "稳定性"),
    (r"屏幕显示|display", "显示"),
    (r"images?|附图|插图|示意图", "配图"),
)


# Do not rewrite a fragment inside a different model, e.g. AP inside an IC name.
def _compile():
    # Separate CJK phrases from Latin terms so a model followed directly by
    # Chinese text is still a whole word.
    patterns = []
    initials = set()
    for i, (group, _) in enumerate(_PHRASES):
        variants = []
        for pattern in group.split("|"):
            # A future rule can begin with a class or an optional character.
            initials.add(pattern[0] if pattern[1:2] not in {"?", "*", "{"} else "")
            if pattern[0].isascii():
                pattern = "(?<![a-z0-9])" + pattern + "(?![a-z0-9])"
            variants.append(pattern)
        patterns.append(f"(?P<n{i}>" + "|".join(variants) + ")")
    # A vocabulary hit must start with one of these literals and match the
    # unguarded phrase. Avoid entering every named capture at every character.
    # Keep the original branch order and identifier boundaries for real hits.
    rewrite = "|".join(patterns)
    if not all(c.isalnum() for c in initials):
        return re.compile(rewrite)
    first = "".join(sorted(initials))
    possible = "|".join(group for group, _ in _PHRASES)
    return re.compile(f"(?=[{first}])(?={possible})(?:{rewrite})")


_REWRITE = _compile()
_WORD = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u3400-\u9fff]+")
_FILL = re.compile(
    r"(?:本?公司|企业|内部)(?=内部|规定|规范|要求|标准|约束|流程|文档)|"
    r"嵌软手册|嵌入式开发手册|嵌入式软件手册|"
    r"嵌入式开发|嵌入式软件|嵌软|开发手册|操作规范|规范|验收|标准|约束|测试|判定|判据|合格|"
    r"条件|检查|怎么|如何|什么|有哪些|哪些|需要|要求|通过|查一[下查]|查下|说明|流程|判断|"
    r"只[要看]|只查|已确认|待确认|待核对|重点(?:项)?|确认|重要|验证|检测|"
    r"相关|分类|方法|是否|原站|具体|支持|常用|一下|帮我|麻烦|关于|可以|功能|"
    r"那[个条项]|这[个条项]|这一条|那一条|只接受|不要|排除|有没|哪[个里]|什么样|"
    r"应[该当]|能否|多少|注意|给我|提到|请问|原文|分别|以及|怎么做|如何做|"
    r"的|是|吗|呢|请|查|有|了|和|或|及|与|用|在|按(?=照)|(?<!配)对|来|做|要|里|该|需"
)
_EN_STOP = {
    "where",
    "for",
    "to",
    "how",
    "i",
    "do",
    "it",
    "should",
    "what",
    "does",
    "which",
    "from",
    "can",
    "could",
    "would",
    "must",
    "check",
    "test",
    "tests",
    "testing",
    "requirements",
    "require",
    "requirement",
    "verify",
    "verified",
    "acceptance",
    "specification",
    "standard",
    "standards",
    "is",
    "be",
    "on",
    "are",
    "cases",
    "case",
    "during",
    "after",
    "this",
    "that",
    "and",
    "the",
    "of",
    "an",
    "a",
    "as",
    "with",
    "by",
    "s",
    "we",
    "you",
    "please",
    "any",
    "embedded",
    "software",
    "handbook",
    "criteria",
    "validate",
    "pass",
    "conditions",
    "when",
    "at",
    "in",
    "match",
    "procedure",
    "guide",
}


def _sub(match):
    return " " + _PHRASES[int(match.lastgroup[1:])][1] + " "


@lru_cache(maxsize=4096)
def norm(text):
    value = fold(measures.before_fold(text))
    if re.search(r"platformio|packages|dependencies|versions", value):
        value = re.sub(r"\bpin(?:s|ned|ning)?\b", "固定", value, flags=re.ASCII)
    value = _REWRITE.sub(_sub, value)
    return " ".join(_QUANTITY.sub(r" \1 \2 ", value).split())


_QUANTITY = measures.QUANTITY
_UNITS = measures.UNITS


@lru_cache(maxsize=4096)
def quantities(value):
    return frozenset(map(measures.measure, _QUANTITY.finditer(value)))


@lru_cache(maxsize=4096)
def tokens(normalized):
    terms = set()
    for w in _WORD.findall(_FILL.sub(" ", normalized)):
        if w.isascii():
            if w not in _EN_STOP:
                terms.add(w)
        elif len(w) > 1:
            for n in (2, 3):
                terms.update(w[i : i + n] for i in range(len(w) - n + 1))
    return frozenset(terms)


def contains(text, label):
    if not label or label not in text:
        return False
    if label.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])", text) is not None
    return True
