"""Find files, then retrieve an explicitly selected, SHA-256 pinned original.

Set BASE_URL and optionally KB_CA_FILE. Use KB_TOKEN_FILE or explicitly
choose --lan-readonly for published LAN sources. See docs/QUERY.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import tempfile
from pathlib import Path

import httpx

FILES = "/api/v1/files"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA = re.compile(r"[a-f0-9]{64}")
NOTICES = {"license": "license", "attribution": "generated_attribution"}
FIELDS = (
    "asset_id",
    "revision",
    "collection",
    "filename",
    "kind",
    "product",
    "sku",
    "role",
    "subject",
    "hardware_version",
    "version",
    "locale",
    "commit",
    "availability",
    "size_bytes",
    "sha256",
)


class Failure(Exception):
    """Only fixed labels and numeric statuses may reach the terminal."""

    def __init__(self, label, status=None):
        self.report = {"error": label}
        if type(status) is int and 100 <= status <= 599:
            self.report["status"] = status


def lan_option(parser, *, default=False):
    parser.add_argument(
        "--lan-readonly",
        action="store_true",
        default=default,
        help="Use the published LAN sources over HTTPS without a key or cookies",
    )


def configuration_error(lan_readonly):
    error = {"error": "invalid_configuration"}
    if not lan_readonly and not os.getenv("KB_TOKEN_FILE"):
        error["hint"] = (
            "Set BASE_URL and KB_TOKEN_FILE, or use --lan-readonly on an authorized HTTPS LAN."
        )
    elif lan_readonly:
        error["hint"] = "Use the HTTPS service root in BASE_URL and a trusted KB_CA_FILE if required."
    print(json.dumps(error), file=sys.stderr)
    return 2


def _anonymous(request):
    # A previous response can set a cookie between metadata and download,
    # or between two independent branches of a combined query.
    for header in ("Authorization", "Proxy-Authorization", "Cookie"):
        request.headers.pop(header, None)


def client(*, lan_readonly=False):
    url = httpx.URL(os.environ["BASE_URL"])
    if url.userinfo or url.query or url.fragment or not url.host:
        raise ValueError
    if url.scheme != "https" and not (
        not lan_readonly and url.scheme == "http" and url.host in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError
    headers = {"Accept-Encoding": "identity"}
    if lan_readonly:
        if url.path != "/":
            raise ValueError
    else:
        token = Path(os.environ["KB_TOKEN_FILE"]).read_text(encoding="ascii").strip()
        if not token or not token.isprintable() or " " in token:
            raise ValueError
        headers["Authorization"] = "Bearer " + token
    return httpx.Client(
        base_url=url,
        trust_env=False,
        follow_redirects=False,
        verify=ssl.create_default_context(cafile=os.getenv("KB_CA_FILE") or None),
        headers=headers,
        event_hooks={"request": [_anonymous]} if lan_readonly else None,
        timeout=30,
    )


def checked(response):
    if response.status_code != 200:
        problem = Failure("http_error", response.status_code)
        if (
            response.status_code == 503
            and response.headers.get("X-KB-Error") == "write_outcome_unknown"
        ):
            problem = Failure("write_outcome_unknown", 503)
            problem.report["hint"] = "Check state before any further write. Do not resubmit."
        if response.status_code == 429:
            delay = response.headers.get("Retry-After", "")
            if re.fullmatch(r"[1-9]|[1-5][0-9]|60", delay):
                problem.report["retry_after_seconds"] = int(delay)
        raise problem
    return response


def verify_reader(http):
    """Check the guest contract before sending a question or requesting a file."""
    verify_profile(checked(http.get("/api/v1/me")).json())


def verify_profile(actor):
    if not (
        isinstance(actor, dict)
        and actor.get("guest") is True
        and actor.get("id") == "lan-reader"
        and actor.get("name") == "公司内网"
        and isinstance(actor.get("scopes"), list)
        and all(isinstance(scope, str) for scope in actor["scopes"])
        and set(actor["scopes"]) == {"files.read", "search", "text.read"}
    ):
        raise Failure("unexpected_lan_identity")


def guard_output(http, result):
    """Never display an echoed token in an otherwise valid field."""
    token = http.headers.get("Authorization", "").removeprefix("Bearer ")
    if token and json.dumps(token)[1:-1] in json.dumps(result, ensure_ascii=False):
        raise Failure("invalid_response")


def distribution(row):
    if "distribution_notice" not in row:
        return {}
    mode = row["distribution_notice"]
    if (
        mode not in ("source_only", "intranet_only")
        or mode == "source_only"
        and (
            row.get("availability") != "reference_only"
            or row.get("parse_status") != "skipped"
            or {"links", "page", "page_end"}.intersection(row)
        )
    ):
        raise Failure("invalid_response")
    return {"distribution_notice": mode}


def schematic_editions(row):
    if "schematic_skus" not in row:
        return {}
    editions = row["schematic_skus"]
    if (
        row.get("collection") != "schematic-desc"
        or not isinstance(editions, list)
        or not 1 <= len(editions) <= 100
        or not all(isinstance(s, str) and s.isprintable() and s.strip() for s in editions)
        or len(set(editions)) != len(editions)
    ):
        raise Failure("invalid_response")
    return {"schematic_skus": editions}


def dimension_fields(row, *, citation=False):
    if not {"dimension_scope", "dimension_note", "dimension_drawing"}.intersection(row):
        return {}
    from ..dimensions import MEDIA, SCOPES

    scope, note = row.get("dimension_scope"), row.get("dimension_note")
    product = citation and row.get("collection") == "products-docs"
    if (
        not isinstance(scope, str)
        or scope not in SCOPES | {"unconfirmed"}
        or not isinstance(note, str)
        or not note.isprintable()
        or not 1 <= len(note.strip()) <= 180
        or not product
        and row.get("collection") not in MEDIA
        or not citation
        and (
            row.get("source") != "product-media"
            or row.get("role") != "dimension"
            or row.get("availability") != "available"
        )
        or (citation and scope != "unconfirmed" and not product)
        or ("dimension_drawing" in row) != (product and scope != "unconfirmed")
    ):
        raise Failure("invalid_response")
    result = {"dimension_scope": scope, "dimension_note": note}
    if "dimension_drawing" in row:
        pin = row["dimension_drawing"]
        if (
            not isinstance(pin, dict)
            or set(pin)
            != {
                "collection",
                "asset_id",
                "doc_id",
                "sha256",
                "revision",
                "line",
                "size_bytes",
                "source_rev",
            }
            or not isinstance(pin["collection"], str)
            or pin["collection"] not in MEDIA
            or not all(isinstance(pin[k], str) and ID.fullmatch(pin[k]) for k in ("asset_id", "doc_id"))
            or not isinstance(pin["sha256"], str)
            or not SHA.fullmatch(pin["sha256"])
            or not isinstance(pin["source_rev"], str)
            or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", pin["source_rev"])
            or not all(type(pin[k]) is int and pin[k] > 0 for k in ("revision", "size_bytes", "line"))
        ):
            raise Failure("invalid_response")
        result["dimension_drawing"] = pin
    return result


def design_fields(row):
    dimensions = dimension_fields(row)
    if "shared_dimension_bytes" in row:
        if (
            row.get("collection") not in {"product-images", "product-pdfs"}
            or row.get("source") != "product-media"
            or row.get("role") != "dimension"
            or row["shared_dimension_bytes"] is not True
            or "shared_design_bytes" in row
        ):
            raise Failure("invalid_response")
        return {"shared_dimension_bytes": True, **dimensions}
    if "shared_design_bytes" not in row:
        return dimensions
    if (
        row.get("collection") != "design-sources"
        or row.get("role") != "mechanical"
        or row["shared_design_bytes"] is not True
    ):
        raise Failure("invalid_response")
    return {"shared_design_bytes": True}


def language_fields(row):
    """A localized product-page position is metadata, never a download or text target."""
    scope = row.get("match_scope")
    if scope not in ("packaging_reference", "timing_diagram"):
        if "source_reference" in row:
            raise Failure("invalid_response")
        return {}
    photo = scope == "packaging_reference"
    if (
        row.get("collection") != ("product-images" if photo else "product-pdfs")
        or row.get("role") != ("gallery" if photo else "other")
        or row.get("source") != "product-media"
        or not isinstance(row.get("media"), dict)
        or row["media"].get("role") != row["role"]
        or "context" in row["media"]
        or {"source_citation", "source_citations", "protocol_origin"} & row.keys()
    ):
        raise Failure("invalid_response")
    result = {"match_scope": scope}
    if photo:
        result["review_required"] = True
    if "source_reference" not in row:
        return result
    ref = row["source_reference"]
    required = {"repo", "source_rev", "locale", "sha256", "line", "column", "line_sha256"}
    if (
        not isinstance(ref, dict)
        or not required <= ref.keys() <= required | {"path_in_repo"}
        or "source_unavailable" in row
        or ref["repo"] != "nuxt-m5-docs"
        or ref["locale"] != ("en" if photo else "ja")
        or not isinstance(ref["source_rev"], str)
        or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", ref["source_rev"])
        or ref["source_rev"] != row.get("source_rev")
        or not all(isinstance(ref[k], str) and SHA.fullmatch(ref[k]) for k in ("sha256", "line_sha256"))
        or not all(type(ref[k]) is int and 1 <= ref[k] <= 16777216 for k in ("line", "column"))
    ):
        raise Failure("invalid_response")
    if "path_in_repo" in ref:
        path = ref["path_in_repo"]
        if (
            not isinstance(path, str)
            or not path.startswith(f"static/{ref['locale']}/")
            or not path.endswith(".md")
            or len(path) > 1024
            or not path.isprintable()
            or "\\" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise Failure("invalid_response")
    return {**result, "source_reference": ref}


def _method_notices(row):
    items = row["method_notices"]
    sha = row.get("sha256")
    low, high = row.get("line_start", 1), row.get("line_end", 16777216)
    if (
        row.get("collection") != "uiflow2-docs"
        or row.get("review_required") is not True
        or not isinstance(sha, str)
        or not SHA.fullmatch(sha)
        or not isinstance(items, list)
        or not 1 <= len(items) <= 64
        or type(low) is not int
        or type(high) is not int
        or not 1 <= low <= high <= 16777216
    ):
        raise Failure("invalid_response")
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) - {"english"} != {"method", "line_start", "line_end", "reason"}
            or not isinstance(item["method"], str)
            or not re.fullmatch(r"[A-Za-z_]\w{0,95}\.[A-Za-z_]\w{0,95}", item["method"], re.ASCII)
            or item["reason"]
            not in ("conflict", "omitted_range", "omitted_qualifier", "uncertain_rendering")
            or type(item["line_start"]) is not int
            or type(item["line_end"]) is not int
            or not 1 <= item["line_start"] <= item["line_end"] <= 16777216
            or item["line_start"] > high
            or item["line_end"] < low
        ):
            raise Failure("invalid_response")
        if "english" in item:
            partner = item["english"]
            if (
                not isinstance(partner, dict)
                or set(partner)
                != {"asset_id", "doc_id", "revision", "sha256", "line_start", "line_end"}
                or not all(isinstance(partner[k], str) for k in ("asset_id", "doc_id", "sha256"))
                or partner["sha256"] == sha
                or partner["asset_id"] == row.get("asset_id")
                or citation_source(partner)["line_start"] != item["line_start"]
            ):
                raise Failure("invalid_response")
    return {"method_notices": items, "review_required": True, "sha256": sha}


def guide_fields(row):
    """Validate a manual link as metadata only. Never fetch it or forward credentials."""
    from ..center import GUIDES, INTERNAL, LANGUAGE_NOTICES, LANGUAGES, portal_url, source_url
    from . import handbook

    if row.get("collection") == handbook.COLLECTION or "handbook" in row:
        return handbook.fields(row)
    if "method_notices" in row:
        return _method_notices(row)
    if row.get("collection") == "product-protocols" and "guide_notice" in row:
        if row["guide_notice"] != "check_printer_commands" or row.get("review_required") is not True:
            raise Failure("invalid_response")
        return {"guide_notice": "check_printer_commands", "review_required": True}
    if row.get("collection") == "products-docs" and "guide_notice" in row:
        if row["guide_notice"] != "wrong_link":
            raise Failure("invalid_response")
        return {"guide_notice": "wrong_link"}
    if row.get("collection") not in GUIDES:
        return {}
    result = {}
    if row.get("collection") == LANGUAGES:
        tags = row.get("language_notices", [])
        if (
            row.get("review_required") is not True
            or row.get("locale") not in ("en", "ja")
            or row.get("role") != "product_reference"
            or row.get("family") != "product"
            or not isinstance(tags, list)
            or not all(isinstance(tag, str) and tag in LANGUAGE_NOTICES for tag in tags)
            or len(set(tags)) != len(tags)
            or ("redacted" in tags) != bool(row.get("redacted"))
        ):
            raise Failure("invalid_response")
        for field in ("product", "sku", "series"):
            value = row.get(field)
            # Preserve the narrow non-breaking space in a printed model name.
            if (
                not isinstance(value, str)
                or not value.strip()
                or not value.replace("\u202f", " ").isprintable()
            ):
                raise Failure("invalid_response")
            result[field] = value
        result["review_required"] = True
        if tags:
            result["language_notices"] = tags
        if "zh_reference" in row:
            ref = row["zh_reference"]
            if (
                not isinstance(ref, dict)
                or not _product_citation(ref)
                or ref.get("locale") != "zh_CN"
                or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", ref["source_rev"])
                or ref.get("line_start") != 1
            ):
                raise Failure("invalid_response")
            try:
                pin = citation_source(ref)
            except (KeyError, TypeError):
                raise Failure("invalid_response") from None
            result["zh_reference"] = {
                **pin,
                **{k: ref[k] for k in ("collection", "locale", "source_rev", "parser_version")},
            }
    if "guide_notice" in row:
        from ..guide_review import NOTICES

        if (
            row.get("collection") != "docs-center"
            or not isinstance(row["guide_notice"], str)
            or row["guide_notice"] not in NOTICES
            or "guide_review" in row
            or row.get("review_required") is not True
        ):
            raise Failure("invalid_response")
        result.update(guide_notice=row["guide_notice"], review_required=True)
    if "guide_review" in row:
        from ..guide_review import REASONS

        reason = row["guide_review"]
        if (
            row.get("collection") != "docs-center"
            or not isinstance(reason, str)
            or reason not in REASONS | {"changed"}
            or row.get("review_required") is not True
            or row.get("availability") != "reference_only"
            or row.get("parse_status") != "skipped"
            or {"links", "source_url"}.intersection(row)
        ):
            raise Failure("invalid_response")
        result.update(guide_review=reason, review_required=True)
    for key in ("title", "locale", "role", "family", "path", "path_in_repo", "source_rev", "sha256"):
        if key in row:
            value = row[key]
            if not isinstance(value, str) or not value or not value.isprintable():
                raise Failure("invalid_response")
            result[key] = value
    if "redacted" in row:
        if type(row["redacted"]) is not bool:
            raise Failure("invalid_response")
        result["redacted"] = row["redacted"]
    if "source_url" in row:
        url = row["source_url"]
        if result.get("redacted") or not isinstance(url, str):
            raise Failure("invalid_response")
        path = result.get("path_in_repo", result.get("path", ""))
        if row.get("collection") == INTERNAL:
            expected = portal_url(path.removeprefix("doc/"), url.partition("/docs/")[0])
        else:
            expected = source_url(path.removeprefix("static/"))
        if not expected or url != expected:
            raise Failure("invalid_response")
        result["source_url"] = row["source_url"]
    return result


def metadata(http, mcp, tool, arguments):
    if not mcp:
        if tool == "find_files":
            return checked(http.post(FILES + "/search", json=arguments)).json()
        return checked(http.get(FILES + "/" + arguments["asset_id"])).json()
    response = http.post(
        "/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    packet = checked(response).json()
    if packet["jsonrpc"] != "2.0" or packet.get("id") != 1 or "error" in packet:
        raise Failure("rpc_error")
    result = packet["result"]
    body = result["structuredContent"]
    if result["isError"] is not False:
        raise Failure("tool_error", body.get("status"))
    return body


def citation_source(cite):
    """Keep only the fields needed to confirm and read this one source line."""
    if (
        not isinstance(cite, dict)
        or not ID.fullmatch(cite["asset_id"])
        or not ID.fullmatch(cite["doc_id"])
        or not SHA.fullmatch(cite["sha256"])
        or not all(type(cite[k]) is int for k in ("revision", "line_start", "line_end"))
        or not 1 <= cite["revision"] <= 2**63 - 1
        or not 1 <= cite["line_start"] == cite["line_end"]
    ):
        raise Failure("invalid_response")
    return {k: cite[k] for k in ("doc_id", "asset_id", "revision", "sha256", "line_start", "line_end")}


def _product_citation(cite):
    return (
        cite.get("collection") == "products-docs"
        and all(
            isinstance(cite.get(k), str) and cite[k].strip() for k in ("source_rev", "parser_version")
        )
        and not {"page", "page_end", "pages", "extraction"}.intersection(cite)
    )


def drawing_primary(row, *, summary=False):
    """Keep a base drawing's own product citation distinct from its host boards."""
    direct = row.get("source_citation")
    if (
        row.get("collection") != "schematics"
        or row.get("kind") != "schematic_pdf"
        or row.get("role") != "base"
        or row.get("source_unavailable")
        or not direct
    ):
        return None
    sources = row.get("source_citations", [])
    owner = {"product": row.get("product"), "sku": row.get("sku"), "citation": direct}
    if sources.count(owner) != 1:
        return None
    # The CLI summary omits internal provenance. The original response must
    # carry it and the live record is checked again before any text is read.
    if not summary:
        related = row.get("related_products")
        if (
            row.get("source") != "product-media"
            or row.get("evidence_collection") != "products-docs"
            or type(row.get("evidence_line")) is not int
            or row["evidence_line"] != direct["line_start"]
            or not isinstance(related, list)
            or not 1 <= len(related) < 100
            or not all(isinstance(p, str) and p.strip() for p in related)
            or len({p.casefold() for p in [*related, owner["product"]]}) != len(related) + 1
            or any(
                s["product"] not in [owner["product"], *related] or not _product_citation(s["citation"])
                for s in sources
            )
        ):
            return None
    return {**owner, "citation": citation_source(direct)}


