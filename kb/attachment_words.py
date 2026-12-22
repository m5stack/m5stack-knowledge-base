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
