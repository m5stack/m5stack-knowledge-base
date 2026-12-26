"""Import approved public Git blobs or visible text from a pinned website capture.

The input plan lives beside the mirrored originals, outside the service and
its source tree. No network access, scripts, Markdown answers or queries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from kb.db import Store, canonical, digest, transaction
from kb.evidence_sources import INTEGRATION, REPOS, SITES, WEB
from kb.importer import Entry, Source, read_git, read_local, sync
from kb.originals import extension, validate_file


class Visible(HTMLParser):
    """Keep the site's own text and table order. Discard non-visible content."""

    hidden = frozenset({"script", "style", "head", "noscript", "template", "svg", "iframe"})
    blocks = frozenset(
        {
            "br",
            "div",
            "section",
            "li",
            "dt",
            "dd",
            "p",
            "tr",
            "td",
            "th",
            "pre",
            "h1",
            "h2",
            "h3",
            "h4",
        }
    )

    def __init__(self):
        super().__init__()
        self.skip = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skip.append(tag)
        if not self.skip and tag in self.blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.skip and tag == self.skip[-1]:
            self.skip.pop()
        if not self.skip and tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    @classmethod
    def extract(cls, html):
        parser = cls()
        parser.feed(html.decode("utf-8-sig"))
        parser.close()
        lines = (" ".join(s.split()) for s in "".join(parser.parts).splitlines())
        return ("\n".join(t for t in lines if t) + "\n").encode()


def _license(store, base, tmp, repo, rev, path):
    if path not in {"LICENSE", "firmware/LICENSE"}:
        raise ValueError("Expected a repository license")
    data = read_git(base, rev, path, store.max_bytes)
    key = f"public-code/{repo}/{rev}/{path}"
    validate_file(key, data, store.max_bytes)
    (tmp / key).parent.mkdir(exist_ok=True, parents=True)
    (tmp / key).write_bytes(data)
    ref = {"path": key, "sha256": hashlib.sha256(data).hexdigest()}
    return ref, Source(
        source=repo + " license",
        source_rev=rev,
        collection="licenses",
        root=str(tmp),
        entries=[
            Entry(
                **ref,
                metadata={
                    "role": "license",
                    "repo": repo,
                    "commit": rev,
                    "path_in_repo": path,
                },
            )
        ],
    )


def _source(store, root, tmp, plan):
    """Require reviewed, explicit input files. Recheck Git blobs before staging."""
    if "repo" in plan:
        repo = plan["repo"]
        if repo not in REPOS:
            raise ValueError("Unknown repository")
        rev = plan["commit"]
        entries = []
        base = root / (repo + ".git")
        if repo == INTEGRATION and (plan["paths"] != ["README.md"] or plan.get("license") != "LICENSE"):
            raise ValueError("Only the linked integration manual is in scope")
        if repo == "nuxt-m5-docs" and any(
            not re.fullmatch(r"static/compatible/product_[a-z_]+\.json", p) for p in plan["paths"]
        ):
            raise ValueError("Expected a public compatibility table")
        if len(plan["paths"]) != len(set(plan["paths"])):
            raise ValueError("Repeated source file")
        notice = None
        if name := plan.get("license"):
            notice, license_group = _license(store, base, tmp, repo, rev, name)
            yield license_group
        for path in sorted(plan["paths"]):
            if extension(path) not in {
                "py",
                "cpp",
                "cc",
                "dart",
                "hpp",
                "c",
                "h",
                "ino",
                "md",
                "rst",
                "json",
            }:
                raise ValueError("Unexpected source type")
            raw = read_git(base, rev, path, store.max_bytes)
            validate_file(path, raw, store.max_bytes)
            meta = {"role": "implementation", "title": Path(path).name}
            if notice and path.startswith(name.removesuffix("LICENSE")):
                meta["license_ref"] = notice
            entries.append(
                Entry(
                    path=path,
                    sha256=hashlib.sha256(raw).hexdigest(),
                    metadata=meta,
                )
            )
        yield Source(
            source=repo,
            source_rev=rev,
            collection="code:" + repo,
            connector="git",
            root=str(base),
            entries=entries,
        )
        return
    host = plan["site"]
    subject = plan["subject"]
    if not re.fullmatch("[a-zA-Z0-9_-]{2,80}", subject):
        raise ValueError("Invalid capture subject")
    url = SITES[host]
    if host == "tech.alpsalpine.com":
        url += subject + "/"
    elif subject != "MCP":
        raise ValueError("Invalid site capture")
    raw = read_local(root, subject + ".html", min(store.max_bytes, 2**20))
    text = Visible.extract(raw)
    if subject.encode() not in text or len(text) < 100:
        raise ValueError("Capture did not contain the subject")
    path = host + "/" + subject + ".txt"
    (tmp / host).mkdir(exist_ok=True)
    (tmp / path).write_bytes(text)
    yield Source(
        source=url,
        source_rev=hashlib.sha256(raw).hexdigest(),
        collection=WEB,
        root=str(tmp),
        entries=[
            Entry(
                path=path,
                sha256=hashlib.sha256(text).hexdigest(),
                metadata={"role": "web_reference", "title": host, "subject": subject},
            )
        ],
    )


def prepare(store, folder, expected=None):
    root = folder.resolve()
    plan = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    with TemporaryDirectory() as temp:
        sources = [src for p in plan for src in _source(store, root, Path(temp), p)]
        if not sources or len({s.source for s in sources}) != len(sources):
            raise ValueError("Expected distinct sources")
        with store.connect() as db:
            db.execute("BEGIN")
            for src in sources:
                channel = db.execute(
                    "SELECT channel,show_path FROM collections WHERE id=?", (src.collection,)
                ).fetchone()
                if channel and tuple(channel) != ("sync", int(src.collection != "licenses")):
                    raise ValueError("Existing collection policy differs")
                old = db.execute(
                    "SELECT id FROM snapshots WHERE collection=? AND source=? ORDER BY rowid DESC LIMIT 1",
                    (src.collection, src.source),
                ).fetchone()
                src.expected_snapshot = old[0] if old else None
                if src.connector == "git":
                    head = db.execute(
                        "SELECT v FROM settings WHERE k=?", ("head:" + src.collection,)
                    ).fetchone()
                    if head and not old:
                        raise ValueError("A different source owns this collection")
                    src.expected_head = head[0] if head else None
        manifest = [s.model_dump(mode="json", exclude={"root"}) for s in sources]
        fingerprint = digest(canonical(manifest))
        result = {"sha256": fingerprint, "sources": manifest}
        if expected is None:
            return result
        if expected != fingerprint:
            raise ValueError("Preview has changed")
        with store.connect() as db, transaction(db):
            for src in sources:
                show = int(src.collection != "licenses")
                db.execute(
                    "INSERT OR IGNORE INTO collections VALUES(?, 'sync', ?)", (src.collection, show)
                )
                row = db.execute(
                    "SELECT channel,show_path FROM collections WHERE id=?", (src.collection,)
                ).fetchone()
                if tuple(row) != ("sync", show):
                    raise ValueError("Collection policy changed")
        result["published"] = [sync(store, s, root) for s in sources]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    args = parser.parse_args()
    print(canonical(prepare(Store.from_env(), args.folder, args.apply)))


if __name__ == "__main__":
    main()
