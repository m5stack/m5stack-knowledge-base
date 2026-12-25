"""Separate operating metrics from the complete, unmodified security audit."""

from __future__ import annotations

import hmac
import json
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from .db import canonical

# Only use matched route templates, never raw URL paths, query strings or tool arguments.
ACTIONS = {
    "POST /api/v1/search": "search",
    "POST /api/v1/facts": "search",
    "POST /api/v1/files/search": "search",
    "GET /api/v1/files": "files",
    "GET /api/v1/files/{asset_id}": "files",
    "GET /api/v1/docs/{doc_id}/revisions/{revision}/text": "read",
    "GET /api/v1/files/{asset_id}/pdf-pages/{page}": "read",
    "GET /api/v1/files/{asset_id}/original": "original",
    "GET /api/v1/center": "files",
    "GET /api/v1/integrations/skill.zip": "other",
    "mcp.search": "search",
    "mcp.facts": "search",
    "mcp.find_files": "search",
    "mcp.list_files": "files",
    "mcp.get_original_file": "files",
    "mcp.read": "read",
    "mcp.docs_center": "files",
    "mcp.write_document": "other",
    "mcp.get_write_job": "other",
    "mcp.applicable_rules": "other",
}
BASELINE = "usage:review"
ZONE = timezone(timedelta(hours=8))
# Irrecoverable after process exit. Network changes, restarts or shared addresses
# affect this estimate. Never use it for identifying or authorizing a person.
_PEPPER = secrets.token_bytes(32)


_meter = ContextVar("kb_request_meter", default=None)


@contextmanager
def measure():
    # Starlette propagates this context to the request's worker thread.
    counts = {}
    token = _meter.set(counts)
    try:
        yield counts
    finally:
        _meter.reset(token)


def completed(operation, received, emitted):
    counts = _meter.get()
    if counts is None or operation not in ("query", "judge", "identify"):
        return
    counts["calls"] = counts.get("calls", 0) + 1
    counts["input_tokens"] = counts.get("input_tokens", 0) + received
    counts["output_tokens"] = counts.get("output_tokens", 0) + emitted


def observe(request, data, collections=None):
    """Observe the authorized result before any Agent presentation changes."""
    audit = request.state.audit
    if "read" in data:
        audit.update(
            {
                k: v
                for k, v in data["read"].get("citation", {}).items()
                if k in ("asset_id", "doc_id", "revision", "collection")
            }
        )
        audit["_detail"] = {"kind": "read"}
    elif "catalog" in data:
        audit["_detail"] = {"kind": "files"}
    else:
        files = data.get("files") or {}
        hits = len(data.get("results", [])) + len(files.get("results", []))
        details = {"hits": hits, "outcome": data.get("outcome")}
        route = data.get("retrieval")
        if route:
            details.update(
                route=route.get("route"),
                embedding=bool(route.get("embedding")),
                judge=bool(route.get("judge")),
            )
        if collections and len(collections) == 1:
            # Fixed groups only. A filter can be arbitrary client-supplied text.
            details["topic"] = {
                "products-docs": "产品文档",
                "uiflow2-docs": "UIFlow2",
                "docs-center": "产品教程",
                "product-languages": "英日产品页",
                "schematics": "原理图",
                "datasheets": "数据手册",
                "product-pdfs": "产品 PDF",
                "product-protocols": "协议",
            }.get(collections[0], "其他集合")
        else:
            details["topic"] = "跨集合查询"
        # Never persist text from a request or an inferred product string.
        first = (data.get("results") or files.get("results") or [{}])[0]
        source = first.get("citation") or first
        if source.get("asset_id"):
            details["match_asset"] = source["asset_id"]
        audit["_detail"] = details
    return data


def today():
    return datetime.now(ZONE).date().isoformat()


def finish(audit, actor, action, peer, elapsed):
    if action not in ACTIONS or actor in {"anonymous", "local"}:
        return
    fields = audit.setdefault("_detail", {})
    fields["elapsed_ms"] = round(elapsed * 1000, 2)
    if actor == "lan-reader" and peer:
        day = today()
        fields["visitor"] = hmac.digest(_PEPPER, day.encode() + peer.packed, "sha256")[:12].hex()


def _review(db):
    row = db.execute("SELECT v FROM settings WHERE k=?", (BASELINE,)).fetchone()
    return json.loads(row[0]) if row else {}


def _has_details(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_metrics'"
        ).fetchone()
        is not None
    )


def coverage(db):
    review = _review(db)
    since = None
    if _has_details(db):
        row = db.execute(
            "SELECT timestamp FROM audit WHERE id=(SELECT min(audit_id) FROM request_metrics)"
        ).fetchone()
        if row:
            since = row[0]
    return {
        "excluded": review.get("excluded", 0),
        "uncertain": review.get("uncertain", 0),
        "since": since,
    }


def _select(db, since, until):
    # A reviewed legacy block is accounted for separately. Only an operator can
    # install a review. No client header or user-supplied identity name can opt out.
    review = _review(db)
    where = """a.id>? AND a.timestamp>=? AND a.timestamp<?
               AND a.actor NOT IN ('anonymous','local')
               AND a.action IN (SELECT value FROM json_each(?))
               AND a.id NOT IN (SELECT value FROM json_each(?))
               AND a.actor NOT IN (SELECT value FROM json_each(?))"""
    return where, (
        review.get("through", 0),
        since,
        until,
        canonical(list(ACTIONS)),
        canonical(review.get("ids", [])),
        canonical(review.get("test_actors", [])),
    )


def rows(db, since, until):
    where, params = _select(db, since, until)
    join = " LEFT JOIN request_metrics m ON m.audit_id=a.id" if _has_details(db) else ""
    metric = "m.detail" if join else "NULL"
    for row in db.execute(f"SELECT a.*, {metric} AS detail FROM audit a{join} WHERE {where}", params):
        record = dict(row)
        record["kind"] = ACTIONS[row["action"]]
        detail = record.pop("detail")
        if detail:
            record.update(json.loads(detail))
        yield record


def usage(db, limit, offset):
    where, params = _select(db, "", "9999")
    results = db.execute(
        f"""SELECT a.action,count(*) requests,
        sum(CASE WHEN a.result BETWEEN 200 AND 299 AND a.action IN
        ('GET /api/v1/files/{{asset_id}}/original','GET /api/v1/integrations/skill.zip')
        THEN coalesce(a.size_bytes,0) ELSE 0 END) bytes
        FROM audit a WHERE {where} GROUP BY a.action ORDER BY requests DESC,a.action LIMIT ? OFFSET ?""",
        (*params, limit, offset),
    )
    return {"filtered": True, "results": [dict(r) for r in results]}
