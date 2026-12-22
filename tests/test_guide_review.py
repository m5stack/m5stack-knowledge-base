"""A misfiled translation stays traceable while its sibling pages remain usable."""

import json
from dataclasses import replace

import pytest
from fastapi import HTTPException

from kb.app import create_app
from kb.client import center, fetch_original, query
from kb.guide_review import GuideReview
from ops.center_sync import refresh
from tests.test_center_api import BODY, CENTER, GUIDE, SCREENED, live, tool  # noqa: F401
from tests.test_center_sync import EN, ZH, A, B, data, source  # noqa: F401
from tests.test_lan import rpc, session


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "{}",
        '{"a":{}}',
        '{"ja/../b.md":{}}',
        '{"ja/a.md":{"' + "a" * 64 + '":"skip"}}',
        '{"ja/a.md":{"' + "a" * 64 + '":false}}',
        '{"ja/a.md":{"' + "a" * 64 + '":"approved","' + "a" * 64 + '":"wrong_title"}}',
    ],
)
def test_invalid_file_is_not_ignored(monkeypatch, tmp_path, bad):
    f = tmp_path / "review.json"
    monkeypatch.setenv("KB_GUIDE_REVIEW_FILE", str(f))
    with pytest.raises(ValueError):
        GuideReview.from_env()
    f.write_text(bad)
    with pytest.raises(ValueError):
        GuideReview.from_env()


@pytest.mark.parametrize(
    "reason", ["wrong_product", "wrong_title", "wrong_example", "changed", "approved"]
)
def test_review_covers_search_read_and_download(live, store, monkeypatch, tmp_path, reason):  # noqa: F811
    args = {"collections": [CENTER], "filters": {"path": GUIDE}}
    c = tool(live, "search", **args)["results"][0]["citation"]
    ref = {k: c[k] for k in ("asset_id", "doc_id", "revision")}
    url = "/api/v1/files/" + ref["asset_id"]
    assert live.get(url + "/original").content == BODY.encode()
    f = tmp_path / "review.json"
    f.write_text(
        json.dumps({GUIDE: {"a" * 64: "wrong_title"} if reason == "changed" else {c["sha256"]: reason}})
    )
    monkeypatch.setenv("KB_GUIDE_REVIEW_FILE", str(f))
    policy = GuideReview.from_env()
    assert not policy.reason(SCREENED, c["sha256"])
    assert (
        policy.project({"collection": "internal-docs", "path": GUIDE, "sha256": c["sha256"]}).get(
            "guide_review"
        )
        is None
    )
    with session(create_app(replace(store, guide_review=policy))) as h:
        overview = tool(h, "docs_center")
        assert overview == h.get("/api/v1/center").json()
        blocked = reason != "approved"
        assert overview["total"] == 2 and overview["indexed"] == 2 - int(blocked)
        assert center.directory(overview)["held_for_review"] == int(blocked)
        assert tool(h, "search", collections=[CENTER], filters={"path": SCREENED})["total"] == 1
        detail = h.get(url).raise_for_status().json()
        assert detail == tool(h, "get_original_file", asset_id=ref["asset_id"])
        found = tool(h, "find_files", **args)
        assert found["results"] == [detail]
        cli = fetch_original.file_results(found)["results"][0]
        direct = h.get(f"/api/v1/docs/{ref['doc_id']}/revisions/1/text")
        asked = h.post("/api/v1/search", json={"read": ref})
        if blocked:
            assert cli["guide_review"] == detail["guide_review"] == reason and cli["review_required"]
            assert detail["availability"] == "reference_only" and detail["parse_status"] == "skipped"
            assert not {"links", "source_url", "aliases", "related_products"}.intersection(detail)
            assert h.get(url + "/original").status_code == 410
            assert direct.status_code == asked.status_code == 409
            assert rpc(h, "tools/call", name="read", arguments=ref)["isError"]
            assert not tool(h, "search", **args)["results"]
            answer = h.post(
                "/api/v1/search", json={"q": "Magnolia Arduino 快速上手教程", "collections": [CENTER]}
            ).json()
            assert all(row["citation"]["doc_id"] != ref["doc_id"] for row in answer["results"])
            with pytest.raises(fetch_original.Failure):
                fetch_original.guide_fields({**detail, "links": {"original": "/wrong"}})
        else:
            assert not cli.get("guide_review") and "source_url" in detail
            assert direct.status_code == asked.status_code == 200
            assert h.get(url + "/original").content == BODY.encode()
    assert tool(live, "search", **args)["results"][0]["citation"] == c
    assert live.get(url + "/original").content == BODY.encode()


