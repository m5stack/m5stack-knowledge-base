"""Transfer spoken questions to independent classes with competing declarations."""

import sqlite3

import pytest

from kb import knowledge, uiflow
from tests.test_uiflow_transfer import add, search


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    yield db
    db.close()


def lookup(db, owner, calls, question, *, others=()):
    body = "\n\n".join(f"### {owner}.{method}()\n\n{desc}" for method, desc in calls)
    page = add(db, owner, body, subject=owner, family="unit")
    rows = search(db, [page, *others], question.replace("$", owner))
    return {r["heading"].partition("(")[0] for r in rows}


def verify(db, owner, calls, question, leaf=None, **kwargs):
    expected = {owner + "." + leaf} if leaf else set()
    assert lookup(db, owner, calls, question, **kwargs) == expected


PRESS = [
    ("isPressed", "Return whether the button is in the pressed state."),
    ("wasPressed", "Return True when the button is pressed."),
    ("isReleased", "Return whether the button is currently released."),
    ("wasReleased", "Return True when the button is released."),
    ("isHolding", "Return whether the button is in a long press state."),
    ("wasHold", "Return True when the button was held down."),
    ("wasSingleClicked", "Return True when the button is single-clicked after a short delay."),
    ("wasDoubleClicked", "Return True when the button is double-clicked after a short delay."),
]


@pytest.mark.parametrize(
    "question, leaf",
    [
        ("Which $ method tells me if the button was just pressed?", "wasPressed"),
        ("How can I tell whether the button is currently pressed on $?", "isPressed"),
        ("$ 如何确认按钮刚才被释放？", "wasReleased"),
        ("$ 如何确认按键当前已松开？", "isReleased"),
        ("$ 怎么判断按钮刚被按下？", "wasPressed"),
        ("$ 如何确认按键现在有没有按下？", "isPressed"),
        ("Which $ method tells me if the button is held down in a long press?", "isHolding"),
        ("How do I know if the button was just double-clicked with $?", "wasDoubleClicked"),
        ("$ 怎样等一会再判断按键是否刚刚单击了？", "wasSingleClicked"),
        ("$ 怎么确认按钮刚刚被双击了？", "wasDoubleClicked"),
        ("$ 怎样判断按键昨天是否被按下过？", None),
        ("$ 怎么确认按钮长按了五分钟？", None),
        ("$ V9 如何确认按键刚才被双击？", None),
    ],
)
def test_press_state_and_transition_cannot_supply_each_other(db, question, leaf):
    verify(db, "InputUnit", PRESS, question, leaf)


@pytest.mark.parametrize(
    "question, candidates",
    [
        ("How can I check if the button was just pressed with $?", PRESS[:1]),
        ("$ 如何判断按钮现在按下了吗？", PRESS[1:2]),
        ("$ 怎么确认按钮刚被释放了？", PRESS[2:3]),
        ("$ 如何判断按键现在是否松开？", PRESS[3:4]),
        ("$ 如何判断按键刚刚被单击？", PRESS[-1:]),
        ("$ 怎样判断按钮是否被双击？", PRESS[-2:-1]),
        ("$ 如何判断按键刚才是否被单击？", [("wasSingleClicked", "Returns true for a double click.")]),
        (
            "$ 如何等一会再确认按键刚才单击？",
            [("wasSingleClicked", "Returns true for a single click.")],
        ),
    ],
)
def test_missing_or_contradictory_event_must_not_be_replaced(db, question, candidates):
    verify(db, "InputUnit", candidates, question)


READY = [
    ("is_data_ready", "Check whether the sensor data is ready."),
    ("get_sample", "Return the sensor sample."),
    ("is_ready", "Check whether the device is ready."),
    ("set_ready", "Set the ready flag."),
]