def shared_sources(row, *, summary=False):
    """Keep only distinct product bindings and the immutable line coordinates."""
    sources = row.get("source_citations", [])
    if not isinstance(sources, list) or len(sources) > 100:
        raise Failure("invalid_response")
    result = []
    seen = {k: set() for k in ("product", "sku", "asset_id", "doc_id")}
    for source in sources:
        cite = citation_source(source["citation"])
        for name, known in seen.items():
            value = cite[name] if name in ("asset_id", "doc_id") else source[name]
            if not isinstance(value, str) or not value.strip() or value.casefold() in known:
                raise Failure("invalid_response")
            known.add(value.casefold())
        result.append({"product": source["product"], "sku": source["sku"], "citation": cite})
    if result and "source_citation" in row:
        direct = citation_source(row["source_citation"])
        if len(result) == 1:
            if result[0]["citation"] != direct:
                raise Failure("invalid_response")
        elif drawing_primary(row, summary=summary) is None:
            raise Failure("invalid_response")
    return result


def protocol_origin(row, *, summary=False):
    """A product line is one step earlier than the attachment's direct citation."""
    origin = row["protocol_origin"]
    direct = row["source_citation"]
    if (
        not isinstance(origin, dict)
        or row.get("collection") not in {"product-pdfs", "product-images"}
        or row.get("match_scope") != "protocol_section"
        or row.get("review_required") is not True
        or row.get("source_citations")
        or row.get("source_unavailable")
        or not all(isinstance(origin.get(k), str) and origin[k].strip() for k in ("product", "sku"))
        or not isinstance(origin.get("citation"), dict)
        or not isinstance(direct, dict)
        or not summary
        and (
            direct.get("collection") != "product-protocols"
            or row.get("evidence_collection") != "product-protocols"
            or direct.get("line_start") != row.get("evidence_line")
            or not _product_citation(origin["citation"])
        )
    ):
        raise Failure("invalid_response")
    cite = citation_source(origin["citation"])
    via = citation_source(direct)
    if (
        len({cite["asset_id"], via["asset_id"], row["asset_id"]}) != 3
        or cite["doc_id"] == via["doc_id"]
    ):
        raise Failure("invalid_response")
    return {"product": origin["product"], "sku": origin["sku"], "citation": cite}


