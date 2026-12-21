"""CLI product citations for shared base drawings and reviewed source rejections."""

from __future__ import annotations

import io
import json
import sys

import httpx
import pytest

from kb.client import fetch_original as files
from kb.client import read


def source(n):
    return {
        "product": f"Product {n}",
        "sku": f"M{n}",
        "citation": {
            "collection": "products-docs",
            "doc_id": f"doc{n}",
            "asset_id": f"page{n}",
            "revision": n,
            "sha256": str(n) * 64,
            "line_start": 10 * n,
            "line_end": 10 * n,
            "source_rev": "earlier",
            "parser_version": "fixture",
        },
    }


def drawing():
    return {
        "collection": "schematics",
        "asset_id": "drawing",
        "availability": "available",
        "kind": "schematic_pdf",
        "role": "base",
        "source": "product-media",
        "source_rev": "current",
        "product": "Product 1",
        "sku": "M1",
        "sha256": "f" * 64,
        "size_bytes": 24,
        "evidence_collection": "products-docs",
        "evidence_line": 10,
        "source_citation": source(1)["citation"],
        "source_citations": [source(2), source(1), source(3)],
        "related_products": ["Product 2", "Product 3"],
    }


def summary(row):
    return files.file_results({"outcome": "found", "results": [row], "total": 1})


def select(monkeypatch, data, *flags):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
    return read.parse(["--from-file", "1", *flags])