@pytest.mark.parametrize(
    "question, leaf",
    [
        ("Which $ call tells me if the sample is ready to read?", "is_data_ready"),
        ("Can I tell whether the reading is ready to collect using $?", "is_data_ready"),
        ("Is the reading on $ ready to collect?", "is_data_ready"),
        ("$ 怎么判断数据是否已经准备好了？", "is_data_ready"),
        ("Which $ function checks if the sample is ready to transmit?", None),
        ("Which $ call checks if the sample is ready to read after a power failure?", None),
        ("Which $ method tells me whether the reading is ready to collect in Fahrenheit?", None),
        ("$ 断网时怎么判断数据是否准备好了？", None),
        ("$ 如何在读取失败后检查数据是否已经准备好了？", None),
        ("$ 如何在昨天判断数据是否就绪？", None),
        ("Can TraceUnt tell me if the reading is ready to collect?", None),
    ],
)
def test_row_must_be_about_a_ready_measurement_on_the_named_reader(db, question, leaf):
    other = add(db, "other", "### SecondUnit.is_ready()\n\nCheck whether a sample is ready to read.")
    verify(db, "TraceUnit", READY, question, leaf, others=(other,))


def test_readiness_of_examples_remains_ordinary_search(db):
    for thing in ("code", "program", "project"):
        assert not uiflow.explicit(f"UIFlow2 Is the sample {thing} for TraceUnit ready to read?")


@pytest.mark.parametrize(
    "question, leaf",
    [
        ("Which $ function stops periodic recordings?", "stop_periodic_recording"),
        ("How do I start periodic recordings on $?", "startPeriodicRecording"),
        ("$ 怎么停止周期性录音？", "stop_periodic_recording"),
        ("How can I start periodic recordings with $ every three minutes?", None),
        ("Can $ stop periodic recordings after the network fails?", None),
        ("$ 断电后怎么停止周期性录音？", None),
    ],
)
def test_periodic_is_a_property_of_the_method_and_not_a_specific_schedule(db, question, leaf):
    verify(
        db,
        "SonarUnit",
        [
            ("startPeriodicRecording", "Start recording."),
            ("stop_periodic_recording", "Stop recording."),
            ("stop_recording", "Stop recording."),
        ],
        question,
        leaf,
    )


@pytest.mark.parametrize(
    "method, explanation",
    [
        ("stop_periodic_recording", "Start periodic recording."),
        ("stop_recording", "Stop recording."),
        ("start_periodic_recording", "Start periodic recording."),
    ],
)
def test_owner_and_opposite_direction_are_not_evidence_for_a_recording_mode(db, method, explanation):
    verify(db, "PeriodicUnit", [(method, explanation)], "Which $ method stops periodic recordings?")


@pytest.mark.parametrize(
    "question, leaf",
    [
        ("$ 怎么读取以开尔文为单位的色温？", "read_color_temperature"),
        ("$ 能不能获取摄氏色温？", None),
        ("$ 能不能设置开尔文色温？", None),
        ("Which $ method returns an integer in BGR332 format?", "read_color"),
        ("Which $ method returns an integer in BGR323 format?", None),
        ("Which $ method returns an integer in RGB332 format?", None),
        ("Which $ method returns a float in BGR332 format?", None),
    ],
)
def test_units_and_channel_order_are_bound_to_one_representation(db, question, leaf):
    verify(
        db,
        "SpectrumUnit",
        [
            ("read_color_temperature", "Read the color temperature in Kelvin."),
            ("read_temperature", "Read the temperature in degrees Celsius."),
            ("read_color", "Read the BGR color in 3-3-2 format as an integer."),
        ],
        question,
        leaf,
    )


@pytest.mark.parametrize(
    "phrase, leaf",
    [
        ("Can I tell whether the sample from $ is ready to read?", "is_data_ready"),
        ("Which $ method do I call to check sample readiness?", "is_data_ready"),
        ("Which $ function checks whether the acquired sample is ready to send?", None),
        ("Can I check whether the sample from ScannUnyt is ready to collect?", None),
        ("$ 能不能判断数据是否已经准备好了？", "is_data_ready"),
        ("$ 能不能判断数据是否准备好上报了？", None),
        ("$ 能否在上一次采样失败时判断数据是否已就绪？", None),
    ],
)
def test_sample_readiness_keeps_prepositions_and_unrecognized_owners_in_scope(db, phrase, leaf):
    verify(db, "ScanUnit", READY, phrase, leaf)


