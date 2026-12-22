"""Pin method review warnings to the served bytes and cited line range."""

from types import SimpleNamespace

import pytest

from kb import uiflow_review, worker
from kb.client import read
from kb.client.fetch_original import Failure, guide_fields, metadata
from kb.client.query import evidence
from tests.test_uiflow_navigation import (
    answer,
    apply,
    release,  # noqa: F401
    source,
)


def test_warning_survives_both_protocols_and_does_not_edit_the_original(
    release,
    store,
    client,
    key,
    monkeypatch,  # noqa: F811
):
    apply(store, release("docs"))
    worker.run(store, once=True)
    client.headers.update(
        key(
            scopes=["search", "files.read", "text.read"],
            search_collections=[source.COLLECTION],
            files_collections=[source.COLLECTION],
            text_collections=[source.COLLECTION],
        )
    )
    first = answer(client)
    cite = first["citation"]
    original = "/api/v1/files/" + cite["asset_id"] + "/original"
    before = client.get(original).raise_for_status().content
    assert "method_notices" not in cite
    line = cite["line_start"]
    assert line > 1
    mark = {"method": "Probe.readInt", "line_start": line, "line_end": line + 1, "reason": "conflict"}
    monkeypatch.setitem(
        uiflow_review._REVIEWED, cite["sha256"], (("Probe.readInt", line, line + 1, "conflict"),)
    )
    flagged = answer(client)
    assert flagged["snippet"] == first["snippet"] and flagged["review_required"] is True
    assert evidence(flagged)["citation"]["method_notices"] == [mark]
    ident = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
    for mcp in (True, False):
        rec = metadata(client, mcp, "get_original_file", {"asset_id": cite["asset_id"]})
        assert rec["method_notices"] == [mark]
        args = SimpleNamespace(**ident, line=line, before=0, limit=30, offset=0, mcp=mcp)
        assert read.request(client, args)["citation"]["method_notices"] == [mark]
        args.line = 1
        args.limit = 1
        assert "method_notices" not in read.request(client, args)["citation"]
    assert client.get(original).raise_for_status().content == before


@pytest.mark.parametrize(
    "change",
    [
        {"role": "example"},
        {"collection": "products-docs"},
        {"availability": "unavailable"},
        {"sha256": "2" * 64},
    ],
)
def test_digest_and_scope_must_match(monkeypatch, change):
    monkeypatch.setitem(uiflow_review._REVIEWED, "1" * 64, (("Probe.readInt", 5, 7, "conflict"),))
    src = {
        "role": "api_reference",
        "collection": "uiflow2-docs",
        "sha256": "1" * 64,
        "availability": "available",
    }
    result = {}
    uiflow_review.annotate(result, src | change)
    assert not result


@pytest.mark.parametrize(
    "invalid",
    [
        {"line_start": True},
        {"line_start": 7},
        {"line_end": 2},
        {"reason": "untrusted"},
        {"method": "../../file"},
        {"url": "third-party"},
        {"reason": {}},
    ],
)
def test_client_rejects_malformed_or_unrelated_notices(invalid):
    item = {"method": "Probe.readInt", "line_start": 4, "line_end": 7, "reason": "conflict"}
    fields = {
        "collection": "uiflow2-docs",
        "sha256": "1" * 64,
        "line_start": 5,
        "line_end": 5,
        "review_required": True,
    }
    with pytest.raises(Failure):
        guide_fields({**fields, "method_notices": [item | invalid]})
    with pytest.raises(Failure):
        guide_fields({**fields, "collection": "products-docs", "method_notices": [item]})
