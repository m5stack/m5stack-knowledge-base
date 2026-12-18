"""Read the exact version and line returned by 'kb query' without fetching a whole document."""

import json
import sys

import httpx

from .fetch_original import ID, Failure, Parser, checked, client, metadata


def from_query(index):
    """Read only an explicitly selected, unambiguous citation from 'kb query'."""
    if index < 1 or index > 100 or sys.stdin.isatty():
        raise ValueError
    payload = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
    if len(payload) > 4 * 1024 * 1024:
        raise ValueError
    data = json.loads(payload)["content"]
    if (
        data["outcome"] != "found"
        or data.get("degraded")
        or not isinstance(data["results"], list)
        or type(data["total"]) is not int
        or not index <= len(data["results"]) <= data["total"]
    ):
        raise ValueError
    cite = data["results"][index - 1]["citation"]
    if type(cite["line_start"]) is not int or type(cite["revision"]) is not int:
        raise ValueError
    if not ID.fullmatch(cite["asset_id"]) or not ID.fullmatch(cite["doc_id"]):
        raise ValueError
    return cite["doc_id"], cite["revision"], cite["asset_id"], cite["line_start"]


def parse(argv):
    parser = Parser(description=__doc__, allow_abbrev=False, prog="kb read")
    parser.add_argument(
        "--from-query",
        type=int,
        metavar="N",
        help="Read citation N (1-based) from a successful kb query on stdin",
    )
    parser.add_argument("--doc-id")
    parser.add_argument("--revision", type=int)
    parser.add_argument("--asset-id", help="Also pin the asset from the citation")
    position = parser.add_mutually_exclusive_group()
    position.add_argument("--line", type=int, help="Start at a one-based citation line")
    position.add_argument("--offset", type=int, help="Zero-based character offset")
    parser.add_argument("--before", type=int, default=0, help="Preceding context lines, 0 to 20")
    parser.add_argument("--limit", type=int, default=4000, help="Return at most 16000 characters")
    parser.add_argument("--mcp", action="store_true", help="Use the read tool")
    args = parser.parse_args(argv)
    index = vars(args).pop("from_query")
    if index is not None:
        if any(
            x is not None for x in (args.doc_id, args.revision, args.asset_id, args.line, args.offset)
        ):
            parser.error("Do not override a citation")
        try:
            args.doc_id, args.revision, args.asset_id, args.line = from_query(index)
        except (TypeError, ValueError, LookupError, OSError, AttributeError, RecursionError):
            parser.error("Expected an unambiguous query result")
    if args.offset is None:
        args.offset = 0
    if (
        not args.doc_id
        or not ID.fullmatch(args.doc_id)
        or args.revision is None
        or (args.asset_id is not None and not ID.fullmatch(args.asset_id))
        or not 1 <= args.revision <= 2**63 - 1
        or not 1 <= args.limit <= 16000
        or not 0 <= args.offset <= 16777216
        or (args.line is not None and not 1 <= args.line <= 16777216)
        or not 0 <= args.before <= 20
        or (args.before and not args.line)
    ):
        parser.error("Invalid citation or text range")
    return args


def request(http, args):
    body = {k: v for k, v in vars(args).items() if v is not None and k != "mcp"}
    if args.mcp:
        data = metadata(http, True, "read", body)
    else:
        path = f"/api/v1/docs/{args.doc_id}/revisions/{args.revision}/text"
        data = checked(
            http.get(path, params={k: v for k, v in body.items() if k not in {"doc_id", "revision"}})
        ).json()
    text, cite = data["text"], data["citation"]
    start, end = cite["line_start"], cite["line_end"]
    offset, total, following = data["offset"], data["total"], data["next_offset"]
    if (
        not isinstance(text, str)
        or len(text) > args.limit
        or not all(type(x) is int for x in (start, end, offset, total, cite["revision"]))
        or not 0 <= offset <= total
        or len(text) != min(total - offset, args.limit)
        or not 1 <= start <= end
        or end != start + text[:-1].count("\n")
        or cite["doc_id"] != args.doc_id
        or cite["revision"] != args.revision
        or not ID.fullmatch(cite["asset_id"])
        or (args.asset_id and args.asset_id != cite["asset_id"])
        or (args.line is not None and not max(1, args.line - args.before) <= start <= args.line <= end)
        or (args.line is None and offset != args.offset)
        or following != (offset + len(text) if offset + len(text) < total else None)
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
    )
    result = {
        "text": text,
        "citation": {k: cite[k] for k in fields if k in cite},
        "offset": offset,
        "next_offset": following,
        "total": total,
    }
    token = http.headers["Authorization"].removeprefix("Bearer ")
    if json.dumps(token)[1:-1] in json.dumps(result, ensure_ascii=False):
        raise Failure("invalid_response")
    return result


def main(argv=None):
    args = parse(argv)
    try:
        http = client()
    except (KeyError, ValueError, OSError, httpx.InvalidURL):
        print(json.dumps({"error": "invalid_configuration"}), file=sys.stderr)
        return 2
    try:
        with http:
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
