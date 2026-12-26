"""Separate literal PDF content from instructions and document identifiers."""

from __future__ import annotations

import re

from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
LOCATION = re.compile(
    r"第几页|哪(?:一|几|个)?页|页码|\b(?:(?:what|which)\s+(?:physical\s+)?pages?|"
    r"page number|point me to the page)\b",
    _FLAGS,
)
_ORDINAL = r"(?:[0-9０-９]{1,8}|[零〇一二两兩三四五六七八九十百千]{1,12})"
_NUMBER = rf"[+-]?{_ORDINAL}(?:\s*[-至到~、/,，]\s*{_ORDINAL})?"
PAGE = re.compile(
    rf"第\s*({_NUMBER})\s*[页頁]|"
    rf"(?:物理[页頁](?:[码碼])?|[页頁][码碼])\s*[#：:]?\s*({_NUMBER})|"
    r"(?<![a-z0-9_.+-])(?:page(?:\s+(?:no\.?|number))?(?:\s+|\s*[#:=]\s*)|pg?\.\s*)"
    r"([+-]?[0-9０-９]{1,8})(?![0-9０-９]|\.pdf\b)([a-z_]+|[./-][a-z0-9]+)?",
    _FLAGS,
)
_DIGITS = str.maketrans("零〇一二两兩三四五六七八九", "0012223456789")


def ordinal(match):
    """Invalid or ambiguous ordinals stay in the page route but can never match."""
    if match[4]:
        return 0
    raw = match[1] or match[2] or match[3]
    if raw.isdecimal():
        return int(raw)
    text = raw.translate(_DIGITS)
    if text.startswith("十"):
        text = "1" + text
    digits = re.fullmatch(r"(?:([1-9])千)?(?:([1-9])百)?(?:([1-9])十)?([1-9])?", text.replace("0", ""))
    if not digits:
        return 0
    places = digits.groups("0")
    # Require an explicit zero for a skipped place. In speech 一百二
    # might mean 102 or 120, neither of which should be silently selected.
    canonical = "".join(
        d + u if d != "0" else "0" for d, u in zip(places, ("千", "百", "十", ""), strict=True)
    )
    if re.sub("0+", "0", canonical.strip("0")) != text:
        return 0
    return int("".join(places))


_QUOTED = re.compile(
    r'“([^”]+)”|「([^」]+)」|『([^』]+)』|"([^"]+)"|\x60([^\x60]+)\x60|‘([^’]+)’',
)
# Control sequences use isolated letters as operands. They are not articles
# or separate keywords and cannot be reordered across a technical page.
_PACKET = re.compile(
    r"(?<![a-zA-Z0-9_.+-])([A-Z]{2,8}(?:[ \t]+[A-Za-z0-9]){2,6})(?![A-Za-z0-9_+]|[.-][A-Za-z0-9])"
    r"(?:\s*(?:指令|命令)(?!格式|语法))?"
)
_AT_FORM = re.compile(r"(?<![a-z0-9_])at\+[a-z0-9_]+=(?:\?|[+-]?\d+(?:,\d+)*(?![a-z0-9_,.]))", _FLAGS)
_AT_TEST = re.compile(
    r"(?<![a-z0-9_.+-])(at\+[a-z0-9_]+)(?:\s+test\s+command\b|\s*的?\s*测试(?:指令|命令))",
    _FLAGS,
)
_LITERAL_REQUEST = re.compile(
    r"(?<=页)\s*[里上中]?\s*有|(?:是否\s*)?(?:提及|提到|包含|写有|能找到|有没有)(?:了|过)?|"
    r"\b(?:mentions?|contains?|includes?)\b",
    _FLAGS,
)
_JOIN = re.compile(r"(?<!校验)(?<!饱)和|与|以及|、|\band\b", _FLAGS)
# Strip only conversational scaffolding. Numbers, part numbers and versions
# on *either* side of a page number still require an exact binding.
_INSTRUCTIONS = re.compile(
    r"帮忙找找|帮忙找|给到|能给到?|想看|能查到|查到|"
    r"请提供|提供|帮我看|查询|能不能|找找|翻一下|(?:能|可以)?告诉我|"
    r"\b(?:i(?:'m| am)? looking for|i need to|can (?:i|you)|please show me|tell me|look up|pull up|from the)\b|"
    r"请问|麻烦(?:你)?|请|(?:能不能|能否|可以|可否|能)?帮(?:忙|我)|给我|想要?|"
    r"查阅|看看|阅读|打开|核对|定位|查找|查看|(?:应该|该)?翻到|跳到|显示|查一下|看一下|"
    r"原文|正文|内容|文件|原件|原图|物理页|资料|文档|出处|一下|看(?!门狗)|读(?!取|数|写)|"
    r"能否|可以|吗|中的|里面|里的|的|里|中|从(?!机)|在|上(?!电|拉|升)|把|我|"
    r"\b(?:could|would|you|please|open|read|from|in|the|show|on|of|me|for|give|with|"
    r"get|display|check|find|physical|original|text(?! mode)|contents?|file|document|turn to)\b",
    _FLAGS,
)
_MENTIONS = re.compile(
    r"是否(?:有|包含|提到|写有)|有(?:没有|无)|(?:能|可(?:以)?)?找到|标(?:明|出)|解释|能见到|"
    r"列(?:了|有)|给(?:出|了)|关于|位于|所在|(?:能|可以)?看到|提起|写明|调用|"
    r"(?:提到|写到|写着|引用|提及|标注|列出|描述|说明|介绍|讲到|(?<![大小读])写(?!入)|讲|画|包含|出现|包括)(?:了|过)?|"
    r"\b(?:has|mentions?|contains?|lists?|appears?|includes?|describes?|shows?|features?|"
    r"explains?|gives?|introduces?|covers?(?=\s+[a-z0-9])|trace|look up|discusses|talks? about)\b",
    _FLAGS,
)
_REQUEST_WORDS = re.compile(
    r"(?:用户|使用|数据|操作|安装|开发|指令|命令)?手册|规格书|原理图|电路图|同时|一起|关于|"
    r"(?:(?:串口|数据|总线)?(?:通信|通讯|控制)?)协议|证书|应用文档|表格|示例|这(?:个|里|一节|节)|"
    r"这两(?:个|处)|两个|一共|具体|有关于|完整|应该|应当|请帮忙|"
    r"有|了|第|是|(?<!校验)(?<!饱)和|与|以及|及|"
    r"\b(?:is|are|do|does|did|and|a|an|that|there|any|this|which|what|where|"
    r"schematics?|data[ -]?sheets?|manuals?|user|protocols?|guides?|pdf|i|it|should|about|"
    r"could|to|exactly|how|please|for|also|these|this|them|we)\b",
    _FLAGS,
)
_HAN = r"[\u3400-\u9fff]"
_SPACED_HAN = re.compile(rf"(?<={_HAN})\s+|\s+(?={_HAN})")
_BRACKETS = re.compile(r" *([()[\]{}]) *")


