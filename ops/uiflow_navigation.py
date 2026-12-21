"""Optional topic navigation derived from declarations in an approved Git snapshot."""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections import Counter
from pathlib import PurePosixPath

from pydantic import Field

from kb.access import Model, Short
from kb.db import canonical
from kb.uiflow_navigation import PREFIX
from ops.product_sync import Checksum

_INCLUDE = re.compile(
    r"\.\. literalinclude::\s+((?:\.\./)+examples/(?:[\w.+-]+/)+[\w.+-]+\.py)", re.ASCII
)
_BLOCK = re.compile(r"\|([\w.+-]+\.m5f2)\|", re.ASCII)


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


def _projects(paths):
    return Counter(
        PurePosixPath(p).name for p in paths if p.startswith("examples/") and p.endswith(".m5f2")
    )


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


def collect(files, pages):
    """Only exact admitted paths. A project also needs its explicit, unambiguous RST label."""
    accepted = {p.path for p in pages if p.role == "example"}
    names = _projects(files)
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
        if examples:
            topics[rst] = Topic(sha256=hashlib.sha256(raw).hexdigest(), examples=examples)
    return topics


def validate(topics, pages):
    sources = _sources(pages)
    admitted = {p.path for p in pages if p.role == "example"}
    names = _projects(admitted)
    for page in pages:
        if page.input_path in topics and topics[page.input_path].sha256 != page.input_sha256:
            raise ValueError("Mismatched RST source digest")
    for rst, topic in topics.items():
        scripts = [e.path for e in topic.examples]
        if rst not in sources or len(set(scripts)) != len(scripts):
            raise ValueError("Invalid UIFlow2 topic")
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
