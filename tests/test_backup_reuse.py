"""Closed, pinned archives may share objects. Live and restored stores may not."""

import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys

import pytest
from fastapi import HTTPException

from kb import recovery
from kb.access import bootstrap
from kb.db import Store
from kb.originals import blob_path
from kb.recovery import backup, restore, verify, verify_backup
from kb.worker import run


def obj(root, text="one"):
    return blob_path(Store(root), hashlib.sha256(text.encode()).hexdigest())


@pytest.fixture
def saved(store, client, key, tmp_path):
    writer = key(scopes=["write"], write_collections=["progress"])

    def edit(text, revision):
        client.put(
            "/api/v1/collections/progress/docs/story",
            headers=writer,
            json={"markdown": text, "expected_revision": revision},
        ).raise_for_status()
        assert run(store, once=True) == {"ready": 1}

    edit("one", 0)
    prior = tmp_path / "prior"
    receipt = backup(store, prior)
    assert "reused_blobs" not in receipt
    assert not obj(prior).samefile(obj(store.root))
    return prior, receipt["manifest_sha256"], edit


def test_links_survive_pruning_and_restore_copies_files(store, saved, tmp_path):
    prior, pin, edit = saved
    edit("two", 1)
    target = tmp_path / "old #2"
    new = backup(store, target, link_from=prior, expected=pin)
    assert (new["unique_blobs"], new["reused_blobs"], new["reused_bytes"]) == (2, 1, 3)
    assert obj(target).samefile(obj(prior))
    assert not obj(target).samefile(obj(store.root))
    assert not obj(target, "two").samefile(obj(store.root, "two"))
    for name in ("backup.json", "snapshot.sqlite"):
        assert not (prior / name).samefile(target / name)
    for content in ("one", "two"):
        assert stat.S_IMODE(obj(target, content).stat().st_mode) == 0o400
    assert verify_backup(prior, expected=pin)["revisions"] == 1
    assert verify_backup(target, expected=new["manifest_sha256"])["revisions"] == 2
    latest = tmp_path / "latest"
    receipt = backup(store, latest, link_from=target, expected=new["manifest_sha256"])
    assert (receipt["reused_blobs"], receipt["reused_bytes"]) == (2, 6)
    assert obj(latest).samefile(obj(prior))
    shutil.rmtree(prior)
    shutil.rmtree(target)
    assert verify_backup(latest, expected=receipt["manifest_sha256"])["pinned"]
    restored = Store(tmp_path / "restored")
    assert restore(store, latest, restored.root, expected=receipt["manifest_sha256"])["history"] == 1
    assert verify(restored)["objects"] == 2
    for content in ("one", "two"):
        assert not obj(restored.root, content).samefile(obj(latest, content))
    edit("three", 2)
    assert verify_backup(latest, expected=receipt["manifest_sha256"])["revisions"] == 2


def test_cli_requires_prior_and_external_pin(store, saved, tmp_path):
    prior, pin, _ = saved
    target = tmp_path / "incremental"
    command = [sys.executable, "-m", "kb.cli", "backup", str(target)]
    link = ["--link-from", str(prior)]
    digest = ["--manifest-sha256", pin]
    env = {**os.environ, "KB_HOME": str(store.root)}
    for args in (link, digest, link + ["--manifest-sha256", "0" * 64]):
        result = subprocess.run(command + args, capture_output=True, env=env, check=False)
        assert result.returncode == 2 and not target.exists()
    result = subprocess.run(command + link + digest, capture_output=True, env=env, check=True)
    receipt = json.loads(result.stdout)
    assert receipt["reused_blobs"] == 1 and obj(target).samefile(obj(prior))
    assert verify_backup(target, expected=receipt["manifest_sha256"])["pinned"]


@pytest.mark.parametrize("failure", [errno.EXDEV, errno.EPERM, errno.EMLINK, errno.EIO])
def test_link_failure_only_falls_back_for_supported_errors(
    store, saved, tmp_path, monkeypatch, failure
):
    prior, pin, _ = saved
    target = tmp_path / "new"

    def fail(*args, **kwargs):
        raise OSError(failure, "link failed")

    monkeypatch.setattr(os, "link", fail)
    if failure == errno.EIO:
        with pytest.raises(HTTPException):
            backup(store, target, link_from=prior, expected=pin)
        assert not target.exists()
    else:
        receipt = backup(store, target, link_from=prior, expected=pin)
        assert receipt["reused_blobs"] == receipt["reused_bytes"] == 0
        assert not obj(target).samefile(obj(prior))
        assert not obj(target).samefile(obj(store.root))
        assert verify_backup(target, expected=receipt["manifest_sha256"])["pinned"]
    assert verify_backup(prior, expected=pin)["pinned"]