@pytest.mark.parametrize(
    "reason",
    [
        "wrong_link",
        "check_revision",
        "check_identifier",
        "check_title",
        "check_claim",
        "check_uart_pins",
        "check_printer_commands",
    ],
)
def test_link_warning_is_kept_in_results_reads_and_file_records(live, store, reason):  # noqa: F811
    args = {"collections": [CENTER], "filters": {"path": GUIDE}}
    c = tool(live, "search", **args)["results"][0]["citation"]
    policy = GuideReview({GUIDE: {c["sha256"]: reason}})
    with session(create_app(replace(store, guide_review=policy))) as h:
        catalog = center.directory(tool(h, "docs_center"))
        assert catalog["with_notices"] == 1 and catalog["indexed"] == catalog["total"] == 2
        row = query.evidence(tool(h, "search", **args)["results"][0])
        assert row["review_required"] and row["citation"]["guide_notice"] == reason
        for name in ("search", "find_files"):
            auto = tool(h, name, collections=[CENTER], q="Magnolia Arduino 快速上手教程")
            examples = [r.get("citation", r)["asset_id"] for r in auto["results"]]
            if reason in {"check_title", "check_claim", "check_uart_pins", "check_printer_commands"}:
                assert c["asset_id"] not in examples
            elif reason == "wrong_link":
                assert c["asset_id"] in examples
        ref = {k: c[k] for k in ("doc_id", "revision", "asset_id")}
        read = tool(h, "read", **ref)
        assert read["citation"]["guide_notice"] == reason and read["text"] == BODY
        detail = fetch_original.file_results(tool(h, "find_files", **args))["results"][0]
        assert detail["guide_notice"] == reason and detail["review_required"]
        assert h.get("/api/v1/files/" + ref["asset_id"] + "/original").content == BODY.encode()


def test_product_advisory_does_not_hold_facts_or_follow_another_revision():
    path = "static/zh_CN/example.md"
    policy = GuideReview({path: {"a" * 64: "wrong_link"}})
    asset = {"collection": "products-docs", "path": path, "sha256": "a" * 64, "parse_status": "ready"}
    reviewed = policy.project(asset)
    assert reviewed == asset | {"guide_notice": "wrong_link"}
    assert fetch_original.guide_fields(reviewed) == {"guide_notice": "wrong_link"}
    other = asset | {"sha256": "b" * 64}
    assert policy.project(other) is other


def test_preview_pins_affected_decisions_and_keeps_original_bytes(source, client, store):  # noqa: F811
    bundle = source({A: ZH, B: EN})
    open_preview = refresh(store, bundle)
    updated = replace(store, guide_review=GuideReview({A: {"0" * 64: "wrong_title"}}))
    held = refresh(updated, bundle)
    assert held["held_for_review"][0]["path"] == A
    assert held["held_for_review"][0]["reason"] == "changed"
    assert held["preview_sha256"] != open_preview["preview_sha256"]
    with pytest.raises(HTTPException):
        refresh(updated, bundle, expected=open_preview["preview_sha256"])
    refresh(updated, bundle, expected=held["preview_sha256"])
    assert data(updated)[A]["sha256"] == held["held_for_review"][0]["sha256"]
    assert refresh(updated, bundle)["unchanged"] == 2
