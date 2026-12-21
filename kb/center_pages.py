"""Page-level term coverage inside a caller's already filtered documentation scope."""

from __future__ import annotations

import math
from collections import defaultdict


def _postings(db, visible, expr):
    # A posting references the first real chunk, never a synthesized passage.
    rows = db.execute(
        """SELECT c.asset_id FROM center_terms f JOIN chunks c ON c.id=f.rowid
           WHERE center_terms MATCH ?""",
        (expr,),
    )
    return {sid for (sid,) in rows if sid in visible}


def rank(db, assets, query, words, keys):
    """Recall cross-section matches. Compute term rarity only on authorized pages."""
    visible = {a["asset_id"]: a for a in assets}
    labels = defaultdict(set)
    for sid, asset in visible.items():
        for token in words.intersection(keys(asset)[1]):
            labels[token].add(sid)

    scores = defaultdict(float)
    hits = defaultdict(set)
    weights = {}
    for token in sorted(words):
        # The expression only contains one normalized term. Never pass query syntax.
        if not token.isalnum():
            continue
        expr = f'"{token}"'
        anywhere = _postings(db, visible, expr)
        section = _postings(db, visible, "heading : " + expr) if anywhere else set()
        found = anywhere | labels[token]
        if not found:
            if token in query.identifiers:
                return [], {}, {}
            continue
        weight = 1.0 + min(3.0, 0.60 * math.log((1 + len(visible)) / (1 + len(found))))
        weights[token] = weight
        for sid in found:
            hits[sid].add(token)
            scores[sid] += weight * (1.0 + (sid in section) + 1.15 * (sid in labels[token]))

    # Keep rare service names, device families and action words ahead of
    # incidental mentions in unrelated introductions, tables and footers.
    ranked = []
    for sid, matched in hits.items():
        if query.identifiers - matched:
            continue
        a = visible[sid]
        if a.get("locale") == query.locale:
            scores[sid] *= 1.22
        if query.role and a.get("role") == query.role:
            scores[sid] *= 1.15
        ranked.append(a)
    ranked.sort(key=lambda a: (-scores[a["asset_id"]], a["path"], a["asset_id"]))
    return ranked, scores, weights
