"""A cold verification needs only the backup and an independently recorded digest."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from fastapi import HTTPException

from kb.db import Store, setting
from kb.importer import Source, sync
from kb.originals import blob_path
from kb.recovery import backup, checksum, repair_original, restore, verify, verify_backup
from kb.worker import run


def files(folder):
    return {
        p.relative_to(folder): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in folder.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def saved(store, client, key, tmp_path):
    writer = key(scopes=["write"], write_collections=["progress"])
    for n, content in enumerate(("one", "two", "one")):
        client.put(
            "/api/v1/collections/progress/docs/report",
            headers=writer,
            json={"markdown": content, "expected_revision": n},
        ).raise_for_status()
    path = tmp_path / "archive"
    return path, backup(store, path)


def test_cold_backup_and_unrelated_service_root(saved, tmp_path):
    path, receipt = saved
    before = files(path)
    clean = tmp_path / "unrelated"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "kb.cli",
            "verify-backup",
            str(path),
            "--manifest-sha256",
            receipt["manifest_sha256"],
        ],
        env={**os.environ, "KB_HOME": str(clean)},
        capture_output=True,
        check=True,
    )
    report = json.loads(result.stdout)
    assert report == {
        "pinned": True,
        "unique_blobs": 2,
        "bytes": 6,
        "revisions": 3,
        "catalog_generation": receipt["catalog_generation"],
        "manifest_sha256": receipt["manifest_sha256"],
    }
    assert not clean.exists() and before == files(path)
    assert not verify_backup(path)["pinned"]


@pytest.mark.parametrize(
    "damage",
    [
        "object",
        "missing",
        "summary",
        "wrong_digest",
        "manifest",
        "wal",
        "shm",
        "journal",
        "metadata",
        "link",
        "invalid",
    ],
)
def test_reject_damaged_closed_backup(saved, damage, store, tmp_path):
    root, receipt = saved
    expected = receipt["manifest_sha256"]
    obj = next((root / "sources").glob("*/*"))
    info = root / "backup.json"
    manifest = root / "snapshot.sqlite"
    if damage == "wrong_digest":
        expected = "0" * 64
    elif damage == "object":
        obj.chmod(0o600)
        obj.write_bytes(b"bad")
    elif damage == "missing":
        obj.unlink()
    elif damage == "summary":
        info.write_text(json.dumps(dict(receipt, revisions=2)))
    elif damage == "manifest":
        manifest.write_bytes(b"broken")
    elif damage in ("wal", "journal", "shm"):
        (root / ("snapshot.sqlite-" + damage)).touch()
    elif damage == "link":
        original = root.parent / "moved"
        obj.parent.rename(original)
        obj.parent.symlink_to(original, target_is_directory=True)
    elif damage == "invalid":
        manifest.write_bytes(b"not sqlite")
        expected = hashlib.sha256(manifest.read_bytes()).hexdigest()
        info.write_text(json.dumps(dict(receipt, manifest_sha256=expected)))
    else:
        info.write_text("not JSON")
    with pytest.raises(HTTPException) as blocked:
        verify_backup(root, expected=expected)
    assert blocked.value.status_code == 409
    target = tmp_path / "restored"
    with pytest.raises(HTTPException):
        restore(store, root, target, expected=expected)
    assert not target.exists()


def test_cli_restore_pins_the_exact_archive(saved, store, tmp_path):
    archive, receipt = saved
    target = tmp_path / "restored"
    command = [
        sys.executable,
        "-m",
        "kb.cli",
        "restore",
        str(archive),
        str(target),
        "--manifest-sha256",
    ]
    env = {**os.environ, "KB_HOME": str(store.root)}
    result = subprocess.run(command + ["f" * 64], check=False, env=env, capture_output=True)
    assert result.returncode and not target.exists()
    result = subprocess.run(
        command + [receipt["manifest_sha256"]], env=env, capture_output=True, check=True
    )
    report = json.loads(result.stdout)
    assert report["pinned"] and report["manifest_sha256"] == receipt["manifest_sha256"]
    assert report["revisions"] == 3


def test_empty_is_valid_without_source_folder(store, admin, tmp_path):
    snapshot = tmp_path / "empty"
    result = backup(store, snapshot)
    assert not (snapshot / "sources").exists()
    assert verify_backup(snapshot, expected=result["manifest_sha256"])["unique_blobs"] == 0


def test_relocated_archive_stays_closed_during_maintenance(saved, store, tmp_path):
    archive, receipt = saved
    path = archive.rename(tmp_path / "旧版本 #1 ?")
    before = files(path)
    assert verify_backup(path, expected=receipt["manifest_sha256"])["pinned"]
    target = tmp_path / "恢复 #1 ?"
    assert restore(store, path, target)["revisions"] == 3
    assert before == files(path)
    for command in ("migrate", "init"):
        result = subprocess.run(
            [sys.executable, "-m", "kb.cli", command],
            env={**os.environ, "KB_HOME": str(path)},
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and b"backup" in result.stderr
        assert before == files(path) and not (path / "staging").exists()


def test_restore_does_not_create_live_state_inside_archive(saved, store):
    archive, _ = saved
    before = files(archive)
    with pytest.raises(HTTPException):
        restore(store, archive, archive / "folder" / "restored")
    assert not (archive / "folder").exists() and before == files(archive)


def test_reimported_bytes_require_repair_before_backup(store, admin, tmp_path):
    file = tmp_path / "sample.md"
    file.write_text("Sample document")
    source = Source(
        source="sample",
        collection="products-docs",
        source_rev="one",
        root=".",
        entries=[{"path": file.name}],
    )
    sync(store, source, tmp_path)
    run(store, once=True)
    good = tmp_path / "before-loss"
    backup(store, good)
    sha = checksum(file)
    blob_path(store, sha).unlink()
    with pytest.raises(HTTPException, match="need repair"):
        verify(store)
    # Replaying the same source can put the file back without closing its incident.
    assert sync(store, source, tmp_path)["changed"] == 0
    assert checksum(blob_path(store, sha)) == sha
    failed = tmp_path / "unrepaired"
    with pytest.raises(HTTPException, match="unresolved"):
        backup(store, failed)
    assert not failed.exists()
    # A known-good backup is still usable if the live authority has lost its copy.
    restored = tmp_path / "good-copy"
    restore(store, good, restored)
    assert verify(Store(restored))["indexed_revisions"] == 1
    repair_original(store, sha, file)
    receipt = backup(store, failed)
    assert verify_backup(failed, expected=receipt["manifest_sha256"])["unique_blobs"] == 1


def test_old_archive_with_unresolved_incident_cannot_pass_or_restore(saved, store, tmp_path):
    archive, receipt = saved
    original = next((archive / "sources").glob("*/*"))
    sha = original.name
    blob_path(store, sha).unlink()
    with pytest.raises(HTTPException, match="need repair"):
        verify(store)
    # Reproduce the earlier archive format. All bytes and counts are intact but
    # its manifest still marks the document unavailable.
    manifest = archive / "snapshot.sqlite"
    with store.connect() as db, closing(sqlite3.connect(manifest)) as dest:
        db.backup(dest)
        receipt["catalog_generation"] = int(setting(db, "catalog_generation"))
    receipt["manifest_sha256"] = checksum(manifest)
    (archive / "backup.json").write_text(json.dumps(receipt))
    repair_original(store, sha, original)
    before = files(archive)
    with pytest.raises(HTTPException, match="unresolved"):
        verify_backup(archive, expected=receipt["manifest_sha256"])
    target = tmp_path / "restored"
    with pytest.raises(HTTPException, match="unresolved"):
        restore(store, archive, target, expected=receipt["manifest_sha256"])
    assert not target.exists() and files(archive) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("bytes", True),
        ("unique_blobs", True),
        ("catalog_generation", True),
        ("revisions", True),
        ("bytes", 1.0),
        ("revisions", -1),
        ("created_at", None),
        ("extra", 1),
        ("duplicate", True),
    ],
)
def test_backup_metadata_rejects_invalid_types_and_fields(store, admin, tmp_path, field, value):
    page = tmp_path / "one.md"
    page.write_bytes(b"x")
    source = Source(
        collection="products-docs",
        source="sample",
        source_rev="1",
        root=".",
        entries=[{"path": page.name}],
    )
    sync(store, source, tmp_path)
    archive = tmp_path / "archive"
    meta = backup(store, archive)
    assert all(meta[k] == 1 for k in ("bytes", "unique_blobs", "catalog_generation", "revisions"))
    if field == "duplicate":
        summary = '{"bytes":true,' + json.dumps(meta)[1:]
    else:
        summary = json.dumps({**meta, field: value})
    (archive / "backup.json").write_text(summary)
    target = tmp_path / "restored"
    with pytest.raises(HTTPException) as verification:
        verify_backup(archive)
    with pytest.raises(HTTPException) as restoration:
        restore(store, archive, target)
    assert verification.value.status_code == restoration.value.status_code == 409
    assert not target.exists()
