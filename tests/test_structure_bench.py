"""A shared checksum must not hide a stale license, wrong design or changed evidence line."""

import json

import pytest

from benchmarks import check_structures as check
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from ops import prepare_structures as stl
from tests.test_structures import PAGE, PAGE_INFO, PATH, PRODUCT, RAW, TREE, mesh, oid


@pytest.fixture
def verified(store, client, key, monkeypatch):
    terms = b"Test notice\n"
    ref = {**stl.LICENSE, "sha256": stl.sha(terms)}
    monkeypatch.setattr(check, "MECH_LICENSE", ref)
    monkeypatch.setattr(check, "LICENSE_BYTES", len(terms))
    monkeypatch.setattr(stl, "LICENSE", ref)
    entry = stl.review([(PAGE_INFO, RAW)], TREE)[0][0][0]
    entry["sha256"] = stl.sha(mesh())
    count = check.verify_file(mesh(), oid(mesh()), entry["sha256"])
    board = check.Board(stl.SOURCE, entry, check.page_evidence(entry, RAW), count)
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES('licenses','sync')")
        publish(
            db,
            "licenses",
            "terms",
            {"path": ref["path"], "role": "license", "source_rev": stl.MECH},
            stage(store, ref["path"], terms),
        )
        publish(
            db,
            "products-docs",
            "page",
            dict(PRODUCT, path=PAGE, source_rev=stl.DOCS),
            stage(store, PAGE, RAW),
        )
        publish(
            db,
            "design-sources",
            "model",
            dict(entry["metadata"], source=stl.SOURCE, path=PATH, source_rev=stl.MECH),
            stage(store, PATH, mesh()),
        )
    assert run(store, once=True) == {"ready": 2}
    client.headers.update(
        key(
            scopes=["files.read", "text.read"],
            files_collections=["licenses", "design-sources"],
            text_collections=["products-docs"],
        )
    )
    return client, [board]


def test_mesh_delivery(verified):
    report = check.evaluate(*verified)
    assert report["status"] == "PASS" and report["requests"] == 26
    assert report["verified_bytes"] == len(mesh()) and report["triangles"] == 1
    for key in ("three_d", "wrong_format", "wrong_pcb", "source_line"):
        assert report["checks"][key] == {"http": 1, "mcp": 1, "same": 1, "total": 1}


@pytest.mark.parametrize("reason", ["license", "sha", "page", "variant", "body", "version"])
def test_reject_inconsistent_source_or_original(verified, reason, monkeypatch):
    original = check.Run.pair

    def corrupt(self, tool, args):
        pair = original(self, tool, args)
        if tool == "get_original_file" and pair[1]:
            row = pair[1]
            if reason == "license":
                row["license_file"]["sha256"] = "0" * 64
            if reason == "page":
                row["source_citation"]["source_rev"] = stl.MECH
            if reason == "sha":
                row["sha256"] = "0" * 64
            if reason == "variant":
                row["sku"] = "T301"
            if reason == "version":
                row["hardware_version"] = "v7"
        if tool == "read" and pair[0] and reason == "body":
            pair[0]["text"] = "synthetic change"
        return pair

    monkeypatch.setattr(check.Run, "pair", corrupt)
    report = check.evaluate(*verified)
    assert report["status"] == "FAIL" and report["verified_bytes"] == report["passed"] == 0
    assert report["checks"]["original_bytes"]["http"] == int(reason == "body")
    assert not any(
        s in json.dumps(report) for s in [PATH, "T301", PAGE, stl.MECH, "synthetic change", "https://"]
    )


def test_no_live_access_before_both_inputs_are_verified(tmp_path, monkeypatch, capsys):
    invalid = tmp_path / "unapproved.json"
    invalid.write_text("{}")
    monkeypatch.setattr(check, "client", lambda: pytest.fail("must not contact reader"))
    assert (
        check.main(
            [str(invalid), str(invalid), "--docs", str(tmp_path), "--hardware", str(tmp_path), "--live"]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out) == {"status": "ERROR", "error": "input_or_service"}
