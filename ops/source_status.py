"""Compare pinned local Git inputs without reading documents or changing a release."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path

from kb.access import relative
from ops import center_source as center
from ops import portal_catalog, product_media
from ops import uiflow_source as flow
from ops.prepare_firmware import git

PORTAL, PRODUCTS, MEDIA, LANGUAGES = (
    "internal-docs",
    "products-docs",
    "product-media",
    "product-languages",
)
DOCS = (PRODUCTS, MEDIA, LANGUAGES, center.COLLECTION)
SOURCES = (PORTAL, *DOCS, flow.COLLECTION)
# A product page can change both its attachment references and translation ownership.
INPUTS = {
    "portal_page": (PORTAL,),
    "portal_navigation": (PORTAL,),
    "catalog_cn": DOCS,
    "catalog_localized": (LANGUAGES, MEDIA, center.COLLECTION),
    "product_cn": (PRODUCTS, MEDIA, LANGUAGES),
    "product_localized": (LANGUAGES, MEDIA),
    "protocol": (MEDIA, center.COLLECTION),
    "attachment": (MEDIA,),
    "tutorial": (center.COLLECTION,),
    "directory": (center.COLLECTION,),
    "uiflow_notice": (flow.COLLECTION,),
    "uiflow_page": (flow.COLLECTION,),
    "uiflow_example": (flow.COLLECTION,),
}


def _category(source, path):
    if relative(path) != path:
        return "unknown"
    if source == PORTAL:
        if path == portal_catalog._FILE:
            return "portal_navigation"
        if path.startswith("doc/") and path.lower().endswith(".md"):
            return "portal_page"
        return "unknown" if path.startswith(("doc/", "public/")) else "outside"
    if source == flow.COLLECTION:
        if path in {p for p, _ in flow.NOTICES.values()}:
            return "uiflow_notice"
        if flow._approved(path):
            return "uiflow_example" if path.startswith("examples/") else "uiflow_page"
        watched = (flow.RST, flow.PO, flow.SKILL + "/", "examples/")
        return "unknown" if path.startswith(watched) else "outside"
    if path in center.CATALOGS.values():
        return "catalog_cn" if path == center.CATALOGS["zh_CN"] else "catalog_localized"
    if path == "libs/static-cache.js" or path in {"static/" + p for p in center.DIRECTORIES}:
        return "directory"
    if not path.startswith("static/"):
        return "outside"
    locale, _, rest = path.removeprefix("static/").partition("/")
    if locale == "zh_CN" and product_media._EXT.search(rest):
        return "attachment"
    if locale not in center.CATALOGS or not rest.endswith(".md") or any(c in rest for c in "?#%"):
        return "unknown"
    if rest.partition("/")[0] in center.PRODUCT_ROOTS or rest[:-3] in center.PRODUCT_FILES:
        return "product_cn" if locale == "zh_CN" else "product_localized"
    if locale == "zh_CN" and rest.startswith("protocol/"):
        return "protocol"
    return "tutorial"


def _changes(source, raw):
    # Keep both sides of moves, including moves into or out of a watched tree.
    fields = raw.split(b"\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError
    categories, hits = Counter(), Counter()
    for i in range(0, len(fields), 2):
        old, new, _, _, kind = fields[i].removeprefix(b":").split()
        if kind not in {b"A", b"D", b"M", b"T"}:
            raise ValueError
        try:
            category = _category(source, fields[i + 1].decode())
        except ValueError:
            category = "unknown"
        if {old, new} - {b"100644", b"100755", b"000000"}:
            category = "unknown"
        categories[category] += 1
        if source in INPUTS.get(category, ()):
            hits[kind.decode()] += 1
    return {
        "categories": categories,
        "hits": hits,
        "status": "review" if hits or categories["unknown"] else "no_input_diff",
    }


def _compare(source, repo, published, target):
    def run(*args):
        return git(repo, "--no-optional-locks", "--literal-pathspecs", *args)

    if not repo or not Path(repo).is_dir() or run("rev-parse", "--show-prefix").strip(b"\n"):
        return {"reason": "repository_root_required"}
    if run("rev-parse", "--is-shallow-repository").strip() != b"false":
        return {"reason": "shallow_history"}
    grafts = os.fsdecode(run("rev-parse", "--git-path", "info/grafts").removesuffix(b"\n"))
    if os.path.lexists(Path(repo) / grafts):
        return {"reason": "grafted_history"}
    for revision in (published, target):
        if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision):
            return {"reason": "full_commit_required"}
        try:
            resolved = run("rev-parse", "--quiet", "--verify", revision + "^{commit}")
        except subprocess.CalledProcessError as error:
            if error.returncode == 1:
                return {"reason": "commit_missing_or_invalid"}
            raise
        if resolved.strip() != revision.encode():
            return {"reason": "commit_missing_or_invalid"}
    try:
        run("merge-base", "--is-ancestor", published, target)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return {"reason": "not_ancestor"}
        raise
    root = {PORTAL: "doc", flow.COLLECTION: flow.RST.rstrip("/")}.get(source, "static")
    if not run("ls-tree", "-d", "-z", published, "--", root):
        return {"reason": "published_root_missing"}
    raw = run(
        "diff-tree",
        "--raw",
        "-r",
        "-z",
        "--no-commit-id",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        published,
        target,
        "--",
    )
    result = _changes(source, raw)
    result["same_commit"] = published == target
    if not run("ls-tree", "-d", "-z", target, "--", root):
        result.update(status="unverified", reason="target_root_missing")
    return result


def check(source, repo, published, target):
    if source not in SOURCES:
        return {"status": "unverified", "reason": "unknown_source"}
    try:
        result = _compare(source, repo, published, target)
    except (OSError, ValueError, subprocess.SubprocessError):
        # Exceptions and Git diagnostics may include private arguments.
        result = {"reason": "git_or_object_error"}
    return {"source": source, "status": "unverified", **result}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See python -m ops.source_status --help\n")


def main(argv=None):
    parser = _Parser(prog="python -m ops.source_status", allow_abbrev=False, description=__doc__)
    parser.add_argument(
        "--check",
        nargs=4,
        action="append",
        required=True,
        metavar=("SOURCE", "LOCAL_REPO", "PUBLISHED", "TARGET"),
        help="Repeat for each release. " + ", ".join(SOURCES),
    )
    checks = [check(*args) for args in parser.parse_args(argv).check]
    statuses = ("no_input_diff", "review", "unverified")
    code = max(statuses.index(row["status"]) for row in checks)
    omitted = sorted(set(SOURCES) - {row.get("source") for row in checks})
    print(
        json.dumps({"status": statuses[code], "checks": checks, "not_checked": omitted}, sort_keys=True)
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
