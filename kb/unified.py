"""One read surface for people and agents. Keep each evidence scope independent."""

from __future__ import annotations

import re
import sqlite3

from . import (
    attachment_words,
    center,
    center_search,
    command_tables,
    file_constraints,
    guide_review,
    handbook_terms,
    knowledge,
    media,
    page_filename,
    portal,
    programming_evidence,
    schematic_evidence,
    semantic,
    source_evidence,
    technical,
    uiflow,
    uiflow_declarations,
    uiflow_navigation,
)
from .catalog import (
    design_delivery,
    file_location_target,
    filter_assets,
    names_in_query,
    resolve_query,
    shared_target,
)
from .db import check, consistent_read
from .files import (
    FileQuery,
    attach_drawings,
    attachment_target,
    by_collection,
    find_files,
    inventory_target,
    named_attachment,
    named_file,
    named_pdf_delivery,
    resolve_attachment,
)
from .originals import BINARY_TYPES, TEXT_TYPES, verified_bytes
from .parsers_facts import fold, requested_keys
from .retrieval import (
    COMPONENTS,
    ContentQuery,
    SearchQuery,
    TextRequest,
    UnifiedQuery,
    authorize_content,
    declaration_leads,
    enrich,
    read,
    ready,
    search,
)

_JOIN = re.compile(
    r"[，,；;。?？]|以及|和|与|还有|另外|顺便|同时|一并|(?:再|并|另)(?=帮我|给|发|找|查|提供|下载)"
    r"|\b(?:and|also|then)\b",
    re.IGNORECASE | re.ASCII,
)
_INTRO = re.compile(
    r"^(?:请)?(?:顺便|同时|另外|一并|再|另|并|也)?(?:请|帮我|能不能|能)?"
    r"(?:还要|要|给我|发我|把|发一下|找一下|找出|找到|找|查一下|问下|查找|查下|提供|下载|"
    r"(?:(?:and|also)\s+)?(?:find|get|give me|send|show me|download|provide)\s+)",
    re.IGNORECASE | re.ASCII,
)
_DELIVER = re.compile(r"(?:也|一并)?(?:发一下|给我|发给我|发我|给我一份)[么吗]?$")
_SHEET_AND_PAGE = re.compile(
    r"(给我|提供|发给我|发我)\s*(?:对应的?)?\s*((?:原理图|电路图)\s*(?:PDF)?)"
    r"\s*(?:和|与|以及|并(?:标明|注明))\s*页码[。！!？?]*$",
    re.IGNORECASE,
)
_REFERENCE = re.compile(
    r"^(?:(?:请)?(?:帮我)?(?:根据|依据|按照|参考|通过|查看|阅读|从|核对|对照|查阅|查证)|"
    r"(?:please\s+)?(?:according to|based on|consult|refer to|check|using)\b)",
    re.IGNORECASE | re.ASCII,
)
_REFERS_BACK = re.compile(
    r"^(?:它|该(?:设备|产品|板)|这[块台款个]|(?:does|can) it\b)", re.ASCII | re.IGNORECASE
)
_MANUAL = re.compile(
    r"(?:手册或数据手册|数据手册|手册|规格书|(?:the |its )?(?:datasheet|manual))", re.IGNORECASE
)
_PROCEDURE = re.compile(r"如何|怎么|是否|支持|\b(?:how to|supports?)\b", re.IGNORECASE | re.ASCII)
_FILE = re.compile(
    r"下载|原件|源文件|文件名|文件在哪|原理图|数据手册|图纸|资料包|文件列表|源码|源代码|ダウンロード|回路図|"
    r"\b(?:download|files?|schematics?|datasheets?|cad|manual|pdf|step|stl)\b",
    re.IGNORECASE | re.ASCII,
)
_QUESTION = re.compile(
    r"为什么|如何|怎么|多少|什么|是否|是不是|能否|需要|哪个|支持|多大|规格(?!书)|尺寸|引脚|电流|电压|教程|示例|第几页|哪一?页|"
    r"\b(?:why|how|what|does|requires?|specifications?|pinout|examples?|compatible|support\w*)\b",
    re.IGNORECASE | re.ASCII,
)
_FILE_TARGET = re.compile(
    r"(?:固件|手册|文件|模型|工程|图纸|结构件|封装|源码|硬件设计|"
    r"(?:所有|全部)\s*(?:的\s*)?(?:产品\s*)?资料|资料列表|"
    r"\b(?:pcb(?:\s*模板|\s+templates?)|(?:3[ -]?d|mechanical)\s+models?)|"
    r"\b(?:firmware|pcb|hardware design|source code|manuals?|step|stp|stl|cad|pdf))\s*[?？]?$",
    re.IGNORECASE | re.ASCII,
)
# A file topic in the premise ("uses version 1.0 firmware", "runs a model")
# is weaker than a request for a deliverable. Without an explicit delivery
# verb, only a concrete file noun or a named original can form a second arm.
_DELIVERABLE = re.compile(
    r"(?:原理图|回路図|图纸|手册|规格书|结构文件|源文件|源码|源代码|工程包|资料包|原件|固件镜像|封装库|"
    r"\b(?:files?|schematics?|datasheets?|manuals?|source code))"
    r"(?:\s+(?:pdf|v\d+(?:\.\d+)*))?$",
    re.IGNORECASE | re.ASCII,
)
_FILE_FIELDS = frozenset({"cursor", "selection", "evidence_collections"})
_LOOKUP_PREFIX = re.compile(
    r"^\s*(?:请)?(?:帮我)?(?:用|在|通过)(?:公司|企业|内部|内网)?知识库(?:里|中)?"
    r"(?:搜索|查询|查看|查找|搜|查|找)(?:一下|一查|一找|一搜)?\s*"
)


