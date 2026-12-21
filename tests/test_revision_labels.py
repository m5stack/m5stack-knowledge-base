"""Offline and synthetic transport checks for the supplemental mixed-revision acceptance."""

import json
from itertools import pairwise

import httpx
import pytest
from fastapi import HTTPException

from benchmarks import check_labels
from benchmarks import check_revision_labels as labels
from kb.app import create_app
from kb.client.fetch_original import Failure
from tests.test_lan import HOST, session
from tests.test_models import seed

SOURCE = """# Board Seven <!-- internal markup -->

## 规格参数
| 规格 | 参数 |
| --- | --- |
| 产品重量 | 18g |
| 产品尺寸 | 4 x 5 x 6mm |
"""


def example(*, changed=False, number=1):
    item = labels.Page(
        path="sample.md",
        product="Board Seven",
        sku="D-007",
        series="Demo",
        sha256=labels.digest(SOURCE),
    )
    previous = item.model_copy(update={"sha256": "d" * 64}) if changed else item
    return labels.guide(number, item, previous, SOURCE)


def reply(p):
    f = p.rows[0]
    return {
        "outcome": "found",
        "retrieval": {"route": "local", "requested": "local", "judge": False, "embedding": False},
        "results": [
            {
                "type": "fact",
                "origin": "spec",
                "product": p.page.product,
                "sku": p.page.sku,
                "value": f.value,
                "attribute": f.label,
                "snippet": f.label + " | " + f.value,
                "title": "Board Seven › 规格参数 › 产品重量",
                "title_source": {
                    "document": "Board Seven",
                    "source": "h1",
                    "document_line": 1,
                    "section": "规格参数",
                    "section_line": 3,
                    "field": "产品重量",
                },
                "citation": {
                    "collection": labels.COLLECTION,
                    "source_rev": p.revision,
                    "sha256": p.page.sha256,
                    "sku": p.page.sku,
                    "asset_id": "asset_demo",
                    "doc_id": "doc_demo",
                    "revision": 2,
                    "line_start": 6,
                    "line_end": 6,
                    "column": 2,
                },
            }
        ],
    }


def test_unchanged_product_prefers_original_bytes_and_keeps_frozen_check_separate():
    old, new = example(), example(changed=True)
    assert old.revision == labels.REVISION and new.revision == labels.CURRENT
    for p in (old, new):
        body = reply(p)
        f = p.rows[0]
        assert labels.assess(body, p, f)[0] == "first_cell"
        assert check_labels.assess(body, p.page, f.line, f.label, f.value) == (
            "first_cell" if p is old else "other_source"
        )
    sku = old.page.model_copy(update={"sku": "D-007/D-007-V2"})
    assert labels.guide(1, sku, old.page, SOURCE).revision == labels.CURRENT


def test_cases_and_balanced_smoke_are_stable(tmp_path):
    pages = [example(), example(changed=True, number=2)]
    cases = list(labels.manifest(pages))
    assert len(cases) == 4
    assert cases[0]["title"] == "Board Seven"
    assert cases[0]["line_sha256"] == labels.digest("| 产品重量 | 18g |")
    assert cases[1]["line"] == 7 and cases[1]["question"] == "Board Seven 的产品尺寸是什么？"
    preview = labels.sample(pages, 2)
    assert [(p.revision, len(p.rows)) for p in preview] == [(labels.CURRENT, 1), (labels.REVISION, 1)]
    assert labels.sample(pages, 3) == labels.sample(pages, 3)
    assert sum(len(p.rows) for p in labels.sample(pages, 3)) == 3
    with pytest.raises(ValueError):
        labels.sample(pages, 5)
    path = tmp_path / "cases.jsonl"
    labels.write(path, "".join(labels.canonical(c) + "\n" for c in cases))
    assert labels.digest(path.read_bytes()) == labels.summary(pages)["cases_sha256"]
    with pytest.raises(FileExistsError):
        labels.write(path, "replacement")