def respond(record, expected=None):
    def handler(request):
        mcp = request.url.path == "/mcp"
        if mcp:
            args = json.loads(request.content)["params"]
            detail = args["name"] == "get_original_file"
            assert detail or args["name"] == "read"
        else:
            assert request.method == "GET"
            detail = request.url.path == "/api/v1/files/drawing"
        if detail:
            value = record
        else:
            assert expected is not None, "Unexpected text request after source change"
            cite = source(expected)["citation"]
            if mcp:
                assert args["arguments"]["asset_id"] == cite["asset_id"]
            else:
                assert request.url.path == f"/api/v1/docs/doc{expected}/revisions/{expected}/text"
                assert request.url.params["asset_id"] == cite["asset_id"]
            value = {"citation": cite, "text": "Line", "offset": 0, "total": 4, "next_offset": None}
        if mcp:
            value = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"isError": False, "structuredContent": value},
            }
        return httpx.Response(200, json=value)

    return httpx.Client(base_url="https://kb.invalid", transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_neutral_base_defaults_to_direct_citation_and_can_select_each_host(monkeypatch, flags):
    row = drawing()
    result = summary(row)
    item = result["results"][0]
    assert "source" not in item and "evidence_line" not in item
    assert item["source_citation"] == item["source_citations"][1]["citation"]
    for sku, n in [(None, 1), ("M1", 1), ("m2", 2), ("M3", 3)]:
        options = flags + (["--source-sku", sku] if sku else [])
        args = select(monkeypatch, result, *options)
        with respond(row, n) as http:
            text = read.request(http, args)
        assert text["source_sku"] == f"M{n}" and text["source_product"] == f"Product {n}"
        assert text["citation"]["line_start"] == 10 * n
    narrowed = row | {"source_citation": source(2)["citation"], "source_citations": [source(2)]}
    with respond(row, 2) as http:
        result = read.request(http, select(monkeypatch, summary(narrowed), *flags))
        assert result["source_sku"] == "M2"


@pytest.mark.parametrize(
    "fields",
    [
        {"collection": "datasheets"},
        {"kind": "datasheet"},
        {"role": "mainboard"},
        {"source": "other"},
        {"product": "Product 2"},
        {"sku": "M3"},
        {"evidence_line": 20},
        {"evidence_collection": "internal"},
        {"related_products": ["Product 2"]},
        {"related_products": ["Product 2", "Product 3", "Product 1"]},
        {"source_citation": source(2)["citation"]},
        {"source_citation": source(1)["citation"] | {"source_rev": "different"}},
        {"source_citations": [source(2), source(3)]},
        {"source_citations": [source(1), source(2), source(2)]},
    ],
)
def test_multiple_bindings_must_prove_the_same_primary_owner(fields):
    with pytest.raises(files.Failure, match="invalid_response"):
        summary(drawing() | fields)


@pytest.mark.parametrize(
    "fields",
    [{"collection": "other"}, {"doc_id": "doc1"}, {"page": 5}, {"parser_version": ""}],
)
def test_each_host_must_have_its_own_product_page(fields):
    row = drawing()
    row["source_citations"][0]["citation"].update(fields)
    with pytest.raises(files.Failure, match="invalid_response"):
        summary(row)


def test_implicit_primary_cannot_become_a_secondary_binding(monkeypatch):
    initial = drawing()
    args = select(monkeypatch, summary(initial))
    secondary = drawing()
    secondary.pop("source_citation")
    moved = initial | {
        "product": "Product 2",
        "sku": "M2",
        "related_products": ["Product 1", "Product 3"],
        "evidence_line": 20,
        "source_citation": source(2)["citation"],
    }
    for record in (secondary, moved):
        with respond(record) as http, pytest.raises(files.Failure, match="source_changed"):
            read.request(http, args)
    with pytest.raises(SystemExit, match="2"):
        select(monkeypatch, summary(secondary))


def reviewed():
    return {
        "collection": "datasheets",
        "kind": "datasheet",
        "asset_id": "rejected",
        "availability": "reference_only",
        "source": "product-media",
        "source_review": "mislabeled_report",
        "parse_status": "skipped",
        "source_citation": source(1)["citation"],
        "evidence_collection": "products-docs",
        "evidence_line": 10,
    }


def test_review_reason_survives_without_offering_an_original(monkeypatch):
    row = reviewed()
    for reason in ("mislabeled_report", "marked_nonpublic", "model_conflict"):
        item = summary(row | {"source_review": reason})["results"][0]
        assert item["source_review"] == reason and item["availability"] == "reference_only"
        assert item["source_citation"]["line_start"] == 10
        assert not {"links", "media", "source", "sha256", "size_bytes"}.intersection(item)
    row.pop("source_citation")
    assert summary(row)["results"][0]["source_review"] == "mislabeled_report"
    monkeypatch.setattr(files, "metadata", lambda *args: row | {"availability": "available"})
    with pytest.raises(files.Failure, match="not_available"):
        files.original(None, False, row["asset_id"], "d" * 64)


@pytest.mark.parametrize(
    "fields",
    [
        {"source_review": "unsupported"},
        {"availability": "available", "sha256": "b" * 64},
        {"size_bytes": 5},
        {"links": {}},
        {"media": {"method": "ocr"}},
        {"page": 1},
        {"source_citation": source(1)["citation"] | {"page": 1}},
        {"parse_status": "ready"},
        {"source_citations": [source(1)]},
        {"evidence_line": 99},
        {"evidence_collection": "other"},
    ],
)
def test_review_reason_never_masks_a_download_or_a_pdf_page(fields):
    with pytest.raises(files.Failure, match="invalid_response"):
        summary(reviewed() | fields)


def test_file_client_keeps_review_scope_without_leaking_media_proofs():
    item = {
        "asset_id": "asset",
        "availability": "available",
        "sha256": "0" * 64,
        "review_required": True,
        "match_scope": "comparison",
        "media": {"context": "comparison", "link_sha256": "1" * 64},
    }
    body = {"total": 1, "results": [item], "outcome": "found"}
    data = files.file_results(body)["results"][0]
    assert data["review_required"] and data["match_scope"] == "comparison"
    assert data["media"] == {"context": "comparison"}
    with pytest.raises(files.Failure):
        files.file_results(body | {"results": [item | {"review_required": False}]})
    page = files.file_results(
        {
            "total": 0,
            "results": [],
            "outcome": "ambiguous",
            "review_required": True,
            "match_scope": "product_page",
            "requested_sku": "Q128",
        }
    )
    assert page["requested_sku"] == "Q128" and page["review_required"]