def _file_request(q):
    if media.page_request(q) or portal.procedure(q):
        return False
    if (
        media._SCHEMATIC.search(q)
        and schematic_evidence.interested(q)
        and (
            _QUESTION.search(q)
            or re.search(r"一致|图[中里上]|标注|对应|接到", q)
            or any(
                schematic_evidence.is_designator(t)
                for t in re.findall(r"\b\w+\b", media._SCHEMATIC.split(q)[-1], re.ASCII)
            )
            and not re.search(r"给我|下载|原件|\b(?:download|pdf)\b", q, re.IGNORECASE | re.ASCII)
        )
    ):
        return False
    if media.media_terms(q):
        return True
    if uiflow.explicit(q):
        return False
    if _REFERENCE.match(q) and re.search(r"[，,；;。]\s*\S", q):
        # A reference followed by a question still asks for the evidence.
        return False
    hints = resolve_query([], q)
    # Dotted API names and version numbers also look like filenames.
    if named_file(q, hints) or design_delivery(q) or attachment_words.executable(q):
        return True
    if center_search.intent(q) or portal.local_request(q, include_lookup=False):
        return False
    if hints.get("kind") == "document" and not re.search(r"下载|文件|原件", q):
        return False
    target = file_location_target(q)
    if _QUESTION.search(target):
        return False
    if re.search(r"(?:报告|资料|文档)\s*有(?:没有)?附件(?:吗|可下载)?[？?。]*$", q):
        return True
    if _FILE.search(q) or _FILE_TARGET.search(target):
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


