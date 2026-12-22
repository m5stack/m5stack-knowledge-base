"""Local lookup of approved staff guides. No hard-coded staff names or query cache."""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass

from . import center_search, knowledge, pdf_query
from .parsers_facts import fold
from .portal_index import Hit, Postings

COLLECTION = "internal-docs"

# Generic actions and interface names. Tool and service names always come
# from the caller's visible file metadata or a verified guide passage.
_GROUPS = (
    "安装 部署 install installation setup",
    "配置 设置 接入 config configure configuration",
    "教程 入门 上手 日常 指南 用法 手册 tutorial guide",
    "登录 登陆 login",
    "帐号 账号 账户 account",
    "密钥 令牌 秘钥 key token",
    "更新 维护 升级 update upgrade",
    "维护者 维护人员 管理员 administrator maintainer",
    "启动失败 无法启动 不能启动 启动不了 起不来 打不开",
    "超时 timeout",
    "报错 出错 错误 error errors",
    "左侧 左边 左方",
    "右侧 右边 右方",
    "演示 展示 示例 案例 demo example",
    "文档 文档库 docs documentation document documents",
    "反馈 feedback",
    "记忆 memory",
    "工具 tools tool",
    "技能 skills skill",
    "命令行 终端 cli",
    "桌面 桌面版 桌面端 desktop gui",
    "网页 网页版 网页端 浏览器 web",
    "手机 移动端 mobile",
    "智能体 助手 agents agent",
    "连接 对接 绑定 connect",
    "模型 大模型 llm",
    "ai 人工智能",
    "api 接口",
    "客户端 client",
    "macos mac 苹果电脑 苹果菜单",
    "windows win",
    "android 安卓",
    "图像 图片 配图 image images",
    "视频 video",
    "音频 audio",
    "知识库 knowledgebase m5kb",
    "预约 预订 借用 约一台",
    "向量 嵌入 embedding embeddings",
    "分数 评分 得分 打分",
    "原理图",
    "核验 校验",
    "查不到 找不到 搜不到 目录为空",
    "告警 警告",
    "分享 交接 发给 转交",
    "创建 签发",
    "写入 写权限",
    "代理 proxy",
    "代码 code",
    "插件 extension extensions plugin plugins",
    "抓取 爬取 抓网页",
    "搜索 搜索引擎 检索 search",
    "对话 聊天 问答 chat",
    "培训",
    "课件 幻灯片 slides",
    "联网 上网 online",
    "切换 换成 改成",
    "写作 文案 写文档",
    "翻译 translate translation",
    "编程 编码 写代码",
    "注册 开通 申请",
    "网址 url",
)
_EXPAND = {words[0]: words for words in map(str.split, _GROUPS)}
_SAME = {name: key for key, names in _EXPAND.items() for name in names}
_SORTED = sorted(_SAME, key=lambda x: (-len(x), x))
# Split disjoint alphabets so the regex engine can skip non-matching
# prefixes. Only one pair of word boundaries is needed for ASCII.
_ASCII = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in _SORTED if w.isascii()) + r")\b", re.ASCII
)
_CJK = re.compile("|".join(re.escape(w) for w in _SORTED if not w.isascii()))
_SEP = re.compile(r"[_+.-]+")
_KNOWLEDGE_BASE = re.compile(r"\bknowledge\s+base\b", re.ASCII)
_LOCAL = re.compile(
    r"内网|内部|公司|局域网|同事|员工|文档中心|企业内|团队私有|\b(?:intranet|internal|staff)\b",
    re.ASCII,
)
_CODE_WORKSPACE = re.compile(
    r"代码库|代码仓|仓库索引|编辑器|\b(?:codebase|repository|editor|ide)\b", re.ASCII
)
_PRIVACY = re.compile(r"隐私|保密模式|\bprivacy\b", re.ASCII)
# These checks only disambiguate text from an original-file request. They
# neither select staff material nor require a catalog or a passage lookup.
_DELIVERY = re.compile(
    r"(?:给我|发我|发给我|给一份|提供|索取|列出|取回).{0,32}(?:文件|资料包|附件|图纸|原件|原图|原理图|pdf\b)"
    r"|(?:另外|顺便|同时|还要|再帮我|并|[,;。])\s*(?:请|帮我)?"
    r"(?:下载(?!失败|报错|出错|异常|超时|不了|时|后)|提供|发我)"
    r"|\b(?:send|give|fetch|supply|provide)\b.{0,40}\b(?:files?|original|attachment|pdf)\b",
    re.ASCII,
)
_TROUBLE = re.compile(
    r"(?:下载|导入|上传|解压|安装|启动|读取|加载)(?:时|后|一直|提示|出现)?(?:失败|报错|出错|异常|超时|不了|无效|被阻止)"
    r"|(?:无法|不能|没法)(?:打开|下载|加载|导入|读取)"
    r"|\b(?:download|import|upload|installation|startup|loading) (?:failed|fails?|error|timed out)\b",
    re.ASCII,
)
_CONFIG_LOCATION = re.compile(
    r"(?:配置|设置|环境变量|\.(?:json|ya?ml|toml|ini|conf)\b).{0,40}"
    r"(?:放|写|保存|填|建|存|添加)(?:到|进|在|到哪个)?(?:哪|什么(?:目录|位置|文件))"
    r"|\bwhere (?:do|should|can|must) (?:i|we) (?:save|put|edit|create)\b.{0,48}"
    r"(?:config|settings|\.(?:json|ya?ml|toml|ini|conf)\b)",
    re.ASCII,
)
# Access questions often quote an image endpoint, file name or masked
# value. These cues alone cannot establish which visible manual answers it.
_MASK = re.compile(r"\[redacted\]|\bredacted\s*=\s*true\b", re.ASCII)
_CREDENTIAL = re.compile(r"密钥|凭据|凭证|订阅|令牌|鉴权|\btoken\b|api[_ -]?key", re.ASCII)
_GENERATION = re.compile(
    r"生图|(?:图片|图像)生成|生成(?:图片|图像)|/images?/generations\b|"
    r"(?:^|[^a-z])(?:generate[_-]images?|image[_-]gen)(?![a-z])",
    re.ASCII,
)
_ORIGINAL = re.compile(
    r"产品图|原图|原件|图纸|手册|原理图|固件|相册|^(?:下载\s*)?[^\s,;?!]+\.\w{1,8}$|"
    r"(?:取回|下载|发我|给我|提供).{0,32}(?:安装包|图片|附件|配置文件|\.json\b)[?。!]?$|"
    r"\.(?:png|jpe?g|webp|pdf|step|bin)\b",
    re.ASCII,
)
_CONNECTION = re.compile(
    r"健康检查|(?:搜索|抓取|检索|联网)(?:走|用|服务)?中转|(?:代理|网络)订阅|网络(?:工具|客户端|安装包)"
)
_STATUS = re.compile(
    r"(?<![a-z0-9_.-])[45][0-9]{2}(?![a-z0-9_-]|\.\d|\s*(?:条|行|个|次|秒|毫秒|ms|s\b|端口))",
    re.ASCII,
)
_STATUS_REPORT = re.compile(
    r"报错|报\s*[45]\d\d|遇到|碰到|收到|出现|返回|显示|提示|状态码|错误|管理员|怎么办|怎么处理|找谁|联系谁|"
    r"\b(?:http|error|status)\b",
    re.ASCII,
)
_OWNER = re.compile(r"哪(?:一)?(?:个|家|种)?(?:服务|系统|平台|应用)|属于谁|是谁(?:的|发|颁发|签发)")
_ACCOUNT = re.compile(r"[账帐][号户]|登录|登陆|注册|认证|鉴权|身份验证")
_SERVICE_ACCESS = re.compile(
    r"权限|密码|授权|配置|"
    r"\b(?:login|log in|sign in|register|permissions?|password|configure|configuration|access)\b",
    re.ASCII,
)
_SUPPORT = re.compile(
    r"开通|申请|激活|审核|审批|管理员|失败|无效|错误|[未不]通过|被拒绝|无法登录|登录不了|过期|到期|有效期|失效|"
    r"重置|续期|轮换|绑定|配额|注册[账帐][号户]|[账帐][号户]注册|[能可]用(?:多久|多长|几|多少)"
)
_TECHNICAL = re.compile(
    r"设备(?:[账帐][号户]|注册)|云平台|调试|解析|编译|返回值|(?<!错误)(?<!状态)代码|电流|毫安|模块|屏幕|"
    r"\b(?:mqtt|rfid|nfc|ota|sdk)\b",
    re.ASCII,
)
_VALIDITY = re.compile(r"有效期|过期|到期|失效|有效时长|[能可]用(?:多久|多长|几|多少)")
_DURATION = {"秒", "分钟", "小时", "天", "周", "个月", "年"}
_NEGATED = re.compile(r"(?:别|不要|不得|禁止|切勿|不)([\u3400-\u9fff]{2})")
_INTEGRATION = re.compile(r"插件|智能体|中转|\bagents?\b", re.ASCII)
_ENDPOINT = re.compile(r"\b(?:GET|HEAD|POST|PATCH|DELETE|PUT) +/[a-z0-9]", re.ASCII | re.IGNORECASE)
_CHANGED = re.compile(
    r"(?:改过|修改|更新|替换|编辑|删除|重新上传).{0,18}(?:文件|资源|代码|配置|版本|图片)"
    r".{0,48}(?:是否|还能|还算|有效|能否|怎么办|需要|重新|会不会)"
)
_EDITED_CODE = re.compile(
    r"(?:改[了过动完]|修改|更改|调整|更新|替换)[^,。?;]{0,10}?(?:脚本|代码)|"
    r"(?:脚本|代码)[^,。?;]{0,6}?(?:改[了过动完]|修改|更改|调整|更新|替换|变化)"
)
_PRIOR_OUTPUT = re.compile(
    r"(?:旧|原来|之前|此前|先前|[上前]一?[版轮次回个])的?(?:截图|画面|快照|预览(?:图|结果)?|运行结果|测试结果)"
)
_REVALIDATE = re.compile(
    r"复测|重测|验收|证据|有效|算数|沿用|复用|继续|结果|(?:还|仍)(?:然)?(?:能|可(?:以)?)?用"
)
_REGENERATE = re.compile(r"重新(?:生成|创建)(?:代码|资源)?快照")
_RUN_LINKS = re.compile(
    r"现在|是否|可以|能否|可否|本次|这次|本轮|此次|当前|需要|要不要|使用|作为|"
    r"[还把将当作来用能可不吗呢了后时在的并,?。!\s]"
)
_ART = re.compile(r"产品图|图片|图像|照片|配图|\b(?:photos?|images?|pictures?)\b", re.ASCII)
_EDIT = re.compile(
    r"标注|蒙版|抠图|局部重绘|框选|\b(?:annotat(?:e|ing|ions?)|mask(?:ing)?)\b", re.ASCII
)
_EDIT_QUESTION = re.compile(
    r"如何|怎么|怎样|几[个次处张]|多少|哪[个里儿些]|能否|需要|步骤|\b(?:how|what|where|which)\b",
    re.ASCII,
)
_DIRECTORY = re.compile(
    r"(?:文档|服务|教程|列表|清单|目录|全部|所有|总览|浏览|列出|查看|显示|一览|和|与|的|[\s、，,?？。])+"
)
_HARDWARE = re.compile(
    r"原理图|引脚|针脚|芯片|电压|尺寸|固件|烧录|开发板|数据手册|"
    r"\b(?:gpio|schematic|pinout|firmware|datasheet|psram)\b",
    re.ASCII,
)
_NOISE = re.compile(
    r"(?:哪些|什么)信息|"
    r"请问|如何|怎么|什么|有哪些|哪里|在哪|一下|查找|帮我|使用|我们|需不需要|需要|"
    r"为什么|有没有|没有|能不能|可不可以|可以|我想|给我|一个|支持|直接|应该|已经|"
    r"\b(?:how|to|do|does|i|can|the|a|an|for|on|in|is|with|of|and|use|using|where|please|set up|get|"
    r"my|your|what|are|which|work|from|find|make|add|enable|into|via|as|am|should|must|"
    r"setting up|include|need|be|we|our)\b",
    re.ASCII,
)
_GENERIC = re.compile(
    r"ai|api|ide|mcp|sdk|https?|url|app|pc|os|ios|android|mac|macos|linux|windows|python|npm|pip|git|"
    r"json|code|server|local|proxy|model|base|provider|service|github|import|export|vs|v[0-9]+"
)
# Tokens in application names can also be hardware names, components and
# model suffixes. Alone they identify neither an internal tool nor a user.
_SHARED = frozenset(
    [
        "base",
        "core",
        "unit",
        "board",
        "module",
        "box",
        "lite",
        "mini",
        "plus",
        "max",
        "pro",
        "ultra",
        "kit",
        "power",
        "button",
        "switch",
        "sensor",
        "hub",
        "bridge",
        "adapter",
        "flash",
        "ram",
        "rom",
        "lcd",
        "touch",
        "lan",
        "pdf",
        "bin",
        "elf",
        "cad",
        "png",
        "svg",
        "zip",
    ]
)
_IDENTIFIER_PAIR = re.compile(r"\b([a-z0-9]{2,})[ -]+([a-z0-9]{2,})\b", re.ASCII)
_SERVICE_LABEL = re.compile(
    r"([a-z]{2,20})?([\u3400-\u9fff]{2,8})(中心|平台|工作台|控制台|看板|服务台|服务|知识库|自动化|模拟器)"
)
_COMPOUND = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
_NAVIGATION = re.compile(
    r"(?:[\s的用?。!,]|说明|接入说明|接入教程|教程|入门|指南|文档|入口|查看|怎样|是|guide|tutorial)*"
)
_CLIENTS = {"桌面", "网页", "手机", "命令行"}
_RUNTIME = {"运行", "开机", "关机", "在线", "离线", "休眠", "断开", "重启", "退出", "断网"}
_HOST_STATE = re.compile(
    r"(电脑|笔记本|主机|服务器|\bpc\b).{0,6}?(?:" + "|".join(sorted(_RUNTIME)) + r")(?:以后|后|时)?",
    re.ASCII,
)
_ADVICE = re.compile(r"(?:可行|合适|允许|妥当|可以)[吗么][?。]?$|是否(?:可以|合适|允许)")
_RESTRICTIONS = {"不要", "不得", "禁止", "不能", "不可", "避免", "必须"}
_SYSTEMS = {"macos", "windows", "linux", "android", "ios"}
_INTERFACES = {"api", "mcp", "sdk", "http", "https"}
_COPIES = {"离线", "镜像", "同步", "缓存", "快照", "备份", "副本"}
_CURRENT = {"新版", "最新", "当前", "现行", "现在"}
_CAUTION = {"不能", "不可", "无法", "不应", "未必", "不足", "过时", "滞后", "过期"}
_INFER = re.compile(r"证明|代表|判断|推断|断定|表明|意味着|据此|足以说明|作为依据")
_HEADING = re.compile(r"#{1,6}\s+[^\n]+")
_WEB_OBJECT = re.compile(r"网页(?:的)?(?:链接|网址|地址|url|问答|搜索|抓取)")
_FIELD = re.compile(r"\b[a-z][a-z0-9]*(?:[._][a-z0-9]+)+\b", re.ASCII)
_CONTEXT = re.compile(
    r"(?:改了?|更换|换了?|切换|调整|修改|重设)[\u3400-\u9fff]{0,7}([\u3400-\u9fff]{2})(?:后|时|[,。;?])"
    r"|([\u3400-\u9fff]{2})(?:之前|之后|以后|的时候)"
)
_CHECKS = re.compile(r"(?:需|该|如何|怎样|怎么|要).{0,4}?(检查|核对|确认|验证|验收|复测|排查)")
_LIST_ITEM = re.compile(r"除了([^,。?;]{2,16}?)(?:以外|之外|,?\s*还)")
_FAULT = {"超时", "启动失败", "报错", "失败", "异常", "冲突", "无效", "失效", "不符", "查不到"}
_WORKFLOW = (
    _FAULT
    | {"导入", "导出", "保存", "编辑", "上传", "下载", "提交", "审核", "发布", "生成"}
    | {"配置", "登录", "切换", "分享", "创建", "刷新", "安装", "连接", "同步"}
    | {"import", "export", "save", "edit", "upload", "download", "submit", "publish"}
)
# Use a four-character CJK phrase or a complete identifier next to a bigram.
# Match within a single visible label, never across multiple aliases.
_TOPIC = re.compile(
    r"(?=([\u3400-\u9fff]{4}|(?<![a-z0-9])[a-z0-9]{2,}[\u3400-\u9fff]{2}|"
    r"[\u3400-\u9fff]{2}[a-z0-9]{2,}(?![a-z0-9])))"
)
_COMMON = frozenset(
    [
        "产品",
        "文档",
        "服务",
        "工具",
        "软件",
        "版本",
        "教程",
        "指南",
        "使用",
        "共享",
        "操作",
        "接口",
        "管理",
        "平台",
        "开发",
        "示例",
        "官方",
        "设备",
        "资料",
        "支持",
        "固件",
        "配置",
        "安装",
        "接入",
        "更新",
        "查询",
        "下载",
        "说明",
        "中心",
        "应用",
        "文件",
        "访问",
        "系统",
        "硬件",
        "设计",
        "技术",
        "参数",
        "规格",
        "步骤",
        "流程",
        "设置",
        "方法",
        "快速",
        "入门",
        "常见",
        "问题",
        "历史",
        "搜索",
        "检索",
    ]
)