@pytest.mark.parametrize(
    "question, leaf",
    [
        ("$ 如何选择连续测量或单次测量？", "configure"),
        ("Which $ method lets me choose between continuous and single measurement?", "configure"),
        ("How do I select single measurement or continuous measurement on $?", "configure"),
        ("$ 怎样选择连续转换或者单次转换？", "set_conversion_mode"),
        (
            "Can I choose between continuous conversion and single conversion on $?",
            "set_conversion_mode",
        ),
        ("$ 断网后如何选择连续测量和单次测量？", None),
        ("$ 怎么根据天气自动选择单次测量或连续测量？", None),
        ("Can I select single measurement or continuous conversion on $?", None),
    ],
)
def test_setting_a_mode_requires_the_matching_pair_of_choices(db, question, leaf):
    verify(
        db,
        "FlowUnit",
        [
            (
                "configure",
                "Configure the measurement mode (single measurement/continuous measurement).",
            ),
            (
                "set_conversion_mode",
                "Set the mode: 0 for continuous conversion or 1 for single conversion.",
            ),
            (
                "get_measurement_mode",
                "Read the measurement mode (single measurement/continuous measurement).",
            ),
        ],
        question,
        leaf,
    )


@pytest.mark.parametrize(
    "explanation",
    [
        "Configure the mode for single measurement.",
        "Configure the mode for continuous measurement.",
        "Configure continuous measurement and disable single measurement mode.",
        "Configure the measurement mode. Single measurement or continuous measurement is not supported.",
        "Configure the mode for single measurement or continuous conversion.",
    ],
)
def test_options_must_be_declared_in_one_statement_for_the_same_operation(db, explanation):
    verify(db, "FlowUnit", [("configure", explanation)], "$ 怎么选择连续测量或单次测量？")


@pytest.mark.parametrize(
    "phrase, leaf",
    [
        ("Which $ function plays a plain beep?", "beep"),
        ("Can $ play a plain alarm?", None),
        ("Which $ method plays a simple alarm?", None),
        ("Can I stop a plain beep on $?", None),
        ("Which $ function plays a plain beep for five minutes?", None),
    ],
)
def test_described_action_requires_the_leading_verb_and_its_object(db, phrase, leaf):
    verify(
        db,
        "AudioUnit",
        [("beep", "Play a simple beep."), ("alarm", "Set a simple alarm.")],
        phrase,
        leaf,
    )


@pytest.mark.parametrize(
    "phrase, leaf",
    [
        ("$ 如何确认按钮刚被点击了两次？", "wasDoubleClicked"),
        ("$ 怎么判断刚刚点击了三次按钮？", None),
        ("Which $ method tells me if the button was just clicked twice?", "wasDoubleClicked"),
        ("$ 如何确认连续双击了两次按钮？", None),
        ("$ 怎样判断按键刚被点击了两次并重置？", None),
    ],
)
def test_numeric_clicks_do_not_erase_event_counts_or_secondary_operations(db, phrase, leaf):
    verify(db, "PanelUnit", PRESS, phrase, leaf)


