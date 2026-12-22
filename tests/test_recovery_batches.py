"""Durability and failure boundaries of full backup and restore on real files."""

import errno
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path

import pytest
from fastapi import HTTPException

from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.recovery import backup, restore, verify, verify_backup

# The two groups hash to 5b and a0 respectively. A second document that
# references one of these objects must not result in a second copy.
DATA = [f"# Fixture {i}\n".encode() for i in (14, 40, 69, 13, 28, 96)]
OBJECTS = {hashlib.sha256(data).hexdigest(): data for data in DATA}


@pytest.fixture(params=["backup", "restore"])
def transfer(request, store, tmp_path):
    store.migrate()
    with store.connect() as db, transaction(db):
        for i, data in enumerate([*DATA, DATA[0]]):
            path = f"item-{i}.md"
            publish(
                db,
                "products-docs",
                f"item-{i}",
                {"path": path, "source": "fixture", "source_rev": "one"},
                stage(store, path, data),
                expected=0,
            )
    target = tmp_path / "destination"
    if request.param == "backup":
        return store.root, target, partial(backup, store, target)
    saved = tmp_path / "archive"
    pin = backup(store, saved)["manifest_sha256"]
    return saved, target, partial(restore, store, saved, target, expected=pin)


@pytest.fixture
def synced_transfer(transfer, monkeypatch):
    _, target, copy = transfer
    events = []
    fsync = os.fsync

    def record(fd):
        fsync(fd)
        events.append((os.fstat(fd), target.exists()))

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", record)
        report = copy()

    def synced(path):
        final = path.lstat()
        matches = [
            (i, info, visible)
            for i, (info, visible) in enumerate(events)
            if os.path.samestat(final, info)
        ]
        assert len(matches) == 1, path
        position, info, visible = matches[0]
        assert visible == (path == target.parent)
        return position, info

    return report, synced


def test_independent_objects_are_complete_and_readonly_at_sync(transfer, synced_transfer, store):
    source, target, _ = transfer
    report, synced = synced_transfer
    assert report["unique_blobs"] == len(OBJECTS)
    assert report["bytes"] == sum(map(len, DATA))
    assert report["revisions"] == len(DATA) + 1

    objects = target / "sources"
    assert set(objects.glob("*/*")) == {objects / sha[:2] / sha for sha in OBJECTS}
    for sha, data in OBJECTS.items():
        path = objects / sha[:2] / sha
        _, info = synced(path)
        assert stat.S_ISREG(path.lstat().st_mode)
        assert stat.S_IMODE(info.st_mode) == stat.S_IMODE(path.stat().st_mode) == 0o400
        assert info.st_size == len(data) and path.read_bytes() == data
        for root in {source, store.root}:
            original = root / path.relative_to(target)
            assert not path.samefile(original)
            assert original.read_bytes() == data
    if source == store.root:
        assert verify_backup(target, expected=report["manifest_sha256"])["pinned"]
    else:
        checked = verify(Store(target))
        assert report["pinned"] and checked["indexed_revisions"] == len(DATA) + 1
        assert checked["catalog_generation"] == report["catalog_generation"]
        assert report["catalog_generation"] == verify_backup(source)["catalog_generation"] + 1


def test_sync_each_complete_prefix_once_before_publication(transfer, synced_transfer):
    _, target, _ = transfer
    _, synced = synced_transfer
    objects = target / "sources"
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert synced(objects)[0] < synced(target)[0] < synced(target.parent)[0]
    for prefix in sorted({sha[:2] for sha in OBJECTS}):
        folder = objects / prefix
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        position, _ = synced(folder)
        assert position < synced(objects)[0]
        assert all(synced(path)[0] < position for path in folder.iterdir())


def test_damaged_input_cannot_publish_a_partial_prefix(transfer):
    source, target, copy = transfer
    # Fail on the last object of a multi-file prefix, with the correct length.
    sha = max(OBJECTS)
    path = source / "sources" / sha[:2] / sha
    path.chmod(0o600)
    path.write_bytes(b"!" * len(OBJECTS[sha]))
    path.chmod(0o400)
    with pytest.raises(HTTPException, match="damaged") as error:
        copy()
    assert error.value.status_code == 409
    assert not target.exists() and not list(target.parent.glob(".kb-partial-*"))


