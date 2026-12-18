"""Offline package integrity, authorization, and both UIFlow2 retrieval protocols."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from benchmarks import check_originals, check_uiflow
from kb.importer import Source, import_plan, sync
from kb.worker import run
from ops import expand_uiflow as expand


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    uiflow = tmp_path / "api"
    usb = docs / expand.BASE / "usbhost.md"
    usb.parent.mkdir(parents=True)
    usb.write_bytes(b"# USB Host\n### HIDHost.devices()\n")
    # Extra contents of the worktree must never become import candidates.
    for filename in ("imu.md", "extra.md", "wdt.md"):
        (usb.parent / filename).write_bytes(b"unapproved-worktree-draft")
    watchdog = f"{expand.SKILL}/hardware/wdt.md"
    originals = {
        "LICENSE": b"Synthetic license text\n",
        f"{expand.SKILL}/COPYRIGHT.md": b"# Synthetic notices\n",
        expand.USB_RST: b"USB Host\n========\n",
        watchdog: b"# WDT\n### WDT.feed()\n",
    }

    def read_git(root, revision, path, limit):
        assert root == uiflow and revision == expand.REVISION and limit == expand.LIMIT
        return originals[path]

    monkeypatch.setattr(expand, "read_git", read_git)
    monkeypatch.setattr(expand, "USB_RST_SHA256", digest(originals[expand.USB_RST]))
    monkeypatch.setattr(
        expand,
        "NOTICES",
        {name: (path, digest(originals[path])) for name, (path, _) in expand.NOTICES.items()},
    )
    monkeypatch.setattr(
        expand,
        "PAGES",
        {
            "wdt": ("WDT", digest(originals[watchdog])),
            "usbhost": ("USB Host", digest(usb.read_bytes())),
        },
    )
    return tmp_path / "bundle", docs, uiflow, originals


def add_licenses(store):
    with store.connect() as db:
        db.execute("INSERT OR IGNORE INTO collections(id,channel) VALUES ('licenses','sync')")


def test_license_first_and_no_unreviewed_worktree_inputs(inputs, store, admin, key, client):
    out, docs, uiflow, originals = inputs
    summary = expand.prepare(out, docs, uiflow)
    assert summary["included"] == 4 and summary["pilot_imu"] == "excluded"
    assert json.loads((out / "report.json").read_text()) == summary
    plan = out / "plan.json"
    assert str(out.parent) not in plan.read_text()
    licenses, api, usb = json.loads(plan.read_text())["sources"]
    assert [g["collection"] for g in [licenses, api, usb]] == [
        "licenses",
        "uiflow2-docs",
        "uiflow2-docs",
    ]
    assert licenses["source_rev"] == api["source_rev"] == expand.REVISION
    assert usb["source_rev"] == usb["entries"][0]["sha256"]
    assert {e["path"] for e in licenses["entries"]} == {"UIFlow2/LICENSE", "UIFlow2/COPYRIGHT.md"}
    assert all(e["metadata"]["role"] == "license" for e in licenses["entries"])
    for entry in licenses["entries"]:
        rel = entry["path"]
        name = Path(rel).name
        expected = originals[expand.NOTICES[name][0]]
        assert (out / licenses["root"] / rel).read_bytes() == expected
        assert digest(expected) == entry["sha256"] == summary["notices"][name]
    for group, subject in ((api, "WDT"), (usb, "USB Host")):
        assert len(group["entries"]) == 1
        entry = group["entries"][0]
        assert entry["metadata"] == {
            "subject": subject,
            "role": "api_reference",
            "product": "UIFlow2",
            "locale": "en",
        }
        assert digest((out / group["root"] / entry["path"]).read_bytes()) == entry["sha256"]
    assert all(
        b"unapproved-worktree-draft" not in f.read_bytes() for f in out.rglob("*") if f.is_file()
    )

    add_licenses(store)
    assert [r["changed"] for r in import_plan(store, plan)] == [2, 1, 1]
    assert run(store, once=True) == {"ready": 4}
    assert [r["changed"] for r in import_plan(store, plan)] == [0, 0, 0]
    assert run(store, once=True) == {}

    reader = key(scopes=["files.read"], files_collections=["licenses"])
    for entry in licenses["entries"]:
        data = client.post(
            "/api/v1/files/search",
            headers=reader,
            json={"collections": ["licenses"], "filters": {"path": entry["path"]}},
        ).json()
        assert data["outcome"] == "found" and data["total"] == 1
        link = data["results"][0]["links"]["original"]
        assert digest(client.get(link, headers=reader).raise_for_status().content) == entry["sha256"]
    assert (
        client.post(
            "/api/v1/files/search",
            headers=reader,
            json={"collections": ["uiflow2-docs"], "q": "USB Host"},
        ).status_code
        == 403
    )

    with pytest.raises(FileExistsError):
        expand.prepare(out, docs, uiflow)
    with pytest.raises(ValueError):
        expand.prepare(docs / "inside", docs, uiflow)


@pytest.mark.parametrize("changed", ["license", "copyright", "rst", "md", "local", "symlink"])
def test_changed_or_redirected_input_cannot_publish_a_partial_bundle(inputs, changed):
    out, docs, uiflow, originals = inputs
    usb = docs / expand.BASE / "usbhost.md"
    if changed == "local":
        usb.write_bytes(usb.read_bytes() + b"\n")
    elif changed == "symlink":
        other = docs / "redirect.md"
        usb.rename(other)
        usb.symlink_to(other)
    else:
        path = {
            "license": "LICENSE",
            "copyright": f"{expand.SKILL}/COPYRIGHT.md",
            "rst": expand.USB_RST,
            "md": f"{expand.SKILL}/hardware/wdt.md",
        }[changed]
        originals[path] += b"\n"
    with pytest.raises((ValueError, OSError)):
        expand.prepare(out, docs, uiflow)
    assert not out.exists()


def test_check_rejects_wrong_line_or_revision_and_does_not_echo():
    method = "HIDHost.devices"
    line, sha = check_uiflow.CASES[method]
    cite = {
        "asset_id": "a",
        "doc_id": "d",
        "revision": 1,
        "collection": "uiflow2-docs",
        "line_start": line,
        "line_end": line,
        "sha256": sha,
        "source_rev": sha,
    }
    result = {"type": "passage", "product": "UIFlow2", "snippet": method + "()", "citation": cite}
    data = {"outcome": "found", "results": [result]}
    assert check_uiflow.assess(method, data)
    for name, value in (("line_start", line + 1), ("source_rev", expand.REVISION), ("asset_id", None)):
        row = {**result, "citation": {**cite, name: value}}
        assert not check_uiflow.assess(method, {**data, "results": [row]})

    def fake(request):
        return httpx.Response(200, json={"detail": "untrusted-echo"})

    with httpx.Client(
        base_url="https://invalid.invalid", transport=httpx.MockTransport(fake)
    ) as client:
        for mcp in (False, True):
            report = check_uiflow.evaluate(client, mcp=mcp)
            assert report["passed"] == 0 and "untrusted-echo" not in json.dumps(report)


def test_local_public_sources_both_protocols_when_available(
    tmp_path, monkeypatch, store, admin, client, key, docs_repository
):
    docs = docs_repository
    adjacent = Path(__file__).resolve().parents[2] / "uiflow_micropython"
    repo = Path(os.environ.get("KB_TEST_UIFLOW") or adjacent).resolve()
    imu = f"{expand.BASE}/imu.md"
    if (
        not (docs / imu).is_file()
        or not (docs / expand.BASE / "usbhost.md").is_file()
        or not repo.is_dir()
    ):
        pytest.skip("Authorized local reference documents unavailable")
    for name in ("GIT_NO_LAZY_FETCH", "GIT_NO_REPLACE_OBJECTS"):
        monkeypatch.setenv(name, "1")
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", expand.REVISION + "^{commit}"],
        capture_output=True,
        check=False,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if proc.returncode:
        pytest.skip("Local documentation commit unavailable")
    out = tmp_path / "bundle"
    summary = expand.prepare(out, docs, repo)
    assert (summary["git_documents"], summary["generated_documents"]) == (24, 1)
    assert summary["size_bytes"] == 159991
    assert summary["notice_bytes"] == 2922
    assert not (out / "pages" / imu).exists()
    add_licenses(store)
    sha = check_uiflow.CASES["IMU.getAccel"][1]
    pilot = Source(
        source="M5Stack uiflow2-docs",
        collection="uiflow2-docs",
        root=".",
        source_rev=sha,
        entries=[
            {
                "path": imu,
                "sha256": sha,
                "metadata": {"product": "UIFlow2", "subject": "IMU", "locale": "en"},
            }
        ],
    )
    assert sync(store, pilot, docs)["changed"] == 1
    plan = out / "plan.json"
    assert [r["changed"] for r in import_plan(store, plan)] == [2, 24, 1]
    assert run(store, once=True) == {"ready": 28}
    with store.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM documents WHERE collection='uiflow2-docs'").fetchone()[0]
            == 26
        )
    auth = key(
        scopes=["search", "files.read"],
        search_collections=["uiflow2-docs", "licenses"],
        files_collections=["uiflow2-docs", "licenses"],
    )
    client.headers.update(auth)
    for mcp in (False, True):
        originals = check_originals.evaluate(client, plan, mcp=mcp)
        assert originals["downloads"] == 27 and originals["verified_bytes"] == summary["size_bytes"]
        report = check_uiflow.evaluate(client, mcp=mcp)
        assert report["passed"] == report["total"] == 15, report
        assert report["top1_documents"] == 13
        assert report["cases"][-1]["result"] == "INSUFFICIENT"