# Requests for a quantity need a number in the source. List markers, URLs
# and version identifiers are particularly common in these instructions.
_UNITS = {"mm": "毫米", "cm": "厘米", "px": "像素", "s": "秒", "ms": "毫秒"}
_CLASSIFIERS = "个份条台张项"
_UNIT = (
    rf"毫秒|秒|分钟|小时|天|周|个月|年|次|位|[{_CLASSIFIERS}]|人|毫米|厘米|像素|%|"
    r"(?:dpi|[kmgt]b|px|mm|cm|ms|s)\b"
)
_ASK_VALUE = re.compile(
    rf"(?:多少|(?<!哪)几(?=\s*(?:{_UNIT})))\s*({_UNIT})?"
    r"|(?:具体|准确|实际|固定|对应的)百分比|\bhow (?:many|much|long)\b",
    re.ASCII,
)
_VALUE = re.compile(
    rf"(?<![a-z0-9_.])(?:[0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十百千万]{{1,16}}(?={_UNIT}))"
    rf"[ \t]*({_UNIT})?(?![a-z0-9_]|\.\d)",
    re.ASCII,
)
_QUANTIFIERS = {
    "最多",
    "最长",
    "最大",
    "最少",
    "至少",
    "分钟",
    "小时",
    "数量",
    "上限",
    "多少",
    "处理",
}
_DECIMALS = re.compile(
    r"(?:小数(?:位数?|点后)?(?:默认|最多)?(?:保留|取|为|精确到|舍入到)?|(?:四舍五入|舍入|精确)到)$"
)
_DECIMAL_FIELD = re.compile(
    r"([\u3400-\u9fff]{2})(?:(?:含有?|带有?|有|出现)小数|(?:应|需|会|要|默认)?保留(?:多少|几)位小数)"
)
_UPPER = re.compile(r"最多|至多|上限|不(?:得|能)?超过|不得多于|只能|仅[能可]|限[为制]")
_LOWER = re.compile(r"最少|至少|下限|不(?:得|能)?少于")
_PERIOD = re.compile(r"每(?:个)?(秒|分钟|小时|天|日|周|月|年)")
_COUNT_LABEL = re.compile(r"次数(?:[上下]限)?[是为]?\s*$")
_COUNT_MODIFIERS = re.compile(
    r"(?:次数|上限|下限|最多|至少|最少|至多|连续|总共|累计|可以|允许|不得超过|不超过|是|为|能|可|共){1,5}$"
)


@dataclass(frozen=True)
class _Measure:
    unit: str
    noun: str = ""
    field: str = ""
    bound: re.Pattern | None = None
    period: str = ""
    validity: bool = False


def _period(text):
    m = _PERIOD.search(text)
    return m[1].replace("日", "天") if m else ""


def _measurement(text):
    question = _ASK_VALUE.search(text)
    credential = _CREDENTIAL.search(text)
    validity = bool(credential and _VALIDITY.search(text))
    if not question:
        return _Measure("", validity=True) if validity and re.search("多久|多长", text) else None
    # “找到几个候选” merely refers to several items, not a request to count them.
    if (
        question[0].startswith("几")
        and question[1] in _CLASSIFIERS
        and not re.search(rf"总共|合计|最[多少]|至少|上限|[需有要能限]几|几[{_CLASSIFIERS}][?？]", text)
    ):
        return None
    unit = question[1] or ("%" if question[0].endswith("百分比") else "")
    if unit == "位":
        # Do not turn “几位同事” into a question about numeric precision.
        if re.search(r"小数|精度|舍入|四舍五入|有效数", text):
            target = _DECIMAL_FIELD.search(text)
            return _Measure(unit, field=target[1] if target and target[1] not in _COMMON else "")
        if question[0].startswith("几"):
            return None
        unit = ""
    before = text[: question.start()].rstrip()
    classifier = bool(unit and unit in _CLASSIFIERS)
    item = re.match(r"\s*([a-z][a-z0-9_-]+|[\u3400-\u9fff]{2})", text[question.end() :])
    noun = item[1] if classifier and item else ""
    bound = next((p for p in (_UPPER, _LOWER) if p.search(text)), None)
    quota = credential and classifier and bound
    if quota or unit == "次" or not unit and _COUNT_LABEL.search(before):
        action = re.search(r"[\u3400-\u9fff]{2}$", _COUNT_MODIFIERS.sub("", before))
        if not classifier and re.search(r"(?:最[多少]|至[多少])$", before):
            action = re.match(r"[\u3400-\u9fff]{2}", text[question.end() :].lstrip()) or action
        field = action[0] if action and action[0] not in _QUANTIFIERS else ""
        if classifier and _CREDENTIAL.fullmatch(field):
            field = ""
        return _Measure(unit or "次", noun, field, bound, _period(text))
    # Without a unit, an explicitly requested field is the only way to
    # distinguish an adjacent number (e.g. build time vs. build quota).
    field = None if unit else re.search(r"([\u3400-\u9fff]{2})[是为]$", before)
    required = field[1] if field and field[1] not in _QUANTIFIERS else ""
    return _Measure(
        _UNITS.get(unit, unit),
        noun,
        required,
        validity=validity and (not unit or unit in _DURATION),
    )


