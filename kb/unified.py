"""One read surface for people and agents. Keep each evidence scope independent."""

from __future__ import annotations

import re

from . import center, center_search, portal, semantic
from .catalog import names_in_query, resolve_query
from .db import check, consistent_read
from .files import FileQuery, by_collection, find_files
from .originals import BINARY_TYPES, TEXT_TYPES, extension
from .parsers_facts import fold
from .retrieval import ContentQuery, SearchQuery, TextRequest, UnifiedQuery, read, search

_MORE = re.compile(
    r"(?:顺便|同时|另外|一并|再|并)(?:帮我)?(?:给我|发我|找一下|找出|找|查找|提供|给|下载)"
    r"|[,;?\s](?:and|also|then)\s+(?:find|get|give me|send|show me|download|provide)\s+",
    re.IGNORECASE | re.ASCII,
)
_FILE = re.compile(
    r"下载|原件|源文件|文件名|文件在哪|原理图|数据手册|图纸|资料包|文件列表|源码|源代码|ダウンロード|回路図|"
    r"\b(?:download|files?|schematics?|datasheets?|cad|manual|pdf|step|stl)\b",
    re.IGNORECASE | re.ASCII,
)
_QUESTION = re.compile(
    r"为什么|如何|怎么|多少|什么|是否|需要|哪个|支持|多大|规格|尺寸|引脚|电流|电压|教程|示例|"
    r"\b(?:why|how|what|does|requires?|specifications?|pinout|examples?|compatible|support\w*)\b",
    re.IGNORECASE | re.ASCII,
)
_FILE_TARGET = re.compile(
    r"(?:固件|手册|文件|模型|工程|图纸|结构件|封装|源码|硬件设计|"
    r"\b(?:firmware|pcb|hardware design|source code|manuals?))\s*[?？]?$",
    re.IGNORECASE | re.ASCII,
)
_FILE_FIELDS = frozenset({"cursor", "selection", "evidence_collections"})


def _file_request(q):
    hints = resolve_query([], q)
    # Dotted API names and version numbers also look like filenames.
    if any(extension(hints.get(k, "")) in TEXT_TYPES | BINARY_TYPES for k in ("filename", "path")):
        return True
    if center_search.intent(q) or portal.local_request(q):
        return False
    if hints.get("kind") == "document" and not re.search(r"下载|文件|原件", q):
        return False
    if _QUESTION.search(q):
        return False
    if _FILE.search(q) or _FILE_TARGET.search(q.strip()):
        return True
    # "PCB", "mechanical" and "firmware" describe subject matter as
    # well as files. A question about that subject still needs evidence.
    if "?" in q or "？" in q:
        return False
    return hints.get("ext") in TEXT_TYPES | BINARY_TYPES or hints.get("kind") in {
        "firmware",
        "design_source",
        "schematic_pdf",
        "datasheet",
    }


def _implicit_file(store, db, user, scope, q):
    if not q.strip() or scope.intersection(center.GUIDES) or not _file_request(q):
        return False
    # A download guide describes how to obtain something. Returning its
    # Markdown file as the requested deliverable would be misleading.
    if not scope and center.INTERNAL in user.allowed("search"):
        pages = by_collection(store, db, [center.INTERNAL])
        title = fold(q)
        if any(fold(p.get("title")) == title for p in pages):
            return False
    return True


def _separate(store, db, user, body):
    """Split only an explicit second file request, carrying an unambiguous product."""
    parts = _MORE.split(body.q, maxsplit=1)
    if len(parts) != 2:
        return None
    left, right = (p.strip() for p in parts)
    left = left.rstrip(",，。;；、?？ \t\r\n")
    if not left or not right or not _file_request(right):
        return None
    authorized = user.restrict("files.read", body.collections, body.filters)
    assets = by_collection(store, db, [n for n in authorized if n not in center.GUIDES])
    if not names_in_query(assets, right):
        names = names_in_query(assets, left)
        if len(names) == 1:
            right = names[0] + " " + right
    return left, right


