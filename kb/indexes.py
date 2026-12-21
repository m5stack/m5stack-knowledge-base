"""Stage derived data separately and promote it against the current manifest.

The single writer for the manifest serializes the last coverage check with
publication. Neither a candidate nor a rollback contains keys or ACLs.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from time import monotonic

from . import knowledge, titles
from .db import Store, advance, audit, canonical, check, digest, generation, transaction
from .originals import ASSET, as_asset, verified_bytes
from .recovery import checksum, new_directory
from .worker import parse_source


def inventory(db):
    # A single SELECT takes a consistent snapshot, including live historical
    # revisions. Pending or failed work remains the responsibility of the worker.
    rows = db.execute(ASSET + "AND parse_status='ready' ORDER BY asset_id").fetchall()
    check(
        all(row["availability"] == "available" for row in rows),
        409,
        "Repair unavailable originals first",
    )
    return {r["asset_id"]: as_asset(r) for r in rows}


def fingerprint(rows):
    # Bind the candidate to exact revisions, not just the number of assets.
    # Version stamps and head changes alone do not change an immutable input.
    return digest(
        canonical(
            [
                {
                    k: v
                    for k, v in row.items()
                    if k not in {"current_revision", "indexed_version", "mime"}
                }
                for row in rows.values()
            ]
        )
    )


def validate(idx, rows, parser):
    check(idx.execute("PRAGMA integrity_check").fetchone()[0] == "ok", 409, "Index integrity failure")
    versions = dict(idx.execute("SELECT asset_id,parser FROM extracted"))
    check(versions == dict.fromkeys(rows, parser), 409, "Index does not cover all ready revisions")
    if parser not in {"local-1", "local-2", "local-3"}:
        check(
            titles.valid(idx, rows, exact=True, sealed=parser != "local-4"), 409, "Invalid title index"
        )
    check(
        not idx.execute(
            """WITH bounds AS MATERIALIZED (
                   SELECT asset_id, num_chunks, length(text)-length(replace(text,char(10),''))+1 AS lines,
                          page_starts FROM extracted
               )
               SELECT 1 FROM chunks c LEFT JOIN bounds e USING(asset_id)
               WHERE e.asset_id IS NULL OR c.line_start < 1 OR c.line_end < c.line_start
               OR c.line_end > e.lines OR (c.page IS NOT NULL AND (
                   c.page NOT BETWEEN 1 AND json_array_length(e.page_starts)
                   OR c.line_start < json_extract(e.page_starts, '$['||(c.page-1)||']')
                   OR c.line_end >= coalesce(json_extract(e.page_starts,'$['||c.page||']'), e.lines+1)
               ))
               UNION ALL SELECT 1 FROM facts f LEFT JOIN bounds e USING(asset_id)
               WHERE e.asset_id IS NULL OR f.line NOT BETWEEN 1 AND e.lines OR f.cell_column < 1
               OR f.header_line < 1 OR f.header_line >= f.line
               UNION ALL SELECT 1 FROM bounds e WHERE
               e.num_chunks != (SELECT count(*) FROM chunks c WHERE c.asset_id=e.asset_id)
               LIMIT 1"""
        ).fetchone(),
        409,
        "Invalid index citations",
    )
    pdfs = [key for key, row in rows.items() if row.get("media")]
    check_pdfs = idx.execute("SELECT 1 FROM sqlite_master WHERE name='pdf_fts'").fetchone()
    check(check_pdfs or not pdfs, 409, "Missing PDF index")
    check_center = idx.execute("SELECT 1 FROM sqlite_master WHERE name='center_fts'").fetchone()
    centers = [key for key, row in rows.items() if row.get("collection") == "docs-center"]
    check(check_center or not centers, 409, "Missing documentation index")
    portal = [key for key, row in rows.items() if row.get("collection") == "internal-docs"]
    check_portal = idx.execute("SELECT 1 FROM sqlite_master WHERE name='portal_fts'").fetchone()
    check(check_portal or not portal, 409, "Missing internal document index")
    has_terms = idx.execute("SELECT 1 FROM sqlite_master WHERE name='center_terms'").fetchone()
    check(has_terms or not centers, 409, "Missing documentation page index")
    if has_terms:
        expected = {
            r[0]
            for r in idx.execute(
                """SELECT min(id) FROM chunks WHERE asset_id IN
               (SELECT value FROM json_each(?)) GROUP BY asset_id""",
                (canonical(centers),),
            )
        }
        check(
            expected == {r[0] for r in idx.execute("SELECT rowid FROM center_terms")},
            409,
            "Incomplete documentation page index",
        )
    for name, op, scope, present in (
        ("chunks_fts", "NOT IN", centers + portal + pdfs, True),
        ("pdf_fts", "IN", pdfs, check_pdfs),
        ("center_fts", "IN", centers, check_center),
        ("portal_fts", "IN", portal, check_portal),
    ):
        if not present:
            continue  # Pre-upgrade backups without this collection.
        expected = f"SELECT id FROM chunks WHERE asset_id {op} (SELECT value FROM json_each(?))"
        check(
            idx.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            == idx.execute(f"SELECT count(*) FROM ({expected})", (canonical(scope),)).fetchone()[0]
            and not idx.execute(
                f"{expected} EXCEPT SELECT rowid FROM {name} LIMIT 1", (canonical(scope),)
            ).fetchone(),
            409,
            "Incomplete full-text index",
        )


def seal(target, rows, parser):
    with target.connect(index=True) as idx:
        validate(idx, rows, parser)
        idx.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
        if idx.execute("SELECT 1 FROM sqlite_master WHERE name='pdf_fts'").fetchone():
            idx.execute("INSERT INTO pdf_fts(pdf_fts) VALUES('integrity-check')")
        if idx.execute("SELECT 1 FROM sqlite_master WHERE name='center_fts'").fetchone():
            idx.execute("INSERT INTO center_fts(center_fts) VALUES('integrity-check')")
        if idx.execute("SELECT 1 FROM sqlite_master WHERE name='center_terms'").fetchone():
            idx.execute("INSERT INTO center_terms(center_terms) VALUES('integrity-check')")
        if idx.execute("SELECT 1 FROM sqlite_master WHERE name='portal_fts'").fetchone():
            idx.execute("INSERT INTO portal_fts(portal_fts) VALUES('integrity-check')")
        check(idx.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0, 409, "Index is busy")
    report = {
        "schema": 1,
        "parser": parser,
        "inputs": fingerprint(rows),
        "indexed_revisions": len(rows),
        "index_sha256": checksum(target.root / "index.sqlite"),
    }
    with (target.root / "index.json").open("x", encoding="utf-8") as out:
        out.write(canonical(report) + "\n")
        out.flush()
        os.fsync(out.fileno())
    return report


def build_index(store: Store, target: Path):
    """Read verified bytes without blocking the running library during parsing."""
    with new_directory(target) as staged, store.connect() as db:
        rows = inventory(db)
        seen = set()
        with staged.connect(index=True, create=True) as idx:
            knowledge.init_index(idx)
            for iteration in range(1, 5):
                with transaction(idx):
                    for asset_id in sorted(seen - rows.keys()):
                        knowledge.discard(idx, asset_id)
                    for asset_id in sorted(rows.keys() - seen):
                        asset = rows[asset_id]
                        data = verified_bytes(store, db, asset)
                        try:
                            parsed = parse_source(store, db, asset, data)
                        except Exception:  # noqa: BLE001 - parser errors can contain private input
                            raise ValueError("Previously indexed revision failed parsing") from None
                        knowledge.publish(idx, asset, parsed)
                seen = set(rows)
                rows = inventory(db)
                if seen == rows.keys():
                    break
            else:
                check(False, 409, "Sources still changing, repeat build")
        return {**seal(staged, rows, knowledge.PARSER_VERSION), "passes": iteration}


def copy_index(source, target):
    deadline = monotonic() + 15

    def progress(status, remaining, total):
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            check(monotonic() < deadline, 409, "Index is busy")

    source.backup(target, pages=1024, progress=progress)


def save_current(live, target, rows):
    versions = {row["indexed_version"] for row in rows.values()}
    check(len(versions) <= 1 and None not in versions, 409, "Inconsistent current parser stamps")
    with new_directory(target) as saved:
        with saved.connect(index=True, create=True) as old:
            copy_index(live, old)
            with transaction(old):
                # Rollback bundles may still be in the pre-title format.
                knowledge.init_index(old)
                # Withdrawn documents may still have entries in the running cache.
                for (sid,) in old.execute("SELECT asset_id FROM extracted").fetchall():
                    if sid not in rows:
                        knowledge.discard(old, sid)
        return seal(saved, rows, next(iter(versions), knowledge.PARSER_VERSION))


def switch_index(store: Store, source: Path, *, previous=None, parser=None):
    """Apply a trusted, closed staging bundle while changing service versions."""
    parser = parser or knowledge.PARSER_VERSION
    source = source.resolve()
    candidate = source / "index.sqlite"
    metadata = source / "index.json"
    check(source != store.root.resolve(), 409, "Use a separate staged index")
    check(
        all(p.is_file() and not p.is_symlink() for p in [metadata, candidate])
        and not any((source / ("index.sqlite" + ext)).exists() for ext in ("-wal", "-journal")),
        409,
        "Use a closed index bundle",
    )
    report = json.loads(metadata.read_text(encoding="utf-8"))
    check(
        report["schema"] == 1
        and report["parser"] == parser
        and checksum(candidate) == report["index_sha256"],
        409,
        "Invalid index digest or parser version",
    )
    # Immutable read-only connection: never attach sidecars to a sealed file.
    idx = sqlite3.connect(candidate.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        with store.connect() as db, transaction(db):
            rows = inventory(db)
            check(
                report["indexed_revisions"] == len(rows) and report["inputs"] == fingerprint(rows),
                409,
                "Ready revisions changed, repeat build",
            )
            validate(idx, rows, parser)
            with store.connect(index=True, create=True) as live:
                if previous is not None:
                    save_current(live, previous, rows)
                # The SQLite backup either installs the whole index or rolls back.
                # Readers also require the corresponding parser stamp in the manifest.
                copy_index(idx, live)
            db.executemany(
                "UPDATE assets SET indexed_version=? WHERE asset_id=?", ((parser, sid) for sid in rows)
            )
            advance(db, "index_generation")
            audit(db, "local", "index.switch", 200)
            return {
                "parser": parser,
                "indexed_revisions": len(rows),
                "index_generation": generation(db).index,
                "saved_previous": previous is not None,
            }
    finally:
        idx.close()
