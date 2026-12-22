"""A related property in the requested class does not prove the operation."""

import sqlite3

import pytest

from kb import knowledge


@pytest.fixture
def manual():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def query(calls, question, owner="BenchProbe", hidden=""):
        doc = {
            "asset_id": "test",
            "doc_id": "test-doc",
            "revision": 1,
            "collection": "uiflow2-docs",
            "role": "api_reference",
            "product": "UIFlow2",
            "subject": "Bench reference",
            "family": "software",
            "locale": "zh_CN",
            "source_rev": "trial",
            "path_in_repo": "public.md",
            "path": "public.md",
        }
        source = "# Bench reference\n\n" + "\n\n".join(
            f"### {owner}.{leaf}()\n\n{body}" for leaf, body in calls.items()
        )
        knowledge.publish(db, doc, knowledge.parse(doc, source.encode()))
        if hidden:
            private = dict(
                doc, asset_id="other", doc_id="other-doc", path_in_repo="other.md", path="other.md"
            )
            knowledge.publish(db, private, knowledge.parse(private, hidden.encode()))
        wanted = {"q": f"UIFlow2 {owner} {question}", "limit": 3}
        hits = knowledge.query(db, [doc], wanted, "search")["results"]
        return {h["heading"] for h in hits}

    yield query
    db.close()


@pytest.mark.parametrize(
    "question,expected",
    [
        ("怎样设置传感器的磨损等级", None),
        ("想写入传感器磨损等级", None),
        ("传感器的磨损等级怎么调整", None),
        ("怎么设置控制器的磨损等级", None),
        ("在哪获取传感器的磨损等级", "get_wear"),
        ("我想读取传感器磨损等级", "get_wear"),
        ("如何修改传感器的标尺刻痕", "set_marks"),
        ("传感器的标尺刻痕怎么设置", "set_marks"),
        ("传感器的标尺刻痕应该如何修改", "set_marks"),
        ("传感器的磨损等级怎么查", "get_wear"),
        ("麻烦帮我读取一下传感器的磨损等级", "get_wear"),
        ("传感器的标尺刻痕的量产批次怎么设置", None),
        ("传感器的标尺刻痕的量产批次应该怎么改", None),
    ],
)
def test_unknown_property_cannot_match_the_device_alone(manual, question, expected):
    calls = {
        "get_wear": "读取传感器的磨损等级。",
        "set_marks": "设置传感器的标尺刻痕。",
        "set_offset": "设置控制器的偏移量。",
    }
    assert manual(calls, question) == ({f"BenchProbe.{expected}()"} if expected else set())


@pytest.mark.parametrize(
    "field,suffix",
    [
        ("固件哈希", "hash"),
        ("固件校验和", "checksum"),
        ("固件编号", "id"),
        ("firmware hash", "hash"),
        ("firmware checksum", "checksum"),
        ("firmware ID", "id"),
    ],
)
def test_firmware_identifier_is_a_property_not_a_flashing_guide(manual, field, suffix):
    from kb import uiflow

    question = f"如何读取{field}" if "固件" in field else f"How do I read the {field}?"
    assert uiflow.explicit(f"UIFlow2 BenchProbe {question}")
    calls = {"get_fw_version": "Get the firmware version."}
    assert not manual(calls, question)
    calls[f"get_firmware_{suffix}"] = f"Get the firmware {suffix}."
    assert manual(calls, question) == {f"BenchProbe.get_firmware_{suffix}()"}


@pytest.mark.parametrize(
    "topic",
    [
        "获取固件哈希的教程",
        "如何读取固件文件的校验和",
        "获取固件编号后如何烧录",
        "how do I read the firmware checksum from the file",
        "read the firmware hash before installation",
    ],
)
def test_firmware_installation_and_file_topics_remain_searchable(topic):
    from kb import uiflow

    assert not uiflow.explicit(f"UIFlow2 BenchProbe {topic}")


