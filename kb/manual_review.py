"""Pure preflight of an already verified handbook and an independent review file.

The caller must check incoming original bytes against the source manifest and
supply only authorized, available external PDF digests. Recheck those bindings
and permissions at publication and retrieval. Review decisions never confer
access to a referenced document or waive the original distribution conditions.
"""

from __future__ import annotations

import hashlib
import json
import re

from .manual_identity import compare

_SHA = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _key(row):
    key = row.get("key") if isinstance(row, dict) else None
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("Invalid manual key")
    return key


def _unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate manual review field")
        result[name] = value
    return result


def load_decisions(raw: bytes, expected_sha256: str) -> list[dict]:
    """Decode a private approval list using a digest pinned outside the input bundle."""
    if not _sha(expected_sha256) or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Manual decisions do not match the approved digest")
    rows = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Expected a list of manual decisions")
    return rows


def _alias(row):
    """Require a reviewed pair of intact print receipts, even for print-only PDFs."""
    target = row["target_sha256"]
    if not _sha(target) or target == row["sha256"]:
        raise ValueError("Invalid manual alias target")
    try:
        pair = row["evidence"]
        new, old = pair["new"], pair["old"]
        result = compare(new, old)
        if (
            set(pair) != {"new", "old"}
            or new["sha256"] != row["sha256"]
            or old["sha256"] != target
            or new["copyable"] is not old["copyable"]
            or type(new["copyable"]) is not bool
            or not all(doc["printable"] is True for doc in (new, old))
            or result["same_pixels"] is not True
            or result["differing_pages"]
            or set(result["reasons"]) - {"annotations", "restricted", "unknown_text"}
            or (new["copyable"] and result["same_text"] is not True)
        ):
            raise ValueError
        for doc in (new, old):
            if not all(
                _sha(p["pixels_sha256"])
                and (_sha(p["text_sha256"]) if doc["copyable"] else p["text_sha256"] is None)
                for p in doc["pages"]
            ):
                raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Manual alias requires matching reviewed evidence") from exc


def _decisions(decisions):
    by_digest = {}
    for row in decisions:
        _key(row)
        digest, action = row.get("sha256"), row.get("action")
        if not _sha(digest) or action not in ("new", "reference", "revoke", "handoff"):
            raise ValueError("Invalid manual decision")
        if digest in by_digest:
            raise ValueError("Multiple decisions for one manual digest")
        fields = {"key", "action", "sha256"}
        if action == "reference":
            fields.update(("target_sha256", "evidence"))
        if set(row) != fields:
            raise ValueError("Unexpected manual decision fields")
        if action == "reference":
            _alias(row)
        by_digest[digest] = row
    return by_digest


def _out(action, reason, source="", target="", owner=""):
    return {
        "action": action,
        "reason": reason,
        "source_sha256": source,
        "sha256": target,
        "owner_key": owner,
    }


def resolve(manuals: list[dict], decisions: list[dict], existing: set[str]) -> dict:
    """Resolve by source key in two passes so input order cannot choose an owner.

    One independent decision per digest. 'new' binds the approved owner key,
    'reference' binds both originals and their fingerprints, 'revoke' blocks
    that digest as source and target. A reviewed 'handoff' leaves a pending
    notice until the same bytes become available from an external owner.
    Retain earlier decisions when revising.
    A replayed 'new' means upsert the same key, never append another original.
    'review' blocks publication. Pending and mismatched entries are leads only.
    """
    if not all(isinstance(rows, list) for rows in (manuals, decisions)):
        raise ValueError("Expected manual and decision lists")
    if not isinstance(existing, (set, frozenset)) or not all(map(_sha, existing)):
        raise ValueError("Invalid approved external manual digests")
    decisions_by_sha = _decisions(decisions)
    revoked = {d for d, item in decisions_by_sha.items() if item["action"] == "revoke"}
    available = existing - revoked
    result = {}
    ready = {}
    for row in manuals:
        key = _key(row)
        if key in result or key in ready:
            raise ValueError("Duplicate manual key")
        status, digest = row.get("status"), row.get("sha256")
        if status in ("pending", "mismatch"):
            result[key] = _out(status, "source_" + status)
        elif status != "ready" or not _sha(digest):
            result[key] = _out("review", "invalid_source")
        else:
            ready[key] = digest

    # A historical approval for a withdrawn or superseded source cannot make
    # it a live target. Aliases only resolve directly to actual originals.
    active = {
        d: item
        for d, item in decisions_by_sha.items()
        if ready.get(item["key"]) == d and d not in revoked
    }
    owners = {d: item["key"] for d, item in active.items() if item["action"] == "new"}
    for row in manuals:
        key = row["key"]
        if key not in ready:
            continue
        digest = ready[key]
        decision = active.get(digest)
        if digest in revoked:
            result[key] = _out("review", "revoked", digest)
        elif digest in available:
            result[key] = _out("reference", "existing_digest", digest, digest)
        elif decision and decision["action"] == "handoff":
            result[key] = _out("pending", "awaiting_external_owner")
        elif digest in owners:
            owner = owners[digest]
            if owner == key:
                result[key] = _out("new", "approved_owner", digest, digest, owner)
            else:
                result[key] = _out("reference", "shared_digest", digest, digest, owner)
        elif decision and decision["action"] == "reference":
            target = decision["target_sha256"]
            original = decision["evidence"]["new"]
            if any(
                k in row and row[k] != original[field]
                for k, field in (("pages", "page_count"), ("bytes", "size_bytes"))
            ):
                raise ValueError("Manual disagrees with reviewed evidence")
            if target in available or target in owners:
                owner = "" if target in available else owners[target]
                result[key] = _out("reference", "reviewed_alias", digest, target, owner)
            else:
                result[key] = _out("review", "target_unavailable", digest)
        else:
            result[key] = _out("review", "approval_required", digest)
    return result
