"""Product page → verified original → unified read under ordinary file grants."""

from kb import catalog, media, worker
from ops.product_media import sha
from tests import test_media_sync as sync
from tests.test_catalog import record
from tests.test_center_api import tool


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


def test_an_accessory_name_cannot_establish_ownership_of_the_device_manual():
    for role in ("dimension", "pinout", "manual", "gallery"):
        row = record(
            "accessory",
            collection=media.PDFS,
            kind="document",
            product="PanelX Keyboard",
            subject="PanelX Keyboard",
            path="X005/PanelX Keyboard.pdf",
            sku="X005",
            role=role,
            media={"grouped": False},
        )
        for assets in ([row], catalog.CatalogView([row])):
            for q in ("PanelX", "Panel", "X00"):
                assert not catalog.select_files(assets, {"q": q, "filters": {"role": role}})["results"]
            assert catalog.select_files(assets, {"q": "PanelX Keyboard", "filters": {"role": role}})[
                "results"
            ] == [row]


def test_whole_member_is_a_constraint_even_when_no_specific_edition_is_indexed():
    def drawing(code, name, *, grouped=False):
        return record(
            name,
            collection=media.PDFS,
            kind="document",
            role="dimension",
            product=name,
            sku=code,
            path=f"{code.replace('/', '-')}/dimension/{name}.pdf",
            media={"grouped": grouped},
            subject=name,
        )

    group = drawing("X128/X128-V2", "Meter", grouped=True)
    other = drawing("X128-SE", "Compact")
    request = {"q": "X128 PDF", "filters": {"role": "dimension"}}
    for rows in [[other], [group, other], [group, dict(other, title="Compare with X128")]]:
        for assets in (rows, catalog.CatalogView(rows)):
            assert catalog.select_files(assets, request)["outcome"] == "not_found"
            assert catalog.select_files(assets, dict(request, q="X128-SE PDF"))["results"] == [rows[-1]]
            assert not catalog.filter_assets(assets, {"sku": "X128"})


def test_page_only_media_requires_current_parent_and_explicit_review(
    store, client, key, tmp_path, monkeypatch
):
    page = """# Point
<PictureViewer>
![Face](front.png)
![Rear](rear.png)
</PictureViewer>
## 尺寸图
[Point 模型尺寸PDF](shape.pdf)
![尺寸图](view.png)
## 原理图
[主板原理图](board.pdf)
"""
    data = {
        "shape.pdf": sync.pdf("dimensions"),
        "view.png": sync.png(),
        "front.png": sync.png(2),
        "rear.png": sync.png(3),
        "board.pdf": sync.pdf("board"),
    }
    auth = publish(store, key, tmp_path, monkeypatch, page, data, "X128/X128-V2")
    q = "X128 的尺寸图 PDF"
    for who in [
        key(scopes=["files.read"], files_collections=[media.PDFS]),
        key(
            scopes=["files.read", "search"],
            files_collections=[media.PDFS],
            search_collections=[media.PRODUCTS],
        ),
    ]:
        denied = search(client, who, q)
        assert denied["outcome"] == "not_found" and "match_scope" not in denied
        assert "X128-V2" not in str(denied)
    client.headers.update(auth)
    for phrase, files in [
        (q, ["shape.pdf"]),
        ("x128-v2 尺寸图", ["shape.pdf", "view.png"]),
        ("X128 产品相册第二张", ["rear.png"]),
        ("X128-V2 首图", ["front.png"]),
    ]:
        result = search(client, auth, phrase)
        assert result == tool(client, "search", q=phrase, retrieval="local")["files"]
        assert result["outcome"] == "ambiguous" and result["match_scope"] == "product_page", (
            phrase,
            result,
        )
        assert result["review_required"] and result["requested_sku"].casefold() in phrase.casefold()
        assert result["resolved_filters"]["sku"] == "X128/X128-V2"
        assert [a["filename"] for a in result["results"]] == files
        for row in result["results"]:
            assert "links" not in row and row["media"]["grouped"]
            assert row["source_citation"]["sha256"] == sha(page.encode())
        listing = search(client, auth, phrase, selection="list")
        assert listing["review_required"] and listing["outcome"] == "found"
        assert [a["filename"] for a in listing["results"]] == files
        for row in listing["results"]:
            assert client.get(row["links"]["original"]).content == data[row["filename"]]
    for phrase in [
        "X128-X 尺寸图",
        "X128-V2.1 尺寸图",
        "X128 v7 尺寸图",
        "X128 原理图",
        "X128 第三张产品照",
        "X128 的尺寸图 JPEG",
        "X128 和 X128-V2 尺寸图",
    ]:
        assert search(client, auth, phrase)["outcome"] == "not_found", phrase
    for extra in [
        {"filters": {"sku": "X128"}},
        {"include_history": True},
        {"evidence_collections": [media.PDFS]},
    ]:
        assert search(client, auth, q, **extra)["outcome"] == "not_found"
    # Source-only leads are invalidated even when the file bytes have not changed.
    newer = sync.bundle(tmp_path, monkeypatch, page + "\nNew note.\n", sku="X128/X128-V2", rev="2")
    sync.sync_products(store, newer)
    assert search(client, auth, q)["outcome"] == "not_found"


