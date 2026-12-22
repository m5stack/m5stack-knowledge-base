"""Read complete basenames from the requested product through the common search entry."""

from kb import media
from kb.app import create_app
from tests import test_media_sync as fixtures
from tests.test_lan import HOST, session
from tests.test_unified import ask


def test_explicit_filename_and_named_page_remain_one_request(store, key, tmp_path, monkeypatch):
    left = fixtures.PHOTO + fixtures.CHIP
    right = fixtures.PHOTO.replace("Point", "Tool") + fixtures.CHIP
    directory = fixtures.bundle(tmp_path, monkeypatch, left, right)
    fixtures.sync_products(store, directory)
    image = fixtures.png()
    pdf = fixtures.pdf("Chip7")
    fixtures.pack(directory, {"board.jpg": image, "Chip7.PDF": pdf})
    fixtures.apply(store, directory)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{media.PRODUCTS},{media.MANUALS},{media.IMAGES}")
    files = key(scopes=["files.read"], files_collections=[media.IMAGES])
    with session(create_app(store)) as http:
        for name, sku, source in [("Point", "T1", left), ("Tool", "U1", right)]:
            for filename, content in [("Chip7.PDF", pdf), ("board.png", image)]:
                for q in (
                    f"给我 {name} 产品页上的 {filename} 原件",
                    f"Download {filename} from the {name} product page.",
                    f"{name} の製品ページにある {filename} をください。",
                ):
                    result = ask(http, q=q, retrieval="local")["files"]
                    assert result["outcome"] == "found"
                    [item] = result["results"]
                    assert result["resolved_filters"]["product"] == name
                    assert item["source_citation"]["sha256"] == fixtures.sha(source.encode())
                    assert http.get(item["links"]["original"]).content == content
                    [verified] = ask(http, q=q, filters={"sku": sku})["files"]["results"]
                    assert verified["asset_id"] == item["asset_id"]
                    for arg in [
                        {"filters": {"sku": "T1" if name == "Tool" else "U1"}},
                        {"filters": {"filename": "missing.png"}},
                        {"evidence_collections": [media.IMAGES]},
                    ]:
                        assert not ask(http, q=q, **arg)["files"]["results"]
                    assert not ask(http, q=q.replace(name, name + " Plus"))["files"]["results"]
        http.headers.update(files)
        q = "给我 Point 产品页上的 board.png 原件"
        [item] = ask(http, q=q, mode="files")["files"]["results"]
        assert http.get(item["links"]["original"]).content == image
        assert not {"source_citation", "source_citations", "evidence_line", "evidence_path"} & set(item)
        for changed in (q.replace("board.png", "Chip7.PDF"), q.replace("Point", "Point Plus")):
            assert not ask(http, q=changed, mode="files")["files"]["results"]