@pytest.mark.parametrize(
    "question,expected",
    [
        ("我要设置输入框宽度", "set_width"),
        ("怎么写入输入框边框宽度", "set_style_border_width"),
        ("How can I set the column width?", "set_column_width"),
        ("如何设置标题宽度", None),
        ("怎么调整行宽", None),
        ("怎么设置输入框边框高度", None),
    ],
)
def test_widget_and_subpart_are_separate_fields(manual, question, expected):
    calls = {
        "set_style_border_width": "设置输入框的边框宽度。",
        "set_column_width": "设置输入框内的列宽。",
        "set_width": "设置输入框的宽度。",
        "set_height": "设置输入框的高度。",
    }
    assert manual(calls, question) == ({f"BenchProbe.{expected}()"} if expected else set())


@pytest.mark.parametrize(
    "leaf,prose,question",
    [
        ("set_style_border_width", "设置输入框的边框宽度。", "如何设置输入框宽度"),
        ("set_column_width", "Set the column width.", "How do I set the width?"),
        ("set_temperature_offset", "Set the temperature offset.", "如何设置温度"),
        ("set_voltage_coefficient", "Set the voltage coefficient.", "How do I set the voltage?"),
        ("set_humidity_threshold", "Set the humidity threshold.", "怎么修改湿度"),
        ("set_interval", "Set the interval for measuring temperature.", "想写入温度"),
        ("set_pressure_rate", "Set the pressure sampling rate.", "如何写入气压"),
        ("set_voltage_both", "Set the output voltage for both channels.", "怎么设置输出电压"),
        ("get_current_coefficient", "获取当前系数。", "如何获取电流系数"),
    ],
)
def test_only_a_specialized_field_is_available(manual, leaf, prose, question):
    assert not manual({leaf: prose}, question)


@pytest.mark.parametrize(
    "leaf,prose,question",
    [
        ("set_temperature_offset", "Set the temperature offset.", "怎样修改温度偏移量"),
        (
            "set_voltage_coefficient",
            "Set the voltage coefficient.",
            "How do I set the voltage coefficient?",
        ),
        ("set_temperature", "Set the temperature.", "如何设置温度"),
        ("set_voltage_mv", "Set the voltage in millivolts.", "如何设置电压"),
        ("setCurrentValue", "Set the current value in amperes.", "如何设置电流"),
        ("set_voltage_both", "Set the output voltage for both channels.", "如何设置两个通道的输出电压"),
        ("get_current_coefficient", "获取电流系数。", "如何获取电流系数"),
    ],
)
def test_explicit_field_and_scope_still_work(manual, leaf, prose, question):
    assert manual({leaf: prose}, question) == {f"BenchProbe.{leaf}()"}


@pytest.mark.parametrize(
    "question,expected",
    [
        ("如何保存温度阈值到 EEPROM", "set_save_threshold"),
        ("How do I save the temperature threshold?", "set_save_threshold"),
        ("如何设置温度阈值", "set_temperature_threshold"),
        ("怎么保存温度", None),
        ("保存温度阈值到 Flash", None),
        ("保存温度阈值到云端", None),
        ("如何保存温度阈值并重启", None),
        ("如何保存湿度阈值", None),
        ("别保存温度阈值", None),
        ("如何先读取温度阈值再保存", None),
        ("保存温度阈值后如何修改", None),
    ],
)
def test_embedded_command_preserves_action_object_and_destination(manual, question, expected):
    calls = {
        "set_save_threshold": "Save the temperature threshold to EEPROM.",
        "set_temperature_threshold": "Set the temperature threshold.",
    }
    assert manual(calls, question) == ({f"BenchProbe.{expected}()"} if expected else set())


