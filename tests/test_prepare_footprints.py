"""Synthetic PCB markers and KiCad data. The optional offline review reads local Git objects."""

import hashlib
import json
import os
import struct
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import HTTPException

from kb.db import transaction
from kb.importer import import_plan
from kb.originals import publish, stage
from kb.worker import run
from ops import prepare_footprints as fp


def pcb():
    data = bytearray(1024)
    data[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<4H", data, 26, 3, 65534, 9, 6)
    marker = b"PCB 6.0 Binary File"
    data[512 : 512 + len(marker)] = marker
    return bytes(data)


def smd(count=88):
    pads = "".join(f'  (pad "{i}" smd rect\n  )\n' for i in range(count))
    return (
        '(footprint "S012 Stamp_C6_Lora_SMD"\n'
        '  (property "Value" "S012 Stamp_C6_Lora_SMD")\n'
        f"  (attr smd)\n{pads})\n"
    ).encode()


def page(item):
    catalog = {
        "name": item.product,
        "sku": item.sku,
        "series": item.series,
        "link": item.page.removeprefix("static").removesuffix(".md"),
        "public": True,
    }
    raw = (
        f'# {item.product}\n\n<span class="product-sku">SKU:{item.sku}</span>\n\n'
        f"## PCB\n- [{item.label}]({fp.HOST}blob/master/{item.path})\n"
    )
    if item.role == "template":
        raw += "\nDIY 适配 CoreS3 Module Type A 拓展模块\n"
    return catalog, raw.replace("\n", "\r\n").encode("utf-8-sig")


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    docs, hardware = tmp_path / "docs", tmp_path / "hardware"
    objects, catalog, tree = {}, [], {}
    for name, data in (("TEMPLATE", pcb()), ("FOOTPRINT", smd())):
        item = getattr(fp, name)
        row, raw = page(item)
        oid = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        catalog.append(row)
        tree[item.path] = ("100644", "blob", oid)
        objects[docs, fp.DOCS, item.page] = raw
        objects[hardware, fp.MECH, item.path] = data
        monkeypatch.setattr(
            fp,
            name,
            replace(item, size=len(data), digest=fp.sha(data), oid=oid, page_sha=fp.sha(raw), line=6),
        )
    objects[docs, fp.DOCS, fp.CATALOG] = fp.render({"Products": catalog})
    objects[hardware, fp.MECH, fp.KICAD] = b"Synthetic library license"
    monkeypatch.setattr(
        fp,
        "KICAD_LICENSE",
        {**fp.KICAD_LICENSE, "sha256": fp.sha(objects[hardware, fp.MECH, fp.KICAD])},
    )
    monkeypatch.setattr(
        fp, "MECH_LICENSE", {**fp.MECH_LICENSE, "sha256": fp.sha(b"Synthetic root license")}
    )
    monkeypatch.setattr(fp, "CATALOG_SHA", fp.sha(objects[docs, fp.DOCS, fp.CATALOG]))
    monkeypatch.setattr(fp, "PUBLIC_PAGES", len(catalog))
    monkeypatch.setattr(fp, "inventory", lambda _: tree)
    monkeypatch.setattr(fp, "read_git", lambda root, rev, path, limit: objects[root, rev, path])
    return docs, hardware, objects, tree


@pytest.mark.parametrize(
    "old,new",
    [
        ("SKU:S012", "SKU:S012-DIP"),
        ("# Stamp C6LoRa", "# Stamp C6"),
        ("## PCB", "## 配件"),
        ("Stamp C6LoRa KiCad", "Stamp-C6 KiCad"),
        ("Stamp_C6LoRa_SMD.", "Stamp_C6LoRa_DIP."),
        ("Stamp_C6LoRa_SMD.", "Stamp_C6LoRa_SMD_Mini."),
        ("github.com/m5stack/", "example.invalid/"),
        ("blob/master", "tree/master"),
        ("DIY 适配 CoreS3 Module Type A 拓展模块", "主板"),
        ("\n## PCB", "\n\n## PCB"),
    ],
)
def test_cannot_relabel_rename_or_move_the_source_line(frozen, old, new):
    docs, _, objects, _ = frozen
    item = fp.TEMPLATE if old.startswith("DIY") else fp.FOOTPRINT
    raw = objects[docs, fp.DOCS, item.page].replace(old.encode(), new.encode())
    info = {"product": item.product, "series": item.series, "sku": item.sku}
    with pytest.raises(ValueError):
        fp.verify_page(replace(item, page_sha=fp.sha(raw)), {"path": item.page, "metadata": info}, raw)


def test_reject_shared_files_even_on_unsupported_pages(frozen, monkeypatch):
    docs, _, objects, _ = frozen
    catalog = json.loads(objects[docs, fp.DOCS, fp.CATALOG])
    catalog["Products"].append(
        {"name": "Other", "series": "Other", "sku": "S099", "public": True, "link": "/zh_CN/core/Other"}
    )
    objects[docs, fp.DOCS, fp.CATALOG] = fp.render(catalog)
    objects[docs, fp.DOCS, "static/zh_CN/core/Other.md"] = b"Stamp%5FC6LoRa_SMD.kicad_mod"
    monkeypatch.setattr(fp, "CATALOG_SHA", fp.sha(fp.render(catalog)))
    monkeypatch.setattr(fp, "PUBLIC_PAGES", 3)
    with pytest.raises(ValueError, match="Shared"):
        fp.verify_catalog(docs, (fp.TEMPLATE, fp.FOOTPRINT))


@pytest.mark.parametrize(
    "bad",
    [
        smd(0),
        smd(87),
        smd().replace(b"S012", b"S013"),
        smd().replace(b"_SMD", b"_DIP"),
        smd().replace(b"(attr smd)", b"(attr through_hole)"),
        smd().replace(b"smd rect", b"thru_hole oval", 1),
        smd().replace(b"(attr smd)", b'(attr smd) (model "extra.step")'),
        smd().replace(b"(attr smd)", b"(attr smd) (embedded_files ...)"),
    ],
)
def test_only_explicit_standalone_smd_files(bad):
    with pytest.raises(ValueError):
        fp.verify_footprint(bad)


@pytest.mark.parametrize(
    "bad",
    [
        bytes(1024),
        pcb()[:-1],
        pcb().replace(b"PCB", b"ALT"),
        b"version https://git-lfs.github.com/spec/v1",
    ],
)
def test_only_binary_document_markers(bad):
    with pytest.raises(ValueError):
        fp.verify_template(bad)


@pytest.mark.parametrize(
    "change", ["duplicate", "mode", "object", "size", "body", "digest", "license", "page", "plan"]
)
def test_no_output_on_unreviewed_plan_or_bytes(frozen, tmp_path, monkeypatch, change):
    docs, hardware, objects, tree = frozen
    item = fp.FOOTPRINT
    if change == "duplicate":
        tree["Common/other.kicad_mod"] = tree[item.path]
    elif change == "mode":
        tree[item.path] = ("120000", "blob", item.oid)
    elif change == "object":
        tree[item.path] = ("100644", "blob", "f" * 40)
    elif change == "size":
        monkeypatch.setattr(fp, "FOOTPRINT", replace(item, size=item.size + 1))
    elif change == "body":
        objects[hardware, fp.MECH, item.path] = smd().replace(b"S012", b"S013")
    elif change == "digest":
        monkeypatch.setattr(fp, "FOOTPRINT", replace(item, digest="0" * 64))
    elif change == "license":
        objects[hardware, fp.MECH, fp.KICAD] = b"changed"
    elif change == "page":
        objects[docs, fp.DOCS, item.page] += b"changed"
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        fp.prepare(out, docs, hardware)
    assert not out.exists()


def test_import_credits_first_and_replay_authorized_originals(
    frozen, tmp_path, monkeypatch, store, client, key
):
    docs, hardware, objects, _ = frozen
    plan, files = fp.bundle(docs, hardware)
    monkeypatch.setattr(fp, "PLAN_SHA", fp.sha(plan))
    out = tmp_path / "out"
    summary = fp.prepare(out, docs, hardware)
    assert summary["design_originals"] == 2 and summary["generated_attributions"] == 1
    path = out / "plan.json"
    assert path.read_bytes() == plan
    assert all((out / name).read_bytes() == data for name, data in files.items())
    with pytest.raises(FileExistsError):
        fp.prepare(out, docs, hardware)

    license_group, generated, designs = json.loads(plan)["sources"]
    credit = fp.attribution()
    assert fp.FOOTPRINT.path.encode() in credit and fp.MECH.encode() in credit
    assert b"CC BY-SA 4.0" in credit and "知识库生成".encode() in credit
    assert license_group["source_rev"] == designs["source_rev"] == fp.MECH
    assert generated["source_rev"] == fp.sha(credit)
    assert generated["entries"][0]["metadata"]["role"] == "generated_attribution"
    template, footprint = [e["metadata"] for e in designs["entries"]]
    assert template["license_ref"] == fp.MECH_LICENSE and "attribution_ref" not in template
    assert footprint["license_ref"] == fp.KICAD_LICENSE
    assert footprint["attribution_ref"] == {"path": fp.ATTRIBUTION, "sha256": fp.sha(credit)}
    assert all(m["evidence_source_rev"] == fp.DOCS for m in (template, footprint))

    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES ('licenses','sync')")
        root = fp.MECH_LICENSE["path"]
        publish(
            db,
            "licenses",
            "root",
            {"path": root, "role": "license", "source_rev": fp.MECH},
            stage(store, root, b"Synthetic root license"),
        )
        for item in (fp.TEMPLATE, fp.FOOTPRINT):
            publish(
                db,
                "products-docs",
                item.sku,
                {
                    "path": item.page,
                    "role": "guide",
                    "product": item.product,
                    "sku": item.sku,
                    "source_rev": fp.DOCS,
                },
                stage(store, item.page, objects[docs, fp.DOCS, item.page]),
            )
    partial = out / "without-credit.json"
    partial.write_bytes(fp.render({"sources": [license_group, designs]}))
    with pytest.raises(HTTPException) as refused:
        list(import_plan(store, partial))
    assert refused.value.status_code == 409
    first = list(import_plan(store, path))
    again = list(import_plan(store, path))
    assert [r["changed"] for r in first] == [0, 1, 2]
    assert all(not r["changed"] for r in again)
    assert [r["snapshot"] for r in first] == [r["snapshot"] for r in again]
    run(store, once=True)
    headers = key(
        scopes=["files.read", "text.read"],
        files_collections=["design-sources", "licenses"],
        text_collections=["products-docs"],
    )

    def download(row):
        response = client.get(f"/api/v1/files/{row['asset_id']}/original", headers=headers)
        assert response.status_code == 200 and fp.sha(response.content) == row["sha256"]
        return response.content

    for item, q in [(fp.TEMPLATE, "K128 PcbDoc"), (fp.FOOTPRINT, "S012 KiCad 封装")]:
        body = client.post("/api/v1/files/search", json={"q": q}, headers=headers).json()
        (row,) = body["results"]
        assert row["role"] == item.role and row["subject"] == item.subject
        assert row["source_citation"]["sha256"] == item.page_sha
        assert row["source_citation"]["line_start"] == item.line
        assert download(row) == objects[hardware, fp.MECH, item.path]
        if item == fp.TEMPLATE:
            assert download(row["license_file"]) == b"Synthetic root license"
            assert "attribution_file" not in row
        else:
            assert download(row["license_file"]) == objects[hardware, fp.MECH, fp.KICAD]
            assert download(row["attribution_file"]) == credit
    for q in ("K128 主板 PcbDoc", "S012 DIP 封装", "Stamp-C6 封装"):
        body = client.post("/api/v1/files/search", json={"q": q}, headers=headers).json()
        assert body["outcome"] == "not_found"


@pytest.mark.skipif(
    not (os.getenv("KB_FOOTPRINT_DOCS") and os.getenv("KB_FOOTPRINT_HARDWARE")),
    reason="Requires both pinned public Git snapshots",
)
def test_pinned_public_review():
    docs = Path(os.environ["KB_FOOTPRINT_DOCS"])
    hardware = Path(os.environ["KB_FOOTPRINT_HARDWARE"])
    plan, files = fp.bundle(docs, hardware)
    assert fp.sha(plan) == fp.PLAN_SHA and len(files) == 4
    assert sum(len(v) for k, v in files.items() if k.startswith("designs/")) == 12_752_535