def _implicit_file(store, db, user, scope, body, *, specific=False):
    q = body.q
    if not q.strip() or (not specific and scope.intersection(center.GUIDES)):
        return False
    if (
        not specific
        and not (
            scope or body.filters or body.include_history or _FILE.search(q) or _FILE_TARGET.search(q)
        )
        and media.PRODUCTS in user.allowed("search")
        and re.search(
            r"机械(?:上|是否|能否)?(?:兼容|配合|适配)|mechanical(?:ly)? compatib", q, re.IGNORECASE
        )
    ):
        return False
    if inventory_target(store, db, scope or user.allowed("files.read"), body):
        return True
    if (
        not specific
        and not (scope or body.filters or body.include_history)
        and (
            ("uiflow2-docs" in user.allowed("search") and programming_evidence.call_not_filename(q))
            or (
                "code:M5GFX" in user.allowed("search")
                and re.search(r"\bM5GFX\b.*\bdraw\w+\b", q, re.ASCII | re.IGNORECASE)
                and re.search(
                    r"参数|前两项|坐标|签名|原型|重载|声明|overload|parameter|signature",
                    q,
                    re.IGNORECASE,
                )
                and not re.search(
                    r"下载|附件|源文件|文件名|\.bmp\b|\.png\b|\b(?:files?|download|pdf)\b",
                    q,
                    re.ASCII | re.IGNORECASE,
                )
            )
        )
    ):
        return False
    # main.py and boot.py describe the startup process here. Keep explicit
    # delivery requests on the file path, including combined requests.
    if (
        not specific
        and scope <= {"uiflow2-docs"}
        and not body.filters
        and not body.include_history
        and "uiflow2-docs" in user.allowed("search")
        and not (_FILE.search(q) or _FILE_TARGET.search(q))
        and re.search(r"(?<![\w.])(?:main|boot)\.py(?![\w./])", q, re.ASCII | re.IGNORECASE)
        and ("", "boot_option") in uiflow_declarations.requested(q)
    ):
        return False
    if not specific and not _file_request(q):
        if uiflow.explicit(q) or _REFERENCE.match(q) or not attachment_words.requested(q):
            return False
        # Generic delivery wording alone can still mean a tutorial. Require
        # a visible device before treating a service or guide hint as a file.
        visible = (scope or user.allowed("files.read")) & {
            media.PRODUCTS,
            media.DRAWINGS,
            media.PDFS,
            media.MANUALS,
            "design-sources",
        }
        if not visible or not (
            names_in_query(by_collection(store, db, sorted(visible), indexed=True), q)
            or named_attachment(store, db, visible, body)
        ):
            return False
    # Names such as "Download Mode" also look like file requests. Only
    # prefer a printed label on a currently searchable protocol.
    allowed = user.allowed("search")
    if (
        not body.include_history
        and media.PROTOCOLS in (scope or allowed)
        and scope <= allowed
        and command_tables.declared_label(q)
    ):
        rows = by_collection(store, db, [media.PROTOCOLS], indexed=True)
        visible = [a for a in filter_assets(rows, body.filters) if ready(a)]
        try:
            match = command_tables.lookup(store, visible, body)
        except sqlite3.DatabaseError:
            return False
        if match and match["results"]:
            return False
    # A download guide describes how to obtain something. Returning its
    # Markdown file as the requested deliverable would be misleading.
    if not scope and center.INTERNAL in user.allowed("search"):
        if not (body.filters or body.include_history) and portal.guide_request(q) in {
            "selection",
            "viewer",
            "option",
        }:
            return False
        if portal.tool_name(q):
            # A real tool can have "firmware" or "pdf" in its name. Check
            # only guides searchable by this caller, with all filters intact.
            allowed = user.restrict("search", body.collections, body.filters)
            if center.manual(store, db, allowed, body, search_text=True) == center.INTERNAL:
                return False
        pages = by_collection(store, db, [center.INTERNAL])
        if not (body.filters or body.include_history) and portal.service_navigation(pages, q):
            return False
        title = fold(q)
        if any(fold(p.get("title")) == title for p in pages):
            return False
    return True