@pytest.mark.parametrize(
    "question,expected",
    [
        ("怎么让 Z 轴取反", "set_axis_z_invert"),
        ("怎样反转X轴", "set_axis_x_invert"),
        ("How do I invert the Z axis?", "set_axis_z_invert"),
        ("如何把输入反相", "invert"),
        ("如何读取输入反相", "invert"),
        ("如何把输出取反", None),
        ("How do I invert the Y-axis?", None),
        ("先读 X 轴再取反", None),
        ("仅当在线时把 Z 轴反转", None),
        ("不要反转 X 轴", None),
        ("如何反转X轴与Z轴", None),
        ("怎么把 X 轴取模", None),
    ],
)
def test_inversion_preserves_axis_direction_and_read_mode(manual, question, expected):
    calls = {
        "invert": "Read or set input invert.",
        "set_axis_z_invert": "Invert the Z-axis of the probe.",
        "set_axis_x_invert": "反转 X 轴。",
        "get_output_invert": "Read output invert.",
    }
    assert manual(calls, question) == ({f"BenchProbe.{expected}()"} if expected else set())


@pytest.mark.parametrize(
    "leaf,prose,question",
    [
        ("set_axis_z_invert", "Invert the Y-axis.", "如何反转Z轴"),
        ("set_axis_z_invert", "Invert the output.", "如何反转Z轴"),
        ("set_axis_z_invert", "Read the Z-axis inversion.", "如何反转Z轴"),
        ("set_axis_z_invert", "Invert the inputs except the Z-axis.", "如何反转Z轴"),
        ("set_axis_z_mapping", "Invert the Z-axis.", "如何反转Z轴"),
        ("set_input_invert", "Invert the output.", "怎么把输入反相"),
        ("invert", "Read output invert.", "怎么把输出取反"),
        ("set_save_threshold", "Set the save threshold.", "如何保存阈值"),
        ("set_save_threshold", "Use this value as a threshold.", "如何保存阈值"),
        ("set_save_threshold", "Save the current coefficient.", "如何保存阈值"),
        ("set_save_threshold", "将阈值暂存但不保存到 Flash。", "如何保存阈值"),
        ("set_save_threshold", "Save the threshold to flash.", "怎样设置阈值"),
        ("set_threshold", "Save the threshold to flash.", "如何保存阈值"),
    ],
)
def test_unsupported_or_conflicting_action_evidence(manual, leaf, prose, question):
    assert not manual({leaf: prose}, question)


def test_equally_supported_writes_are_not_disambiguated_by_order(manual):
    calls = {
        "set_save_threshold": "Save the temperature threshold.",
        "set_save_thresholds": "Save the temperature threshold.",
    }
    assert not manual(calls, "如何保存温度阈值")


@pytest.mark.parametrize(
    "question,expected",
    [
        ("How do I save voltage and current coefficients?", "set_save_coeff"),
        ("How do I change voltage and current coefficients?", None),
        ("怎么只保存电流系数", None),
        ("怎么保存电压系数", None),
        ("How do I save the current coefficient?", None),
        ("怎么保存电压和电流", None),
        ("如何保存电压和电流系数", "set_save_coeff"),
    ],
)
def test_single_field_does_not_authorize_a_second_write(manual, question, expected):
    calls = {
        "set_save_coeff": "Save voltage and current coefficients to flash.",
        "set_voltage_coeff": "Set the voltage coefficient.",
    }
    assert manual(calls, question) == ({f"BenchProbe.{expected}()"} if expected else set())


def test_hidden_declaration_and_visible_sibling_cannot_be_combined(manual):
    hidden = "# Hidden\n\n### BenchProbe.set_axis_z_invert()\n\nInvert the Z-axis."
    assert not manual({"set_axis_y_invert": "Invert the Y-axis."}, "如何反转 Z 轴", hidden=hidden)


def test_explicit_axis_requests_do_not_enable_an_unscoped_route():
    from kb import uiflow_lookup

    question = "BenchProbe How do I invert the Z axis?"
    assert not uiflow_lookup.intent(question)
    assert uiflow_lookup.intent(question, scoped=True)
