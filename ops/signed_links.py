"""Offline admission check for concrete, short-lived sharing URLs. Never return the URL."""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, urlsplit

_URL = re.compile(r"""https?://[^\s<>`"'\x00-\x1f，。；）]+""", re.IGNORECASE)
_SIGNATURE = re.compile(r"(?i)[?&](?:amp;)?(?:x-(?:amz|goog|oss)-)?(?:sig|signature)=")
_PLACEHOLDER = re.compile(r"(?i)example|placeholder|replace_me|your[_-]|dummy|xxxx")


def _concrete(value):
    return (
        re.fullmatch(r"[A-Za-z0-9+/=_~-]{20,1024}", value)
        and len(set(value)) >= 8
        and not _PLACEHOLDER.search(value)
    )


def _temporary(q):
    for provider in ("x-amz-", "x-goog-", "x-oss-"):
        if (
            _concrete(q.get(provider + "signature", ""))
            and re.fullmatch(r"[1-9]\d{0,6}", q.get(provider + "expires", ""))
            and re.fullmatch(r"\d{8}T\d{6}Z", q.get(provider + "date", ""))
            and "/" in q.get(provider + "credential", "")
            and not _PLACEHOLDER.search(q[provider + "credential"])
        ):
            return True
    if _concrete(q.get("signature", "")) and re.fullmatch(r"[1-9]\d{9}", q.get("expires", "")):
        for field in ("ossaccesskeyid", "awsaccesskeyid", "googleaccessid", "key-pair-id"):
            owner = q.get(field, "")
            if re.fullmatch(r"[A-Za-z0-9_.@-]{8,256}", owner) and not _PLACEHOLDER.search(owner):
                return True
    return bool(
        _concrete(q.get("sig", ""))
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", q.get("sv", ""))
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z", q.get("se", ""))
        and q.get("sp")
        and (q.get("sr") or q.get("srt"))
    )


def has_temporary_signed_link(text: str) -> bool:
    """A named signature, time bound and provider context must occur in one HTTP(S) URL."""
    if "?" not in text or not _SIGNATURE.search(text):
        return False
    for match in _URL.finditer(text):
        try:
            url = urlsplit(html.unescape(match[0]).rstrip("),.;]}"))
            if not url.hostname or "." not in url.hostname:
                continue
            query = {k.casefold(): v for k, v in parse_qsl(url.query, keep_blank_values=True)}
        except ValueError:
            continue
        if _temporary(query):
            return True
    return False


def checked_public_text(text: str) -> str:
    """Keep exact original bytes. A signed source must be reviewed in private."""
    if has_temporary_signed_link(text):
        from fastapi import HTTPException

        raise HTTPException(409, "Temporary signed link detected. Redact it before publishing.")
    return text