def _pair(q):
    """One question plus one independent deliverable, in either order."""
    if file_constraints.parse(q):
        return None
    q = q.strip("，,；;。?？ \t\r\n")
    if (
        re.search("旧版|历史版", q)
        and re.search(r"\.pdf\b", q, re.ASCII | re.IGNORECASE)
        and not _QUESTION.search(q)
        and not requested_keys(q, "")
    ):
        return None
    if not (
        _FILE.search(q)
        or _FILE_TARGET.search(q)
        or _INTRO.match(q)
        or "结构文件" in q
        or "手册" in q
        or media.has_image(q)
        or ("." in q and named_file(q))
    ):
        return None
    boundaries = list(_JOIN.finditer(q))
    if len(boundaries) > 8:
        return None
    image_task = media.image_task(q)
    for match in boundaries:
        left, right = q[: match.start()].strip(" \t，,"), q[match.end() :].strip(" \t，,")
        if re.search(r"请求(?:码|代码)$", left) and re.match(
            r"(?:回复|响应|返回|应答)(?:码|代码)", right
        ):
            # The name of an image-read opcode is not an image request.
            continue
        for question, target in ((left, right), (right, left)):
            if knowledge.PAGE_REQUEST.search(question) and re.search(
                r"原理图|手册|schematic", target, re.IGNORECASE
            ):
                continue
            if match[0].lower() in {"和", "与", "以及", "and"} and _PROCEDURE.search(question):
                continue
            text = _INTRO.sub("", question).strip()
            phrase = _DELIVER.sub("", _INTRO.sub("", target)).strip().removesuffix(".")
            polite = phrase.removesuffix("吗").rstrip()
            if _INTRO.match(target) and _DELIVERABLE.search(polite):
                phrase = polite
            file = file_location_target(phrase)
            direct = file != phrase or _INTRO.match(target) or _DELIVER.search(target)
            if image_task and not direct and media.has_image(target):
                # A comma may separate an image processing step from its
                # question. Keep explicit requests for another artifact.
                continue
            file = re.sub(r"^它的", "", file)
            if not text or not file or _REFERENCE.match(target) or not _file_request(file):
                continue
            if _file_request(text):
                continue
            if not (
                _DELIVERABLE.search(file)
                or media.media_terms(file)
                or named_file(file)
                or (direct and _FILE_TARGET.search(file))
            ):
                continue
            if direct or _QUESTION.search(text) or requested_keys(text, ""):
                return text, file
    return None


def _reference_sheet(store, db, user, body):
    """Offer one authorized drawing as context for an unanswered engineering question."""
    q = body.q
    if (
        body.mode != "auto"
        or not media._SCHEMATIC.search(q)
        or body.model_fields_set - {"mode", "q", "limit", "retrieval"}
        or not _QUESTION.search(q)
        or re.search(
            r"\b(?:mustn['’]t|excluding|instead of|older|newer|earlier|latest)\b|不查|无需|而非|不想|禁用|除外|别给|禁止",
            q,
            re.IGNORECASE | re.ASCII,
        )
        or not user.allowed("files.read").intersection({media.DRAWINGS, media.IMAGES})
        or media.PRODUCTS not in user.allowed("search")
        or media.page_request(q)
        or re.search(
            r"不要|不需要|仅限|只要|除了|排除|不含|源文件|工程文件|底座|转接板|主板|历史|旧版|新版|版本|版次|第.+?页|"
            r"\b(?:except|exclude|not|without|only|revision|version|boardfile|base|mainboard|pcb|cad|kicad|"
            r"eagle|gerber|dxf|dwg|stl|step|svg|png|jpg|zip)\b|\.(?:pdf|sch|brd)\b",
            q,
            re.IGNORECASE | re.ASCII,
        )
        or file_constraints.parse(q)
    ):
        return None
    pages = by_collection(store, db, [media.PRODUCTS], indexed=True)
    names, target, rest = shared_target(pages, q)
    if (
        len(names) != 1
        or not target
        or re.search(r"(?i)(?a:\b[a-z]\d{3}\b)|(?<![0-9])\d+\.\d+\b", rest)
        or schematic_evidence._VER.search(q)
        or re.search(r"\d+(?:\.\d+)*\s*版|[a-z]\d{3}[-_]", q, re.ASCII | re.IGNORECASE)
        or len(target) > 140
    ):
        return None
    suffix = " PDF" if media._PDF.search(q) else " 图片" if media.has_image(q) else ""
    suggested = find_files(store, db, user, FileQuery(q=target + " 原理图" + suffix, limit=body.limit))
    if (
        suggested["outcome"] != "found"
        or len(suggested["results"]) != 1
        or suggested.get("next_cursor")
        or suggested.get("total", 1) != 1
    ):
        return None
    item = suggested["results"][0]
    if item.get("product") != names[0] or item.get("availability") != "available":
        return None
    return suggested


