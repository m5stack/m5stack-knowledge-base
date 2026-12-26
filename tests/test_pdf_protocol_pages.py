"""Controller names are recognized only inside a complete published protocol title."""

from kb import media, pdf_protocol_pages
from kb.parsers import MAX_SNIPPET

pytest_plugins = ("tests.test_pdf_queries",)

FIELD = "Unit Spectrum9 串口协议的获取 LUX 值指令在第几页？需要看应答包。"
TRACK = "用 Unit Player8 串口控制切歌，上一首下一首对应的控制码在手册哪一页？"
PUBLISH = "Module Relay8 用 AT+POST 发布消息的示例在哪一页？"


def test_named_uart_request_and_matching_response_must_share_a_sheet(pages):
    add, ask = pages
    title = "M5Stack Unit Spectrum9 UART 控制协议"
    command = "获取LUX值"
    reply = "返回参数：LUX值"
    split = command + "\n\n" + ("X " * MAX_SNIPPET) + "\n\n" + reply
    guide = add(
        "Board-Protocol.pdf",
        [
            command,
            reply,
            command + "\n返回参数：LUX2值",
            "设置LUX值\n" + reply,
            "获取XLUX值\n" + reply,
            split,
        ],
        role="protocol",
        product=title,
    )
    conflicts = [
        add(
            "Circuit.pdf",
            [command + "\n" + reply],
            product="Unit Spectrum9",
            collection=media.DRAWINGS,
            role="mainboard",
            kind="schematic_pdf",
        ),
        add("Other.pdf", [command + reply], product=title.replace("UART", "SPI"), role="protocol"),
        add("Plus.pdf", [command + reply], product=title.replace("9", "9 Plus"), role="protocol"),
        add("Intro.pdf", [command + reply], product=title),
    ]
    for q in (FIELD, FIELD.replace("串口", "UART 控制"), "M5Stack " + FIELD):
        result = ask(q, guide, *conflicts)
        assert result["resolved_filters"] == {"role": "protocol", "product": title}
        assert result["total"] == 1
        (hit,) = result["results"]
        assert hit["citation"]["asset_id"] == guide["asset_id"]
        assert hit["citation"]["page"] == 6
        assert hit["snippet"] == command and hit["review_required"]
    assert not ask(FIELD.replace("LUX", "LUX3"), guide)["results"]
    assert not ask(FIELD + "和“FAKE_REPLY”", guide)["results"]


def test_each_requested_track_action_needs_its_own_code(pages):
    add, ask = pages
    prior, following = "上一曲（0A）：", "下一曲（0B）："
    manual = add(
        "Player.pdf",
        [prior, following, "上一曲 下一曲", prior + " 下一首", prior + "\n" + following],
        product="M5Stack Unit Player8 UART 控制协议",
        role="protocol",
    )
    (hit,) = ask(TRACK, manual)["results"]
    assert hit["citation"]["page"] == 5
    assert not ask(TRACK.replace("Player8", "Player8A"), manual)["results"]
    assert not ask(TRACK + "和“暂停”", manual)["results"]


def test_at_example_preserves_operator_command_and_action(pages):
    add, ask = pages
    op = "AT+POST=主题，消息"
    example = "发送：AT+POST=“demo”"
    manual = add(
        "Sender.pdf",
        [
            *(op + " 发布消息" for _ in range(6)),
            "发布消息\n发送：AT+POST2=1",
            "发布消息\n发送：AT+POST=?",
            "订阅主题\n" + example,
            op + " 发布 MQTT 消息\n" + example,
        ],
        product="M5Stack Module Relay8 AT 指令协议",
        role="protocol",
    )
    (hit,) = ask(PUBLISH, manual)["results"]
    assert hit["citation"]["page"] == 10
    assert not ask(PUBLISH.replace("POST", "POST9"), manual)["results"]
    assert not ask(PUBLISH.replace("发布", "设置"), manual)["results"]


def test_title_is_never_a_filename_guess_or_a_revision_override(pages):
    add, _ = pages
    doc = add(
        "Unit Spectrum9 UART 控制协议.pdf",
        ["获取LUX值\n返回参数：LUX值"],
        role="protocol",
        product="M5Stack Unit Spectrum9 UART 控制协议",
    )
    bind = pdf_protocol_pages.bind
    for change in (
        {"product": "Another controller"},
        {"role": "manual"},
        {"product": "M5Stack Unit Spectrum9X UART 控制协议"},
        {"product": "M5Stack Unit Spectrum9 I2C 控制协议"},
        {"product": "M5Stack Unit Spectrum9 UART 指令表"},
    ):
        assert bind([{**doc, **change}], FIELD) is None
    for altered in (
        FIELD.replace("Unit ", ""),
        FIELD.replace("Spectrum9", "Spectrum"),
        FIELD.replace("Spectrum9", "Spectrum9 v2.0"),
        FIELD.replace("串口", "SPI"),
        FIELD.replace("第几页", "第七页"),
        FIELD.replace("第几页", "第几页，第3页"),
        FIELD + " Missing.pdf",
        FIELD + " 要求 3.3V",
        FIELD + " 校准矩阵",
        FIELD + " 原理图",
    ):
        assert bind([doc], altered) is None, altered
    alternate = dict(doc, asset_id="other", hardware_version="v2")
    assert bind([doc, alternate], FIELD)[0] == []
    first = dict(doc, sha256="c" * 64)
    second = dict(first, asset_id="another-reference")
    assert bind([first, second], FIELD)[0] == [first]
    assert bind([first, dict(second, version="v2")], FIELD)[0] == []