def _value_supported(question, snippet, heading):
    if not question:
        return True
    if _HEADING.fullmatch(snippet):
        return False
    text = re.sub(r"(?m)^\s*(?:#+\s*|\d+[.)、]\s+)|https?://\S+", "", fold(snippet))
    unit, noun, field = question.unit, question.noun, question.field
    if unit == "位":
        return any(
            m[1] == unit
            and (field in sentence[: m.start()] or field in heading)
            and (
                _DECIMALS.search(sentence[: m.start()].rstrip())
                or sentence[m.end() :].lstrip().startswith(("小数", "有效数"))
            )
            for sentence in re.split(r"[。;!?\n]", text)
            for m in _VALUE.finditer(sentence)
        )
    if question.validity:
        # A retention period elsewhere in the paragraph is not a key's lifetime.
        for clause in re.split(r"[,。;!?\n]", text):
            if not (_CREDENTIAL.search(clause) or _CREDENTIAL.search(heading)):
                continue
            for m in _VALUE.finditer(clause):
                if m[1] not in _DURATION or (unit and m[1] != unit):
                    continue
                if re.search(
                    r"(?:有效期(?:限)?|有效时长|有效|可用|能用)(?:是|为|:)?\s*$", clause[: m.start()]
                ) or re.match(r"\s*(?:后|内)?(?:过期|到期|失效|有效)", clause[m.end() :]):
                    return True
        return False
    if unit == "次" or question.bound:
        # Usage isn't a quota. Require its direction, operation and object
        # to agree with the number in the same clause.
        for clause in re.split(r"[,。;!?\n]", text):
            if question.bound and not question.bound.search(clause):
                continue
            if question.period and question.period != (_period(clause) or _period(heading)):
                continue
            for m in _VALUE.finditer(clause):
                prefix = clause[: m.start()].rstrip()
                if m[1] != unit and (unit != "次" or m[1] or not _COUNT_LABEL.search(prefix)):
                    continue
                after = clause[m.end() :].lstrip()
                if noun and not after.startswith(noun):
                    continue
                before = _COUNT_MODIFIERS.sub("", prefix)
                if before.endswith(field) or after.startswith(field):
                    return True
        return False
    if field and field not in text and field not in heading:
        return False
    # In a table the unit may live in the column label, e.g. "份数 | 3–5".
    labelled = unit and unit in _CLASSIFIERS and unit + "数" in text
    return any(
        (not unit or _UNITS.get(m[1], m[1]) == unit or labelled and not m[1])
        and (not noun or text[m.end() :].lstrip().startswith(noun))
        for m in _VALUE.finditer(text)
    )


def _workspace_privacy(text):
    return _PRIVACY.search(text) and _CODE_WORKSPACE.search(text)


_IDENTIFIER = r"[a-z][a-z0-9]{1,30}(?:[-_][a-z0-9]{1,31}){1,6}"
_TOOL = re.compile(
    r"(?:请|帮我)?\s*(?:介绍一下|(?:怎么|如何)(?:使用|用|接入|配置|安装)|查找|查一下|"
    r"how (?:do i |to )(?:use|install|configure)\s+|what is\s+)?\s*(?:(?:mcp|skill)\s+|工具\s*)?"
    rf"(`?)({_IDENTIFIER})\1"
    r"\s*(?:的\s*)?(?:(?:mcp|skill|工具)\s*)?"
    r"(?:(?:怎么|如何)(?:使用|用|接入|配置|安装)|是什么|在哪(?:里)?|说明|教程|接入指南|文档|用法|"
    r"guide|documentation|tutorial)?[?。!]?"
)
_TOOL_PAIR = re.compile(
    rf"(?:比较|对比|compare\s+)?\s*(`?)({_IDENTIFIER})\1\s*"
    rf"(?:和|与|、|还是|vs\.?|and|or)\s*(`?)({_IDENTIFIER})\3"
    r"\s*(?:的|有(?:什么|哪些))?(?:区别|差别|用法|怎么选|怎么用)?[?。!]?"
)
_LIBRARY = re.compile(r"知识库|\b(?:m5kb|knowledge\s*base)\b", re.ASCII)
_RESERVATION = re.compile(r"(?:预约|预订|借用|约一台)")
_DEVICE = re.compile(r"测试(?:设备|机)|真机|设备测试|临时设备")
_ACCESS_ACTIONS = frozenset({"创建", "轮换", "撤销", "申请", "保存", "注册"})
_VISITOR = re.compile(r"访客|游客|内网只读|(?:无需|不|没|未|免)登录|\bguest\b", re.ASCII)
_PROVIDER = re.compile(r"(?:公司|内部|企业)\s*(?:的\s*)?api\b", re.ASCII)
_SCORING = re.compile(r"(?:标题|正文|检索|向量).{0,4}(?:评分|分数|得分|打分)")
_REFERENCE_FIELDS = re.compile(
    r"\b(?:agent|mcp|search)\b.{0,20}(?:读取|回读|翻页).{0,30}(?:字段|参数|偏移)",
    re.ASCII,
)
_CATALOG_TASK = re.compile(
    r"历史版本|版本历史|旧版|[搜找查]不到|核验|校验|摘要|"
    r"\b(?:versions?|checksum|sha[ -]?256)\b",
    re.ASCII,
)
_CATALOG_TERMS = frozenset({"历史", "核验", "查不到", "摘要", "旧版", "旧版本", "versions", "checksum"})
_VISITOR_LIMIT = re.compile(r"(?:不能|不可|无法|禁止|无权|不得).{0,20}(?:密钥|授权)")
_CONTACT = re.compile(r"找谁|问谁|谁来|向谁|联系谁")
_GRANT = re.compile(r"哪些权限|什么权限|哪种权限|哪些授权|需要.{0,4}权限|权限要求")
_COMMAND = re.compile(r"(?m)^(?:python3?|node|uv|npm|curl|git|kb|sha(?:256)?sum)\s+[\w./$-]+")
_LINKS = re.compile(r"^[^\n。!?？！]{1,48}(?: [·|] [^\n。!?？！]{1,48})+$")
_INTRO = re.compile(
    r"(?:公司|内网|局域网|企业|内部|在|里|的|请问|\s)*"
    r"(?:怎么|如何|怎样)?(?:打开|访问|进入|使用|用|找|找到)?\s*(?:企业)?"
    r"(?:知识库|m5kb|knowledge\s*base)\s*"
    r"(?:怎么用|怎么访问|如何访问|怎么打开|在哪里|在哪|入口|地址|网址|主页)?[?。!]?"
)


# A chip or file can be the example in a request for lookup instructions.
# A service name, a component or a generic "how" alone is not enough.
_METHOD = re.compile(
    r"(?:怎样|怎么|如何)\s*(?:(?:用|在|通过|让|从|使用|借助)[^,。?;]{0,32}?)?"
    r"(?:查[找看询]?|搜索?|检索|回读|核对|比对|区分|筛选?|选[择取]?|定位)"
)
_READER = re.compile(r"智能体|\b(?:agents?|mcp|search)\b", re.ASCII)
_EVIDENCE = re.compile(
    r"(原表|表头|数据列|(?<!序)列号|行号|引用行|证据行|原文行)(?:的?(?:行号?|位置|地址))?"
)
_MULTIPLE = re.compile(r"共用|共享|多款|同页|(?:不同|多个)(?:修订|版本|型号)|同一份?文件")
_DOCUMENT = re.compile(r"结构(?:件|文件)|图纸|选图|同一份?文件")
_SEARCH = re.compile(r"\bsearch\b", re.ASCII)
_READ = re.compile(r"\bread\b", re.ASCII)
_READBACK = re.compile(r"回读\s*([\u3400-\u9fff]{0,12}?(?:附件|原文))(?:的?原文)?$")
_FIELD_HELP = re.compile(
    r"(?:请问\s*)?(?:(?:mcp|agent|search|知识库)\s*的?\s*)?(?:(?:返回的?\s*)?(?:字段\s*)?@\s*"
    r"(?:(?:与|和|、|以及|and)\s*@\s*(?:分别)?)?(?:的\s*)?"
    r"(?:是什么意思|什么意思|是什么|表示什么|含义(?:是什么)?|怎么用|如何用|有什么区别|区别)|"
    r"什么是\s*@|what does @ mean|what do @ and @ mean)[?。]?"
)
_OPTION = re.compile(r"(?<![\w.-])--[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?![\w.-])", re.ASCII | re.IGNORECASE)
_CLI = re.compile(r"\bkb\s+([a-z]+)\b", re.ASCII)
_VIEW = re.compile(r"引用页(?!面)|(?<!还)原页(?!面)|(?<!网)页图(?!片|标)|本页预览")
_READER_CONTEXT = re.compile(r"\b(?:pdf|ocr|mcp|agents?|search)\b", re.ASCII)
_VIEW_HELP = re.compile(
    r"怎样|怎么|如何|为什么|为何|哪里|在哪|用法|帮助|权限|找不到|看不到|没有|无法|"
    r"\b(?:how|why|permissions?|usage)\b",
    re.ASCII,
)
_DIAGNOSTIC = re.compile(
    r"[a-z]+(?: [a-z]+){1,6},\s*(?:retry|repeat|refresh|reload|reconnect|try)(?: [a-z]+){0,5}"
)
_ABSENT = re.compile(
    r"(?:没有|找不到|看不到|无法|不显示|未显示)\s*[「“]*([\u3400-\u9fff]{2,10}?)"
    r"(?:的?(?:按钮|选项|菜单|入口)|[」”]|$)"
)


def _options(text):
    """Bind a switch to its own command, including a continued line in a pipeline."""
    if "--" not in text:
        return frozenset()
    terms = set()
    for clause in re.split(r"[|;&\n]", text.replace("\\\n", " ")):
        flags = _OPTION.findall(clause)
        terms.update(flags)
        if flags and (command := _CLI.search(clause)):
            terms.update(f"{command[1]} {flag}" for flag in flags)
    return frozenset(terms)


def guide_request(q):
    """Return the evidence to require before preferring an authorized guide."""
    # Keep the spelling and case of response fields. Do not promote arbitrary
    # register constants, API calls or a partial identifier to a service name.
    if "@" not in q and (fields := _FIELD.findall(q)):
        prompt = " ".join(fold(_FIELD.sub("@", q)).replace("`", "").split())
        if _FIELD_HELP.fullmatch(prompt):
            if len(fields) == 1:
                return fields[0]
            # Two named tools can be compared in any staff manual.
            # Preserve the existing paired code-span check for that form.
            if not _TOOL_PAIR.fullmatch(fold(q)) and (
                any("_" in name for name in fields) or "字段" in prompt
            ):
                return "fields"
    text = fold(q).rstrip(" ?。!呢")
    if _DELIVERY.search(text):
        return None
    if _DIAGNOSTIC.fullmatch(text.strip("`.")):
        return "diagnostic"
    if _VIEW_HELP.search(text) and not (pdf_query.LOCATION.search(text) or pdf_query.PAGE.search(text)):
        if _OPTION.search(q) and (
            _CLI.search(text)
            or _LIBRARY.search(text)
            or _READER.search(text)
            or not re.search("[a-z0-9]", _NOISE.sub("", _OPTION.sub("", text)))
        ):
            return "option"
        if (
            _VIEW.search(text)
            and not (_HARDWARE.search(text) or _ART.search(text))
            and not re.search(
                r"下载|取回|原件|[a-z0-9]", _READER_CONTEXT.sub("", _LIBRARY.sub("", text))
            )
        ):
            return "viewer"
    if not (method := _METHOD.search(text)):
        return None
    if _SEARCH.search(text) and _READBACK.search(text):
        return "readback"
    # The object of the question must be an evidence locator or a file
    # selection. A technical question following a reference stays technical.
    target = text if method.end() < len(text) else text[: method.start()].rstrip()
    locations = list(_EVIDENCE.finditer(target))
    if (
        locations
        and locations[-1].end() == len(target)
        and (_LIBRARY.search(text) or _READER.search(text) or len({m[1] for m in locations}) > 1)
    ):
        return "citation"
    if (
        _MULTIPLE.search(text)
        and _DOCUMENT.search(text)
        and target.endswith(("结构件", "图纸", "选图", "文件"))
    ):
        return "selection"
    return None