@pytest.mark.parametrize(
    "phrase, leaf",
    [
        ("Was the button on $ just pressed?", "wasPressed"),
        ("Is the button currently released on $?", "isReleased"),
        ("Was the button on $ just released?", "wasReleased"),
        ("Is the button held down in a long press on $?", "isHolding"),
        ("$ 按钮刚刚被按下了吗？", "wasPressed"),
        ("$ 按键现在按下了吗？", "isPressed"),
        ("$ 按钮刚才被释放了吗？", "wasReleased"),
        ("$ 按键当前松开了吗？", "isReleased"),
        ("$ 能不能判断按键现在是否松开？", "isReleased"),
        ("$ 怎么判断按钮没按下？", None),
        ("$ 如何确认按键没有松开？", None),
        ("$ 按键刚才被长按然后松开了吗？", None),
        ("Was the button on InputUnitt just released?", None),
        ("Was the button on $ just released after a failure?", None),
    ],
)
def test_short_state_questions_keep_timing_and_owner(db, phrase, leaf):
    verify(db, "InputUnit", PRESS, phrase, leaf)


def test_holding_register_is_not_a_button_state(db):
    verify(
        db,
        "ControlUnit",
        [("get_holding_register", "Read the holding register.")],
        "Which $ method reads the holding register?",
        "get_holding_register",
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "$ 怎么确定数据已经准备好保存了？",
        "$ 能否判断数据是否已准备好写入？",
        "$ 能够判断数据是否准备好下载了吗？",
        "$ 可以检查数据是否还未就绪吗？",
        "$ 能不能判断数据是否损坏或尚未准备好？",
        "$ 能判断数据是否就绪后再写入吗？",
    ],
)
def test_readiness_does_not_prove_a_second_operation_or_failure_condition(db, phrase):
    verify(db, "PulseUnit", READY, phrase)


def test_elapsed_time_and_a_chained_write_are_not_an_event_or_a_stop(db):
    verify(db, "ContactUnit", PRESS, "$ 按键单击之后过几秒才触发？")
    verify(
        db,
        "MeterUnit",
        [("stop_measurement", "Stop measurement.")],
        "$ 如何停止采样后保存测量值？",
    )


def test_download_help_and_sample_code_remain_ordinary_documents():
    for phrase in (
        "如何下载 PulseUnit 的采样数据？",
        "准备好下载 PulseUnit 的示例代码了吗？",
        "Which SampleUnit program is ready for download?",
    ):
        assert not uiflow.explicit("UIFlow2 " + phrase)


@pytest.mark.parametrize(
    "question, expected",
    [
        ("Which DAC method lets me read the voltage with no arguments?", "DAC.voltage"),
        ("Can I read the voltage without passing any arguments on DAC?", "DAC.voltage"),
        ("DAC 如何不传参数读取电压？", "DAC.voltage"),
        ("Which DAC method lets me set the voltage with no arguments?", None),
        ("Which DAC function reads the current with no arguments?", None),
        ("Which DAC method lets me read the voltage in hPa with no arguments?", None),
        ("Which DAZ method lets me read the voltage with no arguments?", None),
    ],
)
def test_omitted_argument_uses_the_declared_read_branch_and_exact_owner(db, question, expected):
    reference = add(
        db,
        "dac",
        "### DAC.voltage([value])\n\nWith no argument, return the voltage. Pass a value to set it.\n\n"
        "### DAC.current(value)\n\nRead the current.",
        subject="DAC",
    )
    noun = add(
        db,
        "voltage",
        "### Monitor.read_voltage()\n\nWith no argument, return the voltage.",
        subject="Voltage",
    )
    result = search(db, [reference, noun], question)
    assert {r["heading"].partition("(")[0] for r in result} == ({expected} if expected else set())


@pytest.mark.parametrize(
    "method, prose",
    [
        ("speed(value)", "With no argument, return the speed."),
        ("speed([value])", "With no argument, reset the speed."),
        ("speed([value])", "With no argument, return the mode. Pass another value to set the speed."),
        ("speed([value])", "Read the speed.\n\nExample: with no argument, return the speed."),
        ("speed([value])", "With no argument, do not return the speed."),
        ("set_speed([value])", "With no argument, return the speed."),
    ],
)
def test_omitting_an_argument_cannot_borrow_from_other_branches(db, method, prose):
    page = add(
        db,
        "motor",
        f"### MotorUnit.{method}\n\n{prose}",
        subject="MotorUnit",
        family="unit",
    )
    assert not search(db, [page], "Which MotorUnit function reads the speed with no arguments?")