def reviewed_reference(row):
    """Only a public reason code and a product-page reference can survive a rejection."""
    reason = row["source_review"]
    cite = row.get("source_citation")
    if (
        reason not in ("mislabeled_report", "marked_nonpublic", "model_conflict")
        or row.get("collection") != "datasheets"
        or row.get("kind") != "datasheet"
        or row.get("source") != "product-media"
        or row.get("availability") != "reference_only"
        or row.get("parse_status") != "skipped"
        or row.get("sha256") is not None
        or row.get("size_bytes") is not None
        or {"links", "media", "page", "pages", "page_end", "source_citations"}.intersection(row)
        or (
            cite
            and (
                not _product_citation(cite)
                or row.get("evidence_collection") != "products-docs"
                or type(row.get("evidence_line")) is not int
                or row.get("evidence_line") != cite["line_start"]
            )
        )
    ):
        raise Failure("invalid_response")
    return reason


def notice_file(row, name):
    """Pin an upstream license to its commit, or generated credits to their digest."""
    item = row.get(name + "_file")
    if item is None:
        return None
    if (
        not isinstance(item, dict)
        or item["collection"] != "licenses"
        or not ID.fullmatch(item["asset_id"])
        or item["asset_id"] == row["asset_id"]
        or not SHA.fullmatch(item["sha256"])
        or type(item["size_bytes"]) is not int
        or item["size_bytes"] <= 0
        or type(item["revision"]) is not int
        or item["revision"] < 1
        or not item["source_rev"]
        or item["source_rev"] != (row["source_rev"] if name == "license" else item["sha256"])
    ):
        raise Failure("invalid_response")
    return {
        k: item[k] for k in ("collection", "asset_id", "revision", "size_bytes", "sha256", "source_rev")
    }


