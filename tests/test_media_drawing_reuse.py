"""A verified incremental edition must survive the next complete media refresh."""

import pytest
from fastapi import HTTPException

from kb import worker
from ops import drawing_sync, media_bindings, media_bundle, media_sync
from ops.product_media import sha
from tests import test_media_sync as sync
from tests.test_drawing_search import search


def test_exact_approved_drawings_survive_full_sync(store, client, key, admin, monkeypatch, tmp_path):
    first = """# Point
## 原理图
[Point PDF](K961-old.pdf)
![Point](K961-old.png)
"""
    second = """# Point
## 原理图
[Point PDF](new.pdf)
![Point](new.png)
"""
    sku = "K961/K961-V1"
    old = sync.bundle(tmp_path, monkeypatch, first, sku=sku)
    sync.sync_products(store, old)
    sync.pack(old, {"K961-old.pdf": sync.pdf("earlier"), "K961-old.png": sync.png()})
    sync.apply(store, old)
    worker.run(store, once=True)
    new = sync.bundle(tmp_path, monkeypatch, second, sku=sku, rev="2")
    sync.sync_products(store, new)
    sources = {"new.pdf": sync.pdf("new"), "new.png": sync.png(2)}
    batch, _ = sync.pack(new, sources)
    path = batch["entries"][0]["path"]
    mapping = (path, sha(second.encode()))
    monkeypatch.setitem(media_bindings.DRAWING_EDITIONS, mapping, ("K961-V1", "v1.0"))

    # The ordinary, unsigned refresh is not authorization to retain missing links.
    blocked = media_sync.refresh(store, new)
    assert {r["reason"] for r in blocked["blocked"]} == {"review_removed_link"}
    assert not blocked["preview_sha256"]

    def offline(*_):
        with store.connect() as db:
            _, rows, objects, _, _ = media_bundle.load(store, db, new)
        return rows, objects

    monkeypatch.setattr(drawing_sync, "_read", offline)
    params = (store, new / "products", new, [path])
    review = drawing_sync.refresh(*params)
    assert {r["action"] for r in review["changes"]} == {"current", "historical", "text"}
    drawing_sync.refresh(*params, expected=review["preview_sha256"])
    worker.run(store, once=True)
    expected = [*sync.current(store, "schematics"), *sync.current(store, "product-images")]
    assert len(expected) == 4
    for a in expected:
        if a["media"]["legacy"]:
            assert a["sku"] == "K961"
            with store.connect() as db, pytest.raises(HTTPException, match="historical drawing"):
                media_bundle.verify_retired_drawing(store, db, a, {"/zh_CN/core/" + a["filename"]})
        else:
            assert a["sku"] == "K961-V1" and a["hardware_version"] == "v1.0"
    full = sync.apply(store, new)
    assert not full["published"] and full["collections"]["product-images"] == 2
    assert expected == [*sync.current(store, "schematics"), *sync.current(store, "product-images")]
    grant = key(scopes=["files.read"], files_collections=["schematics", "product-images"])
    for q, filename in [
        ("Point 原理图", "new.pdf"),
        ("Point v1.0 原理图", "new.pdf"),
        ("请提供 Point v1.0 的原理图 PDF，注明图纸版本。", "new.pdf"),
        ("K961-V1 原理图", "new.pdf"),
        ("K961 原理图", "K961-old.pdf"),
    ]:
        result = search(client, grant, q)
        assert result["outcome"] == "found", (q, result)
        assert [a["filename"] for a in result["results"]] == [filename], q
        if "注明" in q:
            assert result["results"][0]["version"] == "v1.0"
    assert not search(client, grant, "Point v9.9 原理图")["results"]
    assert not search(client, grant, "请提供 Point v9.9 的原理图 PDF，注明图纸版本。")["results"]
    assert not search(client, grant, "请提供 Point 原理图 PDF，注明图纸版本 v9.9。")["results"]

    # The URL and SKU have not changed. Replacement bytes still require review.
    sync.pack(new, dict(sources, **{"new.png": sync.png(3)}))
    with pytest.raises(HTTPException, match="changed drawing edition"):
        media_sync.refresh(store, new)
