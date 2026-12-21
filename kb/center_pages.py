"""Page-level term coverage inside a caller's already filtered documentation scope."""

from __future__ import annotations

import math
from collections import defaultdict

from . import knowledge

_ACTIONS = (
    "install installs installed installing installation",
    "register registers registered registering registration",
    "configure configures configured configuring configuration",
    "connect connects connected connecting connection",
    "create creates created creating creation",
    "activate activates activated activating activation",
    "update updates updated updating",
    "upgrade upgrades upgraded upgrading",
    "flash flashes flashed flashing",
    "upload uploading uploads",
    "download downloading downloads",
    "publish publishing published",
    "export exports exporting",
    "share shares shared sharing",
    "debug debugging",
    "reset resetting",
    "restore restoring restoration",
    "calibrate calibrating calibration",
    "parameter parameters",
    "example examples sample samples",
    "device devices",
    "library libraries",
    "model models",
    "driver drivers",
    "command commands",
    "option options",
    "file files",
)
_FORMS = {w: tuple(t for t in words if t != w) for words in map(str.split, _ACTIONS) for w in words}


def heading_covers(words, heading):
    """All requested actions must occur in this heading, allowing inflection."""
    return all(t in heading or not heading.isdisjoint(_FORMS.get(t, ())) for t in words)


def _postings(db, visible, owners, expr):
    # A page posting references the first real chunk. Resolve those owners
    # once per authorized snapshot instead of joining every occurrence of
    # every common word to chunks across the entire documentation center.
    if owners is None:
        # Broad queries usually have sparse technical terms. Avoid touching
        # the first chunk of thousands of unmatched documents to look them up.
        rows = db.execute(
            """SELECT c.asset_id FROM center_terms f JOIN chunks c ON c.id=f.rowid
               WHERE center_terms MATCH ?""",
            (expr,),
        )
        return {sid for (sid,) in rows if sid in visible}
    rows = db.execute(
        "SELECT rowid FROM center_terms WHERE center_terms MATCH ?",
        (expr,),
    )
    return {owners[rowid] for (rowid,) in rows if rowid in owners}


def rank(db, assets, query, words, keys):
    """Recall cross-section matches. Compute term rarity only on authorized pages."""
    visible = {a["asset_id"]: a for a in assets}
    owners = (
        None
        if len(visible) > 256
        else dict(
            db.execute(
                """SELECT (SELECT min(c.id) FROM chunks c WHERE c.asset_id=k.value),k.value
               FROM json_each(?) k""",
                (knowledge._ids(visible),),
            )
        )
    )
    labels = defaultdict(set)
    for sid, asset in visible.items():
        for token in words.intersection(keys(asset)[1]):
            labels[token].add(sid)

    scores = defaultdict(float)
    hits = defaultdict(set)
    weights = {}
    alternatives = {}
    for token in sorted(words):
        # The expression only contains one normalized term. Never pass query syntax.
        if not token.isalnum():
            continue
        expr = f'"{token}"'
        anywhere = _postings(db, visible, owners, expr)
        found = anywhere | labels[token]
        if not found:
            if token in query.identifiers:
                return [], {}, {}, {}
            # Only an absent action gets a second spelling. The model, SKU,
            # version and all literal identifiers have already been fixed.
            options = _FORMS.get(token)
            if not options or not words.isdisjoint(options):
                continue
            expr = "(" + " OR ".join(f'"{other}"' for other in options) + ")"
            anywhere = found = _postings(db, visible, owners, expr)
            if not found:
                continue
            alternatives.update(dict.fromkeys(options, token))
        section = _postings(db, visible, owners, "heading : " + expr) if anywhere else set()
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
    return ranked, scores, weights, alternatives