def _edition(filters):
    return [
        label + filters[key]
        for key, label in (("sku", ""), ("hardware_version", "硬件版本 "), ("version", "版本 "))
        if key in filters
    ]


def _drawing_edition(assets, text):
    scope = _edition(resolve_query(assets, text))
    rest = shared_target(assets, text)[2]
    scope.extend(
        code
        for code in knowledge.unbound_codes(rest, named=True)
        if schematic_evidence._SKU.fullmatch(code) or re.fullmatch(r"v\d+(?:\.\d+)*", code)
    )
    return " ".join(scope)


def _same_board(assets, targets, other):
    if names := names_in_query(assets, other):
        return names == targets
    # A drawing description can cover a strict subset of its product page.
    # Retain another edition's SKU as a constraint even if the page itself
    # is outside the search grant. Never count it as a supported alias.
    codes = {s.casefold() for s in schematic_evidence._SKU.findall(other)}
    return bool(codes) and any(
        a.get("schematic_skus")
        and a.get("product") == targets[0]
        and any(c.casefold() in codes for c in schematic_evidence._page_editions(a))
        for a in assets
    )


def _inherit(store, db, user, body, grant, text, other):
    """Only use product identities visible to the branch receiving the name."""
    if named_file(text) or named_file(other):
        return text
    authorized = user.restrict(grant, body.collections, body.filters)
    allowed = [n for n in authorized if n not in center.GUIDES]
    if grant == "files.read":
        allowed, _ = media.files(
            allowed, {"q": text, "filters": body.filters, "collections": body.collections}, False
        )
        if media._SCHEMATIC.search(text) and not media._PDF.search(text) and media.IMAGES in authorized:
            allowed = sorted(set(allowed) | {media.IMAGES})
    else:
        allowed = media.text_scope(allowed, body, "search")
    assets = by_collection(store, db, allowed, indexed=True)
    targets = names_in_query(assets, text)
    if not targets:
        names, product, rest = shared_target(assets, other)
        if not names and grant == "files.read" and not body.filters:
            # "Download files" in a procedure does not identify a deliverable.
            # A generic second clause must not enumerate the whole catalog.
            return None
        if len(names) == 1 or (grant == "files.read" and len(names) > 1):
            # The receiving branch must be as specific as a direct request.
            # Keep recognized SKUs and unrecognized variant codes alike.
            codes = knowledge.unbound_codes(rest, named=True)
            if codes and grant == "files.read":
                keys = technical.properties(rest, requested_keys(rest, ""))
                codes = technical.scoped_identifiers(codes, keys)
                if media._SCHEMATIC.search(text):
                    # U2 or SW1 qualifies the answer, not the requested
                    # board. Preserve three-digit SKUs and unknown variants.
                    codes = [c for c in codes if not schematic_evidence.is_designator(c)]
            elif grant == "search":
                codes = [code for code in codes if code != "3d"]
            product = " ".join([product, *dict.fromkeys(codes)])
            if len(product) + 1 + len(text) <= 2048:
                return product + " " + text
            return None
    elif (
        len(targets) == 1
        and media._SCHEMATIC.search(text + " " + other)
        and _same_board(assets, targets, other)
        and not _drawing_edition(assets, text)
        and (code := _drawing_edition(assets, other))
    ):
        # The other clause can name the precise SKU of the same visible
        # product. Independently named products retain their own scopes.
        return (code + " " + text) if len(code) + len(text) < 2048 else None
    return text


