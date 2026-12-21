"""The full product snapshot advances both owners, even when one owns zero pages."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kb import files, worker
from kb.db import Store, canonical, digest
from kb.importer import Source, sync
from ops import media_sync, product_sync
from tests import test_media_sync as media
from tests import test_product_sync as products


def catalog(tmp_path, monkeypatch, rows, rev=1, parent=None):
    top = tmp_path / str(rev)
    payload = {products.path(r): media.PHOTO.encode() for r in rows}
    products.make(
        top, monkeypatch, rows, rev=str(rev), parents=[str(parent)] if parent else [], extra=payload
    ).rename(top / "products")
    return top


def heads(store):
    with store.connect() as db:
        return product_sync._heads(db)


def publish(store, folder):
    review = products.apply(store, folder / "products")
    expected = review["published"]
    assert worker.run(store, once=True) == ({"ready": expected} if expected else {})
    return review


@pytest.mark.parametrize("member", [0, 1])
def test_one_owner_complete_snapshot_and_pure_advancement(tmp_path, monkeypatch, member):
    store = Store(tmp_path / "db")
    store.migrate()
    active = product_sync.SOURCES[member]
    empty = product_sync.SOURCES[1 - member]
    for rev in (1, 2):
        folder = catalog(tmp_path, monkeypatch, [products.BASE[member]], rev, rev - 1 or None)
        media.pack(folder, {"board.jpg": media.png()})
        with pytest.raises(HTTPException, match="Synchronize the product snapshot first"):
            media_sync.refresh(store, folder)
        report = publish(store, folder)
        assert report["published"] == int(rev == 1)
        current = heads(store)
        assert set(current) == set(product_sync.SOURCES)
        assert {h["source_rev"] for h in current.values()} == {str(rev) * 40}
        assert current[empty]["count"] == 0 and current[empty]["coverage"] == digest(canonical([]))
        assert report["source_counts"] == {empty: 0, active: 1}
        media.apply(store, folder)
        assert not publish(store, folder)["published"]
        assert heads(store) == current
    stale = catalog(tmp_path, monkeypatch, [products.BASE[member]], 3, 1)
    review = product_sync.refresh(store, stale / "products")
    assert not review["preview_sha256"] and len(review["blocked"]) == 2


def test_historical_one_head_is_repaired_without_rewriting_product(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.migrate()
    product = products.BASE[0]
    folder = catalog(tmp_path, monkeypatch, [product])
    source = Source(
        source=product_sync.SOURCES[0],
        collection="products-docs",
        source_rev="1" * 40,
        root="pages",
        entries=[
            {
                "path": products.path(product),
                "metadata": {
                    "product": product["name"],
                    "series": product["series"],
                    "sku": product["sku"],
                    "locale": "zh_CN",
                    "role": "guide",
                },
            }
        ],
    )
    sync(store, source, folder / "products")
    worker.run(store, once=True)
    old = heads(store)
    assert set(old) == {source.source}
    media.pack(folder, {"board.jpg": media.png()})
    with pytest.raises(HTTPException, match="Synchronize the product snapshot first"):
        media_sync.refresh(store, folder)
    before = products.rows(store)
    assert publish(store, folder)["published"] == 0
    assert products.rows(store) == before
    assert heads(store)[source.source] == old[source.source]
    assert heads(store)[product_sync.SOURCES[1]]["count"] == 0
    assert media.apply(store, folder)["published"] == 1


def test_last_product_requires_actual_withdrawal_and_cannot_be_restored(tmp_path, monkeypatch):
    store = Store(tmp_path / "db")
    store.migrate()
    original = catalog(tmp_path, monkeypatch, products.BASE)
    publish(store, original)
    before = heads(store)
    folder = catalog(tmp_path, monkeypatch, products.BASE[:1], 2, 1)
    missing = product_sync.refresh(store, folder / "products")
    assert not missing["preview_sha256"]
    assert missing["blocked"][0]["reason"] == "absent_from_public_snapshot"
    assert heads(store) == before

    # Exercise the actual conditional withdrawal on a synthetic operator.
    routes = []
    files.register_files(SimpleNamespace(include_router=lambda r: routes.extend(r.routes)), store)
    delete = next(r.endpoint for r in routes if r.name == "delete")
    actor = SimpleNamespace(id="fixture", require=lambda scope: None, recheck=lambda db: None)
    request = SimpleNamespace(state=SimpleNamespace(identity=actor))
    old = products.rows(store)[products.path(products.BASE[1])]
    delete(request, old["doc_id"], if_match='"1"')
    assert publish(store, folder)["published"] == 0
    current = heads(store)
    assert current[product_sync.SOURCES[1]]["count"] == 0
    media.pack(folder, {"board.jpg": media.png()})
    assert media.apply(store, folder)["published"] == 1

    restored = catalog(tmp_path, monkeypatch, products.BASE, 3, 2)
    preview = product_sync.refresh(store, restored / "products")
    assert preview["blocked"][0]["reason"] == "withdrawn" and not preview["preview_sha256"]
    assert heads(store) == current


def test_zero_entries_are_still_invalid(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        catalog(tmp_path, monkeypatch, [])
