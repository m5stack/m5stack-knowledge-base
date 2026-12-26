"""Technical page locators exercised on synthetic, indexed originals."""

import pytest

from kb import media

pytest_plugins = ("tests.test_pdf_queries",)


def test_quoted_labels_preserve_brackets_operators_and_word_boundaries(pages):
    add, ask = pages
    target = add(
        "Short (EN).pdf",
        ["Wakeup (GPIO2)", "Wake Up (GPIO21)", "Wake\nUp（ GPIO2 ）", "Wake Up / GPIO2"],
    )
    q = "Short (EN).pdf 中，哪一页提到了“Wake Up (GPIO2)”？"
    (hit,) = ask(q, target)["results"]
    assert hit["citation"]["page"] == 3
    assert hit["snippet"] == "Wake\nUp（ GPIO2 ）"
    assert not ask(q.replace("GPIO2", "GPIO"), target)["results"]
    assert not ask(q.replace("Wake Up", "Wake-Up"), target)["results"]
    assert not ask(q.replace("哪一页", "第 1 页"), target)["results"]


@pytest.mark.parametrize(
    "q",
    [
        "Which page in the ZX501 AT command manual gives the AT+BRIGHT test command?",
        "Which page of ZX501_AT_Command_Manual.pdf mentions AT+BRIGHT test command?",
        "ZX501_AT_Command_Manual.pdf 里的 AT+BRIGHT 测试命令在哪一页？",
    ],
)
def test_command_form_needs_the_matching_test_operand(pages, q):
    add, ask = pages
    manual = add(
        "ZX501_AT_Command_Manual.pdf",
        [
            "Test Command AT+BRIGHT=1\nAT+DIM=?",
            "AT+BRIGHTNESS=?",
            "BR-AT+BRIGHT=?",
            "AT+BRIGHT = ?\nRange of values",
        ],
        collection=media.MANUALS,
        kind="datasheet",
        subject="ZX501",
    )
    (hit,) = ask(q, manual)["results"]
    assert hit["citation"]["page"] == 4
    for altered in (
        q.replace("ZX501", "ZX502"),
        q.replace("AT+BRIGHT", "AT+UNKNOWN"),
        q.replace("AT+BRIGHT", "AT+BRIGHT=7"),
    ):
        assert not ask(altered, manual)["results"]
    assert not ask("ZX501_AT_Command_Manual.pdf 哪页有“AT+BRIGHT test command”？", manual)["results"]


def test_prefer_supported_caption_to_summary_and_keep_axes(pages):
    add, ask = pages
    manual = add(
        "ZX502_DS.pdf",
        [
            "Regulator output temperature\nRegulator output temperature",
            "Input Voltage vs. Temperature",
            "Output Voltage vs. Current",
            "Output Voltage vs. Temperature\nTemperature （°C）",
            "Overview\nRegulator output temperature",
        ],
        collection=media.MANUALS,
        kind="datasheet",
        subject="ZX502",
    )
    q = "Which page of the ZX502 datasheet has a plot of regulator output versus temperature?"
    reply = ask(q, manual)["results"]
    assert reply[0]["review_required"] and reply[0]["citation"]["page"] == 4
    assert {v["citation"]["page"] for v in reply} == {1, 4, 5}
    assert not ask(q.replace("temperature", "input impedance"), manual)["results"]
    assert not ask(q.replace("temperature", "temperature at 63mA"), manual)["results"]
    assert not ask(q.replace("regulator output", '"regulator output versus"'), manual)["results"]
    other = add(
        "ZX503_DS.pdf",
        ["Amplifier output voltage vs. temperature"],
        collection=media.MANUALS,
        kind="datasheet",
        subject="ZX503",
    )
    assert not ask(q.replace("ZX502", "ZX503"), manual, other)["results"]


def test_ranking_precedes_limit_and_still_counts_physical_pages(pages):
    add, ask = pages
    doc = add(
        "Set.pdf",
        [
            "Table of Contents\nStep Delay ......... 3\nStep Delay ......... 4",
            *(f"{n}. Overview\nStep Delay\nStep Delay" for n in range(1, 6)),
            "Configure Step Delay by writing the period in microseconds.",
        ],
    )
    q = 'Which page of Set.pdf mentions "Step Delay"?'
    result = ask(q, doc)
    assert result["total"] == 7
    assert [r["citation"]["page"] for r in result["results"]] == [7, 2, 3, 4, 5]


def test_protocol_ack_cannot_replace_the_named_packet(pages):
    add, ask = pages
    manual = add(
        "DeviceProtocol.pdf",
        ["ACK 0x01", "Heartbeat NACK", "Heartbeat ACK", "Heartbeat ACK command 0x12"],
        role="protocol",
    )
    q = "Scout7 怎么切换心跳包是否需要 ACK，要读协议的哪一页？"
    results = ask(q, manual)["results"]
    assert results[0]["citation"]["page"] == 4
    assert all(r["citation"]["page"] in {3, 4} for r in results)
    assert not ask(q.replace("ACK", "ACK77"), manual)["results"]
    assert not ask(q.replace("心跳包", "“心跳包”"), manual)["results"]


def test_packet_dump_outweighs_an_ack_mention_in_prose(pages):
    add, ask = pages
    manual = add(
        "RadioProtocol.pdf",
        [
            "发送指令\n应答 ACK 00 01 02 03",
            "心跳包是否需要应答（ACK）",
            "心跳不需要ACK 10 B6 10 00 0F 29\n心跳需要ACK 10 B6 10 01 0F 2A",
        ],
        role="protocol",
    )
    q = "Scout7 怎么切换心跳包是否需要 ACK，要读协议的哪一页？"
    assert ask(q, manual)["results"][0]["citation"]["page"] == 3


def test_dimensions_must_belong_to_the_requested_part(pages):
    add, ask = pages
    target = add("Case.pdf", ["Case dimensions", "Fan speed", "Fan outline dimensions (mm)"])
    q = "要给 Scout7 设计外壳，风扇的外形尺寸画在资料的哪一页？"
    (hit,) = ask(q, target)["results"]
    assert hit["citation"]["page"] == 3
    assert not ask(q.replace("Scout7", "Scout77"), target)["results"]
    assert not ask(q.replace("风扇", "HT84 风扇"), target)["results"]
    split = add("Other.pdf", ["Case dimensions", "Fan speed"])
    assert not ask(q, split)["results"]


def test_standalone_outline_needs_component_evidence_in_the_same_original(pages):
    add, ask = pages
    outline = "5. 外观尺寸图（Outline Dimension）\n54mm"
    graph = "6. P-Q 特性曲线测试\nMax Ps 9 mmH2O Max Flow Rate 1.2 CFM"
    spec = add("Spec.pdf", ["Fan Frame\n扇叶转速", outline + "\n" + graph])
    unrelated = add("Case.pdf", ["Heatsink assembly", outline])
    performance = add("Performance.pdf", ["Fan rated speed", graph])
    q = "Scout7 风扇的外形尺寸画在资料的哪一页？"
    (hit,) = ask(q, spec, unrelated, performance)["results"]
    assert hit["citation"]["asset_id"] == spec["asset_id"]
    assert hit["citation"]["page"] == 2
    assert hit["review_required"]
    assert not ask(q, unrelated, performance)["results"]
    assert not ask(q.replace("风扇", "“风扇”"), spec)["results"]