def find(http, args):
    query = {
        k: v
        for k, v in vars(args).items()
        if k not in {"command", "mcp", "lan_readonly"} and v is not None
    }
    body = metadata(http, args.mcp, "find_files", query)
    return file_results(body)


def file_results(body):
    if (
        body["outcome"] not in {"found", "ambiguous", "not_found"}
        or type(body["total"]) is not int
        or not isinstance(body["results"], list)
        or body["total"] < len(body["results"])
    ):
        raise Failure("invalid_response")
    result = {"outcome": body["outcome"], "total": body["total"], "results": []}
    if "match_scope" in body:
        if (
            body["match_scope"] not in ("product_page", "protocol_section")
            or body.get("review_required") is not True
        ):
            raise Failure("invalid_response")
        result.update(match_scope=body["match_scope"], review_required=True)
        if body["match_scope"] == "product_page":
            requested = body.get("requested_sku")
            if not isinstance(requested, str) or not requested.strip():
                raise Failure("invalid_response")
            result["requested_sku"] = requested
    for key in ("clarification", "next_cursor"):
        if body.get(key):
            if not isinstance(body[key], str):
                raise Failure("invalid_response")
            result[key] = body[key]
    if body.get("degraded"):
        result["degraded"] = True
    for row in body["results"]:
        item = {key: row[key] for key in FIELDS if key in row}
        if (
            not ID.fullmatch(item["asset_id"])
            or item["availability"] not in {"available", "reference_only", "unavailable"}
            or any(type(v) not in (str, int, type(None)) for v in item.values())
            or (item["availability"] == "available" and not SHA.fullmatch(item["sha256"]))
        ):
            raise Failure("invalid_response")
        item.update(guide_fields(row), **distribution(row), **design_fields(row))
        item.update(schematic_editions(row))
        item.update(language_fields(row))
        if "pdf_preview" in row:
            from .preview import available

            item.update(available(row))
        if isinstance(row.get("media"), dict) and "context" in row["media"]:
            context = row["media"]["context"]
            if context not in ("comparison", "protocol_section", "illustrated_manual"):
                raise Failure("invalid_response")
            if context != "illustrated_manual":
                if row.get("match_scope") != context or row.get("review_required") is not True:
                    raise Failure("invalid_response")
                item.update(match_scope=context, review_required=True)
            item["media"] = {"context": context}
        if "source_review" in row:
            item["source_review"] = reviewed_reference(row)
        if "source_unavailable" in row:
            if (
                row["source_unavailable"] is not True
                or "source_citation" in row
                or row.get("source_citations")
            ):
                raise Failure("invalid_response")
            item["source_unavailable"] = True
        if "source_citation" in row:
            item["source_citation"] = citation_source(row["source_citation"])
        if "protocol_origin" in row:
            item["protocol_origin"] = protocol_origin(row)
            item.update(match_scope="protocol_section", review_required=True)
        if sources := shared_sources(row):
            item["source_citations"] = sources
        for name in NOTICES:
            if pin := notice_file(row, name):
                item[name + "_file"] = pin
        result["results"].append(item)
    return result