@pytest.mark.parametrize(
    "bad",
    [
        "bad_prior",
        "bad_live",
        "writable",
        "other_mode",
        "directory",
        "fifo",
        "live_alias",
        "linked_bucket",
        "linked_object",
        "linked_archive",
        "linked_ancestor",
        "linked_sources",
        "linked_live",
        "linked_target",
        "inside_prior",
        "inside_live",
        "active",
        "sidecar",
        "summary",
    ],
)
def test_rejects_unsafe_reuse_inputs(store, saved, tmp_path, bad):
    prior, pin, _ = saved
    target = tmp_path / "candidate"
    original = obj(prior)
    if bad in {"bad_prior", "bad_live"}:
        damaged = original if bad == "bad_prior" else obj(store.root)
        damaged.chmod(0o600)
        damaged.write_bytes(b"bad")
        damaged.chmod(0o400)
    elif bad in {"writable", "other_mode"}:
        original.chmod(0o600 if bad == "writable" else 0o444)
    elif bad in {"directory", "fifo"}:
        original.unlink()
        if bad == "directory":
            original.mkdir()
        else:
            os.mkfifo(original, 0o400)
    elif bad == "live_alias":
        original.unlink()
        os.link(obj(store.root), original)
    elif bad in {"linked_bucket", "linked_sources", "linked_object", "linked_live"}:
        victim = {
            "linked_bucket": original.parent,
            "linked_sources": prior / "sources",
            "linked_object": original,
            "linked_live": store.root / "sources",
        }[bad]
        moved = victim.rename(tmp_path / "outside")
        victim.symlink_to(moved, target_is_directory=moved.is_dir())
    elif bad == "linked_archive":
        alias = tmp_path / "alias"
        alias.symlink_to(prior, target_is_directory=True)
        prior = alias
    elif bad in {"linked_ancestor", "linked_target"}:
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        if bad == "linked_ancestor":
            prior = alias / prior.name
        else:
            target = alias / target.name
    elif bad in {"inside_prior", "inside_live"}:
        target = (prior if bad == "inside_prior" else store.root) / "subdir" / "new"
    elif bad == "active":
        (prior / "manifest.sqlite").touch()
    elif bad == "sidecar":
        (prior / "snapshot.sqlite-wal").symlink_to("absent")
    elif bad == "summary":
        (prior / "backup.json").write_text("{}")
    with pytest.raises(HTTPException) as error:
        backup(store, target, link_from=prior, expected=pin)
    assert error.value.status_code == 409
    assert not target.exists() and not list(tmp_path.glob(".kb-partial-*"))


def test_even_prior_only_objects_are_fully_checked(saved, tmp_path):
    prior, pin, _ = saved
    empty = Store(tmp_path / "empty")
    bootstrap(empty)
    obj(prior).unlink()
    with pytest.raises(HTTPException):
        backup(empty, tmp_path / "new", link_from=prior, expected=pin)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("race", ["substitute", "change_prior", "change_live", "change_manifest"])
def test_link_race_never_publishes(store, saved, tmp_path, monkeypatch, race):
    prior, pin, _ = saved
    target = tmp_path / "new"
    link = os.link

    def changed(src, dst, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert not follow_symlinks
        if race == "substitute":
            # Even an equal-byte file is not the verified prior inode.
            return link(obj(store.root), dst, dst_dir_fd=dst_dir_fd, follow_symlinks=False)
        link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)
        if race == "change_manifest":
            (prior / "snapshot.sqlite-shm").touch()
        else:
            victim = obj(prior if race == "change_prior" else store.root)
            victim.chmod(0o600)
            victim.write_bytes(b"bad")
            victim.chmod(0o400)

    monkeypatch.setattr(os, "link", changed)
    with pytest.raises(HTTPException):
        backup(store, target, link_from=prior, expected=pin)
    assert not target.exists() and not list(tmp_path.glob(".kb-partial-*"))
    assert obj(store.root).stat().st_nlink == 1


def test_empty_prior_and_empty_destination_use_existing_format(store, admin, tmp_path):
    empty = tmp_path / "empty"
    pin = backup(store, empty)["manifest_sha256"]
    target = tmp_path / "extra" / "目录 #2"
    report = backup(store, target, link_from=empty, expected=pin)
    assert report["reused_blobs"] == report["reused_bytes"] == 0
    assert not (target / "sources").exists()
    assert verify_backup(target, expected=report["manifest_sha256"])["unique_blobs"] == 0


def test_default_still_copies_independently(store, saved, tmp_path):
    prior, _, _ = saved
    fresh = tmp_path / "new"
    receipt = backup(store, fresh)
    assert receipt == json.loads((fresh / "backup.json").read_bytes())
    assert "reused_bytes" not in receipt and "reused_blobs" not in receipt
    assert not obj(fresh).samefile(obj(prior)) and not obj(fresh).samefile(obj(store.root))


