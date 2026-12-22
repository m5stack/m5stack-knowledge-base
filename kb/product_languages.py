"""Literal lookup in authorized product references in their source language."""

from __future__ import annotations

import re

from . import catalog, knowledge, parsers
from .center import LANGUAGES
from .parsers_facts import fold

_FLAGS = re.IGNORECASE | re.ASCII
_DOC = r"产品(?:页面?|文档|说明(?:页|书)?)|製品(?:ページ|マニュアル)|\bproduct (?:pages?|documents?|documentation)\b"
_EN = r"英(?:文|语|語)(?:版)?|\benglish\b"
_JA = r"日(?:文|语|本語)(?:版)?|\bjapanese\b"
_LANG = rf"(?:{_EN}|{_JA})"
_LOCALES = rf"{_LANG}(?:\s*(?:和|与|及|と|、|/|and)\s*{_LANG})?"
_PAGE = re.compile(
    rf"(?:{_LOCALES}\s*(?:的|の)?\s*(?:{_DOC})|(?:{_DOC})\s*(?:的|の|in\s+)?{_LOCALES})",
    _FLAGS,
)
_LANGUAGE = re.compile(rf"(?P<en>{_EN})|{_JA}", _FLAGS)
_ACTION = re.compile(
    r"请给我|帮我查|请问|查看|查询|查找|找一下|打开|请|给我|下载|原件|原文|正文|列出|"
    r"\b(?:find|show|get|open|download|please|the|for|me|of)\b",
    _FLAGS,
)
_DOCUMENT = re.compile(_DOC, _FLAGS)
_EDITION = re.compile(
    r"(?<![\w.+-])(?:v\d+(?:\.\d+)*[a-z]?|rev(?:ision)?[ _-]*\d+|pro|plus|max(?!\s+[a-z])|mini|lite|se|ultra)(?![\w.+-])"
    r"|增强版|普通版|标准版|原版|加强版|最新版|旧版|第[一二三四五六七八九十\d]+代|\d+(?:\.\d+)*\s*版",
    _FLAGS,
)
_QUOTED = re.compile(r'"[^"]+"|“[^”]+”|「[^」]+」')
_QUOTE_CHARS = '"“”「」'
_PAIR = re.compile(r"和|与|及|と|、|/|and", _FLAGS)
_FIELD_QUESTION = re.compile(
    r"(?:(?:(?:写|标注|注明|列出)的|的值)\s*)?(?:具体)?"
    r"(?:是多少|是什么|有哪些|有多少|是啥)(?:呢)?[?？。!！]*$"
)
_FIELD_INTRO = re.compile(
    r"^(?:(?:请问|帮我查|查看|查询|查找|请|(?:里|中|上)?的|(?:里|中|上|の)(?=[a-z0-9\s]|$))\s*)+"
)


def requested(allowed, body):
    """A locale alone also selects tutorials and API manuals."""
    if LANGUAGES not in allowed:
        return False
    f = body.filters
    if len(allowed) == 1 or f.get("source") == LANGUAGES or f.get("role") == "product_reference":
        return True
    if f.get("family") not in (None, "product") or f.get("source") not in (None, LANGUAGES):
        return False
    if f.get("locale") in {"en", "ja"} and (
        f.get("sku") or f.get("product") or f.get("family") == "product"
    ):
        return True
    return bool(_PAGE.search(body.q))


