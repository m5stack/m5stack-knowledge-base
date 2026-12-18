"""Prepare a CoreS3 expansion template and a standalone Stamp C6LoRa SMD footprint.

Run python -m ops.prepare_footprints OUT DOCS HARDWARE using local pinned Git objects.
The pilot M5_Hardware/LICENSE must already exist at the hardware revision. Retain the
separate KiCad license and generated attribution with copies of the KiCad library file.
The two files describe interfaces. They establish no mainboard or manufacturing claim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from kb.importer import Source, read_git
from kb.originals import metadata, validate_file

from .expand_products import CATALOG, select
from .prepare_pilot import DOCS, LIMIT, MECH, MECH_LICENSE
from .prepare_structures import CATALOG_SHA, HOST, PUBLIC_PAGES, inventory, render, require, sha

SOURCE = "M5_Hardware extension and footprint originals"
KICAD = "KiCad/LICENSE"
KICAD_LICENSE = {
    "path": "M5_Hardware/KiCad/LICENSE",
    "sha256": "891a1de695e924bf0725d11e210d5848a7ac1d0cb12829c07f041f8740db13cd",
}
ATTRIBUTION = "M5_Hardware/KiCad/ATTRIBUTION.txt"
PLAN_SHA = "5623bbfd727d1c1a4e910a9d7bcc1537430bf828d7869adf11cc38436007ee6f"


@dataclass(frozen=True)
class Original:
    product: str
    sku: str
    series: str
    role: str
    subject: str
    page: str
    line: int
    label: str
    page_sha: str
    path: str
    oid: str
    size: int
    digest: str


TEMPLATE = Original(
    "CoreS3",
    "K128",
    "Core",
    "template",
    "Module Type A M5 Bus 扩展模块总线",
    "static/zh_CN/core/CoreS3.md",
    298,
    "Cores3 PcbDoc",
    "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046",
    "Common/Module_Type_A/Footprints/Module_Type_A_CoreS3_M5_Bus.PcbDoc",
    "590825ff642a2baaa75f5b449195d41a16bca39f",
    12_737_536,
    "0b3110425a9648cd03068f00a43cb8d94a7e658a3c7be772359892b039f72e03",
)
FOOTPRINT = Original(
    "Stamp C6LoRa",
    "S012",
    "Stamp",
    "footprint",
    "SMD 贴片",
    "static/zh_CN/core/Stamp_C6LoRa.md",
    131,
    "Stamp C6LoRa KiCad Footprint Library",
    "e6bd5badb14e24b08be0f74747b04046485825721f96048af4e09aa8f176803e",
    "KiCad/Footprints/M5Stack.pretty/Stamp_C6LoRa_SMD.kicad_mod",
    "3c97e3a79e12347716684994e9ed26c915433e95",
    14_999,
    "c215f99dbadda8a29f56f3d1cb30daabe19a50c5702d1bbd71650b40a307c0bc",
)


def attribution():
    return (
        "Stamp C6LoRa SMD 封装归属说明（知识库生成）\n\n"
        "本说明由知识库单独生成。封装原件来自 M5Stack 发布的 M5Stack KiCad Library，"
        "随附的上游许可证注明 KiCad 社区贡献。\n"
        "本次保留单个封装文件，原始字节未作修改。\n"
        f"{HOST}blob/{MECH}/{FOOTPRINT.path}\n\n"
        "适用 CC BY-SA 4.0，含上游许可证列明的电子设计例外及免责声明。"
        "随附 KiCad/LICENSE 原文及来源如下。\n"
        f"{HOST}blob/{MECH}/{KICAD}\n"
        "https://creativecommons.org/licenses/by-sa/4.0/legalcode\n"
    ).encode()


def verify_page(item, page, raw):
    info = page["metadata"]
    lines = raw.decode("utf-8-sig").splitlines()
    line = item.line - 1
    require(
        page["path"] == item.page
        and (info["product"], info["sku"], info["series"]) == (item.product, item.sku, item.series)
        and lines[:3] == [f"# {item.product}", "", f'<span class="product-sku">SKU:{item.sku}</span>'],
        "Product, SKU or series mismatch",
    )
    headings = [v for v in lines[:line] if v.startswith("## ")]
    require(
        len(lines) > line
        and headings
        and headings[-1] == "## PCB"
        and lines[line] == f"- [{item.label}]({HOST}blob/master/{item.path})",
        "Unverified PCB link",
    )
    if item.role == "template":
        require(
            len(lines) > line + 2 and "DIY 适配 CoreS3 Module Type A 拓展模块" in lines[line + 2],
            "Missing expansion template context",
        )
    require(sha(raw) == item.page_sha, "Changed source page")


def verify_catalog(docs, items):
    catalog = read_git(docs, DOCS, CATALOG, LIMIT)
    require(sha(catalog) == CATALOG_SHA, "Changed product catalog")
    pages, skipped, _ = select(json.loads(catalog)["Products"], all_products=True, include_pilot=True)
    require(len(pages) == PUBLIC_PAGES and not skipped, "Unexpected public product set")
    targets = {item.page: item for item in items}

    def inspect(page):
        raw = read_git(docs, DOCS, page["path"], LIMIT)
        if item := targets.get(page["path"]):
            verify_page(item, page, raw)
        # Count even out-of-scope products. Shared KiCad URLs cannot select one SKU.
        return unquote(raw.decode("utf-8-sig")).casefold()

    names, skus, files = Counter(), Counter(), Counter()
    with ThreadPoolExecutor(max_workers=6) as pool:
        for page, text in zip(pages, pool.map(inspect, pages)):
            info = page["metadata"]
            names[info["product"].casefold()] += 1
            skus.update(s.strip().casefold() for s in info["sku"].split("/"))
            for item in items:
                files[item.path] += text.count(Path(item.path).name.casefold())
    require(targets.keys() <= {page["path"] for page in pages}, "Missing product page")
    for item in items:
        require(
            names[item.product.casefold()] == skus[item.sku.casefold()] == files[item.path] == 1,
            "Shared product, SKU or footprint",
        )


def verify_template(data):
    # Check format markers only. Never extract, index or render the binary document.
    require(
        len(data) >= 512
        and len(data) % 512 == 0
        and data[:8] == bytes.fromhex("d0cf11e0a1b11ae1")
        and struct.unpack_from("<4H", data, 26) == (3, 65534, 9, 6)
        and b"PCB 6.0 Binary File" in data,
        "Expected a binary PCB document",
    )


def verify_footprint(data):
    text = data.decode("utf-8")
    name = "S012 Stamp_C6_Lora_SMD"
    require(
        text.startswith(f'(footprint "{name}"\n')
        and text.count("(footprint ") == 1
        and text.count(f'(property "Value" "{name}"') == 1
        and text.count("(attr ") == text.count("(attr smd)") == 1
        and not re.search(r"\((?:model|embedded_files|drill)\b|://", text),
        "Expected the single standalone S012 SMD footprint",
    )
    pads = re.findall(r'(?m)^\s*\(pad "[0-9]+" smd rect$', text)
    # These are pad records, not the physical pin count. Some numbers repeat.
    require(len(pads) == text.count("(pad ") == 88, "Unexpected SMD pads")


def original(hardware, tree, item):
    require(
        tree.get(item.path) == ("100644", "blob", item.oid)
        and sum(oid == item.oid for _, _, oid in tree.values()) == 1,
        "Missing, shared or unexpected footprint object",
    )
    raw = read_git(hardware, MECH, item.path, item.size)
    require(
        len(raw) == item.size
        and sha(raw) == item.digest
        and hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == item.oid,
        "Original digest or size mismatch",
    )
    if item.role == "template":
        verify_template(raw)
    else:
        verify_footprint(raw)
    return raw


def bundle(docs, hardware):
    items = TEMPLATE, FOOTPRINT
    tree = inventory(hardware)
    verify_catalog(docs, items)
    license_text = read_git(hardware, MECH, KICAD, LIMIT)
    require(sha(license_text) == KICAD_LICENSE["sha256"], "KiCad license mismatch")
    credit = attribution()
    credit_ref = {"path": ATTRIBUTION, "sha256": sha(credit)}
    sources, files = [], {}

    def source(name, collection, root, revision=MECH):
        entry = {
            "source": name,
            "source_rev": revision,
            "collection": collection,
            "root": root,
            "entries": [],
        }
        sources.append(entry)
        return entry

    def add(group, path, info, data):
        metadata(
            group["collection"],
            path,
            dict(info, path=path, source=group["source"], source_rev=group["source_rev"]),
        )
        validate_file(path, data, LIMIT)
        files[group["root"] + "/" + path] = data
        group["entries"].append({"path": path, "metadata": info, "sha256": sha(data)})

    # Publish dependencies first. The repository root license is already in the pilot.
    license_group = source("M5_Hardware KiCad library license", "licenses", "notices")
    add(
        license_group,
        KICAD_LICENSE["path"],
        {"role": "license", "subject": "M5Stack KiCad Library"},
        license_text,
    )
    generated = source("KiCad attribution (generated)", "licenses", "generated", sha(credit))
    add(
        generated,
        ATTRIBUTION,
        {"role": "generated_attribution", "subject": "Stamp C6LoRa SMD 封装归属说明（知识库生成）"},
        credit,
    )
    designs = source(SOURCE, "design-sources", "designs")
    for item in items:
        info = {
            "kind": "design_source",
            "role": item.role,
            "subject": item.subject,
            "product": item.product,
            "sku": item.sku,
            "series": item.series,
            "evidence_collection": "products-docs",
            "evidence_path": item.page,
            "evidence_line": item.line,
            "evidence_sha256": item.page_sha,
            "evidence_source_rev": DOCS,
            "license_ref": MECH_LICENSE if item.role == "template" else KICAD_LICENSE,
        }
        if item.role == "footprint":
            info["attribution_ref"] = credit_ref
        add(designs, item.path, info, original(hardware, tree, item))
    for group in sources:
        Source.model_validate(group)
    return render({"sources": sources}), files


def prepare(out: Path, docs: Path, hardware: Path):
    if out.exists():
        raise FileExistsError("Choose an unused output directory")
    plan, files = bundle(docs, hardware)
    require(sha(plan) == PLAN_SHA, "Unreviewed footprint plan")
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    for path, raw in files.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with target.open("xb") as f:
            f.write(raw)
    pending = out / ".plan.tmp"
    pending.write_bytes(plan)
    pending.rename(out / "plan.json")
    return {
        "source_rev": MECH,
        "evidence_source_rev": DOCS,
        "plan_sha256": sha(plan),
        "design_originals": 2,
        "design_bytes": TEMPLATE.size + FOOTPRINT.size,
        "upstream_licenses": 1,
        "generated_attributions": 1,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("out", "docs", "hardware"):
        parser.add_argument(field, type=Path)
    print(json.dumps(prepare(**vars(parser.parse_args()))))
