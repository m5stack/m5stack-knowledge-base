"""Synthetic media identifiers and explicit API versus tutorial routing."""

import pytest

from kb import media, uiflow


@pytest.mark.parametrize(
    "q,collection,filters",
    [
        ("Scout7 的系统框图 PDF", media.DRAWINGS, {"role": "block_diagram"}),
        ("Scout7 引脚示意图 PNG", media.IMAGES, {"role": "pinout", "ext": "png"}),
        ("Scout7 产品照片 webp，放进产品手册", media.IMAGES, {"role": "gallery", "ext": "webp"}),
        ("Scout7 原理图的图片", media.IMAGES, {"role": "schematic"}),
        ("Scout7 尺寸图纸 PDF", media.PDFS, {"role": "dimension"}),
        ("Scout7 用户手册", media.PDFS, {"role": "manual"}),
    ],
)
def test_attachment_constraints(q, collection, filters):
    allowed, terms, remaining, _ = media.media_terms(q)
    assert allowed == {collection} and terms == filters
    assert "Scout7" in remaining and "放进" not in remaining


@pytest.mark.parametrize(
    "q",
    [
        "Scout7 的分辨率是否支持照片处理",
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
