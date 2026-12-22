"""Verify synthetic reviewed editions against the in-process anonymous reader."""

import json
from dataclasses import replace

import httpx
import pytest
from pypdf.constants import UserAccessPermissions

from benchmarks import check_handbook_inventory as audit
from kb import pdf_previews, worker
from kb.app import create_app
from kb.center import HANDBOOK
from kb.pdf_review import Review
from ops import pdf_previews as render
from tests import test_handbook_candidates as alternatives
from tests import test_handbook_sync as sync
from tests import test_lan as lan
from tests.test_handbook_source import _ORIGIN
from tests.test_manual_identity import export, inspect

site = sync.site
candidate = sync.candidate
reviewed = sync.reviewed
config = lan.config


@pytest.fixture(autouse=True)
def guest(config, monkeypatch):
    monkeypatch.setenv("KB_LAN_COLLECTIONS", HANDBOOK + ",datasheets")
    monkeypatch.setenv("KB_HANDBOOK_ORIGIN", _ORIGIN)


def run(store, item, target, **options):
    with lan.session(create_app(store)) as http:
        hooks = list(http.event_hooks["request"])
        report = audit.inspect_handbook(http, item.folder, target=target, qps=1e6, **options)
        assert hooks == http.event_hooks["request"]
    rendered = json.dumps(report)
    assert str(item.folder) not in rendered and "MUX-9" not in rendered
    return report


def test_full_inventory_then_incremental_update(reviewed, site, candidate, monkeypatch):
    monkeypatch.setattr(audit.base, "BATCH", 3)
    monkeypatch.setattr(audit.base, "CHUNK", 37)
    site.doc["html"] += "<p>private.test@sample.invalid</p>"
    site.group["product_status"] = "review"
    first = candidate()
    start = first.prepare()
    assert start["redacted"] == 1
    first.apply(reviewed)
    worker.run(reviewed, once=True)
    report = run(reviewed, first, start["target"])
    assert report["status"] == "pass", report
    counts = report["counts"]
    assert counts["files"] == counts["originals"] == counts["at_target"] == 8
    assert counts["documents"] == 6 and counts["batches"] == 3 and counts["reads"] > 8
    assert counts["illustration"] == counts["manual"] == counts["non_text"] == 1
    assert counts["manual_new"] == counts["manual_mismatch"] == counts["manual_pending"] == 1
    assert counts["proof_pages"] == counts["preview_unavailable"] == 1
    newer = export(["Updated text"])
    sync._set_pdf(site, newer)
    updated = replace(
        reviewed, pdf_review=Review({sync.digest(newer): "approved", **reviewed.pdf_review.decisions})
    )
    second = candidate("update")
    later = second.prepare(previous=start["target"])
    assert second.apply(updated)["published"] == 2
    assert run(updated, second, later["target"])["status"] == "fail"
    worker.run(updated, once=True)
    assert run(updated, first, start["target"])["error"] == "edition_mismatch"
    report = run(updated, second, later["target"])
    assert report["status"] == "pass", report
    assert report["counts"]["other_revision"] == 6 and report["counts"]["at_target"] == 2


@pytest.mark.parametrize("name,reason", [("MUX-9_v3.pdf", "filename"), ("MUX9_en.pdf", "model")])
def test_catalog_suggestion_verifies_bytes_separately_from_pending_manual(
    reviewed, site, candidate, monkeypatch, name, reason
):
    site.chips[0]["manuals"] = [{"name": "MUX-9_v3.pdf", "status": "pending"}]
    with reviewed.connect() as db:
        alternatives.sheet(reviewed, db, name, site.files[sync.PDF])
    item = candidate()
    target = item.prepare(existing=sync._inventory(reviewed))["target"]
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    report = run(reviewed, item, target)
    assert report["status"] == "pass", report
    counts = report["counts"]
    assert counts["candidate_originals"] == counts["chips_with_candidates"] == 1
    assert counts["candidate_" + reason] == counts["manual_pending"] == 1
    assert counts["candidate_bytes"] == len(site.files[sync.PDF])
    assert not counts.get("manual_reference")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", HANDBOOK)
    denied = run(reviewed, item, target)
    assert denied["status"] == "pass" and "candidate_originals" not in denied["counts"]


