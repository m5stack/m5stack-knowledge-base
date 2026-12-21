"""A rejected attachment never reaches an offline parser, even via a cached receipt."""

import json
from pathlib import Path

from ops import media_extract
from ops.media_policy import REJECTED


def pdf(digest):
    return {
        "kind": "pdf",
        "status": "ok",
        "sha256": digest,
        "pages": 1,
        "size_bytes": 20,
        "copyable": True,
        "encrypted": False,
    }


def test_offline_rejection_precedes_source_and_receipt(monkeypatch, tmp_path):
    digest, reason = next(iter(REJECTED.items()))
    row = pdf(digest)
    dest = tmp_path / "output"
    receipt = dest / "receipts" / (digest + ".json")
    receipt.parent.mkdir(parents=True)
    receipt.write_bytes(b"pre-review cached data")
    with monkeypatch.context() as patch:

        def forbidden(*_args, **_kwargs):
            raise AssertionError("rejected documents need no file access")

        patch.setattr(Path, "stat", forbidden)
        patch.setattr(Path, "read_bytes", forbidden)
        patch.setattr(media_extract, "produce", forbidden)
        result = media_extract.process((tmp_path, dest, Path("ocr"), row))
    assert (result["method"], result["reason"]) == ("withheld", reason)
    assert "text_sha256" not in result and "ocr_pages" not in result
    assert receipt.read_bytes() == b"pre-review cached data"
    # Replaced bytes still need real verification and a new receipt.
    assert media_extract.process((tmp_path, dest, None, pdf("1" * 64)))["method"] == "error"


def test_reviewed_exclusions_are_counted_once_per_digest(tmp_path):
    manifest, dest = tmp_path / "manifest.json", tmp_path / "out"
    rows = [pdf(digest) for digest in REJECTED]
    content = {"format": "product-media-v1", "entries": [*rows, rows[0]]}
    manifest.write_bytes(media_extract.serialize(content))
    assert media_extract.run(tmp_path, manifest, dest, workers=1) == 0
    report = json.loads((dest / (media_extract.sha(manifest.read_bytes()) + ".json")).read_bytes())
    assert report["counts"] == {"withheld": len(rows)}
    assert report["ocr_pages"] == report["characters"] == report["passages"] == 0
    assert not (dest / "objects").exists() and not (dest / "receipts").exists()
