"""Synthetic media identifiers and explicit API versus tutorial routing."""

import pytest

from kb import catalog, media, uiflow
from kb.access import Identity, Policy
from kb.mcp import list_tools


def test_agent_search_help_tracks_operation_level_grants():
    def help_for(search, files, text):
        policy = Policy(
            name="reader",
            scopes=["search", "files.read", "text.read"],
            search_collections=search,
            files_collections=files,
            text_collections=text,
        )
        tools = list_tools(None, Identity("reader", 1, policy))
        return next(t["description"] for t in tools if t["name"] == "search")

    assets = [media.UIFLOW, media.IMAGES, media.PROTOCOLS, media.PDFS]
    all_help = help_for(assets, assets, assets)
    for hint in ("uiflow2-docs", "product-protocols", "physical page", "OCR", ".m5f2", "photos"):
        assert hint in all_help
        assert hint not in help_for([media.PRODUCTS], [media.PRODUCTS], [media.PRODUCTS])
    assert "protocol_origin" not in all_help
    assert "protocol_origin" in help_for(assets, assets, [media.PRODUCTS, media.PROTOCOLS])
    mixed = help_for([media.PDFS], [media.PROTOCOLS, media.UIFLOW], [media.MANUALS])
    assert ".m5f2" in mixed and "photos" not in mixed
    assert "physical page" not in mixed and "product-protocols" not in mixed
    assert "uiflow2-docs" not in mixed
    assert help_for(assets, assets, assets) == all_help


def manual(product="Scout7", filename="GW2(A) Serial Reference v1.02.pdf", **kwargs):
    row = {
        "asset_id": product,
        "collection": media.PDFS,
        "source": "product-media",
        "filename": filename,
        "path": product + "/" + filename,
        "product": product,
        "revision": 1,
        "current_revision": 1,
        "kind": "document",
        "role": "manual",
        "availability": "available",
        "media": {"filename": filename},
        "sha256": "d" * 64,
    }
    return row | kwargs


@pytest.mark.parametrize("view", [list, catalog.CatalogView])
@pytest.mark.parametrize(
    "filename", ["GW2(A) Serial Reference v1.02.pdf", "Device_1.4_Test.pdf", "Guide 中英 V5.pdf"]
)
def test_named_pdf_preserves_the_whole_product_request(view, filename):
    first = manual(filename=filename)
    rows = view([first, manual("Scout8", filename), manual("Scout9", "v1.02.pdf")])
    q = f"请给我 Scout7 资料里的 {filename} 原始文件"
    result = catalog.select_files(rows, {"q": q})
    assert result["results"] == [first]
    assert result["resolved_filters"]["product"] == "Scout7"
    for mismatch in (
        q.replace("Scout7", "Scout9"),
        q.replace("Scout7", "Scout7 hardware version 2"),
        q.replace(filename, "bad-" + filename),
        q + " 不存在",
        q.replace(".pdf", ".pdf.bak"),
        q.replace(filename, "wrong/" + filename),
    ):
        assert not catalog.select_files(rows, {"q": mismatch})["results"]


@pytest.mark.parametrize(
    "kwargs,found",
    [
        ({"role": "protocol"}, True),
        ({"collection": media.MANUALS, "role": "component", "kind": "datasheet"}, True),
        ({"source": "upload"}, False),
        ({"collection": media.DRAWINGS}, False),
        ({"role": "dimension"}, False),
        ({"media": {}}, False),
        ({"availability": "reference_only"}, False),
        ({"sha256": "a" * 64}, False),
        ({"version": "2"}, False),
        ({"locale": "en"}, False),
        ({"hardware_version": "A"}, False),
    ],
)
def test_byte_identical_download_retains_proofs_and_never_guesses_editions(kwargs, found):
    rows = [manual(), manual("Scout8", **kwargs)]
    q = "下载 " + rows[0]["filename"] + " 原件"
    result = {
        "results": rows,
        "outcome": "ambiguous",
        "resolved_filters": {"filename": rows[0]["filename"]},
    }
    joint = dict(result)
    media.same_original(joint, rows, "Scout7 和 Scout8 " + q)
    assert joint["outcome"] == "ambiguous"
    media.same_original(result, rows, q)
    assert (result["outcome"] == "found") == found
    assert result["results"] == rows
    assert result.get("distinct_originals") == (1 if found else None)


def test_named_manual_is_primary_and_component_evidence_remains_addressable():
    direct = manual()
    part = manual("Scout8", collection=media.MANUALS, kind="datasheet", role="component")
    rows = [part, direct]
    result = {
        "results": rows.copy(),
        "outcome": "ambiguous",
        "resolved_filters": {"filename": direct["filename"]},
    }
    media.same_original(result, rows, direct["filename"])
    assert result["results"] == [direct, part]
    assert result["outcome"] == "found"