def _guide_matches(request, asset, row, text):
    """Require the relevant passage from a visible, indexed guide."""
    if not row:
        return False
    passage = row["heading"] + " " + row["snippet"]
    if request in {"retest", "snapshot"}:
        # The service and platform must occur in this passage. Aliases,
        # separate sections and a preview label cannot establish a rule.
        names = _names(_terms(text))
        statements = [
            part
            for part in re.split(r"(?<=[。!?！？])|\n", row["snippet"])
            if not part.rstrip().endswith(("?", "？"))
        ]
        body = "\n".join(statements)
        if (
            len(names) < 2
            or not names <= _terms(row["heading"] + " " + body)
            or _HEADING.fullmatch(body)
            or not _EDITED_CODE.search(body)
        ):
            return False
        if request == "snapshot":
            return bool(_REGENERATE.search(body) or re.search(r"(?:生成|创建)新的?快照", body))
        return any(
            _PRIOR_OUTPUT.search(part)
            and re.search(r"沿用|复用|有效|无效|失效|作废|当作|作为|用于|算作", part)
            for part in statements
        )
    if not any(_LIBRARY.search(fold(asset.get(key))) for key in ("title", "family")):
        return False
    if request in {"fields", "option", "diagnostic", "viewer"} and _HEADING.fullmatch(row["snippet"]):
        return False
    if request == "fields":
        return set(_FIELD.findall(text)) <= set(_FIELD.findall(row["snippet"]))
    if request == "option":
        # A CLI switch can have the same words as a file or a different
        # switch. Keep the exact spelling and any explicit subcommand.
        return _options(text) <= _options(row["snippet"])
    if request == "diagnostic":
        # The Markdown parser removes inline code delimiters.
        message = text.rstrip(" ?。!呢").strip("`.")
        return bool(re.search(rf"\b{re.escape(message)}\b(?! [a-z])", fold(row["snippet"]), re.ASCII))
    if request == "viewer":
        return set(_VIEW.findall(text)) <= set(_VIEW.findall(row["snippet"]))
    if request == "readback":
        # A hit on 'attachment' is not a procedure. Require the requested
        # object and a real read step in the same section of the guide.
        subject = _READBACK.search(text.rstrip(" ?。!呢"))
        return bool(
            subject
            and not _HEADING.fullmatch(row["snippet"])
            and subject[1].replace("的", "") in passage.replace("的", "")
            and _SEARCH.search(fold(passage))
            and _READ.search(fold(row["snippet"]))
        )
    if request == "citation":
        return set(_EVIDENCE.findall(text)) <= set(_EVIDENCE.findall(passage))
    if request == "selection":
        # A general note on shared pages cannot stand in for instructions
        # about the requested kind of original.
        kinds = set(_DOCUMENT.findall(text))
        return bool(_MULTIPLE.search(passage) and all(kind in passage for kind in kinds))
    return request in _FIELD.findall(row["snippet"])


def library_help(text):
    text = fold(text)
    return bool(
        not _DELIVERY.search(text)
        and (
            _REFERENCE_FIELDS.search(text)
            or _LIBRARY.search(text)
            and re.search(
                r"怎样|怎么|如何|步骤|操作|教程|是否|允许|能否|打不开|搜不到|\b(?:how|steps?|tutorial)\b",
                text,
                re.ASCII,
            )
        )
    )


def tool_name(q):
    """A possible complete tool name. This is not evidence that the tool exists."""
    match = _TOOL.fullmatch(fold(q))
    return match[2] if match else None


def _access(text):
    """Separate service use from delivery. Keep actual attachments eligible."""
    if _DELIVERY.search(text) or _ORIGINAL.search(text):
        return False
    if _HARDWARE.search(text) and not (
        "安装包" in text and _CONNECTION.search(text) and not _HARDWARE.search(text.replace("芯片", ""))
    ):
        return False
    return bool(
        _MASK.search(text)
        or _CONNECTION.search(text)
        or _GENERATION.search(text)
        and re.search(
            r"接口|请求|配置|接入|工具|插件|检查|返回|确认|错误|失败|验证|api|json|/v\d+/", text
        )
        or _CREDENTIAL.search(text)
        and (_ART.search(text) or re.search(r"\.(?:json|ya?ml|toml|conf|ini)\b", text, re.ASCII))
    )


def _access_issue(text):
    access = _CREDENTIAL.search(text) or _ACCOUNT.search(text)
    return bool(
        (access or _MASK.search(text)) and _OWNER.search(text) or access and _SUPPORT.search(text)
    )


def _status_codes(text):
    # A current or clock reading in a diagnostic is not an HTTP status.
    if not _STATUS.search(text):
        return frozenset()
    return frozenset(_STATUS.findall(knowledge._QUANTITY.sub(" ", text)))


def _technical_request(text):
    return bool(
        _DELIVERY.search(text)
        or _ORIGINAL.search(text)
        or _HARDWARE.search(text)
        or _TECHNICAL.search(text)
        or knowledge._BRAND.search(text)
        or knowledge._QUANTITY.search(text)
        or center_search._INTERFACE.search(text)
        or center_search._PERIPHERAL.search(text)
        or center_search._PROTOCOL.search(text)
        or center_search._PLATFORM.search(text)
        or center_search._PYTHON.search(text)
    )


def local_request(q: str, *, include_lookup=True) -> bool:
    text = fold(q)
    return bool(
        _LOCAL.search(text)
        or _MASK.search(text)
        or _CREDENTIAL.search(text)
        and _STATUS.search(text)
        or _INTEGRATION.search(text)
        and _FIELD.search(text)
        or _access(text)
        or (_access_issue(text) or _STATUS.search(text) and _STATUS_REPORT.search(text))
        and not _technical_request(text)
        or _workspace_privacy(text)
        or run_review(text)
        or _TOOL_PAIR.fullmatch(text)
        or library_help(text)
        or include_lookup
        and guide_request(q)
        or _SCORING.search(text)
        or (_RESERVATION.search(text) and _DEVICE.search(text))
    )


def run_review(q: str) -> str | None:
    """Changing a script can be background to a question about the validity of a prior run."""
    text = fold(q)
    edit = _EDITED_CODE.search(text)
    if not edit or _HARDWARE.search(text) or _DELIVERY.search(text):
        return None
    if re.search(r"方法|接口|函数|调用|参数|教程|示例|\bapi\b|\w+\.\w+", text, re.ASCII):
        return None
    # Keep unrecognized qualifiers. A question about retention, resolution
    # or a device property cannot be answered by a repeat-run policy.
    target = text[edit.end() :]
    if _REGENERATE.search(target) and not _RUN_LINKS.sub("", _REGENERATE.sub("", target)):
        return "snapshot"
    action, prior = _PRIOR_OUTPUT.subn("", target)
    if (
        prior == 1
        and _REVALIDATE.search(action)
        and not _RUN_LINKS.sub("", _REVALIDATE.sub("", action))
    ):
        return "retest"
    return None


def procedure(q: str) -> bool:
    """Detect troubleshooting and configuration questions mentioning a file."""
    text = fold(q)
    return bool(
        text
        and not _DELIVERY.search(text)
        and (
            _TROUBLE.search(text)
            or _access(text)
            or library_help(text)
            or re.search(r"(?:更新|换版)后.{0,10}(?:核对|确认|检查).{0,15}(?:文档|原件)", text)
            or _CONFIG_LOCATION.search(text)
            or _CHANGED.search(text)
            or _EDIT.search(text)
            and _ART.search(text)
            and _EDIT_QUESTION.search(text)
        )
    )


def _terms(text):
    words = set()

    def collect(m):
        words.add(_SAME[m[0]])
        return " "

    text = _SEP.sub(" ", fold(text))
    if "knowledge" in text:
        text = _KNOWLEDGE_BASE.sub("knowledgebase", text)
    text = _ASCII.sub(collect, text)
    if not text.isascii():
        text = _CJK.sub(collect, text)
    return words.union(w for w in knowledge._tokens(text) if len(w) > 1)


class DocumentIndex:
    """Bounded sets of source terms. Look up only text just read from an authorized row."""

    capacity = 2048

    def __init__(self):
        self.rows = {}
        self.lock = threading.Lock()
        self.postings = Postings()

    def __call__(self, sid, text):
        if not text:
            return frozenset()
        if len(text) > 1024:
            return _terms(text)
        key = (sid, hashlib.sha256(text.encode()).digest())
        if (words := self.rows.get(key)) is not None:
            return words
        words = frozenset(_terms(text))
        with self.lock:
            if len(self.rows) < self.capacity:
                self.rows[key] = words
        return words


def document_index(store):
    # Tied to this store and its current catalog, never to a user session.
    with store.catalog_lock:
        if "portal_index" not in store.catalog:
            store.catalog["portal_index"] = DocumentIndex()
        return store.catalog["portal_index"]


def _uncached(sid, text):
    return _terms(text)


def _names(words):
    return {w for w in words if w.isascii() and not w.isdigit() and not _GENERIC.fullmatch(w)}


def _phrase(text):
    # Outline numbers and punctuation are rarely part of a spoken section name.
    text = re.sub(r"^(?:[\d一二三四五六七八九十]+[.、：:\s-]+)+", "", fold(text))
    return re.sub(r"[^\w]+", "", text)


def _visible(assets):
    return sorted(
        (a for a in assets if a.get("collection") == COLLECTION),
        key=lambda a: (a["path"], a["asset_id"]),
    )


@dataclass
class _Page:
    asset: dict
    title: set
    labels: set
    names: set


def _page(a, index=_uncached):
    sid = a["asset_id"]
    title = index(sid, a.get("title"))
    aliases = [a.get("family") or "", a["path"].rsplit(".", 1)[0], *(a.get("aliases") or [])]
    return _Page(a, title, title | index(sid, " ".join(aliases)), _names(title))


def _service_labels(asset, compact):
    """Use a single visible declaration, never a combination of token postings."""
    aliases = asset.get("aliases") or ()
    title = fold(asset.get("title"))
    for alias in aliases:
        if not 4 <= len(alias) <= 40:
            continue
        label = fold(alias)
        key = label.replace(" ", "").replace("-", "")
        if match := _SERVICE_LABEL.fullmatch(key):
            prefix, subject, kind = match.groups()
            if kind not in _COMMON or subject not in _COMMON:
                if key in compact:
                    yield label, [prefix, subject + kind] if prefix else [key]
                # A mixed-name suffix is usable alone only when the title confirms it.
                if prefix and subject + kind in title and subject + kind in compact:
                    yield subject + kind, [subject + kind]
        if (
            len(key) == 4
            and key in title
            and (key[:2] not in _COMMON or key[2:] not in _COMMON)
            and re.fullmatch(r"[\u3400-\u9fff]{4}", key)
        ):
            # Require both the short and long forms; never invent an abbreviation.
            short = key[::2]
            if short in aliases:
                for name in (short, key):
                    if name in compact:
                        yield key, [name]
        if key not in compact or not key.isascii() or not key.isalpha():
            continue
        parts = [p.lower() for p in _COMPOUND.findall(alias)]
        if (
            2 <= len(parts) <= 5
            and "".join(parts) == key
            and not center_search._PLATFORM.fullmatch(key)
            and not center_search.intent(key)
            and any(p not in _SHARED and not _GENERIC.fullmatch(p) for p in parts)
        ):
            yield label, parts


