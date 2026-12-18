"""A cold verification needs only the backup and an independently recorded digest."""

import hashlib
import json
import os
import subprocess
import sys

import pytest
from fastapi import HTTPException

from kb.recovery import backup, restore, verify_backup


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