@pytest.mark.parametrize(
    "fault", ["write", "corrupt", "replace", "remove", "file", "prefix", "sources"]
)
def test_failed_copy_or_sync_removes_private_tree(transfer, monkeypatch, fault):
    source, target, copy = transfer
    sha = max(OBJECTS)
    relative = Path("sources", sha[:2], sha)
    failed = {"prefix": relative.parent, "sources": relative.parent.parent}.get(fault, relative)
    fsync = os.fsync
    copyfileobj = shutil.copyfileobj

    def write(reader, writer, *args, **kwargs):
        if os.path.samestat(os.fstat(reader.fileno()), (source / relative).stat()):
            writer.write(b"partial")
            raise OSError(errno.ENOSPC, "injected short write")
        return copyfileobj(reader, writer, *args, **kwargs)

    def sync(fd):
        for path in target.parent.glob(f".kb-partial-*/{failed}"):
            if os.path.samestat(os.fstat(fd), path.stat()):
                if fault == "remove":
                    path.unlink()
                    break
                if fault == "corrupt":
                    # An already open writer can damage a read-only file.
                    os.pwrite(fd, b"!", 0)
                    break
                if fault == "replace":
                    # Even identical bytes in a different inode were never synced.
                    replacement = path.with_name("replacement")
                    replacement.write_bytes(OBJECTS[sha])
                    replacement.chmod(0o400)
                    replacement.replace(path)
                    break
                raise OSError(errno.EIO, "injected sync error")
        fsync(fd)

    if fault == "write":
        monkeypatch.setattr(shutil, "copyfileobj", write)
    else:
        monkeypatch.setattr(os, "fsync", sync)
    if fault in {"corrupt", "replace", "remove"}:
        with pytest.raises(HTTPException, match="Copy verification failed") as error:
            copy()
        assert error.value.status_code == 409
    else:
        with pytest.raises(OSError, match="injected"):
            copy()
    assert not target.exists() and not list(target.parent.glob(".kb-partial-*"))
    assert (source / relative).read_bytes() == OBJECTS[sha]


def test_worker_interruption_joins_other_prefix_before_cleanup(transfer, monkeypatch):
    _, target, copy = transfer
    fsync = os.fsync
    rmtree = shutil.rmtree
    # A timeout only guards against a deadlock. No elapsed times are compared.
    rendezvous = threading.Barrier(2, timeout=10)
    workers = {}
    cleanup = []

    class Interrupted(BaseException):
        pass

    def sync(fd):
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode):
            for path in target.parent.glob(".kb-partial-*/sources/*/*"):
                if not os.path.samestat(path.stat(), info):
                    continue
                prefix = path.parent.name
                if prefix not in workers:
                    worker = threading.current_thread()
                    assert worker is not threading.main_thread()
                    workers[prefix] = worker
                    rendezvous.wait()
                    if prefix == "5b":
                        raise Interrupted
                break
        fsync(fd)

    def remove(path, *args, **kwargs):
        if Path(path).name.startswith(".kb-partial-"):
            cleanup.append([thread for thread in workers.values() if thread.is_alive()])
        return rmtree(path, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(shutil, "rmtree", remove)
    with pytest.raises(Interrupted):
        copy()
    assert set(workers) == {"5b", "a0"} and len(set(workers.values())) == 2
    assert cleanup == [[]]
    assert not target.exists() and not list(target.parent.glob(".kb-partial-*"))


def test_unreadable_input_is_reported_as_source_failure(transfer, monkeypatch):
    source, target, copy = transfer
    sha = max(OBJECTS)
    folder = (source / "sources" / sha[:2]).stat()
    open_file = os.open

    def deny_input(path, flags, *args, dir_fd=None, **kwargs):
        if path == sha and dir_fd is not None and os.path.samestat(os.fstat(dir_fd), folder):
            raise PermissionError(errno.EACCES, "unreadable fixture")
        return open_file(path, flags, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(os, "open", deny_input)
    with pytest.raises(HTTPException, match="damaged source object") as error:
        copy()
    assert error.value.status_code == 409
    assert not target.exists() and not list(target.parent.glob(".kb-partial-*"))


@pytest.mark.parametrize("limit", [32, 64])
def test_low_file_limit_in_isolated_process(store, tmp_path, limit):
    resource = pytest.importorskip("resource")
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    if hard != resource.RLIM_INFINITY and hard < limit:
        pytest.skip("hard file limit below test case")
    store.migrate()
    with store.connect() as db, transaction(db):
        for i in range(128):
            path = f"{i}.md"
            publish(
                db, "products-docs", str(i), {"path": path}, stage(store, path, f"# Test {i}".encode())
            )
    script = """
import resource, sys
from pathlib import Path
from kb.db import Store
from kb.recovery import backup, restore, verify

root = Path(sys.argv[1])
source = Store(Path(sys.argv[2]))
_, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE, (int(sys.argv[3]), hard))
receipt = backup(source, root / 'archive')
restored = restore(source, root / 'archive', root / 'copy', expected=receipt['manifest_sha256'])
assert restored['ready'] == 128 and verify(Store(root / 'copy'))['objects'] == 128
"""
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(store.root), str(limit)], check=True
    )