def _service_mentions(assets, raw):
    """Protect whole names before stop-word removal. Only simple lookups pin a guide."""
    compact = re.sub(r"[\s-]", "", raw)
    navigation = set()
    name = ""
    services = {}
    expansions = {}
    text = raw
    for asset in assets:
        for label, parts in _service_labels(asset, compact):
            pattern = r"[\s-]*".join(map(re.escape, parts))
            if parts[0].isascii():
                pattern = r"(?<![a-z0-9_])" + pattern
            if parts[-1].isascii():
                pattern += r"(?![a-z0-9_])"
            if not (match := re.search(pattern, raw)):
                continue
            sid = asset["asset_id"]
            if len(parts) == 1 and parts[0] != label:
                expansions.setdefault(parts[0], set()).add(label)
                label = parts[0]
            if len(label) > len(services.get(sid, "")):
                services[sid] = label
            text = re.sub(pattern, label, text)
            rest = raw[: match.start()] + " " + raw[match.end() :]
            if _NAVIGATION.fullmatch(_NOISE.sub(" ", _LOCAL.sub(" ", rest))):
                navigation.add(sid)
                name = label
    # Other articles may give the same service's full name in a task step.
    # Never expand a shorthand shared by two guides or two distinct names.
    if len(services) == 1 and expansions:
        sid, short = next(iter(services.items()))
        if len(names := expansions.get(short, ())) == 1:
            services[sid] = full = next(iter(names))
            if name == short:
                name = full
            text = text.replace(short, full)
    return services, navigation, name or text


def service_navigation(assets, q):
    """A declared service name plus optional navigation words, without a file request."""
    return bool(_service_mentions(_visible(assets), fold(q))[1])


class _Query:
    def __init__(self, assets, q, index=_uncached):
        self.source_terms = index
        self.pages = [_page(a, index) for a in _visible(assets)]
        self.raw = fold(q)
        self.tool = tool_name(self.raw)
        self.compare = None
        if pair := _TOOL_PAIR.fullmatch(self.raw):
            self.tool, self.compare = pair[2], pair[4]
        self.measurement = _measurement(self.raw)
        self.phrase = _phrase(q)
        self.absent = m[1] if (m := _ABSENT.search(self.raw.rstrip("?。!"))) else ""
        self.options = _options(q) if _VIEW_HELP.search(self.raw) else frozenset()
        self.services, self.navigation, text = _service_mentions(
            (p.asset for p in self.pages), self.raw
        )
        text = _NOISE.sub(" ", _LOCAL.sub(" ", text))
        self.directory = self.raw == "文档中心" or bool(
            _LOCAL.search(self.raw)
            and _DIRECTORY.fullmatch(text)
            and re.search("服务|列表|清单|目录|总览|一览", text)
        )
        # Accept a space in a compound application name only when an authorized
        # source actually spells it as one word. Keep two named apps independent.
        self.labels = set().union(*(p.labels for p in self.pages))

        def join(m):
            left, right = m.groups()
            name = left + right
            if name in self.labels and (
                left not in self.labels
                or right not in self.labels
                and any(name in p.names for p in self.pages)
            ):
                return name
            return m[0]

        text = _IDENTIFIER_PAIR.sub(join, text)
        self.words = _terms(text)
        self.quantity = bool(knowledge._QUANTITY.search(text))
        self.fields = set(_FIELD.findall(self.raw))
        # Unknown parts of a qualified name must occur together. Matching
        # its individual words in an unrelated paragraph isn't a declaration.
        self.literal_fields = {f for f in self.fields if _names(_terms(f)) - self.labels}
        self.anchor = set()
        self.status_report = bool(_STATUS_REPORT.search(self.raw))
        self.access_issue = _access_issue(self.raw)
        self.status = (
            _status_codes(self.raw)
            if self.status_report
            or re.search(
                r"^[45]\d\d|[45]\d\d\s*[?.。!]*$|报|接口|得到|权限|服务|\bapi\b",
                self.raw,
                re.ASCII,
            )
            else frozenset()
        )
        self.credential = bool(_CREDENTIAL.search(self.raw))
        # A Latin label on a setting can also be an ordinary word in a
        # translated paragraph. Preserve its spelling for excerpt selection.
        self.verbatim = (
            {w for w in _ASCII.findall(self.raw) if _SAME[w] != w} if self.credential else set()
        )
        self.verify = bool(re.search(r"验证|验收|复测", self.raw))
        self.endpoint = bool(re.search(r"(?:哪|什么|哪个)\s*(?:接口|api\b)", self.raw, re.ASCII))
        self.problem = bool(re.search(r"失败|报错|异常|不出来|invalid|error|failed", self.raw))
        self.masked = "[redacted]" in self.raw
        self.avoid = set(_NEGATED.findall(self.raw))
        # The owner of two tools can be the question itself. Do not
        # assume that the first of two named services owns them both.
        self.identify = (
            len(self.literal_fields) == len(self.fields) == 2
            and "mcp" in self.words
            and re.search(r"(?:知识库|mcp)\s*(?:还是|or)\s*.{0,16}(?:知识库|mcp)", self.raw) is not None
        )
        self.context = {part for group in _CONTEXT.findall(self.raw) for part in group if part}
        clauses = re.split(r"[,。;?]\s*", self.raw.rstrip("。?"))
        self.advice = bool(_ADVICE.search(clauses[-1]))
        self.checks = set(_CHECKS.findall(clauses[-1]))
        self.list_item = m[1].strip() if (m := _LIST_ITEM.search(self.raw)) else ""
        # Units and decimal fragments aren't additional applications. The
        # passage lookup below verifies each complete number and its unit.
        nonnumeric = _terms(knowledge._QUANTITY.sub(" ", text)) if self.quantity else self.words
        self.names = _names(nonnumeric)
        self.actions = nonnumeric - self.names - _COMMON
        # “接口” can refer to an old symbol in a local copy, not a request
        # for API instructions. Never relax explicit protocol names.
        self.check_copy = (
            "api" in self.words
            and len(self.names) >= 2
            and _CURRENT & self.words
            and _COPIES & self.words
            and _INFER.search(self.raw)
            and re.search("旧|老版|历史|过时|以前|早期", self.raw)
            and not re.search(r"\bapi\b", self.raw, re.ASCII)
            and not (_HARDWARE.search(self.raw) or center_search._INTERFACE.search(self.raw))
        )
        # When a library is itself the subject, a provider's API key is a
        # different credential. Disregard "API" only in that qualified case.
        self.library = (
            "知识库" in self.words
            and not self.identify
            and _LIBRARY.search(self.raw) is not None
            and not re.search(r"公司\s*api|用.{0,5}知识库查|在.{0,5}知识库搜", self.raw)
            # A different named service can link to, or itself provide,
            # a knowledge base. Require the two together in that guide.
            and not (
                (self.names - _SHARED) & _names(_terms(text.partition("知识库")[0]))
                and any(self.names <= p.names and "知识库" not in p.labels for p in self.pages)
            )
            and any("知识库" in p.title for p in self.pages)
        )
        self.landing = self.library and bool(_INTRO.fullmatch(self.raw))
        self.visitor = self.library and bool(_VISITOR.search(self.raw))
        self.provider = (
            not self.library
            and not self.names
            and "密钥" in self.words
            and _PROVIDER.search(self.raw) is not None
            and any(_PROVIDER.search(fold(p.asset.get("title"))) for p in self.pages)
        )
        if self.library and "密钥" in self.words:
            self.words.discard("api")
        if self.library:
            self.words.discard("企业")
        # Stray bigrams around 的 (such as 务的 and 的步) do not identify
        # the requested task. They still participate in ordinary recall.
        self.details = {w for w in self.words - _COMMON - {"知识库", "企业", "密钥"} if "的" not in w}
        self.client = self.library and bool(re.search(r"\b(?:search|mcp|skill)\b", self.raw, re.ASCII))
        # Keep natural section phrases such as "公司服务" even though the
        # local qualifier and common nouns carry little weight on their own.
        self.topics = (
            {
                m[1]
                for m in _TOPIC.finditer(self.phrase)
                if not m[1].isascii() and not _NOISE.search(m[1])
            }
            if self.library
            else set()
        )
        self.contact = self.library and bool(_CONTACT.search(self.raw))
        self.grant = self.library and bool(_GRANT.search(self.raw))
        self.catalog_task = bool(_CATALOG_TASK.search(self.raw))
        self.title_coverage = max((len(self.words & p.title) for p in self.pages), default=0)
        if self.measurement:
            unit = self.measurement.unit
            # A value written as "16MB" and a question asking "多少 MB" do
            # not share an independent identifier in the full-text index.
            self.names = {w for w in self.names if _UNITS.get(w, w) != unit}
        self.required = self.names | (self.words & _INTERFACES)
        # A shared action alone cannot move a question to a different manual.
        # A second named tool can have its own steps in another guide. Keep
        # those as leads, never as access instructions for the first service.
        self.service_terms = set()
        for label in self.services.values():
            self.service_terms.update(self.words & _terms(label))
        if self.service_terms and (
            not (self.names - self.service_terms)
            and len(self.services) == 1
            or self.credential
            or self.status
            or _ACCOUNT.search(self.raw)
            or _SERVICE_ACCESS.search(self.raw)
        ):
            self.required.update(self.service_terms)
        if self.library:
            self.required.add("知识库")
        self.required.update(w for w in self.words if re.fullmatch(r"v[0-9]+", w))
        variants = self.words
        # A paired client can be the premise while the question concerns
        # the host. Require its state and the affected action together.
        self.host = None
        if (
            self.names
            and len(clauses) > 1
            and "手机" in variants
            and (host := _HOST_STATE.search(clauses[-1]))
            and not _terms(clauses[-1]) & _CLIENTS
            and not (_HARDWARE.search(self.raw) or center_search._INTERFACE.search(self.raw))
            and not any(center_search._BOARD.fullmatch(w) for w in self.names)
        ):
            effect = _terms(_NOISE.sub(" ", clauses[-1][host.end() :])) - _COMMON - self.names
            if effect:
                self.host = (_terms(host[1]), effect)
                variants = variants - {"手机"}
        if _WEB_OBJECT.search(text) and "网页" not in _terms(_WEB_OBJECT.sub(" ", text)):
            variants = variants - {"网页"}
        self.variants = [
            (variants & group, group - variants) for group in (_CLIENTS, _SYSTEMS) if variants & group
        ]
        self.local = bool(_LOCAL.search(self.raw))
        # A login procedure or error can appear verbatim in several titles.
        # Require a separate subject there, except for a recognized provider
        # or a general application for an API key.
        self.authority = None
        generic = self.names <= {"redacted", "apikey", "true"} and not self.library
        if generic and (self.status or self.access_issue):
            access = (
                _CONNECTION.search(self.raw)
                or _PROVIDER.search(self.raw)
                or {"api", "密钥", "注册"} <= self.words
            )
            if self.status or _OWNER.search(self.raw) or not access:
                self.authority = _authority_terms(text)
        self.unspecified = self.authority is not None and (
            self.authority.isdisjoint(self.labels)
            or not _topic_match(self)
            and not any(
                (self.words & p.title) - _COMMON - _INTERFACES
                and len((self.words & p.labels) - _COMMON - _INTERFACES) >= 2
                for p in self.pages
            )
        )
        # _passages tokenizes the input itself. Joining token fragments can
        # turn "12.5 kHz" into an invented "5 kHz" constraint. Keep the
        # original phrase and prevent expansions from forming new quantities.
        self.index = ", ".join([text, *(s for w in sorted(self.words) for s in _EXPAND.get(w, ()))])

    def exact(self, page):
        return fold(page.asset.get("title")) == self.raw

    def directory_pages(self):
        # Lead with the orientation guide and service pages. Never match
        # incidental prose such as "delete an item from the service list".
        return sorted(
            self.pages,
            key=lambda page: (
                "工具" in page.title and page.asset.get("role") == "guide",
                page.asset.get("role") == "service",
            ),
            reverse=True,
        )

    def score(
        self,
        page,
        heading=frozenset(),
        body=frozenset(),
        section="",
        *,
        passage=False,
        introduced=frozenset(),
    ):
        # Every explicitly named application must occur in the same file or
        # cited section. A shared action like "install" cannot replace a name.
        evidence = page.labels | heading | body | introduced
        if self.library and "知识库" not in page.labels:
            return None
        if self.authority is not None and self.authority.isdisjoint(page.labels):
            return None
        if self.provider and not _PROVIDER.search(fold(page.asset.get("title"))):
            return None
        if self.host:
            device, effect = self.host
            if not (device <= body and self.names & body and _RUNTIME & body and effect & body):
                return None
        matched = self.words & evidence
        missing = self.required - evidence
        if not matched:
            return None
        # Only a freshness warning naming both parties can answer that
        # inference without the word “接口” in the text.
        if missing and not (
            self.check_copy
            and missing == {"api"}
            and self.names <= body
            and self.names & page.names
            and _COPIES & self.words & body
            and _CURRENT & body
            and _CAUTION & body
        ):
            return None
        if (
            not self.names
            and not self.provider
            and len(self.words - matched) >= 5
            and matched <= {"权限", "注册", "授权", "访问"}
        ):
            # A generic request to apply for access cannot establish that
            # the requested subject is a known, documented service.
            return None
        if (
            passage
            and not self.names
            and not self.provider
            and len(self.words - page.labels) >= 5
            and not matched - page.labels
            and len(matched & body) < 2
        ):
            # A long CJK service name can contribute many matching bigrams
            # without any support for the actual question.
            return None
        # A desktop and a CLI guide may share an app and all action words.
        # Permit both when comparing clients, not an unrelated interface.
        for requested, other in self.variants:
            if requested.isdisjoint(evidence):
                return None
            if passage and other & page.labels and requested.isdisjoint(heading | body):
                return None
        if matched <= self.names and len(self.words - self.names) >= 2 and len(self.names) == 1:
            return None
        # When the title identifies a service, rejecting its weak answer must
        # not promote a neighbouring guide merely because both say "中心".
        if not self.names and self.title_coverage >= 4 and len(matched) * 2 <= self.title_coverage:
            return None
        if len(matched) == 1 and (
            len(self.words) >= 6 or len(self.words) >= 4 and not matched & page.labels
        ):
            return None
        # A dedicated manual is stronger than an incidental mention in a
        # different service's setup instructions. A literal section is stronger
        # still, including when its outline number was omitted.
        named = self.names & page.labels
        clients = matched & page.labels & _CLIENTS
        topic = matched & page.labels - self.names - _SYSTEMS - _CLIENTS
        service = bool(
            not self.names
            and matched & {"密钥", "帐号", "api", "平台"}
            and page.asset.get("role") == "service"
        )
        section_match = len(section) if len(section) >= 3 and section in self.phrase else 0
        primary = self.names & page.names
        specific = section_match and (not self.names or primary or section == self.phrase)
        manual = "教程" in self.words and page.asset.get("role") == "guide"
        # A matching diagnostic and a literal identifier in the cited text
        # are stronger evidence than an incidental overlap with navigation.
        direct = matched & body
        specificity = 2 * bool(_FAULT & direct) + bool(named & direct) + 0.4 * len(direct)
        # One repeated term in a client overview should not displace the
        # guide dedicated to the named service and action. Keep this bonus
        # below the contribution of a missing query term.
        dedicated = (
            primary
            and self.names <= page.names
            and (matched & page.title) - self.names - _CLIENTS - _SYSTEMS
        )
        access = service and "密钥" in matched and "api" in matched & page.title
        specificity += 0.5 * bool(dedicated or access)
        # For a qualified request to create or rotate a key, prefer the
        # instructions over a passing mention of visitor restrictions.
        if self.library:
            specificity += 1.5 * len(self.details & heading)
            specificity += len(self.details & body)
            if section and any(w in section for w in self.topics):
                specificity += 4
            if "密钥" in direct:
                specificity += 3 * bool(not self.visitor and direct & _ACCESS_ACTIONS)
                specificity += bool(direct & heading & _ACCESS_ACTIONS)
                # The caller can be checking what a credential covers,
                # not asking for a second issuance walkthrough.
                if direct & {"网络", "中转", "生图", "代理", "跨网"}:
                    specificity += 2
            if self.client and "下载" in direct:
                specificity += 3
            if self.client and ("智能体" in page.title or "mcp" in page.title):
                specificity += 3 + 2 * ("搜索" in heading and "搜索" in self.words)
        # A sample prompt often repeats the product name. Prefer a documented
        # task or error over another mention of the same application.
        if not self.names and matched & page.labels & {"图像", "视频", "音频", "代理"}:
            specificity += 1
        if (
            self.names
            and (matched & page.title) - _COMMON - self.names
            and self.names <= direct
            and len(direct - self.names) >= 3
        ):
            specificity += 0.5
        if self.library or self.catalog_task:
            specificity += 2 * bool(direct & {"历史", "分享", "告警"})
        return (
            2 if self.exact(page) else int(page.asset["asset_id"] in self.navigation),
            len(matched) + bool(named) + bool(clients) + bool(specific) + bool(topic) + specificity,
            bool(section and section == self.phrase),
            len(primary) if topic else 0,
            bool(primary and self.words - self.names == {"教程"} and manual),
            -len(page.names - self.names) if primary and "api" in self.words else 0,
            len(matched & page.title),
            section_match,
            service,
            len(named),
            len(clients),
            -len(page.names - self.names) if named else 0,
            manual,
            len(matched & page.title) * 2 + len(matched & heading) * 2 + len(matched & page.labels),
            len(matched & body),
        )


