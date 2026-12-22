"""File delivery expressions remain separate from identity and evidence resolution."""

import re

_FLAGS = re.IGNORECASE | re.ASCII
_SHEET = re.compile(
    r"(?P<name>データシート|(?:インターフェ[ーイ]ス)?仕様書)"
    r"\s*(?:(?:を|の|への)?(?:ダウンロード(?:したい|できますか)?|探して(?:います|る)|"
    r"下さい|ください|見たい|入手したい|どこ(?:ですか)?|リンク(?:はありますか|を教えてください)?|"
    r"はどこ(?:ですか)?|がありますか|はありますか))?\s*[。？?！!]*$"
)
_PROTOCOL = re.compile(r"协议(?:规范|规格书)|\bprotocol\s+specifications?\b", _FLAGS)
_PAGE = re.compile(
    r"(?:产品)?页(?:面)?(?:里|上|中)的?|(?<![a-z])(?:on|from)\s+(?:the\s+)?product page\b", _FLAGS
)
_ID = re.compile(r"\b[a-z][a-z0-9-]*[0-9][a-z0-9-]*\b", _FLAGS)
_TOPIC = re.compile(
    r"为什么|如何|怎么|参数|内容|地址|波特率|多少|命令|第.+页|\b(?:how|what|which|baud|command)\b",
    _FLAGS,
)


def component_sheet(q):
    """Recognize a request for a component document, never a question about it."""
    if len(q) > 2048 or _TOPIC.search(q):
        return None
    if match := _SHEET.search(q):
        if not _ID.search(q[: match.start()]):
            return None
        text = q[: match.start()].replace("の", " ").replace("タッチ", "触控")
        # A kana modifier that was not understood must not be discarded by
        # the Latin/CJK catalog tokenizer and broaden a hardware request.
        if re.search(r"[\u3040-\u30ff]", text):
            return None
        if match["name"].startswith("インター"):
            text += " 接口协议"
        return text
    if _PROTOCOL.search(q) and _PAGE.search(q) and re.search(r"\bPDF\b", q, _FLAGS):
        # A product page can cite an IC specification outside its embedded
        # communications chapter. Keep the title terms and the requested PDF.
        return _PAGE.sub(" ", q)
    return None


def delivery(q):
    """Strip bounded wording. Never remove free-text prefixes or identifiers."""
    text = re.sub(
        r"^(?:我)?(?:正在|在|想|要|准备)(?:绘制|画|做|设计)(?:外壳|机壳|外框|壳子)\s*[,，。]\s*", "", q
    )
    text = re.sub(r"(?<![\u3400-\u9fff])求(?=\s|[a-zA-Z0-9]|主板|底座|原理图)", " ", text)
    text = re.sub(r"(?:单独|另外)?有(?:一)?(?:张|份)(?=\s*(?:原理图|电路图|尺寸图))", " ", text)
    text = re.sub(
        r"(?:[,，]\s*)?(?:(?:能|可以|能不能|能否)?(?:给我|发我|提供)(?:一个|一下)?|有|的)?"
        r"(?:在哪[里儿]?下(?:载)?|(?:下载)?链接|下载地址)(?:吗|么)?\s*[。？?！!]*$",
        " ",
        text,
    )
    return text


_FILE = re.compile(
    r"\b(?:pdf|zip|bin|kicad|manual|datasheet|schematic)\b|"
    r"证书|压缩包|驱动包|附件|手册|规格书|说明书|封装文件|データシート|回路図|电路图|原理图",
    _FLAGS,
)
_DELIVERY = re.compile(
    r"给|下载|找|发我|在哪|有(?:没有)?附件|有没有|有(?:原理图|电路图)|有\s*(?:整包\s*)?(?:pdf|zip)|哪份|哪一版|想要|求|取回|列的|那份|去哪|下它|直接下|"
    r"探して|入手|ください|ダウンロード|\b(?:where|download|need|send|share|get|linked)\b",
    _FLAGS,
)
_INFORMATION = re.compile(
    r"根据|依据|参考(?!表)|对照|按照|请教|读完|阅读|说明一下|示例|用法|方法|参数|教えて|"
    r"引脚(?!图)|哪[些个种]|多大|配线|接线|要接|手順|使い方|怎么|\buiflow[0-9.]*\b|"
    r"(?:手册|原理图|规格书|电路图|回路図|datasheet|manual|pdf)\s*(?:中|里|内)|"
    r"(?<!下载)地址|初始化|步骤|教程中|命令码|为什么|如何|怎样|是否|能不能用|哪一?页|第\s*\d+\s*页|"
    r"多少|有哪些|什么|是多少|支持|[电功]压|电流|是什么|"
    r"\b(?:what|why|how|does|compatible|supported|examples?|using|based on|according to|page [0-9])\b",
    _FLAGS,
)