def chinese_page(db, user, asset):
    """Pin the current, same-product Chinese page, never a guessed or historical sibling."""
    if (
        asset["collection"] != LANGUAGES
        or not asset.get("language_parent_sha256")
        or asset["revision"] != asset["current_revision"]
        or "products-docs" not in user.allowed("text.read")
    ):
        return None
    # The product catalog and this translation can retain different source
    # revisions. Bind to the actual bytes approved at publication, not to a
    # commit string, a translated heading, or a potentially shared SKU.
    path = "static/zh_CN/" + asset["path"].partition("/")[2]
    ref = db.execute(
        """SELECT d.doc_id,a.asset_id,a.revision,a.sha256,
                  json_extract(a.metadata,'$.source_rev') AS source_rev
             FROM documents d JOIN assets a USING(doc_id)
             JOIN collections c ON c.id=d.collection
            WHERE d.collection='products-docs' AND c.channel='sync' AND d.path=?
              AND d.deleted_at IS NULL AND a.revision=d.current_revision
              AND a.availability='available' AND a.parse_status='ready'
              AND a.indexed_version=? AND a.sha256=?
              AND json_extract(a.metadata,'$.path')=d.path
              AND json_extract(a.metadata,'$.locale')='zh_CN'
              AND json_extract(a.metadata,'$.product')=?
              AND json_extract(a.metadata,'$.sku')=?
              AND json_extract(a.metadata,'$.series')=?
              AND EXISTS(SELECT 1 FROM snapshots s WHERE s.collection=d.collection
                         AND s.source=json_extract(a.metadata,'$.source') AND s.complete=1)""",
        (
            path,
            knowledge.PARSER_VERSION,
            asset["language_parent_sha256"],
            asset["product"],
            asset["sku"],
            asset["series"],
        ),
    ).fetchone()
    if not ref or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", ref["source_rev"] or ""):
        return None
    return dict(
        ref,
        collection="products-docs",
        locale="zh_CN",
        parser_version=knowledge.PARSER_VERSION,
        line_start=1,
        line_end=1,
    )


def _target(assets, q, *, field_question=False):
    """Resolve visible names as a conjunction. Never drop an unknown revision or qualifier."""
    if not q:
        return assets, ""
    if q.casefold().endswith(".md"):
        return [r for r in assets if q in (r["path"], r["path_in_repo"], r.get("filename"))], ""
    # Quoted text is evidence to locate, even when it spells a different product.
    phrases = _QUOTED.findall(q)
    question = _QUOTED.sub(" ", q)
    if any(char in question for char in _QUOTE_CHARS):
        return [], ""
    languages = {"en" if match["en"] else "ja" for match in _LANGUAGE.finditer(question)}
    if languages:
        assets = [a for a in assets if a["locale"] in languages]
    text = _LANGUAGE.sub(" ", _PAGE.sub(" ", question))
    text = catalog._query_text(_DOCUMENT.sub(" ", text))
    # Include the localized heading, which can differ from both the catalog
    # label and the Chinese product name. No alias can widen the visible scope.
    local = [
        {**a, "aliases": [*a.get("aliases", []), a["title"]]} if a["title"] != a["product"] else a
        for a in assets
    ]
    labels = catalog._labels(local, text, mentions_only=True)
    spans = catalog._model_spans(text, labels)
    if spans:
        owners = set.intersection(*(set(labels[hit]) for _, _, hit in spans))
        assets = [a for a in assets if a["product"] in owners]
    rest = catalog._without(text, spans)
    if len(languages) > 1 and _PAIR.fullmatch(rest.strip()):
        rest = ""
    if spans:
        rest = catalog._BRAND.sub(" ", rest)
        rest = re.sub(r"\bsku\s*[:：]?", " ", rest, flags=_FLAGS)
    if field_question:
        # Discard only the introduction. Words such as "of" in a printed
        # English field and the first character of 中心周波数 are significant.
        rest = _FIELD_INTRO.sub("", rest.strip())
    else:
        rest = _ACTION.sub(" ", rest).strip(" \t\r\n，。！？:：、?.!")
        rest = re.sub(r"^(?:里|中)?的|^(?:里|中|の)(?=\s|$)", "", rest).strip()
    if _EDITION.search(rest):
        return [], ""
    return assets, " ".join([rest, *phrases]).strip()


def rank_files(assets, q):
    scope, rest = _target(assets, q)
    if rest:
        return []
    return sorted(scope, key=lambda a: (a["path"], -a["revision"]))


def _support(text):
    phrases = [fold(match[1:-1]) for match in _QUOTED.findall(text)]
    terms = knowledge._WORD.findall(fold(text))
    if not terms or len(terms) > 48:
        return None
    patterns = []
    for term in terms:
        if term.isascii():
            patterns.append(
                re.compile(r"(?<![a-z0-9_.+-])" + re.escape(term) + r"(?![a-z0-9_+]|[.-][a-z0-9])")
            )
        else:
            patterns.append(re.compile(re.escape(term)))

    def accepts(row, owner):
        material = fold(row["heading"] + " " + row["snippet"])
        return all(p.search(material) for p in patterns) and all(t in material for t in phrases)

    return accepts


