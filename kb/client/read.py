"""Read cited lines from 'kb query' or a file's source from 'kb find'."""

import json
import os
import sys
from pathlib import Path

import httpx

from . import handbook
from .fetch_original import (
    ID,
    SHA,
    Failure,
    Parser,
    checked,
    citation_source,
    client,
    configuration_error,
    dimension_fields,
    distribution,
    drawing_primary,
    guard_output,
    guide_fields,
    lan_option,
    metadata,
    protocol_origin,
    shared_sources,
    verify_reader,
)


def from_query(index, *, file=False, sku=None):
    """Read an explicitly selected result from an unambiguous branch."""
    if index < 1 or index > 100 or sys.stdin.isatty():
        raise ValueError
    payload = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
    if len(payload) > 4 * 1024 * 1024:
        raise ValueError
    raw = json.loads(payload)
    data = raw.get("files", raw) if file else raw["content"]
    if (
        data["outcome"] != "found"
        or data.get("degraded")
        or not isinstance(data["results"], list)
        or type(data["total"]) is not int
        or not index <= len(data["results"]) <= data["total"]
    ):
        raise ValueError
    row = data["results"][index - 1]
    target = None
    selection = None
    primary = False
    if file:
        target = row["asset_id"]
        if not ID.fullmatch(target):
            raise ValueError
        sources = shared_sources(row, summary=True)
        if sku is not None and "protocol_origin" in row:
            selection = protocol_origin(row, summary=True)
            if selection["sku"].casefold() != sku.casefold():
                raise ValueError
            cite = selection["citation"]
            selection["via"] = citation_source(row["source_citation"])
        elif sku is not None:
            (selection,) = [s for s in sources if s["sku"].casefold() == sku.casefold()]
            cite = selection["citation"]
        else:
            cite = citation_source(row["source_citation"])
            if sources:
                # Shared manuals still require an explicit SKU. A validated
                # base drawing can have one direct owner and several hosts.
                (selection,) = [s for s in sources if s["citation"] == cite]
                primary = len(sources) > 1
    else:
        cite = row["citation"]
    if type(cite["line_start"]) is not int or type(cite["revision"]) is not int:
        raise ValueError
    if not ID.fullmatch(cite["asset_id"]) or not ID.fullmatch(cite["doc_id"]):
        raise ValueError
    return cite, target, selection, primary


def parse(argv):
    parser = Parser(description=__doc__, allow_abbrev=False, prog="kb read")
    lan_option(parser)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument(
        "--from-query",
        type=int,
        metavar="N",
        help="Read citation N (1-based) from a successful kb query on stdin",
    )
    inputs.add_argument(
        "--from-file",
        type=int,
        metavar="N",
        help="Read the source line behind file N from kb find or kb query --files on stdin",
    )
    parser.add_argument(
        "--source-sku",
        help="Read the selected product's source for a shared file or protocol attachment with --from-file",
    )
    parser.add_argument("--doc-id")
    parser.add_argument("--revision", type=int)
    parser.add_argument("--asset-id", help="Also pin the asset from the citation")
    position = parser.add_mutually_exclusive_group()
    position.add_argument("--line", type=int, help="Start at a one-based citation line")
    parser.add_argument(
        "--page", type=int, help="One physical PDF page (1-based), with optional continuation offset"
    )
    position.add_argument("--offset", type=int, help="Zero-based character offset")
    parser.add_argument("--before", type=int, default=0, help="Preceding context lines, 0 to 20")
    parser.add_argument("--limit", type=int, default=4000, help="Return at most 16000 characters")
    parser.add_argument("--mcp", action="store_true", help="Use the read tool")
    parser.add_argument(
        "--page-image", type=Path, help="Also verify and save the cited PDF page as a new .webp file"
    )
    args = parser.parse_args(argv)
    index = vars(args).pop("from_query")
    file_index = vars(args).pop("from_file")
    sku = vars(args).pop("source_sku")
    if sku is not None and (file_index is None or not sku.strip()):
        parser.error("Expected --from-file and a complete source SKU")
    if file_index is not None:
        index = file_index
    if index is not None:
        if any(
            x is not None
            for x in (args.doc_id, args.revision, args.asset_id, args.line, args.offset, args.page)
        ):
            parser.error("Do not override a citation")
        try:
            cite, target, selection, primary = from_query(index, file=file_index is not None, sku=sku)
            args.doc_id, args.asset_id = cite["doc_id"], cite["asset_id"]
            args.revision, args.line = cite["revision"], cite["line_start"]
            if cite.get("collection") == handbook.COLLECTION:
                args.handbook_pin = handbook.pin(guide_fields(cite))
            if args.page_image is not None:
                if (
                    file_index is not None
                    or type(cite.get("page")) is not int
                    or not SHA.fullmatch(cite.get("sha256") or "")
                    or not isinstance(cite.get("collection"), str)
                    or not cite["collection"]
                ):
                    raise ValueError
                args.page_pin = (cite["sha256"], cite["collection"])
                args.page, args.line = cite["page"], None
            if target:
                args.source = (target, cite, selection, primary)
        except (TypeError, ValueError, LookupError, OSError, AttributeError, RecursionError, Failure):
            parser.error("Expected an unambiguous query result")
    if args.offset is None:
        args.offset = 0
    if args.page_image is not None and (
        not args.asset_id or args.page is None or args.page_image.suffix.lower() != ".webp"
    ):
        parser.error("Use --from-query with a cited PDF page or pin the asset and --page")
    if (
        not args.doc_id
        or not ID.fullmatch(args.doc_id)
        or args.revision is None
        or (args.asset_id is not None and not ID.fullmatch(args.asset_id))
        or not 1 <= args.revision <= 2**63 - 1
        or not 1 <= args.limit <= 16000
        or not 0 <= args.offset <= 16777216
        or (args.line is not None and not 1 <= args.line <= 16777216)
        or (args.page is not None and (not 1 <= args.page <= 8192 or args.line is not None))
        or not 0 <= args.before <= 20
        or (args.before and not args.line)
    ):
        parser.error("Invalid citation or text range")
    return args


