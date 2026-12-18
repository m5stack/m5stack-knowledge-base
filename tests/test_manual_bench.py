"""End-to-end checks for multi-product references without public docs or network."""

import hashlib
import json

import pytest

from benchmarks import check_manual_refs as check
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run

SOURCE = "component fixture"
PART = "PX822"
LINK = f"- [{PART}](https://docs.example.invalid/manuals/{PART}.pdf)"
MODELS = [("Scope Drive", "B391"), ("Scope Drive-X", "B391-X")]


def make():
    pages = []
    for index, (product, sku) in enumerate(MODELS):
        lines = [f"# {product}", "", "## 数据手册", "", *[""] * index, LINK, ""]
        data = "\r\n".join(lines).encode()
        pages.append(
            (
                {
                    "product": product,
                    "sku": sku,
                    "evidence_path": f"boards/{sku}.md",
                    "evidence_line": len(lines) - 1,
                    "evidence_sha256": hashlib.sha256(data).hexdigest(),
                },
                data,
            )
        )
    item = {
        "path": f"shared/{PART}/{PART}.pdf",
        "reference_only": True,
        "metadata": {
            "kind": "datasheet",
            "subject": PART,
            "role": "component",
            "product_sources": [s for s, _ in pages],
            "related_products": [s["product"] for s, _ in pages],
        },
    }
    return item, pages


@pytest.fixture
def enrolled(store, client, key):
    grant = key(
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=["products-docs"],
    )
    item, pages = make()
    cases = tuple(check.evidence(s, item, raw)[0] for s, raw in pages)
    with store.connect() as db, transaction(db):
        for page, raw in pages:
            path = page["evidence_path"]
            meta = {
                "path": path,
                "product": page["product"],
                "sku": page["sku"],
                "source_rev": check.DOCS,
            }
            publish(db, "products-docs", page["sku"], meta, stage(store, path, raw))
        publish(
            db,
            "datasheets",
            "common",
            dict(item["metadata"], path=item["path"], source=SOURCE, source_rev=check.DOCS),
            None,
        )
    assert run(store, once=True) == {"ready": 2}
    client.headers.update(grant)
    return client, check.Manual(SOURCE, item, cases)


def test_manual_replay_requires_each_page_and_immutable_original_status(enrolled):
    client, manual = enrolled
    report = check.evaluate(client, [manual])
    assert report["status"] == "PASS"
    assert report["requests"] == 37 and report["checks"]["download_410"] == {"http": 1, "total": 1}
    for name in (
        "source_line",
        "product_filter",
        "sku_filter",
        "mixed_identity",
        "sku_question",
        "product_question",
    ):
        assert report["checks"][name] == {"http": 2, "mcp": 2, "same": 2, "total": 2}


@pytest.mark.parametrize("mutation", ["sibling", "download", "source", "line", "no_source", "default"])
def test_report_cannot_pass_wrong_binding_or_leak_input(enrolled, monkeypatch, mutation):
    client, manual = enrolled
    original = check.Run.pair

    def changed(self, tool, args):
        pair = original(self, tool, args)
        if tool == "read" and mutation == "line" and pair[0]:
            pair[0]["text"] = "Other line"
        if tool == "get_original_file" and pair[1]:
            detail = pair[1]
            pages = detail["source_citations"]
            if mutation == "sibling":
                pages[0]["citation"] = pages[1]["citation"]
            if mutation == "source":
                pages[0]["citation"]["source_rev"] = "later"
            if mutation == "no_source":
                pages.pop()
            if mutation == "download":
                detail["links"] = {"original": "fake-path"}
            if mutation == "default":
                detail["source_citation"] = pages[0]["citation"]
        return pair

    monkeypatch.setattr(check.Run, "pair", changed)
    report = check.evaluate(client, [manual])
    assert report["status"] == "FAIL" and report["passed"] == 0
    assert ("source_line" if mutation == "line" else "detail") in report["failed_rows"][1]
    if mutation != "line":
        assert report["checks"]["download_410"]["http"] == 0
    for private in [
        PART,
        "Scope Drive",
        "B391",
        "https://",
        "Other line",
        "fake-path",
        manual.pages[0].sha,
    ]:
        assert private not in json.dumps(report)


def test_invalid_plan_never_contacts_service(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad"
    bad.write_text('{"sources":[]}')
    monkeypatch.setattr(check, "client", lambda: pytest.fail("unexpected transport"))
    assert check.main([str(bad), str(bad), "--docs", str(tmp_path), "--live"]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "ERROR", "error": "input_or_service"}