def save(response, output, expected, size, *, check_bytes=None):
    """Verify the staged bytes, then create the destination without replacement."""
    checked(response)
    if response.headers.get("X-Content-SHA256", expected) != expected:
        raise Failure("digest_mismatch")
    if response.headers.get("Content-Length", str(size)) != str(size):
        raise Failure("size_mismatch")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".kb-") as tmp:
        for chunk in response.iter_raw():
            if tmp.tell() + len(chunk) > size:
                raise Failure("size_mismatch")
            tmp.write(chunk)
        tmp.flush()
        os.fsync(tmp.fileno())
        if os.fstat(tmp.fileno()).st_size != size:
            raise Failure("size_mismatch")
        tmp.seek(0)
        if hashlib.file_digest(tmp, "sha256").hexdigest() != expected:
            raise Failure("digest_mismatch")
        if check_bytes:
            tmp.seek(0)
            if not check_bytes(tmp.read(size + 1)):
                raise Failure("invalid_page_image")
        # A competing file, directory or dangling symlink wins the race.
        os.link(tmp.name, output, follow_symlinks=False)


def original(http, mcp, identifier, sha):
    asset = metadata(http, mcp, "get_original_file", {"asset_id": identifier})
    if asset["asset_id"] != identifier:
        raise Failure("identity_mismatch")
    distribution(asset)
    design_fields(asset)
    language_fields(asset)
    guide_fields(asset)
    if asset["availability"] != "available" or "source_review" in asset:
        raise Failure("not_available")
    if asset["sha256"] != sha:
        raise Failure("digest_mismatch")
    size = asset["size_bytes"]
    path = f"{FILES}/{identifier}/original"
    if type(size) is not int or size < 0 or asset["links"]["original"] != path:
        raise Failure("invalid_response")
    return asset


