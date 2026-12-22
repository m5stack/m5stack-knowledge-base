"""Optional topic navigation derived from declarations in an approved Git snapshot."""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections import Counter
from pathlib import PurePosixPath
from typing import NamedTuple

from pydantic import Field

from kb.access import Model, Short
from kb.db import canonical
from kb.uiflow_navigation import PREFIX
from ops.product_sync import Checksum

_INCLUDE = re.compile(
    r"\.\. literalinclude::\s+((?:\.\./)+examples/(?:[\w.+-]+/)+[\w.+-]+\.py)", re.ASCII
)
_BLOCK = re.compile(r"\|([\w.+-]+\.m5f2)\|", re.ASCII)


class _Pin(NamedTuple):
    path: str
    line: int
    sha256: str
    inline_end: int | None = None


def _inline(path, start, end, sha):
    return ((_Pin(path, start, sha, end),),)


# Reviewed against uiflow_micropython cef43c450270517b7a0e529e8423feacd7cf0433.
# Each group is indivisible. The first script has a full path in the RST or
# matches its complete inline program (AST equality checked offline). Further
# entries are explicitly named siblings, never inferred by scanning imports.
_REVIEWED = {
    (
        "docs/source/hardware/usbhost.rst",
        "3c81f32442fe5a5ebd125746dcdc7480d05974cb2d9e81d071453622721622aa",
    ): (
        (
            _Pin(
                "examples/hardware/usbhost/tab5_usb_mouse_demo.py",
                45,
                "e5dc42283ce940e284bd198872dd72c8acc44db929838878ea5d2a9856f81230",
            ),
            _Pin(
                "examples/hardware/usbhost/tab5_mouse_transport.py",
                46,
                "9724107498b82ee6eef40b4ceba81ebdb4f3d16402fa90e2eda658e7f66a72c6",
            ),
        ),
        (
            _Pin(
                "examples/hardware/usbhost/tab5_uvc_camera.py",
                255,
                "b6e4098a3230f082f82438f6efc7a372e5eab48ad0961b038bb1b46022b25949",
            ),
        ),
    ),
    (
        "docs/source/module/ain4.rst",
        "3788de47c053984888d92490fc70723d5a190c03605648573ec484c5d5eef7e0",
    ): _inline(
        "examples/module/ain4/ain4_core2_example.py",
        13,
        60,
        "aa9b0a387345e4abb74df47c0f668f39de1f918de5953575e0c2b29582ac9f56",
    ),
    (
        "docs/source/module/hmi.rst",
        "15925dbcb6be7dfef2f2c7c86da7afc2ed489024aa1ce6ffbec752695501b0d3",
    ): _inline(
        "examples/module/hmi/hmi_core2_example.py",
        13,
        90,
        "c2018862cea52bf9d1613126e3eba8e95c1cb5247c6775e9c25689908e4cd104",
    ),
    (
        "docs/source/module/plus.rst",
        "241182e6df612ef76c911cc9182005683fcf832aa4959355cd4cbd98ff1b305a",
    ): _inline(
        "examples/module/plus/plus_core2_example.py",
        13,
        66,
        "71c779e9b7a878988069c9c75a2249fc19fd941758f5b4957c0a4cf9edb47a47",
    ),
    (
        "docs/source/unit/tmos.rst",
        "ee77845800c6de68350aab446d8063fa6c342168d29d961c073352a5108ae7b3",
    ): _inline(
        "examples/unit/tmos/tmos_cores3_example.py",
        13,
        101,
        "e16b9f925fee23ebe938420890d7b04dac03e05ca198052a5497d63038afa79a",
    ),
}


class Example(Model):
    path: Short
    line: int = Field(gt=0, strict=True)
    block_line: int | None = Field(default=None, gt=0, strict=True)

    def paths(self):
        yield self.path, self.line
        if self.block_line is not None:
            yield self.path[:-3] + ".m5f2", self.block_line


class Topic(Model):
    sha256: Checksum
    examples: list[Example] = Field(min_length=1, max_length=64)


def _sources(pages):
    return {p.rst_source for p in pages if p.role == "api_reference" and p.locale == "en"}


def _names(paths):
    return Counter(posixpath.basename(p) for p in paths if p.startswith("examples/"))


def _cited(group, rows):
    for i, pin in enumerate(group):
        if not 0 < pin.line <= len(rows):
            return False
        if pin.inline_end is not None:
            if not (
                3 <= pin.line <= pin.inline_end <= len(rows)
                and rows[pin.line - 3].strip() == "Micropython Example::"
                and not rows[pin.line - 2].strip()
                and rows[pin.line - 1].strip()
                and rows[pin.inline_end - 1].strip()
                and all(
                    not v.strip() or v.startswith("    ") for v in rows[pin.line - 1 : pin.inline_end]
                )
                and not next((v for v in rows[pin.inline_end :] if v.strip()), "").startswith("    ")
            ):
                return False
        else:
            path = posixpath.basename(pin.path) if i else pin.path
            if f"``{path}``" not in rows[pin.line - 1]:
                return False
    return True


