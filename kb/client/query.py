"""Look up cited evidence and, optionally, independent file candidates.

Set BASE_URL and optionally KB_CA_FILE. Use KB_TOKEN_FILE or explicitly
choose --lan-readonly for published LAN sources. See docs/QUERY.md.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys

import httpx

from .. import parsers
from . import handbook
from .fetch_original import (
    ID,
    SHA,
    Failure,
    Parser,
    checked,
    client,
    configuration_error,
    dimension_fields,
    distribution,
    file_results,
    find,
    guard_output,
    guide_fields,
    lan_option,
    metadata,
    page_limit,
    schematic_editions,
    verify_reader,
)


def filters(text):
    values = json.loads(text)
    if not isinstance(values, dict):
        raise argparse.ArgumentTypeError("Expected a JSON object")
    return values


def parse(argv):
    parser = Parser(description=__doc__, allow_abbrev=False, prog="kb query")
    lan_option(parser)
    parser.add_argument(
        "question", nargs="?", default="", help="Question, optional with handbook filters"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--facts", action="store_true", help="Request structured facts")
    mode.add_argument("--related", action="store_true", help="Review passages from one product page")
    parser.add_argument("--mcp", action="store_true", help="Use MCP tools for both queries")
    parser.add_argument(
        "--retrieval",
        choices=("auto", "local", "semantic"),
        help="Select a search strategy. Use local to prevent model requests.",
    )
    parser.add_argument("--collection", action="append", help="Content collection, repeatable")
    parser.add_argument("--filters", type=filters, default={}, metavar="JSON")
    parser.add_argument("--criteria", action="store_true", help="Only embedded handbook test criteria")
    parser.add_argument(
        "--criteria-status",
        choices=handbook.STATUSES,
        help="Filter by category review status. No individual test result is implied.",
    )
    priority = parser.add_mutually_exclusive_group()
    priority.add_argument(
        "--important", action="store_true", default=None, help="Only high-priority test criteria"
    )
    priority.add_argument(
        "--no-important", action="store_false", dest="important", help="Only other test criteria"
    )
    parser.add_argument("--files", metavar="QUESTION", help="Separate file question, no download")
    parser.add_argument("--file-collection", action="append", help="File collection, repeatable")
    parser.add_argument("--file-filters", type=filters, metavar="JSON")
    parser.add_argument(
        "--limit", type=page_limit, default=5, help="Results per branch, 1–100 (default 5)"
    )
    args = parser.parse_args(argv)
    criteria = {"status": args.criteria_status, "important": args.important}
    criteria = {k: v for k, v in criteria.items() if v is not None}
    args.criteria = criteria if args.criteria or criteria else None
    browse = (
        args.collection == [handbook.COLLECTION] and args.filters and not (args.facts or args.related)
    )
    if (
        (not args.question.strip() and args.criteria is None and not browse)
        or (args.files is not None and not args.files.strip())
        or (args.files is None and (args.file_collection or args.file_filters is not None))
    ):
        parser.error("Invalid question, limit or filters")
    if args.criteria is not None:
        if args.facts or args.related or args.collection not in (None, [handbook.COLLECTION]):
            parser.error("Criteria require the embedded handbook")
        args.collection = [handbook.COLLECTION]
    return args


def strings(row, fields):
    values = {k: row[k] for k in fields if row.get(k) is not None}
    if not all(isinstance(v, str) for v in values.values()):
        raise Failure("invalid_response")
    return values


def numeric(value, minimum=0, maximum=1):
    if type(value) not in (float, int) or not minimum <= value <= maximum or not math.isfinite(value):
        raise Failure("invalid_response")
    return value


def explanation(row):
    details = strings(row, ("title", "matched_title", "table_header"))
    if "reference_match" in row:
        if row["reference_match"] not in ("catalog", "passage", "candidate"):
            raise Failure("invalid_response")
        details["reference_match"] = row["reference_match"]
    if "title_source" in row:
        raw = row["title_source"]
        source = strings(raw, ("document", "section", "field", "source"))
        for key in ("document_line", "section_line"):
            if key in raw:
                if type(raw[key]) is not int or raw[key] < 1:
                    raise Failure("invalid_response")
                source[key] = raw[key]
        if not source.get("document") or not source.get("source"):
            raise Failure("invalid_response")
        details["title_source"] = source
    if "scores" in row:
        raw = row["scores"]
        if not isinstance(raw, dict):
            raise Failure("invalid_response")
        values = {}
        for key in ("title", "content", "title_cosine", "jev", "rrf", "bm25_title", "bm25_content"):
            if key in raw:
                values[key] = numeric(
                    raw[key], -1 if key == "title_cosine" else 0, 1e9 if key.startswith("bm25_") else 1
                )
        details["scores"] = values
    return details


def routing(raw):
    details = strings(raw, ("requested", "route", "reason"))
    if (
        details["requested"] not in {"auto", "local", "semantic"}
        or details["route"] not in {"local", "hybrid", "fallback"}
        or not re.fullmatch("[a-z_]{1,48}", details["reason"])
    ):
        raise Failure("invalid_response")
    for key in ("embedding", "judge"):
        if type(raw.get(key)) is not bool:
            raise Failure("invalid_response")
        details[key] = raw[key]
    if "forced_local" in raw:
        if raw["forced_local"] != "lookup_prefix":
            raise Failure("invalid_response")
        details["forced_local"] = raw["forced_local"]
    if (details["requested"] == "local" or "forced_local" in details) and (
        details["route"] != "local" or details["embedding"] or details["judge"]
    ):
        raise Failure("invalid_response")
    if "candidates" in raw:
        if type(raw["candidates"]) is not int:
            raise Failure("invalid_response")
        details["candidates"] = numeric(raw["candidates"], 0, 100)
    if "support" in raw:
        details["support"] = numeric(raw["support"])
    return details


def _protocol_cell(row, location):
    """Reject an answer if its selected field is not in the cited row."""
    raw = row["table_cell"]
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("selector"), dict)
        or row["type"] != "passage"
        or location["collection"] != "product-protocols"
        or location["line_start"] != location["line_end"]
        or "header_line" not in location
        or not isinstance(row.get("table_header"), str)
    ):
        raise Failure("invalid_response")
    headers = parsers._cells(row["table_header"])
    cells = parsers._cells(row["snippet"])
    if len(headers) != len(cells) or len(headers) < 2:
        raise Failure("invalid_response")

    def checked(item, column):
        if type(column) is not int or not 1 <= column <= len(cells):
            raise Failure("invalid_response")
        pair = {"header": headers[column - 1], "value": cells[column - 1]}
        if not all(pair.values()) or pair != strings(item, ("header", "value")):
            raise Failure("invalid_response")
        return pair

    target = checked(raw, location.get("column"))
    selector = raw["selector"]
    k = selector.get("column")
    return {**target, "selector": {**checked(selector, k), "column": k}}


def _drawing_references(cite):
    """Keep the exact digest and authorized file pin. Never relay arbitrary links."""
    rows = cite["drawing_references"]
    if not schematic_editions(cite) or not isinstance(rows, list) or not rows:
        raise Failure("invalid_response")
    refs = []
    for row in rows:
        if not isinstance(row, dict):
            raise Failure("invalid_response")
        ref = strings(row, ("role", "sha256"))
        page = row.get("page")
        if (
            ref.get("role") not in {"pdf", "image"}
            or not SHA.fullmatch(ref.get("sha256", ""))
            or type(page) is not int
            or page < 1
            or ref["role"] == "image"
            and page != 1
        ):
            raise Failure("invalid_response")
        ref["page"] = page
        if set(row) != set(ref):
            pin = strings(row, ("collection", "asset_id", "filename"))
            name = pin.get("filename", "")
            asset = pin.get("asset_id", "")
            limits = distribution(row)
            if (
                pin.get("collection") != ("schematics" if ref["role"] == "pdf" else "product-images")
                or not name
                or not name.isprintable()
                or "/" in name
                or "\\" in name
                or not ID.fullmatch(asset)
                or type(row.get("revision")) is not int
                or row["revision"] < 1
                or row.get("links") != {"original": f"/api/v1/files/{asset}/original"}
                or limits
                and limits != distribution(cite)
            ):
                raise Failure("invalid_response")
            ref.update(pin, revision=row["revision"], **limits)
        refs.append(ref)
    return refs


def _pin_connections(row, cite):
    pins = row["pin_connections"]
    if not cite.get("refdes") or not isinstance(pins, list) or not pins:
        raise Failure("invalid_response")
    result = []
    for pin in pins:
        if not isinstance(pin, dict) or type(pin.get("pin")) is not int or pin["pin"] < 1:
            raise Failure("invalid_response")
        fields = strings(pin, ("value", "name"))
        if not fields.get("value") or any(
            f"`pin{pin['pin']}{'_name' if k == 'name' else ''}={v}`" not in row["snippet"]
            for k, v in fields.items()
        ):
            raise Failure("invalid_response")
        result.append({"pin": pin["pin"], **fields})
    return result


def evidence(row):
    """Only return a fact or excerpt with a revision-bound location."""
    item = strings(row, ("type", "product", "sku", "hardware_version", "version"))
    if item["type"] == "fact":
        # One printed field can contain different properties, e.g. the
        # standby and operating currents listed together under "power".
        item.update(
            strings(
                row,
                ("attribute", "value", "unit", "condition", "matched_condition", "key", "matched_key"),
            )
        )
        if not item.get("attribute") or not item.get("value"):
            raise Failure("invalid_response")
        if any(not item[k].strip() for k in ("key", "matched_key") if k in item):
            raise Failure("invalid_response")
        if "matched_condition" in item and (
            not item["matched_condition"].strip() or item["matched_condition"] not in item["value"]
        ):
            raise Failure("invalid_response")
    elif item["type"] == "passage":
        item.update(strings(row, ("heading", "snippet")))
        if not item.get("snippet"):
            raise Failure("invalid_response")
    else:
        raise Failure("invalid_response")
    # One printed value can also contain a lead for a second measurement.
    if "review_required" in row:
        if type(row["review_required"]) is not bool:
            raise Failure("invalid_response")
        item["review_required"] = row["review_required"]
    cite = row["citation"]
    location = strings(cite, ("collection", "doc_id", "asset_id", "refdes"))
    location.update(guide_fields(cite), **distribution(cite), **dimension_fields(cite, citation=True))
    location.update(schematic_editions(cite))
    if "drawing_references" in cite:
        if item["type"] != "passage" or not item.get("review_required"):
            raise Failure("invalid_response")
        location["drawing_references"] = _drawing_references(cite)
        if "pin_connections" in row:
            item["pin_connections"] = _pin_connections(row, cite)
        location.update(strings(cite, ("edition_notice",)))
        if "lifecycle_notice" in cite or cite.get("is_current") is False:
            if cite.get("lifecycle_notice") != "EOL" or cite.get("is_current") is not False:
                raise Failure("invalid_response")
            location.update(is_current=False, lifecycle_notice="EOL")
        item.update(strings(row, ("evidence_scope", "assembly_notice", "confidence")))
    if not location["collection"] or not all(ID.fullmatch(location[k]) for k in ("doc_id", "asset_id")):
        raise Failure("invalid_response")
    for key in ("revision", "line_start", "line_end", "column", "header_line", "page"):
        if key in {"column", "header_line", "page"} and cite.get(key) is None:
            continue
        if type(cite[key]) is not int or cite[key] < 1:
            raise Failure("invalid_response")
        location[key] = cite[key]
    if location["line_start"] > location["line_end"]:
        raise Failure("invalid_response")
    if "handbook" in location:
        details = location["handbook"]
        if "score" in row:
            item["score"] = numeric(row["score"], maximum=1e9)
        if item["type"] != "passage" or (
            location["role"] == "test"
            and (
                "test_id" not in details
                or location["line_end"] != location["line_start"] + 2 + int(details["important"])
            )
        ):
            raise Failure("invalid_response")
    if ("page" in location or "drawing_references" in location) and "sha256" in cite:
        if not isinstance(cite["sha256"], str) or not SHA.fullmatch(cite["sha256"]):
            raise Failure("invalid_response")
        location["sha256"] = cite["sha256"]
    if "header_line" in location and location["header_line"] >= location["line_start"]:
        raise Failure("invalid_response")
    if location["collection"] == "product-languages":
        if "table_notice" in row:
            if row["table_notice"] != "verify_columns" or "table_header" in row:
                raise Failure("invalid_response")
            item["table_notice"] = "verify_columns"
        if ("table_skus" in row) != ("sku_line" in cite) or ("table_header" in row) != (
            "header_line" in location
        ):
            raise Failure("invalid_response")
        if "header_line" in location and (
            location["header_line"] + 2 > location["line_start"]
            or location["line_start"] != location["line_end"]
            or not parsers.reference_shape(
                row["table_header"], row.get("snippet"), row.get("table_skus")
            )
        ):
            raise Failure("invalid_response")
        if "sku_line" in cite:
            line = cite["sku_line"]
            if (
                type(line) is not int
                or location.get("header_line") != line - 2
                or line >= location["line_start"]
                or not isinstance(row["table_skus"], str)
            ):
                raise Failure("invalid_response")
            item["table_skus"] = row["table_skus"]
            location["sku_line"] = line
    if "table_cell" in row:
        item["table_cell"] = _protocol_cell(row, location)
    if "pdf_block" in row:
        block = row["pdf_block"]
        if (
            not isinstance(block, dict)
            or "page" not in location
            or item["type"] != "passage"
            or block.get("kind") not in ("paragraph", "table", "code", "figure")
            or any(type(block.get(k)) is not int for k in ("line_start", "line_end"))
            or not 1 <= block["line_start"] <= block["line_end"]
            or block["line_end"] < location["line_start"]
            or block["line_start"] > location["line_end"]
            or any(
                not isinstance(block.get(k, ""), str) or len(block.get(k, "")) > 150
                for k in ("heading", "header")
            )
        ):
            raise Failure("invalid_response")
        item["pdf_block"] = {
            k: block[k] for k in ("line_start", "line_end", "kind", "heading", "header") if k in block
        }
    if row.get("match_scope") == "pdf_visual" or "visual_match" in row:
        label = row.get("visual_match")
        if (
            row.get("match_scope") != "pdf_visual"
            or not isinstance(label, str)
            or not 0 < len(label) <= 256
            or not label.isprintable()
            or item["type"] != "passage"
            or not item.get("review_required")
            or "page" not in location
            or cite.get("extraction") != "ocr"
        ):
            raise Failure("invalid_response")
        item.update(match_scope="pdf_visual", visual_match=label)
    elif row.get("match_scope") == "pdf_variant" or "matched_text" in row:
        printed = row.get("matched_text")
        if (
            row.get("match_scope") != "pdf_variant"
            or not isinstance(printed, str)
            or not 0 < len(printed) <= 256
            or not printed.isprintable()
            or item["type"] != "passage"
            or not item.get("review_required")
            or "page" not in location
            or printed not in " ".join(row["snippet"].split())
        ):
            raise Failure("invalid_response")
        item.update(match_scope="pdf_variant", matched_text=printed)
    elif "match_scope" in row:
        scoped = strings(row, ("match_scope", "selected_sku", "requested_sku"))
        scope = scoped.get("match_scope")
        if location["collection"] != "products-docs" or scope not in {"product_page", "sku"}:
            raise Failure("invalid_response")
        if scope == "product_page" and not item.get("review_required"):
            raise Failure("invalid_response")
        for field in ("matched_skus", "page_skus"):
            if field in row:
                codes = string_list(row[field])
                if not codes or len(set(codes)) != len(codes) or any(not k.strip() for k in codes):
                    raise Failure("invalid_response")
                scoped[field] = codes
        if scope == "sku" and not scoped.get("matched_skus"):
            raise Failure("invalid_response")
        if "selected_sku" in scoped and (
            scope != "sku" or scoped["matched_skus"] != [scoped["selected_sku"]]
        ):
            raise Failure("invalid_response")
        if "page_header_line" in row:
            header = row["page_header_line"]
            if type(header) is not int or not 1 <= header < location["line_start"]:
                raise Failure("invalid_response")
            scoped["page_header_line"] = header
        if "source_lines" in row:
            lines = row["source_lines"]
            if (
                not isinstance(lines, list)
                or not lines
                or any(type(n) is not int for n in lines)
                or lines != sorted(set(lines))
                or lines[0] != location["line_start"]
                or lines[-1] != location["line_end"]
            ):
                raise Failure("invalid_response")
            scoped["source_lines"] = lines
        item.update(scoped)
    item["citation"] = location
    item.update(explanation(row))
    return item


def string_list(items):
    if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
        raise Failure("invalid_response")
    return items


def topic_examples(card):
    """Keep file pins separate from the method citation. Never copy links from responses."""
    if not isinstance(card, dict) or card.get("scope") != "topic_only":
        raise Failure("invalid_response")
    source, rows = card.get("source"), card.get("items")
    if not isinstance(source, dict) or not isinstance(rows, list) or not 1 <= len(rows) <= 4:
        raise Failure("invalid_response")
    origin = strings(source, ("commit", "sha256"))
    if not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", origin.get("commit", "")) or not SHA.fullmatch(
        origin.get("sha256", "")
    ):
        raise Failure("invalid_response")
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise Failure("invalid_response")
        item = strings(row, ("asset_id", "doc_id", "source_rev", "filename", "sha256"))
        if (
            row.get("collection") != "uiflow2-docs"
            or row.get("role") != "example"
            or row.get("availability") != "available"
            or row.get("source_review")
            or row.get("distribution_notice")
            or not all(ID.fullmatch(item.get(k, "")) for k in ("asset_id", "doc_id"))
            or item["asset_id"] in seen
            or not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", item.get("source_rev", ""))
            or not re.fullmatch(r"[\w.+-]+\.(?:py|m5f2)", item.get("filename", ""), re.ASCII)
            or not SHA.fullmatch(item.get("sha256", ""))
        ):
            raise Failure("invalid_response")
        seen.add(item["asset_id"])
        for name in ("revision", "size_bytes", "rst_line"):
            if type(row.get(name)) is not int or row[name] < 1:
                raise Failure("invalid_response")
            item[name] = row[name]
        items.append(dict(item, collection="uiflow2-docs", role="example", availability="available"))
    return {"scope": "topic_only", "source": origin, "items": items}


def _protocol_review(result, body, mode):
    review = body["protocol_review"]
    outcomes = {
        "context": {"found", "ambiguous"},
        "channel_order": {"conflict"},
        "response_field": {"conflict"},
        "access_sequence": {"conflict"},
        "parameter_interval": {"conflict"},
        "parameter_code": {"conflict"},
        "column_length": {"conflict"},
        "release_condition": {"conflict"},
        "value_mapping": {"insufficient_evidence"},
        "return_code": {"insufficient_evidence"},
        "firmware_scope": {"insufficient_evidence"},
        "reserved_address": {"insufficient_evidence"},
        "readback": {"insufficient_evidence"},
        "device_behavior": {"insufficient_evidence"},
    }
    route = result.get("retrieval", {})
    if (
        mode != "search"
        or route.get("reason") != "product_protocol"
        or route.get("route") != "local"
        or route.get("embedding")
        or route.get("judge")
        or not isinstance(review, str)
        or result["outcome"] not in outcomes.get(review, ())
        or not result["results"]
        or any(
            row["type"] != "passage"
            or row["citation"]["collection"] != "product-protocols"
            or row.get("review_required") is not True
            or "table_cell" in row
            for row in result["results"]
        )
    ):
        raise Failure("invalid_response")
    result["protocol_review"] = review
    if result["outcome"] != "found":
        result.update(strings(body, ("clarification",)))
        if not result.get("clarification", "").strip():
            raise Failure("invalid_response")


def content(http, args):
    mode = "facts" if args.facts else "search"
    query = {"q": args.question, "filters": args.filters, "limit": args.limit}
    if args.retrieval:
        query["retrieval"] = args.retrieval
    if args.related:
        query["related"] = True
    if args.files and mode == "search":
        # The caller explicitly chose two independently authorized operations.
        query["mode"] = "search"
    if args.collection:
        query["collections"] = args.collection
    if args.criteria is not None:
        query["criteria"] = args.criteria
    if args.mcp:
        body = metadata(http, True, mode, query)
    else:
        body = checked(http.post("/api/v1/" + mode, json=query)).json()
    if (
        body["outcome"] not in {"found", "not_found", "insufficient_evidence", "conflict", "ambiguous"}
        or type(body["total"]) is not int
        or not isinstance(body["results"], list)
        or body["total"] < len(body["results"])
        or (body["outcome"] in {"found", "conflict"} and not body["results"] and "files" not in body)
    ):
        raise Failure("invalid_response")
    result = {
        "outcome": body["outcome"],
        "total": body["total"],
        "results": [evidence(row) for row in body["results"]],
    }
    for i, row in enumerate(body["results"]):
        if "topic_examples" in row:
            if (
                i
                or body["outcome"] != "found"
                or "files" in body
                or row["type"] != "passage"
                or row["citation"]["collection"] != "uiflow2-docs"
                or mode != "search"
                or args.related
            ):
                raise Failure("invalid_response")
            result["results"][i]["topic_examples"] = topic_examples(row["topic_examples"])
    if "files" in body:
        returned = file_results(body["files"])
        returned.pop("next_cursor", None)
        if len(returned["results"]) > args.limit:
            raise Failure("invalid_response")
        if returned["total"] > len(returned["results"]):
            returned["truncated"] = True
        result["files"] = returned
    if "retrieval" in body:
        result["retrieval"] = routing(body["retrieval"])
        if args.retrieval and result["retrieval"]["requested"] != args.retrieval:
            raise Failure("invalid_response")
    route = result.get("retrieval", {})
    if "protocol_review" in body:
        _protocol_review(result, body, mode)
    if route.get("reason") == "handbook":
        if route["route"] != "local" or route["embedding"] or route["judge"] or "files" in body:
            raise Failure("invalid_response")
        for row in result["results"]:
            info = row["citation"].get("handbook")
            if (body["outcome"] != "found" or row["citation"].get("review_required")) and not row.get(
                "review_required"
            ):
                raise Failure("invalid_response")
            if not info or (
                args.criteria is not None
                and ("test_id" not in info or any(info[k] != v for k, v in args.criteria.items()))
            ):
                raise Failure("invalid_response")
    elif args.criteria is not None or any("handbook" in r["citation"] for r in result["results"]):
        raise Failure("invalid_response")
    if "identification" in body:
        rows = [evidence(row) for row in body["identification"]]
        if len(rows) != 1 or rows[0].get("review_required") is not True:
            raise Failure("invalid_response")
        result["identification"] = rows
    if args.related:
        if (
            body.get("related") is not True
            or body["outcome"] not in ("found", "not_found", "insufficient_evidence")
            or (body["outcome"] == "found") != bool(body["total"])
            or any(
                row.get("type") != "passage"
                or row.get("review_required") is not True
                or row["citation"]["collection"] != "products-docs"
                or {
                    "value",
                    "attribute",
                    "key",
                    "matched_condition",
                    "matched_key",
                    "matched_keys",
                }.intersection(row)
                for row in body["results"]
            )
            or len({row["citation"]["asset_id"] for row in body["results"]}) > 1
        ):
            raise Failure("invalid_response")
        result["related"] = True
    elif body.get("related"):
        raise Failure("invalid_response")
    if body["outcome"] == "insufficient_evidence" and route.get("reason") in {
        "product_page",
        "handbook",
    }:
        result.update(strings(body, ("clarification",)))
    if body["outcome"] == "ambiguous" and result.get("retrieval", {}).get("reason") != "files":
        result.update(strings(body, ("clarification",)))
        if "candidate_products" in body:
            result["candidate_products"] = string_list(body["candidate_products"])
        if not result.get("clarification", "").strip():
            raise Failure("invalid_response")
    if body.get("degraded"):
        result["degraded"] = True
    for kind in ("coverage", "structured_coverage"):
        coverage = body.get(kind, {})
        if not isinstance(coverage, dict):
            raise Failure("invalid_response")
        missing = {
            k: string_list(coverage[k])
            for k in ("missing_products", "unindexed_products")
            if coverage.get(k)
        }
        attributes = coverage.get("missing_attributes", {})
        if not isinstance(attributes, dict):
            raise Failure("invalid_response")
        if attributes:
            missing["missing_attributes"] = {
                product: string_list(names) for product, names in attributes.items()
            }
        if missing:
            result[kind] = missing
    return result


def files(http, args):
    return find(
        http,
        argparse.Namespace(
            mcp=args.mcp,
            q=args.files,
            collections=args.file_collection,
            filters=args.file_filters or {},
            limit=args.limit,
        ),
    )


def branch(http, args, operation):
    """Failure on either side must not suppress or broaden the other query."""
    try:
        if args.lan_readonly:
            verify_reader(http)
        result = operation(http, args)
        result.pop("next_cursor", None)
        if len(result["results"]) > args.limit:
            raise Failure("invalid_response")
        if len(result["results"]) < result["total"]:
            result["truncated"] = True
        guard_output(http, result)
        return result
    except Failure as exc:
        outcome = "denied" if exc.report.get("status") in {401, 403} else "error"
        return {"outcome": outcome, **exc.report}
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, OSError):
        return {"outcome": "error", "error": "transport_error"}
    except (ValueError, LookupError, TypeError, AttributeError):
        return {"outcome": "error", "error": "invalid_response"}


def main(argv=None):
    args = parse(argv)
    try:
        http = client(lan_readonly=True) if args.lan_readonly else client()
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(args.lan_readonly)
    with http:
        result = {"content": branch(http, args, content)}
        if "files" in result["content"]:
            result["files"] = result["content"].pop("files")
            if result["content"].get("retrieval", {}).get("reason") == "files":
                del result["content"]
        if args.files is not None:
            result["files"] = branch(http, args, files)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any("error" in part for part in result.values()))


if __name__ == "__main__":
    sys.exit(main())