def deliver(http, asset, output):
    with http.stream("GET", asset["links"]["original"]) as response:
        save(response, output, asset["sha256"], asset["size_bytes"])
    return {
        "outcome": "verified",
        **{k: asset[k] for k in ("asset_id", "sha256", "size_bytes")},
        **guide_fields(asset),
        **language_fields(asset),
        **design_fields(asset),
        **distribution(asset),
    }


def get(http, args):
    outputs = {name: getattr(args, name + "_output", None) for name in NOTICES}
    if any(path and os.path.lexists(path) for path in [args.output, *outputs.values()]):
        raise Failure("output_exists")
    asset = original(http, args.mcp, args.asset_id, args.sha256)
    if getattr(args, "pdf_page", None) is not None:
        from .preview import image

        return image(http, asset, args.pdf_page, args.output)
    notices = {}
    for name, output in outputs.items():
        if not output:
            continue
        pin = notice_file(asset, name)
        if not pin:
            raise Failure(name + "_unavailable")
        document = original(http, args.mcp, pin["asset_id"], pin["sha256"])
        if (
            document.get("role") != NOTICES[name]
            or document["revision"] != document["current_revision"]
            or any(document.get(k) != v for k, v in pin.items())
        ):
            raise Failure(name + "_mismatch")
        notices[name] = document
    # Preflight every requested notice before creating the first file. Each
    # download rechecks access, so a later failure may leave verified notices.
    receipts = {name + "_file": deliver(http, doc, outputs[name]) for name, doc in notices.items()}
    result = deliver(http, asset, args.output)
    result.update(receipts)
    return result


