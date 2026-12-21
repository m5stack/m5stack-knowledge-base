"""Separate literal PDF content from instructions and document identifiers."""

from __future__ import annotations

import re

from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
LOCATION = re.compile(
    r"第几页|哪(?:一|几|个)?页|页码|\b(?:(?:what|which)\s+(?:physical\s+)?pages?|page number)\b",
    _FLAGS,
)
_QUOTED = re.compile(
    r'“([^”]+)”|「([^」]+)」|『([^』]+)』|"([^"]+)"|\x60([^\x60]+)\x60|‘([^’]+)’',
)
# Strip only conversational scaffolding. Numbers, part numbers and versions
# on *either* side of a page number still require an exact binding.
_INSTRUCTIONS = re.compile(
    r"帮忙找找|帮忙找|给到|能给|想看|能看到|可以看到|标出|能查到|查到|查阅|看一下|"
    r"请提供|提供|一下子|帮我看|查询|查一下|能不能|帮忙|找找|"
    r"\b(?:i(?:'m| am)? looking for|i need to|can i|please show me|look up|pull up|from the)\b|"
    r"请问|麻烦(?:你)?|请|(?:能不能|能否|可以|可否|能)?帮(?:忙|我)|给我|想要?|"
    r"查阅|看看|阅读|打开|核对|定位|查找|查看|翻到|跳到|显示|查一下|看一下|"
    r"原文|正文|内容|文件|原件|原图|物理页|资料|文档|出处|一下|看(?!门狗)|读(?!取|数|写)|"
    r"能否|可以|吗|中的|里面|里的|的|里|中|从(?!机)|在|上(?!电|拉|升)|把|我|"
    r"\b(?:could|can|would|you|please|open|read|from|in|the|show|on|of|me|for|give|"
    r"get|display|check|find|physical|original|text|contents?|file|document|pull up|turn to)\b",
    _FLAGS,
)
_MENTIONS = re.compile(
    r"是否(?:有|包含|提到|写有)|有(?:没有|无)|(?:能|可(?:以)?)?找到|标(?:明|出)|解释|能见到|"
    r"列(?:了|有)|给(?:出|了)|关于|位于|所在|(?:能|可以)?看到|提起|写明|"
    r"(?:提到|写到|写着|引用|提及|标注|列出|描述|说明|介绍|讲到|写(?!入)|讲|画|包含|出现|包括)(?:了|过)?|"
    r"\b(?:mentions?|contains?|lists?|appears?|includes?|describes?|shows?|features?|"
    r"explains?|gives?|introduces?|covers?|trace|look up|discusses|talks? about)\b",
    _FLAGS,
)
_REQUEST_WORDS = re.compile(
    r"(?:用户|使用|数据|操作|安装|开发)?手册|规格书|原理图|电路图|同时|一起|关于|"
    r"(?:(?:串口|数据|总线)?(?:通信|通讯|控制)?)协议|应用文档|表格|示例|这(?:个|里|一节|节)|"
    r"这两(?:个|处)|两个|一共|具体|有关于|完整|应该|应当|请帮忙|"
    r"有|了|第|是|(?<!校验)(?<!饱)和|与|以及|及|"
    r"\b(?:is|are|do|does|did|and|a|an|that|there|any|this|which|what|where|"
    r"schematics?|data[ -]?sheets?|manuals?|user|protocols?|guides?|pdf|i|it|should|about|"
    r"can|could|to|exactly|how|please|for|also|these|this|them|we)\b",
    _FLAGS,
)
_HAN = r"[\u3400-\u9fff]"
_SPACED_HAN = re.compile(rf"(?<={_HAN})\s+|\s+(?={_HAN})")


def quoted(q):
    """Keep quoted technical phrases out of filename, role and model parsing."""
    phrases = []

    def keep(match):
        value = match[0][1:-1].strip()
        if not value or re.search(r"\.pdf\b", value, _FLAGS):
            return match[0]
        phrases.append(value)
        return " "

    return _QUOTED.sub(keep, q), tuple(dict.fromkeys(phrases))


def normalized(text):
    """PDF extractors often insert spaces between Chinese characters."""
    return _SPACED_HAN.sub("", " ".join(fold(text).split()))


def literal(phrase):
    """Never join unrelated English words or match fragments of identifiers."""
    phrase = normalized(phrase)
    start = r"(?<![a-z0-9_])" if re.match(r"[a-z0-9_]", phrase) else ""
    end = r"(?![a-z0-9_])" if re.search(r"[a-z0-9_]$", phrase) else ""
    return re.compile(start + re.escape(phrase) + end, re.ASCII)


