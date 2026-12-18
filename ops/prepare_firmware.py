"""Prepare a private, offline import of one published CoreS3 Arduino example.

Run `python -m ops.prepare_firmware OUT [ARCHIVE]` with a new output directory
outside source control. The adjacent m5stack-firmware-archive is the default.
The receiving store needs the pilot's licenses collection and firmware.

This is the archive's rebuild of a documentation example. The archive commit
identifies the build. No factory release or UIFlow version is implied. Keep
the original component notices and check rights before further distribution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from fastapi import HTTPException

from kb.importer import read_local

ARCHIVE = Path(__file__).resolve().parents[2] / "m5stack-firmware-archive"
SOURCE = "m5agent/m5stack-firmware-archive"
PREFIX = "m5stack-firmware-archive/"
REV = "9803a2ebb182082470cf9bc8485822e93bfd5a8e"
DOCS_REV = "6ee4f2fb9dca1c671e475407cb709109a699cf1a"
BASE = "devices/cores3/arduino-docs/display"
NAME = "display.ino.merged.bin"
IMAGE = BASE + "/" + NAME
SHA256 = "44c7912db911b32efb994e43bbb4ff7164265111e6c5efcfa8867bd86e2ff4c8"
SIZE = 16 * 1024**2
MANIFEST = BASE + "/firmware.json"
RECIPE = "build-records/rebuild-2026-11-26.md"
RECORDS = {
    MANIFEST: ("manifest", "850cfef79a451ed9e999a798738e03e90cb139ec3741d5269b116fe8db810ad4"),
    "NOTICE": ("license", "1a29fa5445cba7fbab8e9bc11e9c99e5a28a463e349c202312d2b2e5351b1629"),
    "licenses/M5Unified-MIT.txt": (
        "license",
        "44611d917bece311f5c8eeffce83d8bf9e9ca3f815d262f694ff4a7996af50ea",
    ),
    "licenses/M5GFX-MIT.txt": (
        "license",
        "2076614535b2a8ea22d46dc9c5469a924e1a726e9d81a7cb2723a5e9833fe7a3",
    ),
    RECIPE: ("rebuild", "fa48458c4d4273fbc32481201a41486d9ae004aff0ac795e48c8058c215dfbd0"),
}


def git(archive, *args):
    # Raw Git plumbing only. No LFS smudge filters, replacement objects, fetch
    # from a partial clone, or credential prompts are needed for this plan.
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(archive), *args],
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_TERMINAL_PROMPT": "0",
        },
        stderr=subprocess.DEVNULL,
        timeout=30,
    )


def original(archive):
    common = Path(
        os.fsdecode(
            git(archive, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip(b"\n")
        )
    )
    try:
        data = read_local(common, f"lfs/objects/{SHA256[:2]}/{SHA256[2:4]}/{SHA256}", SIZE)
    except FileNotFoundError:
        # A hydrated checkout can survive pruning of the local LFS cache.
        data = read_local(archive, IMAGE, SIZE)
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Expected the published 16 MiB LFS object")
    return data


def verify(pointer, manifest):
    expected = f"version https://git-lfs.github.com/spec/v1\noid sha256:{SHA256}\nsize {SIZE}\n"
    if pointer != expected.encode("ascii"):
        raise ValueError("Unexpected Git LFS pointer")
    metadata = json.loads(manifest)
    if not (
        metadata["device_id"] == "cores3"
        and metadata["sku"] == "K128"
        and metadata["case"] == "display"
        and metadata["source"] == "arduino-docs"
        and metadata["docs_revision"] == DOCS_REV
        and metadata["toolchain"]["fqbn"] == "m5stack:esp32:m5stack_cores3"
        and metadata["merged_image"] == NAME
        and metadata["rebuild_recipe"] == RECIPE
        and metadata["files"][NAME]
        == {"path": IMAGE, "storage": "git-lfs", "bytes": SIZE, "sha256": SHA256}
        and metadata["validation"]["firmware_sha256"] == SHA256
    ):
        raise ValueError("Archive manifest does not identify the expected example")


def prepare(out: Path, archive: Path = ARCHIVE):
    # Use the immutable Git blobs even if someone edited local notices.
    pointer = git(archive, "cat-file", "blob", REV + ":" + IMAGE)
    texts = {}
    for path, (_, digest) in RECORDS.items():
        data = git(archive, "cat-file", "blob", REV + ":" + path)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Unexpected archive record")
        texts[path] = data
    verify(pointer, texts[MANIFEST])
    image = original(archive)

    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    records = {
        "collection": "licenses",
        "source": SOURCE,
        "source_rev": REV,
        "root": "records",
        "entries": [],
    }
    firmware = {
        "collection": "firmware",
        "source": SOURCE,
        "source_rev": REV,
        "root": "image",
        "entries": [],
    }

    def add(group, path, body, metadata):
        target = out / group["root"] / path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("xb") as dest:
            dest.write(body)
        group["entries"].append(
            {"path": path, "metadata": metadata, "sha256": hashlib.sha256(body).hexdigest()}
        )

    for path, data in texts.items():
        # NOTICE has no suffix in Git. Use the importer's plain-text suffix,
        # keeping the notice bytes intact.
        dest = PREFIX + ("NOTICE.txt" if path == "NOTICE" else path)
        add(records, dest, data, {"role": RECORDS[path][0]})
    line = next(i for i, text in enumerate(texts[MANIFEST].splitlines(), 1) if SHA256.encode() in text)
    add(
        firmware,
        IMAGE,
        image,
        {
            "kind": "firmware",
            "product": "CoreS3",
            "sku": "K128",
            "role": "example",
            "subject": "Arduino Display 显示例程重建镜像",
            "version": "archive-" + REV[:12],
            "evidence_collection": "licenses",
            "evidence_path": PREFIX + MANIFEST,
            "evidence_line": line,
        },
    )
    # The importer processes groups in order. Require the notices first.
    with (out / "plan.json").open("x", encoding="utf-8") as dest:
        json.dump({"sources": [records, firmware]}, dest, ensure_ascii=False, indent=2)
        dest.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("archive", type=Path, nargs="?", default=ARCHIVE)
    try:
        prepare(**vars(parser.parse_args()))
    except (OSError, subprocess.SubprocessError, HTTPException, ValueError) as exc:
        parser.error(
            str(exc)
            if isinstance(exc, ValueError)
            else "Check local archive, LFS cache and new output directory"
        )