def _reviewed(rst, sha, pages, names, duplicates, *, files=None, requested=None):
    """Match only an audited source pair in this snapshot, including on bundle replay."""
    groups = _REVIEWED.get((rst, sha))
    if not groups:
        return None
    if not any(
        p.input_path == rst
        and p.input_sha256 == sha
        and p.edition == "rst"
        and p.locale == "en"
        and not p.redacted
        for p in pages
    ):
        return []
    admitted = {p.path: p.sha256 for p in pages if p.role == "example"}
    rows = files[rst].decode("utf-8-sig").splitlines() if files is not None else None
    examples = []
    for group in groups:
        if requested is not None and requested.isdisjoint(p.path for p in group):
            continue
        if any(admitted.get(p.path) != p.sha256 for p in group):
            continue
        if duplicates and any(p.inline_end and p.path in duplicates.values() for p in group):
            continue
        if any(
            names[posixpath.basename(p.path)] != 1
            or posixpath.dirname(p.path) != posixpath.dirname(group[0].path)
            for p in group[1:]
        ):
            continue
        if rows is not None and (
            not _cited(group, rows)
            or any(hashlib.sha256(files.get(p.path, b"")).hexdigest() != p.sha256 for p in group)
        ):
            continue
        examples.extend(Example(path=p.path, line=p.line) for p in group)
    return examples


def _rows(raw):
    # A quoted directive or block label inside a code sample is not an instruction.
    skip = None
    for n, row in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        text = row.lstrip()
        depth = len(row) - len(text)
        if not text or (skip is not None and depth > skip):
            continue
        skip = None
        if (
            text == ".."
            or text.startswith(
                (".. code-block::", ".. code::", ".. raw::", ".. parsed-literal::", ".. |")
            )
            or (text.startswith(".. ") and "::" not in text)
            or (not text.startswith(".. ") and text.endswith("::"))
        ):
            skip = depth
            continue
        yield n, row


def collect(files, pages, duplicates=None):
    """Only exact admitted paths. A project also needs its explicit, unambiguous RST label."""
    accepted = {p.path for p in pages if p.role == "example"}
    names = _names(files)
    topics = {}
    for rst in sorted(_sources(pages)):
        raw = files[rst]
        scripts, labels = {}, {}
        for n, row in _rows(raw):
            if match := _INCLUDE.fullmatch(row.strip()):
                path = posixpath.normpath(posixpath.join(posixpath.dirname(rst), match[1]))
                if path in accepted:
                    scripts.setdefault(path, n)
            for name in _BLOCK.findall(row):
                labels.setdefault(name, n)
        examples = []
        for path, line in scripts.items():
            project = path[:-3] + ".m5f2"
            name = PurePosixPath(project).name
            block = labels.get(name) if project in accepted and names[name] == 1 else None
            examples.append(Example(path=path, line=line, block_line=block))
        sha = hashlib.sha256(raw).hexdigest()
        if not examples:
            examples = _reviewed(rst, sha, pages, names, duplicates, files=files)
        if examples:
            topics[rst] = Topic(sha256=sha, examples=examples)
    return topics


def validate(topics, pages, duplicates=None):
    sources = _sources(pages)
    admitted = {p.path for p in pages if p.role == "example"}
    names = _names(admitted)
    if duplicates:
        names.update(_names(p for p in duplicates if p.endswith(".py")))
    for page in pages:
        if page.input_path in topics and topics[page.input_path].sha256 != page.input_sha256:
            raise ValueError("Mismatched RST source digest")
    for rst, topic in topics.items():
        scripts = [e.path for e in topic.examples]
        if rst not in sources or len(set(scripts)) != len(scripts):
            raise ValueError("Invalid UIFlow2 topic")
        reviewed = _reviewed(rst, topic.sha256, pages, names, duplicates, requested=set(scripts))
        if reviewed is not None and reviewed != topic.examples:
            raise ValueError("Unverified UIFlow2 example group")
        for example in topic.examples:
            if not example.path.endswith(".py"):
                raise ValueError("Expected an admitted Python example")
            for path, _ in example.paths():
                if path not in admitted or (
                    path.endswith(".m5f2") and names[PurePosixPath(path).name] != 1
                ):
                    raise ValueError("Unknown or ambiguous example")


def bindings(bundle, pages, snapshot):
    """Pin actual asset IDs after publication, even when unchanged files retain older commits."""
    rows = {}
    for page in bundle.pages:
        if page.role != "api_reference" or not (topic := bundle.topic_examples.get(page.rst_source)):
            continue
        entries = [
            [pages[path]["asset_id"], path, pages[path]["sha256"], line]
            for example in topic.examples
            for path, line in example.paths()
        ]
        rows[PREFIX + pages[page.path]["asset_id"]] = canonical(
            {
                "snapshot": snapshot,
                "commit": bundle.target,
                "rst": page.rst_source,
                "sha256": topic.sha256,
                "entries": entries,
            }
        )
    return rows
