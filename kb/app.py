"""Authenticated HTTP surface. Bearer and browser sessions share the same policy."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from collections import deque
from contextlib import ExitStack, asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import (
    __version__,
    insights,
    lan,
    models,
    read_schedule,
    request_audit,
    review_policy,
    traffic,
    vectors,
)
from .access import RETIRED, Collection, Identity, Model, Policy, Short, identify, issue, login, revoke
from .db import Store, advance, busy, canonical, check, digest, setting, transaction

BASE = "/api/v1"
STATIC = Path(__file__).parent / "static"


class Session(Model):
    token: Short


class NewCollection(Model):
    id: Collection
    channel: str = "upload"
    show_path: bool = False


class EditCollection(Model):
    show_path: bool


def profile(db, identity: Identity):
    allowed = identity.policy.collections()
    groups = [
        dict(row)
        for row in db.execute("SELECT id,channel FROM collections ORDER BY id")
        if row["id"] != RETIRED and row["id"] in allowed
    ]
    result = dict(identity.policy.model_dump(mode="json"), id=identity.id, collections=groups)
    for name in ("search_collections", "files_collections", "text_collections", "write_collections"):
        result[name] = [c for c in result[name] if c != RETIRED]
    for name in ("write_docs", "write_prefixes"):
        result[name] = [g for g in result[name] if g["collection"] != RETIRED]
    if isinstance(identity, lan.Reader):
        result["guest"] = True
    return result


def authenticate(store, authorization, cookie):
    with store.connect() as db:
        if authorization is not None:
            scheme, _, token = authorization.partition(" ")
            check(scheme.lower() == "bearer", 401, "Bearer identity required")
            return identify(db, token=token)
        return identify(db, session=cookie)


def create_app(store: Store | None = None):
    store = store or Store.from_env()
    network = lan.Access.from_env()

    def check_access():
        # A locked or missing manifest must not grant access. Keep the
        # readiness probe available and retry before dispatching any route.
        try:
            with store.connect() as db:
                db.execute("PRAGMA busy_timeout=0")
                review_policy.require_loaded(store, db)
                if network:
                    network.reader.recheck(db)
        except sqlite3.Error:
            return False
        return True

    ready = check_access()
    audit_batch_size = request_audit.batch_size()
    if store.models is None:
        store = replace(store, models=models.Runtime(store.root, models.Settings.from_env()))

    @asynccontextmanager
    async def lifespan(app):
        nonlocal ready
        with closing(store.models), ExitStack() as idle:
            # An ASGI server can preload the factory before the final worker startup.
            ready = check_access()
            # Avoid a last-close WAL checkpoint between auth, lookup and audit.
            # Finish the read immediately. No request ever uses this connection.
            try:
                manifest = idle.enter_context(store.connect())
                manifest.execute("PRAGMA busy_timeout=0")
                manifest.execute("PRAGMA user_version").fetchall()
            except sqlite3.Error:
                # Optional optimization only. Leave health checks on the live path.
                idle.close()
            with request_audit.replay(store):
                async with request_audit.serving(store, audit_batch_size) as writer:
                    yield {"audit_writer": writer} if writer else None

    app = FastAPI(
        title="M5Stack Knowledge Base",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.read_gate = read_schedule.make_gate()
    buckets = {}
    quota = int(os.environ.get("KB_REQUESTS_PER_MINUTE", "6000"))
    timings = os.environ.get("KB_SERVER_TIMING") == "1"

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def reject_invalid(request, exc):
        # FastAPI's default body diagnostics can echo credentials or document text.
        return JSONResponse({"detail": "Invalid request fields"}, status_code=400)

    @app.exception_handler(ValueError)
    async def reject_value(request, exc):
        return JSONResponse({"detail": "Invalid input or filter"}, status_code=400)

    sampled_day = None

    @app.middleware("http")
    async def guard(request: Request, call_next):
        nonlocal ready, sampled_day
        started = time.perf_counter()
        if not ready:
            try:
                verified = await run_in_threadpool(check_access)
            except HTTPException:
                # The manifest became readable, but the policy or LAN grant
                # failed validation. Never dispatch or claim readiness.
                verified = False
            if not verified:
                return JSONResponse(
                    {"detail": "Library unavailable"},
                    status_code=503,
                    headers={"Cache-Control": "private, no-store"},
                )
            ready = True
        path = request.url.path
        protected = path.startswith("/api/") or path.rstrip("/") == "/mcp"
        actor = "anonymous"
        peer = None
        request.state.audit = {}
        usage = {}
        try:
            if protected:
                origin = request.headers.get("origin")
                if origin:
                    check(
                        origin == f"{request.url.scheme}://{request.headers.get('host')}",
                        403,
                        "Cross-origin request",
                    )
                if path != BASE + "/session" or request.method != "POST":
                    auth = request.headers.get("authorization")
                    if auth is None and request.cookies.get("kb_session"):
                        check(
                            request.method in ("GET", "HEAD")
                            or request.headers.get("x-kb-request") == "web",
                            403,
                            "Web request required",
                        )
                    if network and auth is None and "kb_session" not in request.cookies:
                        peer = network.peer(request)
                    if peer is not None:
                        identity = await run_in_threadpool(
                            network.authorize, store, request.method, path
                        )
                    else:
                        identity = await run_in_threadpool(
                            authenticate, store, auth, request.cookies.get("kb_session")
                        )
                    actor = identity.id
                    request.state.identity = identity
                else:
                    check(request.headers.get("x-kb-request") == "web", 403, "Web request required")
                ts = time.monotonic()
                if len(buckets) > 4096:
                    for key in list(buckets):
                        if not buckets[key] or buckets[key][-1] < ts - 60:
                            buckets.pop(key)
                # Do not pool all coworkers' rate limits or record peer addresses in the audit.
                bucket = buckets.setdefault((actor, peer) if peer is not None else actor, deque())
                while bucket and bucket[0] <= ts - 60:
                    bucket.popleft()
                if len(bucket) >= quota:
                    # Denials do not occupy a slot. The first slot expires
                    # with the oldest admitted request, not with this one.
                    delay = max(1, math.ceil(60 - (ts - bucket[0]))) if bucket else None
                    raise HTTPException(
                        429,
                        "Request budget exhausted",
                        headers={"Retry-After": str(delay)} if delay else None,
                    )
                bucket.append(ts)
                if request.method in ("POST", "PUT", "PATCH"):
                    cap = 1024 * 1024
                    if request.headers.get("content-type", "").startswith("multipart/form-data"):
                        cap += store.max_bytes
                    length = request.headers.get("content-length", "")
                    check(length.isdecimal() and len(length) < 16, 411, "Content-Length required")
                    check(int(length) <= cap, 413, "Request too large")
            with traffic.measure() as usage:
                response = await call_next(request)
        except sqlite3.OperationalError as exc:
            if not busy(exc):
                raise
            response = JSONResponse({"detail": "Library busy"}, status_code=503)
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
                headers=exc.headers if exc.status_code == 429 else None,
            )
            if (
                exc.status_code == 401
                and network
                and "kb_session" in request.cookies
                and "authorization" not in request.headers
                and actor == "anonymous"
                and path != BASE + "/session"
            ):
                # A rejected session remains a 401. Only a new clean request may use LAN access.
                response.delete_cookie("kb_session")
        if protected:
            route = getattr(request.scope.get("route"), "path", "auth")
            action = getattr(request.state, "operation", request.method + " " + route)
            awaiting_audit = time.perf_counter()
            traffic.finish(request.state.audit, actor, action, peer, awaiting_audit - started)
            if usage and action in traffic.ACTIONS:
                request.state.audit.setdefault("_detail", {})["meter"] = usage.copy()
            sample_day = None
            if actor != "anonymous" and sampled_day != (day := traffic.today()):
                size = insights.database_bytes(store.root)
                if size is not None:
                    sample_day = day
                    request.state.audit.setdefault("_detail", {})["storage_sample"] = [day, size]
            if not await request_audit.dispatch(
                getattr(request.state, "audit_writer", None),
                store,
                getattr(request.state, "actor", actor),
                action,
                getattr(request.state, "result", response.status_code),
                request.state.audit,
            ):
                # 审计发生在业务事务之后。MCP 工具失败也会返回 HTTP 200。
                write = action == "mcp.write_document" or (
                    request.method in {"POST", "PUT", "PATCH", "DELETE"}
                    and route.startswith((BASE + "/admin/", BASE + "/collections/", BASE + "/session"))
                )
                unknown = write and 200 <= getattr(request.state, "result", response.status_code) < 300
                code = "write_outcome_unknown" if unknown else "audit_unavailable"
                response = JSONResponse(
                    {
                        "code": code,
                        "reason": "post_commit_audit_failed" if unknown else "request_audit_failed",
                        "detail": "Audit unavailable. Check state before repeating a change."
                        if unknown
                        else "Audit unavailable.",
                    },
                    status_code=503,
                    headers={"X-KB-Error": code},
                )
            elif sample_day is not None:
                sampled_day = sample_day
            if timings and actor != "anonymous" and response.status_code == 200:
                response.headers["Server-Timing"] = (
                    f"app;dur={(awaiting_audit - started) * 1000:.3f}, "
                    f"audit;dur={(time.perf_counter() - awaiting_audit) * 1000:.3f}"
                )
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": (
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "img-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'; "
                    "base-uri 'none'; form-action 'self'"
                ),
            }
        )
        return response

    @app.get("/healthz")
    def health():
        with store.connect() as db:
            check(db.execute("PRAGMA user_version").fetchone()[0] == 1, 503, "Migration required")
        return {"status": "ok"}

    @app.post(BASE + "/session")
    def start_session(req: Request, body: Session, response: Response):
        with store.connect() as db, transaction(db):
            identity = identify(db, token=body.token)
            req.state.actor = identity.id
            raw = login(db, identity)
            response.set_cookie(
                "kb_session",
                raw,
                httponly=True,
                samesite="strict",
                max_age=28800,
                secure=req.url.scheme == "https",
                path="/",
            )
            return profile(db, identity)

    @app.delete(BASE + "/session")
    def end_session(req: Request, response: Response):
        with store.connect() as db:
            db.execute(
                "DELETE FROM sessions WHERE digest=?", (digest(req.cookies.get("kb_session", "")),)
            )
        response.delete_cookie("kb_session")
        return {"status": "signed_out"}

    @app.get(BASE + "/me")
    def me(req: Request):
        with store.connect() as db:
            return profile(db, req.state.identity)

    from .files import register_files
    from .integration import register_integration
    from .mcp import register_mcp
    from .retrieval import register_retrieval
    from .rules import register_rules

    register_rules(app, store)
    register_mcp(app, store)
    register_integration(app, store)
    register_files(app, store)
    register_retrieval(app, store)
    register_admin(app, store)
    if STATIC.is_dir() and (STATIC / "index.html").exists():

        @app.get("/")
        def home():
            return FileResponse(STATIC / "index.html")

        app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def register_admin(app, store):
    from .worker import reindex

    base = BASE + "/admin"

    @app.get(base + "/retrieval")
    def retrieval_status(req: Request):
        req.state.identity.require("admin.read")
        return vectors.status(store, store.models)

    @app.get(base + "/insights")
    def insights_status(req: Request, days: int = 7):
        req.state.identity.require("admin.read")
        return insights.report(store, days)

    @app.get(base + "/usage")
    def usage_status(req: Request, limit: int = 100, offset: int = 0, before_id: int | None = None):
        req.state.identity.require("admin.read")
        check(1 <= limit <= 500 and offset >= 0 and before_id is None, 400, "Invalid page")
        with store.connect() as db:
            db.execute("BEGIN")
            return traffic.usage(db, limit, offset)

    @app.get(base + "/status")
    def status(req: Request):
        req.state.identity.require("admin.read")
        with store.connect() as db:
            counts = {
                key: db.execute("SELECT count(*) FROM " + key).fetchone()[0]
                for key in ("assets", "collections", "jobs")
            }
            counts["documents"] = db.execute(
                "SELECT count(*) FROM documents WHERE deleted_at IS NULL"
            ).fetchone()[0]
            for key in ("catalog_generation", "index_generation"):
                counts[key] = int(setting(db, key))
            counts["parse_status"] = dict(
                db.execute("""SELECT parse_status,count(*) FROM assets
                JOIN documents USING(doc_id) WHERE revision=current_revision AND deleted_at IS NULL
                GROUP BY parse_status""")
            )
            counts["incidents"] = db.execute(
                "SELECT count(*) FROM incidents WHERE resolved_at IS NULL"
            ).fetchone()[0]
            return counts

    def operation_key(req):
        values = req.headers.getlist("idempotency-key")
        check(
            len(values) == 1 and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", values[0]),
            400,
            "Expected one Idempotency-Key",
        )
        return "key-operation:" + digest(canonical([req.state.identity.id, values[0]]))

    @app.get(base + "/key-operation")
    def key_status(req: Request):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db:
            row = db.execute("SELECT v FROM settings WHERE k=?", (operation_key(req),)).fetchone()
            user.recheck(db)
            check(row, 404, "No committed key operation found")
            return {"status": "committed", "id": json.loads(row[0])["id"]}

    def issue_once(req, db, target, perform):
        if "idempotency-key" not in req.headers:
            return perform()
        # 与签发同一写事务，永久保留操作摘要和授权标识，不保存明文。
        key = operation_key(req)
        fingerprint = digest(canonical(target))
        row = db.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
        if row:
            record = json.loads(row[0])
            check(record["request"] == fingerprint, 409, "Idempotency-Key already used")
            return JSONResponse({"status": "committed", "id": record["id"]}, status_code=200)
        result = perform()
        record = canonical({"request": fingerprint, "id": result["id"]})
        db.execute("INSERT INTO settings VALUES(?,?)", (key, record))
        return result

    @app.post(base + "/keys", status_code=201)
    def create_key(req: Request, body: Policy):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            return issue_once(
                req, db, body.model_dump(mode="json"), lambda: issue(db, body, actor=user.id)
            )

    @app.post(base + "/keys/{key_id}/{operation}")
    def change_key(req: Request, key_id: str, operation: str):
        user = req.state.identity
        user.require("admin.write")
        check(operation in {"rotate", "revoke"}, 404, "Unknown operation")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            if operation == "rotate":
                return issue_once(req, db, key_id, lambda: revoke(db, user.id, key_id, rotate=True))
            return revoke(db, user.id, key_id)

    @app.post(base + "/collections", status_code=201)
    def add_collection(req: Request, body: NewCollection):
        user = req.state.identity
        user.require("admin.write")
        check(body.id != RETIRED, 400, "Retired collection")
        check(body.channel in {"upload", "sync"}, 400, "Unknown channel")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            result = db.execute(
                "INSERT OR IGNORE INTO collections VALUES(?,?,?)",
                (body.id, body.channel, body.show_path),
            )
            check(result.rowcount == 1, 409, "Collection already exists")
            advance(db)
            req.state.audit["collection"] = body.id
            return body

    @app.patch(base + "/collections/{collection}")
    def edit_collection(req: Request, collection: str, body: EditCollection):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            result = db.execute(
                "UPDATE collections SET show_path=? WHERE id=?", (body.show_path, collection)
            )
            check(result.rowcount, 404, "Unknown collection")
            advance(db)
            req.state.audit["collection"] = collection
            return {"id": collection, **body.model_dump()}

    # A later attempt for the same asset can fail too. Only the latest one may be retried.
    jobs = """SELECT j.*,a.doc_id,a.revision,a.parse_status,d.collection,
                     (j.status='failed' AND a.parse_status='failed' AND a.availability='available'
                      AND d.deleted_at IS NULL AND a.revision=d.current_revision
                      AND j.rowid=(SELECT max(rowid) FROM jobs WHERE asset_id=j.asset_id)) AS retryable
              FROM jobs j JOIN assets a USING(asset_id) JOIN documents d USING(doc_id)"""

    @app.post(base + "/jobs/{job_id}/retry", status_code=202)
    def retry_job(req: Request, job_id: Short):
        user = req.state.identity
        user.require("admin.write")
        with store.connect() as db, transaction(db):
            user.recheck(db)
            job = db.execute(jobs + " WHERE j.job_id=?", (job_id,)).fetchone()
            if job:
                req.state.audit.update(
                    {k: job[k] for k in ("collection", "doc_id", "revision", "asset_id", "job_id")}
                )
            check(job and job["retryable"], 409, "任务已失效或原件不可用，请刷新任务列表。")
            count = reindex(db, user.id, doc_id=job["doc_id"])
            check(count == 1, 409, "此原件不支持重新解析。")
            return {"queued": count}

    listings = {
        "keys": """SELECT id,prefix,policy,version,created_at,expires_at,revoked_at
                   FROM api_keys ORDER BY created_at DESC""",
        "audit": "SELECT * FROM audit ORDER BY id DESC",
        "logs": """SELECT timestamp,action,result FROM audit WHERE result>=400 ORDER BY id DESC""",
        "collections": "SELECT * FROM collections WHERE id != ? ORDER BY id",
        "snapshots": "SELECT * FROM snapshots ORDER BY created_at DESC",
        "jobs": jobs + " ORDER BY j.updated_at DESC,j.rowid DESC",
    }

    @app.get(base + "/{section}")
    def listing(
        req: Request, section: str, limit: int = 100, offset: int = 0, before_id: int | None = None
    ):
        req.state.identity.require("admin.read")
        check(section in listings, 404, "Unknown resource")
        check(1 <= limit <= 500 and offset >= 0, 400, "Invalid page")
        query = listings[section]
        params = (RETIRED, limit, offset) if section == "collections" else (limit, offset)
        if before_id is not None:
            check(
                section == "audit" and offset == 0 and 0 < before_id < 2**63,
                400,
                "Invalid audit cursor",
            )
            query = "SELECT * FROM audit WHERE id < ? ORDER BY id DESC"
            params = (before_id, limit, offset)
        with store.connect() as db:
            results = [dict(row) for row in db.execute(query + " LIMIT ? OFFSET ?", params)]
            for row in results:
                row.pop("claim", None)
                if section == "jobs":
                    row["retryable"] = bool(row["retryable"])
                if "policy" in row:
                    policy = json.loads(row.pop("policy"))
                    row.update(policy)
            return {"results": results}
