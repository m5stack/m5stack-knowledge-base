"""Synthetic PDF layouts. Offsets refer to the raw text, including empty lines."""

import pytest

from kb.parsers import MAX_SNIPPET
from kb.pdf_sections import segment
from kb.titles import MAX_TITLE


def hint(text, level=1):
    return {"text": text, "level": level, "source": "outline"}


def test_physical_offsets_are_inclusive_exactly_once_and_content_free():
    pages = [
        "\n  \n",
        "\n1 Overview\r\n\n A short line.\n" + "x" * (MAX_SNIPPET + 30) + "\nmore",
        "",
        "last",
    ]
    parts = segment(pages)
    assert parts[0] == {
        "page": 2,
        "first": 2,
        "last": 2,
        "heading": "1 Overview",
        "kind": "paragraph",
        "header": "",
    }
    assert parts[-1]["heading"] == ""
    assert [(p["page"], p["first"], p["last"]) for p in parts] == [
        (2, 2, 2),
        (2, 4, 4),
        (2, 5, 5),
        (2, 6, 6),
        (4, 1, 1),
    ]
    assert all(p.keys() == parts[0].keys() for p in parts)


def test_numbered_siblings_do_not_retain_old_parents():
    page = "1 Overview\n1.1 Controls\n1.1.1 Pulse\nPulse value.\n1.2 Timing\nTiming value.\n2.1 Other"
    assert [p["heading"] for p in segment([page])] == [
        "1 Overview",
        "1 Overview › 1.1 Controls",
        "1 Overview › 1.1 Controls › 1.1.1 Pulse",
        "1 Overview › 1.2 Timing",
        "2.1 Other",
    ]


def test_tables_keep_headers_across_chunks_without_crossing_notes_or_page_breaks():
    header = "Pad NO. Symbol I/O Description"
    rows = [f"{i} VDD{i} P Positive power supply for level {i}." for i in range(1, 41)]
    page = "\n".join(["SH1107", "Pad Description", "Power Supply", header, *rows, "Note: DC only."])
    parts = segment([page, "41 VDD41 P Positive power supply."])
    tables = [p for p in parts if p["kind"] == "table"]
    assert len(tables) >= 4
    assert all(
        p["heading"] == "Pad Description › Power Supply" and p["header"] == header for p in tables
    )
    assert [n for p in tables for n in range(p["first"], p["last"] + 1)] == list(range(4, 45))
    assert all(p["kind"] == "paragraph" and not p["header"] for p in parts[-2:])
    assert parts[-1]["heading"] == ""


def test_vertical_columns_and_table_caption():
    page = (
        "1 Pin Description\nTable 1 Pin assignments\nPin No.\nSymbol\nType\nDescription\n"
        "1\nVCC\nP\nPower\n\nSecond paragraph."
    )
    parts = segment([page])
    assert parts[2]["header"] == "Pin No. Symbol Type Description"
    assert (parts[2]["first"], parts[2]["last"]) == (3, 10)
    assert parts[2]["heading"] == "1 Pin Description › Table 1 Pin assignments"
    assert parts[3]["header"] == "" and parts[3]["heading"] == "1 Pin Description"


def test_register_address_table_and_next_section():
    page = (
        "1 Register Map\nCTRL_REG1 (0x20)\nBit Field R/W Reset Description\n"
        "7 ENABLE R/W 0 Enable the module\n6 READY R 0 Available\n"
        "Register 0x21 - STATUS\n位域 名称 读写 默认值 说明\n7 使能 RW 0 模式开关\n"
        "2.1 Voltage Regulation\nFigure 3 Pinout\nText below the figure."
    )
    parts = segment([page])
    assert parts[2]["heading"] == "1 Register Map › CTRL_REG1 (0x20)"
    assert parts[2]["header"] == "Bit Field R/W Reset Description"
    assert parts[4]["heading"] == "1 Register Map › Register 0x21 - STATUS"
    assert parts[4]["header"] == "位域 名称 读写 默认值 说明"
    assert [(p["kind"], p["heading"]) for p in parts[-3:]] == [
        ("paragraph", "2.1 Voltage Regulation"),
        ("figure", "2.1 Voltage Regulation"),
        ("paragraph", "2.1 Voltage Regulation"),
    ]