def quoted(q):
    """Keep quoted technical phrases out of filename, role and model parsing."""
    phrases = []

    def keep(match):
        value = match[0][1:-1].strip()
        if not value or re.search(r"\.pdf\b", value, _FLAGS):
            return match[0]
        phrases.append(value)
        return " "

    text = _QUOTED.sub(keep, q)
    if not phrases and (marker := _LITERAL_REQUEST.search(text)):
        # In "does A.pdf page 3 mention X?" X is page content even if X
        # is also a known SKU or appears in the filename. Preserve stop words
        # inside the label, and never eat a following document/page clause.
        before, value = text[: marker.start()], text[marker.end() :].strip()
        value = value.strip(" ：:")
        if not value.endswith("=?"):
            value = re.sub(r"(?:了?[吗么])?[。？.!！?]+$|了?[吗么]$", "", value).strip()
        if (
            value
            and len(value) <= 128
            and not _AT_TEST.fullmatch(value)
            and (
                not marker[0].strip().endswith("有")
                or any(m.end() == len(before.rstrip()) for m in PAGE.finditer(before))
            )
            and (
                re.search(r"\.pdf\b", before, _FLAGS) or LOCATION.search(before) or PAGE.search(before)
            )
            and not re.search(r"\.pdf\b|页|[,，;；]|\bpage\b", value, _FLAGS)
        ):
            text = before
            value = re.sub(r"^both\s+", "", value, flags=_FLAGS)
            phrases.extend(v.strip() for v in _JOIN.split(value) if v.strip())

    return text, tuple(dict.fromkeys(phrases))


def packets(text, phrases):
    """Preserve short opcodes after filenames and product names are bound."""
    phrases = list(phrases)

    def packet(m):
        phrases.append(" ".join(m[1].split()))
        return " "

    text = _PACKET.sub(packet, text)
    return text, tuple(dict.fromkeys(phrases))


def exact_packets(phrases):
    # In command sets a lower-case operand can be a distinct operation.
    return {
        i: re.compile(
            r"(?<![a-zA-Z0-9_.+-])" + r"\s+".join(phrase.split()) + r"(?![a-zA-Z0-9_+]|[.-][a-zA-Z0-9])"
        )
        for i, phrase in enumerate(phrases)
        if (m := _PACKET.fullmatch(phrase)) and m[1] == phrase
    }


def clauses(text):
    return _JOIN.split(text)


