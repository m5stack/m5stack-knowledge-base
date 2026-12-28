"""Link-level classification on synthetic pages, before any merging or fetching."""

import pytest

from ops import product_media as media
from ops.schematic_source import drawings
from tests.test_product_media import REV, ROOT, bundle, product


@pytest.mark.parametrize(
    ("label", "filename"),
    [
        ("Datasheet-TCS3472", "TCS3472_en.pdf"),
        ("MAX98357A", "U055-B_MAX98357.pdf"),
        ("TCA9554 Datasheet", "tca9554.pdf"),
    ],
)
def test_original_headings_survive_adjacent_link_groups(label, filename):
    text = (
        f"## 数据手册\n- [{label}]({ROOT}{filename})\n"
        f"## 原理图\n- [下载]({ROOT}board.pdf)\n"
        f"![页图]({ROOT}page-02.png)\n"
    )
    rows = list(media.extract(product("Bench", text, "U100"), REV, text))
    assert [(r["line"], r["kind"], r["role"]) for r in rows] == [
        (2, "pdf", "datasheet"),
        (4, "pdf", "schematic"),
        (5, "image", "schematic"),
    ]
    assert rows[0]["label"] == label and rows[0]["filename"] == filename
    assert all(r["status"] == "pending" for r in rows)


@pytest.mark.parametrize("heading", ["数据手册 & 原理图", "Schematics / Data Sheets"])
def test_mixed_section_requires_unambiguous_evidence_per_link(heading):
    text = (
        f"## {heading}\n"
        f"[TCA9554 Datasheet]({ROOT}part.pdf) [主板原理图]({ROOT}main.pdf)\n"
        f"[下载]({ROOT}part_data-sheet.pdf) [下载]({ROOT}sch_v1.pdf)\n"
        f"[手册]({ROOT}unknown.pdf) [Datasheet]({ROOT}schematic.pdf)\n"
    )
    assert drawings(text, "pdf") == {ROOT + "main.pdf", ROOT + "sch_v1.pdf"}
    rows = list(media.extract(product("Test", text, "X1"), REV, text))
    assert [r["role"] for r in rows] == [
        "datasheet",
        "schematic",
        "datasheet",
        "schematic",
        "other",
        "other",
    ]
    assert all(r["section"] == heading for r in rows)


def test_multiple_board_links_remain_distinct_on_repeat_inventory(tmp_path):
    # Synthetic chart of the three products previously missed in an external
    # publishing run. This checks source coverage only, never remote delivery.
    examples = [
        ("CoreS3", "K128/K128-V1B", ["main", "base"]),
        ("AtomS3R-CAM AI Chatbot", "K147-CAM/K147-CAM-V1B", ["main", "camera", "base"]),
        ("Unit VMeter", "U087", ["main"]),
    ]
    pages = []
    for i, (name, sku, boards) in enumerate(examples):
        text = "## 原理图\n" + "".join(f"[{part}]({ROOT}{i}-{part}.pdf)\n" for part in boards)
        pages.append((name, text, sku))
    folder = bundle(tmp_path, *pages)
    inventory = media.inventory(folder)
    assert inventory == media.inventory(folder)
    entries = inventory["entries"]
    assert len({row["url"] for row in entries}) == 6
    assert [(row["product"], row["sku"], row["label"]) for row in entries] == [
        (name, sku, part) for name, sku, boards in examples for part in boards
    ]
    assert all(row["role"] == "schematic" and row["kind"] == "pdf" for row in entries)
