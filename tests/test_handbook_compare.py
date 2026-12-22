"""Screen current product sheets without granting or changing any binding."""

import json

import pytest
from pypdf.constants import UserAccessPermissions

from kb.handbook_source import FORMAT, digest
from ops import handbook_compare as scan
from tests.test_manual_identity import export


def inputs(base, originals, catalog):
    source, objects = base / "source", base / "catalog"
    (source / "blobs").mkdir(parents=True)
    objects.mkdir()
    rows = []
    for i, data in enumerate(originals):
        sha = digest(data)
        rows.append(
            {
                "key": f"manual-{i:024x}",
                "page_key": f"chip-{i:024x}",
                "status": "ready",
                "sha256": sha,
                "bytes": len(data),
                "pages": 1,
            }
        )
        (source / "blobs" / sha).write_bytes(data)
    snapshot = json.dumps({"manuals": rows, "format": FORMAT}).encode()
    (source / "handbook.json").write_bytes(snapshot)
    for data in catalog:
        h = digest(data)
        (objects / h[:2]).mkdir(exist_ok=True)
        (objects / h[:2] / h).write_bytes(data)
    inventory = base / "inventory.json"
    inventory.write_text(json.dumps([digest(d) for d in catalog]))
    return {
        "folder": source,
        "acquisition": digest(snapshot),
        "objects": [objects],
        "inventory": inventory,
    }


def test_screen_flags_duplicate_owners_and_other_exports_without_approving_them(tmp_path, monkeypatch):
    first = export()
    second = export(producer="other")
    marked = export(mark=True)
    revision = export(pages=("Sensor 10A version 2.0",))
    args = inputs(tmp_path, [first, first, marked], [first, second, revision])
    out = tmp_path / "check"
    result = scan.screen(output=out, **args)
    assert result["reused"] == 0
    assert result["counts"] == {
        "external": 3,
        "incoming": 2,
        "source_references": 3,
        "compared": 4,
        "pages": 4,
        "existing_bytes": 1,
        "shared_bytes": 1,
        "candidate_groups": 2,
        "unavailable_signals": 0,
        "repeated_xref_tail": 0,
    }
    data = (out / "review.json").read_bytes()
    assert digest(data) == result["review_sha256"]
    assert b"Sensor" not in data and b"action" not in data
    review = json.loads(data)
    assert review["existing_bytes"] == [digest(first)]
    assert len(review["shared_bytes"][digest(first)]) == 2
    matches = {r["field"]: set(r["digests"]) for r in review["candidates"]}
    assert matches["pixels_sha256"] == {digest(first), digest(second)}
    assert matches["text_sha256"] == {digest(first), digest(second), digest(marked)}
    for path in out.iterdir():
        assert not path.stat().st_mode & 0o077
    cache = out / "receipts.json"
    args.update(objects=[], receipts=cache, receipts_sha256=result["receipts_sha256"])
    monkeypatch.setattr(scan.identity, "fingerprint", lambda *a, **kw: pytest.fail("already pinned"))
    repeat = scan.screen(output=tmp_path / "again", **args)
    assert repeat == dict(result, reused=4)
    with pytest.raises(ValueError, match="output_exists"):
        scan.screen(output=out, **args)
    cache.write_bytes(cache.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Changed input"):
        scan.screen(output=tmp_path / "stale", **args)
    # Even a valid cache cannot substitute for reading the incoming bytes.
    (args["folder"] / "blobs" / digest(first)).write_bytes(second)
    with pytest.raises(ValueError, match="Changed input"):
        scan.screen(output=tmp_path / "replaced", **args)


def test_cache_does_not_restore_withdrawn_sources_or_hide_changed_digest(tmp_path):
    first, incoming, next_version = export(), export(producer="B"), export(producer="C")
    out = tmp_path / "first"
    old = inputs(tmp_path / "a", [incoming], [first])
    made = scan.screen(output=out, **old)
    latest = inputs(tmp_path / "b", [incoming], [next_version])
    latest.update(receipts=out / "receipts.json", receipts_sha256=made["receipts_sha256"])
    new = tmp_path / "next"
    with pytest.raises(ValueError, match="Missing approved"):
        scan.screen(output=new, **{**latest, "objects": []})
    assert not new.exists()
    result = scan.screen(output=new, **latest)
    assert result["reused"] == 1
    assert set(json.loads((new / "receipts.json").read_bytes())) == {
        digest(incoming),
        digest(next_version),
    }


def test_restricted_manual_does_not_create_a_false_text_match(tmp_path):
    flags = UserAccessPermissions.PRINT
    args = inputs(tmp_path, [export(permissions=flags)], [export(permissions=flags, producer="B")])
    result = scan.screen(output=tmp_path / "out", **args)
    report = json.loads((tmp_path / "out/review.json").read_bytes())
    assert result["counts"]["unavailable_signals"] == 2
    assert [row["field"] for row in report["candidates"]] == ["pixels_sha256"]


@pytest.mark.parametrize("fault", ["symlink", "digest", "incomplete", "secret", "pin", "pair"])
def test_comparison_failure_is_private_and_leaves_no_output(tmp_path, capsys, fault):
    old = export()
    args = inputs(tmp_path, [], [old])
    path = args["objects"][0] / digest(old)[:2] / digest(old)
    out = tmp_path / "output"
    extra = []
    if fault == "symlink":
        elsewhere = path.rename(tmp_path / "outside")
        path.symlink_to(elsewhere)
    elif fault == "digest":
        path.write_bytes(export(producer="another"))
    elif fault == "incomplete":
        path.unlink()
    elif fault == "secret":
        args["inventory"].write_text('["private-record.pdf"]')
    elif fault == "pin":
        args["acquisition"] = "b" * 64
    else:
        extra = ["--receipts", str(tmp_path)]
    with pytest.raises(SystemExit) as raised:
        scan.main(
            [
                str(args["folder"]),
                str(out),
                "--acquisition",
                args["acquisition"],
                "--inventory",
                str(args["inventory"]),
                "--objects",
                str(args["objects"][0]),
                *extra,
            ]
        )
    assert raised.value.code == 1 and not out.exists()
    error = capsys.readouterr().err
    assert "manual_comparison" in error and str(tmp_path) not in error and "private-record" not in error
