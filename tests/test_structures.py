"""Synthetic files only, including the license, product page and binary triangles."""

import hashlib
import json
import os
import struct
from pathlib import Path

import pytest
from fastapi import HTTPException

from kb.db import transaction
from kb.importer import import_plan
from kb.originals import publish, stage
from kb.worker import run
from ops import prepare_structures as stl

NAME = "Unit Probe-1A"
SKU = "U300-1A"
PAGE = "static/zh_CN/unit/Unit_Probe.md"
PRODUCT = {"product": NAME, "sku": SKU, "series": "传感器"}
FOLDER = "Products/U300-1A_Unit_Probe-1A/Structures"
PATH = FOLDER + "/Unit_Probe-1A.stl"
PAGE_INFO = {"path": PAGE, "metadata": PRODUCT}
TEXT = (
    f'# {NAME}\n\n<span class="product-sku">SKU:{SKU}</span>\n\n## 描述\n样例\n\n'
    f"## 结构文件\n\n- [{NAME} 结构文件]({stl.HOST}tree/master/{FOLDER})\n\n"
    f'<StlViewer>\n  <StlItem src="{stl.HOST}blob/master/{PATH}" />\n</StlViewer>\n'
)
RAW = TEXT.replace("\n", "\r\n").encode("utf-8-sig")


def mesh(*, normal=1.0, x=1.0, z=-2.0):
    return bytes(80) + struct.pack("<I12fH", 1, normal, 0, 0, x, 0, 0, 0, 1, 0, 0, 0, z, 0)


