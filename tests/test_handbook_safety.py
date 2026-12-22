"""Synthetic local examples only. Never read an operator's snapshot in tests."""

import pytest

from kb.handbook_safety import (
    MARKER,
    ReviewRequired,
    collect_mentions,
    sanitize,
    sanitize_label,
)


def screen(value, *, mentions=()):
    raw = value.encode()
    page = {"kind": "feature"}
    result, count = sanitize(page, raw, mentions=mentions)
    assert result.count(b"\n") == raw.count(b"\n") and result.count(b"\r") == raw.count(b"\r")
    assert count == result.decode().count(MARKER) - value.count(MARKER)
    assert sanitize(page, result, mentions=mentions) == (result, 0)
    assert page == {"kind": "feature"}
    return result.decode()


def test_mentions_across_related_articles_not_part_of_a_package_specification():
    notes = [
        "@示例甲(Example Alpha) @示例乙(TestAlias )\r\n@syntheticDemo\r\n",
        "复核示例甲、示例乙，另请 Example Alpha 回复。\r\nsyntheticDemo 与 TestAlias 共同核对。\r\n",
        "报告 @示例甲确认线路，@示例乙检查输出。\r\n",
    ]
    names = collect_mentions(v.encode() for v in notes)
    assert {"示例甲", "示例乙", "Example Alpha", "TestAlias", "syntheticDemo"} == names
    assert screen(notes[0], mentions=names) == f"{MARKER} {MARKER}\r\n{MARKER}\r\n"
    assert screen(notes[1], mentions=names) == (
        f"复核{MARKER}、{MARKER}，另请 {MARKER} 回复。\r\n{MARKER} 与 {MARKER} 共同核对。\r\n"
    )
    assert screen(notes[2], mentions=names) == f"报告 {MARKER}确认线路，{MARKER}检查输出。\r\n"
    assert sanitize_label("示例甲交接记录", mentions=names) == f"{MARKER}交接记录"
    assert (
        screen("Tool @ 1.2.3；记录 @2026/10/02，端口 2。") == "Tool @ 1.2.3；记录 @2026/10/02，端口 2。"
    )


def test_line_numbers_tables_labels_and_technical_thresholds_survive():
    lines = [
        "\ufeff# Safety profile",
        "",
        "## Check ADC before switching",
        "输入 3.3 V ± 50 mV，温度 -10…40°C，延时 ≤ 100 ms。",
        "| 姓名 | 密码 | 标准 |",
        "| --- | --- | --- |",
        "| 测试人员甲 | demo_key! | 1.25 kHz |",
        "## 按键检测",
        "判定标准：每组按 3 次，触发 3 次。",
        "## 连接识别",
        "判定标准：MAC 地址长度正确；读取序列号须成功。",
        "Core Basic v2.1, Platform @ 3.50001.12",
        "MD5(example.bin)=00000000000000000000000000000000",
        "10.12 MHz，2025.09.15，V10.0.0.1，GPIO 23，I²C 0x52。",
        "网络密钥存储要求",
        "[REDACTED]",
    ]
    result = screen("\r\n".join(lines))
    lines[6] = f"| {MARKER} | {MARKER} | 1.25 kHz |"
    assert result == "\r\n".join(lines)
    assert screen("文档状态：待确认") == "文档状态：待确认"


