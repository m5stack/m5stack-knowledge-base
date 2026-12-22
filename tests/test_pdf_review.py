"""The same immutable PDF may have several public product-page bindings."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from kb import vectors
from kb.app import create_app
from kb.client.fetch_original import Failure, distribution, file_results
from kb.pdf_review import Review
from tests.test_mcp_write import rpc
from tests.test_product_pdf import DIGEST, ORIGINAL, URL, library  # noqa: F401


def test_pdf_usage_limits_visible_before_agent_retrieval(library, client):  # noqa: F811
    headers, *_ = library
    tools = rpc(client, headers)
    for name in ("search", "read", "facts", "list_files", "find_files", "get_original_file"):
        description = tools[name]["description"]
        assert "distribution_notice" in description
        assert "intranet_only" in description and "external models" in description
        assert "source_only" in description
        assert DIGEST not in description


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "[]",
        '{"bad":"approved"}',
        '{"' + DIGEST + '":"other"}',
        '{"' + DIGEST + '":"approved","' + DIGEST + '":"source_only"}',
    ],
)
def test_no_invalid_or_ambiguous_policy(monkeypatch, tmp_path, raw):
    path = tmp_path / "reviews.json"
    monkeypatch.setenv("KB_PDF_REVIEW_FILE", str(path))
    with pytest.raises(ValueError):
        Review.from_env()
    path.write_text(raw)
    with pytest.raises(ValueError):
        Review.from_env()


@pytest.mark.parametrize("decision", ["approved", "intranet_only", "source_only", "unknown"])
def test_pdf_policy_across_all_entry_points(library, store, client, tmp_path, monkeypatch, decision):  # noqa: F811
    headers, pdf, _, _ = library
    path = tmp_path / "reviews.json"
    raw = "a" * 64 if decision == "unknown" else DIGEST
    path.write_text('{"' + raw + '":"' + ("approved" if decision == "unknown" else decision) + '"}')
    monkeypatch.setenv("KB_PDF_REVIEW_FILE", str(path))
    policy = Review.from_env()
    ref = {k: pdf[k] for k in ("asset_id", "doc_id", "revision")}
    link = f"{URL}/files/{ref['asset_id']}"
    args = {"q": "BMP280.pdf"}
    body = {"q": "Scout7 的 Sensor 在数据手册第几页"}
    search = URL + "/search"
    # Populate the unfiltered catalog first. Two app instances can share a Store.
    assert client.post(search, headers=headers, json=body).json()["results"][0]["citation"]["page"] == 3
    blocked = decision in ("source_only", "unknown")
    with TestClient(create_app(replace(store, pdf_review=policy))) as h:
        detail = h.get(link, headers=headers).raise_for_status().json()
        assert rpc(h, headers, "get_original_file", {"asset_id": ref["asset_id"]}) == detail
        found = rpc(h, headers, "find_files", args)
        assert found["results"][0] == detail
        assert h.post(URL + "/files/search", headers=headers, json=args).json() == found
        local = file_results(found)["results"][0]
        if decision == "approved":
            assert "distribution_notice" not in detail and "distribution_notice" not in local
        else:
            assert (
                local["distribution_notice"]
                == detail["distribution_notice"]
                == ("source_only" if blocked else "intranet_only")
            )
        file = h.get(link + "/original", headers=headers)
        spec = {**ref, "page": 3}
        read = h.post(search, headers=headers, json={"read": spec})
        direct = h.get(f"{URL}/docs/{ref['doc_id']}/revisions/1/text", headers=headers)
        result = h.post(search, headers=headers, json=body).raise_for_status().json()
        assert rpc(h, headers, "search", body) == result
        if blocked:
            assert detail["availability"] == "reference_only" and "links" not in detail
            assert detail["parse_status"] == "skipped"
            assert file.status_code == 410 and read.status_code == direct.status_code == 409
            assert not result["results"]
            rpc(h, headers, "read", spec, 409)
            rpc(h, headers, "search", {"read": spec}, 409)
            with pytest.raises(Failure):
                distribution({**detail, "links": {"original": "/wrong"}})
        else:
            assert file.content == ORIGINAL
            assert read.status_code == direct.status_code == 200
            page = rpc(h, headers, "read", spec)
            assert page == read.json()["read"]
            for item in [page, result["results"][0]]:
                assert distribution(item["citation"]) == distribution(detail)
        if decision == "intranet_only":
            assert not vectors.eligible(
                {**detail, "indexed_version": vectors.knowledge.PARSER_VERSION}, {"datasheets"}
            )
    # No deletion or persistent changes to the approved extraction.
    assert client.get(link + "/original", headers=headers).content == ORIGINAL
    assert client.post(search, headers=headers, json=body).json()["results"][0]["citation"]["page"] == 3


def test_same_digest_is_restricted_under_an_alias():
    alias = {"collection": "other", "sha256": DIGEST, "revision": 1, "current_revision": 2}
    policy = Review({DIGEST: "source_only"})
    assert policy.project(alias)["availability"] == "reference_only"
    assert policy.project({**alias, "sha256": "c" * 64}) == {**alias, "sha256": "c" * 64}


def test_review_signals_return_only_physical_numbers_and_categories():
    from ops.pdf_notices import signals

    assert signals(["", "CONＦIDENTIAL\nDevelopment partners only", "内部 文档。\n禁止外传", ""]) == {
        "confidential": [2],
        "audience": [2, 3],
        "distribution": [3],
    }
    assert signals(["保密性校验", "not transmitted", "not transferred"]) == {}
