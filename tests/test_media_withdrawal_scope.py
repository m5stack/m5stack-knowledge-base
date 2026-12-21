"""A product page still owns the same manual when direct/shared grouping changes."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kb import files, worker
from kb.access import Identity, Policy
from kb.db import Store, transaction
from kb.originals import lookup, publish
from ops import media_sync
from tests import test_media_sync as media
from tests import test_product_sync as products

EMPTY = "# Device\nSee the quick guide.\n"


def operator_withdraw(store, item):
    # The authorization boundary is synthetic. Run the real conditional transaction.
    class Operator:
        id = "local-review"

        def require(self, scope):
            assert scope == "admin.write"

        def recheck(self, db):
            assert db.in_transaction

    routes = []
    files.register_files(SimpleNamespace(include_router=lambda r: routes.extend(r.routes)), store)
    delete = next(r.endpoint for r in routes if r.name == "delete")
    req = SimpleNamespace(state=SimpleNamespace(identity=Operator()))
    assert delete(req, item["doc_id"], if_match=f'"{item["revision"]}"') == {"status": "deleted"}


def reader():
    return Identity(
        "reader",
        1,
        Policy(
            name="reader",
            scopes=["files.read", "text.read"],
            files_collections=["datasheets"],
            text_collections=["datasheets", "products-docs"],
        ),
    )


def previous(store, folder):
    copies = []
    for version in (1, 2):
        raw = media.pdf(f"Chip7 v{version}")
        media.pack(folder, {"Chip7.PDF": raw})
        media.apply(store, folder)
        assert worker.run(store, once=True) == {"ready": 1}
        (current,) = media.current(store, "datasheets")
        copies.append(current)
    return copies, raw


@pytest.mark.parametrize(
    ("a", "b"), [(EMPTY, media.CHIP), (media.CHIP, EMPTY)], ids=["to_shared", "to_direct"]
)
@pytest.mark.parametrize("change", ["same", "new_bytes", "new_name", "old_revision"])
def test_withdrawn_manual_stays_closed_across_grouping(tmp_path, monkeypatch, a, b, change):
    store = Store(tmp_path / "db")
    store.migrate()
    old = media.bundle(tmp_path, monkeypatch, media.CHIP, a)
    media.sync_products(store, old)
    history, raw = previous(store, old)
    operator_withdraw(store, history[-1])
    if change == "old_revision":
        raw = media.blob_path(store, history[0]["sha256"]).read_bytes()
    name = "edition.PDF" if change in {"old_revision", "new_name"} else "Chip7.PDF"
    next_link = media.CHIP.replace("Chip7.PDF", name)
    folder = media.bundle(
        tmp_path, monkeypatch, next_link, next_link if b == media.CHIP else b, rev="2"
    )
    media.sync_products(store, folder)
    media.pack(folder, {name: media.pdf("v3") if change == "new_bytes" else raw})
    preview = media_sync.refresh(store, folder)
    assert preview["preview_sha256"] is None
    assert [e["reason"] for e in preview["blocked"]] == ["review_withdrawn_source"]
    with pytest.raises(HTTPException):
        media_sync.refresh(store, folder, expected="stale")
    assert not media.current(store, "datasheets")
    with store.connect() as db:
        for item in history:
            assert lookup(db, item["asset_id"]) is None
            with pytest.raises(HTTPException) as closed:
                files.authorize_asset(store, db, reader(), item["asset_id"])
            assert closed.value.status_code == 404


def test_retired_pilot_reference_has_only_the_source_and_file_name(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.migrate()
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP, media.CHIP)
    media.sync_products(store, folder)
    record = {
        "path": "retired/Chip7.PDF",
        "source": "pilot-manuals",
        "source_rev": "1" * 40,
        "kind": "datasheet",
        "role": "component",
        "product": "Point",
        "sku": "T1",
        "subject": "Chip7",
        "evidence_path": products.path(products.BASE[0]),
        "evidence_line": 2,
    }
    with store.connect() as db, transaction(db):
        legacy = publish(db, "datasheets", "src-old", record, None, expected=0)
    operator_withdraw(store, legacy)
    media.pack(folder, {"Chip7.PDF": media.pdf("Chip7")})
    p = media_sync.refresh(store, folder)
    assert not p["preview_sha256"] and p["blocked"][0]["reason"] == "review_withdrawn_source"


def test_distinct_page_is_not_globally_withdrawn_by_url_or_bytes(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.migrate()
    f = media.bundle(tmp_path, monkeypatch, media.CHIP, EMPTY)
    media.sync_products(store, f)
    history, raw = previous(store, f)
    operator_withdraw(store, history[-1])
    new = media.bundle(tmp_path, monkeypatch, EMPTY, media.CHIP, rev="2")
    media.sync_products(store, new)
    media.pack(new, {"Chip7.PDF": raw})
    media.apply(store, new)
    (item,) = media.current(store, "datasheets")
    assert item["doc_id"] != history[-1]["doc_id"] and item["sku"] == "U1"
    with store.connect() as db:
        for old in history:
            assert lookup(db, old["asset_id"]) is None


def test_retiring_only_a_product_prunes_current_and_historical_citations(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.migrate()
    folder = media.bundle(tmp_path, monkeypatch, media.CHIP, media.CHIP)
    media.sync_products(store, folder)
    history, _ = previous(store, folder)
    host = products.rows(store)[products.path(products.BASE[0])]
    operator_withdraw(store, {"doc_id": host["doc_id"], "revision": host["current_revision"]})
    with store.connect() as db:
        for old in history:
            current = files.authorize_asset(store, db, reader(), old["asset_id"])
            # A manual is a separately granted original. Its removed parent
            # must not produce evidence or select a sibling under a SKU filter.
            item = files.project(store, db, reader(), current, filters={"sku": "T1"})
            assert item["source_unavailable"] and "links" in item
            assert not ({"source_citation", "source_citations", "product_sources"} & item.keys())
            neutral = files.project(store, db, reader(), current)
            assert [s["sku"] for s in neutral["source_citations"]] == ["U1"]
            assert "source_citation" not in neutral
