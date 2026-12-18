"""Import a reviewed allowlist. A scan never infers withdrawals from missing files."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import Field

from .access import Collection, Model, Short, relative
from .db import advance, canonical, check, digest, now, transaction, uid
from .originals import current, metadata, publish, stage


class Entry(Model):
    path: str
    metadata: dict = Field(default_factory=dict)
    doc_key: Short | None = None
    reference_only: bool = False
    sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class Source(Model):
    source: Short
    collection: Collection
    source_rev: Short
    connector: Literal["directory", "git", "references"] = "directory"
    root: str | None = None
    entries: list[Entry] = Field(min_length=1)
    expected_snapshot: Short | None = None
    current_release: bool = True


def read_local(root, path, max_bytes):
    """Open each component relative to the last verified directory descriptor."""
    parts = relative(path).split("/")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(fd)
            check(stat.S_ISREG(before.st_mode), 400, "Expected regular file")
            check(before.st_size <= max_bytes, 413, "File too large")
            data = stream.read(max_bytes + 1)
            after = os.fstat(fd)
            check(
                before.st_mtime_ns == after.st_mtime_ns and before.st_size == len(data),
                409,
                "Source changed during read",
            )
            return data
    finally:
        os.close(directory)


def read_git(root, commit, path, max_bytes):
    import re

    check(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit), 400, "Pin a full commit ID")

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(root), *args],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            timeout=60,
        )

    check(
        git("rev-parse", "--verify", commit + "^{commit}").strip().decode() == commit,
        400,
        "Invalid commit",
    )
    item = git("ls-tree", "-z", commit, "--", relative(path))
    info, _, actual = item.partition(b"\t")
    check(
        actual == path.encode() + b"\0" and info.startswith((b"100644 blob ", b"100755 blob ")),
        400,
        "Expected one ordinary Git file",
    )
    blob = info.split()[-1].decode()
    check(int(git("cat-file", "-s", blob)) <= max_bytes, 413, "Git file too large")
    data = git("cat-file", "blob", blob)
    check(not data.startswith(b"version https://git-lfs.github.com/spec/"), 415, "LFS content missing")
    return data


def sync(store, source: Source, base: Path):
    root = base / (source.root or ".")
    code = source.collection.startswith("code:")
    seen = set()
    entries = []
    with store.connect() as db:
        start = db.execute(
            """SELECT id,source_rev FROM snapshots WHERE source=? AND collection=?
                             ORDER BY rowid DESC LIMIT 1""",
            (source.source, source.collection),
        ).fetchone()
    start_id = start["id"] if start else None
    if start and source.source_rev != start["source_rev"] and source.expected_snapshot != start_id:
        check(False, 409, "Changing snapshots requires expected_snapshot")
    for entry in source.entries:
        path = relative(entry.path)
        check(path not in seen, 409, "Duplicate source path")
        seen.add(path)
        values = dict(entry.metadata, path=path, source=source.source, source_rev=source.source_rev)
        if code:
            repo = source.collection[5:]
            values.update(
                kind="source_code",
                repo=repo,
                commit=source.source_rev,
                path_in_repo=path,
                path=source.source_rev + "/" + path,
                is_current=source.current_release,
                family=repo + "-" + digest(path),
            )
        key = entry.doc_key or "src-" + digest(canonical([source.source, values["path"]]))
        values = metadata(source.collection, key, values)
        blob = None
        if entry.reference_only or source.connector == "references":
            check(not entry.sha256, 400, "Reference-only entries do not carry local checksums")
        else:
            check(source.root is not None, 400, "Require explicit source root")
            if source.connector == "git":
                data = read_git(root, source.source_rev, path, store.max_bytes)
            else:
                data = read_local(root, path, store.max_bytes)
            if entry.sha256:
                check(hashlib.sha256(data).hexdigest() == entry.sha256, 400, "Source digest mismatch")
            blob = stage(store, values["path"], data)
        entries.append((key, values, blob))
    check(len({k for k, _, _ in entries}) == len(entries), 409, "Duplicate business key")
    with store.connect() as db, transaction(db):
        latest = db.execute(
            """SELECT id FROM snapshots WHERE source=? AND collection=?
                             ORDER BY rowid DESC LIMIT 1""",
            (source.source, source.collection),
        ).fetchone()
        check(
            (latest[0] if latest else None) == start_id,
            409,
            "Concurrent source import",
        )
        reports = []
        for key, values, blob in entries:
            old = current(db, source.collection, key)
            if old:
                check(
                    json.loads(old["metadata"])["source"] == source.source,
                    409,
                    "Independent source owns key",
                )
                check(blob or not old["sha256"], 409, "Cannot replace an original with a reference")
            reports.append(
                publish(
                    db, source.collection, key, values, blob, expected=old["revision"] if old else None
                )
            )
        changed = sum(r["status"] == "published" for r in reports)
        if latest and not changed and start["source_rev"] == source.source_rev:
            snapshot = latest[0]
        else:
            snapshot = uid("s")
            db.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    snapshot,
                    source.source,
                    source.collection,
                    source.source_rev,
                    source.connector,
                    digest(canonical(sorted(seen))),
                    len(seen),
                    1,
                    now(),
                ),
            )
        head_changed = False
        if code and source.current_release:
            cur = db.execute(
                """INSERT INTO settings VALUES(?,?) ON CONFLICT(k)
                DO UPDATE SET v=excluded.v WHERE v<>excluded.v""",
                ("head:" + source.collection, source.source_rev),
            )
            if cur.rowcount:
                head_changed = True
                advance(db)
        # A retry of an already applied conditional plan may be a no-op. Never let a stale
        # precondition replace a later correction or switch the active release.
        if source.expected_snapshot is not None and source.expected_snapshot != start_id:
            check(
                snapshot == start_id and not head_changed,
                409,
                "Stale expected_snapshot",
            )
        return {
            "snapshot": snapshot,
            "collection": source.collection,
            "registered": len(entries),
            "changed": changed,
            "references": sum(b is None for _, _, b in entries),
        }


def import_plan(store, path):
    config = json.loads(path.read_text(encoding="utf-8"))
    sources = [Source.model_validate(item) for item in config["sources"]]
    for source in sources:
        yield sync(store, source, path.parent)
