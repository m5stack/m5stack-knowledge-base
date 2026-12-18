"""Offline identity checks and opt-in-by-presence real archive retrieval."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from benchmarks.check_originals import evaluate
from benchmarks.replay_files import service
from kb.access import Policy, bootstrap, issue
from kb.db import Store, transaction
from ops import prepare_firmware as fw


def pointer(oid=fw.SHA256, size=fw.SIZE):
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {size}\n".encode()


def manifest():
    return {
        "device_id": "cores3",
        "sku": "K128",
        "case": "display",
        "source": "arduino-docs",
        "docs_revision": fw.DOCS_REV,
        "toolchain": {"fqbn": "m5stack:esp32:m5stack_cores3"},
        "files": {
            fw.NAME: {"path": fw.IMAGE, "storage": "git-lfs", "bytes": fw.SIZE, "sha256": fw.SHA256}
        },
        "merged_image": fw.NAME,
        "rebuild_recipe": fw.RECIPE,
        "validation": {"firmware_sha256": fw.SHA256},
    }


@pytest.mark.parametrize("data", [pointer("0" * 64), pointer(size=1), b"binary", pointer() + b"extra"])
def test_requires_exact_git_lfs_pointer(data):
    with pytest.raises(ValueError, match="pointer"):
        fw.verify(data, json.dumps(manifest()))


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "uiflow2"},
        {"sku": "K128-Lite"},
        {"case": "button"},
        {"docs_revision": "0" * 40},
        {"merged_image": "display.ino.bin"},
        {"validation": {"firmware_sha256": "0" * 64}},
        {"toolchain": {"fqbn": "other"}},
    ],
)
def test_other_builds_are_not_substitutes(changes):
    with pytest.raises(ValueError, match="manifest"):
        fw.verify(pointer(), json.dumps(manifest() | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"storage": "local"},
        {"sha256": "0" * 64},
        {"bytes": 1},
        {"path": "wrong.bin"},
    ],
)
def test_checks_published_manifest_entry(changes):
    body = manifest()
    body["files"][fw.NAME].update(changes)
    with pytest.raises(ValueError, match="manifest"):
        fw.verify(pointer(), json.dumps(body))


def test_no_output_on_changed_license_or_missing_object(tmp_path, monkeypatch):
    out = tmp_path / "bundle"
    monkeypatch.setattr(fw, "RECORDS", {"NOTICE": fw.RECORDS["NOTICE"]})
    monkeypatch.setattr(fw, "git", lambda *args: b"modified")
    with pytest.raises(ValueError, match="record"):
        fw.prepare(out, tmp_path)
    assert not out.exists()

    monkeypatch.setattr(fw, "git", lambda *args: os.fsencode(tmp_path))
    checkout = tmp_path / fw.IMAGE
    checkout.parent.mkdir(parents=True)
    checkout.write_bytes(pointer())
    with pytest.raises(ValueError, match="LFS object"):
        fw.original(tmp_path)
    # A sparse file of the correct length still cannot replace the image.
    with checkout.open("wb") as handle:
        handle.truncate(fw.SIZE)
    with pytest.raises(ValueError, match="LFS object"):
        fw.original(tmp_path)


def require_local_archive():
    archive = Path(os.environ.get("KB_TEST_FIRMWARE") or fw.ARCHIVE).resolve()
    if not (archive / ".git").exists():
        pytest.skip("Local public firmware archive unavailable")
    try:
        fw.git(archive, "cat-file", "-e", fw.REV + "^{commit}")
    except subprocess.CalledProcessError:
        pytest.skip("Local firmware archive lacks the pinned commit")
    common = fw.git(archive, "rev-parse", "--path-format=absolute", "--git-common-dir")
    cached = Path(os.fsdecode(common.rstrip(b"\n"))) / "lfs/objects/44/c7" / fw.SHA256
    checkout = archive / fw.IMAGE
    if not cached.exists() and (
        not checkout.exists() or (checkout.stat().st_size < 512 and checkout.read_bytes() == pointer())
    ):
        pytest.skip("No hydrated copy of the published LFS image")
    return archive


def import_into(store, plan):
    process = subprocess.run(
        [sys.executable, "-m", "kb.cli", "import", str(plan)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={"KB_HOME": str(store.root)},
    )
    return [json.loads(line) for line in process.stdout.splitlines()]


def fetch(svc, token_file, mcp, *args):
    process = subprocess.run(
        [sys.executable, "-m", "ops.fetch_original", *(["--mcp"] if mcp else []), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env={"BASE_URL": str(svc.base_url), "KB_TOKEN_FILE": str(token_file)},
    )
    return json.loads(process.stdout)


def check_evidence(svc, store, asset_id, limited):
    fields = {"evidence_collection", "evidence_path", "evidence_line"}

    def evidence(mcp, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        if mcp:
            packet = (
                svc.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "get_original_file", "arguments": {"asset_id": asset_id}},
                    },
                )
                .raise_for_status()
                .json()["result"]
            )
            assert not packet["isError"]
            item = packet["structuredContent"]
        else:
            item = svc.get("/api/v1/files/" + asset_id, headers=headers).raise_for_status().json()
        assert item["asset_id"] == asset_id
        return {k: item[k] for k in fields if k in item}

    allowed = {"evidence_collection": "licenses", "evidence_line": 33}
    for mcp in (False, True):
        assert evidence(mcp) == allowed
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=1 WHERE id='licenses'")
    for mcp in (False, True):
        assert evidence(mcp) == allowed | {"evidence_path": fw.PREFIX + fw.MANIFEST}
        assert evidence(mcp, limited["token"]) == {}


def test_only_reviewed_image_and_notices_round_trip():
    archive = require_local_archive()
    # Clean up the image and transient credentials immediately, including on failure.
    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        out = root / "bundle"
        fw.prepare(out, archive)
        plan = out / "plan.json"
        text = plan.read_text()
        assert all(value not in text for value in (str(root), str(archive), "://", ".local/"))
        records, image = json.loads(text)["sources"]
        assert [s["collection"] for s in (records, image)] == ["licenses", "firmware"]
        assert all(s["source"] == fw.SOURCE and s["source_rev"] == fw.REV for s in (records, image))
        assert len(records["entries"]) == 5 and len(image["entries"]) == 1
        assert sum(p.is_file() for p in out.rglob("*")) == 7
        for item in records["entries"]:
            assert "evidence_path" not in item["metadata"]
            path = item["path"].removeprefix(fw.PREFIX)
            original = "NOTICE" if path == "NOTICE.txt" else path
            assert original in fw.RECORDS
            assert (out / records["root"] / item["path"]).read_bytes() == fw.git(
                archive, "cat-file", "blob", fw.REV + ":" + original
            )
        entry = image["entries"][0]
        assert entry["path"] == fw.IMAGE
        data = (out / image["root"] / fw.IMAGE).read_bytes()
        assert len(data) == 16777216
        assert hashlib.sha256(data).hexdigest() == entry["sha256"] == fw.SHA256
        attrs = entry["metadata"]
        assert attrs["role"] == "example" and "Arduino Display" in attrs["subject"]
        assert attrs["evidence_collection"] == "licenses"
        record = (out / records["root"] / attrs["evidence_path"]).read_text().splitlines()
        assert fw.SHA256 in record[attrs["evidence_line"] - 1]

        store = Store(root / "store")
        bootstrap(store)
        with store.connect() as db, transaction(db):
            db.execute("INSERT INTO collections(id,channel) VALUES('licenses','sync')")
            policy = Policy(
                name="local", scopes=["files.read"], files_collections=["licenses", "firmware"]
            )
            reader = issue(db, policy, actor="local")
            limited = issue(
                db,
                Policy(name="firmware-only", scopes=["files.read"], files_collections=["firmware"]),
                actor="local",
            )
        assert [s["changed"] for s in import_into(store, plan)] == [5, 1]
        assert [s["changed"] for s in import_into(store, plan)] == [0, 0]

        token = root / "temporary-reader"
        token.write_text(reader["token"])
        with service(store, live=True) as svc:
            svc.headers["Authorization"] = "Bearer " + reader["token"]
            for mcp in (False, True):
                stats = evaluate(svc, plan, mcp=mcp)
                assert stats["downloads"] == 6 and stats["references"] == 0
                assert stats["verified_bytes"] == 16777216 + 18640
                result = fetch(
                    svc,
                    token,
                    mcp,
                    "find",
                    "--q",
                    "找 CoreS3 Arduino Display 例程固件",
                    "--collection",
                    "firmware",
                )
                assert result["outcome"] == "found" and result["total"] == 1
                row = result["results"][0]
                assert row["filename"] == fw.NAME and row["sku"] == "K128"
                assert row["sha256"] == fw.SHA256 and row["role"] == "example"
                saved = root / ("mcp.bin" if mcp else "http.bin")
                proof = fetch(
                    svc,
                    token,
                    mcp,
                    "get",
                    "--asset-id",
                    row["asset_id"],
                    "--sha256",
                    fw.SHA256,
                    "--output",
                    str(saved),
                )
                assert proof["outcome"] == "verified" and saved.read_bytes() == data
            check_evidence(svc, store, row["asset_id"], limited)
            for q in ("找 CoreS3 出厂固件", "找 CoreS3 UIFlow2 固件", "找 CoreS3 固件源码"):
                result = svc.post("/api/v1/files/search", json={"q": q, "collections": ["firmware"]})
                assert result.status_code == 200 and result.json()["outcome"] == "not_found"