def test_physical_pages_preview_manifest_and_duplicate_names(
    reviewed, site, candidate, tmp_path, monkeypatch
):
    raw = export(["Page one extended through a second read", "", "Last page"])
    sync._set_pdf(site, raw)
    links = site.chips[0]["manuals"]
    links[0]["pages"] = 3
    links.append(dict(links[0], name="Duplicate", filename="two.pdf", local="/manuals/chips/two.pdf"))
    site.files[links[-1]["local"]] = raw
    item = candidate()
    target = item.prepare()["target"]
    folder = (tmp_path / "previews").resolve()
    sha = sync.digest(raw)
    doc = render._render_pdf(folder, sha, raw)
    blob = pdf_previews.serialize(
        {
            "format": pdf_previews.FORMAT,
            "renderer": pdf_previews.RENDERER,
            "documents": {sha: doc.model_dump()},
        }
    )
    path = folder / "previews.json"
    path.write_bytes(blob)
    pin = sync.digest(blob)
    lib = pdf_previews.Library.load(path, pin)
    store = replace(reviewed, pdf_review=Review({sha: "approved"}), pdf_previews=lib)
    item.apply(store)
    worker.run(store, once=True)
    monkeypatch.setattr(audit.base, "CHUNK", 21)
    opts = {"previews": path, "previews_sha256": pin}
    report = run(store, item, target, **opts)
    assert report["status"] == "pass", report
    counts = report["counts"]
    assert counts["proof_pages"] == counts["preview_frames"] == 3
    assert counts["same_file"] == counts["manual_reference"] == counts["manual_new"] == 1
    assert counts["files"] == counts["originals"] == 8
    assert run(store, item, target)["counts"]["preview_frames"] == 3
    assert run(replace(store, pdf_previews=None), item, target, **opts)["error"] == "missing_preview"
    data = json.loads(blob)
    data["documents"][sha]["pages"].reverse()
    changed = pdf_previews.serialize(data)
    path.write_bytes(changed)
    assert run(store, item, target, **opts)["counts"]["requests"] == 0
    assert (
        run(store, item, target, previews=path, previews_sha256=sync.digest(changed))["error"]
        == "preview_manifest"
    )


@pytest.mark.parametrize("alternate", [True, False])
def test_existing_manual_checks_the_authorized_target_only(
    reviewed, site, candidate, tmp_path, monkeypatch, alternate
):
    raw = export(producer="alternate") if alternate else site.files[sync.PDF]
    sha = sync.digest(raw)
    store = replace(reviewed, pdf_review=Review({sha: "intranet_only"}))
    sync._external(store, raw)
    item = candidate(approve=alternate)
    if alternate:
        (decision,) = json.loads(item.approvals.read_bytes())
        decision.update(
            action="reference",
            target_sha256=sha,
            evidence={
                "new": inspect(tmp_path / "new.pdf", site.files[sync.PDF]),
                "old": inspect(tmp_path / "old.pdf", raw),
            },
        )
        item.approval_sha256 = sync._put(item.approvals, [decision])
    target = item.prepare(existing=sync._inventory(store))["target"]
    item.apply(store)
    worker.run(store, once=True)
    report = run(store, item, target)
    assert report["status"] == "pass", report
    counts = report["counts"]
    assert counts["external_originals"] == counts["reference_pages"] == 1
    assert counts["aliases"] == int(alternate)
    assert counts["files"] == 7 and counts["originals"] == 8
    monkeypatch.setenv("KB_LAN_COLLECTIONS", HANDBOOK)
    denied = run(store, item, target)
    assert denied["status"] == "fail" and denied["error"] == "missing_reference"


