"""Resolve explicit UIFlow2 source requests against visible example filenames."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from .catalog import filter_assets
from .media import UIFLOW
from .uiflow import _VERSION

# Match paths before removing wrappers. A .py token by itself is a format,
# whereas "sample.py" is a literal filename, including the word "sample".
_LITERAL = re.compile(r"(?<![\w./-])[\w./-]+\.(?:m5f2|py)(?![\w.])", re.ASCII)
_EXAMPLE = re.compile(r"示例|例程|样例|示范代码|\b(?:examples?|samples?)\b", re.ASCII)
_DELIVERY = re.compile(
    r"下载|取回|给我|文件|原件|工程|源码|代码|列出|\b(?:download|files?|projects?|source code)\b",
    re.ASCII,
)
_PYTHON = re.compile(r"(?:\.py|\b(?:micro)?python)\b", re.ASCII)
_BLOCKLY = re.compile(r"积木|图形化|(?:\.|\b)(?:m5f2|blockly|blocks?)\b", re.ASCII)
_PROSE = re.compile(
    r"怎么|如何|说明|操作|打开|运行|使用|烧录|教程|支持|上传|为什么|核对|条件|迁移|分辨率|"
    r"\b(?:how|why|tutorials?|install|instructions?)\b",
    re.ASCII,
)
# An imperative at the start of an English request can also be a meaningful
# part of the example's name, e.g. HTTP GET, send/receive or a list widget.
_VERB = re.compile(
    r"^\s*(?:please\s+)?(download|get|fetch|give|send|show|list)\b(?:\s+me\b)?", re.ASCII
)
_WRAPPERS = re.compile(
    r"下载|取回|查找|提供|导出|获取|发给?我|给我|帮我|想要|需要|列出|所有|全部|"
    r"工程|项目|原始|原件|原?文件|程序|源?代码|源码|一份|一个|请|的|里|中|"
    r"\b(?:please|original|files?|projects?|source code|all|for|the|an?)\b",
    re.ASCII,
)
_LIST = re.compile(r"列出|全部|所有|\b(?:all|examples|samples)\b", re.ASCII)
_SEPARATORS = re.compile(r"""[\s,_:;!?，。？、“”‘’《》"'\x60()\[\]-]+""")


@dataclass(frozen=True)
class Request:
    literal: str
    terms: tuple[str, ...]
    ext: str | None
    many: bool
    invalid: bool


def request(q: str) -> Request | None:
    """Recognize example delivery, leaving guides, API questions and other releases alone."""
    text = unicodedata.normalize("NFKC", q).casefold().strip().removesuffix(".")
    if not _VERSION.search(text) or _PROSE.search(text):
        return None
    text = _VERSION.sub(" ", text)
    names = _LITERAL.findall(text)
    if not (names or _EXAMPLE.search(text)):
        return None
    text = _LITERAL.sub(" ", text)
    if not (names or _PYTHON.search(text) or _BLOCKLY.search(text) or _DELIVERY.search(text)):
        return None
    verb = _VERB.match(text)
    many = bool(_LIST.search(text) or (verb and verb[1] == "list"))
    text = _VERB.sub(" ", text)
    # The final suffix of the literal is authoritative even when its stem
    # includes a second extension. Reject conflicting explicit format requests.
    py = any(n.endswith(".py") for n in names) or bool(_PYTHON.search(text))
    blocks = any(n.endswith(".m5f2") for n in names) or bool(_BLOCKLY.search(text))
    if not blocks and re.search(r"代码|源码|\bsource code\b", text, re.ASCII):
        py = True
    ext = "py" if py else "m5f2" if blocks else None
    text = _BLOCKLY.sub(" ", _PYTHON.sub(" ", _EXAMPLE.sub(" ", text)))
    text = _WRAPPERS.sub(" ", text)
    terms = tuple(filter(None, _SEPARATORS.split(text)))
    invalid = len(names) > 1 or (py and blocks)
    return Request(names[0] if names else "", terms, ext, many, invalid)


def _match(path: str, spec: Request) -> int:
    """Require all qualifiers. A prefix alone can suggest but never select a project."""
    path = path.casefold()
    name = path.rsplit("/", 1)[-1]
    stem, _, ext = name.rpartition(".")
    if ext not in {"py", "m5f2"} or (spec.ext and spec.ext != ext):
        return 0
    if spec.literal and spec.literal != (path if "/" in spec.literal else name):
        return 0
    terms = tuple(t for t in _SEPARATORS.split(stem) if t and t not in {"example", "sample"})
    if not spec.literal and spec.terms == terms:
        return 3
    if spec.literal and not spec.terms:
        return 3
    required = Counter(spec.terms)
    actual = Counter(terms)
    if required == actual:
        return 2
    family = path.split("/")[:-1]
    if not required <= actual + Counter(t for p in family for t in _SEPARATORS.split(p)):
        return 0
    return 3 if spec.literal else 1


def select(assets: list[dict], raw: dict, spec: Request) -> dict:
    """Keep scope, explicit filters and release policy in the normal catalog."""
    filters = raw.get("filters", {})
    visible = filter_assets(assets, filters, raw.get("include_history", False))
    matches = []
    if not spec.invalid:
        for row in visible:
            if (
                row["collection"] != UIFLOW
                or row.get("role") != "example"
                or row.get("kind") != "source_code"
            ):
                continue
            score = _match(row["path"], spec)
            if score:
                matches.append((score, row))
    best = max((score for score, _ in matches), default=0)
    many = raw.get("selection", "list" if spec.many else "one") == "list"
    rows = [row for score, row in matches if score == best or many]
    rows.sort(key=lambda row: (row["path"], row["asset_id"]))
    # If no format was requested, the two siblings of one exact stem are a
    # single example. Identical basenames in different folders are not.
    pair = (
        "selection" not in raw
        and not spec.ext
        and len(rows) == 2
        and len({row["path"].rpartition(".")[0] for row in rows}) == 1
        and {row["path"].rpartition(".")[2] for row in rows} == {"py", "m5f2"}
    )
    found = many or (best >= 2 and (len(rows) == 1 or pair))
    result = {
        "outcome": "not_found" if not rows else "found" if found else "ambiguous",
        "resolved_filters": {"role": "example", **({"ext": spec.ext} if spec.ext else {}), **filters},
        "results": rows,
    }
    if result["outcome"] == "ambiguous":
        result["clarification"] = "请指定示例的完整文件名、板型或工程路径。"
    return result