def oid(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


TREE = {PATH: ("100644", "blob", oid(mesh()))}


def test_genuine_binding_and_binary_geometry():
    result, skipped = stl.review([(PAGE_INFO, RAW)], TREE)
    assert len(result) == 1 and not skipped
    ((entry, blob),) = result
    assert entry["path"] == PATH and blob == oid(mesh())
    assert entry["metadata"] == {
        **PRODUCT,
        "kind": "design_source",
        "role": "mechanical",
        "subject": NAME,
        "evidence_collection": "products-docs",
        "evidence_path": PAGE,
        "evidence_line": 13,
        "evidence_sha256": hashlib.sha256(RAW).hexdigest(),
        "evidence_source_rev": stl.DOCS,
        "license_ref": stl.LICENSE,
    }
    assert stl.DOCS != stl.MECH and stl.SOURCE != "M5_Hardware"
    assert stl.inspect_stl(mesh(), blob) == {
        "blob": blob,
        "sha256": hashlib.sha256(mesh()).hexdigest(),
        "size_bytes": 134,
        "triangles": 1,
        "bounds": [[0.0, 0.0, -2.0], [1.0, 1.0, 0.0]],
    }


@pytest.mark.parametrize(
    "before,after",
    [
        ("# Unit Probe-1A", "# Unit Probe-10A"),
        ("SKU:U300-1A", "SKU:U300-10A"),
        ("## 结构文件", "## 配件"),
        ("## 结构文件", "<!--\n## 结构文件"),
        ("## 结构文件", "```markdown\n## 结构文件"),
        ("</StlViewer>", "</StlViewer>\n<StlItem />"),
        ("tree/master", "tree/other"),
        ("blob/master", "blob/other"),
        ("https://github.com/", "https://example.invalid/"),
        ("m5stack/", "another/"),
        ("U300-1A_Unit", "U300-10A_Unit"),
        ("Unit_Probe-1A/Structures", "Unit_Probe-10A/Structures"),
        ("Unit_Probe-1A.stl", "Unit_Probe-1A-Base.stl"),
        ("Unit_Probe-1A.stl", "Unit_Probe-10A.stl"),
        ("Unit_Probe-1A.stl", "Unit_Probe-1A.stl?raw=1"),
        ("Products/", "Common/"),
    ],
)
def test_near_identifiers_non_product_sections_and_changed_targets(before, after):
    with pytest.raises(ValueError):
        stl.candidate(PAGE_INFO, TEXT.replace(before, after).encode())


@pytest.mark.parametrize(
    "sku,name", [("K128", "CoreS3"), ("U301/U302", "Unit Demo"), ("U303", "Unit Proto")]
)
def test_pilot_combined_codes_and_templates(sku, name):
    info = {**PAGE_INFO, "metadata": {**PRODUCT, "sku": sku, "product": name}}
    text = TEXT.replace(NAME, name).replace(SKU, sku).replace("Unit_Probe-1A", name.replace(" ", "_"))
    with pytest.raises(ValueError):
        stl.candidate(info, text.encode())


@pytest.mark.parametrize(
    "tree",
    [
        {},
        {PATH: ("120000", "blob", oid(mesh()))},
        {PATH: ("100755", "blob", oid(mesh()))},
        {PATH: ("160000", "commit", oid(mesh()))},
        {**TREE, FOLDER + "/base.stl": ("100644", "blob", "b" * 40)},
        {**TREE, FOLDER + "/Parts/base.stl": ("100644", "blob", "b" * 40)},
        {**TREE, "Common/fixture.stl": TREE[PATH]},
    ],
)
def test_requires_single_ordinary_file_and_an_exclusive_blob(tree):
    assert not stl.review([(PAGE_INFO, RAW)], tree)[0]


def test_count_other_products_even_outside_supported_classes():
    for product, sku, text in [
        ("Other", "U900/U300-1A", ""),
        (NAME, "U901", ""),
        ("Other", "U902", FOLDER.replace("_", "%5F")),
    ]:
        other = {"path": "excluded", "metadata": {"sku": sku, "product": product, "series": "其他"}}
        assert not stl.review([(PAGE_INFO, RAW), (other, text.encode())], TREE)[0]


@pytest.mark.parametrize(
    "data",
    [
        b"version https://git-lfs.github.com/spec/v1\n" + bytes(100),
        b"solid fixture\nendsolid fixture\n",
        bytes(84),
        mesh()[:-1],
        mesh() + b"\0",
        mesh(normal=float("nan")),
        mesh(x=float("inf")),
        mesh(z=0),
    ],
)
def test_rejects_non_binary_truncated_or_degenerate_data(data):
    with pytest.raises(ValueError):
        stl.inspect_stl(data, oid(data))


def test_changed_blob_or_license_no_plan(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Git blob"):
        stl.inspect_stl(mesh(), oid(mesh(z=1)))
    out = tmp_path / "output"
    monkeypatch.setattr(stl, "read_git", lambda *args: b"changed")
    with pytest.raises(ValueError, match="License"):
        stl.prepare(out, tmp_path, tmp_path)
    assert not out.exists()


def test_controlled_plan_import_requires_license_and_retries_are_unchanged(
    tmp_path, monkeypatch, store, client, key
):
    docs, hardware, out = (tmp_path / name for name in ("docs", "hardware", "out"))
    license_bytes = b"Synthetic notice"
    license_ref = {**stl.LICENSE, "sha256": stl.sha(license_bytes)}
    catalog = stl.render(
        {
            "Products": [
                {
                    "name": NAME,
                    "sku": SKU,
                    "series": PRODUCT["series"],
                    "public": True,
                    "link": "/zh_CN/unit/Unit_Probe",
                }
            ]
        }
    )
    files = {
        (docs, stl.DOCS, stl.CATALOG): catalog,
        (docs, stl.DOCS, PAGE): RAW,
        (hardware, stl.MECH, PATH): mesh(),
    }
    monkeypatch.setattr(stl, "read_git", lambda root, rev, path, limit: files[root, rev, path])
    monkeypatch.setattr(stl, "inventory", lambda root: TREE)
    monkeypatch.setattr(stl, "PUBLIC_PAGES", 1)
    monkeypatch.setattr(stl, "CATALOG_SHA", stl.sha(catalog))
    monkeypatch.setattr(stl, "LICENSE", license_ref)
    with pytest.raises(ValueError, match="Unreviewed structure plan"):
        stl.prepare(out, docs, hardware)
    assert not out.exists()
    entry = dict(stl.candidate(PAGE_INFO, RAW), sha256=stl.sha(mesh()))
    source = {
        "source": stl.SOURCE,
        "source_rev": stl.MECH,
        "collection": "design-sources",
        "root": "structures",
        "entries": [entry],
    }
    expected = stl.render({"sources": [source]})
    monkeypatch.setattr(stl, "PLAN_SHA", stl.sha(expected))
    summary = stl.prepare(out, docs, hardware)
    plan = out / "plan.json"
    assert plan.read_bytes() == expected
    assert (out / "structures" / PATH).read_bytes() == mesh()
    assert summary["originals"] == 1 and summary["triangles"] == 1
    assert json.loads((out / "report.json").read_bytes())["accepted"][0]["blob"] == oid(mesh())
    with pytest.raises(FileExistsError):
        stl.prepare(out, docs, hardware)
    with pytest.raises(HTTPException, match="Missing license") as missing:
        list(import_plan(store, plan))
    assert missing.value.status_code == 409
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES ('licenses','sync')")
        publish(
            db,
            "licenses",
            "license",
            {
                "path": license_ref["path"],
                "source_rev": stl.MECH,
                "role": "license",
            },
            stage(store, license_ref["path"], license_bytes),
        )
        publish(
            db,
            "products-docs",
            "page",
            {
                **PRODUCT,
                "path": PAGE,
                "source_rev": stl.DOCS,
                "role": "guide",
            },
            stage(store, PAGE, RAW),
        )
    (first,) = import_plan(store, plan)
    (retry,) = import_plan(store, plan)
    assert first["changed"] == 1 and retry["changed"] == 0 and first["snapshot"] == retry["snapshot"]
    run(store, once=True)
    headers = key(
        scopes=["files.read", "text.read"],
        files_collections=["design-sources", "licenses"],
        text_collections=["products-docs"],
    )
    response = client.post("/api/v1/files/search", json={"filters": {"sku": SKU}}, headers=headers)
    (result,) = response.json()["results"]
    assert result["source_rev"] == stl.MECH
    assert result["license_file"]["sha256"] == stl.sha(license_bytes)
    assert result["source_citation"]["source_rev"] == stl.DOCS
    assert result["source_citation"]["line_start"] == 13
    assert client.get(result["links"]["original"], headers=headers).content == mesh()


@pytest.mark.skipif(
    not (os.getenv("KB_STRUCTURE_DOCS") and os.getenv("KB_STRUCTURE_HARDWARE")),
    reason="Requires both pinned public Git snapshots",
)
def test_offline_public_review():
    docs, hardware = Path(os.environ["KB_STRUCTURE_DOCS"]), Path(os.environ["KB_STRUCTURE_HARDWARE"])
    plan, originals, summary, accepted = stl.bundle(docs, hardware)
    assert hashlib.sha256(plan).hexdigest() == stl.PLAN_SHA
    assert len(originals) == len(accepted) == summary["originals"] == 91
    assert summary["public_pages"] == 661
    assert summary["size_bytes"] == 67_385_244
    assert summary["triangles"] == 1_347_552
    assert len({row["sha256"] for row in accepted}) == len(originals)