def page_limit(value):
    size = int(value)
    if not 1 <= size <= 100:
        raise argparse.ArgumentTypeError("Expected 1-100 results")
    return size


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Use --help to check arguments.\n")


def parse(argv):
    protocol = Parser(add_help=False)
    lan_option(protocol, default=argparse.SUPPRESS)
    protocol.add_argument(
        "--mcp", action="store_true", default=argparse.SUPPRESS, help="Use MCP for query and metadata"
    )
    parser = Parser(description=__doc__, parents=[protocol], allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser(
        "find", parents=[protocol], allow_abbrev=False, help="Show candidates without downloading"
    )
    search.add_argument("--q", default="")
    search.add_argument("--filters", type=json.loads, default={}, metavar="JSON")
    search.add_argument("--selection", choices=("one", "list"))
    search.add_argument(
        "--collection", dest="collections", action="append", help="Repeat for each collection"
    )
    search.add_argument("--evidence-collection", dest="evidence_collections", action="append")
    search.add_argument("--limit", type=page_limit)
    search.add_argument("--cursor")
    search.add_argument("--include-history", action="store_true")
    fetch = commands.add_parser(
        "get", parents=[protocol], allow_abbrev=False, help="Save a verified original at a new path"
    )
    fetch.add_argument("--asset-id", required=True)
    fetch.add_argument("--sha256", "--expected-sha256", required=True, type=str.lower)
    fetch.add_argument("--output", required=True)
    fetch.add_argument("--pdf-page", type=int, help="Save one physical page as a verified WebP preview")
    fetch.add_argument("--license-output", help="First save the linked license at a separate new path")
    fetch.add_argument("--attribution-output", help="Save the linked credits at a separate new path")
    args = parser.parse_args(argv)
    args.mcp = getattr(args, "mcp", False)
    args.lan_readonly = getattr(args, "lan_readonly", False)
    if args.command == "find":
        if not isinstance(args.filters, dict) or not (args.q.strip() or args.filters):
            parser.error("Provide a query or filters")
    else:
        if not ID.fullmatch(args.asset_id) or not SHA.fullmatch(args.sha256):
            parser.error("Provide the asset ID and full SHA-256")
        if args.pdf_page is not None and (
            not 1 <= args.pdf_page <= 8192
            or not args.output.lower().endswith(".webp")
            or args.license_output
            or args.attribution_output
        ):
            parser.error("Choose one physical PDF page and a new .webp output path")
        paths = set()
        for key in ("output", "license_output", "attribution_output"):
            raw = getattr(args, key)
            if raw is None:
                continue
            if os.path.basename(raw) in {"", ".", ".."}:
                parser.error("Provide an output filename")
            path = Path(raw)
            setattr(args, key, path)
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                parser.error("Invalid output paths")
            if resolved in paths:
                parser.error("Choose separate output paths")
            paths.add(resolved)
    return args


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
            result = find(http, args) if args.command == "find" else get(http, args)
    except Failure as exc:
        error = exc.report
    except FileExistsError:
        error = {"error": "output_exists"}
    except OSError:
        error = {"error": "output_error"}
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        error = {"error": "transport_error"}
    except (ValueError, LookupError, TypeError, AttributeError):
        error = {"error": "invalid_response"}
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps(error), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
