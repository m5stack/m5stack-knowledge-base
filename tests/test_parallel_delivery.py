"""Bounded delivery checks must preserve the serial receipt and surface page failures."""

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from benchmarks import check_media_delivery as media
from benchmarks import check_pdf_previews as previews
from kb.app import create_app
from tests.test_lan import HOST, session
from tests.test_media_delivery import guest, sealed  # noqa: F401
from tests.test_pdf_previews import bundle, prepared  # noqa: F401


def compare(http, run):
    def receipt(workers):
        requests = []
        reader = media.Reader(http, media.Pace(65))

        def record(request):
            requests.append((reader.pace.phase, request.method, request.url.raw_path, request.content))

        http.event_hooks["request"].append(record)
        try:
            run(reader, workers)
        finally:
            http.event_hooks["request"].remove(record)
        assert not reader.context and reader.generation is not None
        return dict(reader.counts), reader.generation, reader.pace.phase, Counter(requests)

    assert receipt(1) == receipt(6)


@pytest.mark.parametrize("mode", ["sample", "unique", "all"])
def test_media_receipt(sealed, guest, mode, monkeypatch):  # noqa: F811
    inputs = media.Bundle(sealed)
    monkeypatch.setattr(media, "CHUNK", 7)
    compare(
        guest.http,
        lambda reader, w: media.run(reader, inputs, originals="all", pdf_pages=mode, workers=w),
    )


def test_failed_text_page_preserves_context(sealed, guest, monkeypatch):  # noqa: F811
    pair = media.Reader.pair

    def damaged(self, tool, args):
        result = pair(self, tool, args)
        if tool == "read" and args.get("page") == 3:
            result["text"] += "!"
        return result

    monkeypatch.setattr(media.Reader, "pair", damaged)
    with pytest.raises(media.Mismatch, match="text_mismatch"):
        media.run(guest, media.Bundle(sealed), pdf_pages="all", workers=6)
    assert guest.context["page"] == 3 and "binding_sha256" in guest.context
    assert guest.pace.phase == "pdf_pages/datasheets"


def test_frame_receipt_and_failure(prepared, monkeypatch):  # noqa: F811
    store = prepared[0]
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "datasheets")
    monkeypatch.setattr(media, "COLLECTIONS", ("datasheets",))
    monkeypatch.setattr(previews, "PDFS", "datasheets")
    path = store.pdf_previews.root / "previews.json"
    docs = previews.index(path, media.digest(path.read_bytes()))
    with session(create_app(store)) as http:
        compare(http, lambda reader, w: previews.verify(reader, docs, workers=w))
        next(iter(docs.values()))["pages"][1]["sha256"] = "0" * 64
        reader = media.Reader(http, media.Pace(45))
        with pytest.raises(media.Mismatch, match="wrong_header_x-page-sha256"):
            previews.verify(reader, docs, workers=6)
        assert reader.context["page"] == 2 and "asset_hash" in reader.context
        assert reader.counts["frames"] == 1 and reader.pace.phase == "pdf_preview"


def test_one_start_budget_for_all_workers(monkeypatch):
    now = 0.0

    def advance(delay):
        nonlocal now
        time.sleep(0.0001)
        now += delay

    monkeypatch.setattr(media, "time", SimpleNamespace(monotonic=lambda: now, sleep=advance))
    pace = media.Pace(64)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(pace, range(129)))
    assert pace.requests == 129 and now == 2.0


@pytest.mark.parametrize("workers", [0, 7, True])
def test_worker_limit_before_catalog_access(workers):
    with pytest.raises(media.Mismatch, match="invalid_workers"):
        media.run(None, None, workers=workers)
    with pytest.raises(media.Mismatch, match="invalid_workers"):
        previews.verify(None, None, workers=workers)