def mentions_service(assets, q):
    """Apply local-only handling to mixed product questions, even with a product filter."""
    query = _Query(assets, q)
    names = (query.names & query.labels) - _SHARED
    # A board-shaped name may also be a declared internal service alias.
    return bool(query.services) or any(not knowledge._BRAND.fullmatch(w) for w in names)


def _authority_terms(text):
    for pattern in (_MASK, _OWNER, _CREDENTIAL, _ACCOUNT, _SUPPORT, _STATUS_REPORT, _STATUS):
        text = pattern.sub(" ", text)
    return _terms(text) - _COMMON - _INTERFACES - {"用户", "个人", "临时", "默认", "我的"}


def _topic_match(query):
    """An authorized multi-word label can identify a service even in a hardware question."""
    topics = set()
    for m in _TOPIC.finditer(query.phrase):
        phrase = m[1]
        name = re.search(r"[a-z0-9]+", phrase)
        if name and (
            name[0].isdigit()
            or name[0] not in query.words
            or knowledge._BRAND.fullmatch(name[0])
            or center_search._PLATFORM.fullmatch(name[0])
            or name[0] in _SHARED
        ):
            continue
        if phrase[:2] not in _COMMON or phrase[2:] not in _COMMON:
            topics.add(phrase)
    if not topics:
        return False
    named = query.names & query.labels - _SHARED
    for page in query.pages:
        if named - page.labels or len(page.labels & query.words) < 2:
            continue
        a = page.asset
        labels = [a.get("title") or "", a["path"].rsplit(".", 1)[0], *(a.get("aliases") or [])]
        if any(m[1] in topics for label in labels for m in _TOPIC.finditer(_phrase(label))):
            return True
    return False


def preferred(assets: list[dict], q: str, *, passages=None, index=_uncached) -> bool:
    """Use visible labels, plus a joint evidence check for ambiguous text searches."""
    if not q.strip():
        return False
    query = _Query(assets, q, index)
    if not query.pages:
        return False
    if query.tool and passages:
        return passages(query)
    if query.navigation or any(query.exact(p) for p in query.pages):
        return True
    if query.library and not query.names:
        return True
    # Unsupported switches in an explicit library command should produce
    # no guide evidence, not a second lookup of "pdf" across device files.
    if (
        passages
        and query.options
        and (query.library or _CLI.search(query.raw) and any("知识库" in p.title for p in query.pages))
        and guide_request(q) == "option"
    ):
        return True
    if _SCORING.search(query.raw) and any("知识库" in p.title for p in query.pages):
        return True
    if (
        (query.library or _REFERENCE_FIELDS.search(query.raw))
        and passages
        and library_help(query.raw)
        and passages(query)
    ):
        return True
    if (
        "离线" in query.words
        and "说明" in query.words
        and any({"离线", "说明"} <= p.title and query.names <= p.labels for p in query.pages)
    ):
        return True
    if (
        "预约" in query.words
        and _DEVICE.search(query.raw)
        and any("预约" in p.title and query.names <= p.labels for p in query.pages)
    ):
        return True
    labels = query.labels
    unknown = query.names - labels
    hardware = _HARDWARE.search(query.raw)
    public = {w for w in query.names if center_search._PLATFORM.fullmatch(w) or center_search.intent(w)}
    boards = {w for w in query.names - public if center_search._BOARD.fullmatch(w)}
    if (
        public
        and not boards
        and passages
        and query.catalog_task
        and any(query.names <= p.names and (query.words & p.labels) - query.names for p in query.pages)
    ):
        # A visible title is not enough if its body is absent or disabled.
        return passages(query)
    # A support request can be unanswerable in the visible guides. Keep it
    # there so an unrelated product cannot supply a missing identity or limit.
    # Never claim technical reports or override an explicit file search.
    if (
        passages
        and (query.access_issue or query.status and query.status_report and query.unspecified)
        and not (public or boards or query.names & center_search._DEPENDENCIES)
        and not _technical_request(query.raw)
    ):
        return True
    named_limit = query.measurement and any(
        query.names & page.names and len(query.words & page.labels) >= 3 for page in query.pages
    )
    staff_topic = not boards and (named_limit or _topic_match(query))
    # Service workflows can contain unknown identifiers. Require a joint
    # passage from a visible manual before overriding any other collection.
    service_help = not boards and (
        _access(query.raw)
        or query.literal_fields
        and not hardware
        and _INTEGRATION.search(query.raw)
        and query.words & labels
    )
    # A missing quantity in a named service's guide should yield no evidence,
    # rather than redirect to an unrelated product containing that number.
    if staff_topic and (not unknown or query.measurement):
        return True
    # An integration guide can name a second tool only in its instructions.
    # For ambiguous tutorial requests, require co-located evidence for both
    # names. The file-only path must never consult passage text.
    # A board used as an example or a file extension alone isn't a staff
    # application. A named tool may still document that board explicitly.
    applications = query.names - _SHARED - boards
    mixed = (
        applications
        and (not boards or (applications - public) & labels)
        and (unknown or hardware or len(query.names) > 1)
        and (query.words & labels) - _SHARED - _COMMON
        and (
            center_search.intent(q)
            or "知识库" in query.words
            or query.fields
            and (applications - public) & labels
        )
        and any(query.words & p.title and len(query.words & p.labels) >= 2 for p in query.pages)
    )
    if passages and (staff_topic or mixed or service_help):
        if passages(query):
            return True
    elif (
        passages
        and unknown
        and applications & labels
        and (query.literal_fields or query.quantity or len(applications) > 1)
        and not any(re.search("[0-9]", w) for w in unknown)
        and not (
            public
            or boards
            or hardware
            or center_search._INTERFACE.search(query.raw)
            or center_search._PROTOCOL.search(query.raw)
            or center_search._SPECIFICATION.search(_NOISE.sub(" ", query.raw))
            or knowledge.requested_keys(query.raw, "")
        )
    ):
        # A service name alone can be the only matching title term. An
        # exact parameter, tool or task in that guide can supply the second
        # cue, but a brand or a hardware example cannot.
        query.anchor = {w for w in applications & labels if not knowledge._BRAND.fullmatch(w)}
        if any(query.anchor & p.names for p in query.pages):
            return passages(query)
    if hardware or boards and not query.local:
        return False
    # A file lookup can share both a connector name and "PDF" with unrelated
    # guides. Keep Japanese drawing requests out of this fuzzy label match.
    # Exact guide navigation above and the private text route stay unchanged.
    if passages is None and re.search(r"回路図|寸法図", query.raw):
        return False
    # An editor setting may share a word with a display API. If the caller
    # has staff guides, require evidence there even for an unfamiliar app.
    if _workspace_privacy(query.raw):
        return True
    if any(re.search("[0-9]", w) for w in unknown):
        return False
    incidental = (unknown or public) and not _LOCAL.search(
        re.sub(r"同事|\binternal\b", " ", query.raw, flags=re.ASCII)
    )
    if (
        query.local
        and not incidental
        and not (knowledge._BRAND.search(query.raw) and "文档中心" in query.raw)
    ):
        return True
    if unknown:
        return False
    if (
        query.services
        and not (public or boards or _technical_request(query.raw))
        and any(p.asset["asset_id"] in query.services and query.names <= p.labels for p in query.pages)
    ):
        return True
    if {"文档", "反馈"} <= query.words and any(
        {"文档", "反馈"} <= p.title and query.names <= p.labels for p in query.pages
    ):
        return True
    if query.names:
        # Public company names and service protocols also occur in staff
        # manuals. They need a second, staff-specific cue to claim the query.
        names = {w for w in query.names - _SHARED if not knowledge._BRAND.fullmatch(w)}
        if names - public:
            return True
        cues = {
            "智能体",
            "技能",
            "密钥",
            "配置",
            "记忆",
            "代理",
            "客户端",
            "生图",
            "抓取",
            "图像",
        } | _CLIENTS
        return any(names & p.labels and query.words & p.labels & cues for p in query.pages)
    # A generic API, guide or installation query alone is ambiguous.
    hits = query.words & labels
    if "翻译" in hits and "文档" in query.words and any("翻译" in p.title for p in query.pages):
        return True
    if (
        hits & {"配音", "生图", "抓取", "培训", "课件", "知识库"}
        or "技能" in hits
        and not re.fullmatch(r"skills?[?.!。]*", query.raw)
    ):
        return True
    if "密钥" in query.words and query.words & {"复制", "注册", "分发", "切换", "api"}:
        return True
    if hits & {"图像", "视频", "音频"} and re.search(
        r"生成|素材|配音|换个|背景|改图|制作|合成", query.raw
    ):
        return True
    if "记忆" in hits and re.search("长期|持久|历史|清除|保存|重置", query.raw):
        return True
    subject = hits & {
        "智能体",
        "命令行",
        "桌面",
        "网页",
        "记忆",
        "ai",
        "平台",
        "客户端",
        "代理",
        "联网",
    }
    return bool(
        subject
        and len(hits) > 1
        or {"文档", "更新"} <= hits
        or "模型" in hits
        and hits & {"切换", "配置", "帐号", "教程", "插件", "api"}
    )