def test_wrong_manifest_and_modified_page_are_rejected_before_traffic(tmp_path, monkeypatch):
    path = tmp_path / "products.json"
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="manifest"):
        labels._load(tmp_path, labels.CURRENT)
    bundle = tmp_path / "pages"
    bundle.mkdir()
    (bundle / "sample.md").write_text(SOURCE + "extra", encoding="utf8")
    monkeypatch.setattr(labels, "_load", lambda folder, rev: [example().page])
    with pytest.raises(HTTPException, match="digest"):
        labels.corpus(tmp_path, tmp_path)


def test_offline_smoke_export_keeps_real_line_anchors_without_any_connection(tmp_path, monkeypatch):
    pages = [example(), example(changed=True, number=2)]
    monkeypatch.setattr(labels, "corpus", lambda old, new: pages)
    monkeypatch.setattr(labels, "client", lambda **kwargs: pytest.fail("unexpected connection"))
    path, evidence = tmp_path / "report.json", tmp_path / "fields.jsonl"
    args = [
        "old",
        "new",
        "--offline",
        "--sample",
        "2",
        "--output",
        str(path),
        "--manifest",
        str(evidence),
    ]
    assert labels.main(args) == 0
    report = json.loads(path.read_bytes())
    assert report["mode"] == "source_only" and "passed" not in report
    assert report["total"] == 2 and report["cases_sha256"] == labels.digest(evidence.read_bytes())
    assert {json.loads(line)["source_rev"] for line in evidence.read_bytes().splitlines()} == {
        labels.CURRENT,
        labels.REVISION,
    }
    assert labels.main(args) == 2
    assert json.loads(path.read_bytes()) == report


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("sku", "D-007-V2", "identity"),
        ("product", "Board Eight", "identity"),
        ("value", "19g", "different_cell"),
        ("snippet", "same field", "different_cell"),
        ("title", "Weight", "wrong_title"),
        ("title_source", {}, "wrong_title"),
        ("citation.source_rev", labels.REVISION, "wrong_source"),
        ("citation.sha256", "a" * 64, "wrong_source"),
        ("citation.asset_id", "../bad", "wrong_source"),
        ("citation.revision", True, "wrong_source"),
        ("citation.line_start", 5, "wrong_position"),
        ("citation.column", 3, "wrong_position"),
    ],
)
def test_first_hit_must_identify_one_exact_table_cell(field, value, reason):
    p = example(changed=True)
    packet = reply(p)
    row = packet["results"][0]
    if field.startswith("citation."):
        row["citation"][field.partition(".")[2]] = value
    else:
        row[field] = value
    assert labels.assess(packet, p, p.rows[0]) == (reason, None)


@pytest.mark.parametrize("outcome", ["conflict", "ambiguous", "insufficient_evidence", "not_found"])
def test_explain_abstentions_without_credit(outcome):
    packet = reply(p := example())
    packet["outcome"] = outcome
    assert labels.assess(packet, p, p.rows[0]) == (outcome, None)


def test_no_credit_for_alternate_route_or_degraded_body():
    p = example()
    data = reply(p)
    data["retrieval"]["judge"] = True
    assert labels.assess(data, p, p.rows[0]) == ("wrong_route", None)
    data["degraded"] = True
    assert labels.assess(data, p, p.rows[0]) == ("degraded", None)
    assert labels.assess(None, p, p.rows[0]) == ("protocol_difference", None)


def test_pacing_is_global_without_catch_up():
    t = [0.0]

    def clock():
        return t[0]

    def pause(seconds):
        t[0] += seconds

    budget = labels.Budget(40, clock, pause)
    timestamps = []
    for i in range(90):
        if i == 20:
            t[0] += 1.25
        budget.wait()
        timestamps.append(clock())
    assert min(b - a for a, b in pairwise(timestamps)) >= 1 / 40 - 1e-12
    assert budget.calls == 90
    with pytest.raises(ValueError):
        labels.Budget(60)