def test_command_examples_group_responses_and_keep_local_heading():
    page = (
        "第一章 控制指令\nAT+CSMP 设置短信格式\n参数说明\nAT+CSMP=?\n+CSMP: 42\nOK\n"
        "AT+CSMP?\nERROR\n第二节 工作模式\n代码示例\nuint16_t checksum(void)\n{\nreturn 0;\n}"
    )
    code = [p for p in segment([page]) if p["kind"] == "code"]
    assert [(p["first"], p["last"]) for p in code] == [(4, 6), (7, 8), (11, 14)]
    assert (
        code[0]["heading"] == code[1]["heading"] == "第一章 控制指令 › AT+CSMP 设置短信格式 › 参数说明"
    )
    assert code[2]["heading"] == "第一章 控制指令 › 第二节 工作模式 › 代码示例"


def test_hints_match_unique_page_local_lines_and_retain_source_spelling():
    pages = ["Ｐower   Domains\n电 源\n状 态\nDetails.", "Power Domains"]
    hints = {1: [hint("Power Domains"), hint("电源状态", 2)]}
    first, second, last = segment(pages, hints)
    assert first["heading"] == "Ｐower   Domains"
    assert second["heading"] == "Ｐower   Domains › 电 源 状 态"
    assert (second["first"], second["last"]) == (2, 4)
    assert last["heading"] == ""


@pytest.mark.parametrize(
    "hints",
    [
        {2: [hint("Custom Label")]},
        {1: [hint("Custom"), hint("custom label"), hint("Custom Label Added")]},
        {1: [hint("Custom Label", 0), hint("Custom Label", 5), hint("Custom Label", True), None]},
        {1: [hint("Custom Label", 1), hint("Custom Label", 2)]},
        {1: [hint("Custom Label Value")]},
        {1: [hint("Repeated")]},
    ],
)
def test_hints_reject_partial_conflicting_ambiguous_or_malformed_evidence(hints):
    assert all(not p["heading"] for p in segment(["Repeated\nCustom Label\n\nValue\nRepeated"], hints))


def test_avoid_promoting_noise_measurements_references_and_prose():
    page = "SH1107\nPage 23\n13 of 45\n9.2 kΩ\n3.5 GHz\n1 mm²\n3.3 V\n1 VDD P Positive\n1.1 Power ... 24\nIf enabled, use power.\nFor tests only."
    assert all(p["kind"] == "paragraph" and not p["heading"] for p in segment([page]))


def test_long_breadcrumb_keeps_whole_innermost_label():
    labels = ["a" * 92, "b" * 92]
    parts = segment(["\n".join(labels)], {1: [hint(labels[0]), hint(labels[1], 2)]})
    assert parts[-1]["heading"] == labels[-1] and len(parts[-1]["heading"]) <= MAX_TITLE


def test_numbered_rows_and_next_known_major_section_are_distinct():
    page = (
        "Pin # Name Function\n1 USB_S GPIO input\n2 SCL I2C clock\n"
        "2 Electrical Characteristics\nA supply must be used."
    )
    pins, next_section = segment([page])
    assert pins["header"] == "Pin # Name Function" and pins["last"] == 3
    assert next_section["heading"] == "2 Electrical Characteristics" and not next_section["header"]


def test_multiword_vertical_labels_and_a_prose_boundary():
    page = "Name\nAddress\nR/W\nBit(s)\nReset Value\n0x00\nCTRL_REG\nThis is a new paragraph."
    table, prose = segment([page])
    assert table["header"] == "Name Address R/W Bit(s) Reset Value"
    assert prose["kind"] == "paragraph" and prose["header"] == ""


def test_at_command_index_rows_are_not_standalone_sections():
    page = "Command Name Description\nAT+CSQ Report signal strength\nAT+GMR Read software revision"
    (table,) = segment([page])
    assert table["header"] == "Command Name Description"
    assert table["heading"] == "" and table["kind"] == "table"