def words(text, token):
    """Keep the command form intact even when the FTS index splits punctuation."""
    # The test form of an extended AT command ends in =?. Treat this
    # description as one operand, never as unrelated occurrences of "test"
    # and "command" on a page containing the write form. Quotes bypass this.
    text = _AT_TEST.sub(r"\1=?", text)
    if not _AT_FORM.search(text):
        return token.findall(text)
    return re.findall(_AT_FORM.pattern + "|" + token.pattern, text, _FLAGS)


def normalized(text):
    """Ignore typesetting spaces while preserving every bracket and operator."""
    text = _BRACKETS.sub(r"\1", " ".join(fold(text).split()))
    return _SPACED_HAN.sub("", text)


def literal(phrase):
    """Never join unrelated English words or match fragments of identifiers."""
    phrase = normalized(phrase)
    start = r"(?<![a-z0-9_])" if re.match(r"[a-z0-9_]", phrase) else ""
    end = r"(?![a-z0-9_])" if re.search(r"[a-z0-9_]$", phrase) else ""
    if re.fullmatch(r"[a-z0-9_.+-]+", phrase) and re.search(r"\d|_|\+", phrase):
        start = r"(?<![a-z0-9_.+-])"
        end = r"(?![a-z0-9_+]|[.-][a-z0-9])"
    if _AT_FORM.fullmatch(phrase):
        start = r"(?<![a-z0-9_.+-])"
        end = r"(?![a-z0-9_+]|\s*,|[.-][a-z0-9])"
    return re.compile(start + re.escape(phrase) + end, re.ASCII)


_PLURAL = re.compile(r"(pins?|functions?|commands?|registers?|ports?|channels?|signals?)", re.ASCII)


def variants(term):
    """A generic English plural is not a separate part number."""
    if _PLURAL.fullmatch(term):
        return (term.rstrip("s"), term.rstrip("s") + "s")
    return (term,)


def word(term):
    if _AT_FORM.fullmatch(term):
        # Spacing around a printed assignment can differ. Its operand,
        # test marker and argument boundaries must remain identical.
        return re.compile(literal(term).pattern.replace("=", r"\s*=\s*"), re.ASCII)
    if re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)+", term, re.ASCII):
        # Altium prints a numbered sheet name as e.g. A6-USB_BRIDGE.SchDoc.
        # Only an unquoted whole stem can match this form.
        sheet = (
            r"(?<![a-z0-9_.+-])[a-z][0-9]{1,3}-" + re.escape(term) + r"\.sch(?:doc)?(?![a-z0-9_.+-])"
        )
        return re.compile(literal(term).pattern + "|" + sheet, re.ASCII)
    return re.compile("|".join(literal(v).pattern for v in variants(term)))


def mentions(text):
    """Treat words after a request for printed content as evidence, not a filename."""
    return bool(_MENTIONS.search(text))


def focus(text):
    text = re.sub(r"页码(?:是)?多少|(?:原理图|电路图)(?:里|上|中)?查(?!看|询|找)", " ", text)
    text = re.sub(r"(?<=[a-zA-Z0-9])\s*这颗芯片|(?<=[a-zA-Z0-9])\s*接线(?=是?在(?:哪|\s))", " ", text)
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
    r"数据手册|手册|规格书|说明书|指南|文档|协议|证书|资料|寄存器|"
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
    prefix = LOCATION.sub(lambda m: " " * len(m[0]), text[: marker.start()])
    if len(_LABEL.findall(prefix)) > 32:
        return rows, text

    def bound(match):
        nonlocal rows
        token = match[0].casefold()
        # Title words never replace a target named after the document.
        title = token.isalpha() and len(token) >= 3 and bool(focus(token).strip())
        if _MENTIONS.search(prefix[: match.start()]):
            return match[0]
        if not (
            _BUS.fullmatch(token)
            or title
            or (len(token) >= 3 and re.search(r"[a-z]", token) and re.search(r"\d", token))
        ):
            return match[0]
        if token == "can" and not re.match(
            r"\s*(?:总线|通讯|通信|协议|bus|protocol)", text[match.end() :], _FLAGS
        ):
            return match[0]
        if _VERSION.fullmatch(token):
            return match[0]
        boundary = r"[a-z0-9]" if title or _BUS.fullmatch(token) else r"[a-z0-9+.-]"
        pattern = re.compile(
            r"(?<!" + boundary + ")" + re.escape(token) + r"(?!" + boundary + ")", _FLAGS
        )

        def named(row):
            subject = row.get("subject") or ""
            if (
                not title
                and not _BUS.fullmatch(token)
                and _LABEL.fullmatch(subject)
                and re.search(r"\d", subject)
                and not pattern.search(subject)
            ):
                # A filename stem cannot override a different declared part.
                # Leave the term for exact matching against the printed page.
                return False
            return any(
                pattern.search(label or "")
                for label in (
                    subject,
                    row.get("media", {}).get("label"),
                    (row.get("filename") or "")[:-4],
                )
            )

        candidates = [r for r in rows if named(r)]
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