def requested(q):
    """Delivery cues supplement, never displace, ordinary evidence routing."""
    return bool(_FILE.search(q) and _DELIVERY.search(q) and not _INFORMATION.search(q))


# Consume grammatical framing in the original language. Keep unrecognized
# qualifiers (including Chinese part names) until checked against the label.
_ENGLISH = re.compile(
    r"(?<![a-z0-9_.+/-])(?:can (?:i|you)|where(?:['’]s| is)?|linked (?:from|under|on)|"
    r"i|want|need|please|could|you|show|download|find|get|for|as|a|an|the|with|"
    r"listed|under|from|give|me|send|link|to|of|pdf)(?![a-z0-9_+/-]|\.[a-z0-9])",
    _FLAGS,
)
_JAPANESE = re.compile(
    r"資料にある|にある|入手できますか|ダウンロードできますか|探しています|ください|を|で|の"
)
_CONTEXT = re.compile(
    r"^(?:我)?(?:想|在|要)?(?:画|做|开个|核对)(?:pcb|贴片板|接插件|接口|支架|外壳)[，,、 ]*|"
    r"(?:我在查|想看看|开个|给)\s*(?:的)?(?:安装槽|电源走线|板子怎么接|配扫码模式)(?:的)?[，, ]*|"
    r"(?:那套板子|分板)(?=那个|的)|不同材料的(?=\s*发射率)|"
    r"[，。；,;?？]\s*(?:(?:我)?只(?:要)?画(?:核心板|主板)?(?:外壳|支架)|"
    r"(?:同事)?(?:没说|没标|手头没标)(?:要|是)?哪块(?:板)?的?|"
    r"(?:暂时)?看不到固件版本|我只知道外壳上的版本|忘记(?:了)?具体(?:标题|名称)了?)"
    r"(?=\s*[,，。；;?？!！]|$)",
    _FLAGS,
)
_ACTIONS = re.compile(
    r"能确定(?:我该拿|要|是)?哪份|有几份|哪一版|能不能|可以|有没有|哪能|去哪[里儿]?|在哪[里儿]?|"
    r"给我|帮我|发我|能给|拿到|查找|想看|看看|麻烦|提供|找[下到]|找出来|找出|找一下|想用|"
    r"下载(?:入口|地址|链接)?|直接下|下那份|入手|一份|一张|那个|那份|那本|那套(?:板子)?|"
    r"(?:单独)?那块|刚拿到|放在一起|把|想|求|的|了|是|能|有|它|我|吗|你|要|查|发我|拿|给|找|下|在|用|和|请"
)
_PAGE_FILLERS = re.compile(
    r"产品(?:页(?:面)?|介绍)(?:里|上)?|页(?:面)?(?:里|上)?|下面|配套|文档|附件|原件|文件|图纸|"
    r"列(?:出)?|链接|挂|印|芯片|开机配置教程|(?<!一)张|(?<=\d)\s*年"
)
_WORDS = re.compile(r"[a-z0-9]+(?:[.+/-][a-z0-9]+)*|[\u3400-\u9fff]+", _FLAGS)


def qualifiers(text, t):
    text = _CONTEXT.sub(" ", text)

    # The slash can abbreviate a family of parts on the same manual. Check
    # each member separately, without shortening the actual component ID.
    def expand(m):
        parts = (m[2] + m[3]).split("/")
        if len(m[2]) < 3 or not all(len(p) == len(m[2]) for p in parts):
            return m[0]
        return " ".join(m[1] + part for part in parts)

    text = re.sub(
        r"(?<![a-z0-9+./_-])([a-z]+)(\d+)((?:/\d+)+)(?![a-z0-9+./_-])",
        expand,
        text,
        flags=_FLAGS,
    )
    text = t.kind.sub(" ", text)
    text = text.replace("寄存器表", "寄存器")
    if t.family == "dimension":
        text = text.replace("本体", " ")
    text = _ENGLISH.sub(" ", _JAPANESE.sub(" ", text))
    if re.search(r"[\u3040-\u30ff]", text):
        return None
    text = _PAGE_FILLERS.sub(" ", text)
    text = _ACTIONS.sub(" ", text)
    # Unparsed punctuation may be a substantive model suffix ("A1+").
    # Do not let tokenization silently strip it or a non-Latin qualifier.
    unknown = _WORDS.sub(" ", text)
    if re.search(r"""[^\s,.!?:;，。！？：；、'"“”‘’（）()《》「」]""", unknown):
        return None
    return _WORDS.findall(text)
