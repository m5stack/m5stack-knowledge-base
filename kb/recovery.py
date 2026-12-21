"""Consistent offline recovery without reactivating old credentials, links or jobs."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from . import knowledge, pdf_index
from .db import Store, advance, audit, canonical, check, now, setting, transaction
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
from .worker import ensure_index, parse_source, reindex


@contextmanager
def new_directory(target: Path):
    target = target.resolve()
    check(not target.exists(), 409, "Choose an unused destination")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".kb-partial-", dir=target.parent))
    try:
        yield Store(temp)
        sync_dir(temp)
        os.rename(temp, target)
        sync_dir(target.parent)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise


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
    try:
        meta = json.loads(info.read_text(encoding="utf-8"))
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
        check(all(meta.get(k) == v for k, v in report.items()), 409, "Invalid backup inventory")
        return {**report, "manifest_sha256": checksum_before}, blobs
    except (sqlite3.Error, ValueError, OSError, TypeError):
        check(False, 409, "Invalid or incomplete backup")


def verify_backup(source: Path, *, expected: str | None = None):
    """Inspect a closed backup on a second machine without creating a live library."""
    report, blobs = _backup_inventory(source, expected)
    store = Store(source)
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


def copy_objects(db, source, dest):
    blobs = _restorable_objects(db)
    for sha, size in blobs:
        src = blob_path(source, sha)
        dst = blob_path(dest, sha)
        check(
            not src.parent.is_symlink() and valid_blob(src, sha, size),
            409,
            "Missing or damaged source object",
        )
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with src.open("rb") as read, dst.open("xb") as out:
            shutil.copyfileobj(read, out)
            out.flush()
            os.fsync(out.fileno())
            os.fchmod(out.fileno(), 0o400)
        check(valid_blob(dst, sha, size), 409, "Copy verification failed")
        sync_dir(dst.parent)
    if blobs:
        sync_dir(dest.root / "sources")
    return _report(db, blobs)


def backup(store, target):
    with new_directory(target) as out:
        with store.connect() as db, out.connect(create=True) as dest:
            db.backup(dest)
            # Browser sessions never survive a restore. Keep the published backup read-only.
            dest.execute("DELETE FROM sessions")
            dest.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            report = copy_objects(dest, store, out)
        manifest = out.root / "manifest.sqlite"
        report.update(created_at=now(), manifest_sha256=checksum(manifest))
        with (out.root / "backup.json").open("x") as summary:
            summary.write(canonical(report) + "\n")
            summary.flush()
            os.fsync(summary.fileno())
        # A backup is not a live state directory and cannot be served by accident.
        manifest.rename(out.root / "snapshot.sqlite")
    return report


def rebuild(store):
    """Build a fresh derived database in a private restore destination."""
    ensure_index(store)
    counts = {"ready": 0, "failed": 0, "history": 0}
    with store.connect() as db, store.connect(index=True) as idx:
        rows = db.execute(ASSET + "ORDER BY asset_id").fetchall()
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
                with transaction(idx):
                    knowledge.publish(idx, item, parsed)
                state = "ready"
                counts["history" if historical else "ready"] += 1
            db.execute(
                "UPDATE assets SET parse_status=?,indexed_version=? WHERE asset_id=?",
                (state, knowledge.PARSER_VERSION if state == "ready" else None, item["asset_id"]),
            )
            db.execute(
                """UPDATE jobs SET status=?,updated_at=?,claim=NULL WHERE asset_id=?
                       AND status IN ('pending','processing')""",
                (state, now(), item["asset_id"]),
            )
        advance(db, "index_generation")
        check(idx.execute("PRAGMA integrity_check").fetchone()[0] == "ok", 409, "Index check failed")
        check(pdf_index.validated_count(idx, complete=True) is not None, 409, "Invalid PDF page index")
    return counts


def reconcile(authority, db):
    """Fail closed if a newer release would be rolled back implicitly."""
    with authority.connect() as live, transaction(live), transaction(db):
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
        db.execute("DELETE FROM api_keys")
        db.executemany(
            "INSERT INTO api_keys VALUES(?,?,?,?,?,?,?,?)", live.execute("SELECT * FROM api_keys")
        )
        db.execute("DELETE FROM audit")
        db.executemany(
            "INSERT INTO audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", live.execute("SELECT * FROM audit")
        )
        db.execute("UPDATE settings SET v=? WHERE k='cursor_secret'", (secrets.token_hex(32),))
        for name in ("catalog_generation", "index_generation"):
            db.execute(
                "UPDATE settings SET v=? WHERE k=?",
                (max(int(setting(db, name)), int(setting(live, name))) + 1, name),
            )
        audit(db, "local", "restore", 200)


def restore(authority: Store, source: Path, target: Path, *, expected: str | None = None):
    check((authority.root / "manifest.sqlite").is_file(), 409, "Current authority manifest required")
    check(not target.resolve().is_relative_to(source.resolve()), 409, "Restore outside the backup")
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
            with store.connect(index=True) as idx:
                check(idx.execute("PRAGMA integrity_check").fetchone()[0] == "ok", 409, "Invalid index")
                check(pdf_index.validated_count(idx) is not None, 409, "Invalid PDF page index")
                from .titles import valid

                check(valid(idx, [r["asset_id"] for r in ready]), 409, "Invalid title index")
                for row in ready:
                    check(
                        idx.execute(
                            "SELECT 1 FROM extracted WHERE asset_id=? AND parser=?",
                            (row["asset_id"], knowledge.PARSER_VERSION),
                        ).fetchone(),
                        409,
                        "Incomplete index",
                    )
        return dict(result, indexed_revisions=len(ready))