@pytest.mark.parametrize(
    ("source", "hidden"),
    [
        ("咨询test.box+review@example.invalid或看图。", ["test.box", "example.invalid"]),
        ("联系+86 138 0000 0000 / 010-00000000", ["138", "00000000"]),
        ("MAC 02:00:00:00:00:01, 02-00-00-00-00-02", ["02:00", "02-00"]),
        ("设备序列号：TEST-XYZ-12，工号：demo4", ["TEST-XYZ", "demo4"]),
        ("SSID: dummy-network 密码：'sample phrase!'", ["dummy-network", "sample phrase"]),
        ("账号和密码分别为sampleUser、dummyPass", ["sampleUser", "dummyPass"]),
        ("令牌：\nshortcode\n另一处 shortcode\n", ["shortcode"]),
        (
            '{"client_secret":"fictional-demo", "user":"synthetic-user"}',
            ["fictional-demo", "synthetic-user"],
        ),
        ("Authorization: Bearer offline_demo_token\n复制 offline_demo_token", ["offline_demo_token"]),
        ("Authorization: Basic YWxwaGE6c2FtcGxl", ["YWxwaGE6c2FtcGxl"]),
        ("Cookie: lab=dummy; proof=another", ["dummy", "another"]),
        ("key=not_real_value", ["not_real_value"]),
        ("password: demo@sample", ["demo", "sample"]),
        ("network: vmess://example-only-subscription", ["example-only"]),
        (
            "链接：https://docs.example.invalid/t?signature=demoproof123#tracking",
            ["docs.example", "demoproof123", "tracking"],
        ),
        (
            "https://demo:placeholder@example.invalid/f?token=standin\nstandin",
            ["demo", "placeholder", "standin"],
        ),
        ("https://example.invalid/subscribe/MOCKSUBVALUE\nMOCKSUBVALUE", ["MOCKSUBVALUE"]),
        ("https%3A%2F%2Fexample.invalid%2F%3Fsecret%3Dfakevalue", ["example.invalid", "fakevalue"]),
        (
            "ssh testroot@10.200.222.3:3000; [fd00::7]:3001",
            ["testroot", "222.3", "3000", "fd00", "3001"],
        ),
        ("reader.internal:8080/docs?q=test", ["reader", "8080"]),
        ("/Users/Demo/scripts/foo.bin 或 /home/acct/src。", ["Demo", "foo.bin", "acct"]),
        (r"C:\Users\Mock\workspace\build.log 和 \\example\share\notes", ["Mock", "build.log", "share"]),
        ("sk-" + "G" * 24, ["G" * 16]),
    ],
)
def test_mask_sensitive_fields_and_references(source, hidden):
    result = screen(source)
    assert MARKER in result
    assert not any(value in result for value in hidden)
    if "\n" not in source:
        assert sanitize_label(source) == result


@pytest.mark.parametrize(
    "value",
    [
        b"\x00binary",
        b"\xff",
        "mixed\u202eorder".encode(),
        ("-----BEGIN " + "PRIVATE KEY-----\n" + "EXAMPLE\n").encode(),
        b"data:text/plain;base64,QUJDRA==",
        b"q" * 220,
        b"q" * 1_048_577,
        b"subscription%3Dopaque",
        b"secret:\n| multi | cell |",
    ],
)
def test_hold_for_review_with_only_a_safe_reason_code(value):
    with pytest.raises(
        ReviewRequired, match="^(ambiguous_[a-z]+|private_material|oversized_input|invalid_input)$"
    ):
        sanitize({}, value)


def test_metadata_cannot_smuggle_a_second_line():
    with pytest.raises(ReviewRequired, match="invalid_label"):
        sanitize_label("Title\r\nHidden")


@pytest.mark.parametrize(
    ("source", "hidden"),
    [
        ("联系人：示例甲、示例乙", ["示例甲", "示例乙"]),
        ("联系人: Sample Person", ["Sample", "Person"]),
        ("微信号: dummy_handle；QQ号=12345", ["dummy_handle", "12345"]),
        ("订阅：sample_network_code", ["sample_network_code"]),
        ("Cookie: demo=one; id=another\r\n", ["demo=one", "another"]),
        (
            '文件 "C:\\Users\\Sample Person\\A Directory\\example.txt"',
            ["Sample", "Person", "Directory", "example.txt"],
        ),
        ("本地 /home/sample person/Documents/example.txt", ["sample", "person", "example.txt"]),
        ("ssh sample-user@device", ["sample-user", "device"]),
        ("密钥 SAMPLE_ONLY", ["SAMPLE_ONLY"]),
        ("输入 10.250.20.1:500/test 和 10.250.20.2", ["250.20", "500/test"]),
    ],
)
def test_other_privacy_boundaries(source, hidden):
    result = screen(source)
    assert MARKER in result
    assert all(val not in result for val in hidden)