def _via_protocol(http, mcp, record, selection):
    """Recheck both independent bindings before following a nested product line."""
    via = selection["via"]
    if (
        record.get("collection") not in {"product-pdfs", "product-images"}
        or record.get("evidence_collection") != "product-protocols"
        or not record.get("source_citation")
        or citation_source(record["source_citation"]) != via
    ):
        return False
    parent = metadata(http, mcp, "get_original_file", {"asset_id": via["asset_id"]})
    if parent.get("collection") != "product-protocols" or any(
        parent.get(k) != via[k] for k in ("asset_id", "revision", "sha256", "doc_id")
    ):
        return False
    expected = {k: selection[k] for k in ("product", "sku", "citation")}
    if sources := shared_sources(parent):
        return expected in sources
    return (
        all(parent.get(k) == expected[k] for k in ("sku", "product"))
        and bool(parent.get("source_citation"))
        and parent["source_citation"].get("collection") == "products-docs"
        and citation_source(parent["source_citation"]) == expected["citation"]
    )


def request(http, args):
    image = getattr(args, "page_image", None)
    if image is not None and os.path.lexists(image):
        raise Failure("output_exists")
    body = {
        k: v
        for k, v in vars(args).items()
        if v is not None
        and k not in ("mcp", "source", "lan_readonly", "page_image", "page_pin", "handbook_pin")
    }
    source = getattr(args, "source", None)
    if source:
        # The file and the product page have independent permissions and
        # lifetimes. A newer source must not inherit a stale line number.
        target, pinned, selection, primary = source
        record = metadata(http, args.mcp, "get_original_file", {"asset_id": target})
        if selection and "via" in selection:
            live = _via_protocol(http, args.mcp, record, selection)
        elif selection is not None:
            live = selection in shared_sources(record)
            if primary:
                live = live and drawing_primary(record) == selection
        else:
            live = (
                bool(record.get("source_citation"))
                and citation_source(record["source_citation"]) == pinned
            )
        if record.get("asset_id") != target or not live:
            raise Failure("source_changed_or_unavailable")
    if args.mcp:
        data = metadata(http, True, "read", body)
    else:
        path = f"/api/v1/docs/{args.doc_id}/revisions/{args.revision}/text"
        data = checked(
            http.get(path, params={k: v for k, v in body.items() if k not in {"doc_id", "revision"}})
        ).json()
    text, cite = data["text"], data["citation"]
    pin = getattr(args, "page_pin", None)
    if pin and pin != (cite.get("sha256"), cite.get("collection")):
        raise Failure("identity_mismatch")
    start, end = cite["line_start"], cite["line_end"]
    offset, total, following = data["offset"], data["total"], data["next_offset"]
    page = getattr(args, "page", None)
    boundary = data.get("page_end_offset") if page else total
    if (
        not isinstance(text, str)
        or len(text) > args.limit
        or not all(type(x) is int for x in (start, end, offset, total, cite["revision"]))
        or not 0 <= offset <= total
        or type(boundary) is not int
        or not offset <= boundary <= total
        or (page is not None and (cite.get("page") != page or cite.get("page_end") != page))
        or len(text) != min(boundary - offset, args.limit)
        or not 1 <= start <= end
        or end != start + text[:-1].count("\n")
        or cite["doc_id"] != args.doc_id
        or cite["revision"] != args.revision
        or not ID.fullmatch(cite["asset_id"])
        or (args.asset_id and args.asset_id != cite["asset_id"])
        or (source and cite.get("sha256") != pinned["sha256"])
        or (args.line is not None and not max(1, args.line - args.before) <= start <= args.line <= end)
        or (args.line is None and (not page or args.offset) and offset != args.offset)
        or following != (offset + len(text) if offset + len(text) < boundary else None)
        or (following is not None and type(following) is not int)
    ):
        raise Failure("invalid_response")
    fields = (
        "collection",
        "doc_id",
        "asset_id",
        "revision",
        "line_start",
        "line_end",
        "page",
        "page_end",
        "pages",
        "extraction",
    )
    result = {
        "text": text,
        "citation": {k: cite[k] for k in fields if k in cite}
        | guide_fields(cite)
        | distribution(cite)
        | dimension_fields(cite, citation=True),
        "offset": offset,
        "next_offset": following,
        "total": total,
    }
    if hasattr(args, "handbook_pin") and handbook.pin(result["citation"]) != args.handbook_pin:
        raise Failure("identity_mismatch")
    if source:
        result["source_for"] = target
        if selection:
            result["source_sku"] = selection["sku"]
            result["source_product"] = selection["product"]
    guard_output(http, result)
    if image is not None:
        from .preview import read_image

        result["page_image"] = read_image(http, args.mcp, cite, image)
        result["citation"]["sha256"] = result["page_image"]["original_sha256"]
    return result


def main(argv=None):
    args = parse(argv)
    try:
        http = client(lan_readonly=True) if args.lan_readonly else client()
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        return configuration_error(args.lan_readonly)
    try:
        with http:
            if args.lan_readonly:
                verify_reader(http)
            result = request(http, args)
    except Failure as exc:
        error = exc.report
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, OSError):
        error = {"error": "transport_error"}
    except (ValueError, LookupError, TypeError, AttributeError):
        error = {"error": "invalid_response"}
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(error), file=sys.stderr)
    return 1