@pytest.mark.parametrize("guest", [False, True])
def test_live_read_covers_titles_and_all_cells_once_per_page(client, key, store, monkeypatch, guest):
    p = example()
    seed(store, text=SOURCE, source_rev=p.revision)
    if guest:
        monkeypatch.setenv("KB_LAN_HOSTS", HOST)
        monkeypatch.setenv("KB_LAN_NETWORKS", session.__defaults__[0] + "/32")
        monkeypatch.setenv("KB_LAN_COLLECTIONS", labels.COLLECTION)
        with session(create_app(store)) as http:
            report = labels.evaluate(http, [p], rate=59, lan=True, all_readable=True)
    else:
        client.headers.update(
            key(
                scopes=["search", "text.read"],
                search_collections=[labels.COLLECTION],
                text_collections=[labels.COLLECTION],
            )
        )
        report = labels.evaluate(client, [p], rate=59)
    assert report["passed"] == report["total"] == 2
    assert report["read_pages"] == {"verified": 1}
    assert report["requests"] == 7
    assert report["other"] == []


def test_scope_check_precedes_all_questions(client, key):
    client.headers.update(key(scopes=["search"], search_collections=[labels.COLLECTION]))
    with pytest.raises(Failure):
        labels.evaluate(client, [example()])
    with pytest.raises(Failure):
        labels.evaluate(client, [example()], lan=True)


def test_two_pins_for_the_same_page_fail_even_if_each_cell_is_correct(monkeypatch):
    p = example()
    monkeypatch.setattr(labels, "authorize", lambda *args: None)
    monkeypatch.setattr(labels, "pair", lambda *args: {})
    monkeypatch.setattr(
        labels, "assess", lambda packet, page, field: ("first_cell", {"revision": field.line})
    )
    monkeypatch.setattr(labels, "verify_text", lambda *args: pytest.fail("untrusted source read"))
    report = labels.evaluate(None, [p])
    assert report["passed"] == 0 and report["counts"] == {"mixed_revisions": 2}


def test_mcp_text_is_verified_and_service_error_content_is_not_echoed(monkeypatch, capsys):
    p = example()

    def malformed(req):
        if req.url.path == "/api/v1/me":
            return httpx.Response(
                200,
                json={
                    "scopes": ["text.read", "search"],
                    "text_collections": [labels.COLLECTION],
                    "search_collections": [labels.COLLECTION],
                },
            )
        if req.url.path == "/api/v1/search":
            return httpx.Response(200, json=reply(p))
        message = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {
                    "isError": False,
                    "content": [{"text": json.dumps({"unexpected": "DO_NOT_PRINT"})}],
                    "structuredContent": reply(p),
                },
            },
        )

    monkeypatch.setattr(labels, "corpus", lambda old, new: [p])
    monkeypatch.setattr(
        labels,
        "client",
        lambda **kw: httpx.Client(
            base_url="https://library.example.test", transport=httpx.MockTransport(malformed)
        ),
    )
    assert labels.main(["before", "after"]) == 2
    streams = capsys.readouterr()
    assert not streams.out and json.loads(streams.err) == {"error": "invalid_mcp_text"}


def test_transport_disagreement_or_stale_page_never_passes(monkeypatch):
    p = example()
    payload = reply(p)

    def server(req):
        if req.url.path == "/api/v1/search":
            return httpx.Response(200, json=payload)
        c = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": c["id"],
                "result": {"isError": False, "structuredContent": {}, "content": [{"text": "{}"}]},
            },
        )

    with httpx.Client(
        base_url="https://library.example.test", transport=httpx.MockTransport(server)
    ) as http:
        assert labels.pair(http, labels.Budget(59), {"q": "test"}) is None
    pin = labels.assess(payload, p, p.rows[0])[1]
    source = payload["results"][0]["citation"]
    cited = {**source, "line_start": 1, "line_end": 7}
    section = {"citation": cited, "offset": 0, "text": SOURCE.rstrip("\n"), "total": len(SOURCE)}
    monkeypatch.setattr(labels, "pair", lambda *args: {"outcome": "found", "read": section})
    assert labels.verify_text(None, None, p, pin) == "verified"
    section["text"] = SOURCE.replace("18g", "17g").rstrip("\n")
    assert labels.verify_text(None, None, p, pin) == "read_mismatch"
    section["text"] = SOURCE.rstrip("\n")
    cited["asset_id"] = "asset_other"
    assert labels.verify_text(None, None, p, pin) == "read_mismatch"
