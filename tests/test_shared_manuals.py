"""Validate shared URLs and page-local references in a disposable store."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from kb import importer, worker
from ops import expand_shared_manuals as shared

base = shared.base


def board(suffix, directory, *, part="XY740", target=123):
    name = "Sensor" + suffix
    sku = "T144" + suffix
    path = f"static/zh_CN/unit/{name}.md"
    host = "https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com"
    image = f"{host}/{directory}/{sku}_01.jpg"
    text = f"""# {name}
<span class="product-sku">SKU:{sku}</span>
<PictureViewer>
<img src="{image}">
</PictureViewer>
## 规格参数
| 规格 | 参数 |
| --- | --- |
| 传感器 | {part} |
## 数据手册
- [{part}]({host}/{target}/{part}_datasheet.pdf)
"""
    return base.Page(name, sku, path, image, text.encode())


def edit(p, old, new):
    assert old.encode() in p.data
    return replace(p, data=p.data.replace(old.encode(), new.encode()))


def test_one_shared_entry_and_one_distinct_anchor_for_each_product():
    a, b = board("", 123), board("-A", 124)
    entries, proofs, summary = shared.select_shared([b, a], [])
    assert len(entries) == 1 and summary["product_bindings"] == 2
    entry = entries[0]
    assert entry["reference_only"] is True and entry["path"] == "shared/XY740/XY740_datasheet.pdf"
    meta = entry["metadata"]
    assert set(meta) == {"kind", "subject", "role", "related_products", "product_sources"}
    assert meta["related_products"] == ["Sensor", "Sensor-A"]
    for item, p, proof in zip(meta["product_sources"], [a, b], proofs, strict=True):
        assert item == {
            "product": p.product,
            "sku": p.sku,
            "evidence_path": p.path,
            "evidence_line": 11,
            "evidence_sha256": base._sha(p.data),
        }
        assert proof["spec_line"] == 9 and proof["image_line"] == 4
        assert proof["directory_anchor"] is (p == a)
    assert len({r["url_sha256"] for r in proofs}) == 1
    assert not shared.select_shared([a, b], [next(base._links(a))])[0]


@pytest.mark.parametrize(
    "old,new",
    [
        ("# Sensor-A", "# Sensor-B"),
        ("SKU:T144-A", "SKU:T144"),
        ("T144-A_01", "T144-AX_01"),
        ("| XY740 |", "| XY740B |"),
        ("[XY740]", "[XY740B]"),
        ("[XY740]", "[XY740/XY740B]"),
        ("## 数据手册", "## 应用说明"),
        ("XY740_datasheet.pdf", "XY740_datasheet_en.pdf"),
        ("/123/XY740", "/124/XY740"),
    ],
)
def test_cannot_borrow_a_nearby_product_or_unrelated_source(old, new):
    a, b = board("", 123), board("-A", 124)
    assert not shared.select_shared([a, edit(b, old, new)], [])[0]


def test_incomplete_pair_no_owner_and_conflicting_third_use():
    a, b, c = board("", 123), board("-A", 124), board("-B", 125)
    assert not shared.select_shared([a], [])[0]
    assert not shared.select_shared([b, c], [])[0]
    assert not shared.select_shared([a, b, edit(c, "[XY740]", "[XY740/XY740B]")], [])[0]
    assert not shared.select_shared([a, b, board("-C", 127, target=127)], [])[0]
    assert not shared.select_shared([a, b, edit(c, "[XY740]", "[XY741]")], [])[0]
    entries, _, _ = shared.select_shared([a, b, edit(c, "| XY740 |", "| XY740B |")], [])
    assert entries[0]["metadata"]["related_products"] == ["Sensor", "Sensor-A"]


@pytest.mark.skipif(
    not os.getenv("KB_TEST_DOCS"), reason="Set KB_TEST_DOCS to the offline public repository"
)
def test_public_shared_source_selection(tmp_path, store, client, key):
    docs = Path(os.environ["KB_TEST_DOCS"])
    out = tmp_path / "shared"
    summary = shared.prepare(out, docs)
    assert (
        summary["pages"],
        summary["reference_only"],
        summary["products"],
        summary["product_bindings"],
    ) == (661, 14, 50, 51)
    assert summary["reserved"] == 11 and summary["single_urls_excluded"] == 21
    assert {p.name for p in out.iterdir()} == {"plan.json", "report.json"}
    plan = json.loads((out / "plan.json").read_text())["sources"][0]
    proofs = json.loads((out / "report.json").read_text())["proofs"]
    assert len(proofs) == 51 and len({p["url_sha256"] for p in proofs}) == 14
    assert plan["connector"] == "references" and plan["source"] != base.SOURCE
    assert "https://" not in json.dumps([plan, proofs])
    pages = {}
    for entry in plan["entries"]:
        assert entry["path"].startswith("shared/") and entry["reference_only"] is True
        assert "sha256" not in entry
        meta = entry["metadata"]
        assert set(meta) == {"kind", "subject", "role", "related_products", "product_sources"}
        assert meta["related_products"] == [s["product"] for s in meta["product_sources"]]
        assert len(meta["related_products"]) >= 2
        for src in meta["product_sources"]:
            pages[src["evidence_path"]] = {
                "path": src["evidence_path"],
                "sha256": src["evidence_sha256"],
                "metadata": {"product": src["product"], "sku": src["sku"], "role": "guide"},
            }
    source = importer.Source(
        source="review pages",
        collection="products-docs",
        source_rev=base.DOCS,
        root=str(docs.resolve()),
        connector="git",
        entries=list(pages.values()),
    )
    assert importer.sync(store, source, tmp_path)["changed"] == 50
    worker.run(store, once=True)
    (result,) = importer.import_plan(store, out / "plan.json")
    assert result["registered"] == result["references"] == result["changed"] == 14
    (unchanged,) = importer.import_plan(store, out / "plan.json")
    assert unchanged["changed"] == 0
    allowed = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=["datasheets"],
        text_collections=["products-docs"],
        search_collections=["products-docs"],
    )
    limited = key(scopes=["files.read"], files_collections=["datasheets"])

    def search(headers=allowed, q="", **filters):
        res = client.post("/api/v1/files/search", headers=headers, json={"q": q, "filters": filters})
        assert res.status_code == 200
        return res.json()

    for entry in plan["entries"]:
        meta = entry["metadata"]
        part = meta["subject"]
        whole = search(subject=part)["results"][0]
        assert whole["availability"] == "reference_only" and "links" not in whole
        assert "source_citation" not in whole and "product_sources" not in whole
        assert len(whole["source_citations"]) == len(meta["related_products"])
        hidden = search(headers=limited, subject=part)["results"][0]
        assert not {"source_citation", "source_citations", "product_sources"}.intersection(hidden)
        for link in meta["product_sources"]:
            for field in ("product", "sku"):
                response = search(subject=part, **{field: link[field]})
                assert response["total"] == 1 and response["outcome"] == "found"
                item = response["results"][0]
                assert item["asset_id"] == whole["asset_id"]
                cite = item["source_citation"]
                assert cite["line_start"] == cite["line_end"] == link["evidence_line"]
                assert cite["source_rev"] == base.DOCS and cite["sha256"] == link["evidence_sha256"]
                assert item["source_citations"] == [
                    {"product": link["product"], "sku": link["sku"], "citation": cite}
                ]
    assert search(subject="OV3660", product="TimerCamera-F", sku="U082-X")["total"] == 0
    assert search(subject="OV3660", product="TimerCamera-XL")["total"] == 0
    assert search(subject="OV3660", product="TimerCamera-X", version="v9")["total"] == 0
    assert search(q="TimerCamera-F 的摄像头手册", product="TimerCamera-X")["total"] == 0
    for name, line in (("TimerCamera", 121), ("TimerCamera-F", 134), ("TimerCamera-X", 141)):
        q = f"{name} 的摄像头数据手册"
        reply = search(q=q)
        assert reply["outcome"] == "found" and reply["results"][0]["subject"] == "OV3660"
        assert [step["step"] for step in reply["trace"]] == ["catalog", "facts", "component"]
        assert reply["results"][0]["source_citation"]["line_start"] == line
        packet = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "find_files", "arguments": {"q": q}},
        }
        mcp = client.post("/mcp", headers=allowed, json=packet).json()
        assert mcp["result"]["structuredContent"] == reply

    # A changed target cannot fall back to another product's link.
    path = "static/zh_CN/unit/TimerCamera-F.md"
    dest = tmp_path / path
    dest.parent.mkdir(parents=True)
    dest.write_text("# TimerCamera-F\n\nUpdated.\n")
    update = importer.Source(
        source=source.source,
        collection=source.collection,
        source_rev=source.source_rev,
        root=".",
        entries=[{"path": path, "metadata": pages[path]["metadata"]}],
    )
    assert importer.sync(store, update, tmp_path)["changed"] == 1
    worker.run(store, once=True)
    stale = search(subject="OV3660", product="TimerCamera-F")["results"][0]
    assert not {"source_citation", "source_citations"}.intersection(stale)
    sibling = search(subject="OV3660", product="TimerCamera-X")["results"][0]
    assert sibling["source_citation"]["line_start"] == 141
