"""Conservative, offline screening for credentials illustrated in published examples.

This is a backstop for reviewed public sources. It cannot establish whether an
example is live. Never contact a service, log a match or replace the source file.
"""

from __future__ import annotations

import re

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