def _field_label(text):
    return fold(" ".join(text.strip(_QUOTE_CHARS).split()))


def table_dividers(db, sid, first=1, last=parsers.MAX_LINES):
    """Find stranded Markdown separators, including those with a new column count.

    The indexed table's own divider is absent from chunks. A second table
    without a blank line may leave its divider in the preceding table's body.
    """
    for line, snippet in db.execute(
        """SELECT line_start,snippet FROM chunks
           WHERE asset_id=? AND line_start BETWEEN ? AND ? AND line_start=line_end
           AND instr(snippet,'|')>0 AND instr(snippet,'-')>0 ORDER BY line_start""",
        (sid, first, last),
    ):
        parts = snippet.strip().strip("|").split("|")
        if len(parts) > 1 and all(parsers._REFERENCE_DIVIDER.fullmatch(s) for s in parts):
            yield line


def _table_row(db, sid, line, text):
    row = {"snippet": text, "citation": {"asset_id": sid, "line_start": line, "line_end": line}}
    _table_context(db, row)
    return row


def _printed_field(db, text):
    """Require a whole label and a data row bound to a header in this revision."""
    label = _field_label(text)

    def accepts(row, owner):
        cells = parsers.reference_cells(row["snippet"].strip())
        if len(cells) < 2 or not cells[1] or fold(cells[0]) != label:
            return False
        if row["line_start"] != row["line_end"]:
            return False
        return "table_header" in _table_row(db, row["asset_id"], row["line_start"], row["snippet"])

    return accepts


def _field_order(text):
    """Prefer a printed field over prose about the field. Keep its original BM25 score."""
    label = _field_label(text)

    def order(row):
        content = row["snippet"].strip()
        if "|" not in content:
            return (2,)
        fields = parsers._cells(content)
        if len(fields) < 2 or not fields[1] or fold(fields[0]) != label:
            return (2,)
        return (0 if parsers._SPEC.fullmatch(row["heading"]) else 1,)

    return order


def _table_context(db, row):
    """Attach complete printed labels from this revision without selecting a column."""
    value = row.get("snippet", "").strip()
    if not value.startswith("|") or value.count("|") < 2:
        return
    cite = row["citation"]
    sid, line = cite["asset_id"], cite["line_start"]
    if line != cite["line_end"]:
        return
    info = db.execute(
        "SELECT header_line FROM table_headers WHERE asset_id=? AND line=?", (sid, line)
    ).fetchone()
    # Missing associations include malformed first rows and successive
    # incomplete rows. The separator is not itself an indexed passage.
    # Never guess a header from an earlier table or a pipe expression.
    row["table_notice"] = "verify_columns"
    if not info:
        return
    header = info[0]
    first = header + 2
    # The row immediately before a new divider is a heading, not a value.
    if first > line or any(table_dividers(db, sid, first, line + 1)):
        return
    chunks = {}
    for n, text in db.execute(
        """SELECT line_start,snippet FROM chunks
             WHERE asset_id=? AND line_start IN (?,?,?) AND line_start=line_end""",
        (sid, header, first, line),
    ):
        if n in chunks:  # Long lines are split into overlapping snippets.
            return
        chunks[n] = text
    if chunks.get(line) != value or header not in chunks:
        return

    # Only the first data row in this very table can distinguish names
    # shared by two or more columns.
    skus = None
    codes = parsers.reference_cells(chunks.get(first, ""))
    if first < line and codes and codes[0].casefold() == "sku":
        if not db.execute(
            "SELECT 1 FROM table_headers WHERE asset_id=? AND line=? AND header_line=?",
            (sid, first, header),
        ).fetchone():
            return
        skus = chunks[first]
    if not parsers.reference_shape(chunks[header], value, skus):
        return
    if skus:
        row["table_skus"] = skus
        cite["sku_line"] = first
    row.pop("table_notice")
    row["table_header"] = chunks[header]
    cite["header_line"] = header