def test_restricted_pdf_keeps_original_without_readable_text(reviewed, site, candidate):
    raw = export(permissions=UserAccessPermissions.PRINT)
    sync._set_pdf(site, raw)
    store = replace(reviewed, pdf_review=Review({sync.digest(raw): "approved"}))
    item = candidate()
    target = item.prepare()["target"]
    item.apply(store)
    worker.run(store, once=True)
    report = run(store, item, target)
    assert report["status"] == "pass", report
    counts = report["counts"]
    assert counts["non_text"] == 2 and counts["proof_pages"] == 0
    assert counts["originals"] == 8 and counts["preview_unavailable"] == 1


@pytest.fixture
def release(reviewed, candidate):
    item = candidate()
    target = item.prepare()["target"]
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    return item, target


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("alias", "handbook_mismatch"),
        ("text", "text_mismatch"),
        ("metadata", "file_metadata"),
        ("duplicate", "unexpected_or_duplicate_file"),
        ("recheck", "publication_changed"),
        ("link", "unavailable_file"),
    ],
)
def test_both_surfaces_agree_but_the_copy_is_wrong(reviewed, release, monkeypatch, fault, error):
    item, target = release
    paired = audit.base.pair
    catalogs = []

    def alter(*args, **kwargs):
        result = paired(*args, **kwargs)
        if "catalog" in result:
            catalogs.append(result)
            if len(catalogs) > 1 and fault == "recheck":
                result["catalog"]["catalog_generation"] += 1
        if "read" in result and fault == "text":
            chunk = result["read"]
            chunk["text"] = "?" + chunk["text"][1:]
        if "files" in result and fault == "duplicate":
            results = result["files"]["results"]
            results[-1] = results[0]
        for row in result.get("files", {}).get("results", [result]):
            if row.get("role") == "chip":
                if fault == "alias":
                    row["handbook"]["attachments"][0]["alias"] = True
                if fault == "metadata":
                    row["title"] = "private-value"
                if fault == "link":
                    row["links"]["original"] = "https://outside.invalid/private-value"
        return result

    monkeypatch.setattr(audit.base, "pair", alter)
    result = run(reviewed, item, target)
    assert result["status"] == "fail" and result["error"] == error
    assert "private-value" not in json.dumps(result)


@pytest.mark.parametrize(
    ("fault", "error"), [("rpc", "http_mcp_disagree"), ("original", "original_mismatch")]
)
def test_corrupt_mirror_or_same_length_download(reviewed, release, fault, error):
    item, target = release
    with lan.session(create_app(reviewed)) as local:

        def serve(req):
            assert req.url.host == "example.invalid" and req.method in {"GET", "POST"}
            reply = local.request(
                req.method,
                req.url.raw_path.decode(),
                content=req.content,
                headers={"content-type": "application/json"},
            )
            data = reply.content
            if fault == "rpc" and req.url.path == "/mcp":
                packet = reply.json()
                packet["result"]["content"][0]["text"] = "private-value"
                data = json.dumps(packet).encode()
            if fault == "original" and req.url.path.endswith("/original"):
                data = bytes([data[0] ^ 1]) + data[1:]
            return httpx.Response(
                reply.status_code, headers=reply.headers, stream=httpx.ByteStream(data)
            )

        with httpx.Client(
            base_url="https://example.invalid", transport=httpx.MockTransport(serve)
        ) as http:
            report = audit.inspect_handbook(http, item.folder, target=target, qps=1e6)
        assert report["status"] == "fail" and report["error"] == error
        assert "private-value" not in json.dumps(report)


def test_cli_always_uses_guest_and_requires_the_approved_edition(
    reviewed, release, monkeypatch, capsys
):
    item, target = release

    def reader(*, lan_readonly):
        assert lan_readonly
        return lan.session(create_app(reviewed))

    monkeypatch.setattr(audit, "client", reader)
    options = ["--snapshot", str(item.folder), "--qps", "100000", "--target"]
    assert audit.main([*options, target]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    assert audit.main(["--lan-readonly", *options, "0" * 64]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["error"] == "unexpected_snapshot" and result["counts"]["requests"] == 0
    with pytest.raises(SystemExit):
        audit.main([*options, target, "--previews", "private-path"])
    assert "private-path" not in capsys.readouterr().err
