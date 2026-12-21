"""Drawing roles and narrowed SKUs must come from the cited product page."""

import pytest

from ops.media_bindings import _sku, _type


@pytest.mark.parametrize(
    "label,expected",
    [
        ("Board 主板原理图 PDF", "mainboard"),
        ("Board 原理图 PDF", "mainboard"),
        ("Board ext board schematic", "expansion"),
        ("Board-拓展板部分 原理图 PDF", "expansion"),
        ("Board 扩展板 原理图", "expansion"),
        ("Board 底板原理图 PDF", "accessory"),
        ("Board LED 灯板原理图 PDF", "accessory"),
        ("Board 小板原理图 PDF", "accessory"),
        ("Board MidLayer 原理图 PDF", "accessory"),
        ("Board IMU 原理图 PDF", "accessory"),
        ("Board 底座原理图 PDF", "base"),
        ("Board 总体设计框图", "block_diagram"),
    ],
)
def test_named_board_cannot_answer_for_the_mainboard(label, expected):
    row = {
        "series": "Core",
        "label": label,
        "product": "Board",
        "part": "media",
        "kind": "pdf",
        "role": "schematic",
        "filename": "part.pdf",
    }
    collection, kind, role, subject = _type(row)
    assert (collection, kind, role) == ("schematics", "schematic_pdf", expected)
    if expected in {"accessory", "expansion"}:
        assert subject != row["product"]


@pytest.mark.parametrize(
    "label,filename,expected",
    [
        ("A01 模型尺寸PDF", "a01a.pdf", "A01"),
        ("A01-B：Board 尺寸PDF", "opaque.pdf", "A01-B"),
        ("a01-b 尺寸图", "A01-B_board.pdf", "A01-B"),
        ("A01 和 A01-B 模型尺寸", "opaque.pdf", None),
        ("A01/A01-B 模型尺寸", "opaque.pdf", None),
        ("A01-B 型号尺寸", "A01_board.pdf", None),
        ("A01-B2 型号尺寸", "opaque.pdf", None),
        ("A010 型号尺寸", "opaque.pdf", None),
        ("A01.2 型号尺寸", "opaque.pdf", None),
        ("A02 型号尺寸", "opaque.pdf", None),
        ("尺寸 A01", "opaque.pdf", None),
        ("产品尺寸", "A01-B_board.pdf", "A01-B"),
        ("产品尺寸", "A01-V2_board.pdf", None),
    ],
)
def test_joint_dimension_requires_one_unambiguous_sku(label, filename, expected):
    item = {"role": "dimension", "label": label, "sku": "A01/A01-B", "filename": filename}
    assert _sku(item) == (expected or item["sku"])


def test_component_label_cannot_narrow_a_shared_manual():
    row = {"sku": "A01/A02", "label": "A01 数据手册", "filename": "manual.pdf", "role": "datasheet"}
    assert _sku(row) == row["sku"]