def _strongest(hits):
    if not hits:
        return []
    hits.sort(key=lambda hit: hit[0], reverse=True)
    exact, coverage, *_ = hits[0][0]
    # With many guides for the same client, one repeated name alone is
    # insufficient when a guide actually covers the requested action.
    return [item for rank, item in hits if rank[0] == exact and 2 * rank[1] > coverage]


def joint_evidence(db, query, ready, *, examined=None):
    """Confirm the requested tools in a single accessible, indexed passage."""
    usable = [p.asset for p in query.pages if ready(p.asset)]
    if not usable:
        return False
    # A mixed request may need the full ranking to choose a collection.
    # Reuse it for this request alone, only for the identical authorized set.
    prepared = (
        query if len(usable) == len(query.pages) else _Query(usable, query.raw, query.source_terms)
    )
    ranked = _rank(db, prepared)
    if examined is not None:
        examined[(prepared.raw, tuple(a["asset_id"] for a in usable))] = ranked
    if query.tool:
        return bool(ranked)
    if query.anchor:
        if not ranked:
            return False
        owner, row = ranked[0]
        if (
            not row
            or _HEADING.fullmatch(row["snippet"])
            or query.anchor.isdisjoint(_terms(owner.get("title")))
        ):
            return False
        body = _terms(row["snippet"])
        section = _terms(row["heading"]) if prepared.literal_fields else set()
        if prepared.names - prepared.labels - body - section:
            return False
        if prepared.literal_fields:
            return True
        # Repeated specification terms in a hardware example are insufficient.
        action = prepared.check_copy or prepared.words & body & _WORKFLOW
        return bool(action and len(prepared.actions & body) >= (1 if prepared.quantity else 2))
    if query.names and all(center_search.intent(w) for w in query.names):
        # A public service plus "flash firmware" describes many guides.
        # Require actual task words, not the service or a hardware example.
        terms = {w for w in query.words - query.names if not _HARDWARE.fullmatch(w)}
        for asset, row in ranked:
            if not row or _HEADING.fullmatch(row["snippet"]):
                continue
            body = _terms(row["snippet"])
            if len(terms & body) >= 2:
                return True
            # A shell command can carry the action in its heading only. It
            # still needs a named guide and a matching task in that section.
            if (
                terms & _CATALOG_TERMS
                and query.catalog_task
                and query.names <= _names(_terms(asset["title"]))
                and terms & _CATALOG_TERMS & (body | _terms(row["heading"]))
            ):
                return True
        return False
    return bool(ranked)


def rank_files(assets: list[dict], q: str) -> list[dict]:
    """Use only authorized metadata. Do not consult the full-text index."""
    if not q.strip():
        return _visible(assets)
    query = _Query(assets, q)
    if query.directory:
        return [p.asset for p in query.directory_pages()]
    if query.local and not query.words:
        return [p.asset for p in query.pages]
    hits = [(rank, p.asset) for p in query.pages if (rank := query.score(p))]
    return _strongest(hits)


def _tool_passages(db, query):
    """Verify literal Markdown code spans before splitting a name into search terms."""
    assets = {p.asset["asset_id"]: p.asset for p in query.pages}
    name = query.tool
    if not assets or not name:
        return []
    rows = db.execute(
        """
        SELECT c.*, e.text FROM chunks c JOIN extracted e USING(asset_id)
        WHERE c.asset_id IN (SELECT value FROM json_each(?)) AND e.parser=?
          AND instr(lower(c.snippet), ?) > 0
        ORDER BY c.line_start, c.id
        """,
        (knowledge._ids(assets), knowledge.PARSER_VERSION, name),
    )
    hits = {}
    required = {name, query.compare} - {None}
    for row in rows:
        sid = row["asset_id"]
        if not query.compare and sid in hits:
            continue
        # Verify each code span on the cited lines. A longer command, a
        # code path or a second passage cannot supply a missing identifier.
        lines = row["text"].splitlines()[row["line_start"] - 1 : row["line_end"]]
        span = "\n".join(lines).casefold()
        if not all(f"`{word}`" in span and word in row["snippet"].casefold() for word in required):
            continue
        asset = assets[sid]
        declared = required <= {fold(alias) for alias in asset.get("aliases") or []}
        directory = len(required) > 1 and row["snippet"].lstrip().startswith("|")
        rank = directory, not declared, row["line_start"], asset["path"], sid
        if sid not in hits or rank < hits[sid][0]:
            hits[sid] = rank, (asset, knowledge._passage(asset, row, 1.0, {}))
    if not hits and not query.compare:
        # Some older guides name the client only in the title or the catalog.
        # Do not conflate dashes and underscores, prefixes, or numeric releases.
        spelling = re.compile(rf"(?<![a-z0-9_-]){re.escape(name)}(?![a-z0-9_-])")
        return [
            (a, None)
            for a in assets.values()
            if any(spelling.search(fold(v)) for v in (a.get("title"), *(a.get("aliases") or [])))
        ]
    return [value for _, value in sorted(hits.values())]


@dataclass(frozen=True, slots=True)
class _Hints:
    guest: int
    contact: bool
    command: bool
    links: bool
    status: frozenset[str]
    avoid: frozenset[str]
    spellings: frozenset[str]
    masked: bool
    endpoint: bool
    table: bool
    section_fields: frozenset[str]
    restrictions: tuple[frozenset[str], ...]
    absent: tuple[str, ...]
    options: frozenset[str]


def _section_excerpt(db, asset, row, paragraphs):
    """Resolve a matching heading to its first independently ranked paragraph."""
    if isinstance(row, Hit):
        row = row.read(db, asset)
    if not row or not _HEADING.fullmatch(row["snippet"]):
        return row
    sid = asset["asset_id"]
    depth = len(row["snippet"]) - len(row["snippet"].lstrip("#"))
    # A parent heading can be followed immediately by a more specific
    # subheading. Stop at any sibling, or at the first paragraph even if it
    # is missing from the authorized, matching candidate set.
    for start, snippet in db.execute(
        """SELECT line_start,snippet FROM chunks WHERE asset_id=? AND line_start>?
           ORDER BY line_start LIMIT 6""",
        (sid, row["citation"]["line_end"]),
    ):
        if _HEADING.fullmatch(snippet):
            if len(snippet) - len(snippet.lstrip("#")) <= depth:
                break
            continue
        candidate = paragraphs.get((sid, start))
        if candidate:
            return candidate.read(db, asset) if isinstance(candidate, Hit) else candidate
        break
    return row


def _service_bonus(query, page, heading, body, hints):
    """Distinguish an action from setup, a similar example or a link to the service."""
    direct = query.words & body
    verified = (
        query.verify
        and not hints.table
        and heading & {"检查", "验证", "验收", "测试", "确认"}
        and body & {"检查", "核对", "确认", "测试", "验证"}
        and direct - _COMMON
    )
    endpoint = query.endpoint and hints.endpoint and direct - {"api", "网址"}
    diagnostic = (
        query.problem
        and hints.table
        and query.names & body
        and (body & _FAULT or direct & {"检查", "核对"})
    )
    authority = (
        not query.library
        and query.credential
        and query.words & page.title
        and (query.words & page.labels) - _COMMON - query.names
    )
    return 3 * (bool(verified) + bool(endpoint)) + 2 * (bool(diagnostic) + bool(authority))


def _enclosing_tool(db, sid, start, missing):
    """Two consecutive headings can identify the tool and the step below it."""
    rows = db.execute(
        """SELECT snippet FROM chunks WHERE asset_id=? AND line_start<?
           ORDER BY line_start DESC LIMIT 2""",
        (sid, start),
    ).fetchall()
    if len(rows) == 2:
        child, parent = [row[0] for row in rows]
        if (
            _HEADING.fullmatch(child)
            and _HEADING.fullmatch(parent)
            and len(child.split(maxsplit=1)[0]) == len(parent.split(maxsplit=1)[0]) + 1
            and missing <= set(_FIELD.findall(fold(parent)))
        ):
            return _terms(parent)
    return frozenset()