@pytest.mark.parametrize(
    "owner, method, explanation, question",
    [
        (
            "ColorUnit",
            "read_temperature",
            "Read package temperature in Kelvin.",
            "$ 如何获取开尔文色温？",
        ),
        ("LampUnit", "read_color_temperature", "Read color temperature.", "$ 怎么读取温度？"),
        (
            "ImageUnit",
            "get_rgb565",
            "Read BGR color in 3-3-2 format as an integer.",
            "Which $ method returns an integer in RGB565 format?",
        ),
        (
            "ImageUnit",
            "get_rgb565",
            "Get an integer in BGR332 format.",
            "Which $ method returns an integer in BGR332 format?",
        ),
        (
            "ImageUnit",
            "get_color",
            "Read RGB color in 3-3-2 format, not as an integer.",
            "Which $ method returns an integer in RGB332 format?",
        ),
        (
            "InputUnit",
            "wasPressed",
            "Return whether the button is currently pressed.",
            "Was the button on $ just pressed?",
        ),
        (
            "InputUnit",
            "isReleased",
            "Return whether the button was just released.",
            "Is the button on $ currently released?",
        ),
        (
            "GaugeUnit",
            "get_data_ready_pin",
            "Return the data ready pin.",
            "Which $ method tells me if the sample is ready to read?",
        ),
        (
            "GaugeUnit",
            "is_data_not_ready",
            "Check if the data is not ready.",
            "$ 怎么判断数据是否已就绪？",
        ),
        (
            "GaugeUnit",
            "is_data_ready",
            "Check if the data is not ready.",
            "Which $ method tells me if the sample is ready to read?",
        ),
        (
            "GaugeUnit",
            "start_periodic_reading",
            "Stop periodic reading and clear the buffer.",
            "Which $ method starts periodic readings?",
        ),
        (
            "GaugeUnit",
            "read_data_ready_count",
            "Read the number of data ready events.",
            "$ 怎样判断数据是否就绪？",
        ),
    ],
)
def test_conflicting_declarations_and_similarly_named_fields_are_not_proof(
    db, owner, method, explanation, question
):
    verify(db, owner, [(method, explanation)], question)


@pytest.mark.parametrize(
    "phrase, supported",
    [
        ("RTC 能不传参数读取时区吗？", True),
        ("RTC 不传参数怎么获取时区？", True),
        ("How do I read the time zone on RTC with no arguments?", True),
        ("RTC 能不传参数设置时区吗？", False),
        ("RTC 不传参数怎么设置时区？", False),
        ("Can I set the RTC time zone with no arguments?", False),
        ("RTC Pro 如何不传参数设置时区？", False),
    ],
)
def test_omission_works_the_same_on_hardware_and_does_not_authorize_a_setter(db, phrase, supported):
    page = add(
        db,
        "clock",
        "### RTC.timezone([zone])\n\nWith no argument, return the time zone. To set it, pass a string.",
        family="hardware",
        subject="RTC",
    )
    result = search(db, [page], phrase)
    assert {r["heading"] for r in result} == ({"RTC.timezone([zone])"} if supported else set())


def test_empty_call_requires_one_authorized_current_declaration(db):
    getter = "### TraceUnit.speed([value])\n\nWith no argument, return the speed."
    page = add(db, "reference", getter, subject="TraceUnit", family="unit")
    sample = add(db, "sample", getter, subject="TraceUnit", family="unit", role="example")
    other = add(db, "alternate", getter.replace("return", "reset"), subject="TraceUnit", family="unit")
    query = "Which TraceUnit method reads the speed with no arguments?"
    for allowed in ([], [sample], [page | {"indexed_revision": 0}], [other], [page, other]):
        assert not search(db, allowed, query)
    assert {r["citation"]["asset_id"] for r in search(db, [page, sample], query)} == {"reference"}
