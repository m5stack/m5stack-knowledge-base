import json

import pytest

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
