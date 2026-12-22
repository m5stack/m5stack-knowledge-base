"""A snapshot can confirm an existing revision without replacing its bytes or audit identity."""

import hashlib
import json

import pytest
from fastapi import HTTPException

from ops import media_sync
from ops.media_bundle import IMAGES
from tests import test_media_sync as media


def prepare(
    store, tmp_path, monkeypatch, version, *, doc=media.PHOTO, other="# Tool\nChanged.\n", pixel=1
):
    folder = media.bundle(tmp_path, monkeypatch, doc, other, rev=version)
    media.sync_products(store, folder)
    media.pack(folder, {"board.jpg": media.png(pixel)})
    return folder


def old_release(store, tmp_path, monkeypatch):
    first = prepare(store, tmp_path, monkeypatch, "1", other="# Tool\nOld.\n")
    media.apply(store, first)
    return media.current(store, IMAGES)[0]


def test_reuse_binds_reader_identity_and_requires_the_same_approval_mode(
    store, admin, tmp_path, monkeypatch
):
    old = old_release(store, tmp_path, monkeypatch)
    new = prepare(store, tmp_path, monkeypatch, "2")
    default = media_sync.refresh(store, new)
    report = media_sync.refresh(store, new, reuse_unchanged=True)
    assert report["counts"] == {"unchanged": 1} and not report["changes"]
    record = [old[k] for k in ("collection", "doc_id", "asset_id", "revision", "sha256", "source_rev")]
    pin = hashlib.sha256(json.dumps(["2" * 40, [record]], separators=(",", ":")).encode()).hexdigest()
    assert report["retained"] == {"count": 1, "sha256": pin}
    assert default["counts"] == {"metadata": 1}
    for r, mode in [(default, True), (report, False)]:
        with pytest.raises(HTTPException, match="Review the current media preview"):
            media_sync.refresh(store, new, reuse_unchanged=mode, expected=r["preview_sha256"])
    applied = media_sync.refresh(store, new, reuse_unchanged=True, expected=report["preview_sha256"])
    assert applied["published"] == 0 and media.current(store, IMAGES) == [old]
    again = media_sync.refresh(store, new, reuse_unchanged=True)
    assert again["retained"] == report["retained"]
    assert again["coverage"] == report["coverage"]
    assert (
        media_sync.refresh(store, new, reuse_unchanged=True, expected=again["preview_sha256"])[
            "published"
        ]
        == 0
    )


@pytest.mark.parametrize("changed", ["citation", "label", "bytes", "other_text"])
def test_reuse_never_skips_changes(store, admin, tmp_path, monkeypatch, changed):
    old = old_release(store, tmp_path, monkeypatch)
    doc = {
        "citation": "\n" + media.PHOTO,
        "label": media.PHOTO.replace("Face", "Other"),
        "other_text": media.PHOTO + "\nMore.\n",
    }.get(changed, media.PHOTO)
    new = prepare(store, tmp_path, monkeypatch, "2", doc=doc, pixel=2 if changed == "bytes" else 1)
    proposal = media_sync.refresh(store, new, reuse_unchanged=True)
    assert proposal["retained"]["count"] == 0
    assert proposal["counts"] == {"content" if changed == "bytes" else "metadata": 1}
    assert (
        media_sync.refresh(store, new, reuse_unchanged=True, expected=proposal["preview_sha256"])[
            "published"
        ]
        == 1
    )
    (after,) = media.current(store, IMAGES)
    assert after["doc_id"] == old["doc_id"] and after["revision"] == 2
    assert after["source_rev"] == "2" * 40
