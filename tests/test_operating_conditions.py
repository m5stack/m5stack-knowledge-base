"""Require any explicit condition on the very operation being requested."""

import pytest

from kb import operating
from tests import test_knowledge as local

db = local.db
CONTROLS = "- 单击右侧电源键：开机 / 复位\n- 长按左侧电源键 5 秒：关机（使用 USB 供电时无法关机）"


def answer(db, text, question):
    page = local.add(db, "# Scout7\n\n## 开关机说明\n\n" + text)
    return local.ask(db, [page], question)["results"]


@pytest.mark.parametrize(
    "q",
    [
        "What's the proper way to shut my Scout7 down?",
        "Show me how to turn on the Scout7.",
        "What button turns Scout7 off?",
        "Where is the reset key on Scout7?",
        "How can I turn Scout7 on and then off?",
        "Scout7 の電源を切りたいです。",
        "Scout7 どうやって電源を入れますか？",
        "Scout7 の電源の切り方を教えてください。",
        "Scout7 开机和复位的按键操作相同吗？",
        "Scout7 关机要按哪个键？",
        "Scout7 的开关机操作是什么？",
        "Scout7 开机键在哪里？",
    ],
)
def test_questions_about_physical_controls_do_not_match_drawings(db, q):
    rows = answer(db, CONTROLS, q)
    assert len(rows) == 1 and rows[0]["snippet"] == CONTROLS


@pytest.mark.parametrize(
    ("q", "text"),
    [
        ("How long do I hold the power button to turn off Scout7?", CONTROLS),
        ("How many seconds should I press the power key to shut Scout7 down?", CONTROLS),
        ("How can I turn off my Scout7 with the power button?", CONTROLS),
        ("Scout7 开机电源键要点几下？", CONTROLS),
        ("Can I turn Scout7 off if USB is plugged in?", CONTROLS),
        ("How do I turn off Scout7 with the reset key?", "关机：按下背部的复位按键。"),
        ("按下复位键能关机吗？Scout7", "关机：按下背部的复位按键。"),
        ("Scout7 关机要长按多久？", CONTROLS),
        ("Scout7 只用按键关机要按多久？", CONTROLS),
        ("How do I turn Scout7 off while connected to USB?", CONTROLS),
        ("Scout7 连着 USB 供电，长按能关机吗？", CONTROLS),
        ("Scout7 只靠电池供电，怎么开机？", "开机：仅电池供电时，按下按键。"),
        ("How to power up Scout7 on battery alone?", "开机：仅电池供电时，按下按键。"),
        ("Scout7 不插 USB，怎样关机？", "关机：无 USB 外部供电时，长按蓝色按键。"),
        ("Scout7 要关机往哪边拨？", "关机：向左拨动开关。"),
        (
            "Scout7 关机要按几秒？",
            "开机：单击开关。\n- 关机：按住按键两秒。",
        ),
        (
            "Scout7 插着 USB，长按 BUTTON A 会关机还是只休眠？",
            "关机：长按 BUTTON A 超过三秒。连接 USB 时会进入休眠模式，不会关机。",
        ),
    ],
)
def test_requested_condition_and_any_printed_caveat_are_retained(db, q, text):
    rows = answer(db, text, q)
    assert len(rows) == 1 and text in rows[0]["snippet"]


