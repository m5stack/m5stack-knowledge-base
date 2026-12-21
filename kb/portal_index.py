"""Posting lists for small, authorized sets of immutable staff manuals.

Use the SQLite FTS index to qualify rows, keep derived term counts and section
features in memory, and fetch the actual text only for the winning citations.
Larger corpora and queries with literal conditions use the ordinary path.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections import Counter, defaultdict
from typing import NamedTuple

from . import knowledge
from .parsers import PARSER_VERSION


class Point(NamedTuple):
    sid: str
    rid: int
    line: int
    terms: tuple
    digest: bytes


class Hit(NamedTuple):
    score: float
    point: Point
    fields: dict

    def read(self, db, asset):
        row = db.execute(
            """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
            WHERE c.id=? AND c.asset_id=? AND e.parser=?""",
            (self.point.rid, asset["asset_id"], PARSER_VERSION),
        ).fetchone()
        if not row or asset["asset_id"] != self.point.sid or _digest(row) != self.point.digest:
            raise sqlite3.DatabaseError("Stale staff passage")
        return knowledge._passage(asset, row, self.score, self.fields)


def _digest(row):
    parts = [row[k] for k in ("line_start", "line_end", "page", "heading", "snippet")]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).digest()


class Postings:
    max_assets = 128
    max_rows = 4096
    max_words = 180_000

    def __init__(self):
        self.docs = {}
        self.rows = self.words = 0
        self.lock = threading.Lock()

    def _prepare(self, db, assets, features):
        missing = [sid for sid in assets if sid not in self.docs]
        if not missing:
            return True
        if len(self.docs) + len(missing) > self.max_assets:
            return False
        ids = json.dumps(missing)
        sizes = {
            sid: (n, length)
            for sid, n, length in db.execute(
                """SELECT asset_id,num_chunks,token_count FROM extracted
                WHERE asset_id IN (SELECT value FROM json_each(?)) AND parser=?""",
                (ids, PARSER_VERSION),
            )
        }
        rows = sum(n for n, _ in sizes.values())
        words = sum(length for _, length in sizes.values())
        if (
            len(sizes) != len(missing)
            or self.rows + rows > self.max_rows
            or self.words + words > self.max_words
        ):
            return False
        new = {sid: {} for sid in missing}
        counts = {sid: [0, 0] for sid in missing}
        for row in db.execute(
            """SELECT c.*, f.title, f.heading AS h_tokens, f.body
               FROM chunks c JOIN portal_fts f ON c.id=f.rowid
               WHERE c.asset_id IN (SELECT value FROM json_each(?))""",
            (ids,),
        ):
            sid = row["asset_id"]
            point = Point(sid, row["id"], row["line_start"], features(row), _digest(row))
            freq = {}
            size = 0
            for field, weight, content in (("title", 1, 0), ("h_tokens", 2, 0), ("body", 2, 2)):
                for word in row[field].split():
                    size += 1
                    total, hits = freq.get(word, (0, 0))
                    freq[word] = total + weight, hits + content
            counts[sid][0] += 1
            counts[sid][1] += size
            if counts[sid][0] > sizes[sid][0] or counts[sid][1] > sizes[sid][1]:
                return False
            # Retain the first occurrence order to keep the floating-point
            # summation identical to the ordinary SQLite path.
            for order, (word, (total, hits)) in enumerate(freq.items()):
                new[sid].setdefault(word, []).append((point, size, order, total, hits))
        if any(tuple(counts[sid]) != sizes[sid] for sid in new):
            return False
        self.docs.update(new)
        self.rows += rows
        self.words += words
        return True

    def search(self, db, assets, text, limit, features):
        if not assets or len(assets) > self.max_assets or knowledge._QUANTITY.search(text):
            return None
        terms = list(dict.fromkeys(knowledge._tokens(text)))[:48]
        if not terms:
            return []
        with self.lock:
            if not self._prepare(db, assets, features):
                return None
        expr = " OR ".join(f'"{term}"' for term in terms)
        ids = knowledge._ids(assets)
        n, length = db.execute(
            """SELECT sum(num_chunks),sum(token_count) FROM extracted
            WHERE asset_id IN (SELECT value FROM json_each(?)) AND parser=?""",
            (ids, PARSER_VERSION),
        ).fetchone()
        raw = db.execute(
            """SELECT json_group_array(c.id) FROM portal_fts JOIN chunks c ON c.id=portal_fts.rowid
            JOIN extracted e USING(asset_id)
            WHERE c.asset_id IN (SELECT value FROM json_each(?))
              AND e.parser=? AND portal_fts MATCH ?""",
            (ids, PARSER_VERSION, expr),
        ).fetchone()[0]
        visible = set(json.loads(raw))
        df = Counter()
        hits = defaultdict(list)
        for sid in assets:
            postings = self.docs[sid]
            for word in terms:
                for point, size, order, freq, body in postings.get(word, ()):
                    if point.rid in visible:
                        hits[point.rid].append((order, word, freq, body, size, point))
                        df[word] += 1
        if len(visible) != len(hits):
            return None
        rank = knowledge._bm25(n, (length or 1) / (n or 1), df)
        results = []
        for entries in hits.values():
            entries.sort()
            tf = {t: f for _, t, f, _, _, _ in entries}
            body = {t: b for _, t, _, b, _, _ in entries}
            size, point = entries[0][-2:]
            results.append(Hit(*rank((tf, body, size, point))))
        results.sort(key=lambda h: (-h.score, h.point.sid, h.point.rid))
        return results[:limit]
