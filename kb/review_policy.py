"""Opt-in, offline binding of the serving policy to the authority manifest."""

import json
import re
from contextlib import nullcontext

from .db import Store, advance, audit, canonical, check, digest, transaction

_KEY = "review_policy:v1"
_INVALID = "Invalid review policy history"


def _loaded(store):
    result = {}
    if (pdf := store.pdf_review.decisions) is not None:
        result["pdf"] = digest(canonical(dict(pdf)))
    if (guide := store.guide_review.decisions) is not None:
        result["guide"] = digest(canonical({path: dict(values) for path, values in guide.items()}))
    return result


def _history(db):
    row = db.execute("SELECT v FROM settings WHERE k=?", (_KEY,)).fetchone()
    if row is None:
        return []
    try:
        history = json.loads(row[0])
    except (ValueError, TypeError, RecursionError):
        history = None
    check(isinstance(history, list) and history, 409, _INVALID)
    previous = {}
    for item in history:
        check(
            isinstance(item, dict)
            and item
            and previous.keys() <= item.keys() <= {"pdf", "guide"}
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in item.values()),
            409,
            _INVALID,
        )
        previous = item
    check(canonical(history) == row[0], 409, _INVALID)
    return history


def _save(db, history):
    db.execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (_KEY, canonical(history)))


def require(store: Store):
    """Check the immutable decisions actually used by this process, before serving."""
    with store.connect() as db:
        require_loaded(store, db)


def require_loaded(store: Store, db):
    history = _history(db)
    if history:
        check(history[-1] == _loaded(store), 409, "Review policy mismatch. Check kb review-policy")


def reconcile(live, db):
    """Within restore's transaction, accept only an ancestor of the current authority."""
    saved, active = _history(db), _history(live)
    check(saved == active[: len(saved)], 409, "Review policy history diverged. Check current authority")
    if saved != active:
        _save(db, active)


def _head(history):
    return digest(canonical(history)) if history else "unbound"


def configure(store: Store, expect=None, apply=None):
    """Preview locally or atomically bind the reviewed candidate to the expected history."""
    check((expect is None) == (apply is None), 400, "Supply both --expect and --apply")
    loaded = _loaded(store)
    with store.connect() as db, transaction(db) if expect is not None else nullcontext():
        history = _history(db)
        bound = history[-1] if history else {}
        candidate = digest(canonical(loaded)) if loaded and bound.keys() <= loaded.keys() else None
        if expect is not None:
            check(candidate and apply == candidate, 409, "Missing or changed review decisions")
            check(expect == _head(history), 409, "Review policy changed. Repeat the preview")
            if loaded != bound:
                history.append(loaded)
                _save(db, history)
                advance(db)  # A different serving view expires old catalogue cursors.
                audit(db, "local", "review-policy.bind", 200)
                bound = loaded
    return {"head": _head(history), "bound": bound, "loaded": loaded, "candidate": candidate}
