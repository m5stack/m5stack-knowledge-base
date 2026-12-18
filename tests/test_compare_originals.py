import json
import subprocess
import sys

import httpx
import pytest

from benchmarks.check_originals import evaluate
from benchmarks.compare_originals import compare, distribution


def write(folder, protocol, **changes):
    folder.mkdir(exist_ok=True)
    row = {
        "collection": "example",
        "input": 1,
        "revision": 1,
        "binding_sha256": "aa" * 32,
        "first_byte_ms": 1.5,
        "elapsed_ms": 4.5,
        "availability": "available",
        "size_bytes": 12,
        "sha256": "bb" * 32,
        **changes,
    }
    second = {**row, "binding_sha256": "dd" * 32, "input": 2}
    reference = {
        "collection": "example",
        "input": 3,
        "revision": 1,
        "availability": "reference_only",
        "binding_sha256": "cc" * 32,
        "elapsed_ms": 0.5,
    }
    report = {
        "protocol": protocol,
        "downloads": 2,
        "references": 1,
        "verified_bytes": 24,
        "rows": [row, second, reference],
    }
    (folder / f"{protocol}-sample.json").write_text(json.dumps(report))


def test_compare_identity_distinguishes_physical_deduplication(tmp_path):
    directories = [tmp_path / "a", tmp_path / "b"]
    for index, folder in enumerate(directories):
        write(folder, "http")
        write(folder, "mcp", first_byte_ms=2.5 + index)
    report = compare(directories, ["sample"])
    result = report["runs"][1]["mcp"]
    assert result["records"] == 3 and result["references"] == 1
    assert result["downloads"] == 2 and result["unique_blobs"] == 1
    assert result["first_byte_ms"]["p99"] == 3.5
    assert distribution(range(1, 101)) == {"p50": 50, "p95": 95, "p99": 99, "p100": 100}
    assert distribution(iter([])) is None
    with pytest.raises(ValueError):
        compare(directories, ["sample", "sample"])


@pytest.mark.parametrize(
    "changes",
    [
        {"binding_sha256": "ff" * 32},
        {"revision": 2},
        {"sha256": "11" * 32},
        {"binding_sha256": "cc" * 32},
        {"size_bytes": 15},
        {"input": 3},
        {"input": True},
        {"revision": False},
        {"revision": 0},
        {"source_binding_sha256": "a" * 63},
        {"binding_sha256": "AB" * 32},
        {"first_byte_ms": -1},
        {"availability": "unavailable"},
        {"availability": "reference_only"},
    ],
)
def test_disagreeing_or_invalid_delivery_reports_are_rejected(tmp_path, changes):
    write(tmp_path, "http")
    write(tmp_path, "mcp", **changes)
    with pytest.raises(ValueError):
        compare([tmp_path], ["sample"])


def independent(folder, *, upgrade=False):
    for protocol in ("http", "mcp"):
        write(folder, protocol)
        path = folder / f"{protocol}-sample.json"
        data = json.loads(path.read_text())
        for i, row in enumerate(data["rows"], 1):
            row["source_binding_sha256"] = f"{i:064x}"
            if upgrade:
                row["binding_sha256"] = f"{i + 10:064x}"
                if i == 2:
                    row["revision"] += 1
        path.write_text(json.dumps(data))


def test_source_comparison_keeps_strict_recovery_separate(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    independent(first)
    independent(second, upgrade=True)
    with pytest.raises(ValueError):
        compare([first, second], ["sample"])
    result = compare([first, second], ["sample"], by_source=True)
    assert result["comparison"] == "sources"
    assert result["revision_differences_from_first"] == [0, 1]
    assert len(result["source_manifest_sha256"]) == 64 and "manifest_sha256" not in result
    assert result["runs"][0]["http"]["unique_blobs"] == 1
    assert result["runs"][0]["mcp"]["records"] == 3
    with pytest.raises(ValueError):
        compare([first], ["sample"], by_source=True)


@pytest.mark.parametrize(
    "case", ["missing", "reference", "changed", "duplicate", "size", "bytes", "revision", "protocol"]
)
def test_source_comparison_never_masks_wrong_bytes_versions_or_disagreement(tmp_path, case):
    first, second = tmp_path / "first", tmp_path / "second"
    independent(first)
    independent(second, upgrade=True)
    for protocol in ("http", "mcp"):
        path = second / f"{protocol}-sample.json"
        report = json.loads(path.read_text())
        row, other, reference = report["rows"]
        if case == "missing":
            del row["source_binding_sha256"]
        if case == "reference":
            reference["source_binding_sha256"] = "de" * 32
        if case == "changed":
            row["source_binding_sha256"] = "de" * 32
        if case == "duplicate":
            row["source_binding_sha256"] = other["source_binding_sha256"]
        if case == "size":
            row["size_bytes"] += 1
            report["verified_bytes"] += 1
        if case == "bytes":
            row["sha256"] = "ef" * 32
        if case == "revision" and protocol == "mcp":
            row["revision"] += 1
        if case == "protocol" and protocol == "http":
            row["binding_sha256"] = "fa" * 32
        path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        compare([first, second], ["sample"], by_source=True)


def test_existing_strict_receipt_and_source_consistency(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    independent(first)
    for protocol in ("http", "mcp"):
        write(second, protocol)
    legacy = compare([second], ["sample"])
    assert compare([second, first], ["sample"])["manifest_sha256"] == legacy["manifest_sha256"]
    with pytest.raises(ValueError):
        compare([first, second], ["sample"], by_source=True)
    independent(second)
    for protocol in ("http", "mcp"):
        path = second / f"{protocol}-sample.json"
        report = json.loads(path.read_text())
        report["rows"][2]["source_binding_sha256"] = "99" * 32
        path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        compare([first, second], ["sample"])


def test_source_receipt_binds_the_path_even_when_the_name_is_unchanged(tmp_path):
    plan = tmp_path / "plan.json"
    item = {
        "collection": "datasheets",
        "source_rev": "snapshot-A",
        "filename": "manual.pdf",
        "path": "component-a/manual.pdf",
        "availability": "reference_only",
        "doc_id": "d_sample",
        "revision": 1,
        "asset_id": "a_sample",
    }

    def probe(path):
        source = {
            "collection": item["collection"],
            "source_rev": item["source_rev"],
            "connector": "references",
            "entries": [{"path": path}],
        }
        plan.write_text(json.dumps({"sources": [source]}))
        body = {"outcome": "found", "results": [item]}
        with httpx.Client(
            base_url="http://localhost",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
        ) as client:
            return evaluate(client, plan)["rows"][0]

    initial = probe(item["path"])
    assert "manual.pdf" not in json.dumps(initial)
    item["path"] = "component-b/manual.pdf"
    with pytest.raises(AssertionError):
        probe("component-a/manual.pdf")
    second = probe(item["path"])
    assert initial["source_binding_sha256"] != second["source_binding_sha256"]
    item["source_rev"] = "snapshot-B"
    assert probe(item["path"])["source_binding_sha256"] != second["source_binding_sha256"]


def test_optimized_python_cannot_silently_skip_download_checks():
    run = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            "from benchmarks.check_originals import evaluate; evaluate(None, None)",
        ],
        check=False,
        capture_output=True,
        timeout=15,
    )
    assert run.returncode and b"requires Python assertions" in run.stderr
