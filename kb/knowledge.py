"""Local retrieval over an explicit, caller-authorized set of immutable revisions.

The manifest owns permissions and current pointers. This separate, rebuildable
database never expands the allowed IDs and keeps historical extracted text.
"""

from __future__ import annotations

import heapq
import json
import math
import re
import sqlite3
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict

from . import (
    lexical,
    literal,
    media,
    packaging,
    pdf_index,
    pdf_query,
    pdf_topics,
    prose,
    technical,
    titles,
    uiflow,
    uiflow_lookup,
    variants,
)
from .catalog import (
    _BRAND,
    CatalogView,
    _skus,
    _visible,
    bind_text_scope,
    filter_assets,
    has_spoken_label,
    leading_model,
    names_in_query,
    resolve_query,
    shared_target,
    spoken_labels,
    text_records,
)
from .catalog import text_owner as _owner
from .catalog import text_record as _owner_record
from .parsers import PARSER_VERSION, Parsed, parse
from .parsers_facts import (
    FIELD_MODIFIER,
    LABELS,
    QUESTIONS,
    choose_facts,
    fold,
    key_for,
    requested_keys,
)

__all__ = ["PARSER_VERSION", "init_index", "parse", "publish", "query", "read_text", "series_in_query"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS extracted(
    asset_id TEXT PRIMARY KEY, parser TEXT NOT NULL, text TEXT NOT NULL,
    page_starts TEXT NOT NULL, num_chunks INTEGER NOT NULL, token_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS extracted_stats ON extracted(asset_id,parser,num_chunks,token_count);
CREATE TABLE IF NOT EXISTS chunks(
    id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL, line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL, page INTEGER, heading TEXT NOT NULL, snippet TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_asset ON chunks(asset_id,line_start);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(title, heading, body);
CREATE VIRTUAL TABLE IF NOT EXISTS center_fts USING fts5(title, heading, body);
CREATE VIRTUAL TABLE IF NOT EXISTS pdf_fts USING fts5(title, heading, body);
CREATE VIRTUAL TABLE IF NOT EXISTS portal_fts USING fts5(title, heading, body);
CREATE VIRTUAL TABLE IF NOT EXISTS language_fts USING fts5(title, heading, body);
CREATE VIRTUAL TABLE IF NOT EXISTS center_terms USING fts5(heading,body,detail=column);
CREATE TABLE IF NOT EXISTS facts(
    asset_id TEXT NOT NULL, product TEXT NOT NULL, key TEXT NOT NULL,
    attribute TEXT NOT NULL, value TEXT NOT NULL, unit TEXT, condition TEXT,
    line INTEGER NOT NULL, cell_column INTEGER NOT NULL, header_line INTEGER NOT NULL,
    origin TEXT NOT NULL, refdes TEXT
);
CREATE INDEX IF NOT EXISTS facts_asset ON facts(asset_id, key)
"""


def init_index(db: sqlite3.Connection) -> None:
    for statement in [*_SCHEMA.split(";"), *titles.SCHEMA.split(";")]:
        db.execute(statement)
    pdf_index.init(db)


_WORD = re.compile(
    r"[a-z0-9]+(?:[-._+][a-z0-9]+)*|[\u3400-\u9fff\u3040-\u30ff]+", re.IGNORECASE | re.ASCII
)
_UNIT = r"(?:kb|mb|gb|mg|g|kg|mv|v|ghz|mhz|khz|hz|mah|ma|mm|cm|m|pa|hpa|kpa|mpa)"
_QUANTITY = re.compile(
    rf"(?<![a-z0-9_.+-])([+-]?\d+(?:\.\d+)?)\s*({_UNIT})(?![a-z0-9_+-]|\.[a-z0-9])",
    re.ASCII,
)
_API_IDENTIFIER = re.compile(
    r"(?<![\w.])[a-z_]\w*(?:\.[a-z_]\w*)+(?!\w|\.\w)", re.ASCII | re.IGNORECASE
)


def _tokens(text: str) -> list[str]:
    """CJK bigrams and ASCII identifiers. Encode punctuation inside model numbers."""
    tokens = []
    for word in _WORD.findall(fold(text)):
        if word.isascii():
            if not word.isalnum():
                # Preserve both the entire identifier and individual method/path tokens.
                tokens.append("id" + word.encode().hex())
                tokens.extend(re.split(r"[-._+]", word))
            else:
                tokens.append(word)
        elif len(word) == 1:
            tokens.append(word)
        else:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def _table(asset):
    if asset.get("media"):
        return "pdf_fts"
    # Private manuals must not affect public document scores or model inputs.
    return {
        "docs-center": "center_fts",
        "internal-docs": "portal_fts",
        "product-languages": "language_fts",
    }.get(asset.get("collection"), "chunks_fts")


def discard(db: sqlite3.Connection, sid: str) -> None:
    pdf_index.discard(db, sid)
    db.execute("DELETE FROM title_seals WHERE asset_id=?", (sid,))
    db.execute("DELETE FROM table_headers WHERE asset_id=?", (sid,))
    db.execute("DELETE FROM titles WHERE asset_id=?", (sid,))
    db.execute("DELETE FROM pdf_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)", (sid,))
    db.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)", (sid,))
    db.execute("DELETE FROM center_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)", (sid,))
    db.execute("DELETE FROM portal_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)", (sid,))
    db.execute(
        "DELETE FROM language_fts WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)", (sid,)
    )
    db.execute(
        "DELETE FROM center_terms WHERE rowid=(SELECT min(id) FROM chunks WHERE asset_id=?)", (sid,)
    )
    db.execute("DELETE FROM chunks WHERE asset_id=?", (sid,))
    db.execute("DELETE FROM facts WHERE asset_id=?", (sid,))
    db.execute("DELETE FROM extracted WHERE asset_id=?", (sid,))


def publish(db: sqlite3.Connection, asset: dict, parsed: Parsed) -> None:
    """Replace only one immutable ID. The caller owns the transaction and freshness check."""
    sid = asset["asset_id"]
    discard(db, sid)
    document = titles.publish(db, asset, parsed)
    # Preserve the literal path channel for local matching of filenames and
    # identifiers. Only the titles table can be a source for remote encoding.
    identity = [asset.get(k) or "" for k in ("path", "product", "sku", "subject")]
    if document.label not in identity:
        identity.append(document.label)
    title = _tokens(" ".join(identity))
    fields = {f.line: f.attribute for f in parsed.facts if f.origin == "spec"}
    heading_lines = {n for n, _, _ in parsed.headings}
    length = 0
    fts = _table(asset)
    first = None
    sections, content = set(), set()
    for passage in parsed.passages:
        cursor = db.execute(
            "INSERT INTO chunks(asset_id,line_start,line_end,page,heading,snippet) VALUES(?,?,?,?,?,?)",
            (sid, passage.line_start, passage.line_end, passage.page, passage.heading, passage.snippet),
        )
        # Moving a printed label between equal-weight FTS columns preserves TF,
        # IDF and document length. The same label must not score as body as well.
        label = fields.get(passage.line_start)
        text = titles.body(passage.snippet, passage.line_start in heading_lines)
        field_title, value = titles.split_field(text, label)
        heading, body = _tokens(passage.heading) + _tokens(field_title), _tokens(value)
        if fts == "center_fts":
            first = first or cursor.lastrowid
            sections.update(heading)
            content.update(body)
        length += len(title) + len(heading) + len(body)
        db.execute(
            f"INSERT INTO {fts}(rowid,title,heading,body) VALUES(?,?,?,?)",
            (cursor.lastrowid, " ".join(title), " ".join(heading), " ".join(body)),
        )
    if first is not None:
        # One posting list per page. Candidates can match a task and a tool
        # in different sections. Citations still use individual passages.
        db.execute(
            "INSERT INTO center_terms(rowid,heading,body) VALUES(?,?,?)",
            (first, " ".join(sorted(sections)), " ".join(sorted(content))),
        )
    db.executemany(
        "INSERT INTO facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            (
                sid,
                f.product,
                key_for(f.attribute),
                f.attribute,
                f.value,
                f.unit,
                f.condition,
                f.line,
                f.column,
                f.header_line,
                f.origin,
                f.refdes,
            )
            for f in parsed.facts
        ),
    )
    starts = json.dumps(parsed.page_starts)
    db.execute(
        "INSERT OR REPLACE INTO extracted VALUES(?,?,?,?,?,?)",
        (
            sid,
            PARSER_VERSION,
            parsed.text,
            starts,
            len(parsed.passages),
            length,
        ),
    )
    if parsed.page_starts:
        pdf_index.insert(db, pdf_index.positions(sid, PARSER_VERSION, parsed.text, starts))


def _citation(asset: dict, first: int, last: int, page: int | None = None) -> dict:
    cite = {key: asset[key] for key in ("asset_id", "collection", "doc_id", "revision")}
    cite.update(line_start=first, line_end=last, parser_version=PARSER_VERSION)
    if page is not None:
        cite.update(page=page)
    return cite


def _line_offset(text: str, line: int, *, allow_end=False) -> int:
    """Locate one line without materializing a list of every line in a long manual."""
    if line == 1:
        return 0
    if line < 1 or text.count("\n") < line - 1:
        raise ValueError("Line not present in this revision")
    # Halve the search interval each time. Total characters examined is bounded
    # by a small multiple of the length, even if the document has tiny lines.
    start, end, left = 0, len(text), line - 1
    while end - start > 1024:
        middle = (start + end) // 2
        count = text.count("\n", start, middle)
        if count < left:
            start, left = middle, left - count
        else:
            end = middle
    for _ in range(left):
        start = text.index("\n", start, end) + 1
    if start == len(text) and not allow_end:
        raise ValueError("Line not present in this revision")
    return start


def _context_offset(text, line, before, limit, *, start=0, stop=None, snippet=None):
    """Keep the cited line in view without walking into an earlier sheet."""
    target = offset = _line_offset(text, line)
    if target < start or (stop is not None and target >= stop):
        raise ValueError("Line outside context page")
    leading = limit // 2
    if snippet:
        # 只在引用行内锚定片段，并为命中保留足够的窗口。
        fragment = snippet.partition("\n")[0].strip()
        end = text.find("\n", target, stop)
        at = text.find(fragment, target, stop if end < 0 else end)
        if at >= target:
            space = max(0, limit - len(fragment))
            if at - target > space // 2:
                return at - space // 2
            leading = min(leading, space - (at - target))
    for _ in range(min(before, line - 1)):
        if offset <= start:
            break
        earlier = max(start, text.rfind("\n", start, offset - 1) + 1)
        if target - earlier > leading:
            break
        offset = earlier
    return offset


def read_text(
    db: sqlite3.Connection,
    asset: dict,
    offset: int,
    limit: int,
    *,
    line=None,
    before=0,
    page=None,
    page_focus=None,
    line_focus=None,
) -> dict | None:
    """Character offsets into normalized UTF-8 text. Lines and PDF pages are 1-based."""
    if not isinstance(offset, int) or not isinstance(limit, int) or offset < 0 or limit <= 0:
        raise ValueError("Invalid text range")
    # Only the unified endpoint supplies the line from a verified hit.
    # The public read contract still forbids a page plus a line or "before".
    if page_focus is not None and (page is None or offset or line is not None or before):
        raise ValueError("Expected a pinned PDF context")
    part = None
    if type(page) is int and 1 <= page <= pdf_index.MAX_PAGES and line is None and not before:
        part = pdf_index.read(db, asset["asset_id"], PARSER_VERSION, page)
    if part is not None:
        text, base, first, total = part
        pages = None
        boundary = base + len(text)
    else:
        row = db.execute(
            "SELECT text,page_starts FROM extracted WHERE asset_id=? AND parser=?",
            (asset["asset_id"], PARSER_VERSION),
        ).fetchone()
        if row is None:
            return None
        text, starts = row
        pages = json.loads(starts)
        base, first = 0, 1
        total = boundary = len(text)
    if page is not None:
        start = base
        if pages is not None and (
            line is not None or before or type(page) is not int or not 1 <= page <= len(pages)
        ):
            raise ValueError("Choose one physical PDF page or a line")
        if pages is not None:
            start = _line_offset(text, pages[page - 1], allow_end=True)
            if page < len(pages):
                boundary = _line_offset(text, pages[page], allow_end=True) - 1
        if page_focus is not None:
            absolute_line, snippet = page_focus
            offset = base + _context_offset(
                text,
                absolute_line - first + 1,
                8,
                limit,
                start=start - base,
                stop=boundary - base,
                snippet=snippet,
            )
        offset = offset or start
        if not start <= offset <= boundary:
            raise ValueError("Offset outside PDF page")
    elif line is not None:
        if offset:
            raise ValueError("Choose a line or a character offset")
        offset = _context_offset(text, line, before, limit, snippet=line_focus)
    elif before:
        raise ValueError("Context requires a line number")
    if offset > boundary:
        raise ValueError("Offset outside revision")
    segment = text[offset - base : min(boundary, offset + limit) - base]
    first += text.count("\n", 0, offset - base)
    if page is None and not segment and offset and text.endswith("\n"):
        first -= 1
    last = first + segment[:-1].count("\n")
    cite = _citation(asset, first, last)
    if pages is None:
        cite.update(page=page, page_end=page)
    elif pages:
        cite.update(page=bisect_right(pages, first), page_end=bisect_right(pages, last))
    end = offset + len(segment)
    return {
        "text": segment,
        "offset": offset,
        "limit": limit,
        "total": total,
        "next_offset": end if end < boundary else None,
        **({"page_end_offset": boundary} if page is not None else {}),
        "citation": cite,
    }


def _ids(assets: dict[str, dict]) -> str:
    # A single parameter also works on SQLite builds with a low host parameter limit.
    return json.dumps(list(assets), separators=(",", ":"))


def _fact_results(db, assets, keys, q, *, assembly=None):
    values = [_ids(assets), PARSER_VERSION]
    sql = """
        SELECT f.* FROM facts f JOIN extracted e USING(asset_id)
        WHERE f.asset_id IN (SELECT value FROM json_each(?)) AND e.parser=?
    """
    # New short labels are matched at query time, without changing already
    # published facts. This branch is limited to explicitly named products.
    semantic = bool(set(keys).intersection(technical.TERMS))
    # A qualifier may be printed in an original field label that predates
    # the query vocabulary. Retain those rows for local, in-cell validation.
    if keys and not semantic and not assembly:
        sql += " AND f.key IN (SELECT value FROM json_each(?))"
        lookup = list(keys)
        if "microphone_count" in keys:
            lookup.extend(("microphone", "audio_codec"))
        if "key_count" in keys:
            lookup.extend(("keyboard", "buttons"))
        if "standby_current" in keys:
            lookup.append("current")
        if "battery_capacity" in keys:
            lookup.extend(technical.CAPACITY_LABELS)
        if "soc" in keys:
            lookup.append("mcu")
        if "cpu" in keys:
            lookup.append("soc")
        values.append(json.dumps(lookup))
    items = []
    # A unit shared across coordinated states applies to each reading.
    paired = technical.paired_currents(q) if len(keys) > 1 else ()
    supports = literal.reading_filter(q, ["current"] if paired and set(keys) <= set(paired) else keys)
    for row in db.execute(sql, values):
        asset = assets[row["asset_id"]]
        owner = _owner(asset)
        if row["origin"] == "comparison":
            # A column is evidence for the named model only. Never inherit columns
            # for accessories or other hardware revisions into the page owner.
            labels = [owner, *(asset.get("aliases") or [])]
            if not owner or fold(row["product"]) not in map(fold, labels):
                continue
        if not keys and q and fold(row["attribute"]) not in fold(q):
            continue
        item = {k: row[k] for k in ("key", "attribute", "value", "unit", "condition", "origin")}
        citation = _citation(asset, row["line"], row["line"])
        citation.update(column=row["cell_column"], header_line=row["header_line"])
        if row["refdes"]:
            citation["refdes"] = row["refdes"]
        item.update(
            type="fact",
            product=owner,
            sku=asset.get("sku"),
            version=asset.get("version"),
            hardware_version=asset.get("hardware_version"),
            citation=citation,
            snippet=f"{row['attribute']} | {row['value']}",
        )
        if semantic and (meaning := technical.label_key(item, keys, q)):
            item["matched_key"] = meaning
            if meaning == "gas_accuracy" and not technical.covers_concentration(db, item, q):
                continue
        if "battery_capacity" in keys and item["key"] in technical.CAPACITY_LABELS:
            if not technical.has_capacity(item):
                continue
            item["matched_key"] = "battery_capacity"
        if (
            item["key"] == "battery_capacity"
            and "battery_capacity" in keys
            and re.search(r"毫安时|安时|mAh", q, re.IGNORECASE)
            and not technical.has_capacity(item)
        ):
            continue
        match = item.get("matched_key", item["key"])
        if match in paired and not technical.has_current(item):
            continue
        if match in {"startup_time", "sensitivity", "mode_current"} and match in keys:
            valid, ambiguous = technical.state_condition(item, q, match)
            if not valid:
                continue
            if ambiguous:
                item["_ask_condition"] = True
        if match == "runtime" and not technical.supports_runtime(q, item["value"]):
            continue
        if match == "operating_power" or (
            match in {"standby_current", "current", "load_point", "sleep_current", "read_current"}
            and keys
            and (
                match == "load_point"
                or re.search(r"\s+/\s+|[;；]", item["value"])
                or technical.points(q)
                or technical.ports(q)
                or technical.has_operating_condition(q)
            )
        ):
            valid, ambiguous = technical.conditioned(item, q)
            if not valid:
                continue
            if ambiguous:
                item["_ask_condition"] = True
        if not lexical.rate_supported(item) or (supports and not supports(item)):
            continue
        items.append(item)
    if not keys and q and items:
        # "输入电压" is more specific than "电压".
        longest = max(len(x["attribute"]) for x in items)
        items = [x for x in items if len(x["attribute"]) == longest]
    return choose_facts(items, keys, q, assembly=assembly)


# SQLite's built-in bm25() uses global document frequencies, even after a SQL
# permissions filter. Recompute statistics on the visible snapshot to avoid
# changing ranking when invisible or superseded documents are added.
def _bm25(n, average, df):
    idf = {term: math.log(1 + (n - count + 0.5) / (count + 0.5)) for term, count in df.items()}

    def rank_candidate(entry):
        tf, body_tf, size, row = entry
        norm = 1.2 * (0.25 + 0.75 * size / average)
        # Split each term's *saturated* BM25 contribution proportionally,
        # so the fields add back to the actual ordering score.
        score = body_score = 0.0
        for t, f in tf.items():
            factor = idf[t] * 2.2 / (f + norm)
            score += factor * f
            body_score += factor * body_tf[t]
        return (
            score,
            row,
            {
                "bm25_title": round(score - body_score, 6),
                "bm25_content": round(body_score, 6),
            },
        )

    return rank_candidate


class Passage(dict):
    """片段编号只在本次索引快照内有效，不写入对外引用或模型输入。"""

    def __init__(self, chunk_id, data):
        super().__init__(data)
        self.chunk_id = chunk_id


def _passage(asset, row, score, fields, *, chunk_id=None):
    return Passage(
        chunk_id,
        {
            "type": "passage",
            "product": _owner(asset),
            "sku": asset.get("sku"),
            "version": asset.get("version"),
            "heading": row["heading"],
            "snippet": row["snippet"],
            "score": round(score, 6),
            **({"scores": fields} if fields else {}),
            "citation": _citation(asset, row["line_start"], row["line_end"], row["page"]),
        },
    )


def _passages(
    db,
    assets,
    q,
    limit,
    *,
    only_first=False,
    required=(),
    support=None,
    method=None,
    pages=False,
    preferred_literal=None,
    prefer_row=None,
    guide=None,
):
    if not guide and not (only_first or support or method):
        guide = uiflow.focus(assets, q, required)
    if guide:
        assets = guide.pages
        q += " " + guide.method
        if isinstance(guide, uiflow.BoardRow) and guide.i2c:
            # In the Port A table I2C is identified by the pair of column
            # labels. Require both labels and the exact board in this row.
            required = [v for v in required if v != "i2c"] + ["scl", "sda"]
            support = guide.matches
    ids = _ids(assets)
    bindings = [ids, PARSER_VERSION]
    if only_first:
        rows = db.execute(
            """
            SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
            WHERE c.asset_id IN (SELECT value FROM json_each(?)) AND e.parser=?
            AND c.id=(SELECT min(id) FROM chunks WHERE asset_id=c.asset_id)
            ORDER BY c.asset_id
        """,
            bindings,
        )
        ranked = [(0, row, {}) for row in rows]
        total = len(ranked)
    else:
        # A dotted quantity is indexed both as a whole and as parts. Its
        # suffix alone (7g from 72.7g) is never sufficient evidence. Support
        # both "16MB" and "16 MB" without changing stored token positions.
        quantities = list(dict.fromkeys(_QUANTITY.findall(fold(q))))
        if len(quantities) > 32:
            raise ValueError("Too many quantities")
        spellings = " ".join(f"{n}{u} {n} {u}" for n, u in quantities)
        terms = list(dict.fromkeys(_tokens(q + " " + spellings)))[:48]
        if not terms:
            return [], 0
        # All FTS syntax comes from tokenization, never from the request.
        expr = "(" + " OR ".join(f'"{term}"' for term in terms) + ")"
        identifiers = [
            re.compile(r"(?<![a-z0-9_.+-])" + re.escape(n) + r"\s*" + u + r"(?![a-z0-9_+-]|\.[a-z0-9])")
            for n, u in quantities
        ]
        for identifier in required:
            tokens = _tokens(identifier)
            if not tokens:
                return [], 0
            token = f'{{heading body}} : "{tokens[0]}"'
            # A complete method token already satisfies the OR expression.
            # Avoid scanning every page with "read" or "value" in its title.
            expr = token if method and tuple(required) == (fold(method),) else expr + " AND " + token
            identifiers.append(
                re.compile(
                    r"(?<![a-z0-9_.+-])" + re.escape(fold(identifier)) + r"(?![a-z0-9_+-]|\.[a-z0-9_])"
                )
            )
        # On common words filtering *after* a global FTS match makes product
        # lookups scan every instructional page. Keep the same authorized
        # statistics and citations with independent posting lists.
        scopes = {_table(a) for a in assets.values()}
        # A library can contain user uploads and curated drawings together.
        # Search only the posting lists needed for the authorized assets.
        if len(scopes) > 1 and scopes != {"pdf_fts", "chunks_fts"}:
            raise ValueError("Search each documentation index separately")
        statements = []
        for fts in sorted(scopes or {"chunks_fts"}):
            columns = f"SELECT c.*, {fts}.title, {fts}.heading AS h_tokens, {fts}.body"
            if 1 <= len(assets) <= 16:
                # FTS5 can seek inside a document range. Only use the bounds
                # as a hint: rowids may have gaps or belong to other readers.
                # Resolve the parser once per asset, then MATCH before loading
                # snippets. Without the second CROSS JOIN SQLite 3.45 can
                # repeat the entire full-text lookup for every document row.
                statements.append(f"""
                    {columns}
                    FROM (
                        SELECT asset_id, min(id) lo, max(id) hi FROM chunks
                        WHERE asset_id IN (SELECT value FROM json_each(?)) GROUP BY asset_id
                    ) b
                    CROSS JOIN extracted e ON e.asset_id=b.asset_id AND e.parser=?
                    CROSS JOIN {fts}
                    CROSS JOIN chunks c ON c.id={fts}.rowid AND c.asset_id=b.asset_id
                    WHERE {fts} MATCH ? AND {fts}.rowid BETWEEN b.lo AND b.hi
                    """)
            else:
                statements.append(f"""
                    {columns}
                    FROM {fts} JOIN chunks c ON c.id={fts}.rowid JOIN extracted e USING(asset_id)
                    WHERE c.asset_id IN (SELECT value FROM json_each(?)) AND e.parser=?
                    AND {fts} MATCH ?
                    """)
        rows = db.execute(" UNION ALL ".join(statements), [*bindings, expr] * len(statements))
        n, length = db.execute(
            """
            SELECT sum(num_chunks),sum(token_count) FROM extracted
            WHERE asset_id IN (SELECT value FROM json_each(?)) AND parser=?
        """,
            bindings,
        ).fetchone()
        average = (length or 1) / (n or 1)
        df = Counter()
        stats = []
        wanted = set(terms)
        # Titles, headings and even example bodies recur across many passages.
        # Share counts only within this call, after filtering and at the same
        # weight. Each row still contributes separately to document frequency.
        # Keep the first occurrence order for floating-point BM25.
        field_stats = {1: {}, 2: {}}
        single = terms[0] if len(terms) == 1 else None

        def counts(text, weight):
            table = field_stats[weight]
            hit = table.get(text)
            if hit is not None:
                return hit
            words = text.split()
            matches = {}
            if single:
                if count := words.count(single):
                    matches[single] = count * weight
            else:
                for word in words:
                    if word in wanted:
                        matches[word] = matches.get(word, 0) + weight
            result = len(words), matches
            if len(field_stats[1]) + len(field_stats[2]) < 4096:
                table[text] = result
            return result

        for row in rows:
            if support and not support(row, _owner(assets[row["asset_id"]])):
                continue
            if isinstance(guide, uiflow_lookup.ParameterFocus) and row["id"] in guide.parameters:
                # Keep the declaration heading. Score and cite just the requested
                # parameter even when the index groups multiple argument lines.
                number, line = guide.parameters[row["id"]]
                row = dict(
                    row, line_start=number, line_end=number, snippet=line, body=" ".join(_tokens(line))
                )
            if identifiers:
                # Decomposed compound tokens improve recall, but an explicit
                # part number still needs a literal, whole identifier in evidence.
                content = fold(row["heading"] + " " + row["snippet"])
                if not all(pattern.search(content) for pattern in identifiers):
                    continue
            title_len, title = counts(row["title"], 1)
            heading_len, heading = counts(row["h_tokens"], 2)
            body_len, body = counts(row["body"], 2)
            if not title and not heading:
                # The two read-only inputs to BM25 are identical for body-only hits.
                tf = body_tf = body
            else:
                tf = title.copy()
                for word, count in heading.items():
                    tf[word] = tf.get(word, 0) + count
                body_tf = dict.fromkeys(tf, 0)
                for word, count in body.items():
                    tf[word] = tf.get(word, 0) + count
                    body_tf[word] = count
            if tf:
                df.update(tf.keys())
                stats.append((tf, body_tf, title_len + heading_len + body_len, row))
        rank_candidate = _bm25(n, average, df)

        # For a bare API identifier the declaration owns the reference. An
        # example nested under it may repeat the method many times. Keep the
        # actual BM25 components and distinguish the two before limiting.
        declaration = (
            re.compile(
                r"^#{1,6}\s+(" + re.escape(method) + r")[\t ]*(?:\(|\n|$)", re.IGNORECASE | re.ASCII
            )
            if method
            else None
        )

        def ordering(entry):
            score, row, _ = entry
            priority = ()
            if declaration:
                asset = assets[row["asset_id"]]
                example = asset.get("role") == "example"
                direct = declaration.match(row["snippet"]) if not example else None
                # Some firmware classes export aliases that differ only in
                # case. Prefer the spelling supplied by the caller, then the
                # original declaration over a translated excerpt.
                priority = (
                    not direct,
                    example,
                    bool(direct and direct[1] != method),
                    bool(direct and asset.get("locale") == "zh_CN"),
                )
            elif prefer_row:
                priority = prefer_row(row)
            elif preferred_literal:
                priority = (not bool(preferred_literal.search(row["snippet"])),)
            elif guide:
                priority = guide.priority(row)
            return priority, -score, row["asset_id"], row["id"]

        if isinstance(guide, uiflow.OperationFocus) and guide.evidence:
            # The supporting controller row must not stand in for a missing
            # operation. Keep it adjacent to the best actual API explanation.
            proof = next((r for r in stats if guide.support(r[-1])), None)
            if not proof or len(stats) == 1:
                return [], 0
            total = len(stats)
            stats.remove(proof)
            ranked = heapq.nsmallest(limit, map(rank_candidate, stats), key=ordering)
            ranked.insert(1, rank_candidate(proof))
        elif pages:
            # One physical page can span several matching chunks. Keep the
            # best supporting passage and count each page only once.
            best = {}
            for entry in map(rank_candidate, stats):
                row = entry[1]
                key = (row["asset_id"], row["page"])
                if key not in best or ordering(entry) < ordering(best[key]):
                    best[key] = entry
            total = len(best)
            ranked = heapq.nsmallest(limit, best.values(), key=ordering)
        else:
            total = len(stats)
            ranked = heapq.nsmallest(limit, map(rank_candidate, stats), key=ordering)
    results = [
        _passage(assets[row["asset_id"]], row, score, fields, chunk_id=row["id"])
        for score, row, fields in ranked[:limit]
    ]
    return results, total


def _labels(asset):
    asset = _owner_record(asset)
    return [_owner(asset), *(asset.get("aliases") or []), *_skus(asset)]


def _without_models(q, assets, *, replacement=" "):
    """Remove whole bound labels, preserving case in the unbound query."""
    text = " ".join(unicodedata.normalize("NFKC", q).replace("‐", "-").split())
    normalized = text.casefold()
    assets = list(assets)
    labels = {fold(label).replace("‐", "-") for asset in assets for label in _labels(asset) if label}
    if has_spoken_label(text):
        for name in {_owner(a) for a in assets if _owner(a)}:
            labels.update(map(fold, spoken_labels(name)))
    for label in sorted(labels, key=len, reverse=True):
        if label in normalized:
            text = re.sub(
                r"(?<![a-z0-9._+/-])" + re.escape(label) + r"(?![a-z0-9_+/-]|\.[a-z0-9])",
                replacement,
                text,
                flags=re.IGNORECASE | re.ASCII,
            )
    return text


def _terms(q):
    """After scoping, the product name must not make every paragraph match."""
    text = fold(q)
    text = re.sub(
        r"请问|帮我|告诉我|查询|如何|怎么|是否|为什么|什么|有没有|没有|有哪[些几]|的|(?a:\b(?:how|does|what|the|of|is|can|i)\b)",
        " ",
        text,
    )
    if "加速度" in q:
        text += " acceleration accelerometer getAccel"
    if "灵敏度" in q:
        text += " sensitivity"
    return technical.hints(text.strip())


def series_in_query(assets: list[dict], q: str) -> str | None:
    """Find explicit series before product matching can narrow a same-named series."""
    if "系列" not in q:
        return None
    before = " ".join(q.partition("系列")[0].split())
    if not before:
        return None
    # Keep the entire ASCII phrase. A hidden or unrecognized "Atomic Base"
    # must never silently fall back to the unrelated "Base" series.
    phrase = re.search(r"[a-z0-9_.+-]+(?: [a-z0-9_.+-]+)*$", before, re.IGNORECASE | re.ASCII)
    labels = {a["series"] for a in assets if a.get("series")}
    if phrase:
        return next((s for s in labels if fold(s) == fold(phrase[0])), phrase[0])
    match = max((s for s in labels if fold(before).endswith(fold(s))), key=len, default=None)
    if match:
        return match
    # Unknown named series are still constraints. Generic quantifiers are not.
    cjk = re.search(r"[\u3400-\u9fff]+$", before)
    if cjk and not cjk[0].endswith(("全", "各", "所有", "同一", "哪些", "哪个", "全部")):
        return cjk[0]
    return None


_BOUND_MODEL = "\ufffc"  # Object replacement character, never an identifier.
_SUBJECT_WORD = r"[a-z]+(?:[-_][a-z]+)*"
_SUBJECT = re.compile(rf"(?<![\w.+-])({_SUBJECT_WORD})(?![\w+-]|\.\w)(?:['’]s)?\s*(?:的\s*)?", re.ASCII)
_DEVICE_NOUN = r"(?:boards?|modules?|devices?|units?|products?|models?|kits?|controllers?)"
_SUBJECT_ADVERB = r"(?:actually|really|typically|normally|exactly|precisely|alone)"
_GRAMMAR = re.compile(
    r"a|an|the|what|how|which|show|list|all|total|is|are|do|does|has|have|much|many|long|"
    r"and|or|vs|versus|compare|between|of|for|in|on|into|by|from|with|without|to|please|tell|me|"
    r"its|it|itself|own|s|they|their|this|that|these|those|my|your|each|both|one|single|per|"
    r"can|could|able|according|specs?|specifications?|sheet|manual|datasheet|"
    rf"respectively|{_SUBJECT_ADVERB}|"
    rf"{_DEVICE_NOUN}|capacity|capacities|storage|memory|"
    rf"(?:kilo|milli)?grams?|(?:milli|centi)?met(?:er|re)s?|(?:kilo|mega|giga)?bytes?|{_UNIT}",
    re.ASCII,
)
# display 表头允许任意前缀，不能据此吞掉型号。按键数量也可问 how many keys。
_FIELD_PHRASES = (*(rx for key, rx in LABELS.items() if key != "display"), QUESTIONS["key_count"])
_WEIGHING_PHRASES = (
    *_FIELD_PHRASES,
    technical.TERMS["weighing_capacity"][0],
    packaging.WEIGHING_WORDS,
)
# 型号可能含空格。其末词仍可受前面的介词或助动词约束，如 on the Unit Pond。
_SUBJECT_CUE = re.compile(
    r"\b(?:of|for|on|in|into|with|to|by|from|does|do|can|powers?|is|are|and|or|vs|versus|compare|between)\s+"
    rf"(?:{_SUBJECT_WORD}\s+){{0,3}}$",
    re.ASCII,
)
_SUBJECT_VERB = re.compile(
    r"(?:have|has|weighs?|supports?|provides?|includes?|contains?|offers?|uses?|features?|"
    r"(?:comes?|ships?)\s+with|(?:is\s+)?(?:equipped|fitted|supplied|provided|built|installed|included|shipped)|"
    r"(?:(?:can|could|is\s+able\s+to)\s+(?:accurately\s+)?)?(?:measure|weigh|handle)|powers?)\b",
    re.ASCII,
)
# Parse the intervening noun phrase as a sequence of roles. Product words
# and pronouns may follow a name, and do not establish a second owner.
_FIELD_LEAD = re.compile(
    r"(?:的|本身|自身|自己|到底|究竟|一共|总共|是|(?:配备|搭载|采用|使用|用|装有|支持|带有|含有|有)了?|"
    r"[这那哪][款个台块只]|产品|设备|模块|模组|开发板|板子?|机身|整机|本体|上面?|里面?|多少|多大|几|"
    rf"(?:{_DEVICE_NOUN}|itself|{_SUBJECT_ADVERB})\b)\s*",
    re.ASCII,
)
_JOINED = re.compile(r"[和与及、，,&]|(?:and|or|vs|versus)\b", re.ASCII)


def _unbound_subjects(rest, attribute, phrases):
    # 只检查字段、并列目标或疑问句的主语位置。介词不能越过已绑定的型号。
    text = fold(rest)
    # 关联词两侧都是正向目标。保留并列位置，才能检查逗号后未绑定的第二个型号。
    text = re.sub(r"\bnot only\b", "both", text, flags=re.ASCII)
    text = re.sub(r"\b(?:but also|as well as)\b", "and", text, flags=re.ASCII)
    if packaging.assembly(text, mass_attribute=bool(attribute)):
        text = packaging.without_parts(text)
    # 复合字段整体占位，避免把 battery capacity 里的 capacity 当成并列的产品。
    field_end = 0
    for match in _SUBJECT.finditer(text):
        if match.start() < field_end:
            continue
        word = match[1]
        for rx in phrases:
            if (label := rx.match(text, match.start())) and label.end() >= match.end(1):
                field_end = max(field_end, label.end())
        if (
            match.start() < field_end
            or _GRAMMAR.fullmatch(word)
            or FIELD_MODIFIER.fullmatch(word)
            or _SUBJECT_VERB.match(text, match.start())
            or packaging.measure_qualifier(word)
            or any(rx.fullmatch(word) for rx in QUESTIONS.values())
        ):
            continue
        tail = text[match.end() :]
        # 不能跨过已识别的字段拼接型号，例如 on battery alone 中的供电条件。
        cue = _SUBJECT_CUE.search(text, field_end, match.start())
        field = tail
        # 主语和字段之间可以有多层修饰，如“实际可用闪存”或 usable internal flash。
        while modifier := FIELD_MODIFIER.match(field) or _FIELD_LEAD.match(field):
            field = field[modifier.end() :]
        if not (
            (
                (attribute or cue)
                and _BOUND_MODEL not in field
                and all(_GRAMMAR.fullmatch(w) for w in _WORD.findall(field))
            )
            or (_SUBJECT_VERB.match(field) and (field_end or cue or requested_keys(field, "")))
            or any(rx.match(field) or rx.match(tail) for rx in QUESTIONS.values())
            or any(rx.match(field) for rx in LABELS.values())
            or (_JOINED.match(field) and (cue or requested_keys(field, "")))
        ):
            continue
        # 并列字段可共用末尾的名词，如 operating and standby current。
        shared = re.match(r"and\s+[a-z]+\s+([a-z]+)", tail)
        if shared and any(rx.fullmatch(word + " " + shared[1]) for rx in LABELS.values()):
            continue
        yield word


def unbound_codes(rest, *, named):
    """Unresolved identifiers outside the recognized product labels."""
    return [
        w
        for w in _WORD.findall(fold(rest))
        if w.isascii()
        and re.search("[a-z]", w)
        and (re.search("[0-9]", w) or w in {"se", "lite", "mini", "pro", "ultra", "plus"})
        and not _QUANTITY.fullmatch(w)
        and not (named and re.fullmatch(r"wi-?fi\d+[a-z]?", w))
    ]


def _field_owner(db, assets, catalog, names, q):
    """A part number in a whole printed field need not be a second model."""
    if db is None or not 2 <= len(names) <= 6:
        return None
    from . import product_pages

    pages = defaultdict(list)
    for row in catalog:
        if row["collection"] == "products-docs" and row.get("product") in names:
            pages[row["product"]].append(row)
    ready = {a["asset_id"] for a in assets}
    matches = []
    for owner, group in pages.items():
        if len(group) != 1 or group[0]["asset_id"] not in ready:
            continue
        page = group[0]
        if page.get("lifecycle") == "superseded" or page.get("is_current") is False:
            continue
        rest = _without_models(q, group)
        # A part manual can register the chip as another searchable product.
        # Keep the chip in the remaining question so the host page still
        # has to establish the exact part, bus and address in one cell.
        part = product_pages.onboard_part(rest)
        if (
            len(names) == 2 and part and any(n != owner and fold(n) == part for n in names)
        ) or literal.names_printed_field(db, page, rest):
            matches.append(owner)
    return matches[0] if len(matches) == 1 else None


def _scope(assets, q, resolved, members, *, field_db=None, model_marker=" "):
    q = re.sub(
        r"^uiflow\s*2(?:\.0)?\s+(?=[a-z_]\w*\.[a-z_])",
        "UIFlow2 ",
        q,
        count=1,
        flags=re.IGNORECASE | re.ASCII,
    )
    # Only visible identifiers participate. A new lookup must never widen a
    # caller-supplied scope, even when that scope produced zero candidates.
    catalog = _visible(assets if members is None else members)
    visible = {a["asset_id"] for a in catalog}
    assets = [
        a
        for a in assets
        if a["asset_id"] in visible
        and a.get("availability", "available") == "available"
        and a.get("indexed_revision", a["revision"]) == a["revision"]
    ]
    series_name = series_in_query(catalog, q)
    names = []
    family = False
    count_rest = None
    partial = variants.partial_family(
        catalog, q, selected=bool(resolved.get("product") or resolved.get("sku")), series=series_name
    )
    if partial is not None:
        names, q = partial
        if not names:
            return {}, [], q, [], False, q, False
        series_name = None
        family = len(names) > 1
    elif series_name:
        # A series such as "摄像头" must not introduce an extra requested fact.
        pattern = r"\s+".join(re.escape(word) for word in series_name.split())
        q = re.sub(pattern + r"\s*系列", " ", q, count=1, flags=re.IGNORECASE).strip()
    else:
        records = text_records(catalog)
        names = names_in_query(records, q)
        # A catalog alias can occur inside the counted noun, even when
        # it is another name of this very product. Preserve that noun.
        if (
            field_db is not None
            and names
            and lexical.asks_count(q)
            and (head := leading_model(records, q))
        ):
            owner, tail = head
            if noun := lexical.count_noun(tail):
                if len(names) == 1:
                    count_rest = tail
                else:
                    ready = {a["asset_id"] for a in assets}
                    page = _single_product_page(ready, catalog, {"product": owner})
                    if page and lexical.names_count_field(field_db, page, tail, noun):
                        names, count_rest = [owner], tail
        if count_rest is None and (owner := _field_owner(field_db, assets, catalog, names, q)):
            names = [owner]
        # A component manual can name the chip used by several differently
        # rated boards. An explicit model stem must still ask which board.
        component = (
            len(names) == 1
            and not resolved
            and not media.document_request(q)
            and not any(a["collection"] != media.MANUALS and _owner(a) in names for a in catalog)
        )
        if (not names or component) and not resolved.get("series"):
            selected = bool(resolved.get("product") or resolved.get("sku"))
            products = [a for a in catalog if a["collection"] == "products-docs"]
            choices, remainder = variants.variant_candidates(products, q, selected=selected)
            if choices:
                names, q = choices, remainder
            if not names:
                other = [a for a in catalog if a["collection"] != "products-docs"]
                names, q = technical.rated_family(other, q, selected=selected)
            family = len(names) > 1
        if not names:
            series_name = resolved.get("series")
    if series_name:
        catalog = [a for a in catalog if fold(a.get("series")) == fold(series_name)]
        assets = [a for a in assets if fold(a.get("series")) == fold(series_name)]
        resolved["series"] = series_name
        names = sorted({a["product"] for a in catalog if a.get("product")}, key=fold)
    if names:
        assets = [a for a in assets if _owner(a) in names]
        if len(names) == 1:
            resolved["product"] = names[0]
        else:
            resolved["products"] = names
    api_named = bool(re.search(r"\buiflow2\b", q, re.IGNORECASE | re.ASCII))
    only_api_docs = bool(assets) and all(a["collection"] == "uiflow2-docs" for a in assets)
    methods = _API_IDENTIFIER.findall(fold(q)) if api_named or only_api_docs else []
    # Limiting the readable collections must not turn a hardware specification
    # into an API lookup. A GPIO example cannot establish a radio standard.
    api_scope = api_named or bool(methods)
    if api_named and (methods or re.search(r"读取|调用|API|方法|怎么|如何", q, re.IGNORECASE)):
        assets = [a for a in assets if a["collection"] == "uiflow2-docs"]
        q = re.sub(r"\buiflow2\b", "", q, flags=re.IGNORECASE | re.ASCII)
    # Remove resolved model names before detecting other, unknown model tokens.
    # A request about a near model must not become an all-product fact query.
    # Only an entire label can establish a product. A bare part number
    # occurring inside an unrelated board's name cannot erase the constraint.
    rest = q
    if count_rest is not None:
        rest = model_marker + count_rest
    elif names:
        common = catalog.common_label_row if isinstance(catalog, CatalogView) else None
        bound = (
            (common,)
            if common and common["product"] in names
            else (a for a in catalog if _owner(a) in names)
        )
        rest = _without_models(q, bound, replacement=model_marker)
        rest = _BRAND.sub(" ", rest)
    # A qualified method already requires an exact, whole-token match. Asking
    # for the CamelCase class separately would forbid its following dot and
    # reject the very declaration being sought. Keep independent constraints.
    independent = _API_IDENTIFIER.sub(" ", rest) if methods else rest
    unknown = unbound_codes(independent, named=names)
    # Do not drop an unknown product simply because its name has no digits.
    for name in re.findall(
        r"(?<![a-zA-Z0-9])([A-Z][a-z]+[A-Z][a-zA-Z-]*(?![a-zA-Z0-9])|"
        r"[A-Z]{2,}-[A-Z]+(?![a-zA-Z0-9])|[A-Z][a-zA-Z]+(?=\s*的))",
        independent,
    ):
        if not requested_keys(name, ""):
            unknown.append(name)
    unknown = list(dict.fromkeys([*unknown, *methods]))
    if len(unknown) > 32:
        raise ValueError("Too many identifiers")
    # UIFlow2 hardware pages document callable APIs. The word "display" in
    # "UIFlow2 display fillRect" is not a request for a board's LCD dimensions.
    return {a["asset_id"]: a for a in assets}, names, q, unknown, api_scope, rest, family


def _missing_attributes(items, names, keys, rest):
    """Measure coverage across all authorized evidence, before applying the result limit."""
    answered = {name: set() for name in names}
    accuracy = {name: set() for name in names}
    for item in items:
        if item["type"] == "fact" and item["product"] in answered:
            key = item.get("matched_key", item["key"])
            answered[item["product"]].add(key)
            if key == "accuracy":
                accuracy[item["product"]].update(re.findall("绝对|相对", item["attribute"]))
        if item["type"] == "passage" and item["product"] in answered:
            answered[item["product"]].update(item.get("matched_keys", ()))
    # "无线连接" asks for documented wireless options. It does not independently
    # demand a Bluetooth and a Wi-Fi specification.
    alternatives = {"wifi", "bluetooth"}
    one_radio = "无线连接" in rest and not alternatives.intersection(
        requested_keys(rest.replace("无线连接", ""), "")
    )
    absent = {}
    for name, present in answered.items():
        if "accuracy" in present and not set(re.findall("绝对|相对", rest)) <= accuracy[name]:
            present.discard("accuracy")
        missing = [k for k in keys if k not in present]
        if one_radio and present.intersection(alternatives):
            missing = [k for k in missing if k not in alternatives]
        if missing:
            absent[name] = missing
    return absent


def _partition_fields(items, keys):
    """Keep one source per field ahead of repeated evidence before truncation."""
    remaining = set(keys)
    first, duplicates = [], []
    for row in items:
        fields = (
            (row.get("matched_key", row["key"]),)
            if row["type"] == "fact"
            else row.get("matched_keys", ())
        )
        if remaining.intersection(fields):
            first.append(row)
            remaining.difference_update(fields)
        else:
            duplicates.append(row)
    return first, duplicates


_REVIEW_SKIP = re.compile(
    r"版本历史|历史版本|变更记录|修订记录|产品比较|对比|比较|比較|changelog|comparison|revision history",
    re.IGNORECASE,
)


def _single_product_page(scope, members, resolved):
    # Count pending, unavailable and failed siblings before choosing a page.
    # A ready page alone cannot establish that a product is unambiguous.
    pages = filter_assets([r for r in members if r["collection"] == "products-docs"], resolved)
    if len(pages) != 1:
        return None
    page = pages[0]
    if (
        page["asset_id"] not in scope
        or not page.get("product")
        or page.get("lifecycle") == "superseded"
        or page.get("is_current") is False
    ):
        return None
    return page


def _reading_scope(scope, members, resolved, request):
    """An attached PDF is not another edition of the product's instructions."""
    if (
        len(scope) < 2
        or not (resolved.get("product") or resolved.get("sku"))
        or resolved.keys() - {"product", "sku"}
        or request.get("include_history")
        or media.document_request(request.get("q") or "")
        or not all(
            a["collection"] == media.PRODUCTS
            or (
                a["collection"] in media.PDF_COLLECTIONS
                and a.get("media")
                and a.get("path", "").lower().endswith(".pdf")
            )
            for a in scope.values()
        )
        or not (page := _single_product_page(scope, members, resolved))
    ):
        return scope
    return {page["asset_id"]: page}


def _related(db, scope, members, resolved, rest, unknown, limit):
    """Return review leads only. No second scope resolution, inference or fact extraction."""
    response = {
        "related": True,
        "resolved_filters": resolved,
        "outcome": "not_found",
        "total": 0,
        "results": [],
    }
    if (
        not (resolved.get("product") or resolved.get("sku"))
        or resolved.get("products")
        or resolved.get("series")
        or has_spoken_label(rest)
        or technical.incomplete_name(rest)
        or not (page := _single_product_page(scope, members, resolved))
    ):
        return response
    sid = page["asset_id"]
    terms = _terms(rest)
    words = set(_tokens(re.sub("是多少|多少|支持|可以|哪些|多大", " ", terms)))
    if not words:
        return response
    comparison_lines = {
        n
        for pair in db.execute(
            "SELECT DISTINCT header_line,line FROM facts WHERE asset_id=? AND origin='comparison'",
            (sid,),
        )
        for n in pair
    }

    def relevant(row, owner):
        # The title and a shared heading can rank an excerpt but cannot be
        # its sole match. Keep the full snippet, including all conditions.
        if row["line_start"] in comparison_lines or _REVIEW_SKIP.search(row["heading"]):
            return False
        # A heading can also be the first line of a Markdown snippet.
        snippet = re.sub(r"^#{1,6}\s+[^\n]*(?:\n|$)", "", row["snippet"])
        return not words.isdisjoint(_tokens(snippet))

    items, total = _passages(db, {sid: page}, terms, limit, required=unknown, support=relevant)
    if items:
        response.update(
            outcome="found", results=[{**row, "review_required": True} for row in items], total=total
        )
    return response


PAGE_REQUEST = pdf_query.LOCATION
UNRESOLVED_TARGET = re.compile(
    r"(?:不存在|未知|另[一外]?|其他|其它|不同)(?:个|一[个款台块])?的?(?:新)?(?:型号|板子|开发板|产品|设备|模块)"
)


def _page_evidence(db, scope, rest, limit, *, bound=False, phrases=(), page=None):
    """Return only passages with a physical PDF page and the actual search terms."""
    # A component owns the manual. The product and SKU constrain which
    # manuals apply, but need not appear as text inside the manufacturer's PDF.
    linked = [a for a in scope.values() if a.get("media")]
    if linked and not bound:
        products, _, unbound = shared_target(linked, rest)
        if products:
            if len(products) != 1:
                return [], 0
            request = resolve_query(linked, rest)
            criteria = {"product": products[0]}
            if "sku" in request:
                criteria["sku"] = request["sku"]
            scope = {a["asset_id"]: a for a in filter_assets(linked, criteria, True)}
            rest = unbound
    request = {} if bound else resolve_query([], rest)
    selected = {
        k: v
        for k, v in request.items()
        if k in {"kind", "path", "filename", "version", "hardware_version"}
    }
    documents = filter_assets(list(scope.values()), selected, True)
    pdfs = {a["asset_id"]: a for a in documents if a.get("path", "").lower().endswith(".pdf")}
    if not pdfs:
        return [], 0
    text = fold(PAGE_REQUEST.sub(" ", rest))
    for key in ("path", "filename"):
        if key in selected:
            text = text.replace(fold(selected[key]), " ")
    text, figures, labels = pdf_topics.figure_labels(text)
    focus = pdf_query.focus(text)
    terms = list(dict.fromkeys(pdf_query.words(focus, _WORD)))
    if len(terms) + len(phrases) + len(figures) > 16:
        return [], 0
    probes = [
        *(pdf_query.literal(t) for t in phrases),
        *figures,
        *pdf_topics.parameter_commands(terms),
        *(pdf_query.word(t) for t in terms),
    ]
    if not probes:
        return [], 0

    if bound and page is None and not phrases and len(pdfs) > 16:
        # A datasheet may carry an ordering suffix in its title. Narrow by
        # the *printed* identifier, never by a guessed part-number prefix.
        codes = [t for t in terms if len(t) >= 4 and re.search("[a-z]", t) and re.search("[0-9]", t)]
        if codes:
            marker = pdf_query.literal(codes[0])
            identified = set()

            def printed(row, _):
                if row["page"] and marker.search(pdf_query.normalized(row["snippet"])):
                    identified.add(row["asset_id"])
                return False

            _passages(db, pdfs, codes[0], 1, support=printed, pages=True)
            pdfs = {k: v for k, v in pdfs.items() if k in identified}
            if not pdfs:
                return [], 0

    query = " ".join([*phrases, labels, *(v for t in terms for v in pdf_query.variants(t))])
    if len(pdfs) <= 16:
        # OCR or typeset labels can be indexed as separate Han characters.
        # Include those postings for recall, but require the entire phrase.
        query += " " + " ".join(re.findall(r"[\u3400-\u9fff]", query))
    found = _printed_pages(
        db,
        pdfs,
        query,
        probes,
        limit,
        page=page,
        packets=pdf_query.exact_packets(phrases),
        prefer_row=pdf_topics.priority(
            terms, figures, explain=bool(re.search(r"\b(?:describe|explain)s?\b|解释|说明", text))
        ),
    )
    if not bound or phrases or page is not None or len(pdfs) > 16:
        return found
    direct = any(not pdf_topics.CONTENTS.search(item["snippet"]) for item in found[0])
    if direct and (
        not pdf_topics.outline_request(terms)
        or any(pdf_topics.standalone(item["snippet"]) for item in found[0])
    ):
        return found
    related = _topic_pages(db, pdfs, text, terms, limit, figures, labels)
    if direct and not any(pdf_topics.standalone(item["snippet"]) for item in related[0]):
        return found
    return related if related[1] else found


def _printed_pages(db, pdfs, query, probes, limit, *, page=None, packets=None, prefer_row=None):
    # A schematic or a wide table can put the requested labels in different
    # chunks. Combine only hits in the same authorized original and physical
    # page. Keep one real excerpt and its own line range, never a joined quote.
    grouped = len(probes) > 1 and len(pdfs) <= 16
    coverage = {}
    direct = set()
    complete = (1 << len(probes)) - 1

    def witnesses(row):
        raw = row["snippet"]
        snippet = pdf_query.normalized(raw)
        for i, probe in enumerate(probes):
            if packets and i in packets:
                yield packets[i].search(raw)
            else:
                yield probe.search(snippet)

    def supports(row, _):
        if not row["page"] or (page is not None and row["page"] != page):
            return False
        if not grouped:
            return all(witnesses(row))
        key = (row["asset_id"], row["page"])
        seen = sum(1 << i for i, present in enumerate(witnesses(row)) if present)
        if seen:
            coverage[key] = coverage.get(key, 0) | seen
        if seen == complete:
            direct.add(key)
            return True
        return False

    found = _passages(db, pdfs, query, limit, support=supports, pages=True, prefer_row=prefer_row)
    split = {key for key, seen in coverage.items() if seen == complete} - direct
    if split:

        def cooccurs(row, _):
            key = (row["asset_id"], row["page"])
            if key not in split and key not in direct:
                return False
            if key in split:
                return bool(next(witnesses(row)))
            return all(witnesses(row))

        found = _passages(db, pdfs, query, limit, support=cooccurs, pages=True, prefer_row=prefer_row)
    return found


def _topic_pages(db, pdfs, text, terms, limit, figures, labels):
    """Return only printed excerpts for a paraphrased subject on a narrow scope."""
    if sum(map(len, terms)) > 128:
        return [], 0
    clauses = [pdf_query.words(pdf_query.focus(part), _WORD) for part in pdf_query.clauses(text)]
    topic = pdf_topics.Topics(terms, clauses, figures)
    if not topic.hints and not topic.required:
        return [], 0
    query = " ".join([labels, *terms, topic.postings])

    def observe(row, _):
        if row["page"]:
            topic.observe(row, pdf_query.normalized(row["snippet"]))
        return False

    _passages(db, pdfs, query, 1, support=observe, pages=True)
    accepted = topic.candidates()
    if not accepted:
        return [], 0

    def supported(row, _):
        return row["id"] in accepted

    hits, count = _passages(
        db, pdfs, query, limit, support=supported, pages=True, prefer_row=topic.priority
    )
    for hit in hits:
        hit["review_required"] = True
    return hits, count


def clarify_target(filters):
    return {
        "results": [],
        "total": 0,
        "outcome": "ambiguous",
        "resolved_filters": filters,
        "clarification": "请明确要查询的产品型号，并将排除的型号单独列出。",
    }


def query(
    db: sqlite3.Connection,
    assets: list[dict],
    request: dict,
    mode: str,
    *,
    members: list[dict] | None = None,
    context: dict | None = None,
) -> dict:
    """Use ready assets for evidence and all visible members for coverage.

    Both lists must have passed the same permission and hard filters. A pending
    or failed member remains visible in a comparison or enumeration but can
    never be used to score a passage or supply a fact.
    """
    if mode not in {"facts", "search"}:
        raise ValueError("Invalid retrieval mode")
    q = request.get("q") or ""
    attribute = request.get("attribute") or ""
    limit = request.get("limit", 20)
    if (
        not isinstance(q, str)
        or len(q) > 2048
        or not isinstance(attribute, str)
        or len(attribute) > 128
    ):
        raise ValueError("Invalid question or attribute")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    attribute = attribute.strip()
    resolved = dict(request.get("filters") or {})
    if mode == "search" and uiflow.unsupported_release(q):
        if not attribute and not request.get("related") and uiflow.unsupported_api(q):
            return {
                "outcome": "insufficient_evidence",
                "total": 0,
                "results": [],
                "resolved_filters": resolved,
            }
        assets = [a for a in assets if a["collection"] != "uiflow2-docs"]
        if members is not None:
            members = [a for a in members if a["collection"] != "uiflow2-docs"]
    members, q = bind_text_scope(assets if members is None else members, q, resolved)
    if q is None:
        return clarify_target(resolved)
    # Preserve bound noun positions until subject checking. Removing them
    # early makes “does <model> offer” look like a question about “offer”.
    scope, names, q, unknown, api_scope, subject_text, family = _scope(
        assets,
        q.strip(),
        resolved,
        members,
        field_db=None if attribute or request.get("related") or request.get("include_history") else db,
        model_marker=_BOUND_MODEL,
    )
    rest = subject_text.replace(_BOUND_MODEL, " ")
    if (
        not attribute
        and not request.get("related")
        and (PAGE_REQUEST.search(rest) or UNRESOLVED_TARGET.search(rest))
    ):
        items, total = [], 0
        if mode == "search" and scope and not UNRESOLVED_TARGET.search(rest):
            items, total = _page_evidence(db, scope, rest, limit)
        return {
            "outcome": "found" if items else "insufficient_evidence",
            "results": items,
            "total": total,
            "resolved_filters": resolved,
        }
    if request.get("related"):
        if (
            mode != "search"
            or not request.get("q", "").strip()
            or attribute
            or request.get("include_history")
        ):
            raise ValueError("Expected a current search question without an attribute")
        if context is not None:
            # The product is fixed for related-page lookups. Use just the
            # remaining terms whether the caller named a product or filtered by SKU.
            context["related_terms"] = rest
        return _related(
            db, scope, assets if members is None else members, resolved, rest, unknown, limit
        )
    if (
        mode == "search"
        and scope
        and not (attribute or request.get("include_history"))
        and request.get("q")
        and (guide := uiflow.operation_focus(db, scope, request["q"]))
    ):
        if isinstance(guide, uiflow_lookup.ParameterFocus) and guide.clarification:
            return {
                "resolved_filters": resolved,
                "outcome": "ambiguous",
                "clarification": guide.clarification,
                "total": 0,
                "results": [],
            }
        # Bind the unmodified action and controller before general prose
        # tokenization drops words like "is" (current state) and "was" (event).
        matches, total = (
            _passages(db, scope, rest, limit, guide=guide, support=guide.matches)
            if guide.pages
            else ([], 0)
        )
        if (
            context is not None
            and request.get("retrieval") in ("auto", "semantic")
            and not matches
            and not guide.pages
            and not isinstance(guide, uiflow_lookup.ParameterFocus)
            and not (
                isinstance(guide, uiflow.OperationFocus)
                and (guide.op.board or guide.op.key or guide.op.literal or len(guide.op.actions) > 1)
            )
        ):
            # A separate, policy-gated declaration lookup only. Do not let an empty
            # method match fall through to general prose or title discovery.
            context.update(method_gap=True, scope=scope, family=family, scoped=False, rest=request["q"])
        return {
            "resolved_filters": resolved,
            "outcome": "found" if matches else "insufficient_evidence",
            "total": total,
            "results": matches,
        }
    # Register definitions are citation-only. The component or protocol route
    # must handle them before product lookup. A symbol such as FLASH_SIZE
    # cannot select a board's Flash cell, including in facts-only mode.
    from . import component_notes

    if not (attribute or api_scope) and component_notes.register_definition(rest):
        return {"outcome": "not_found", "results": [], "total": 0, "resolved_filters": resolved}
    # A product called "Battery Base" can have dimensions, weight and
    # current. Its name does not request an extra battery fact.
    keys = requested_keys(rest, attribute)
    # 称量量程在绑定具体产品后才解析为技术字段，仍要检查并列型号和 with 后的主体。
    if not api_scope:
        if packaging.weighing(rest):
            unknown.extend(_unbound_subjects(subject_text, attribute, _WEIGHING_PHRASES))
        elif keys:
            unknown.extend(_unbound_subjects(subject_text, attribute, _FIELD_PHRASES))
    if attribute:
        resolved["attribute"] = keys[0]
    # An interrogative ending ("精度如何？") still asks for a value.
    # Instructional questions ("如何读取…") need procedure or API evidence.
    intent = re.sub(r"如何(?:呢|啊|呀)?\s*[?？。!！]*$", "", rest.strip())
    procedure = api_scope or re.search(r"如何|怎么|用法|步骤|教程|API|驱动程序", intent, re.IGNORECASE)
    # Pin and accelerometer names also occur as verbatim specification
    # labels. Retain the procedural path unless the question is a count
    # or a complete, unambiguous label on this product page.
    api_question = procedure or (re.search("引脚|加速度", intent) and not lexical.asks_count(intent))
    if not api_scope and (
        has_spoken_label(rest)
        or technical.incomplete_name(rest)
        or (not attribute and literal.incompatible_current(rest))
    ):
        return {
            "resolved_filters": resolved,
            "outcome": "insufficient_evidence",
            "total": 0,
            "results": [],
        }
    scoped = bool(names or resolved.get("product") or resolved.get("sku"))
    from . import operating, product_pages

    def current_product():
        if family or request.get("include_history") or resolved.keys() & {"products", "series"}:
            return
        page = _single_product_page(scope, assets if members is None else members, resolved)
        if page and not product_pages._shared_page(db, page):
            return page

    if (
        not (attribute or api_scope or request.get("include_history"))
        and (actions := operating.for_device(rest, unknown, unbound=None if scoped else scope.values()))
        is not None
        and any(
            a["collection"] == media.PRODUCTS or a["collection"] in media.PDF_COLLECTIONS
            for a in scope.values()
        )
    ):
        page = None
        # A supply or key is a condition on an operation, never a request for
        # battery capacity or other facts. Only search can quote instructions.
        # In "USB, no battery", the field parser may flag USB as the first
        # of two model names. Only relax a source bound by the action parser.
        other_names = set(unknown) - actions.supply.required - actions.supply.forbidden
        if (
            mode == "search"
            and actions
            and not (family or other_names or resolved.keys() & {"series", "products"})
        ):
            page = _single_product_page(scope, assets if members is None else members, resolved)
            if (
                page
                and operating.for_device(_BRAND.sub(" ", _without_models(request["q"], [page])))
                != actions
            ):
                # A partial family or another file's alias cannot bind the device.
                page = None
        items = operating.evidence(db, page, actions)
        return {
            "results": items,
            "total": len(items),
            "outcome": "found" if items else "insufficient_evidence",
            "resolved_filters": resolved,
        }
    if scoped and not (attribute or api_scope or family) and (packed := packaging.item_request(rest)):
        items = []
        if (
            mode == "search"
            and not unknown
            and (page := current_product())
            and (row := product_pages.packed_item(db, page, packed))
        ):
            items.append(row)
        return {
            "results": items,
            "total": len(items),
            "outcome": "found" if items else "insufficient_evidence",
            "resolved_filters": resolved,
        }
    if scoped and not (attribute or api_scope or family) and packaging.asks_contents(rest):
        # A battery specification describes capacity. It cannot establish
        # whether every edition actually ships with that battery.
        packages = {k: v for k, v in scope.items() if v.get("collection") == "products-docs"}
        items, total = [], 0
        if mode == "search" and packages:
            items, total = _passages(
                db,
                packages,
                "包装内容 " + rest,
                limit,
                support=packaging.contents_support(rest),
                required=unknown,
            )
        return {
            "results": items,
            "total": total,
            "outcome": "found" if items else "insufficient_evidence",
            "resolved_filters": resolved,
        }
    assembly = (
        packaging.assembly(rest, mass_attribute=bool(attribute))
        if not attribute or "product_weight" in keys
        else set()
    )
    # If a catalog name also spells the requested measurement, removing
    # multiple names may have consumed the entire quantity phrase.
    if not keys and (
        (assembly and packaging.paired_parts(rest)) or (len(names) > 1 and packaging.assembly(q))
    ):
        return {
            "resolved_filters": resolved,
            "outcome": "insufficient_evidence",
            "total": 0,
            "results": [],
        }
    exact = False
    fields = None
    if scoped and not attribute and not procedure and not resolved.get("series"):
        if not api_question:
            keys = technical.properties(rest, keys)
            unknown = technical.scoped_identifiers(unknown, keys)
        if not assembly and not family and not resolved.get("products"):
            # A schematic or API guide with the same owner is not a second
            # specification page. Use the single visible product page for
            # interpreting labels only. Resolve evidence and conflicts across
            # the full authorized scope below.
            labels = scope
            if len(scope) > 1 and not request.get("include_history"):
                page = _single_product_page(scope, assets if members is None else members, resolved)
                if page:
                    labels = {page["asset_id"]: page}
            if literal_key := literal.key(db, labels, rest, keys, question=q):
                # The entire request, including any acronyms, was a single
                # printed label on this exact product. Keep the normal checks
                # for alternative observations of the same attribute.
                keys = [literal_key]
                exact = True
            elif not request.get("include_history") and (
                printed := literal.coordinated(db, labels, rest, keys, unknown)
            ):
                fields, unavailable = printed
                keys = [*fields, *unavailable]
                exact = True
            if exact:
                unknown = []
                api_question = False
    items = []
    passage_count = None
    conflict = False
    if (
        scope
        and not unknown
        and (keys or not technical.tare(rest))
        and (mode == "facts" or attribute or (q and (keys or names) and not api_question))
    ):
        if fields is not None:
            # Apply unit, component and condition checks independently. A
            # quantity in one field must not qualify a neighboring column.
            for name, part in fields.items():
                observations, competing = _fact_results(db, scope, [name], part)
                items.extend(observations)
                conflict |= competing
        else:
            items, conflict = _fact_results(db, scope, keys, rest.strip() or q, assembly=assembly)
    # Detect facts and conflicts across *all* sources first. Only single-page
    # interpretation may ignore ambient PDFs. Preserve ordinary file search,
    # mixed-source answers, and model eligibility checks on the original scope.
    reading = scope
    if mode == "search" and scoped and not (api_scope or family or attribute or conflict):
        reading = _reading_scope(scope, assets if members is None else members, resolved, request)
        if any(item["citation"]["asset_id"] not in reading for item in items):
            reading = scope
    if items and len(keys) == 1 and keys[0] in technical.SPEC_OPTIONS:
        # These labels do not identify an edition. Resolve the sole current
        # owner and compare every observation before applying the result limit.
        page = current_product()
        if not page or any(
            item["citation"]["asset_id"] != page["asset_id"] or item.get("matched_key") != keys[0]
            for item in items
        ):
            items = []
        elif len({technical.option_value(keys[0], item) for item in items}) > 1:
            conflict = True
    if (
        mode == "search"
        and scoped
        and len(reading) == 1
        and keys == ["bus_address"]
        and not (items or conflict or exact or attribute or api_question)
        and (part := product_pages.requested_address_chip(rest, unknown))
        and (page := current_product())
        and not db.execute(
            "SELECT 1 FROM facts WHERE asset_id=? LIMIT 1 OFFSET ?",
            (page["asset_id"], lexical._MAX_FACTS),
        ).fetchone()
    ):
        rows, competing = _fact_results(db, reading, [], "")
        if not competing and (address := product_pages.chip_address_fact(rows, part)):
            items = [address]
    if (
        mode == "search"
        and scoped
        and len(reading) == 1
        and not (items or conflict or exact or unknown or attribute or family or api_question)
        and not request.get("include_history")
        and not {"series", "products", "attribute"}.intersection(resolved)
        and (current := literal.current_request(rest, keys))
        and (page := _single_product_page(scope, assets if members is None else members, resolved))
        and len(_skus(page)) <= 1
        and not db.execute(
            "SELECT 1 FROM facts WHERE asset_id=? LIMIT 1 OFFSET ?",
            (page["asset_id"], lexical._MAX_FACTS),
        ).fetchone()
    ):
        # Look for explicitly labelled amperes only after the direct field fails.
        rows, competing = _fact_results(db, reading, [], "")
        if not competing and (measurement := literal.power_reading(db, rows, *current)):
            items, keys = [measurement], [measurement["matched_key"]]
    response = {"resolved_filters": resolved}
    wants_fact = bool(mode == "facts" or attribute or (keys and not api_question))
    # For an untyped count the lexical resolver must confirm a quantity.
    # Keep keyword-only passages out even when a model number, unknown
    # qualifier or large page makes refinement ineligible.
    raw_count = scoped and not (keys or api_question or attribute) and lexical.asks_count(rest)
    ask_condition = False
    count_condition = False
    if items:
        for item in items:
            if reason := item.pop("_ask_condition", False):
                ask_condition = True
                count_condition |= reason == "count"
        order = {name: i for i, name in enumerate(names)}
        items.sort(
            key=lambda x: (
                order.get(x["product"], len(names)),
                {"spec": 0, "component": 1, "comparison": 2}[x["origin"]],
                x["citation"]["line_start"],
                x["citation"]["asset_id"],
            )
        )
        response["outcome"] = "conflict" if conflict else "found"
        if "series" in resolved and len(keys) == 1 and not conflict:
            # For enumeration, count members once, not every copy in comparison tables.
            items = list({item["product"]: item for item in reversed(items)}.values())[::-1]
    elif wants_fact and (
        mode == "facts"
        or exact
        or unknown
        or attribute
        or literal.component_measures(rest, keys)
        or set(keys).intersection(technical.TERMS)
        or set(keys)
        & {
            "product_weight",
            "gross_weight",
            "runtime",
            "battery_capacity",
            "microphone_count",
            "flash",
            "ram",
            "sram",
            "psram",
            "current",
            "standby_current",
            "key_count",
        }
    ):
        response["outcome"] = "insufficient_evidence"
    else:
        if scope and not raw_count:
            # Keep the user's capitalization and abbreviations such as CAN.
            # Stop-word stripping applies to prose, never a complete method.
            spelling = unicodedata.normalize("NFKC", rest).strip().rstrip("?。").strip()
            method = uiflow.declaration(spelling, unknown) if api_scope else None
            terms = method or _terms(rest)
            # A product-free Chinese question often names an application or
            # service in Latin letters. An incidental match on "配置" alone
            # is not evidence about a tool absent from the visible sources.
            required = [fold(method)] if method else unknown
            if scoped and unknown and not (keys or api_scope):
                required = list(dict.fromkeys([*unknown, *product_pages.part_bus_terms(rest)]))
            if not scoped and not resolved and not api_scope and re.search(r"[\u3400-\u9fff]", rest):
                names_in_text = re.findall(r"\b[a-z][a-z0-9]{3,}\b", fold(rest), re.ASCII)
                required = list(dict.fromkeys([*unknown, *names_in_text]))[:32]
            items, passage_count = _passages(
                db,
                scope,
                terms,
                limit,
                only_first=not q.strip() or (not terms and names),
                required=required,
                method=method,
                preferred_literal=uiflow.numeric_example(spelling)
                if api_scope and not method
                else None,
            )
        if wants_fact or raw_count:
            # Lexical mentions are useful leads but not proof of a specification.
            response["outcome"] = "insufficient_evidence"
        else:
            response["outcome"] = "found" if items else "not_found"
    targets = names
    if not names and wants_fact and (resolved.get("product") or resolved.get("sku")):
        targets = sorted({a["product"] for a in scope.values() if a.get("product")}, key=fold)
    # A paragraph can answer a multi-property request only with affirmative
    # support for the entire combination. Mere lexical hits do not count.
    if (
        scope
        and targets
        and mode == "search"
        and not unknown
        and not conflict
        and not attribute
        and not api_question
        and not resolved.get("series")
        and (terms := technical.prose_query(rest, keys))
        and (gaps := _missing_attributes(items, targets, keys, rest))
    ):
        eligible = {sid: a for sid, a in scope.items() if _owner(a) in gaps}
        if eligible:
            passages, _ = _passages(
                db,
                eligible,
                terms,
                100,
                support=lambda row, owner: technical.supports_prose(row, keys, rest, owner),
            )
            proofs = {}
            for row in passages:
                row["matched_keys"] = keys
                proofs.setdefault(row["product"], row)
            if proofs:
                items = [proofs[name] for name in targets if name in proofs] + [
                    item for item in items if item["product"] not in proofs
                ]
                response["outcome"] = "found"
                passage_count = None
    # A single explicit sentence is a reviewable excerpt, never a new
    # fact. Keep independent fields (in particular gross weight) alongside it.
    if (
        assembly
        and mode == "search"
        and scoped
        and len(reading) == 1
        and not (unknown or family or conflict or api_question or ask_condition or attribute)
        and not any(r.get("matched_key", r.get("key")) == "product_weight" for r in items)
    ):
        passages, count = _passages(
            db,
            reading,
            _terms(rest + " 重量 净重 裸机 主机 weight weighs"),
            2,
            support=lambda row, owner: (
                not _REVIEW_SKIP.search(row["heading"])
                and packaging.mass_prose(row["snippet"], assembly)
            ),
        )
        if count == 1:
            passages[0].update(matched_keys=["product_weight"], review_required=True)
            items.extend(passages)
            response["outcome"] = "found"
    # A bus immediately followed by 的 can resemble a second model name.
    # Keep it mandatory in FTS and require it in the supporting cell or sentence.
    required = unknown
    # On a single page lexical refinement enforces both dimensions on
    # the same operating point, regardless of the multiplication sign.
    if len(reading) == 1 and re.search(
        r"帧率|每秒.{0,6}帧|帧每秒|\bfps\b", rest, re.IGNORECASE | re.ASCII
    ):
        required = [w for w in unknown if not re.fullmatch(r"\d{2,5}x\d{2,5}", w)]
    unresolved = any(not technical.interface_word(word) for word in required)
    if (
        mode == "search"
        and scoped
        and not (
            attribute
            or api_question
            or exact
            or ask_condition
            or conflict
            or (required and required != ["used"])
            or request.get("filters")
            or request.get("include_history")
        )
        and (prompt := lexical.table_prompt(rest))
        and (page := current_product())
        and (hit := lexical.table_answer(db, page, prompt))
        and all(
            r["citation"]["asset_id"] == page["asset_id"]
            and r["citation"]["line_start"] == hit["citation"]["line_start"]
            for r in items
            if r["type"] == "fact"
        )
    ):
        return {**response, "outcome": "found", "total": 1, "results": [hit]}
    if context is not None:
        context.update(
            scope=scope,
            rest=rest,
            keys=keys,
            unknown=required,
            family=family,
            api_scope=api_scope,
            scoped=scoped,
            unresolved=unresolved,
            literal=exact,
            assembly=bool(assembly),
            raw_count=raw_count,
            procedure=bool(procedure),
        )
    if scoped and not (
        unresolved or api_question or attribute or family or ask_condition or conflict or exact
    ):
        # Evaluate a complete product-local pool before limiting the displayed rows.
        # The coverage calculation below must see the evidence that actually won.
        initial = dict(
            response, total=len(items) if passage_count is None else passage_count, results=items
        )
        refined = lexical.refine(
            db,
            reading,
            rest,
            keys,
            mode,
            initial,
            limit=limit,
            required=required,
            count_page=bool(mode == "search" and raw_count and len(reading) == 1 and current_product()),
        )
        if refined is not initial:
            items = refined["results"]
            passage_count = refined["total"]
            response["outcome"] = refined["outcome"]
            if refined.get("clarification"):
                response["clarification"] = refined["clarification"]
            conflict = response["outcome"] == "conflict"
    if scoped and not (
        unresolved
        or api_scope
        or attribute
        or family
        or ask_condition
        or conflict
        or exact
        or raw_count
    ):
        initial = dict(
            response, total=len(items) if passage_count is None else passage_count, results=items
        )
        explanation = prose.refine(
            db, reading, rest, keys, mode, initial, limit=limit, required=unknown
        )
        if explanation is not initial:
            if context is not None:
                context["prose"] = True
            items = explanation["results"]
            passage_count = explanation["total"]
            response["outcome"] = explanation["outcome"]
            # A component name may be incidental to a request for instructions.
            # Never treat a matching paragraph as proof of that component's specs.
            wants_fact = False
    if targets and wants_fact:
        answered = {x["product"] for x in items if x["type"] == "fact" or x.get("matched_keys")}
        indexed = {_owner(a) for a in scope.values()}
        missing = [name for name in targets if name not in answered]
        missing_attributes = _missing_attributes(items, targets, keys, rest)
        response["coverage"] = {
            "members": targets,
            "missing_products": missing,
            "unindexed_products": [name for name in targets if name not in indexed],
        }
        if missing_attributes:
            response["coverage"]["missing_attributes"] = missing_attributes
        if (missing or missing_attributes) and not conflict:
            response["outcome"] = "insufficient_evidence"
    if family and not conflict and (not unresolved or response["outcome"] == "found"):
        # Even a model with no answer is an option. The first page may contain
        # evidence for one model only; never infer a selection from that page.
        # Show only substantiated observations until the user selects a model.
        # An unscoped keyword match in e.g. a comparison table is not one.
        items = (
            []
            if unresolved
            else [item for item in items if item["type"] == "fact" or item.get("matched_keys")]
        )
        passage_count = None
        response["outcome"] = "ambiguous"
        response["candidate_products"] = names
        response["clarification"] = "有多款型号符合描述，请确认完整型号或 SKU。"
    elif response["outcome"] == "found" and ask_condition:
        response["outcome"] = "ambiguous"
        if count_condition:
            response["clarification"] = "资料列出多组数量，请指定分组或工作条件。"
        elif "load_point" in keys:
            response["clarification"] = "不同负载下的参数不同，请补充负载和供电电压。"
        elif "peak_duration" in keys:
            response["clarification"] = "资料列有多个峰值和持续时间，请确认所需的测试条件。"
        elif "sensitivity" in keys:
            response["clarification"] = "不同模式下的灵敏度不同，请补充接收模式或测试条件。"
        elif "startup_time" in keys:
            response["clarification"] = "启动时间随初始状态变化，请指定启动方式或测试条件。"
        else:
            response["clarification"] = "资料列出多组电流，请补充供电接口、电压或工作模式。"
    if (
        len(targets) == 1
        and len(keys) > 1
        and response["outcome"] in {"found", "insufficient_evidence"}
    ):
        # A gap takes precedence over clarification in the local outcome.
        # Filling another field must not silently resolve this ambiguity.
        if context is not None and ask_condition:
            context["ask_condition"] = True
        first, duplicates = _partition_fields(items, keys)
        items = first + duplicates
    response.update(total=len(items) if passage_count is None else passage_count, results=items[:limit])
    return response