@pytest.mark.parametrize(
    ("q", "text"),
    [
        ("Where is the reset key on Scout7?", "- 单击电源键：复位"),
        ("How do I turn off Scout7 with the reset button?", CONTROLS),
        ("Can I press the reset key to turn Scout7 off?", CONTROLS),
        ("Scout7 按下复位键能关机吗？", CONTROLS),
        ("Scout7 关机电源键要点几下？", CONTROLS),
        ("How many seconds do I press the power button to turn Scout7 on?", CONTROLS),
        ("How do I turn Scout7 off with a button?", "- 关机：向右拨动电源开关。"),
        ("How long must I hold the power button to turn off Scout7?", "- 长按电源键：关机"),
        ("Scout7 关机要长按多久？", "- 长按电源键：关机。等待 8 秒再拔线。"),
        ("Scout7 的电源键要按几秒才能开机？", CONTROLS),
        ("Scout7 在电池供电时如何关机？", CONTROLS),
        ("Can I turn Scout7 on while powered by USB?", CONTROLS),
        ("How do I turn Scout7 off while powered by USB?", "关机：无 USB 供电时，长按开关。"),
        ("Scout7 不插 USB 怎么关机？", CONTROLS),
        ("Scout7 插着 USB 如何关机？", "关机：USB-C 接口旁有一个复位按键，按下即可关机。"),
        ("Scout7 插着 USB 如何关机？", "关机：在使用外部电源时，按下开关。"),
        ("Scout7 关机时长按 BUTTON B 可以吗？", "关机：长按 BUTTON A 按键。"),
        ("Scout7 插着 USB，长按 BUTTON A 会关机还是只休眠？", CONTROLS),
        ("Scout7 插着 USB，长按 BUTTON A 会关机还是只休眠？", "关机：连接 USB 时长按 BUTTON A。"),
        ("Scout7 连着 USB 供电，双击能关机吗？", CONTROLS),
        ("Scout7 关机要往哪边拨？", "- 关机：拨动电源开关。"),
        ("Scout7 的开关机操作是什么？", "电源接入后可对设备进行充电。"),
    ],
)
def test_missing_conditions_do_not_borrow_evidence_from_another_step(db, q, text):
    assert not answer(db, text, q)


@pytest.mark.parametrize(
    "q",
    [
        "How do I turn off a USB port?",
        "How do I turn on the onboard charger while connected to USB?",
        "How do I turn off the power LED using the power button?",
        "Where is the reset key on the accessory?",
        "How do I reset the MCU in firmware?",
        "What is the reset button's GPIO number?",
        "Why is my board not charging when shut down?",
        "如何在 UIFlow2 里读取电源键的长按事件？",
        "如何给电池供电的遥控器关机？",
        "在电池供电时，ESP32 的开机电流是多少？",
        "在 USB 供电时，如何更换开机画面？",
        "如何长按复位键进入下载模式？",
        "按住电源键多久才能进入烧录模式？",
        "電源を切る前に音声を保存できますか？",
    ],
)
def test_component_and_firmware_questions_keep_their_original_meaning(q):
    assert operating.request(q) is None
    assert operating.for_device(q) is None


@pytest.mark.parametrize(
    "q",
    [
        "How do I turn off the reset button on my device?",
        "Can I switch the reset key off?",
        "Can I reset the power key on this board?",
    ],
)
def test_button_as_the_target_cannot_fall_through_to_a_generic_tutorial(q):
    controls = operating.for_device(q)
    assert controls is not None and not controls
    assert operating.for_device(q + " using Arduino") is None


@pytest.mark.parametrize(
    ("q", "supported"),
    [
        ("Which button do I hold for five seconds to turn off Scout7?", True),
        ("Which button do I hold for two seconds to turn off Scout7?", False),
        ("Scout7 哪个键长按 5 秒能关机？", True),
        ("Scout7 哪个键长按 6 秒能关机？", False),
        ("Scout7 长按超过 5 秒是关机吗？", False),
        ("How long do I have to hold down the Scout7 power key to turn off?", True),
        ("How long should I hold the power button on Scout7 to turn it off?", True),
        ("How do I shut down Scout7 without pressing a key?", False),
        ("How do I power off Scout7 without a battery?", False),
        ("Can I turn off the reset button on my Scout7?", False),
        ("How do I reset the power button on Scout7?", False),
        ("Scout7 开机需要按住电源键几秒钟？", False),
        ("Scout7 接 USB 供电可以关机吗？", True),
        ("How do I turn off Scout7 while charging over USB?", False),
    ],
)
def test_explicit_conditions_can_never_fall_back_to_unqualified_hits(db, q, supported):
    rows = answer(db, CONTROLS, q)
    assert [r["snippet"] for r in rows] == ([CONTROLS] if supported else [])


