"""Exercise sibling directory traversal via the normal synthetic HTTP and MCP service."""

import threading
from contextlib import closing

import pytest

from benchmarks import check_media_delivery as media
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_media_delivery import REV, guest, sealed  # noqa: F401


def branches(store, *, paginate=False):
    blob = stage(store, "note.md", b"fixture")
    paths = ["A/start.md", "B/start.md", "A/inner/doc.md", "B/inner/doc.md"]
    if paginate:
        paths.extend(f"A/note-{n}.md" for n in range(101))
    with store.connect() as db, transaction(db):
        for n, path in enumerate(paths):
            values = {"path": path, "source": "fixture", "source_rev": REV}
            publish(db, media.PRODUCTS, f"note-{n}", values, blob, expected=0)


def test_catalog_merges_siblings_in_order_after_all_pages(guest, store, monkeypatch):  # noqa: F811
    branches(store, paginate=True)
    serial = media.Reader(guest.http, guest.pace)
    expected = serial.catalog()
    pair = media.Reader.pair
    later_done = threading.Event()
    visited = []

    def reordered(self, tool, args):
        result = pair(self, tool, args)
        if args["collection"] == media.PRODUCTS:
            path = args["path"]
            if path == "A" and "cursor" not in args:
                assert later_done.wait(5)
            if path == "B":
                later_done.set()
            visited.append(path)
        return result

    monkeypatch.setattr(media.Reader, "pair", reordered)
    with closing(media.Checks(guest, 2)) as checks:
        assert guest.catalog(checks=checks) == expected
    assert visited.count("A") == 2
    assert visited.index("B") < visited.index("A") < visited.index("B/inner")
    assert guest.counts == serial.counts and guest.generation == serial.generation
    assert not guest.context


@pytest.mark.parametrize(
    "fault,label",
    [
        ("changed", "catalog_changed"),
        ("cursor", "invalid_cursor"),
        ("total", "truncated_directory"),
        ("repeated", "duplicate_file"),
        ("collection", "unexpected_collection"),
        ("revision", "stale_revision"),
    ],
)
def test_parallel_directory_rejection(guest, store, monkeypatch, fault, label):  # noqa: F811
    branches(store)
    pair = media.Reader.pair

    def corrupt(self, tool, args):
        result = pair(self, tool, args)
        if fault == "repeated" and args["path"] in ("A", "B"):
            result["results"][0]["doc_id"] = "same-document"
        if args["path"] == "B":
            if fault == "changed":
                result["catalog_generation"] += 1
            if fault == "cursor":
                result["next_cursor"] = "unexpected"
            if fault == "total":
                result["total"] += 1
            if fault == "collection":
                result["results"][0]["collection"] = media.IMAGES
            if fault == "revision":
                result["results"][0]["current_revision"] += 1
        return result

    monkeypatch.setattr(media.Reader, "pair", corrupt)
    with closing(media.Checks(guest, 6)) as checks, pytest.raises(media.Mismatch, match=label):
        guest.catalog(checks=checks)
    assert guest.context == {"directory_sha256": media.digest(media.canonical([media.PRODUCTS, "B"]))}
    assert guest.pace.phase == "catalog/" + media.PRODUCTS