def _command(row):
    """Read a labelled function and its printed command, never infer protocol bytes."""
    labels = [fold(s) for s in parsers.reference_cells(row.get("table_header", ""))]
    values = parsers.reference_cells(row.get("snippet", ""))
    if len(labels) != len(values) or row.get("table_skus"):
        return None
    for function, command in (("function", "command"), ("機能", "コマンド"), ("功能", "指令字节串")):
        if labels.count(function) == labels.count(command) == 1:
            name, value = values[labels.index(function)], values[labels.index(command)]
            if name and value:
                return fold(name), value
    return None


def _other_command(db, first, supports, *, aliases=False):
    """Check the same revision even when the reader asked for only one passage."""
    if not (printed := _command(first)):
        return None
    cite = first["citation"]
    sid, line = cite["asset_id"], cite["line_start"]
    candidates = db.execute(
        """SELECT c.line_start,c.heading,c.snippet FROM table_headers t
           JOIN chunks c ON c.asset_id=t.asset_id AND c.line_start=t.line
           WHERE t.asset_id=? AND t.line<>? AND c.line_start=c.line_end
           ORDER BY t.line""",
        (sid, line),
    )
    for row in candidates:
        if (not aliases and printed[0] not in fold(row["snippet"])) or not supports(row, None):
            continue
        number = row["line_start"]
        other = _table_row(db, sid, number, row["snippet"])
        # Exact command lookups already bound each row to the same query.
        # "Set X" and "Set Y" may share a short label but disagree on bytes.
        if (pair := _command(other)) and (aliases or pair[0] == printed[0]) and pair[1] != printed[1]:
            return sorted((number, line))
    return None


def protocol_command(db, result, supports, *, aliases=False):
    """A command table may have moved from a product translation into its own protocol."""
    first = result["results"][0]
    candidate = {**first, "citation": dict(first["citation"])}
    _table_context(db, candidate)
    if not _command(candidate):
        return
    first.update(candidate)
    if lines := _other_command(db, first, supports, aliases=aliases):
        first["review_required"] = True
        result.update(
            outcome="ambiguous",
            clarification=(
                f"本版协议第 {lines[0]} 行和第 {lines[1]} 行对同名功能列出了不同指令。"
                "请核对章节、参数说明和原厂手册，勿直接下发。"
            ),
        )


def search(db, assets, q, limit):
    """Search only the authorized posting list. Do not promote translations to facts."""
    # Match before quoted phrases are moved to the end by _target. Removing
    # a question ending is safe only for a whole field on a resolved product.
    ending = _FIELD_QUESTION.search(q)
    if ending:
        q = q[: ending.start()].rstrip()
    scope, rest = _target(assets, q, field_question=bool(ending))
    missing = {"results": [], "total": 0, "outcome": "insufficient_evidence"}
    if not scope or (ending and not rest):
        return missing
    if rest:
        supports = _support(rest)
        if not supports:
            return missing
    else:
        supports = None
    owners = sorted({a["product"] for a in scope})
    # An exact shared code can originate in the query or in filters.sku.
    # Resolve it before checking which of the two pages mentions a feature.
    ambiguous = len(owners) > 1 and any(
        all(code in catalog._skus(a) for a in scope) for code in catalog._skus(scope[0])
    )
    # Offer an introduction for each visible owner, never a guessed spec.
    if ambiguous:
        rest, supports = "", None
    elif ending and len(owners) != 1:
        return missing
    items, count = knowledge._passages(
        db,
        {a["asset_id"]: a for a in scope},
        rest,
        limit,
        only_first=not rest,
        support=_printed_field(db, rest) if ending and rest else supports,
        prefer_row=_field_order(rest) if rest else None,
    )
    if not items:
        return missing
    for row in items:
        row["review_required"] = True
        row["reference_match"] = "candidate" if ambiguous else "passage" if rest else "catalog"
        if rest:
            _table_context(db, row)
    result = {"results": items, "total": count, "outcome": "found"}
    if ambiguous:
        result.update(
            outcome="ambiguous",
            candidate_products=owners,
            clarification="多个产品共用此 SKU，请指定产品全名或文档路径。",
        )
    elif supports and count > 1 and (lines := _other_command(db, items[0], supports)):
        result.update(
            outcome="ambiguous",
            clarification=(
                f"首条引用所在页的第 {lines[0]} 行和第 {lines[1]} 行列出了同名功能，"
                "指令内容不同。请补充章节名并核对原表。"
            ),
        )
    return result