def _separate(store, db, user, body):
    q = body.q
    # A second explicit delivery request can ask for both an original and
    # the page of an identified component. Standalone page lookups stay intact.
    if (m := _SHEET_AND_PAGE.search(q)) and schematic_evidence.interested(q[: m.start()]):
        q = q[: m.start()] + m[1] + m[2]
    if (
        portal.procedure(q)
        or media.page_request(q)
        or (body.collections and set(body.collections) <= center.GUIDES)
    ):
        return None
    if attachment_words.one_request(q) or not (parts := _pair(q)):
        return None
    question, file = parts
    if "尺寸" in question and re.fullmatch(r"(?:发下)?图纸\s*(?:pdf)?", file, re.IGNORECASE):
        file = file.replace("图纸", "尺寸图")
    target = _inherit(store, db, user, body, "files.read", file, question)
    if not target:
        return None
    keys = requested_keys(question, "")
    if (
        keys or _REFERS_BACK.match(question) or schematic_evidence.interested(question)
    ) and not knowledge.UNRESOLVED_TARGET.search(question):
        question = _inherit(store, db, user, body, "search", question, file)
        if not question:
            return None
    if _MANUAL.fullmatch(file) and len(keys) == 1 and keys[0] in COMPONENTS:
        # Keep the component question intact. follow_component verifies both
        # the part identifier and its applicability to the requested product.
        return question, question + " " + file
    return question, target


