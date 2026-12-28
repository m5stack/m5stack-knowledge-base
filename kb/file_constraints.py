"""Keep a delivery condition with its file when punctuation separates the two."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import catalog

_FLAGS = re.ASCII | re.IGNORECASE
_SEP = re.compile(r"\s*[，,；;。、]\s*")
_FILE = re.compile(
    r"图片|相册|引脚图|原理图|尺寸图|文件|手册|图纸|[図图]片?|画像|"
    r"\b(?:files?|attachments?|manuals?|schematics?|drawings?|pictures?|images?|photos?|"
    r"pdf|png|jpe?g|gif|webp|xlsx|zip|stl|step|kicad_mod)\b",
    _FLAGS,
)
_PREFIX = re.compile(
    r"^(?:我?(?:只(?:需要|要|限|能是|接受)|仅(?:要|限|需|允许))|必须(?:是|为)?|限于|版本为|帮我找|"
    r"only\s+|(?:must be|require|requires|required)\s+)",
    _FLAGS,
)
_DENY = re.compile(
    r"^(?:不要|不需要|不用|排除|别给|除了?|(?:anything\s+)?except(?:\s+for)?\s+|"
    r"excluding\s+|do not (?:give|send)(?: me)?\s+|no\s+|not\s+)",
    _FLAGS,
)
_CONDITION = re.compile(r"如果只有\s*(.+?)\s*就(?:不(?:用|要)?发|算了)")
_SKIP = re.compile(r"没有就不发|没有就算了|不要其他图|不用其他图|没有的话就不用发")
_END = re.compile(r"(?:\s+only|\s*だけ|\s*的)$", _FLAGS)
_EXT = re.compile(
    r"\.?(pdf|png|jpe?g|gif|webp|bmp|svg|zip|stl|step|stp|kicad_mod)(?:\s*(?:格式|format|file))?",
    _FLAGS,
)
_VERSION = re.compile(
    r"(?:(硬件|hw|hardware)\s*)?(?:(?:版本|版次|version|rev(?:ision)?)\s*[:：=]?\s*)?"
    r"(v?[0-9]+(?:\.[0-9]+){0,7})\s*(?:这(?:一|个))?(?:版本?|版次)?",
    _FLAGS,
)
_SKU = re.compile(r"(sku\s*(?:必须是|只能是|[:：#=])?\s*)?([a-z][a-z0-9]*(?:[.+-][a-z0-9]+)*)", _FLAGS)
_ORDINAL = re.compile(
    r"第\s*[0-9零〇一二三四五六七八九十两]+\s*张|(?:the\s+)?(first|second|third|fourth|fifth)(?:\s+one)?",
    _FLAGS,
)


# Unknown ranges and compound restrictions must never get detached as an
# independent question. Only a completely recognized condition enables a file.
_LIMIT = re.compile(
    r"只(?:能|要|限|需|接受)|仅(?:限|要|需)|必须|不接受|需要的是|如果|型号(?:必须|只|[是为](?!\s*(?:什么|哪))|不|[:：])|"
    r"^(?:版本|硬件版|v[0-9]+\.[0-9]|sku\b|version\b)|"
    r"(?:不要|排除)\s*(?:[a-z0-9]|旧|新|版本|第)|"
    r"\b(?:require|except|excluding|only)\b",
    _FLAGS,
)
_QUESTION = re.compile(
    r"为什么|如何|怎么|多少|什么|是否|哪个|支持|多大|哪些|"
    r"\b(?:how|when|where|what|which|why|does|supports?)\b",
    _FLAGS,
)


def _condition(part):
    """Parse a whole clause. A second question must stay independently searchable."""
    if _SKIP.fullmatch(part):
        return "fallback", "", False
    negative = _DENY.match(part)
    if conditional := _CONDITION.fullmatch(part):
        text = conditional[1].strip()
        negative = True
    else:
        prefix = negative or _PREFIX.match(part)
        text = _END.sub("", part[prefix.end() :] if prefix else part).strip()
    if m := _EXT.fullmatch(text):
        return "ext", m[1].lower().replace("jpeg", "jpg"), bool(negative)
    if (
        (m := _VERSION.fullmatch(text))
        and len(m[2]) <= 128
        and ("." in text or not text.isdecimal() or text != part)
    ):
        return ("hardware_version" if m[1] else "version"), m[2], bool(negative)
    if (
        (m := _SKU.fullmatch(text))
        and len(m[2]) <= 80
        and (m[1] or text != part and any(c.isdigit() for c in m[2]))
    ):
        return "sku", m[2], bool(negative)
    if m := _ORDINAL.fullmatch(text):
        return "position", m[1] or text, bool(negative)
    return None


@dataclass
class Conditions:
    target: str
    include: dict
    exclude: list
    conflict: bool
    question: str | None = None

    def bind(self, query):
        filters = catalog._validate(query.filters)
        if self.conflict or any(
            k in filters and not catalog._equal(k, filters[k], v) for k, v in self.include.items()
        ):
            return None
        return query.model_copy(update={"q": self.target, "filters": {**filters, **self.include}})

    def accepts(self, row):
        # Apply the same gate to candidates supplied by a guide or by
        # linked evidence. Never substitute an unversioned attachment.
        for field, required in self.include.items():
            actual = catalog._skus(row) if field == "sku" else [catalog._value(row, field)]
            if not any(v and catalog._equal(field, v, required) for v in actual):
                return False
        for field, excluded in self.exclude:
            actual = catalog._requested_codes(row) if field == "sku" else [catalog._value(row, field)]
            if not actual or any(not v or catalog._equal(field, v, excluded) for v in actual):
                return False
        return True


def parse(q):
    if not q or not _SEP.search(q) or not _FILE.search(q):
        return None
    parts = _SEP.split(q.strip(" \t\r\n.,，;；。?!？！"))
    if len(parts) < 2:
        return None
    rest = []
    include = {}
    exclude = []
    positions = []
    conflict = False
    for part in parts:
        if not (clause := _condition(part)):
            if part:
                rest.append(part)
            continue
        key, value, negative = clause
        if key == "fallback":
            continue
        if key == "position":
            positions.append(value)
            conflict |= negative or len(positions) > 1
        elif negative:
            exclude.append((key, value))
        else:
            conflict |= key in include and not catalog._equal(key, include[key], value)
            include[key] = value
    targets = [p for p in rest if _FILE.search(p)]
    if len(targets) != 1:
        return None
    [target] = targets
    remaining = [p for p in rest if p != target]
    if not (include or exclude or positions):
        if not any(_LIMIT.search(p) and not _QUESTION.search(p) for p in remaining):
            return None
        conflict = True
    question = None
    if len(remaining) == 1 and _QUESTION.search(remaining[0]) and not _LIMIT.search(remaining[0]):
        question = remaining[0]
    elif remaining:
        conflict = True
    return Conditions(" ".join([target, *positions]), include, exclude, conflict, question)