def focus(text):
    text = LOCATION.sub(" ", text)
    text = _MENTIONS.sub(" ", text)
    return _REQUEST_WORDS.sub(" ", _INSTRUCTIONS.sub(" ", text))


def page_qualifier(text, phrases):
    """Empty means a plain page turn. None means an unbound qualifier."""
    words = focus(text)
    if not re.search(r"[a-z0-9\u3400-\u9fff]", words, _FLAGS):
        return ""
    if _MENTIONS.search(text) and not phrases:
        return words
    return None


# Only the clause identifying the document can contribute a title word.
# Quoted or post-title terms remain mandatory printed evidence.
_DOC = re.compile(
    r"数据手册|手册|规格书|说明书|指南|文档|协议|证书|资料|"
    r"\b(?:data[ -]?sheets?|manuals?|protocols?|guides?|application note)\b",
    _FLAGS,
)
_LABEL = re.compile(r"(?<![a-z0-9_+.-])[a-z0-9]+(?:[.+-][a-z0-9]+)*(?![a-z0-9_+.-])", _FLAGS)
_BUS = re.compile(r"uart|i(?:2|i)c|spi|rs[- ]?(?:232|485)|can|mqtt|http|esp-now|tcp|usb", _FLAGS)
_VERSION = re.compile(r"(?<![a-z0-9._+/-])v\d+(?:\.\d+)*(?:[a-z])?(?![a-z0-9._+-])", _FLAGS)


def heading_terms(rows, text):
    """Narrow document candidates without granting any model aliases.

    A chip or bus on the cover of a manual need not be repeated on the
    requested page. Its whole spelling must occur in the original's label.
    Never use this to resolve a numbered page, path or hardware revision.
    """
    marker = _DOC.search(text)
    if not marker:
        return rows, text
    prefix = text[: marker.start()]
    if len(_LABEL.findall(prefix)) > 32:
        return rows, text

    def bound(match):
        nonlocal rows
        token = match[0].casefold()
        if not (
            _BUS.fullmatch(token)
            or (len(token) >= 3 and re.search(r"[a-z]", token) and re.search(r"\d", token))
        ):
            return match[0]
        if token == "can" and not re.match(
            r"\s*(?:总线|通讯|通信|协议|bus|protocol)", text[match.end() :], _FLAGS
        ):
            return match[0]
        if _VERSION.fullmatch(token):
            return match[0]
        boundary = r"[a-z0-9]" if _BUS.fullmatch(token) else r"[a-z0-9+.-]"
        pattern = re.compile(
            r"(?<!" + boundary + ")" + re.escape(token) + r"(?!" + boundary + ")", _FLAGS
        )
        candidates = [
            r
            for r in rows
            if any(
                pattern.search(label or "")
                for label in (
                    r.get("subject"),
                    r.get("media", {}).get("label"),
                    (r.get("filename") or "")[:-4],
                )
            )
        ]
        if not candidates:
            return match[0]
        rows = candidates
        return " "

    lang = re.search(r"英文版?|中文版?|\b(?:english|chinese)\b", prefix, _FLAGS)
    if lang:
        english = lang[0].casefold() in {"english", "英文", "英文版"}
        code = r"en(?:glish)?|英文" if english else r"cn|zh(?:_cn)?|chinese|中文"
        pattern = re.compile(r"(?<![a-z0-9])(?:" + code + r")(?![a-z0-9])", _FLAGS)
        rows = [
            a
            for a in rows
            if pattern.search(a.get("filename") or "") or pattern.search(a.get("locale") or "")
        ]
        prefix = prefix[: lang.start()] + " " + prefix[lang.end() :]
    return_text = _LABEL.sub(bound, prefix) + text[marker.start() :]
    return rows, return_text


def editions(rows, text):
    """Resolve an explicit board edition only from published identity fields."""
    versions = set(_VERSION.findall(text.casefold()))
    if not versions:
        return rows, text
    if len(versions) != 1:
        return [], text
    version = versions.pop()

    def belongs(a):
        sku = fold(a.get("sku"))
        if not a.get("media", {}).get("grouped") and sku.endswith("-" + version):
            return True
        return any(
            fold(a.get(field)).removeprefix("v") == version[1:]
            for field in ("version", "hardware_version")
        )

    rows = [a for a in rows if belongs(a)]
    return rows, re.sub(r"旧版|历史版", " ", _VERSION.sub(" ", text))