def _plan(store, db, user, body):
    """Choose a path without sending a catalog, filename or private prompt to a model."""
    mode, q = body.mode, body.q
    if body.criteria is not None:
        check(
            mode in {"auto", "search"}
            and body.files is None
            and not body.model_fields_set & _FILE_FIELDS
            and (not body.collections or set(body.collections) == {center.HANDBOOK}),
            400,
            "Use criteria with the embedded handbook only",
        )
        return q, None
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
        scope = set(body.collections or ())
        readable = user.allowed("files.read")
        search = user.allowed("search")
        if readable and scope <= readable and named_pdf_delivery(store, db, user, body):
            return None, FileQuery.model_validate(body.model_dump(include=set(FileQuery.model_fields)))
        if (
            readable
            and (not scope or scope <= readable)
            and (conditions := file_constraints.parse(q))
            and _file_request(conditions.target)
            and not _REFERENCE.match(q)
            and not media.page_request(q)
            and not portal.procedure(q)
            and not uiflow.explicit(q)
        ):
            extra = conditions.question if search and scope <= search else None
            args = body.model_dump(include=set(FileQuery.model_fields))
            drawing = media._SCHEMATIC.search(conditions.target)
            if (
                extra
                and (
                    requested_keys(extra, "")
                    or _REFERS_BACK.match(extra)
                    or drawing
                    and schematic_evidence.interested(extra)
                )
                and not knowledge.UNRESOLVED_TARGET.search(extra)
            ):
                target = conditions.target
                if drawing and not conditions.conflict:
                    # Preserve the complete condition clauses for find_files.
                    inherited = _inherit(store, db, user, body, "files.read", target, extra)
                    if (
                        inherited
                        and q.count(target) == 1
                        and len(q) + len(inherited) - len(target) <= 2048
                    ):
                        args["q"] = q.replace(target, inherited)
                        target = inherited
                    target = " ".join([*_edition(conditions.include), target])
                extra = _inherit(store, db, user, body, "search", extra, target)
            return extra, FileQuery.model_validate(args)
        if (
            (not scope or scope <= readable)
            and handbook_terms.files_only(scope or readable, body)
            and not media.page_request(q)
            and (handbook_terms.filename(q) or body.filters.get("role") == "illustration")
        ):
            return None, FileQuery.model_validate(body.model_dump(include=set(FileQuery.model_fields)))
        specific = False
        if (
            readable
            and (not scope or scope <= readable)
            and (target := attachment_target(scope or readable, body))
            and not uiflow.explicit(q)
            and not _REFERENCE.match(q)
            and not portal.procedure(q)
            and not media.page_request(q)
            and (target[1] is page_filename or not named_file(q))
        ):
            names, resolver = target
            visible = by_collection(store, db, names, indexed=True)
            specific = bool(
                resolver is page_filename
                or names_in_query(visible, q)
                or body.filters.keys() & {"product", "sku"}
                or (
                    resolve_attachment(store, db, resolver, visible, body, scope or readable) or {}
                ).get("results")
            )
        if (
            center.HANDBOOK in search
            and not specific
            and not body.model_fields_set & _FILE_FIELDS
            and not body.filters.keys() & {"filename", "ext"}
            and handbook_terms.preferred(store, db, search, body)
            and not (
                readable
                and not body.collections
                and not body.filters
                and named_attachment(store, db, readable, body)
            )
        ) and (not scope or not scope <= readable - search):
            return q, None
        # 指定指南角色或要求正文上下文时仍按内容权限校验。
        if (
            scope
            and scope <= readable - search
            and not body.context_chars
            and not (scope & center.GUIDES and body.filters.get("role"))
        ):
            mode = "files"
        elif readable and (not scope or scope <= readable):
            separate = None if specific else _separate(store, db, user, body)
            if not separate and (
                body.selection
                or body.cursor
                or body.evidence_collections
                or body.filters.keys() & {"filename", "ext"}
                or _implicit_file(store, db, user, scope, body, specific=specific)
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


# A library-qualified method in the image reference is a lead. In particular
# the return types printed by some editions need review against the headers.
_IMAGE_METHOD = re.compile(
    r"\s*(?:Arduino\s+)?M5GFX(?:\s+|::)(draw[a-z]\w*)"
    r"(?:\(\))?\s*(?:参数|用法|函数原型|从文件读取|怎么用|parameters?|usage)?[?？]?\s*",
    re.ASCII | re.IGNORECASE,
)


def _image_declaration(store, db, user, body, result):
    if (
        result["outcome"] not in {"not_found", "insufficient_evidence"}
        or result["results"]
        or result.get("degraded")
        or result.get("retrieval", {}).get("route") != "local"
        or body.collections
        or body.filters
        or body.include_history
        or body.attribute
        or body.related
        or body.criteria
        or not (match := _IMAGE_METHOD.fullmatch(body.q))
        or center.CENTER not in user.restrict("search")
    ):
        return
    pages = by_collection(store, db, [center.CENTER], indexed=True)
    path = "zh_CN/arduino/m5gfx/m5gfx_image.md"
    candidates = [a for a in pages if a["path"] == path and ready(a) and guide_review.eligible(a, body)]
    if len(candidates) != 1:
        return
    page = candidates[0]
    method = match[1]
    prototype = re.compile(r"(?:void|bool)\s+" + re.escape(method) + r"\s*\(", re.IGNORECASE)
    try:
        with store.connect(index=True) as idx:
            rows = idx.execute(
                "SELECT * FROM chunks WHERE asset_id=? AND heading=? COLLATE NOCASE ORDER BY line_start",
                (page["asset_id"], method),
            )
            row = next((r for r in rows if prototype.match(r["snippet"])), None)
    except sqlite3.DatabaseError:
        return
    if row is None:
        return
    verified_bytes(store, db, page)
    item = knowledge._passage(page, row, 1.0, {})
    enrich(db, user, item["citation"], page)
    item["review_required"] = True
    result.update(
        results=[item],
        total=1,
        outcome="insufficient_evidence",
        resolved_filters={},
        review_required=True,
        index_status={"ready": 1},
    )
    result["retrieval"]["reason"] = "m5gfx_declarations"


def _context(store, db, user, result, n, q):
    """Expand at most three rows. Never substitute an updated page for an older citation."""
    for row in result["results"][:3]:
        cite = row["citation"]
        if cite["collection"] not in user.allowed("text.read"):
            continue
        pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
        snippet = row.get("snippet", "")
        if len(snippet) > n:
            # 上下文短于命中块时，优先让实际命中词留在窗口内。
            terms = sorted(dict.fromkeys(knowledge._WORD.findall(fold(q))), key=len, reverse=True)
            for term in terms:
                at = snippet.casefold().find(term)
                if at >= 0:
                    start = max(0, at - max(0, n - len(term)) // 2)
                    snippet = snippet[start : start + n]
                    break
        if cite["collection"] == center.HANDBOOK and cite.get("handbook", {}).get("test_id"):
            # Never attach a neighbouring, differently flagged criterion to a
            # hit. The snippet is the complete verified range in this path.
            row["context"] = read(
                store,
                db,
                user,
                TextRequest(**pin, line=cite["line_start"], limit=min(n, len(row["snippet"]))),
            )
        elif page := cite.get("page"):
            row["context"] = read(
                store,
                db,
                user,
                TextRequest(**pin, page=page, limit=n),
                page_focus=(cite["line_start"], snippet),
            )
        else:
            row["context"] = read(
                store,
                db,
                user,
                TextRequest(**pin, line=cite["line_start"], before=8, limit=n),
                line_focus=snippet,
            )


@consistent_read
def lookup(store, db, user, body: UnifiedQuery, *, snapshot):
    if body.mode == "read" or body.read is not None:
        check(
            body.mode in {"auto", "read"}
            and body.read is not None
            and body.model_fields_set <= {"read", "mode"},
            400,
            "Pass a fixed read request on its own. Omit q, retrieval, filters and other search options.",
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
    requested = body.retrieval
    # A human or an agent can explicitly name the search service before the
    # actual target. Keep the original local privacy boundary.
    if (
        body.mode == "auto"
        and not (body.attribute or body.related or body.files)
        and (prefix := _LOOKUP_PREFIX.match(body.q))
    ):
        target = body.q[prefix.end() :].strip()
        if target and not target.startswith(("不到", "不了", "不出", "失败", "出错")):
            body = body.model_copy(update={"q": target, "retrieval": "local"})
    q, plan = _plan(store, db, user, body)
    mode = "facts" if body.mode == "facts" else "search"
    if q is not None:
        schema = ContentQuery if mode == "facts" else SearchQuery
        query = schema.model_validate({**body.model_dump(include=set(schema.model_fields)), "q": q})
        if plan and plan.cursor:
            authorize_content(user, query, mode)
    # Validate *both* branches before running a potentially metered search.
    files = find_files(store, db, user, plan) if plan is not None else None
    if files is not None and (q is None or plan.cursor):
        if (
            q is None
            and not plan.cursor
            and files["outcome"] == "not_found"
            and (lead := source_evidence.drawing_lead(store, db, user, body, snapshot))
        ):
            return {**lead, "files": files, "catalog_generation": files["catalog_generation"]}
        if (
            q is None
            and not plan.cursor
            and files["outcome"] == "not_found"
            and (sheet := _reference_sheet(store, db, user, body))
        ):
            return {
                "outcome": "insufficient_evidence",
                "results": [],
                "total": 0,
                "files": sheet,
                "catalog_generation": sheet["catalog_generation"],
                "evidence_scope": "schematic_reference",
                "retrieval": semantic.local(requested, "files"),
            }
        return {
            "outcome": files["outcome"],
            "results": [],
            "total": 0,
            "files": files,
            "catalog_generation": files["catalog_generation"],
            "retrieval": semantic.local(requested, "files"),
            **({"index_generation": snapshot.index} if "trace" in files else {}),
        }
    result = None
    if body.mode in {"auto", "search"} and files is None and q == body.q:
        result = source_evidence.lookup(store, db, user, query, snapshot)
    if not result:
        result = search(store, db, user, query, mode)
    if body.mode == "auto" and files is None and q == body.q:
        declaration_leads(store, db, user, query, result)
        _image_declaration(store, db, user, query, result)
        source_evidence.check_conditions(query, result)
    if requested != body.retrieval and "retrieval" in result:
        result["retrieval"].update(requested=requested, forced_local="lookup_prefix")
    if body.context_chars:
        _context(store, db, user, result, body.context_chars, q)
    if (
        not files
        and not result["results"]
        and result["outcome"] in {"not_found", "insufficient_evidence"}
        and (sheet := _reference_sheet(store, db, user, body))
    ):
        files = sheet
        result.update(outcome="insufficient_evidence", evidence_scope="schematic_reference")
    files = attach_drawings(store, db, user, body, result, plan, files)
    if files is not None:
        result["files"] = files
    elif not (mode == "facts" or body.related or body.include_history or body.attribute):
        uiflow_navigation.attach(store, db, user, result)
    return result
