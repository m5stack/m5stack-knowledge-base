"""Set KB_MANUALS_DIR to the three staged originals for real offline acceptance."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from benchmarks.check_originals import evaluate
from benchmarks.replay_files import service
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from kb.importer import Source, import_plan, sync
from kb.originals import ASSET, as_asset
from kb.worker import run
from ops import prepare_manuals as manuals
from ops.fetch_original import Failure, metadata


@pytest.fixture(scope="module")
def docs():
    root = Path(__file__).resolve().parents[2] / "nuxt-m5-docs"
    if not (root / ".git").exists():
        pytest.skip("Local public docs repository unavailable")
    try:
        manuals.git(root, "cat-file", "-e", manuals.DOCS + "^{commit}")
    except subprocess.CalledProcessError:
        pytest.skip("Local public docs repository lacks the pinned revision")
    return root


def test_fixed_links_on_each_public_page(docs):
    pages = manuals.public_pages(docs)
    entries, lines = manuals.references(pages)
    assert len(entries) == 11
    assert lines == {
        "AXP2101": {"CoreS3": 319, "CoreS3-SE": 240, "CoreS3-Lite": 289, "StackChan": 267},
        "BM8563": {"CoreS3": 318, "CoreS3-SE": 239, "CoreS3-Lite": 288, "StackChan": 268},
        "AW9523B": {"CoreS3": 321, "CoreS3-SE": 242, "CoreS3-Lite": 291, "StackChan": 269},
    }
    # A model name beside a different PDF cannot extend an applicability relation.
    pages["StackChan"][266] = pages["StackChan"][266].replace("V1.0_en.pdf", "previous.pdf")
    with pytest.raises(ValueError, match="reference"):
        manuals.references(pages)


@pytest.mark.parametrize("part", manuals.MANUALS)
def test_digest_precedes_pdf_parsing(part, monkeypatch):
    monkeypatch.setattr(manuals, "PdfReader", lambda *a: pytest.fail("Unverified bytes parsed"))
    with pytest.raises(ValueError, match="mismatch"):
        manuals.check_pdf(bytes(manuals.MANUALS[part].size), part)


def test_absent_inputs_publish_no_plan(docs, tmp_path):
    out = tmp_path / "bundle"
    with pytest.raises(FileNotFoundError):
        manuals.prepare(out, docs, tmp_path)
    assert not out.exists()


def baseline(source):
    # Reconstruct the pilot's original eleven reference-only records.
    entries = []
    for entry in source["entries"]:
        attrs = entry["metadata"]
        entries.append(
            {
                "path": entry["path"],
                "reference_only": True,
                "metadata": {
                    "kind": "datasheet",
                    "product": "CoreS3",
                    "sku": "K128",
                    "role": "component",
                    "subject": attrs["subject"],
                    "evidence_path": manuals.PAGE,
                    "evidence_line": attrs["evidence_line"],
                },
            }
        )
    return Source(
        collection="datasheets",
        source="CoreS3 component references",
        source_rev=manuals.DOCS,
        entries=entries,
    )


def current(store):
    with store.connect() as db:
        rows = db.execute(ASSET + " AND revision=current_revision AND collection='datasheets'")
        return {item["subject"]: item for item in map(as_asset, rows)}


def seed(root, docs, originals):
    bundle = root / "bundle"
    report = manuals.prepare(bundle, docs, originals)
    plan = bundle / "plan.json"
    for path in [plan, bundle / "report.json"]:
        assert all(v not in path.read_text() for v in ("://", str(originals), str(root), str(docs)))
    assert report["distribution_permission"] == "unconfirmed"
    assert report["manuals"]["AXP2101"]["checked_text_pages"] == []
    assert report["manuals"]["BM8563"]["checked_text_pages"] == [1, 2, 18]
    assert report["manuals"]["AW9523B"]["checked_text_pages"] == [1, 19, 22]
    for spec in manuals.MANUALS.values():
        copied = bundle / "manuals" / "K128" / spec.filename
        assert copied.stat().st_mode & 0o077 == 0
        assert copied.read_bytes() == (originals / spec.filename).read_bytes()

    store = Store(root / "store")
    bootstrap(store)
    old = baseline(json.loads(plan.read_text())["sources"][0])
    initial = sync(store, old, root)
    before = current(store)
    assert initial["changed"] == initial["references"] == len(before) == 11
    (first,) = import_plan(store, plan)
    (again,) = import_plan(store, plan)
    assert first["registered"] == 11 and first["changed"] == 3 and first["references"] == 8
    assert again["changed"] == 0 and first["snapshot"] == again["snapshot"] != initial["snapshot"]
    assert len(current(store)) == 11
    for part, row in current(store).items():
        assert row["doc_id"] == before[part]["doc_id"]
        if part in manuals.MANUALS:
            assert row["revision"] == 2 and row["asset_id"] != before[part]["asset_id"]
        else:
            assert row["revision"] == 1 and row["asset_id"] == before[part]["asset_id"]
    with pytest.raises(HTTPException) as denied:
        sync(store, old, root)
    assert denied.value.status_code == 409

    # Same public revision as the pilot, no synthetic documents or chips.
    products = Source(
        source="Product evidence",
        source_rev=manuals.DOCS,
        collection="products-docs",
        connector="git",
        root=str(docs),
        entries=[
            {"path": path, "sha256": sha, "metadata": {"product": name, "locale": "zh_CN"}}
            for name, (path, sha) in manuals.PAGES.items()
        ],
    )
    sync(store, products, root)
    assert run(store, once=True) == {"ready": 6, "failed": 1}
    return store, plan, before


def check_files(svc, mcp, prior):
    def find(q, **kwargs):
        return metadata(svc, mcp, "find_files", dict(q=q, collections=["datasheets"], **kwargs))

    many = find("CoreS3 数据手册", limit=1)
    assert many["outcome"] == "ambiguous" and many["total"] == 11 and many["next_cursor"]
    assert "links" not in many["results"][0]
    assert len(find("CoreS3 数据手册", selection="list")["results"]) == 11
    chosen = {}
    for part, spec in manuals.MANUALS.items():
        for product in manuals.PAGES:
            result = find(f"{product} {part} 手册")
            assert result["outcome"] == "found" and result["total"] == 1
            row = result["results"][0]
            assert row["sha256"] == spec.sha256 and row["doc_id"] == prior[part]["doc_id"]
            assert row["asset_id"] == chosen.setdefault(part, row)["asset_id"]
            assert row["availability"] == "available"
        old = metadata(svc, mcp, "get_original_file", {"asset_id": prior[part]["asset_id"]})
        assert old["revision"] == 1 and old["availability"] == "reference_only" and "links" not in old
    traced = find("找 CoreS3 管供电的芯片手册", evidence_collections=["products-docs"])
    assert [hop["outcome"] for hop in traced["trace"]] == ["not_found", "found", "found"]
    assert traced["evidence"][0]["citation"]["line_start"] == 75
    assert traced["results"][0]["asset_id"] == chosen["AXP2101"]["asset_id"]
    assert traced["results"][0]["evidence_line"] == 319
    return chosen


def check_pages(svc, mcp, chosen):
    def search(part, q):
        body = {"q": q, "collections": ["datasheets"], "filters": {"subject": part}}
        if mcp:
            return metadata(svc, True, "search", body)
        return svc.post("/api/v1/search", json=body).raise_for_status().json()

    for part, q, page in (("BM8563", "OSCI", 2), ("AW9523B", "Input_Port0", 19)):
        result = search(part, q)
        assert result["outcome"] == "found"
        cite = next(
            r["citation"]
            for r in result["results"]
            if r["citation"]["page"] == page and q in r["snippet"]
        )
        assert cite["asset_id"] == chosen[part]["asset_id"] and cite["revision"] == 2
        assert cite["sha256"] == manuals.MANUALS[part].sha256
    protected = chosen["AXP2101"]
    assert protected["parse_status"] == "failed"
    result = search("AXP2101", "AXP2101")
    assert result["results"] == [] and result["index_status"] == {"failed": 1}
    if mcp:
        with pytest.raises(Failure) as denied:
            metadata(svc, True, "read", {"doc_id": protected["doc_id"], "revision": 2})
        assert denied.value.report["status"] == 409
    else:
        assert svc.get(f"/api/v1/docs/{protected['doc_id']}/revisions/2/text").status_code == 409


def test_real_manuals_in_isolated_store(docs):
    supplied = os.getenv("KB_MANUALS_DIR")
    if not supplied:
        pytest.skip("Real originals are opt-in. Set KB_MANUALS_DIR to the private fixture directory.")
    with tempfile.TemporaryDirectory() as work:
        store, plan, before = seed(Path(work), docs, Path(supplied).resolve())
        with store.connect() as db, transaction(db):
            reader = issue(
                db,
                Policy(
                    name="local",
                    scopes=["files.read", "search", "text.read"],
                    files_collections=["datasheets", "products-docs"],
                    search_collections=["datasheets", "products-docs"],
                    text_collections=["datasheets"],
                ),
                actor="local",
            )
            restricted = issue(
                db,
                Policy(name="catalog", scopes=["files.read"], files_collections=["datasheets"]),
                actor="local",
            )
        with service(store, live=True) as svc:
            for mcp in (False, True):
                svc.headers["Authorization"] = "Bearer " + reader["token"]
                summary = evaluate(svc, plan, mcp=mcp)
                assert summary["downloads"] == 3 and summary["references"] == 8
                assert summary["verified_bytes"] == 3319481
                chosen = check_files(svc, mcp, before)
                check_pages(svc, mcp, chosen)
                svc.headers["Authorization"] = "Bearer " + restricted["token"]
                trace = metadata(svc, mcp, "find_files", {"q": "找 CoreS3 管供电的芯片手册"})
                assert trace["outcome"] == "not_found" and "evidence" not in trace
                item = metadata(
                    svc, mcp, "get_original_file", {"asset_id": chosen["AXP2101"]["asset_id"]}
                )
                assert not {"evidence_line", "evidence_path", "evidence_collection"}.intersection(item)
