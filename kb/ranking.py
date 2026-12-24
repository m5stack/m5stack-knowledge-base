"""Fuse revision-scoped title matches and FTS. A candidate always points to existing text."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from dataclasses import field as member

from . import knowledge, titles
from .models import MAX_CANDIDATES
from .parsers_facts import fold

# A page scan is for small, already-bound product scopes. A large corpus can
# nominate only high FTS matches and the strongest distinct title locations.
MAX_CHUNKS = 480
MAX_HITS = 96
MAX_EVIDENCE = 420
RRF_K = 20
_BODY = re.compile(r"[\w\u3400-\u9fff]")
_HEADER = re.compile(r"^\s*(?:#{1,6}\s+[^\n]+|SKU\s*[:：].*)$", re.IGNORECASE)
_SKIP = re.compile(
    r"(?:更新日志|历史记录|修订历史|相关产品|产品对照|对照表|选型对比|更新履歴|version history)",
    re.IGNORECASE,
)


def location(row):
    cite = row["citation"]
    return (cite["asset_id"], cite["line_start"], cite["line_end"])


def point(row):
    return (*location(row), getattr(row, "chunk_id", None) or 0)


@dataclass
class Candidate:
    row: dict
    field: str = ""
    label: str = ""
    cosine: float | None = None
    ranks: dict = member(default_factory=dict)

    @property
    def rrf(self):
        return sum(1 / (RRF_K + rank) for rank in self.ranks.values())

    @property
    def text(self):
        row = self.row
        parts = [
            row.get("product"),
            row.get("sku"),
            row.get("heading"),
            row.get("table_header"),
            row["snippet"],
        ]
        return " | ".join(dict.fromkeys(str(v) for v in parts if v))

    def annotate(self, row, confidence=None):
        scores = row.setdefault("scores", {})
        scores["rrf"] = round(self.rrf, 6)
        if self.cosine is not None:
            scores["title_cosine"] = round(self.cosine, 6)
            row["matched_title"] = self.label
        if confidence is not None:
            scores["jev"] = confidence
        if self.field and row["type"] == "passage":
            row["field_title"] = self.field


def _passage(a, hit):
    return knowledge.Passage(
        hit["id"],
        {
            "type": "passage",
            "product": knowledge._owner(a),
            "sku": a.get("sku"),
            "version": a.get("version"),
            "heading": hit["heading"],
            "snippet": hit["snippet"],
            "citation": knowledge._citation(a, hit["line_start"], hit["line_end"], hit["page"]),
        },
    )


def _selected_pages(scope, nodes, similarities, hits):
    """A bounded union, never a second lookup outside scope."""
    if len(scope) <= 4:
        return set(scope)
    seen = {key[0] for key in list(hits)[:20]}
    counts = Counter(n.key for n in nodes)
    distinctive = [
        n
        for n in nodes
        if n.kind in ("document", "section") and counts[n.key] <= 4 and n.key in similarities
    ]
    distinctive.sort(key=lambda n: (-similarities[n.key], n.label, n.sid, n.line))
    for node in distinctive[:8]:
        seen.add(node.sid)
    return seen


def _raw_candidates(idx, scope, chosen, hits):
    # Each chunk stays complete. Two chunks with the same line range are
    # different pieces of a long source line, and must not be spliced together.
    pool = dict(hits)
    if chosen:
        chunks = idx.execute(
            """
            SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
            WHERE c.asset_id IN (SELECT value FROM json_each(?)) AND e.parser=?
            ORDER BY c.asset_id,c.line_start,c.id LIMIT ?
        """,
            (json.dumps(sorted(chosen)), knowledge.PARSER_VERSION, MAX_CHUNKS),
        )
        for hit in chunks:
            row = _passage(scope[hit["asset_id"]], hit)
            pool.setdefault(point(row), row)
    return pool


def _allowed(row, denied, required):
    sid, first, _ = location(row)
    heading = row.get("heading", "")
    snippet = row["snippet"]
    if (
        (sid, first) in denied
        or knowledge._REVIEW_SKIP.search(heading)
        or _SKIP.search(heading)
        or not snippet
        or len(snippet) > MAX_EVIDENCE
        or _HEADER.fullmatch(snippet)
        or not _BODY.search(snippet)
    ):
        return False
    if required:
        text = fold(heading + " " + snippet)
        if any(not pattern.search(text) for pattern in required):
            return False
    return True


def _anchors(nodes, similarities):
    fields = {}
    documents = {}
    headings = defaultdict(list)
    for node in nodes:
        if node.kind == "field":
            fields[node.sid, node.line] = node
        elif node.kind == "section":
            headings[node.sid].append(node)
        elif node.kind == "document":
            documents[node.sid] = node

    def bind(candidate):
        sid, line, _ = location(candidate.row)
        field = fields.get((sid, line))
        if field:
            candidate.field = field.label
        section = next((n for n in reversed(headings[sid]) if n.line <= line), None)
        # A field is more specific than its enclosing 'Specifications' heading.
        # A shared document name contributes no within-page discrimination.
        for n in (field, section, documents.get(sid)):
            if n and n.key in similarities:
                candidate.label = n.label
                candidate.cosine = similarities[n.key]
                break

    return bind


def _contexts(idx, rows):
    """Expose an exact, complete Markdown table header together with its data row."""
    # Read the header map first. Starting from every chunk and joining only
    # on asset_id turns each table into a quadratic scan on some SQLite builds.
    lines = {location(row) for row in rows.values()}
    keys = {key[0] for key in lines}
    matches = idx.execute(
        """
        SELECT t.asset_id,t.line,t.header_line,c.snippet
        FROM table_headers t CROSS JOIN chunks c
        ON t.asset_id=c.asset_id AND t.header_line=c.line_start
        WHERE t.asset_id IN (SELECT value FROM json_each(?))
        AND c.line_start=c.line_end
    """,
        (json.dumps(sorted(keys)),),
    )
    found = {}
    for sid, line, header, text in matches:
        key = (sid, line, line)
        if key not in lines:
            continue
        if key in found or len(text) > 140 or not titles.public_text(text):
            found[key] = None
        else:
            found[key] = (header, text)
    return found


def printed_modes(idx, scope):
    """Recognize a literal first cell only within an identified product's own table."""
    rows = idx.execute(
        """
        SELECT c.snippet FROM table_headers t CROSS JOIN chunks c
        ON t.asset_id=c.asset_id AND t.line=c.line_start
        WHERE t.asset_id IN (SELECT value FROM json_each(?)) AND c.line_start=c.line_end
        LIMIT ?
    """,
        (knowledge._ids(scope), MAX_CHUNKS),
    )
    return {fold(row[0].strip().removeprefix("|").partition("|")[0]) for row in rows}


