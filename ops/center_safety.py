"""Conservative, offline screening for credentials illustrated in published examples.

This is a backstop for reviewed public sources. It cannot establish whether an
example is live. Never contact a service, log a match or replace the source file.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

MARKER = "[REDACTED]"
# No guessed document names. Match explicit high-risk forms, plus opaque values
# adjacent to a credential field or passed directly to an IoT client. Keep
# checksums, UUIDs, model names and ordinary source-code variables as written.
_PREFIXED = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[a-zA-Z0-9_-]{16,}|(?:gh[posur]_|glpat-|hf_|xox[baprs]-)"
    r"[A-Za-z0-9._-]{16,}|(?:AKIA|ASIA|LTAI|AIza|AKID)[A-Za-z0-9-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,})"
)
_FIELD = re.compile(
    r"(?i)(?:\b(?:[a-z0-9_-]{0,48}(?:token|password|passwd|secret|api[-_ ]?key|access[-_ ]?key|"
    r"network[-_ ]?key|appkey|appskey|nwkskey|psk|pwd|passphrase)|tok|authorization|bearer)\b"
    r"|密钥|秘钥|令牌|密码|キー|パスワード|网络密钥)"
)
_OPAQUE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9][a-zA-Z0-9+/_-]{15,255}={0,2}(?![A-Za-z0-9_-])")
_CLIENT = re.compile(r"(?i)iot[_a-z0-9]*|ezdata|mqtt|blynk|AT\+[^=\n]+|config_OTAA|TimerCam\(|Echo\(")
_UUID = re.compile(r"(?i)[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}")
_HASH = re.compile(r"(?i)\b(?:sha-?(?:256|512|1)|md5|hash|checksum)\b")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _suspect(value, before):
    if _UUID.fullmatch(value) or len(set(value)) < 7 or _HASH.search(before):
        return False
    if re.search(r"(?i)your[_-]|placeholder|replace[_-]|example|x{4,}", value):
        return False
    if not re.search(r"\d", value) or not re.search(r"[a-zA-Z]", value):
        return False
    if _FIELD.search(before):
        return not re.search(r"(?:https?://|/)\S*$", before) or before.endswith("=")
    # A sample connection string or function argument may not use a named field.
    return bool(_CLIENT.search(before) and re.fullmatch(r"[a-zA-Z0-9]{32}", value))


def screen(text: str) -> str:
    """Mask also later references to the same value. Preserve CRLF, BOM and line numbers."""
    if not (_FIELD.search(text) or _PREFIXED.search(text) or _PEM.search(text) or _CLIENT.search(text)):
        return text
    found = set()
    private = False
    for line in text.splitlines():
        if _PEM.search(line):
            private = True
        if private and re.fullmatch(r"\s*[a-zA-Z0-9+/]{4,}=*\s*", line):
            found.add(line.strip())
        if _END.search(line):
            private = False
        found.update(m[0] for m in _PREFIXED.finditer(line))
        for match in _OPAQUE.finditer(line):
            if _suspect(match[0], line[max(0, match.start() - 88) : match.start()]):
                found.add(match[0])
    if not found:
        return text
    return re.sub("|".join(map(re.escape, sorted(found, key=lambda x: (-len(x), x)))), MARKER, text)


# Private training material contains ordinary, short account names and
# passwords. The public examples above deliberately use different thresholds.
_LOGIN = (
    r"(?:账[号户]|帐[号户]|用户名|登录名|用戶名|用户名称|密码|密碼|口令|凭证|密钥|秘钥|令牌|"
    r"(?:分享|提取|邀请|授权|访问|订阅|验证|激活)码|"
    r"(?<![a-z0-9])(?:[a-z0-9_-]{0,48}(?:token|password|passwd|passphrase|secret|"
    r"api[-_ ]?key|access[-_ ]?key(?:[-_ ]?id)?|private[-_ ]?key|client[-_ ]?id|"
    r"username|user[-_ ]?name|account|credential|auth[-_ ]?key|session[-_ ]?id|"
    r"invite[-_ ]?code|auth[-_ ]?code|user|login|pwd|psk)|authorization|bearer|cookie|key|auth)"
    r"(?![a-z0-9_-]))"
)
_FIELD_ONLY = re.compile(_LOGIN, re.IGNORECASE)
_PAIR = re.compile(
    r"(?i)(?:账[号户]|帐[号户]|用户名|user(?:name)?|account)\s*(?:[/、和及]|and)\s*"
    r"(?:密码|口令|pass(?:word)?)\s*(?:分别)?(?:为|是|[:：=])\s*"
    r"([^\s，,、/和；。]+)\s*(?:[/,，、和]|and)\s*([^\s，,、；。]+)"
)
_FOLLOWING = re.compile(r"(?:默认|初始|登录)?" + _LOGIN, re.IGNORECASE)
# Quoted values can contain whitespace. Bare values terminate at ordinary
# prose punctuation. Avoid treating "如何获取 API Key" as a literal.
_ASSIGN = re.compile(
    r"(?P<field>" + _LOGIN + r"|--?(?:user|password|token|api-key))"
    r"""[\x60*'"]{0,3}(?P<sep>\s*(?:[:=：]|(?:分别)?(?:为|是))\s*|\s+)"""
    r"(?:(?:Basic|Bearer|Token)\s+)?[*]{0,2}"
    r"""(?P<value>"[^"]+"|'[^']+'|\x60[^\x60]+\x60|“[^”]+”|<[^>]+>|"""
    r"""[^\s"'，。；、\x60|）)\]}]+)""",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(
    r"(?i)(?:\$\{?[a-z_][\w.-]*}?|%[A-Z_]+%|<[^<>]+>|\{\{[^{}]+}}|[*x•]{3,}|"
    r"(?:your|replace|example|placeholder)[_-][a-z_-]+|null|none|true|false)"
)
_LINK = re.compile(r"""(?i)[a-z][a-z0-9+.-]{1,16}://[^\s<>"'\x60\])，。；、）]+""")
_LINK_SECRET = re.compile(
    r"(?i)(?:[?&#;](?:[^?&=#;]{0,60}(?:token|secret|signature|password|session|credential|"
    r"accesskeyid|apikey|api_key|auth|key|user|account)|sig|pwd|code|jwt|uuid|sid|pass|ticket|"
    r"subscribe|share|invite|subscription|email)=([^&;#]+)|"
    r"/(?:share|shares|s|sub|subscription|subscribe|invite|join|token|secrets?|webhook|"
    r"auth|hooks|links?)/([^/?&#]+))"
)
_ACCOUNT = re.compile(
    r"(?i)(?<![\w.-])(?:[a-z0-9._+-]+@[\w.-]+\.[a-z]{2,}|"
    r"(?:\+?86[- ]?)?1[3-9]\d{9})(?![\w.-])"
)
_EXTRA_SECRET = re.compile(
    r"(?i)(?<![a-z0-9])(?:sk-|gh[pousr]_|glpat-|github_pat_|hf_|xox[baprs]-)[a-z0-9._-]{8,}"
)
_HEADER = re.compile(r"[:：=]\s*[*\x60]*$")
_CELL = re.compile(r"\s*:?-{2,}:?\s*")
_SAFE_VALUE = re.compile(r"[A-Za-z0-9_+!@#$%&/.:=-]+")
_USER_PATH = re.compile(r"(?i)(?:^|[/\\])(?:users|home)[/\\]([^/\\\s\x60]+)(?=[/\\])")
_SHELL_USER = re.compile(
    r"(?i)(?:(?<!\w)-(?:u|-user)\s+([^\s\x60]+)|\b(?:ssh|scp)\s+(?:-[^ ]+\s+)*([^\s@\x60]+)@)"
)
_SCHEMES = frozenset(
    {"https", "http", "ftp", "vscode", "vscode-insiders", "cursor", "file", "chrome", "edge", "smb"}
)


def _private_values(text):
    """Yield only credential material. Never print or persist the discovered values."""
    pending = private = False
    columns = set()
    lines = text.splitlines()
    for n, line in enumerate(lines):
        if _PEM.search(line):
            private = True
        if private:
            if line.strip():
                yield line.strip()
            private = not _END.search(line)
            continue
        for pattern in (_PREFIXED, _EXTRA_SECRET, _ACCOUNT):
            yield from (m[0] for m in pattern.finditer(line))
        yield from (m[1] for m in _USER_PATH.finditer(line))
        yield from (m[1] or m[2] for m in _SHELL_USER.finditer(line))
        for pair in _PAIR.finditer(line):
            yield from (v.strip("*\x60") for v in pair.groups())
        for match in _LINK.finditer(line):
            link = match[0]
            decoded = unquote(unquote(link))
            scheme, _, address = decoded.partition("://")
            parts = list(_LINK_SECRET.finditer(decoded))
            if (
                "@" in address.split("/", 1)[0]
                or scheme.lower() not in _SCHEMES
                or parts
                or _PREFIXED.search(decoded)
            ):
                yield link
                for part in parts:
                    yield part[1] or part[2]
        for match in _ASSIGN.finditer(line):
            # Standalone "key" and "auth" also label configuration tables.
            if match["field"].casefold() in {"key", "auth"} and match["sep"].strip() not in {
                ":",
                "：",
                "=",
            }:
                continue
            value = match["value"].strip("\"'\x60“”")
            if not match["sep"].strip() and (
                not _SAFE_VALUE.fullmatch(value)
                or not re.search(r"[A-Za-z0-9]", value)
                or (match["field"].lower().endswith("user") and match["field"].lower() != "user")
            ):
                continue
            if line[: match.start("value")].endswith("**"):
                value = value.removesuffix("**")
            yield re.sub(r"(?i)^(?:basic|bearer|token)\s+", "", value).rstrip(",;")
        stripped = line.strip(" #*-\x60\t")
        if pending and stripped and not line.lstrip().startswith("\x60\x60\x60"):
            if _SAFE_VALUE.fullmatch(stripped):
                yield stripped
            pending = False
        if (_HEADER.search(line) and _FIELD_ONLY.search(line)) or _FOLLOWING.fullmatch(stripped):
            pending = True
        if not line.strip().startswith("|"):
            columns.clear()
            continue
        cells = [v.strip(" *\x60\t") for v in line.strip().strip("|").split("|")]
        if all(_CELL.fullmatch(v) for v in cells):
            continue
        fields = {i for i, v in enumerate(cells) if _FIELD_ONLY.fullmatch(v.rstrip("：:"))}
        if n + 1 < len(lines) and re.fullmatch(r"[ :|\t-]+", lines[n + 1]) and "|" in lines[n + 1]:
            columns = fields
        elif columns:
            for i in columns:
                if i < len(cells):
                    yield cells[i]
        elif fields == {0} and len(cells) >= 2 and _SAFE_VALUE.fullmatch(cells[1]):
            yield cells[1]


def screen_internal(text: str) -> str:
    """Scrub private literals and their repeated uses, keeping every line break."""
    found = {
        v
        for v in _private_values(text)
        if v
        and len(v.splitlines()) == 1
        and not v.endswith(("\r", "\n"))
        and v not in {MARKER, MARKER[:-1]}
        and not _PLACEHOLDER.fullmatch(v)
    }
    if not found:
        return text
    # Short user names must not replace substrings inside a normal instruction.
    patterns = []
    for value in sorted(found, key=lambda s: (-len(s), s)):
        word = re.escape(value)
        if len(value) < 8 and value.isascii() and value.isalnum():
            word = r"(?<![a-zA-Z0-9_])" + word + r"(?![a-zA-Z0-9_])"
        elif len(value) < 3 and not value.isascii():
            word = r"(?:(?<![\u4e00-\u9fff])|(?<=[为是]))" + word
        patterns.append(word)
    return re.sub("|".join(patterns), MARKER, text)
