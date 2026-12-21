"""The optional image worker pool must preserve ordered checks and publication gates."""

import threading

import pytest
from fastapi import HTTPException

from ops import media_bundle, media_sync, media_verify
from tests.test_media_sync import (
    CHIP,
    PHOTO,
    bundle,
    object_path,
    pack,
    pdf,
    png,
    products,
    seal,
    sha,
    sync_products,
)


def photos(store, tmp_path, monkeypatch):
    store.migrate()
    text = PHOTO + "![Second](two.png)\n![Third](three.png)\n![Alias](same.png)\n" + CHIP
    folder = bundle(tmp_path, monkeypatch, text)
    sync_products(store, folder)
    bodies = {
        "board.jpg": png(1),
        "two.png": png(2),
        "three.png": png(3),
        "same.png": png(1),
        "Chip7.PDF": pdf("Chip7", restricted=True),
    }
    return folder, bodies


def test_image_worker_preview_reuses_the_serial_approval(store, tmp_path, monkeypatch):
    folder, bodies = photos(store, tmp_path, monkeypatch)
    pack(folder, bodies, locked={"Chip7.PDF"})
    baseline = media_sync.refresh(store, folder)
    expected = baseline["preview_sha256"]
    assert expected and not baseline["blocked"]
    caller = threading.current_thread()
    real_image, real_pdf, read = media_verify.image, media_verify.pdf, media_bundle.Object.read
    verified = []
    gate = threading.Event()

    def verify(raw, row, large):
        assert threading.current_thread() is not caller
        if raw == bodies["board.jpg"]:
            assert gate.wait(5)
        if raw == bodies["two.png"]:
            gate.set()
        verified.append(sha(raw))
        return real_image(raw, row, large)

    def serial_pdf(*args):
        assert threading.current_thread() is caller
        return real_pdf(*args)

    def serial_read(obj):
        assert threading.current_thread() is caller
        return read(obj)

    with monkeypatch.context() as patch:
        patch.setattr(media_verify, "image", verify)
        patch.setattr(media_verify, "pdf", serial_pdf)
        patch.setattr(media_bundle.Object, "read", serial_read)
        assert media_sync.refresh(store, folder, image_workers=2) == baseline
    assert sorted(verified) == sorted(sha(png(n)) for n in (1, 2, 3))
    result = media_sync.refresh(store, folder, image_workers=2, expected=expected)
    assert result["published"] and not result["blocked"]
    again = media_sync.refresh(store, folder, image_workers=2)
    assert again == media_sync.refresh(store, folder)
    assert again["counts"] == {"unchanged": result["published"]}


@pytest.mark.parametrize("issue", ["digest", "corrupt", "inspection", "ordered", "alias"])
def test_image_worker_failures_never_publish(store, tmp_path, monkeypatch, issue):
    folder, bodies = photos(store, tmp_path, monkeypatch)
    locked = {"Chip7.PDF"}
    manifest, receipts = pack(folder, bodies, locked=locked)
    proof = media_sync.refresh(store, folder)["preview_sha256"]
    before = products.counts(store)
    if issue == "digest":
        object_path(folder, sha(bodies["two.png"])).write_bytes(png(3))
    elif issue == "corrupt":
        pack(folder, {**bodies, "two.png": png(2)[:40]}, locked=locked)
    else:
        rows = {r["filename"]: r for r in manifest["entries"]}
        if issue == "ordered":
            rows["board.jpg"]["width"] = 9
            object_path(folder, sha(bodies["three.png"])).write_bytes(png(4))
        elif issue == "alias":
            rows["same.png"]["height"] = 3
        else:
            rows["three.png"]["mime"] = "image/jpeg"
        seal(folder, manifest, receipts)

    def failure(workers):
        with pytest.raises((ValueError, HTTPException)) as exc:
            media_sync.refresh(store, folder, image_workers=workers, expected=proof)
        assert products.counts(store) == before
        return type(exc.value), str(exc.value)

    expected = failure(1)
    assert "Review the current media preview" not in expected[1]
    assert failure(2) == expected


def test_image_worker_limits_and_serial_paths():
    for count in (0, -1, True, 3, 2.0):
        with pytest.raises(HTTPException, match="Invalid image worker"):
            media_bundle.load(None, None, None, image_workers=count)
    assert media_bundle._parallel_image(png(), False)
    assert not media_bundle._parallel_image(png(), True)
    giant_header = png()[:16] + (10000).to_bytes(4, "big") * 2 + png()[24:]
    assert not media_bundle._parallel_image(giant_header, False)
    assert not media_bundle._parallel_image(b"GIF89a...", False)
    assert not media_bundle._parallel_image(b"<html>...", False)
