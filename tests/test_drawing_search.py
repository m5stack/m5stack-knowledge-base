"""Product page → verified original → unified read under ordinary file grants."""

from kb import catalog, media, worker
from ops.product_media import sha
from tests import test_media_sync as sync
from tests.test_catalog import record


def publish(store, key, tmp_path, monkeypatch, page, files, sku="T1"):
    folder = sync.bundle(tmp_path, monkeypatch, page, sku=sku)
    sync.sync_products(store, folder)
    sync.pack(folder, files)
    collections = list(sync.apply(store, folder)["collections"])
    worker.run(store, once=True)
    grants = [c for c in collections if c in {media.IMAGES, media.PDFS, media.DRAWINGS}]
    return key(
        scopes=["files.read", "text.read", "search"],
        files_collections=grants,
        text_collections=[*grants, media.PRODUCTS],
        search_collections=grants,
    )


def search(client, auth, q, **params):
    reply = client.post(
        sync.URL + "/search", headers=auth, json={"q": q, "retrieval": "local", **params}
    )
    return reply.raise_for_status().json()["files"]


def test_gallery_order_and_specific_dimensions(store, client, key, tmp_path, monkeypatch):
    page = """# Point
<PictureViewer>
![Front](z.png)
![Back](a.png)
</PictureViewer>
## 尺寸图
[T1 模型尺寸PDF](opaque.pdf)
[T2：样品 模型尺寸PDF](other.pdf)
![T1 尺寸图](x.png)
![同系列尺寸图](common.png)
"""
    originals = {
        "z.png": sync.png(),
        "a.png": sync.png(2),
        "x.png": sync.png(3),
        "common.png": sync.png(4),
        "opaque.pdf": sync.pdf("drawing A"),
        "other.pdf": sync.pdf("drawing B"),
    }
    auth = publish(store, key, tmp_path, monkeypatch, page, originals, "T1/T2")
    listing = search(client, auth, "列出 Point 产品相册中的原图")
    assert [a["filename"] for a in listing["results"]] == ["z.png", "a.png"]
    for q, expected in [
        ("给我 Point 产品相册里的第一张原图", "z.png"),
        ("下载 Point 的产品首图", "z.png"),
        ("下载 T1 尺寸示意图片", "x.png"),
        ("给我 T2 外形尺寸的 PDF 文件", "other.pdf"),
        ("T1 尺寸图 PDF 原件", "opaque.pdf"),
    ]:
        answer = search(client, auth, q)
        assert answer["outcome"] == "found"
        (row,) = answer["results"]
        assert row["filename"] == expected and row["sha256"] == sha(originals[expected])
        assert row["source_citation"]["sha256"] == sha(page.encode())
        assert client.get(row["links"]["original"], headers=auth).content == originals[expected]
    assert search(client, auth, "Point 尺寸图 PDF 原件")["outcome"] == "ambiguous"
    for q in ["Point 产品相册里的第三张原图", "T3 尺寸图 PDF 原件", "下载 T2 尺寸示意图片"]:
        assert search(client, auth, q)["outcome"] == "not_found", q
    # A joined path is still an address. It cannot independently establish
    # compatibility with every SKU mentioned by the source page.
    grouped = next(i for i in sync.current(store, media.IMAGES) if i["filename"] == "common.png")
    direct = search(client, auth, grouped["path"], mode="files")
    assert [i["asset_id"] for i in direct["results"]] == [grouped["asset_id"]]


def test_electrical_drawing_identifies_the_printed_board(store, client, key, tmp_path, monkeypatch):
    page = """# Point
## 原理图
[Point 主板原理图 PDF](main.pdf)
[Point 拓展板部分 原理图 PDF](ext.pdf)
[Point 底板原理图 PDF](bottom.pdf)
[Point 小板原理图 PDF](aux.pdf)
[Stamp-Example 核心模组 原理图 PDF](module.pdf)
[Point 底座原理图 PDF](dock.pdf)
"""
    originals = {n + ".pdf": sync.pdf(n) for n in ("main", "ext", "bottom", "aux", "module", "dock")}
    auth = publish(store, key, tmp_path, monkeypatch, page, originals)
    for q, expected in [
        ("Point 主板电路图 PDF 文件在哪？", "main.pdf"),
        ("给我 T1 主板的电路图原件", "main.pdf"),
        ("下载 Point 的扩展板原理图 PDF", "ext.pdf"),
        ("T1 ext board schematic", "ext.pdf"),
        ("Point 底板电路图原件", "bottom.pdf"),
        ("下载 Point 的底座原理图 PDF", "dock.pdf"),
        ("下载 Point 的小板原理图 PDF", "aux.pdf"),
        ("Point 主板原理图，不要扩展板", "main.pdf"),
    ]:
        answer = search(client, auth, q)
        assert answer["outcome"] == "found"
        (item,) = answer["results"]
        assert item["filename"] == expected and item["sha256"] == sha(originals[expected])
    for q in ["Point 灯板电路图原件", "T1 扩展板原理图 v9 PDF", "Point 扩展板电路图源文件"]:
        assert search(client, auth, q)["outcome"] == "not_found", q
    rows = sync.current(store, media.DRAWINGS)
    selected, _, _ = media.pdf_candidates(rows, "Point 扩展板原理图第 1 页")
    assert [r["filename"] for r in selected] == ["ext.pdf"]


def test_legacy_filename_does_not_transfer_from_another_product():
    first = record("first", path="first/part.pdf", media={"legacy": True})
    current = record("current", path="current/new.pdf", sku="T042-B", media={"legacy": False})
    shared = record("shared", path="second/part.pdf", product="PanelY", sku="T043", subject="PanelY")
    rows = [first, current, shared]
    for q in ("PanelX 旧版资料，下载 part.pdf 原件", "PanelX 历史版 part.pdf"):
        assert catalog.select_files(rows, {"q": q})["results"] == [first]
    for q in ("PanelY 旧版 part.pdf", "PanelX 旧版 new.pdf", "T042-B 旧版 part.pdf"):
        assert catalog.select_files(rows, {"q": q})["outcome"] == "not_found"
    assert catalog.select_files(rows, {"q": "PanelX 主板电路图 PDF"})["outcome"] == "ambiguous"


def test_shared_caption_cannot_be_turned_into_a_single_sku_by_substring():
    drawing = record(
        "multi",
        path="T042-T043/drawing.pdf",
        sku="T042/T043",
        title="PanelX T042 和 T043",
        media={"grouped": True, "role": "schematic"},
    )
    for q in ("T042 主板电路图 PDF", "T043 主板原理图", "T04 原理图"):
        assert catalog.select_files([drawing], {"q": q})["outcome"] == "not_found"
    assert catalog.select_files([drawing], {"q": "PanelX 主板原理图"})["results"] == [drawing]
