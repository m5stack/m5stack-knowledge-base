"""Consistent offline recovery without reactivating old credentials, links or jobs."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, closing, contextmanager, nullcontext
from datetime import datetime
from itertools import combinations, groupby
from pathlib import Path
from threading import Event

from fastapi import HTTPException

from . import knowledge, pdf_index, request_audit, review_policy
from .db import Store, advance, audit, canonical, check, now, setting, transaction
from .guide_review import GuideReview
from .importer import read_local
from .originals import (
    ASSET,
    as_asset,
    blob_path,
    indexable,
    sync_dir,
    unavailable,
    valid_blob,
    verified_bytes,
)
from .pdf_review import Review
from .worker import ensure_index, parse_source, reindex


def _destination(target: Path):
    target = target.absolute()
    check(not os.path.lexists(target), 409, "Choose an unused destination")
    try:
        check(
            ".." not in target.parts and target.parent.resolve() == target.parent,
            409,
            "Choose a destination without symbolic links",
        )
    except (OSError, RuntimeError):
        check(False, 409, "Invalid destination parent")
    return target


def checksum(filename):
    with filename.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def incidents(store: Store):
    with store.connect() as db:
        return [
            dict(row)
            for row in db.execute("""
                SELECT i.sha256, i.detected_at, a.size_bytes, count(*) AS revisions
                FROM incidents i JOIN assets a USING(sha256)
                WHERE i.resolved_at IS NULL GROUP BY i.sha256, a.size_bytes
                ORDER BY detected_at, i.sha256""")
        ]


def repair_original(store: Store, sha: str, source: Path):
    """Replace one damaged object with identical bytes. Never publish a new document."""
    with store.connect() as db:
        row = db.execute(
            """SELECT size_bytes FROM assets JOIN incidents USING(sha256)
               WHERE sha256=? AND resolved_at IS NULL AND availability='unavailable' LIMIT 1""",
            (sha,),
        ).fetchone()
        check(row, 409, "No open incident for that object")
        size = row["size_bytes"]
        target = blob_path(store, sha)
        data = read_local(source.parent, source.name, size)
        check(len(data) == size and hashlib.sha256(data).hexdigest() == sha, 409, "Wrong repair bytes")
        # Close and sync the replacement before the short publication transaction.
        with tempfile.TemporaryDirectory(dir=store.root / "staging") as staging:
            replacement = Path(staging) / sha
            with replacement.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            check(valid_blob(replacement, sha, size), 503, "Replacement verification failed")
            with transaction(db):
                changed = db.execute(
                    "UPDATE incidents SET resolved_at=? WHERE sha256=? AND resolved_at IS NULL",
                    (now(), sha),
                )
                check(changed.rowcount == 1, 409, "Incident already resolved")
                target.parent.mkdir(mode=0o700, exist_ok=True)
                check(not target.parent.is_symlink(), 409, "Unexpected storage directory")
                sync_dir(target.parent.parent)
                os.replace(replacement, target)
                sync_dir(target.parent)
                check(valid_blob(target, sha, size), 503, "Stored object verification failed")
                affected = db.execute(
                    """UPDATE assets SET availability='available'
                       WHERE sha256=? AND size_bytes=? AND availability='unavailable'""",
                    (sha, size),
                ).rowcount
                check(affected, 409, "No affected revisions")
                advance(db)
                rows = db.execute(
                    ASSET
                    + """AND sha256=? AND current_revision=revision
                               AND parse_status IN ('pending','failed')""",
                    (sha,),
                ).fetchall()
                queued = sum(reindex(db, "local", doc_id=r["doc_id"]) for r in rows)
                audit(db, "local", "original.repair", 200, size_bytes=size)
        return {"sha256": sha, "size_bytes": size, "revisions": affected, "queued": queued}


def inventory(db):
    check(
        db.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
        409,
        "Manifest integrity check failed",
    )
    check(not db.execute("PRAGMA foreign_key_check").fetchone(), 409, "Broken reference")
    check(
        not db.execute("""SELECT 1 FROM documents d LEFT JOIN assets a
                        ON d.doc_id=a.doc_id AND a.revision=d.current_revision WHERE a.asset_id IS NULL""").fetchone(),
        409,
        "Invalid revision pointer",
    )
    return db.execute("""SELECT DISTINCT sha256,size_bytes FROM assets
                       WHERE sha256 IS NOT NULL ORDER BY sha256""").fetchall()


def _report(db, blobs):
    return {
        "unique_blobs": len(blobs),
        "bytes": sum(size for _, size in blobs),
        "catalog_generation": int(setting(db, "catalog_generation")),
        "revisions": db.execute("SELECT count(*) FROM assets").fetchone()[0],
    }


def _restorable_objects(db):
    blobs = inventory(db)
    # A retry or an interrupted repair can put the exact bytes back while the
    # manifest still withholds them. Rebuilding skips unavailable revisions.
    check(
        not db.execute("SELECT 1 FROM incidents WHERE resolved_at IS NULL LIMIT 1").fetchone()
        and not db.execute("SELECT 1 FROM assets WHERE availability='unavailable' LIMIT 1").fetchone(),
        409,
        "Backup has unresolved original incidents. Repair originals and take a fresh backup",
    )
    return blobs


def _backup_inventory(source: Path, expected: str | None = None):
    """Check the same closed manifest before either verification or restoration."""
    manifest = source / "snapshot.sqlite"
    info = source / "backup.json"
    check(
        not any(p.is_symlink() for p in (source, manifest, info, source / "sources")),
        409,
        "Unexpected backup link",
    )
    check(
        not any((source / ("snapshot.sqlite" + ext)).exists() for ext in ("-wal", "-journal", "-shm")),
        409,
        "Expected a closed backup",
    )

    def unique_fields(pairs):
        fields = dict(pairs)
        check(len(fields) == len(pairs), 409, "Duplicate backup metadata field")
        return fields

    try:
        meta = json.loads(info.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
        checksum_before = checksum(manifest)
        check(
            isinstance(meta, dict) and meta.get("manifest_sha256") == checksum_before,
            409,
            "Invalid backup digest",
        )
        check(expected is None or expected == checksum_before, 409, "Unexpected backup digest")
        # An immutable read prevents SQLite creating sidecar files on archival media.
        uri = manifest.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            check(
                db.execute("PRAGMA user_version").fetchone()[0] == 1, 409, "Unsupported backup manifest"
            )
            blobs = _restorable_objects(db)
            report = _report(db, blobs)
        check(
            meta.keys() == report.keys() | {"created_at", "manifest_sha256"}
            and isinstance(meta["created_at"], str)
            and datetime.fromisoformat(meta["created_at"]).tzinfo is not None
            and all(type(meta[k]) is int and meta[k] >= 0 and meta[k] == v for k, v in report.items()),
            409,
            "Invalid backup inventory",
        )
        return {**report, "manifest_sha256": checksum_before}, blobs
    except (sqlite3.Error, ValueError, OSError, TypeError, RecursionError):
        check(False, 409, "Invalid or incomplete backup")


def verify_backup(source: Path, *, expected: str | None = None):
    """Inspect a closed backup on a second machine without creating a live library."""
    report, blobs = _backup_inventory(source, expected)
    store = Store(source, pdf_review=Review(), guide_review=GuideReview())
    for sha, size in blobs:
        path = blob_path(store, sha)
        check(
            not path.parent.is_symlink() and valid_blob(path, sha, size),
            409,
            "Missing or damaged backup object",
        )
    try:
        final = checksum(source / "snapshot.sqlite")
    except OSError:
        check(False, 409, "Invalid or incomplete backup")
    check(final == report["manifest_sha256"], 409, "Backup changed during verification")
    return {**report, "pinned": expected is not None}


def _copy_workers():
    # Each worker holds two directory chains of three descriptors and at most
    # two files. Leave room for SQLite, standard streams and the interpreter.
    if os.name == "posix":
        import resource

        limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        if limit != resource.RLIM_INFINITY:
            return max(1, min(8, (limit - 16) // 8))
    return 8


@contextmanager
def _copy_input(context):
    # Only translate failures opening and validating the source. A destination
    # write or fsync must propagate its own error, e.g. ENOSPC.
    with ExitStack() as stack:
        try:
            opened = stack.enter_context(context)
        except OSError:
            check(False, 409, "Missing or damaged source object")
        yield opened


def _copy_bucket(source, dest, prefix, entries, stopped):
    if stopped.is_set():
        return
    with (
        _copy_input(_bucket(source, prefix)) as inputs,
        _bucket(dest, prefix, create=True) as outputs,
    ):
        for sha, size in entries:
            if stopped.is_set():
                return
            with _copy_input(_checked_object(inputs, sha, size)) as (reader, _):
                copied = _copy_object(reader, outputs, sha)
            # Reopen and hash the staged bytes, checking that the directory
            # entry still points at the independent file we just synced.
            try:
                with _checked_object(outputs, sha, size) as (_, actual):
                    unchanged = _state(actual) == _state(copied)
            except (OSError, HTTPException):
                unchanged = False
            check(unchanged, 409, "Copy verification failed")
        os.fsync(outputs)


def copy_objects(db, source, dest):
    """Copy into the private staging tree shared by full backups and restores."""
    blobs = _restorable_objects(db)
    # Inventory is sorted by digest. Materialize groupby results on the database
    # thread before handing at most 256 independent directories to the pool.
    groups = [(prefix, list(map(tuple, batch))) for prefix, batch in _buckets(blobs)]
    if groups:
        parent = dest.root / "sources"
        parent.mkdir(mode=0o700, exist_ok=True)
        stopped = Event()
        with ThreadPoolExecutor(max_workers=_copy_workers()) as pool:
            try:
                pending = [
                    pool.submit(_copy_bucket, source.root, dest.root, prefix, batch, stopped)
                    for prefix, batch in groups
                ]
                for done in as_completed(pending):
                    done.result()
            finally:
                # Let active copies close their descriptors before staging
                # cleanup, even when a worker failed or the user interrupted.
                stopped.set()
        sync_dir(parent)
    return _report(db, blobs)


def _stamp(info):
    # Adding a hard link changes ctime and link count, but never these fields.
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns


def _state(info):
    return _stamp(info), info.st_ctime_ns, info.st_nlink


def _backup_stamp(path):
    metadata = (path / "snapshot.sqlite", path / "backup.json")
    check(
        path.resolve() == path.absolute()
        and not any(
            os.path.lexists(path / name)
            for name in (
                "manifest.sqlite",
                "manifest.sqlite-wal",
                "manifest.sqlite-shm",
                "manifest.sqlite-journal",
                "index.sqlite",
                "snapshot.sqlite-wal",
                "snapshot.sqlite-shm",
                "snapshot.sqlite-journal",
            )
        )
        and all(stat.S_ISREG(p.lstat().st_mode) for p in metadata),
        409,
        "Expected a closed backup",
    )
    return tuple(_state(p.lstat()) for p in (path, *metadata))


def _live_stamp(root):
    manifest = root / "manifest.sqlite"
    info = manifest.lstat()
    check(
        root.resolve() == root.absolute() and stat.S_ISREG(info.st_mode),
        409,
        "Unexpected live manifest or directory",
    )
    for ext in ("wal", "shm", "journal"):
        try:
            sidecar = (root / f"manifest.sqlite-{ext}").lstat()
        except FileNotFoundError:
            continue
        check(stat.S_ISREG(sidecar.st_mode), 409, "Unexpected live manifest sidecar")
    # Its contents may legitimately advance after SQLite takes the snapshot.
    return _stamp(root.lstat())[:2], _stamp(info)[:2]


@contextmanager
def _directory(name, parent=None, *, create=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            raise
        os.mkdir(name, 0o700, dir_fd=parent)
        fd = os.open(name, flags, dir_fd=parent)
    try:
        yield fd
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        check(os.path.samestat(current, os.fstat(fd)), 409, "Backup directory changed")
    finally:
        os.close(fd)


@contextmanager
def new_directory(target: Path):
    target = _destination(target)
    # 逐层禁止跟随链接。创建完成后只保留父目录句柄，给并行复制留足文件描述符。
    with ExitStack() as stack:
        parent = stack.enter_context(_directory(target.anchor))
        for part in target.parts[1:-1]:
            parent = stack.enter_context(_directory(part, parent, create=True))
        identity = os.fstat(parent)
    with _directory(target.parent) as parent:
        check(os.path.samestat(identity, os.fstat(parent)), 409, "Destination parent changed")
        check(not os.path.lexists(target), 409, "Choose an unused destination")
        temp = target.with_name(".kb-partial-" + secrets.token_hex(16))
        os.mkdir(temp.name, 0o700, dir_fd=parent)
        initial = _object_stat(parent, temp.name)
        try:
            check(os.path.samestat(initial, temp.lstat()), 409, "Destination changed")
            yield Store(temp)
            with _directory(temp.name, parent) as staged:
                check(os.path.samestat(initial, os.fstat(staged)), 409, "Destination changed")
                os.fsync(staged)
            check(
                not os.path.lexists(target)
                and os.path.samestat(identity, target.parent.lstat())
                and temp.resolve() == temp
                and os.path.samestat(initial, temp.lstat())
                and os.path.samestat(initial, _object_stat(parent, temp.name)),
                409,
                "Destination changed",
            )
            os.rename(temp.name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        except BaseException:
            shutil.rmtree(temp.name, dir_fd=parent, ignore_errors=True)
            raise


def _buckets(rows):
    # Inventory order bounds open descriptors without reopening three levels
    # of directories for every object. Validate the full name before slicing.
    def prefix(row):
        sha = row[0]
        check(isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha), 409, "Invalid object name")
        return sha[:2]

    return groupby(rows, key=prefix)


@contextmanager
def _bucket(root, prefix, *, create=False):
    with (
        _directory(root) as base,
        _directory("sources", base, create=create) as objects,
        _directory(prefix, objects, create=create) as bucket,
    ):
        yield bucket


def _object_stat(folder, name):
    return os.stat(name, dir_fd=folder, follow_symlinks=False)


@contextmanager
def _object_file(folder, sha, *, create=False):
    if create:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    else:
        check(stat.S_ISREG(_object_stat(folder, sha).st_mode), 409, "Expected regular object")
        flags = os.O_RDONLY | os.O_NONBLOCK
    fd = os.open(sha, flags | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        before = os.fstat(fd)
        check(stat.S_ISREG(before.st_mode), 409, "Expected regular object")
        with os.fdopen(fd, "wb" if create else "rb", closefd=False) as stream:
            yield stream, before
    finally:
        os.close(fd)


@contextmanager
def _checked_object(folder, sha, size):
    with _object_file(folder, sha) as (stream, before):
        check(
            before.st_size == size
            and hashlib.file_digest(stream, "sha256").hexdigest() == sha
            and _state(os.fstat(stream.fileno()))
            == _state(before)
            == _state(_object_stat(folder, sha)),
            409,
            "Missing, damaged or changing backup input",
        )
        yield stream, before
        check(_state(_object_stat(folder, sha)) == _state(before), 409, "Backup input changed")


def _copy_object(reader, folder, sha):
    reader.seek(0)
    with _object_file(folder, sha, create=True) as (out, _):
        shutil.copyfileobj(reader, out)
        out.flush()
        os.fchmod(out.fileno(), 0o400)
        os.fsync(out.fileno())
        return os.fstat(out.fileno())


class _Reuse:
    """One invocation only. Links can originate only in this pinned archive."""

    def __init__(self, source, path, expected):
        self.path = path
        self.storage = _live_stamp(source.root)
        self.expected = expected
        self.stamp = _backup_stamp(path)
        _, blobs = _backup_inventory(path, expected)
        self.previous = {}
        self.live = {}
        self.outputs = {}
        self.reused = self.reused_bytes = 0
        # Check even objects absent from the new inventory before making a link.
        for prefix, batch in _buckets(blobs):
            with _bucket(path, prefix) as folder:
                for sha, size in batch:
                    with _checked_object(folder, sha, size) as (_, info):
                        check(stat.S_IMODE(info.st_mode) == 0o400, 409, "Expected 0400 backup object")
                        self.previous[sha] = info
        self.check_manifest()

    def check_manifest(self):
        check(
            _backup_stamp(self.path) == self.stamp
            and checksum(self.path / "snapshot.sqlite") == self.expected,
            409,
            "Prior backup changed",
        )

    def link(self, sha, source, folder, destination):
        prior = self.previous.get(sha)
        if prior is None:
            return None
        check(not os.path.samestat(source, prior), 409, "Prior backup aliases live storage")
        check(source.st_size == prior.st_size, 409, "Conflicting object sizes")
        if prior.st_dev != os.fstat(destination).st_dev:
            return None
        with _object_file(folder, sha) as (held, before):
            check(_state(before) == _state(prior), 409, "Prior object changed")
            try:
                os.link(sha, sha, src_dir_fd=folder, dst_dir_fd=destination, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in {
                    errno.EXDEV,
                    errno.EMLINK,
                    errno.EPERM,
                    errno.EACCES,
                    errno.ENOSYS,
                    errno.ENOTSUP,
                    errno.EOPNOTSUPP,
                    errno.EROFS,
                }:
                    raise
                return None
            linked = _object_stat(destination, sha)
            check(
                _stamp(linked) == _stamp(prior)
                and linked.st_nlink == prior.st_nlink + 1
                and _state(linked) == _state(os.fstat(held.fileno()))
                and _state(linked) == _state(_object_stat(folder, sha)),
                409,
                "Unexpected linked object",
            )
            self.previous[sha] = linked
            self.reused += 1
            self.reused_bytes += linked.st_size
            return linked

    def copy(self, db, source, dest):
        blobs = _restorable_objects(db)
        available = {sha[:2] for sha in self.previous}
        for prefix, batch in _buckets(blobs):
            with (
                _bucket(source.root, prefix) as live,
                _bucket(dest.root, prefix, create=True) as folder,
                _bucket(self.path, prefix) if prefix in available else nullcontext() as prior,
            ):
                for sha, size in batch:
                    with _checked_object(live, sha, size) as (reader, info):
                        linked = self.link(sha, info, prior, folder)
                        self.outputs[sha] = linked or _copy_object(reader, folder, sha)
                        self.live[sha] = info
                os.fsync(folder)
        if blobs:
            sync_dir(dest.root / "sources")
        return _report(db, blobs)

    def finish(self, source, dest, report):
        sync_dir(dest.root)
        stamp = _backup_stamp(dest.root)
        verify_backup(dest.root, expected=report["manifest_sha256"])
        for root, objects in (
            (source.root, self.live),
            (dest.root, self.outputs),
            (self.path, self.previous),
        ):
            for prefix, batch in _buckets(objects.items()):
                with _bucket(root, prefix) as folder:
                    for sha, info in batch:
                        check(
                            _state(_object_stat(folder, sha)) == _state(info),
                            409,
                            "Backup object changed",
                        )
        self.check_manifest()
        check(_live_stamp(source.root) == self.storage, 409, "Live storage changed")
        check(_backup_stamp(dest.root) == stamp, 409, "New backup changed")
        report.update(reused_blobs=self.reused, reused_bytes=self.reused_bytes)


def backup(store, target, *, link_from=None, expected=None):
    if link_from is None and expected is None:
        return _backup(store, target)
    check(
        link_from is not None and isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected),
        409,
        "Supply both --link-from and its trusted --manifest-sha256",
    )
    try:
        roots = [store.root.absolute(), Path(link_from).absolute(), _destination(Path(target))]
        check(
            all(".." not in p.parts and p.resolve() == p for p in roots)
            and all(
                not a.is_relative_to(b) and not b.is_relative_to(a) for a, b in combinations(roots, 2)
            ),
            409,
            "Use separate storage and backup paths without symbolic links",
        )
        return _backup(store, roots[2], _Reuse(store, roots[1], expected))
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        check(False, 409, "Unsafe or unavailable backup path or object")


def _backup(store, target, reuse=None):
    with new_directory(target) as out:
        if reuse is not None:
            check(_live_stamp(store.root) == reuse.storage, 409, "Live storage changed")
        with store.connect() as db, out.connect(create=True) as dest:
            # The unpublished destination is empty and has one owner. A WAL
            # destination would write every source page into its WAL and then
            # write them all again on checkpoint. Use the rollback journal
            # just for this initial copy. Never switch the live journal.
            dest.execute("PRAGMA synchronous=FULL")
            check(
                dest.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
                409,
                "Cannot initialize the backup journal",
            )
            with request_audit.capture(store) as include:
                db.backup(dest)
                check(
                    dest.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal",
                    409,
                    "Cannot finish the backup journal",
                )
                with transaction(dest):
                    include(dest)
            # Browser sessions never survive a restore. Keep the published backup read-only.
            dest.execute("DELETE FROM sessions")
            check(
                dest.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0,
                409,
                "Cannot checkpoint the backup",
            )
            report = copy_objects(dest, store, out) if reuse is None else reuse.copy(dest, store, out)
        manifest = out.root / "manifest.sqlite"
        report.update(created_at=now(), manifest_sha256=checksum(manifest))
        with (out.root / "backup.json").open("x") as summary:
            summary.write(canonical(report) + "\n")
            summary.flush()
            os.fsync(summary.fileno())
        # A backup is not a live state directory and cannot be served by accident.
        manifest.rename(out.root / "snapshot.sqlite")
        if reuse is not None:
            reuse.finish(store, out, report)
    return report


def _rebuild_batch(store, db, idx, rows, counts):
    for row in rows:
        item = as_asset(row)
        if item["availability"] != "available" or not indexable(
            item["collection"], item["path"], item.get("media")
        ):
            continue
        historical = item["revision"] != item["current_revision"]
        if historical and item["parse_status"] != "ready":
            continue
        data = verified_bytes(store, db, item)
        try:
            parsed = parse_source(store, db, item, data)
        except ValueError:
            check(item["parse_status"] != "ready", 409, "Previously indexed text failed recovery")
            counts["failed"] += 1
            state = "failed"
        else:
            knowledge.publish(idx, item, parsed)
            state = "ready"
            counts["history" if historical else "ready"] += 1
        db.execute(
            "UPDATE assets SET parse_status=?,indexed_version=? WHERE asset_id=?",
            (state, knowledge.PARSER_VERSION if state == "ready" else None, item["asset_id"]),
        )
        db.execute(
            """UPDATE jobs SET status=?,updated_at=?,claim=NULL,error=? WHERE asset_id=?
                   AND status IN ('pending','processing')""",
            (state, now(), "parse_failed" if state == "failed" else None, item["asset_id"]),
        )


def rebuild(store):
    """Build a fresh derived database in a private restore destination."""
    ensure_index(store)
    counts = {"ready": 0, "failed": 0, "history": 0}
    with store.connect() as db, store.connect(index=True) as idx:
        rows = db.execute(ASSET + "ORDER BY asset_id").fetchall()
        # Only the unpublished restore target is touched. Keep manifest and FTS
        # commits bounded, and never expose either database if any batch fails.
        batch_size = 64
        for offset in range(0, len(rows), batch_size):
            with transaction(db), transaction(idx):
                _rebuild_batch(store, db, idx, rows[offset : offset + batch_size], counts)
        advance(db, "index_generation")
        check(idx.execute("PRAGMA integrity_check").fetchone()[0] == "ok", 409, "Index check failed")
        check(pdf_index.validated_count(idx, complete=True) is not None, 409, "Invalid PDF page index")
    return counts


def reconcile(authority, db):
    """Fail closed if a newer release would be rolled back implicitly."""
    root = authority.root.resolve()
    stamp = _live_stamp(root)
    with authority.connect() as live, transaction(live), ExitStack() as cleanup, transaction(db):
        check(live.execute("PRAGMA user_version").fetchone()[0] == 1, 409, "Invalid authority manifest")
        origin = """SELECT s.v,k.id FROM settings s CROSS JOIN api_keys k
                    WHERE s.k='initialized' ORDER BY k.rowid LIMIT 1"""
        issuer = live.execute(origin).fetchone()
        check(
            setting(db, "cursor_secret") == setting(live, "cursor_secret")
            or issuer is not None
            and issuer == db.execute(origin).fetchone(),
            409,
            "Authority belongs to a different library",
        )
        # 初始化只能前进。允许初始化前的备份继承当前身份，禁止反向恢复抹去授权。
        initialized = (
            "SELECT 1 FROM settings WHERE k='initialized' UNION ALL SELECT 1 FROM api_keys LIMIT 1"
        )
        if live.execute(initialized).fetchone():
            check(issuer and issuer[0] == "1", 409, "Inconsistent authority initialization")
            db.execute("INSERT OR REPLACE INTO settings VALUES('initialized','1')")
        else:
            check(not db.execute(initialized).fetchone(), 409, "Authority predates initialization")
        review_policy.reconcile(live, db)
        # Withdrawn documents still reserve their keys and paths and retain every revision.
        current_assets = """SELECT d.doc_id,d.current_revision,d.deleted_at,a.asset_id
                            FROM documents d LEFT JOIN assets a
                              ON d.doc_id=a.doc_id AND d.current_revision=a.revision"""
        docs = {r["doc_id"]: r for r in live.execute(current_assets)}
        saved = db.execute(current_assets).fetchall()
        check(
            docs.keys() == {r["doc_id"] for r in saved},
            409,
            "New documents exist or the authority has diverged, take a fresh backup",
        )

        def heads(conn):
            return dict(conn.execute("SELECT k,v FROM settings WHERE k LIKE 'head:code:%'"))

        check(heads(live) == heads(db), 409, "Code snapshots changed, take a fresh backup")
        # A product refresh may advance a source without publishing any changed documents.
        snapshots = "SELECT id FROM snapshots ORDER BY rowid"
        check(
            live.execute(snapshots).fetchall() == db.execute(snapshots).fetchall(),
            409,
            "Source snapshots changed, take a fresh backup",
        )
        for item in saved:
            current = docs[item["doc_id"]]
            check(
                current["current_revision"] == item["current_revision"],
                409,
                "Newer revisions exist, take a fresh backup",
            )
            # Equal revision numbers can point to different assets in two restorations.
            check(
                current["asset_id"] == item["asset_id"]
                and (current["deleted_at"] or not item["deleted_at"]),
                409,
                "Mismatched current assets",
            )
            if current["deleted_at"]:
                db.execute(
                    "UPDATE documents SET deleted_at=? WHERE doc_id=?",
                    (current["deleted_at"], item["doc_id"]),
                )
        for row in live.execute("SELECT * FROM collections"):
            db.execute("INSERT OR REPLACE INTO collections VALUES(?,?,?)", tuple(row))
        db.execute("DELETE FROM sessions")
        # 幂等回执与授权一起以当前权威库为准，避免恢复后重复签发。
        db.execute("DELETE FROM settings WHERE k GLOB 'key-operation:*'")
        db.executemany(
            "INSERT INTO settings(k,v) VALUES(?,?)",
            live.execute("SELECT k,v FROM settings WHERE k GLOB 'key-operation:*'"),
        )
        db.execute("DELETE FROM api_keys")
        db.executemany(
            "INSERT INTO api_keys VALUES(?,?,?,?,?,?,?,?)", live.execute("SELECT * FROM api_keys")
        )
        # The authority writer pins the committed WAL view across both handles.
        # Compare complete rows, including gaps and divergent old IDs. Ordering
        # the difference by the integer primary key allows a streaming merge.
        # DETACH must follow the destination commit or rollback.
        uri = (root / "manifest.sqlite").as_uri() + "?mode=ro"
        db.execute("ATTACH DATABASE ? AS audit_origin", (uri,))
        cleanup.callback(db.execute, "DETACH DATABASE audit_origin")
        check(_live_stamp(authority.root.resolve()) == stamp, 409, "Authority changed during restore")
        # Restore metrics and their review boundary from the same authority
        # as audit IDs. Remove child rows before comparing audit change counts.
        request_audit.ensure_metrics(db)
        db.execute("DELETE FROM main.request_metrics")
        db.execute("DELETE FROM main.settings WHERE k GLOB 'usage:*'")
        db.execute(
            "INSERT INTO main.settings SELECT k,v FROM audit_origin.settings WHERE k GLOB 'usage:*'"
        )
        db.execute("CREATE TEMP TABLE stale_audit(id INTEGER PRIMARY KEY)")
        stale = db.execute("""INSERT INTO temp.stale_audit
                              SELECT id FROM (
                                SELECT * FROM main.audit
                                EXCEPT SELECT * FROM audit_origin.audit ORDER BY id
                              )""").rowcount
        # Count the planned deletions and reject any extra trigger writes.
        # Only then can presence by ID mean the entire row already matched.
        before = db.total_changes
        removed = db.execute(
            "DELETE FROM main.audit WHERE id IN (SELECT id FROM temp.stale_audit)"
        ).rowcount
        check(removed == stale == db.total_changes - before, 409, "Audit branch mismatch")
        db.execute("DROP TABLE temp.stale_audit")
        before = db.total_changes
        copied = db.execute("""INSERT INTO main.audit SELECT * FROM audit_origin.audit
                               WHERE id NOT IN (SELECT id FROM main.audit)""").rowcount
        check(
            copied == db.total_changes - before
            and db.execute("SELECT count(*) FROM main.audit").fetchone()[0]
            == live.execute("SELECT count(*) FROM audit").fetchone()[0],
            409,
            "Audit copy failed",
        )
        if db.execute(
            "SELECT 1 FROM audit_origin.sqlite_master WHERE type='table' AND name='request_metrics'"
        ).fetchone():
            db.execute(
                "INSERT INTO main.request_metrics SELECT audit_id,detail FROM audit_origin.request_metrics"
            )
        db.execute("DELETE FROM settings WHERE k GLOB 'request-audit:*'")
        db.executemany(
            "INSERT INTO settings(k,v) VALUES(?,?)",
            live.execute("SELECT k,v FROM settings WHERE k GLOB 'request-audit:*'"),
        )
        with request_audit.capture(authority) as include:
            include(db)
        db.execute("UPDATE settings SET v=? WHERE k='cursor_secret'", (secrets.token_hex(32),))
        for name in ("catalog_generation", "index_generation"):
            db.execute(
                "UPDATE settings SET v=? WHERE k=?",
                (max(int(setting(db, name)), int(setting(live, name))) + 1, name),
            )
        audit(db, "local", "restore", 200)
        check(_live_stamp(authority.root.resolve()) == stamp, 409, "Authority changed during restore")


def restore(authority: Store, source: Path, target: Path, *, expected: str | None = None):
    check((authority.root / "manifest.sqlite").is_file(), 409, "Current authority manifest required")
    target = _destination(target)
    check(not target.is_relative_to(source.resolve()), 409, "Restore outside the backup")
    review_policy.require(authority)
    meta, _ = _backup_inventory(source, expected)
    with new_directory(target) as dest:
        manifest = dest.root / "manifest.sqlite"
        shutil.copyfile(source / "snapshot.sqlite", manifest)
        check(checksum(manifest) == meta["manifest_sha256"], 409, "Backup changed during restore")
        dest.migrate()
        with dest.connect() as db:
            report = copy_objects(db, Store(source), dest)
            check(all(meta[key] == value for key, value in report.items()), 409, "Invalid inventory")
        report.update(rebuild(dest))
        with dest.connect() as db:
            reconcile(authority, db)
            review_policy.require(dest)
            inventory(db)
            report["catalog_generation"] = int(setting(db, "catalog_generation"))
    return {**report, "manifest_sha256": meta["manifest_sha256"], "pinned": expected is not None}


def verify(store: Store):
    with store.connect() as db:
        blobs = inventory(db)
        invalid = 0
        for sha, size in blobs:
            if not valid_blob(blob_path(store, sha), sha, size):
                unavailable(store, db, sha, size)
                invalid += 1
        check(not invalid and not incidents(store), 409, "Originals need repair. Run kb incidents")
        result = {"objects": len(blobs), "catalog_generation": int(setting(db, "catalog_generation"))}
        ready = db.execute(ASSET + "AND parse_status='ready'").fetchall()
        if ready:
            from .indexes import validate

            rows = {row["asset_id"]: as_asset(row) for row in ready}
            with store.connect(index=True) as idx:
                idx.execute("BEGIN")
                validate(idx, rows, knowledge.PARSER_VERSION, exact=False)
        return dict(result, indexed_revisions=len(ready))
