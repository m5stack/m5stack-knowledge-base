"""Stateless Streamable HTTP transport. Only read operations are exposed as tools."""

from __future__ import annotations

from fastapi import HTTPException, Request, Response

from .access import Model, Short
from .db import canonical, digest
from .files import Directory, FileQuery, authorize_asset, directory, find_files, project
from .retrieval import ContentQuery, TextRequest, read, search
from .rules import RulesQuery, applicable_rules

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


class Original(Model):
    asset_id: Short


TOOLS = {
    "applicable_rules": (
        "search",
        RulesQuery,
        "Resolve published rules for repository, paths, action, branch and date.",
    ),
    "find_files": (
        "files.read",
        FileQuery,
        "Find originals. Check outcome, availability and fixed revision before download.",
    ),
    "list_files": ("files.read", Directory, "List a collection's immediate folders and files."),
    "get_original_file": (
        "files.read",
        Original,
        "Confirm a fixed asset and obtain a protected URL, size and SHA-256.",
    ),
    "search": ("search", ContentQuery, "Search visible passages and cite immutable source revisions."),
    "facts": (
        "search",
        ContentQuery,
        "Locate specification cells with values, conditions and citations.",
    ),
    "read": (
        "text.read",
        TextRequest,
        "Read a character range from a fixed extracted document revision.",
    ),
}


def invoke(store, db, user, name, arguments, req):
    scope, schema, _ = TOOLS[name]
    user.require(scope)
    body = schema.model_validate(arguments)
    if name == "applicable_rules":
        return applicable_rules(db, user, body, store=store)
    if name == "find_files":
        return find_files(store, db, user, body)
    if name == "list_files":
        return directory(store, db, user, body)
    if name == "get_original_file":
        asset = authorize_asset(db, user, body.asset_id)
        req.state.audit.update(asset)
        return project(store, db, user, asset)
    if name == "read":
        result = read(store, db, user, body)
        req.state.audit.update(result["citation"])
        return result
    return search(store, db, user, body, name)


def register_mcp(app, store):
    @app.post("/mcp")
    def rpc(req: Request, body: dict):
        identifier = body.get("id")
        if type(identifier) not in (int, str):
            identifier = None
        envelope = {"jsonrpc": "2.0", "id": identifier}

        def fail(code, message):
            req.state.result = 400
            return {**envelope, "error": {"code": code, "message": message}}

        params = body.get("params", {})
        method = body.get("method")
        if body.get("jsonrpc") != "2.0" or not isinstance(method, str) or not isinstance(params, dict):
            return fail(-32600, "Invalid Request")
        if method.startswith("notifications/") and "id" not in body:
            return Response(status_code=202)
        if identifier is None:
            return fail(-32600, "Expected a request ID")
        user = req.state.identity
        if method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": requested if requested in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "m5stack-knowledge-base", "version": "0.1.0"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "description": desc,
                        "inputSchema": schema.model_json_schema(),
                        "annotations": {"readOnlyHint": True, "openWorldHint": False},
                    }
                    for name, (scope, schema, desc) in TOOLS.items()
                    if user.allowed(scope)
                    and (name != "applicable_rules" or "rules" in user.allowed(scope))
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
                return fail(-32602, "Invalid tool name or arguments")
            req.state.operation = "mcp." + name
            req.state.audit["query_hash"] = digest(canonical(args))
            error = False
            try:
                with store.connect() as db:
                    data = invoke(store, db, user, name, args, req)
            except (ValueError, HTTPException) as exc:
                status = exc.status_code if isinstance(exc, HTTPException) else 400
                data = {
                    "status": status,
                    "detail": exc.detail if isinstance(exc, HTTPException) else "Invalid arguments",
                }
                error = True
                req.state.result = status
            result = {
                "content": [{"type": "text", "text": canonical(data)}],
                "structuredContent": data,
                "isError": error,
            }
        else:
            return fail(-32601, "Method not found")
        return {**envelope, "result": result}
