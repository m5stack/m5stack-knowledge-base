"""Build an offline CoreS3 manual fixture for an isolated acceptance store.

Run `python -m ops.prepare_manuals OUT DOCS ORIGINALS`. Supply a new private
directory, the local nuxt-m5-docs repository and three pre-staged PDF files.
No network access or publication is needed. Permission to redistribute the
manuals has not been established. Keep the bundle out of shared services.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fastapi import HTTPException
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from kb.importer import read_local

if __package__:
    from .prepare_firmware import git
    from .prepare_pilot import DOCS, PAGE
else:
    from prepare_firmware import git
    from prepare_pilot import DOCS, PAGE


SOURCE = "CoreS3 component references"
PAGES = {
    "CoreS3": (PAGE, "de4727afdf77454bc9e7e8c584a13156c22e7a781aef026dcad45f802ff60046"),
    "CoreS3-SE": (
        "static/zh_CN/core/CoreS3-SE.md",
        "8892a6b160bf96ee0a8ef734aff4eb999408da2cff32661b2ec79b989d9faf2f",
    ),
    "CoreS3-Lite": (
        "static/zh_CN/core/CoreS3-Lite.md",
        "8d628ee781011f5b2ad016205ae2cd6b733055bb595e55370094489ff6017a1e",
    ),
    "StackChan": (
        "static/zh_CN/StackChan.md",
        "c0ab5bb17479b1656cdb9b3454fe860c826e54770a72807b7c19d926691d0b37",
    ),
}


@dataclass(frozen=True)
class Manual:
    filename: str
    sha256: str
    size: int
    pages: int
    markers: dict[int, tuple[str, ...]] | None


MANUALS = {
    "AXP2101": Manual(
        "AXP2101_Datasheet_V1.0_en.pdf",
        "421011983c56034e1074d28e22826e8414d55f8dc5344cd67967942e3bc8b8d9",
        1586117,
        64,
        None,
    ),
    "BM8563": Manual(
        "BM8563.PDF",
        "f8555ebbe9ab43ed2fafd8cfb56350ef9a8a83e1bff98ebaed287bdae038bcfa",
        793766,
        18,
        {1: ("BM8563", "32.768kHz"), 2: ("OSCI", "CLKOUT"), 18: ("TSSOP8",)},
    ),
    "AW9523B": Manual(
        "AW9523B-CN.pdf",
        "24022acd5860b74eb898b08a93e09287bde1909fae3caab4eb27a8a2a1b12d42",
        939598,
        22,
        {1: ("AW9523B", "V1.1.1"), 19: ("Input_Port0", "Input_Port1"), 22: ("TQFN",)},
    ),
}


def check_pdf(data: bytes, part: str):
    spec = MANUALS[part]
    if len(data) != spec.size or hashlib.sha256(data).hexdigest() != spec.sha256:
        raise ValueError(f"{part} original mismatch")
    pdf = PdfReader(io.BytesIO(data))
    if len(pdf.pages) != spec.pages:
        raise ValueError(f"{part} page count mismatch")
    if spec.markers is None:
        # The AXP2101 PDF restricts copying. Only check document properties.
        # No password, page text, OCR, modified PDF or derivative is used.
        if not pdf.is_encrypted or part not in (pdf.metadata.title or ""):
            raise ValueError(f"{part} PDF metadata mismatch")
        return
    if pdf.is_encrypted:
        raise ValueError("Unexpected protected PDF")
    for number, markers in spec.markers.items():
        text = "".join((pdf.pages[number - 1].extract_text() or "").split())
        if not all(marker in text for marker in markers):
            raise ValueError(f"{part} page {number} mismatch")


def public_pages(docs: Path):
    pages = {}
    for product, (path, digest) in PAGES.items():
        data = git(docs, "cat-file", "blob", DOCS + ":" + path)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Product page mismatch")
        pages[product] = data.decode("utf-8").splitlines()
    return pages


def references(pages):
    """Keep all eleven pilot paths and source keys, including the eight leads."""
    if pages.keys() != PAGES.keys():
        raise ValueError("Incomplete product evidence")
    entries = []
    evidence = {}
    for number in range(312, 323):
        link = re.fullmatch(r"- \[([^]]+)\]\((https://[^)]+)\)", pages["CoreS3"][number - 1])
        if not link:
            raise ValueError("Invalid component reference")
        part, url = link.groups()
        filename = Path(unquote(urlsplit(url).path)).name
        meta = {
            "product": "CoreS3",
            "sku": "K128",
            "subject": part,
            "role": "component",
            "kind": "datasheet",
            "evidence_path": PAGE,
            "evidence_line": number,
        }
        entry = {"path": "K128/" + filename, "metadata": meta}
        if part in MANUALS:
            spec = MANUALS[part]
            if filename != spec.filename:
                raise ValueError("Unexpected manual filename")
            # Require the exact published link and component label on each
            # product page. A name-only match cannot establish a shared PDF.
            evidence[part] = {}
            same_link = re.compile(
                r"\s*- \[(?:[^\]]+\s+)?" + re.escape(part) + r"\]\(" + re.escape(url) + r"\)"
            )
            for product, lines in pages.items():
                hits = [i for i, line in enumerate(lines, 1) if same_link.fullmatch(line)]
                if len(hits) != 1:
                    raise ValueError("Missing or ambiguous shared manual reference")
                evidence[part][product] = hits[0]
            meta["related_products"] = [p for p in pages if p != "CoreS3"]
            if part == "AW9523B":
                meta["version"] = "V1.1.1"
            entry["sha256"] = spec.sha256
        else:
            entry["reference_only"] = True
        entries.append(entry)
    if set(evidence) != set(MANUALS):
        raise ValueError("Incomplete manual set")
    return entries, evidence


def prepare(out: Path, docs: Path, originals: Path):
    entries, evidence = references(public_pages(docs))
    verified = {}
    for part, spec in MANUALS.items():
        data = read_local(originals, spec.filename, spec.size)
        check_pdf(data, part)
        verified[spec.filename] = data
    source = {
        "source": SOURCE,
        "collection": "datasheets",
        "source_rev": DOCS,
        "root": "manuals",
        "entries": entries,
    }
    report = {
        "scope": "isolated_acceptance_only",
        "distribution_permission": "unconfirmed",
        "source_rev": DOCS,
        "product_pages": {p: {"path": path, "sha256": sha} for p, (path, sha) in PAGES.items()},
        "manuals": {
            part: {
                "sha256": spec.sha256,
                "size_bytes": spec.size,
                "pages": spec.pages,
                "checked_text_pages": sorted(spec.markers or {}),
                "verification": "page_text" if spec.markers else "protected_metadata_only",
                "product_lines": evidence[part],
            }
            for part, spec in MANUALS.items()
        },
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    folder = out / source["root"] / "K128"
    folder.mkdir(mode=0o700, parents=True)
    for filename, data in verified.items():
        with (folder / filename).open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
    for filename, body in (("report.json", report), ("plan.json", {"sources": [source]})):
        with (out / filename).open("x", encoding="utf-8") as stream:
            json.dump(body, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("out", "docs", "originals"):
        parser.add_argument(name, type=Path)
    try:
        print(json.dumps(prepare(**vars(parser.parse_args())), ensure_ascii=False))
    except (OSError, subprocess.SubprocessError, HTTPException, PyPdfError, ValueError):
        parser.error("Check the pinned docs, three private inputs and a fresh destination")
