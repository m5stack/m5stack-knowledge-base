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


@pytest.mark.parametrize(
    "method,first,last,digests",
    [
        (
            "VibratorHAT.set_duty",
            70,
            74,
            (
                "14e9ed8a165ede464deffa893dac9819947d3fef6d8388a655eb19c275e36596",
                "def28dba8a4606896a7f2e97cdd7c03d1dd80c1b7aa84c3933484b36fdd3867d",
            ),
        ),
        (
            "QRCodeModule.set_continuous_decode_delay",
            321,
            325,
            (
                "848d032f75e765bb265976c3b10bdd4ab9a8a0b96ac73995d5407e02ae95041d",
                "51fa4ec59a27532a9b585f62b4349f74a9d4256db4b9db5aeedeb4c154afa182",
            ),
        ),
    ],
)
def test_source_parameter_mismatch_in_both_editions(method, first, last, digests):
    for sha in digests:
        asset = {
            "sha256": sha,
            "availability": "available",
            "role": "api_reference",
            "collection": "uiflow2-docs",
        }
        for line in (first - 1, first, last, last + 1):
            item = {"line_start": line, "line_end": line}
            uiflow_review.annotate(item, asset)
            if line in (first, last):
                assert item["review_required"] is True
                assert item["method_notices"] == [
                    {"method": method, "line_start": first, "line_end": last, "reason": "conflict"}
                ]
            else:
                assert "method_notices" not in item


def test_warning_survives_both_protocols_and_does_not_edit_the_original(
    release,  # noqa: F811
    store,
    client,
    key,
    monkeypatch,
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


@pytest.mark.parametrize(
    "scenario", ["match", "text_denied", "different_commit", "absent", "different_line", "wrong_digest"]
)
def test_english_comparison_is_already_in_view(monkeypatch, scenario):
    first, second = "a" * 64, "b" * 64
    monkeypatch.setitem(uiflow_review._PAIRS, first, second)
    cited = {
        "collection": "uiflow2-docs",
        "source_rev": "b" * 40,
        "revision": 1,
        "line_start": 4,
        "line_end": 5,
    }
    warning = {"method": "Probe.readInt", "line_start": 4, "line_end": 6, "reason": "conflict"}
    zh = cited | {
        "asset_id": "translated",
        "sha256": first,
        "review_required": True,
        "method_notices": [warning],
    }
    en = cited | {"asset_id": "original", "doc_id": "source", "sha256": second}
    grants = SimpleNamespace(
        allowed=lambda scope: (
            {"uiflow2-docs"} if scope == "text.read" and scenario != "text_denied" else set()
        )
    )
    if scenario == "different_commit":
        en["source_rev"] = "a" * 40
    if scenario == "different_line":
        en["line_start"] = 5
    if scenario == "wrong_digest":
        en["sha256"] = "c" * 64
    rows = [{"citation": zh}]
    if scenario != "absent":
        rows.append({"citation": en})
    uiflow_review.pair(rows, grants)
    if scenario != "match":
        assert "english" not in warning
        return
    peer = guide_fields(zh)["method_notices"][0]["english"]
    assert peer == {
        "asset_id": "original",
        "doc_id": "source",
        "revision": 1,
        "sha256": second,
        "line_start": 4,
        "line_end": 4,
    }
    for wrong in (
        {"url": "forbidden"},
        {"line_start": 5, "line_end": 5},
        {"sha256": first},
        {"doc_id": ""},
    ):
        warning["english"] = peer | wrong
        with pytest.raises(Failure):
            guide_fields(zh)
