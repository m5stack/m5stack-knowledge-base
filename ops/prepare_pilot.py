"""Prepare a transferable, reviewed pilot allowlist outside the public repository.

This reads only fixed Git objects and explicitly named files supplied by an
authorized operator. It performs no downloads and never includes a Git worktree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from kb.importer import read_git, read_local

DOCS = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
MECH = "1f54026e3fa736d183f0f625e8ee3f4015b672d3"
COMMITS = ["db7268821ed1fc29512575f12d735dfde2b1eff0", "e2cfcb78d66fdd7b544680776780dbde1d56badf"]
LIMIT = 64 * 1024**2
PAGE = "static/zh_CN/core/CoreS3.md"
PRODUCT_SOURCE = "M5Stack product documentation"
MECH_SHA = "e113f76db8d829b8737cfcc79c1835fa98274a9fc828ef5df5173b1c9c58e585"
MECH_PATH = "Products/K128_CoreS3/Structures/CoreS3.stl"
MECH_LICENSE = {
    "path": "M5_Hardware/LICENSE",
    "sha256": "44611d917bece311f5c8eeffce83d8bf9e9ca3f815d262f694ff4a7996af50ea",
}


def core_structure(docs):
    """Pin the documentation independently of the hardware repository."""
    raw = read_git(docs, DOCS, PAGE, LIMIT)
    sha = hashlib.sha256(raw).hexdigest()
    viewer = f'  <StlItem src="https://github.com/m5stack/M5_Hardware/blob/master/{MECH_PATH}" />'
    if (
        sha != "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046"
        or raw.decode("utf-8-sig").splitlines()[306] != viewer
    ):
        raise ValueError("CoreS3 structure evidence changed")
    return {
        "kind": "design_source",
        "role": "mechanical",
        "product": "CoreS3",
        "sku": "K128",
        "subject": "CoreS3",
        "evidence_collection": "products-docs",
        "evidence_path": PAGE,
        "evidence_line": 307,
        "evidence_sha256": sha,
        "evidence_source_rev": DOCS,
        "license_ref": MECH_LICENSE,
    }


def prepare(out: Path, docs: Path, originals: Path, unified: Path):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    plan = []

    def source(collection, label, rev, *, current=True):
        s = {
            "collection": collection,
            "source": label,
            "source_rev": rev,
            "root": "group-" + str(len(plan)),
            "entries": [],
            "current_release": current,
        }
        plan.append(s)
        return s

    def add(group, path, metadata, data=None, expected=None):
        item = {"path": path, "metadata": metadata}
        if data is None:
            item["reference_only"] = True
        else:
            sha = hashlib.sha256(data).hexdigest()
            if expected and sha != expected:
                raise ValueError(f"Unexpected source digest for {path}")
            dest = out / group["root"] / path
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            dest.write_bytes(data)
            item["sha256"] = sha
        group["entries"].append(item)

    pages = source("products-docs", PRODUCT_SOURCE, DOCS)
    catalog = json.loads(read_git(docs, DOCS, "static/json/product_collection_cn.json", LIMIT))[
        "Products"
    ]
    if sum(p.get("series") == "Core" and p.get("public") is True for p in catalog) != 29:
        raise ValueError("Unexpected Core cohort")
    for p in catalog:
        if not p.get("public") or (
            p["series"] != "Core" and p["name"] not in {"CoreInk", "StickS3", "Cardputer", "Unit CamS3"}
        ):
            continue
        path = "static" + p["link"] + ".md"
        data = read_git(docs, DOCS, path, LIMIT)
        if re.fullmatch(r"(?:#.*\n)?\s*coming soon[!.\s]*", data.decode(), re.IGNORECASE):
            raise ValueError("Placeholder page")
        add(
            pages,
            path,
            {
                "product": p["name"],
                "sku": p["sku"],
                "series": p["series"],
                "locale": "zh_CN",
                "role": "guide",
            },
            data,
        )
    if len(pages["entries"]) != 33:
        raise ValueError("Incomplete product list")

    for group, path, sha, attributes in [
        (
            "schematic-desc",
            "static/zh_CN/schematic/Unit CamS3.md",
            "75ba954c0a80eb799a96ad3c1e2324920f4c387e3e6a22c770d28979c2b914f8",
            {"product": "Unit CamS3", "sku": "U174", "locale": "zh_CN"},
        ),
        (
            "uiflow2-docs",
            "static/zh_CN/uiflow2-docs/hardware/imu.md",
            "e95ffc6642b3c787f90a00e064659249394b99da3f47290292bf92a2c475aea0",
            {"product": "UIFlow2", "subject": "IMU", "locale": "en"},
        ),
    ]:
        add(
            source(group, "M5Stack " + group, sha), path, attributes, read_local(docs, path, LIMIT), sha
        )

    schematics = source("schematics", "M5Stack CoreS3 drawings", DOCS)
    for name, line, meta, sha in [
        (
            "Sch_M5_CoreS3_v1.0.pdf",
            119,
            {
                "product": "CoreS3",
                "sku": "K128",
                "role": "mainboard",
                "subject": "CoreS3",
                "version": "v1.0",
            },
            "58a15454eccb11d2668e1a9a3ad85943b9a58b104c5f1ed137b790192ec27c04",
        ),
        (
            "SCH_DinBase_V1.1.pdf",
            120,
            {
                "product": "Base DIN",
                "subject": "Base DIN",
                "aliases": ["DinBase"],
                "role": "base",
                "related_products": ["CoreS3"],
                "version": "v1.1",
            },
            "91298e0fbfb2b73b92f8d53a6f24dd68f543e40adba93f3be1b686b515515af2",
        ),
    ]:
        add(
            schematics,
            "K128/" + name,
            dict(meta, kind="schematic_pdf", evidence_path=PAGE, evidence_line=line),
            read_local(originals, name, LIMIT),
            sha,
        )
    licenses = source("licenses", "M5_Hardware", MECH)
    add(
        licenses,
        MECH_LICENSE["path"],
        {"role": "license"},
        read_local(originals, "LICENSE", LIMIT),
        MECH_LICENSE["sha256"],
    )
    design = source("design-sources", "M5_Hardware", MECH)
    add(design, MECH_PATH, core_structure(docs), read_local(originals, "CoreS3.stl", LIMIT), MECH_SHA)
    for rev in COMMITS:
        src = source("code:M5Unified", "M5Unified " + rev[:12], rev, current=rev == COMMITS[-1])
        for file in ("src/utility/IMU_Class.cpp", "LICENSE"):
            role = "license" if file == "LICENSE" else "library"
            add(src, file, {"role": role, "subject": "M5Unified"}, read_git(unified, rev, file, LIMIT))
    refs = source("datasheets", "CoreS3 component references", DOCS)
    text = read_git(docs, DOCS, PAGE, LIMIT).decode().splitlines()
    for n in range(312, 323):
        label, url = re.fullmatch(r"- \[(.+?)\]\((https://[^)]+)\)", text[n - 1]).groups()
        name = Path(unquote(urlsplit(url).path)).name
        add(
            refs,
            "K128/" + name,
            {
                "product": "CoreS3",
                "sku": "K128",
                "subject": label,
                "role": "component",
                "kind": "datasheet",
                "evidence_path": PAGE,
                "evidence_line": n,
            },
        )
    (out / "plan.json").write_text(
        json.dumps({"sources": plan}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("out", "docs", "originals", "unified"):
        parser.add_argument(name, type=Path)
    prepare(**vars(parser.parse_args()))
