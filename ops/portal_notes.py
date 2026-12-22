"""Apply reviewed, local reading instructions to screened Markdown, never to Git."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from kb.access import Model
from kb.db import check, digest
from kb.importer import read_local
from kb.parsers import MAX_TEXT
from ops.center_safety import MARKER, screen_internal
from ops.product_sync import Checksum

NOTICE = (
    f"> **知识库脱敏版**　本文按内网原文整理。{MARKER} 表示已隐去的信息，不能直接使用。"
    "请向管理员确认权限，在本机配置凭据，不要把实际值发给 Agent。"
)
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]|(?im:^\s*#(?:\s|$))")


class Replacement(Model):
    first: int = Field(strict=True, ge=2)
    last: int = Field(strict=True, ge=2)
    text: str = Field(min_length=1, max_length=4096)


class Notes(Model):
    path: str = Field(min_length=1, max_length=1024)
    screened_sha256: Checksum
    changes: list[Replacement] = Field(min_length=1, max_length=100)

    def apply(self, screened: str) -> str:
        check(digest(screened) == self.screened_sha256, 409, "Recheck the screened source")
        lines = screened.splitlines(keepends=True)
        check(lines and lines[0].lstrip("\ufeff").startswith("# "), 400, "Expected a document heading")
        result = [lines[0], "\n", NOTICE, "\n\n"]
        cursor = 1
        for item in self.changes:
            start = item.first - 1
            check(cursor <= start < item.last <= len(lines), 400, "Check replacement ranges")
            check(
                item.text.strip()
                and not _UNSAFE.search(item.text)
                and screen_internal(item.text) == item.text,
                400,
                "Unsafe reading instructions",
            )
            result.extend(lines[cursor:start])
            result.extend((item.text, "\n"))
            cursor = item.last
        result.extend(lines[cursor:])
        text = "".join(result)
        check(len(text.encode()) <= MAX_TEXT, 413, "Document too large")
        check(screen_internal(text) == text, 400, "Review screening")
        return text


class Plan(Model):
    format: Literal["portal-notes-v1"]
    pages: list[Notes] = Field(min_length=1, max_length=512)


def _unique(pairs):
    value = dict(pairs)
    check(len(pairs) == len(value), 400, "Duplicate field")
    return value


def load(path: Path) -> dict[str, Notes]:
    data = read_local(path.parent, path.name, 1024 * 1024)
    try:
        plan = Plan.model_validate(json.loads(data.decode(), object_pairs_hook=_unique))
    except (ValueError, RecursionError):
        # Validation errors can contain the rejected instructions.
        raise HTTPException(400, "Invalid private reading instructions") from None
    notes = {item.path: item for item in plan.pages}
    check(len(notes) == len(plan.pages), 400, "Duplicate document")
    return notes