def _rank(db, query):
    if query.unspecified:
        return []
    if query.tool:
        return _tool_passages(db, query)
    if query.landing:
        pages = [p for p in query.pages if "知识库" in p.title and p.asset.get("role") == "service"]
        if pages:
            return [(p.asset, None) for p in pages]
    if exact := [(p.asset, None) for p in query.pages if query.exact(p)]:
        return exact
    scope = {p.asset["asset_id"]: p for p in query.pages}
    best = {}
    excerpts = {}
    paragraphs = {}
    introductions = {}
    sections = {}
    for sid, page in scope.items():
        if not (
            query.measurement or query.quantity or query.literal_fields or query.options or query.status
        ) and (score := query.score(page, passage=True)):
            best[sid] = score

    # Retrieve only authorized passages. Suppress repeated Markdown headings
    # when a real paragraph in their section gives the same evidence.
    def features(sid, row):
        section = "" if row["heading"] == assets[sid].get("title") else row["heading"]
        key = (sid, section)
        if key not in sections:
            sections[key] = (
                query.source_terms(sid, section),
                _phrase(section),
                frozenset(_FIELD.findall(fold(section))),
            )
        heading, phrase, section_fields = sections[key]
        bare = bool(_HEADING.fullmatch(row["snippet"]))
        body = frozenset() if bare else query.source_terms(sid, row["snippet"])
        folded = fold(row["snippet"])
        fields = frozenset(_FIELD.findall(folded))
        # A guest restriction is stronger than a login path for requesting
        # an administrator. Derive it before compacting a passage to a Hit.
        visitor = 0
        if _VISITOR.search(folded):
            visitor = 9 if _VISITOR_LIMIT.search(row["snippet"]) else 4
        # Keep sentence boundaries for advice questions. A warning in a
        # different checklist item cannot explain the requested action.
        restrictions = ()
        if _RESTRICTIONS & body:
            restrictions = tuple(
                frozenset(words)
                for sentence in re.split(r"[。;；?!！？\n]", row["snippet"])
                if _RESTRICTIONS & (words := query.source_terms(sid, sentence))
            )
        return (
            heading,
            phrase,
            bare,
            body,
            row["snippet"].startswith("# "),
            fields,
            _Hints(
                visitor,
                bool(re.search("负责人|联系管理员|联系维护者", row["snippet"])),
                bool(_COMMAND.search(row["snippet"])),
                bool(_LINKS.fullmatch(row["snippet"])),
                _status_codes(folded),
                frozenset(_NEGATED.findall(folded)),
                frozenset(_ASCII.findall(folded)),
                "[redacted]" in folded,
                bool(_ENDPOINT.search(row["snippet"])),
                row["snippet"].lstrip().startswith("|"),
                section_fields,
                restrictions,
                tuple(_ABSENT.findall(row["snippet"])),
                _options(row["snippet"]),
            ),
        )

    assets = {sid: p.asset for sid, p in scope.items()}
    postings = getattr(query.source_terms, "postings", None)
    rows = None
    if postings and not (query.measurement or query.list_item):
        rows = postings.search(db, assets, query.index, 512, lambda r: features(r["asset_id"], r))
    if rows is None:
        rows, _ = knowledge._passages(db, assets, query.index, 512)
    for row in rows:
        if isinstance(row, Hit):
            sid = row.point.sid
            start = row.point.line
            heading, phrase, bare, body, root, fields, hints = row.point.terms
            weight = round(row.score, 6)
        else:
            if not _value_supported(query.measurement, row["snippet"], row["heading"]):
                continue
            sid = row["citation"]["asset_id"]
            start = row["citation"]["line_start"]
            heading, phrase, bare, body, root, fields, hints = features(sid, row)
            weight = row["score"]
        page = scope[sid]
        if query.endpoint and hints.endpoint:
            body = body | {"api"}
        if query.masked and "redacted" in body and not hints.masked:
            # A boolean flag alone does not explain a literal placeholder.
            continue
        if query.words.isdisjoint(heading) and query.words.isdisjoint(body):
            continue
        if query.status and (bare or not query.status <= hints.status):
            continue
        if not query.options <= hints.options:
            continue
        if query.literal_fields:
            # A section can declare the exact tool for the steps below it.
            # Never stop at a bare title or borrow words from a sibling.
            if bare:
                continue
            missing = query.literal_fields - fields
            if missing and query.identify:
                continue
            if missing and (missing - hints.section_fields or not query.words & body & _WORKFLOW):
                # An introductory prerequisite may name a second interface
                # in its body. Require the literal first one directly above
                # the subheading, never in a sibling or another revision.
                if not (
                    len(missing) == 1
                    and query.literal_fields & fields
                    and query.words & heading & (_WORKFLOW | {"版本", "确认", "检查"})
                    and (parent := _enclosing_tool(db, sid, start, missing))
                ):
                    continue
                heading = heading | parent
        # Only one identifier may come from the same revision's introduction.
        introduced = frozenset()
        if (
            len(query.names) == 1
            and query.names.isdisjoint(page.labels | heading | body)
            and len(query.words & page.title) >= 2
            and len(query.words & body) >= 2
        ):
            if sid not in introductions:
                lead = center_search._introduction(db, page.asset)
                introductions[sid] = (
                    query.names & query.source_terms(sid, lead["snippet"])
                    if lead and (not query.masked or "[redacted]" in fold(lead["snippet"]))
                    else set()
                )
            introduced = introductions[sid]
        if query.measurement and not query.words.intersection(body | heading) - _QUANTIFIERS:
            continue
        score = query.score(page, heading, body, phrase, passage=True, introduced=introduced)
        if not score or (bare and root and sid in best):
            continue
        if query.visitor and hints.guest and "密钥" in body and "密钥" in query.words:
            score = (*score[:1], score[1] + hints.guest, *score[2:])
        bonus = 0 if bare else _service_bonus(query, page, heading, body, hints)
        if bonus:
            score = (*score[:1], score[1] + bonus, *score[2:])
        # The normal walkthrough also mentions the button. Prefer the
        # troubleshooting step that describes that very control as absent.
        if query.absent in hints.absent:
            score = (*score[:1], score[1] + 3, *score[2:])
        # Select an excerpt independently from the document score. Prefer
        # the named field, the circumstance under which a fault occurred, or
        # the requested verification step over an introductory overview.
        tail = not bare, weight, -start
        best[sid] = max(best.get(sid, ()), (*score, *tail))
        literal = query.fields and query.fields.intersection(fields)
        rule = (
            query.advice
            and not (query.fields or query.context)
            and query.names & page.names
            and any(len((query.actions & words) - heading) >= 2 for words in hints.restrictions)
        )
        focus = bool(
            literal
            or query.context & body
            and not query.verify
            or rule
            or query.verbatim
            and query.verbatim <= hints.spellings
            or query.avoid & hints.avoid & body & query.words
        )
        # Prefer the actual command, contact or scope over a paragraph which
        # merely repeats the section heading, and avoid a footer of links.
        action = bool(
            query.grant
            and any(f.startswith("admin.") for f in fields)
            or query.contact
            and hints.contact
            or hints.command
            and not query.words & _FAULT
            and (query.words & _SYSTEMS or "离线" in query.words)
            and len(query.words & heading) >= 2
        )
        check = bool(
            query.checks & heading & body and (query.words & body) - heading - page.labels - _COMMON
        )
        # In "what else besides X?", a list containing the literal example
        # is stronger than a paragraph introducing the overall task. Keep
        # page ranking, product constraints and other names unchanged.
        item = (
            query.list_item
            and query.list_item in fold(row["snippet"])
            and re.search(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+", row["snippet"])
        )
        # Reinforce an instruction that repeats the title or belongs to
        # a matching task section. Keep explicit fields and faults first.
        instruction = (
            not bare
            and not query.library
            and not query.fields
            and not query.context
            and not query.words & _FAULT
            and (
                len((query.words & page.title & body) - query.names) >= 2
                or len(query.words & heading) >= 3
                and bool(query.words & heading & _WORKFLOW)
            )
        )
        rank = (
            check,
            bool(item),
            score[1] + 2 * focus + instruction + 6 * action - 4 * (query.library and hints.links),
            *score[2:],
            len(query.names) > 1 and bool((query.actions & body) - page.labels),
            len(query.names) > 1 and query.names <= body,
            query.library and not bare,
            -start if query.library else 0,
            *tail,
        )
        if sid not in excerpts or rank > excerpts[sid][0]:
            excerpts[sid] = (rank, row)
        if query.library and not bare and not hints.links and len(query.words & body) >= 2:
            paragraphs[sid, start] = row
    ranked = _strongest(
        [
            (best[sid], (page.asset, excerpts[sid][1] if sid in excerpts else None))
            for sid, page in scope.items()
            if sid in best
        ]
    )
    if query.library:
        return [(a, _section_excerpt(db, a, row, paragraphs)) for a, row in ranked]
    return [(a, row.read(db, a) if isinstance(row, Hit) else row) for a, row in ranked]


def search(
    db, assets: list[dict], q: str, limit: int, *, index=_uncached, examined=None, instruction=None
) -> dict:
    """One original, revision-bound excerpt per page, with no path or URL enrichment."""
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(q, str) or len(q) > 2048:
        raise ValueError("Invalid question or limit")
    request = instruction or guide_request(q)
    if request in {"readback", "diagnostic", "fields"}:
        instruction = request
    # Explicit staff scope skips the automatic probe. Keep literal field
    # matching there, without hiding other services' verified tool names.
    field = bool(request and _FIELD.fullmatch(request) and (instruction or not tool_name(q)))
    if field or request == "fields":
        # A literal field can also look like a tool name. It need not be a
        # standalone code span: the guide may show it with an example value.
        # A named client can document the field separately from the UI.
        literals = [*_READER.findall(fold(q)), *_FIELD.findall(q)]
        query = _Query(assets, " ".join(literals), index)
        query.tool = None
    else:
        query = _Query(assets, q, index)
    if query.directory:
        ranked = [(page.asset, None) for page in query.directory_pages()]
    elif not q.strip() or query.local and not query.words:
        ranked = [(page.asset, None) for page in query.pages]
    else:
        ranked = None
        if examined and query.words:
            ranked = examined.pop((query.raw, tuple(p.asset["asset_id"] for p in query.pages)), None)
        if ranked is None:
            ranked = _rank(db, query) if query.pages and query.words else []
    if instruction:
        ranked = [(a, row) for a, row in ranked if _guide_matches(instruction, a, row, query.raw)]
    elif request == "selection":
        # An explicitly scoped lookup skips the automatic guide probe.
        # Keep other service results but put instructions for this object first.
        ranked.sort(key=lambda item: _guide_matches(request, *item, query.raw), reverse=True)
    if field and not re.search(r"(?:怎么|如何)用", q):
        # A troubleshooting checklist can mention the field without
        # defining it. Prefer the passage that explains its value.
        definition = re.compile(
            rf"\b{re.escape(request)}\b(?:=[\w.-]+)?\s*(?:表示|说明|代表|意味着|是(?!否)|means\b|is\b)",
            re.ASCII,
        )
        ranked.sort(
            key=lambda item: bool(item[1] and definition.search(item[1]["snippet"])), reverse=True
        )
    results = []
    for asset, row in ranked:
        row = row or center_search._introduction(db, asset)
        if row:
            # Ambiguous one-word tasks are useful navigation, weak evidence.
            broad = query.directory or len(ranked) > 1 and len(query.words) == 1 and not query.names
            terms = query.words - query.names
            sid = asset["asset_id"]
            supported = (
                _page(asset, index).labels | index(sid, row["heading"]) | index(sid, row["snippet"])
            )
            if (
                broad
                or _HEADING.fullmatch(row["snippet"])
                or terms
                and terms.isdisjoint(supported)
                or not query.service_terms <= supported
            ):
                row["review_required"] = True
            results.append(center_search._annotate(row, asset))
        if len(results) >= limit:
            break
    return center_search._result(results, len(ranked))
