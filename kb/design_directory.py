"""Optional parent folder reference for an already cited STL viewer item."""

from __future__ import annotations

import hashlib
import re
import stat

from .originals import blob_path

_ROOT = "https://github.com/m5stack/M5_Hardware/"
_HEADING = "## 结构文件"
_LIMIT = 2 * 1024 * 1024


def _label(name, product):
    # Some older pages spell Unit first in the title and last in the link.
    words = re.split(r"[- ]+", name)
    title = re.split(r"[- ]+", product)
    return words == title or (title[:1] == ["Unit"] and words == title[1:] + ["Unit"])


def folder_line(text, asset, sku):
    """Require one visible folder followed by a viewer of direct children."""
    lines = text.splitlines()
    name = asset.get("product")
    path = asset.get("path", "")
    if (
        not name
        or not sku
        or not re.fullmatch(
            r"Products/[^/?#<>\"\\]+/Structures/[^/?#<>\"\\]+\.stl", path, re.IGNORECASE
        )
        or lines[:3] != [f"# {name}", "", f'<span class="product-sku">SKU:{sku}</span>']
        or text.count("product-sku") != 1
        or asset.get("sku") not in [code.strip() for code in sku.split("/")]
        or lines.count(_HEADING) != 1
    ):
        return None
    heading = lines.index(_HEADING)
    prefix = "\n".join(lines[:heading])
    if (
        "<!--" in prefix
        or re.search(
            r"(?m)^\s*(?:~~~|`{4})|<(?:details|template|script|style)\b", prefix, re.IGNORECASE
        )
        or len(re.findall(r"(?m)^ *```", prefix)) % 2
    ):
        return None
    section = []
    for pos, line in enumerate(lines[heading + 1 :], heading + 2):
        if line.startswith("## "):
            break
        if line.strip():
            section.append((pos, line))
    if len(section) < 4 or section[1][1] != "<StlViewer>" or section[-1][1] != "</StlViewer>":
        return None
    folder = path.rsplit("/", 1)[0]
    directory = _ROOT + "tree/master/" + folder
    original = _ROOT + "blob/master/" + path
    if text.count(original) != 1 or text.count(directory) != 1:
        return None
    number, link = section[0]
    match = re.fullmatch(r"- \[([^\[\]]+) 结构文件\]\(" + re.escape(directory) + r"\)", link)
    if not match or not _label(match[1], name):
        return None
    child = re.escape(_ROOT + "blob/master/" + folder + "/")
    target = None
    for pos, item in section[2:-1]:
        if not re.fullmatch(r' {0,3}<StlItem src="' + child + r'[^/?#<>"\\]+\.[sS][tT][lL]" />', item):
            return None
        if item.strip() == f'<StlItem src="{original}" />':
            target = pos
    return number if target and target == asset.get("evidence_line") else None


def reference(store, asset, ref, cite):
    if (
        asset.get("collection") != "design-sources"
        or asset.get("kind") != "design_source"
        or asset.get("role") != "mechanical"
        or asset.get("ext") != "stl"
        or asset.get("evidence_collection") != "products-docs"
        or not asset.get("evidence_source_rev")
        or asset.get("evidence_source_rev") != cite["source_rev"]
        or asset.get("evidence_sha256") != ref["sha256"]
        or not 0 < ref["size_bytes"] <= _LIMIT
    ):
        return None
    sha = ref["sha256"]
    try:
        path = blob_path(store, sha)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != ref["size_bytes"]:
            return None
        with path.open("rb") as stream:
            raw = stream.read(info.st_size + 1)
        if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != sha:
            return None
        line = folder_line(raw.decode("utf-8-sig"), asset, ref["sku"])
    except (OSError, ValueError):
        return None
    if line:
        return {"purpose": "design_directory", "citation": dict(cite, line_start=line, line_end=line)}
    return None
