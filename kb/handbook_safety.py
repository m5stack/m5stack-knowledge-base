"""Local privacy review before releasing any handbook text to readers.

Inputs and discovered names are confidential. Never log matches or persist the
cross-page vocabulary. Run collect_mentions on all original pages, then pass
that vocabulary to both sanitizers. This does not clear attachments, determine
declassification or replace an operator's review of unfamiliar personal data.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

MARKER = "[REDACTED]"


class ReviewRequired(ValueError):
    """A page needs a separate review. Only return a fixed reason code."""


# Do not try to recover fields from binary or visually ambiguous text. PEMs,
# embedded attachments and opaque subscriptions need a decision on the original.
_REVIEW = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY|data:[a-z0-9.+/-]+(?:;[^,\r\n]*)?;base64,"
    r"|(?:^|\s)[a-z0-9+/]{180,}={0,2}(?![a-z0-9])"
)
_EMAIL = re.compile(
    r"(?i)(?<![a-z0-9_.+-])[a-z0-9_.+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,63}"
    r"(?![a-z0-9_-])"
)
# A handle can be followed by its alias in parentheses. Preserve package version
# separators ("name @ 1.0") and dates, which do not designate people.
_MENTION = re.compile(
    r"[@＠](?P<name>[\u3400-\u9fff]{2,4}(?=[^\u3400-\u9fff]|$)|[A-Za-z][\w.-]{1,39})"
    r"(?:[ \t]*[(（][ \t]*(?P<alias>[a-zA-Z][a-zA-Z0-9._ -]{0,47})[ \t]*[)）])?",
    re.ASCII,
)
_HANDLE = re.compile(r"[@＠](?:[\u3400-\u9fff]{1,4}|[A-Za-z_][\w.-]{0,63}|\d{5,})", re.ASCII)
_PREFIX = re.compile(
    r"(?i)(?<![a-z0-9])(?:(?:sk-|kb_|gh[pousr]_|glpat-|github_pat_|hf_|xox[baprs]-)"
    r"[a-z0-9._-]{8,}|(?:AKIA|ASIA|LTAI|AIza|AKID)[A-Za-z0-9-]{16,}"
    r"|eyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}\.[a-z0-9_-]{8,})"
)
_URI = re.compile(
    r"""(?i)(?:[a-z][a-z0-9+.-]{1,18}(?::|%3a|%253a)(?://|%2f%2f|%252f%252f)|"""
    r"""(?:^|(?<=[\s(<]))//[a-z0-9._-]+/)[^\s<>"'\x60）)，。；、|]+"""
)
_USER_PATH = re.compile(
    r"""(?i)(?:[a-z]:)?[/\\](?:users|home)[/\\][^/\\\x60"'\n\r|，。；、]+[/\\][^\s\x60"'，。；、|）)]+"""
)
_QUOTED_PATH = re.compile(
    r"""(?i)(["'\x60])(?P<value>(?:[a-z]:[/\\]|\\\\|file:///|/|\~/)[^"'\x60\r\n]+)\1"""
)
_SSH = re.compile(
    r"(?i)\b(?:ssh|scp|rsync)\s+(?:-\S+[ \t]+)*(?P<value>[a-z_][.a-z0-9_-]*@[a-z0-9._-]+(?::\S+)?)"
)
_PATH = re.compile(
    r"""(?i)(?:[/\\](?:users|home|root|private|volumes|opt|var|etc|srv|tmp|mnt)[/\\]"""
    r"""|[a-z]:[/\\]|\\\\[a-z0-9_.-]+\\|~[/\\])[^\s\x60"'，。；、|）)]+"""
)
_NETWORK = re.compile(
    r"(?i)(?<![a-z0-9_.])(?:[a-z0-9_-]+\.)+(?:internal|intranet|corp|lan|local)"
    r"""(?::\d+)?(?:/[^\s\x60"'，。；、|）)]*)?(?![a-z0-9_.-])"""
)
_ADDRESS = re.compile(
    r"(?i)(?<![a-z0-9])(?:\[(?P<bracket>[a-f0-9:]+)\]|"
    r"(?P<v4>(?:\d{1,3}\.){3}\d{1,3})|(?P<v6>[a-f0-9:]*:[a-f0-9:]+:[a-f0-9:]+))"
    r"""(?::\d{1,5})?(?:/[^\s\x60"'，。；、|）)]*)?(?![a-z0-9])"""
)
_MAC = re.compile(r"(?i)(?<![a-f0-9])(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}(?![a-f0-9])")
_REMOTE_USER = re.compile(r"(?i)(?<![\w.-])[a-z_][a-z0-9._-]{0,60}@(?=\d{1,3}\.|\[?[0-9a-f]*:)")
_CONTACT = re.compile(
    r"(?<!\d)(?:(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}|0\d{2,3}[- ]\d{7,8}"
    r"|\+\d{1,3}[- ](?:\d[- ]?){7,13}\d"
    r"|[1-9]\d{5}(?:19|20)\d{9}[\dxX])(?!\d)"
)
_FIELD = (
    r"(?:(?<![a-z0-9])(?:[a-z0-9_-]{0,36}(?:token|passwd|password|secret|api[-_ ]?key|"
    r"access[-_ ]?key(?:[-_ ]?id)?|passphrase|auth[-_ ]?key|appkey|appskey|nwkskey|private[-_ ]?key|"
    r"client[-_ ]?id|session[-_ ]?id)|key|cookie|authorization|auth|pwd|psk|username|user|login|"
    r"ssid|bssid|account|invite|contact|email|phone|imsi|imei|iccid|eui|serial|device[-_ ]?id|sn)"
    r"(?![a-z0-9_-])|账[号户]|帐[号户]|账号名|登录名|用户名|姓名|联系人|手机号?|电话|邮箱|微信号|QQ号|"
    r"密[码碼钥]|口令|秘钥|令牌|(?:授权|验证|提取|邀请|订阅)码|(?:网络)?订阅|序列号|工号|身份证号)"
)
_FIELD_ONLY = re.compile(_FIELD, re.IGNORECASE)
_PAIR = re.compile(
    r"(?i)(?:账[号户]|帐[号户]|用户名|user(?:name)?|account)[ \t]*(?:[/、和及]|and)[ \t]*"
    r"(?:密码|口令|pass(?:word)?)[ \t]*(?:分别)?(?:为|是|[:：=])[ \t]*"
    r"([^\s，,、/和；。]+)[ \t]*(?:[/,，、和]|and)[ \t]*([^\s，,、；。]+)"
)
_BASIC = re.compile(r"(?i)(?<![a-z0-9])basic[ \t]+(?P<value>[a-z0-9+/]{8,}={0,2})(?![\w.-])")
_HEADER = re.compile(
    r"(?im)^(?:[ \t]*[>*-]?[ \t]*)(?:cookie|set-cookie|authorization)[ \t]*:[ \t]*"
    r"(?P<value>[^\n\r]+)(?=\r?$)"
)

_PEOPLE = re.compile(
    r"(?i)(?:联系人|姓名|contact|owner|employee)[ \t]*[:：=][ \t]*(?P<value>[^\r\n,，。；;|）)]+)"
)
_SPACED = re.compile(
    r"(?i)(?:密钥|密码|口令|令牌|微信号|QQ号|提取码|(?:网络)?订阅)[ \t]+(?P<value>[a-z0-9/+:@._-]{3,})"
)
_ASSIGN = re.compile(
    rf"""(?i)(?:{_FIELD})["'\x60*]*[ \t]*(?:[:=：]|(?:分别)?(?:是|为))[ \t]*"""
    r"""(?:(?:Basic|Bearer|Token)[ \t]+)?(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|\x60[^\x60\r\n]*\x60|"""
    r"""“[^”\r\n]*”|[^\s"，。；、|）)\]},;]+)"""
)
_AUTH = re.compile(
    r"""(?i)(?:(?<![a-z0-9])(?:bearer|password|passwd|api[-_]?key|token|--?(?:user|password|token|api-key|u))"""
    r"""[ \t]+)(?P<value>[a-z0-9/+:@._=-]{3,})"""
)
_PLACEHOLDER = re.compile(
    r"(?i)^(?:\[REDACTED\]?|\$\{?[a-z0-9_.-]+}?|[*•]{3,}|null|true|false|none|无|不适用)$"
)
_RISK = re.compile(
    r"(?i)(?:[?&#;]|\b)(?:[a-z0-9_-]{0,36}(?:token|secret|password|signature|credential)|"
    r"sig|ticket|jwt|auth|session|apikey|api_key|subscribe|subscription|user|accesskeyid)="
)


def _check(text):
    if len(text) > 1_048_576:
        raise ReviewRequired("oversized_input")
    if any(
        (unicodedata.category(ch) in ("Cc", "Cf", "Cs") and ch not in "\n\t\r\ufeff") for ch in text
    ):
        raise ReviewRequired("ambiguous_text")
    if _REVIEW.search(text):
        raise ReviewRequired("private_material")


def _decode(data):
    try:
        text = data.decode("utf-8")
    except (AttributeError, UnicodeDecodeError):
        raise ReviewRequired("invalid_input") from None
    _check(text)
    return text


def collect_mentions(pages):
    """Derive a transient set of reader mentions from an iterable of UTF-8 bytes."""
    names = set()
    for data in pages:
        for line in _decode(data).splitlines():
            without_links = _EMAIL.sub("", _URI.sub("", line))
            for m in _MENTION.finditer(without_links):
                names.update(v.strip() for v in m.groups() if v and len(v.strip()) >= 2)
    if len(names) > 4096:
        raise ReviewRequired("identity_review")
    return frozenset(names)


def _marked(value):
    word = value.strip(" \t\"'\x60*“”")
    return word and not _PLACEHOLDER.fullmatch(word) and MARKER not in word


def _table_values(lines):
    columns = set()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            columns.clear()
            continue
        cells = [cell.strip(" *\x60\t") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        fields = {i for i, cell in enumerate(cells) if _FIELD_ONLY.fullmatch(cell.rstrip("：:"))}
        if i + 1 < len(lines) and re.fullmatch(r"[ :|\t-]+", lines[i + 1]) and "|" in lines[i + 1]:
            columns = fields
        elif columns:
            yield from (cells[j] for j in columns if j < len(cells))
        elif fields == {0} and len(cells) == 2:
            yield cells[1]


def _linked_values(text):
    """A copied credential can also occur separately from its URL."""
    for link in _URI.finditer(text):
        try:
            url = urlsplit(unquote(unquote(link[0])))
            for item in (url.username, url.password):
                if item:
                    yield item
            for part in (url.query, url.fragment):
                for name, value in parse_qsl(part, max_num_fields=128):
                    if _RISK.search(name + "=") or name.casefold() in {
                        "key",
                        "code",
                        "sid",
                        "uid",
                        "invite",
                    }:
                        yield value
            if path := re.search(
                r"(?i)/(?:s|sub|subscribe|subscription|share|invite|auth|hooks?)/([^/]+)", url.path
            ):
                yield path[1]
        except ValueError:
            raise ReviewRequired("ambiguous_link") from None


def _sensitive_values(lines):
    yield from _table_values(lines)
    pending = False
    for line in lines:
        if not line.strip():
            continue
        for pair in _PAIR.finditer(line):
            yield from (v.strip("*\x60") for v in pair.groups())
        for pattern in (_ASSIGN, _AUTH, _BASIC, _PEOPLE, _SPACED, _SSH, _QUOTED_PATH):
            for m in pattern.finditer(line):
                yield m["value"].strip(" \t\"'\x60*“”")
        if pending:
            literal = line.strip("*\x60 \t")
            if not literal or len(literal) > 256 or "|" in literal:
                raise ReviewRequired("ambiguous_field")
            yield literal
        pending = bool(re.fullmatch(rf"(?i)[ \t]*{_FIELD}[ \t]*[:=：][ \t]*", line))


def _private_address(match):
    try:
        ip = ipaddress.ip_address(match["v4"] or match["v6"] or match["bracket"])
    except ValueError:
        return match[0]
    return MARKER if ip.is_private or ip.is_loopback or ip.is_link_local else match[0]


def _literals(words):
    terms = []
    for word in sorted(set(words), key=lambda w: (-len(w), w)):
        if not _marked(word):
            continue
        if len(word) > 512 or len(terms) > 4096 or "\n" in word or "\r" in word:
            raise ReviewRequired("ambiguous_field")
        token = re.escape(word)
        if word.isascii() and word.isalnum():
            token = r"(?<![a-zA-Z0-9])" + token + r"(?![a-zA-Z0-9])"
        terms.append(token)
    return re.compile("|".join(terms), re.IGNORECASE) if terms else None


def _screen(text, mentions):
    _check(text)
    clean = _URI.sub(MARKER, text)
    values = [*_linked_values(text), *_sensitive_values(clean.splitlines())]
    values.extend(m["value"] for m in _HEADER.finditer(clean))
    literals = _literals(values)
    if literals:
        clean = literals.sub(MARKER, clean)
    for pattern in (_EMAIL, _PREFIX, _USER_PATH, _PATH, _NETWORK, _MAC, _CONTACT, _REMOTE_USER):
        clean = pattern.sub(MARKER, clean)
    clean = _ADDRESS.sub(_private_address, clean)
    # Keep handles together with their parenthesized aliases. Bare names can
    # occur in other linked pages with no @ or e-mail address of their own.
    clean = _MENTION.sub(MARKER, clean)
    names = _literals(mentions)
    if names:
        clean = names.sub(MARKER, clean)
    clean = _HANDLE.sub(MARKER, clean)
    clean = clean.replace("@" + MARKER, MARKER).replace("＠" + MARKER, MARKER)
    decoded = unquote(unquote(clean))
    if any(
        not decoded[m.end() :].lstrip(" \t'\"\x60").startswith(MARKER) for m in _RISK.finditer(decoded)
    ):
        raise ReviewRequired("ambiguous_credential")
    if clean.count("\n") != text.count("\n") or clean.count("\r") != text.count("\r"):
        raise ReviewRequired("line_change")
    return clean


def sanitize(page: dict, data: bytes, *, mentions=()) -> tuple[bytes, int]:
    """Return UTF-8 Markdown and the number of new markers. Never mutate the input."""
    text = _decode(data)
    words = set(mentions) | collect_mentions([data])
    cleaned = _screen(text, words)
    if _screen(cleaned, words) != cleaned:
        raise ReviewRequired("ambiguous_mask")
    return cleaned.encode("utf-8"), cleaned.count(MARKER) - text.count(MARKER)


def sanitize_label(value: str, *, mentions=()) -> str:
    if not isinstance(value, str) or len(value.splitlines()) > 1 or "\n" in value or "\r" in value:
        raise ReviewRequired("invalid_label")
    _check(value)
    return sanitize({}, value.encode(), mentions=mentions)[0].decode()