@pytest.mark.parametrize(
    ("q", "paragraph"),
    [
        ("Scout7 关机要长按几秒？", "关机：等待 5 秒后长按电源键。"),
        ("Scout7 关机要长按几秒？", "关机：长按电源键后等待 5 秒。"),
        ("Scout7 接 USB 可以开机吗？", "开机：按下电源键。\n关机：连接 USB 时长按按钮。"),
        ("Scout7 接 USB 可以开机吗？", "开机：按下按钮。连接 USB 时无法关机。"),
        ("Scout7 接 USB 可以开机吗？", "开机：不使用 USB 供电时按下电源键。"),
        ("Scout7 只连 USB，如何开机？", "开机：不连 USB 线时，按下电源键。"),
        ("Scout7 只用 USB 线供电，如何开机？", "开机：不靠 USB 线供电时，按下电源键。"),
        ("Scout7 无电池，只靠 USB 供电，如何开机？", "开机：连接 USB 时，按住按键。"),
        ("Scout7 无电池，只靠 USB 供电，如何开机？", "开机：装好电池并接入 USB 供电时，按住按键。"),
        ("Scout7 只用电池供电如何开机？", "开机：无电池供电时按下按键。"),
        ("Scout7 只用电池供电如何开机？", "开机：没有电池供电时按下按键。"),
        ("Scout7 关机是长按 5 秒吗？", "关机：长按按键十五秒。"),
        ("Scout7 关机是长按 5 秒吗？", "关机：长按按键 15 秒。"),
        ("Scout7 关机要长按几秒？", "PWR 按键作为开机按键使用 (长按 2s)，如需使设备关机，按下复位键。"),
        ("Scout7 插 USB 如何关机？", "关机：按住 USB-C 接口旁的按钮。"),
    ],
)
def test_an_unrelated_delay_condition_or_port_does_not_count(db, q, paragraph):
    assert not answer(db, paragraph, q)


@pytest.mark.parametrize("supply", ["只靠 USB 供电", "仅用 USB 供电", "USB 供电时", "只使用USB供电"])
def test_usb_startup_requires_usb_in_the_startup_instruction(db, supply):
    q = f"Unit Pond {supply}，怎么开机？"
    battery = "开机：仅电池供电时，按下按键。"
    usb = "开机：仅 USB 供电时，按下蓝色按键。"
    for source, wanted in [(battery, False), (usb, True)]:
        page = local.add(db, "## 开关机说明\n\n" + source, model="Unit Pond")
        result = local.ask(db, [page], q)
        if wanted:
            assert [r["snippet"] for r in result["results"]] == [usb]
        else:
            assert result["outcome"] == "insufficient_evidence" and not result["results"]
            rows = local.ask(db, [page], "Unit Pond 只靠电池供电，怎么开机？")["results"]
            assert [r["snippet"] for r in rows] == [battery]


@pytest.mark.parametrize(
    "condition,required,forbidden",
    [
        ("插上 USB 线", {"usb"}, set()),
        ("仅由 USB 供电", {"usb"}, {"battery"}),
        ("只接 USB", {"usb"}, {"battery"}),
        ("没电池，接上 USB", {"usb"}, {"battery"}),
        ("只靠电池", {"battery"}, {"usb"}),
        ("电池和 USB 同时供电", {"battery", "usb"}, set()),
        ("不接 USB", set(), {"usb"}),
    ],
)
def test_power_polarity_survives_filler_removal(condition, required, forbidden):
    request = operating.for_device(f"{condition}怎么开机？")
    assert request and request.actions == {"on"}
    assert request.supply.required == required
    assert request.supply.forbidden == forbidden
