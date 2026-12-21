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
    r"请问|麻烦(?:你)?|请|(?:能不能|能否|可以|可否|能)?帮(?:忙|我)|给我|想要?|"
    r"查阅|看看|阅读|打开|核对|定位|查找|查看|翻到|跳到|显示|查一下|看一下|"
    r"原文|正文|内容|文件|原件|原图|物理页|资料|文档|出处|一下|看|读|"
    r"能否|能不能|可以|吗|中的|里面|里的|的|里|中|从|在|上|把|我|"
    r"\b(?:could|can|would|you|please|open|read|from|in|the|show|on|of|me|for|give|"
    r"get|display|check|find|physical|original|text|contents?|file|document|pull up|turn to)\b",
    _FLAGS,
)
_MENTIONS = re.compile(
    r"是否(?:有|包含|提到|写有)|有(?:没有|无)|(?:能|可(?:以)?)?找到|"
    r"(?:提到|写到|写着|引用|提及|标注|列出|描述|说明|介绍|讲到|写|讲|画|包含|出现|包括)(?:了|过)?|"
    r"\b(?:mentions?|contains?|lists?|appears?|includes?|describes?|shows?|features?)\b",
    _FLAGS,
)
_REQUEST_WORDS = re.compile(
    r"数据手册|使用手册|用户手册|手册|规格书|原理图|电路图|同时|一起|关于|"
    r"有|了|第|是|和|与|以及|及|"
    r"\b(?:is|are|do|does|did|and|a|an|that|there|any|this|which|what|where|"
    r"schematics?|data[ -]?sheets?|manuals?|pdf)\b",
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