_JOIN = re.compile(
    r"以及|还有|分别|[和与及、，；;？?]|(?<!\d),(?!\d)|\band\b", re.IGNORECASE | re.ASCII
)
_WORD = re.compile(r"[\u3400-\u9fff]|[a-z]+|\d+(?:\.\d+)?%?")


def _representatives(rest, ranked):
    """Reserve space for a second clause without a second embedding request."""
    parts = _JOIN.split(fold(rest))
    if not 2 <= len(parts) <= 6:
        return
    clauses = []
    for part in parts:
        words = set(_WORD.findall(knowledge._terms(part)))
        words.difference_update("的了和有是各与及在后要请多少几能我你吗呢给个")
        words.difference_update({"and", "are", "many", "much", "for", "in", "at"})
        if len(words) >= 2 or any(len(w) >= 3 and w.isalpha() for w in words):
            clauses.append(words)
    if not 2 <= len(clauses) <= 3:
        return
    tokens = [set(_WORD.findall(fold(c.row["snippet"] + " " + c.field))) for c in ranked]
    for words in clauses:
        scores = [len(words & row) for row in tokens]
        best = max(scores, default=0)
        if best and best * 2 >= len(words):
            yield ranked[scores.index(best)]


def pool(
    idx,
    scope,
    rest,
    required,
    results,
    nodes,
    similarities,
    *,
    checks=(),
    balanced=False,
    title_only=False,
):
    terms = knowledge._terms(rest)
    fts = []
    if not title_only:
        fts, _ = knowledge._passages(idx, scope, terms, MAX_HITS, required=required)
    hits = {point(row): row for row in fts}
    chosen = _selected_pages(scope, nodes, similarities, hits)
    raw = _raw_candidates(idx, scope, chosen, hits)
    blocked = set()
    for sid, header, line in idx.execute(
        """
        SELECT asset_id,header_line,line FROM facts WHERE origin='comparison'
        AND asset_id IN (SELECT value FROM json_each(?))
    """,
        (json.dumps(sorted({key[0] for key in raw})),),
    ):
        blocked.update(((sid, header), (sid, line)))
    patterns = [
        re.compile(r"(?<![a-z0-9_.+-])" + re.escape(fold(x)) + r"(?![a-z0-9_+-]|\.[a-z0-9_])")
        for x in required
    ]
    bind = _anchors(nodes, similarities)
    headers = _contexts(idx, raw)
    options = {}
    for key, row in raw.items():
        if not _allowed(row, blocked, patterns):
            continue
        at = location(row)
        if at in headers:
            if not headers[at]:
                continue
            line, text = headers[at]
            row["citation"]["header_line"] = line
            row["table_header"] = text
        c = Candidate(row)
        bind(c)
        # Check the exact serialized evidence, including the snippet, once.
        if not titles.public_text(c.text):
            continue
        options[key] = c

    def rank(channel, keys):
        pos = 0
        for key in keys:
            if key in options and channel not in options[key].ranks:
                pos += 1
                options[key].ranks[channel] = pos

    rank("fts", hits)

    def local_points():
        for row in results[:4]:
            if row["type"] == "fact":
                yield from (k for k in options if k[:3] == location(row))
            else:
                yield point(row)

    if not title_only:
        rank("local", local_points())
    by_title = sorted(
        (k for k, c in options.items() if c.cosine is not None),
        key=lambda k: (
            -options[k].cosine,
            not bool(options[k].field),
            -options[k].row.get("score", 0),
            k,
        ),
    )
    rank("title", by_title)
    if title_only:
        return [options[k] for k in by_title[:MAX_CANDIDATES]]
    # Explicit matches on distinct query characters are useful when a short
    # CJK expression is split at a different bigram boundary than the table.
    query = set(re.findall(r"[\u3400-\u9fff]|[a-z]+|\d+(?:\.\d+)?%?", fold(terms)))
    query.difference_update("的了和有是各与及在后要请多少几能我你吗呢给个")

    def overlap(k):
        c = options[k]
        words = set(re.findall(r"[\u3400-\u9fff]|[a-z]+|\d+(?:\.\d+)?%?", fold(c.row["snippet"])))
        return len(query & words) + sum(1.5 for s in query if s in fold(c.field))

    overlap_scores = {k: overlap(k) for k in options}
    rank(
        "literal",
        sorted((k for k in options if overlap_scores[k]), key=lambda k: (-overlap_scores[k], k)),
    )
    ranked = sorted((c for c in options.values() if c.ranks), key=lambda c: (-c.rrf, point(c.row)))
    # A quantified row may use a different language from the query. On
    # a bounded page the hard predicate can still nominate it for review.
    if balanced and checks and not similarities:
        ranked.extend(
            c for c in options.values() if not c.ranks and any(test(c.row) for test in checks)
        )
    # Keep room for close title-only hits and non-table explanations.
    selected = []

    def add(c):
        if c is not None and c not in selected and len(selected) < MAX_CANDIDATES:
            selected.append(c)

    # Reserve a representative per missing measurement *after* the normal
    # source, literal, comparison, length and public-text exclusions. A
    # nominated row still needs the same upstream vote and final validation.
    if len(ranked) > MAX_CANDIDATES:
        for check in checks:
            add(next((c for c in ranked if check(c.row)), None))
        if balanced:
            for row in _representatives(rest, ranked):
                add(row)
    for c in ranked[:6]:
        add(c)
    for k in by_title[:3]:
        add(options[k])
    for c in [r for r in ranked if not r.field and len(r.row["snippet"]) >= 20][:2]:
        add(c)
    for c in ranked:
        add(c)
    return sorted(selected, key=lambda c: (-c.rrf, point(c.row)))
