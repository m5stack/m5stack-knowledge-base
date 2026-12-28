"""Small first pages for Agent tools. Keep HTTP and explicit full responses unchanged."""

from __future__ import annotations

from .db import canonical

PAGED = {"search", "facts", "list_files", "find_files"}
SUPPORTED = PAGED | {"read", "get_original_file", "docs_center"}
ROWS = 3
CHARS = 1600
BUDGET = 8000


def advertise(tools):
    for tool in tools:
        if tool["name"] not in SUPPORTED:
            continue
        schema = tool["inputSchema"]
        props = schema["properties"]
        props["detail"] = {
            "type": "string",
            "enum": ["compact", "full"],
            "description": "Default compact. Repeat with full for complete fields and original defaults.",
        }
        if "limit" in props:
            props["limit"]["default"] = CHARS if tool["name"] == "read" else ROWS
        for key, definition in schema.get("$defs", {}).items():
            if key in {"FileQuery", "TextRequest"}:
                definition["properties"]["limit"]["default"] = CHARS if key == "TextRequest" else ROWS


def first_page(name, args):
    # Apply the limit before ranking/paging. File cursors bind the exact page size.
    if name == "read":
        return {"limit": CHARS, **args}
    if name == "search" and isinstance(args.get("read"), dict):
        return {**args, "read": {"limit": CHARS, **args["read"]}}
    if name in PAGED and args.get("mode") != "catalog":
        return {"limit": ROWS, **args}
    return args


def _row(row):
    # Keep every warning, scope, value, condition, revision and excerpt. Files
    # retain their download digest. Diagnostics are available on explicit full.
    result = {
        k: v
        for k, v in row.items()
        if v is not None and k not in {"scores", "score", "title_source", "created_at", "doc_key"}
    }
    if "citation" in row and isinstance(row["citation"], dict):
        omitted = {"links", "parser_version"}
        if row["citation"].get("collection") not in {"schematics", "schematic-desc"}:
            omitted.add("sha256")
        result["citation"] = {k: v for k, v in row["citation"].items() if k not in omitted}
    return result


def _page(data):
    result = dict(data)
    if "results" in data:
        result["results"] = [_row(row) for row in data["results"]]
        if data.get("next_cursor") or (
            "next_cursor" not in data and (data.get("total") or 0) > len(data["results"])
        ):
            result["has_more"] = True
    return result


def compact(name, data):
    if name not in PAGED or "read" in data or "catalog" in data:
        return data
    result = _page(data)
    if "files" in data:
        result["files"] = _page(data["files"])
    # Keep the best context and all the evidence pins before sacrificing rows.
    size = len(canonical(result))
    for row in reversed(result.get("results", [])):
        if size <= BUDGET:
            break
        if "context" in row:
            size -= len(canonical(row.pop("context")))
            row["context_omitted"] = True
            result["truncated"] = True
    # A large row can hold a complete table or linked evidence. Never slice
    # JSON, table cells, caveats or excerpts. Let the caller ask for those rows.
    if size > BUDGET or len(canonical(result)) > BUDGET:
        result = {
            k: v for k, v in data.items() if k in {"outcome", "total", "degraded", "review_required"}
        }
        result.update(results=[], truncated=True, has_more=True, detail_required=True)
        if "files" in data:
            files = data["files"]
            result["files"] = {
                "outcome": files["outcome"],
                "total": files.get("total"),
                "results": [],
                "truncated": True,
            }
        result["hint"] = (
            "Evidence omitted. Do not infer an answer. Retry with a smaller limit or detail=full."
        )
    else:
        result["detail"] = "compact"
    return result