def test_manual_images_are_bound_to_the_instruction_section(store, client, key, tmp_path, monkeypatch):
    page = """# Point
## 操作说明
### 使用说明书
![Page 1](usage.png)
## 软件开发
### 通信协议
![Port](port.png)
[Controller AT commands](at.pdf)
"""
    files = {"usage.png": sync.png(), "port.png": sync.png(2), "at.pdf": sync.pdf("AT commands")}
    auth = publish(store, key, tmp_path, monkeypatch, page, files, sku="X128")
    for phrase in ("Point 使用手册图片", "X128 电子说明手册 PNG", "Point 使用说明书"):
        params = {"collections": [media.IMAGES]} if phrase == "Point 使用说明书" else {}
        found = search(client, auth, phrase, **params)
        assert found["outcome"] == "found"
        assert [r["filename"] for r in found["results"]] == ["usage.png"]
        assert found["results"][0]["media"]["context"] == "illustrated_manual"
    protocol = search(client, auth, "Point 用户手册 PDF")
    assert protocol["outcome"] == "ambiguous" and protocol["review_required"]
    assert protocol["match_scope"] == "protocol_section"
    assert "links" not in protocol["results"][0]
    assert protocol["results"][0]["filename"] == "at.pdf"
    exact = search(client, auth, "at.pdf")
    assert exact["outcome"] == "found" and exact["results"][0]["review_required"]
    assert "links" in exact["results"][0]
    restricted = key(scopes=["files.read"], files_collections=[media.PDFS])
    assert search(client, restricted, "Point 用户手册 图片")["outcome"] == "not_found"


def test_comparison_graphic_is_not_a_variant_photo(store, client, key, tmp_path, monkeypatch):
    page = """# Point
## 描述
Point 是一款测试开发板。
![Point](front.png)
## 产品对比
![Other](X128-Lite-02.png)
"""
    files = {"front.png": sync.png(), "X128-Lite-02.png": sync.png(2)}
    auth = publish(store, key, tmp_path, monkeypatch, page, files, sku="X128/X128-V1B")
    for phrase in ("Point 图片", "Point 附图"):
        assert [r["filename"] for r in search(client, auth, phrase)["results"]] == ["front.png"]
    result = search(client, auth, "Point 产品对比图")
    assert result["outcome"] == "found"
    (row,) = result["results"]
    assert row["filename"] == "X128-Lite-02.png"
    assert row["sku"] == "X128/X128-V1B"
    assert row["media"]["context"] == row["match_scope"] == "comparison"
    assert row["review_required"] and row["media"]["grouped"]
    assert not catalog.filter_assets([row], {"sku": "X128"})
    assert search(client, auth, "X128 图片")["outcome"] == "not_found"
    assert search(client, auth, "X128 对比图")["outcome"] == "not_found"