def _plan(store, db, user, body):
    """Choose a path without sending a catalog, filename or private prompt to a model."""
    mode, q = body.mode, body.q
    if body.files is not None:
        check(
            mode in {"auto", "search", "facts"} and not body.model_fields_set & _FILE_FIELDS,
            400,
            "Provide file options in one place",
        )
        plan = body.files
        if body.collections and not plan.collections:
            plan = plan.model_copy(update={"collections": body.collections})
        if "limit" not in plan.model_fields_set:
            plan = plan.model_copy(update={"limit": body.limit})
        return q, plan
    separate = None
    if mode == "auto" and not body.attribute and not body.related:
        readable = user.allowed("files.read")
        scope = set(body.collections or ())
        if readable and (not scope or scope <= readable):
            separate = _separate(store, db, user, body)
            if not separate and (
                body.selection
                or body.cursor
                or body.evidence_collections
                or body.filters.keys() & {"filename", "ext"}
                or _implicit_file(store, db, user, scope, q)
            ):
                mode = "files"
    if mode == "files" or separate:
        check(not body.attribute and not body.related, 400, "File selection cannot request facts")
        args = body.model_dump(include=set(FileQuery.model_fields))
        if separate:
            q, args["q"] = separate
        return (q if separate else None), FileQuery.model_validate(args)
    check(not (body.model_fields_set & _FILE_FIELDS), 400, "Expected a file query")
    return q, None


def _context(store, db, user, result, n):
    """Expand at most three rows. Never substitute an updated page for an older citation."""
    for row in result["results"][:3]:
        cite = row["citation"]
        if cite["collection"] not in user.allowed("text.read"):
            continue
        pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
        row["context"] = read(
            store, db, user, TextRequest(**pin, line=cite["line_start"], before=8, limit=n)
        )


@consistent_read
def lookup(store, db, user, body: UnifiedQuery, *, snapshot):
    if body.mode == "read" or body.read is not None:
        check(
            body.mode in {"auto", "read"}
            and body.read is not None
            and body.model_fields_set <= {"read", "mode"},
            400,
            "Pass a fixed read request on its own",
        )
        section = read(store, db, user, body.read)
        return {
            "outcome": "found",
            "read": section,
            "results": [],
            "total": 1,
            "index_generation": snapshot.index,
        }
    if body.mode == "catalog":
        check(
            body.model_fields_set == {"mode", "collections"}
            and body.collections
            and len(body.collections) == 1
            and body.collections[0] in center.GUIDES,
            400,
            "Choose one documentation collection",
        )
        directory = center.overview(store, db, user, body.collections[0])
        return {
            "outcome": "found",
            "catalog": directory,
            "results": [],
            "total": directory["total"],
            "index_generation": snapshot.index,
        }
    if body.context_chars:
        user.require("text.read")
    check(body.mode != "facts" or not body.related, 400, "Related text requires a search")
    q, plan = _plan(store, db, user, body)
    # Validate *both* branches before running a potentially metered search.
    files = find_files(store, db, user, plan) if plan is not None else None
    if files is not None and (q is None or plan.cursor):
        return {
            "outcome": files["outcome"],
            "results": [],
            "total": 0,
            "files": files,
            "catalog_generation": files["catalog_generation"],
            "retrieval": semantic.local(body.retrieval, "files"),
            **({"index_generation": snapshot.index} if "trace" in files else {}),
        }
    facts = body.mode == "facts"
    schema = ContentQuery if facts else SearchQuery
    query = schema.model_validate({**body.model_dump(include=set(schema.model_fields)), "q": q})
    result = search(store, db, user, query, "facts" if facts else "search")
    if body.context_chars:
        _context(store, db, user, result, body.context_chars)
    if files is not None:
        result["files"] = files
    return result