@pytest.mark.parametrize(
    "q,collection,filters",
    [
        ("Scout7 的系统框图 PDF", media.DRAWINGS, {"role": "block_diagram"}),
        ("Scout7 引脚示意图 PNG", media.IMAGES, {"role": "pinout", "ext": "png"}),
        ("Scout7 产品照片 webp，放进产品手册", media.IMAGES, {"role": "gallery", "ext": "webp"}),
        ("Scout7 原理图的图片", media.IMAGES, {"role": "schematic"}),
        ("Scout7 尺寸图纸 PDF", media.PDFS, {"role": "dimension"}),
        ("Scout7 用户手册 PDF", media.PDFS, {"role": "manual"}),
        ("Scout7 使用说明书 图片", media.IMAGES, {"role": "manual"}),
        ("Scout7 产品对比图", media.IMAGES, {"role": "illustration"}),
    ],
)
def test_attachment_constraints(q, collection, filters):
    allowed, terms, remaining, _ = media.media_terms(q)
    assert allowed == {collection} and terms == filters
    assert "Scout7" in remaining and "放进" not in remaining


def test_unspecified_handbook_includes_only_identified_manual_images():
    q = "Scout7 用户手册"
    where, terms, remaining, _ = media.media_terms(q)
    assert where == {media.IMAGES, media.PDFS} and terms == {"role": "manual"}
    assert "Scout7" in remaining
    rows = [
        {"collection": media.IMAGES, "media": {"context": context}}
        for context in ("comparison", "protocol_section", None, "illustrated_manual")
    ]
    rows.append({"collection": media.PDFS})
    assert media.matching_attachments(rows, where, q) == rows[-2:]


@pytest.mark.parametrize(
    "q",
    [
        "Scout7 的分辨率是否支持照片处理",
        "Scout7 图像传感器",
        "Scout7 的最大图像输出尺寸是什么？",
        "Scout7 的摄像头固件默认输出图像是什么？",
        "Scout7 是怎么显示图片的",
        "UIFlow2 如何运行示例程序",
        "Scout7 照片在 PDF 的哪一页",
    ],
)
def test_prose_and_page_questions_are_not_download_requests(q):
    assert media.media_terms(q) is None


def test_camera_gallery_order_and_missing_ordinal():
    rows = [
        {"collection": media.IMAGES, "product": "Scout7", "role": "gallery", "evidence_line": i}
        for i in (15, 2, 10)
    ]
    result = {"results": rows[:], "outcome": "found"}
    media.order_attachments(result, "Scout7 第二张实物图")
    assert result["results"] == [rows[2]]
    media.order_attachments(result, "Scout7 第四张实物图")
    assert result["outcome"] == "not_found" and not result["results"]


def test_only_labeled_block_diagrams_survive():
    rows = [
        {"collection": media.IMAGES, "filename": s}
        for s in ("A_BLOCK_DIAGRAM_001.png", "A_mainboard_001.png")
    ]
    assert media.matching_attachments(rows, {media.IMAGES}, "Scout7 硬件框图") == [rows[0]]


def test_unspecified_drawing_requires_clarification_between_types():
    rows = [
        {"collection": media.DRAWINGS, "role": "mainboard"},
        {"collection": media.PDFS, "role": "dimension"},
        {"collection": media.PDFS, "role": "manual"},
    ]
    q = "Scout7 图纸在哪？"
    where, _, text, many = media.media_terms(q)
    assert "图纸" not in text and not many
    assert media.matching_attachments(rows, where, q) == rows[:2]
    assert media.media_terms("Scout7 机械图纸") is None


def test_api_argument_and_numeric_example_intent():
    assert uiflow.explicit("UIFlow2 M5.Display.drawString() 需要传什么参数？")
    assert not uiflow.explicit("文档中心的 UIFlow2 教程如何安装并运行 M5.Display.drawString() 示例？")
    literal = uiflow.numeric_example("UIFlow2 显示器 Display.setRotation(3) 的示例")
    assert literal.search("M5.Display.setRotation( 3 )")
    assert not literal.search("M5.Display.setRotation(30)")
    assert not literal.search("M5.Display.unsetRotation(3)")
    assert uiflow.numeric_example("Display.a(3) 或 Display.b(1)") is None


def test_attachment_views_retain_the_authorized_scope_and_stable_row_order():
    images = [
        manual(f"P{i}", f"p{i}.png", collection=media.IMAGES, media={"context": context}, sku=f"T{i}")
        for i, context in enumerate([None, "comparison", "illustrated_manual", "protocol_section"])
    ]
    images.append(dict(images[2], asset_id="old", product="Retired", deleted=True))
    docs = [manual("Device")]
    group = catalog.CatalogView(images)
    mixed = catalog.CatalogView.combine([group, catalog.CatalogView(docs)])
    for scope, view in [
        ("ordinary", mixed),
        ("comparison", mixed),
        ("handbook", group),
        ("handbook", mixed),
        ("ordinary", group),
    ]:
        selected = catalog.attachment_scope(view, scope)
        assert selected is catalog.attachment_scope(view, scope)
        assert list(selected) == catalog.attachment_scope(list(view), scope)
        assert not selected.named(["Retired"])
        assert selected.named(["Device"]) == (docs if view is mixed and scope != "comparison" else [])
    assert catalog.attachment_scope(group, "handbook").named(["P1"]) == []
    assert catalog.attachment_scope(group, "comparison").named(["P1"]) == [images[1]]
