"""Strict component reference review. No manual or image downloads."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from kb import importer, worker
from ops import expand_manual_references as refs


def page(name="Gauge", sku="X812", part="MX702-A", asset_id=501):
    root = f"https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com/{asset_id}"
    cover = f"{root}/{sku}_01.jpg"
    text = f'''# {name}

<span class="product-sku">SKU:{sku}</span>

<PictureViewer>
<img src="{cover}">
</PictureViewer>

## 规格参数

| 规格 | 参数 |
| --- | --- |
| IMU | {part}，三轴加速度计 |

## 数据手册

- [{part} Datasheet]({root}/{part}_datasheet.pdf)
'''
    return refs.Page(name, sku, f"static/zh_CN/unit/{name}.md", cover, text.encode())


def edit(p, old, new):
    assert old in p.data.decode()
    return replace(p, data=p.data.replace(old.encode(), new.encode()))


def test_proof_binds_to_raw_page_and_distinct_lines():
    p = page()
    leads, shared, summary = refs.screen([p], [])
    assert not shared and summary["manual_pdf_links"] == 1
    assert len(leads) == 1
    proof = leads[0].proof()
    assert proof["subject"] == "MX702-A"
    assert proof["evidence_sha256"] == refs._sha(p.data)
    assert (proof["image_line"], proof["spec_line"], proof["heading_line"], proof["evidence_line"]) == (
        6,
        13,
        15,
        17,
    )
    assert proof["link_line_sha256"] == refs._sha(p.lines[16])
    assert "https://" not in json.dumps(proof)


@pytest.mark.parametrize(
    "old,new",
    [
        ("# Gauge", "# Gauge-Lite"),
        ("SKU:X812", "SKU:X812-A"),
        ("X812_01.jpg", "X812-A_01.jpg"),
        ("## 规格参数", "## 版本历史"),
        ("## 数据手册", "## 原理图"),
        ("## 数据手册", "<!--\n## 数据手册"),
        ("## 数据手册", "~~~markdown\n## 数据手册"),
        ("| MX702-A", "| MX702"),
        ("| MX702-A", "| MX702-A1"),
        ("| MX702-A", "| MX702-A-Lite"),
        ("| MX702-A", "| MX702-A/TR"),
        ("| MX702-A", "| 可选 MX702-A"),
        ("| MX702-A", "| [其他](MX702-A)"),
        ("- [MX702", "  - [MX702"),
        ("- [MX702", "![MX702"),
        ("[MX702-A Datasheet]", "[MX702]"),
        ("MX702-A_datasheet.pdf", "MX702_datasheet.pdf"),
        ("MX702-A_datasheet.pdf", "MX702-A-1_datasheet.pdf"),
        ("MX702-A_datasheet.pdf", "MX702-A_datasheet.pdf?download"),
        ("MX702-A_datasheet.pdf", "MX702-A_datasheet.pdf#page1"),
        ("MX702-A_datasheet.pdf", "MX702-A_datasheet.pdf.zip"),
        ("/501/MX702", "/502/MX702"),
        ("/501/MX702", "/501/%2e%2e/MX702"),
        ("(https://m5stack-doc.", "(http://m5stack-doc."),
        ("(https://m5stack-doc.", "(https://example.invalid/"),
    ],
)
def test_no_inference_from_partial_labels_wrong_sources_or_hidden_markup(old, new):
    assert not refs.screen([edit(page(), old, new)], [])[0]


def test_reject_alternative_pdfs_incompatible_subjects_and_shared_applicability():
    a = page()
    b = page("Other", "X811", asset_id=500)
    assert not refs.screen([a, b], [])[0]
    assert not refs.screen([a], [next(refs._links(b))])[0]
    assert not refs.screen([a, page("Other", part="MX711", asset_id=503)], [])[0]
    b = edit(b, "/500/MX702", "/501/MX702")
    single, shared, summary = refs.screen([a, b], [])
    assert single == [] and len(shared) == 1 and summary["shared_bindings_excluded"] == 2
    assert refs.screen([a, edit(b, "[MX702-A ", "[MX702-B ")], [])[:2] == ([], {})
    assert refs.screen([a, edit(b, "## 数据手册", "## 原理图")], [])[0] == []


def test_review_hash_and_destination_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(refs, "scan", lambda _: refs.screen([page()], []))
    with pytest.raises(ValueError, match="review mismatch"):
        refs.prepare(tmp_path / "out", tmp_path)
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(
    not os.getenv("KB_TEST_DOCS"), reason="Set KB_TEST_DOCS to the offline public repository"
)
def test_public_snapshot_import_and_bound_original_search(tmp_path, store, client, key):
    docs = Path(os.environ["KB_TEST_DOCS"])
    folder = tmp_path / "leads"
    summary = refs.prepare(folder, docs)
    assert (summary["pages"], summary["reference_only"], summary["products"]) == (661, 21, 18)
    assert (summary["shared_urls_excluded"], summary["reserved"]) == (35, 11)
    assert {p.name for p in folder.iterdir()} == {"report.json", "plan.json"}
    generated = json.loads((folder / "plan.json").read_text())["sources"][0]
    assert generated["connector"] == "references" and "root" not in generated
    entries = generated["entries"]
    assert len({e["path"] for e in entries}) == len(entries)
    pilot = refs.Page(
        "CoreS3", "K128", refs.PAGE, "", refs.read_git(docs, refs.DOCS, refs.PAGE, refs.LIMIT)
    )
    protected = [link for link in refs._links(pilot) if 312 <= link.line <= 322]
    existing = importer.Source(
        source="CoreS3 component references",
        source_rev=refs.DOCS,
        collection="datasheets",
        connector="references",
        entries=[
            {
                "path": "K128/" + r.filename,
                "reference_only": True,
                "metadata": {
                    "product": "CoreS3",
                    "sku": "K128",
                    "subject": r.label,
                    "kind": "datasheet",
                    "role": "component",
                    "evidence_path": refs.PAGE,
                    "evidence_line": r.line,
                },
            }
            for r in protected
        ],
    )
    assert importer.sync(store, existing, tmp_path)["changed"] == 11
    pages = {}
    for entry in entries:
        meta = entry["metadata"]
        assert entry["reference_only"] is True and "sha256" not in entry
        assert not {"version", "hardware_version", "related_products", "aliases"}.intersection(meta)
        assert meta["subject"].casefold() not in {link.label.casefold() for link in protected}
        assert meta["product"] != "CoreS3" and meta["sku"] != "K128"
        path = meta["evidence_path"]
        pages[path] = {
            "path": path,
            "sha256": meta["evidence_sha256"],
            "metadata": {
                "product": meta["product"],
                "sku": meta["sku"],
                "role": "guide",
            },
        }
    source = importer.Source(
        source="review pages",
        collection="products-docs",
        source_rev=refs.DOCS,
        root=str(docs.resolve()),
        connector="git",
        entries=list(pages.values()),
    )
    assert importer.sync(store, source, tmp_path)["changed"] == 18
    worker.run(store, once=True)
    (result,) = importer.import_plan(store, folder / "plan.json")
    assert result["registered"] == result["references"] == result["changed"] == 21
    (repeated,) = importer.import_plan(store, folder / "plan.json")
    assert repeated["changed"] == 0
    assert importer.sync(store, existing, tmp_path)["changed"] == 0
    allowed = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=["datasheets"],
        text_collections=["products-docs"],
        search_collections=["products-docs"],
    )
    limited = key(scopes=["files.read"], files_collections=["datasheets"])

    def search(headers=allowed, **payload):
        res = client.post("/api/v1/files/search", headers=headers, json=payload)
        assert res.status_code == 200
        return res.json()

    for entry in entries:
        meta = entry["metadata"]
        filters = {k: meta[k] for k in ("product", "sku", "subject", "kind")}
        response = search(filters=filters)
        assert response["outcome"] == "found" and response["total"] == 1
        result = response["results"][0]
        assert result["path"] == entry["path"] and result["availability"] == "reference_only"
        assert not result.get("sha256") and "links" not in result
        cite = result["source_citation"]
        assert cite["line_start"] == cite["line_end"] == meta["evidence_line"]
        assert cite["sha256"] == meta["evidence_sha256"] and cite["source_rev"] == refs.DOCS
        assert (
            client.get(f"/api/v1/files/{result['asset_id']}/original", headers=allowed).status_code
            == 410
        )
        restricted = search(headers=limited, filters=filters)["results"][0]
        assert not any(k.startswith("evidence_") or k == "source_citation" for k in restricted)
    for product, role, part in [
        ("Chain IMU", "IMU", "LSM6DS3TR-C"),
        ("Base M5GO Bottom2 v1.3", "麦克风", "LMD4020T261-OAC23"),
    ]:
        answer = search(q=role + " 数据手册", filters={"product": product})
        assert answer["outcome"] == "found" and answer["results"][0]["subject"] == part
        assert [s["step"] for s in answer["trace"]] == ["catalog", "facts", "component"]
    assert search(filters={"product": "CoreS3"}, selection="list")["total"] == 11
    assert search(filters={"product": "Chain IMU", "hardware_version": "v1.0"})["total"] == 0
    assert search(filters={"product": "Chain IMU", "sku": "U234"})["total"] == 0
