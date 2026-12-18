"""Run with KB_DRAWING_DOCS set to a local clone to reproduce the pinned offline review."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from kb.importer import import_plan
from ops import prepare_drawing_refs as refs

NAME = "Unit Probe-1A"
SKU = "U300-1A"
FILE = "U300-1A_SCH_Unit_Probe-1A_V0.3_20260320.pdf"
URL = refs.HOST + "302/" + FILE


def example(name=NAME, sku=SKU, url=URL, *, root="unit", series="传感器"):
    path = f"static/zh_CN/{root}/{sku}.md"
    page = {"path": path, "metadata": {"product": name, "sku": sku, "series": series}}
    text = (
        f'# {name}\n\n<span class="product-sku">SKU:{sku}</span>\n\n## 描述\n测试文档\n'
        f"\n## 原理图\n\n- [{name} 原理图 PDF]({url})\n\n<SchViewer>\n"
        f'<img src="{url.removesuffix(".pdf")}_page_01.png">\n</SchViewer>\n'
        f"\n## 数据手册\n- [芯片手册]({refs.HOST}200/IC.pdf)\n"
    )
    return page, text


def test_published_line_and_distinct_document_version():
    page, text = example()
    item, url_sha = refs.candidate(page, text)
    assert item["path"] == SKU + "/" + FILE and item["reference_only"] is True
    assert url_sha == hashlib.sha256(URL.encode()).hexdigest()
    assert item["metadata"] == {
        "kind": "schematic_pdf",
        "product": NAME,
        "subject": NAME,
        "sku": SKU,
        "series": "传感器",
        "role": "module",
        "version": "v0.3",
        "evidence_collection": "products-docs",
        "evidence_line": 10,
        "evidence_path": page["path"],
    }
    assert URL in text.splitlines()[item["metadata"]["evidence_line"] - 1]
    # A neighboring product description, date and SKU are not sources for a drawing version.
    plain = example(url=refs.HOST + "302/UnitProbe-1A_20261108.pdf")
    unversioned, _ = refs.candidate(plain[0], plain[1].replace("测试文档", "支持硬件 v5.6"))
    assert (
        "version" not in unversioned["metadata"] and "hardware_version" not in unversioned["metadata"]
    )


@pytest.mark.parametrize(
    "bad",
    [
        "U301_SCH_Unit_Probe-1A.pdf",
        "U300-1A_SCH_Unit_Probe-10A.pdf",
        "Sch_UnitProbe.pdf",
        "Sch_UnitProbe-1A-Lite.pdf",
        "U300-1A_schematic.pdf",
        "Sch_UnitProbe-1A_Adapter.pdf",
        "Sch_UnitProbe-1A_v0.1_v0.3.pdf",
        "Sch_UnitProbe-1A_V03.pdf",
        "Hat_Probe-1A.pdf",
        "Sch_UnitProbe-1A.pdf.zip",
    ],
)
def test_wrong_sku_rating_variant_revision_or_type(bad):
    with pytest.raises(refs.Excluded):
        refs.candidate(*example(url=refs.HOST + "302/" + bad))


@pytest.mark.parametrize(
    "bad",
    [
        URL.replace("https:", "http:"),
        URL.replace(refs.HOST, "https://example.invalid/"),
        URL.replace("/302/", ":444/302/"),
        URL + "?download=1",
        URL + "#page=4",
        URL.replace("/302/", "/archive/302/"),
        URL.replace("Unit", "%55nit"),
    ],
)
def test_only_a_plain_pdf_on_the_reviewed_official_host(bad):
    with pytest.raises(refs.Excluded):
        refs.candidate(*example(url=bad))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("## 原理图", "## 原理图说明"),
        ("## 原理图", "## 原理图\n## 原理图"),
        ("## 原理图", "<!--\n## 原理图"),
        ("## 原理图", "~~~md\n## 原理图"),
        ("## 原理图", "## 配件"),
        ("## 原理图", "## 原理图\n### 底座"),
        ("## 原理图", "## 原理图\n- [备选](other.pdf)"),
        ("<SchViewer>", "与其他产品共用\n<SchViewer>"),
        ("_page_01.png", "_older_page_01.png"),
        ('<img src="https://', '<img src="http://'),
        ("# " + NAME, "# Other"),
        ("SKU:" + SKU, "SKU:U301"),
        ("SKU:" + SKU, "SKU:U300/U301"),
        ("原理图 PDF]", "底座原理图 PDF]"),
        ("原理图 PDF]", "总体设计框图 PDF]"),
        ("[" + NAME + " 原理图 PDF]", "[Unit Probe-10A 原理图 PDF]"),
    ],
)
def test_ambiguous_section_or_unverified_page_identity(old, new):
    page, text = example()
    assert old in text
    with pytest.raises(refs.Excluded):
        refs.candidate(page, text.replace(old, new))


def test_no_borrowed_board_compatibility_or_pilot():
    for name, sku, file, root in [
        ("CoreS3", "K128", "Sch_M5_CoreS3_v1.0.pdf", "core"),
        ("Base DIN", "K004", "Sch_Base_DIN_V1.1.pdf", "base"),
        ("Unit Adapter", "U312", "Sch_Unit_Adapter.pdf", "unit"),
        ("Unit Probe For Board", "U313", "Sch_Unit_Probe_For_Board.pdf", "unit"),
        ("Unit Probe", "U102/U103", "Sch_Unit_Probe.pdf", "unit"),
        ("Unit Probe", "U102", "Sch_Unit_Probe.pdf", "accessory"),
    ]:
        with pytest.raises(refs.Excluded):
            refs.candidate(*example(name, sku, refs.HOST + "302/" + file, root=root, series="Core"))


def test_exact_product_edition_and_proven_version_only():
    url = refs.HOST + "33/SCH_Panel2_v1.1_2025-03-11.pdf"
    pg = example("Panel2 v1.1", "K104-V11", url, root="core", series="Core")
    item, _ = refs.candidate(*pg)
    assert item["metadata"]["role"] == "mainboard" and item["metadata"]["version"] == "v1.1"
    assert item["metadata"]["product"] == "Panel2 v1.1"
    assert "hardware_version" not in item["metadata"]
    for name, sku in [("Panel2 v1.2", "K104-V12"), ("Panel2 v1.1", "K104-V12"), ("Panel2", "K104-V11")]:
        with pytest.raises(refs.Excluded):
            refs.candidate(*example(name, sku, url, root="core", series="Core"))


@pytest.mark.parametrize(
    "other",
    [
        example("Other", "K123", url=URL, root="accessory"),
        example("Other", SKU, root="accessory"),
        example(NAME, "U301", url=refs.HOST + "202/another.pdf"),
        example(NAME + " v0.3", "U301", url=refs.HOST + "202/another.pdf"),
    ],
)
def test_exclude_shared_or_ambiguous_catalog_links_even_on_unsupported_page(other):
    entries, accepted, skipped = refs.review([(*example(), "x"), (*other, "y")])
    assert not entries and not accepted and len(skipped) == 2


def test_plan_is_declarative_replayable_and_never_copies_bytes(tmp_path, store, monkeypatch):
    page, text = example()
    raw = text.replace("\n", "\r\n").encode("utf-8-sig")
    row = {"name": NAME, "sku": SKU, "series": "传感器", "link": "/zh_CN/unit/" + SKU, "public": True}
    products = json.dumps({"Products": [row]}).encode()
    called = []

    def read(root, rev, path, limit):
        assert root == tmp_path and rev == refs.DOCS
        called.append(path)
        return {refs.CATALOG: products, page["path"]: raw}[path]

    monkeypatch.setattr(refs, "read_git", read)
    monkeypatch.setattr(refs, "EXPECTED", 1)
    out = tmp_path / "review"
    assert refs.prepare(out, tmp_path)["reference_only"] == 1
    assert called == [refs.CATALOG, page["path"]]
    assert {x.name for x in out.iterdir()} == {"report.json", "plan.json"}
    plan = out / "plan.json"
    source = json.loads(plan.read_text())["sources"][0]
    assert source["connector"] == "references" and source["source_rev"] == refs.DOCS
    assert source["entries"][0]["metadata"]["evidence_sha256"] == hashlib.sha256(raw).hexdigest()
    assert source["collection"] == "schematics" and "root" not in source
    assert all(
        "https://" not in p.read_text() and str(tmp_path) not in p.read_text() for p in out.iterdir()
    )
    with pytest.raises(FileExistsError):
        refs.prepare(out, tmp_path)
    store.migrate()
    (first,) = import_plan(store, plan)
    (repeated,) = import_plan(store, plan)
    assert first["changed"] == first["references"] == 1 and repeated["changed"] == 0
    assert repeated["snapshot"] == first["snapshot"] and not list((store.root / "sources").iterdir())
    with store.connect() as db:
        row = db.execute(
            "SELECT availability,sha256,size_bytes,parse_status,metadata FROM assets"
        ).fetchone()
        assert tuple(row)[:4] == ("reference_only", None, None, "skipped")
        assert json.loads(row["metadata"])["source_rev"] == refs.DOCS
    products = json.dumps({"Products": [{"public": False}]}).encode()
    with pytest.raises(ValueError, match="catalog"):
        refs.prepare(tmp_path / "partial", tmp_path)
    assert not (tmp_path / "partial").exists()


@pytest.mark.skipif(
    not os.getenv("KB_DRAWING_DOCS"), reason="Set KB_DRAWING_DOCS to a pinned local clone"
)
def test_pinned_public_review(tmp_path):
    out = tmp_path / "review"
    report = refs.prepare(out, Path(os.environ["KB_DRAWING_DOCS"]))
    assert report["public_pages"] == 661 and report["reference_only"] == 110
    assert sum(report["excluded"].values()) == 551
    assert (
        hashlib.sha256((out / "plan.json").read_bytes()).hexdigest()
        == "aaead1ce57a741284e8349382685b7ecf300b40f3d06c6c487e55f788117cf86"
    )