def test_fsync_includes_each_touched_directory_and_new_object(store, saved, tmp_path, monkeypatch):
    prior, pin, edit = saved
    edit("two", 1)
    target = tmp_path / "new"
    flushed = set()
    fsync = os.fsync

    def record(fd):
        fsync(fd)
        st = os.fstat(fd)
        flushed.add((st.st_dev, st.st_ino))

    monkeypatch.setattr(os, "fsync", record)
    backup(store, target, link_from=prior, expected=pin)
    for path in (
        target.parent,
        target,
        target / "sources",
        obj(target).parent,
        obj(target, "two").parent,
        obj(target, "two"),
        target / "backup.json",
    ):
        assert (path.stat().st_dev, path.stat().st_ino) in flushed


@pytest.mark.parametrize("change", ["replaced_output", "prior_mode", "new_manifest", "parent"])
def test_last_minute_changes_never_publish(store, saved, tmp_path, monkeypatch, change):
    prior, pin, _ = saved
    parent = tmp_path / "parent"
    parent.mkdir()
    target = parent / "new"
    moved = tmp_path / "renamed"
    verify_closed = recovery.verify_backup

    def verify_then_change(root, *, expected):
        report = verify_closed(root, expected=expected)
        if change == "replaced_output":
            new = obj(root)
            replacement = root / "replacement"
            shutil.copy2(new, replacement)
            os.replace(replacement, new)
        elif change == "prior_mode":
            obj(prior).chmod(0o444)
        elif change == "new_manifest":
            (root / "snapshot.sqlite").touch()
        elif change == "parent":
            parent.rename(moved)
            parent.symlink_to(moved, target_is_directory=True)
        return report

    monkeypatch.setattr(recovery, "verify_backup", verify_then_change)
    with pytest.raises(HTTPException):
        backup(store, target, link_from=prior, expected=pin)
    assert not target.exists() and not list(parent.glob(".kb-partial-*"))


def test_malformed_digest_cannot_escape_bucket_even_with_a_matching_pin(store, saved, tmp_path):
    import sqlite3
    from contextlib import closing

    prior, _, _ = saved
    manifest = prior / "snapshot.sqlite"
    with closing(sqlite3.connect(manifest)) as db:
        db.execute("UPDATE assets SET sha256='../outside'")
        db.commit()
    pin = recovery.checksum(manifest)
    meta = prior / "backup.json"
    meta.write_text(json.dumps(dict(json.loads(meta.read_bytes()), manifest_sha256=pin)))
    with pytest.raises(HTTPException, match="Invalid object name"):
        backup(store, tmp_path / "out", link_from=prior, expected=pin)
    assert not (tmp_path / "out").exists()


def test_reuse_rejects_live_or_restored_root(store, saved, tmp_path):
    prior, pin, _ = saved
    restored = tmp_path / "restored"
    restore(store, prior, restored, expected=pin)
    for live in (store.root, restored):
        with pytest.raises(HTTPException):
            backup(store, tmp_path / "bad", link_from=live, expected=pin)
        assert not (tmp_path / "bad").exists()


def test_live_damage_after_backup_does_not_damage_any_archive(store, saved, tmp_path):
    prior, pin, _ = saved
    target = tmp_path / "next"
    receipt = backup(store, target, link_from=prior, expected=pin)
    live = obj(store.root)
    live.chmod(0o600)
    live.write_bytes(b"bad")
    live.chmod(0o400)
    assert verify_backup(prior, expected=pin)["pinned"]
    assert verify_backup(target, expected=receipt["manifest_sha256"])["pinned"]
    restored = tmp_path / "restored"
    restore(store, target, restored, expected=receipt["manifest_sha256"])
    assert obj(restored).read_bytes() == b"one"
    assert not obj(restored).samefile(obj(target))


def test_empty_prior_reuses_nothing_but_copies_new_files(store, client, key, tmp_path):
    prior = tmp_path / "empty"
    pin = backup(store, prior)["manifest_sha256"]
    client.put(
        "/api/v1/collections/progress/docs/new",
        headers=key(scopes=["write"], write_collections=["progress"]),
        json={"markdown": "one"},
    ).raise_for_status()
    target = tmp_path / "fresh"
    report = backup(store, target, link_from=prior, expected=pin)
    assert report["reused_blobs"] == 0 and report["unique_blobs"] == 1
    assert not (prior / "sources").exists()
    assert not obj(store.root).samefile(obj(target))


def test_prior_delayed_manifest_sidecar_is_not_a_closed_archive(store, saved, tmp_path):
    prior, pin, _ = saved
    (prior / "manifest.sqlite-journal").touch()
    with pytest.raises(HTTPException, match="closed backup"):
        backup(store, tmp_path / "new", link_from=prior, expected=pin)
    assert not (tmp_path / "new").exists()
