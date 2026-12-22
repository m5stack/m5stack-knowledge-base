"""Unfamiliar classes with intentionally unrelated document titles."""

import sqlite3

import pytest

from kb import knowledge, uiflow, uiflow_lookup


@pytest.fixture
def index():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)
    yield db
    db.close()


def add(db, sid, text, **meta):
    asset = {
        "asset_id": sid,
        "doc_id": "d" + sid,
        "revision": 1,
        "collection": "uiflow2-docs",
        "role": "api_reference",
        "product": "UIFlow2",
        "subject": "Signal Suite",
        "family": "software",
        "locale": "en",
        "source_rev": "trial",
        "path_in_repo": sid + ".md",
        "path": sid + ".md",
        **meta,
    }
    source = f"# {asset['subject']}\n\n{text}\n"
    knowledge.publish(db, asset, knowledge.parse(asset, source.encode()))
    return asset


def search(db, docs, question):
    return knowledge.query(db, docs, {"q": f"UIFlow2 {question}", "limit": 3}, "search")["results"]


READ = "### `SignalProbe.get_voltage()`\n\nRead the voltage."


def test_owner_with_spaces_is_bound_to_the_whole_authorized_declaration(index):
    page = add(
        index,
        "sense",
        READ + "\n\n### `BackupProbe.get_voltage()`\n\nRead the voltage.",
    )
    other = add(index, "archive", READ.replace("voltage", "current"))
    for name in ("SignalProbe", "Signal Probe"):
        result = search(index, [page], f"{name} 怎么读取电压？")
        assert result and {r["heading"] for r in result} == {"SignalProbe.get_voltage()"}
        assert result[0]["citation"]["line_start"] == 5
        assert not search(index, [page], f"{name} 怎么写入电压？")
    assert not search(index, [other], "Signal Probe 怎么读取电压？")
    assert not search(index, [page, other], "Signal Probe 怎么读取电压？")


@pytest.mark.parametrize(
    "name",
    ["Signal probe", "Sign Al Probe", "Signal Probe V3", "Signal Probe Plus", "Signal Probe X47"],
)
def test_spelling_does_not_drop_case_or_versions(index, name):
    page = add(index, "sense", READ)
    assert not search(index, [page], f"{name} 怎么读取电压？")


def test_spelling_keeps_title_and_class_constraints(index):
    page = add(index, "sense", READ)
    manual = add(index, "manual", READ, role="example")
    separate = add(index, "board", READ, subject="Signal", family="unit")
    edition = add(
        index,
        "edition",
        READ.replace("SignalProbe", "SignalUnit"),
        subject="Signal Pro Unit",
        family="unit",
    )
    assert not search(index, [manual], "Signal Probe 怎么读取电压？")
    assert not search(index, [page, separate], "Signal Probe 怎么读取电压？")
    assert not search(index, [edition], "Signal Unit 怎么读取电压？")


def test_spelling_does_not_turn_body_mentions_into_owner_matches(index):
    prose = add(index, "prose", "### Alternative.get_voltage()\n\nCall SignalProbe.get_voltage().")
    assert not search(index, [prose], "Signal Probe 怎么读取电压？")


def test_acronym_and_hardware_subterm_in_a_spaced_owner(index):
    page = add(index, "sensor", READ.replace("SignalProbe", "ADCProbe"))
    bus = add(index, "bus", "## ADC", family="hardware", subject="ADC")
    result = search(index, [bus, page], "How do I read the voltage on ADC Probe?")
    assert result and {r["heading"] for r in result} == {"ADCProbe.get_voltage()"}
    assert not search(index, [page, bus], "Adc Probe 怎么读取电压？")


CONFIG = """### `SignalProbe.route(port, delay=0)`

Configure the port.

- param int port: Select the output (1 to 4).

- param int delay: Delay in milliseconds (0-200).

```python
SignalProbe.route(1, delay=10)
```"""


@pytest.mark.parametrize(
    "question,line",
    [
        ("SignalProbe.route 的 port 参数取值范围是多少？", 7),
        ("SignalProbe.route 里 delay 能不能填 0？", 9),
        ("SignalProbe.route 支持把 port 写成 5 吗？", 7),
        ("What is the valid range for delay in SignalProbe.route?", 9),
    ],
)
def test_explicit_parameter_range_uses_the_field_not_an_example(index, question, line):
    sibling = CONFIG.replace("route", "route_next")
    page = add(index, "args", CONFIG + "\n\n" + sibling)
    results = search(index, [page], question)
    assert results and results[0]["citation"]["line_start"] == line
    assert {r["citation"]["line_start"] for r in results} <= {3, line}
    assert not search(index, [page], question.replace("SignalProbe", "SignalProbePro"))


@pytest.mark.parametrize(
    "question",
    [
        "SignalProbe.route(port, delay=0) 的 port 取值范围是多少？",
        "SignalProbe.route(port, delay=0) 的 unknown 有哪些取值？",
        "SignalProbe.route(1, delay=10) 里 delay 参数最大值是多少？",
        "SignalProbe.route（port, delay=(0, 1)） 的 port 能不能填 0？",
        "What is the valid range for port in SignalProbe.route(port, delay=0)?",
        "请问 `SignalProbe.route(port, delay=0)` 的 `port` 取值范围是多少？",
        "SignalProbe.route(port, delay=0) 的 port 取值范围是？",
        "SignalProbe.route(port, delay=0) 的 Port 取值范围是多少？",
        "What's the allowed range for port in `SignalProbe.route(1, delay=10)`?",
    ],
)
def test_pasted_arguments_ask_for_the_parameter_not_an_example(index, question):
    page = add(index, "args", CONFIG.replace("(1 to 4)", ""))
    assert uiflow.explicit("UIFlow2 " + question)
    answer = knowledge.query(index, [page], {"q": "UIFlow2 " + question, "limit": 1}, "search")
    assert answer["outcome"] == "ambiguous" and not answer["results"]
    assert "括号" in answer["clarification"] and "参数" in answer["clarification"]
    assert "delay=0" not in answer["clarification"]
    assert not search(index, [page], "SignalProbe.route() 的 port 取值范围是多少？")
    found = search(index, [page], "SignalProbe.route() 的 delay 取值范围是多少？")
    assert found[0]["citation"]["line_start"] == 9


def test_ordinary_call_and_tutorial_are_not_parameter_ranges(index):
    page = add(index, "args", CONFIG)
    for question in (
        "SignalProbe.route(1, delay=10)",
        "SignalProbe.route(1) 示例教程下载",
        "SignalProbe.route(1) 调整范围教程下载",
        "SignalProbe.set_range(10)",
        "SignalProbe.maximum(10)",
        'SignalProbe.write("取值范围")',
        "What does SignalProbe.range(10) return?",
    ):
        assert uiflow_lookup.parameter_bounds(index, {"args": page}, question) is None


@pytest.mark.parametrize(
    "question,line",
    [
        ("SignalProbe 的 port 取值范围是多少？", 7),
        ("SignalProbe delay 的范围", 9),
        ("SignalProbe 里 delay 可以填多少？", 9),
        ("What is the allowed range for delay in SignalProbe?", 9),
    ],
)
def test_argument_without_verb_needs_one_current_method(index, question, line):
    page = add(index, "probe", CONFIG)
    extra = add(index, "private", CONFIG.replace("route", "stop"))
    assert uiflow.explicit("UIFlow2 " + question)
    assert uiflow.unsupported_api("UIFlow3 " + question)
    hits = search(index, [page], question)
    assert hits and hits[0]["citation"]["line_start"] == line
    assert {h["citation"]["line_start"] for h in hits} <= {3, line}
    # Another visible declaration changes the answer. A prior query must not
    # populate an owner-wide cache that could disclose an excluded method.
    response = knowledge.query(index, [page, extra], {"q": "UIFlow2 " + question, "limit": 3}, "search")
    assert response["outcome"] == "ambiguous" and not response["results"]
    assert "SignalProbe.route、SignalProbe.stop" in response["clarification"]
    assert "替换" in response["clarification"] and "参数名" in response["clarification"]
    assert search(index, [page], question) == hits


@pytest.mark.parametrize(
    "suffix",
    [
        "\n\n### SignalProbe.repeat(port)\n\nAnother method.",
        "\n\n### SignalProbe.repeat\n\n- param int port: Destination.",
        "\n\n### SignalProbe.repeat\n\n- param int port: Destination (1 to 4).",
        "\n\n### SignalProbe.repeat\n\n- param int port: Destination (2 to 8).",
    ],
)
def test_other_overloads_can_lack_bounds(index, suffix):
    page = add(index, "probe", CONFIG + suffix)
    assert not search(index, [page], "SignalProbe 的 port 参数范围是多少？")
    assert search(index, [page], "SignalProbe.route 的 port 参数范围是多少？")


@pytest.mark.parametrize(
    "question",
    [
        "SignalProbe 的 index 取值范围是多少？",
        "SignalProbe port_id 的范围",
        "SignalProbeV3 的 port 有效范围",
        "What is the range for port in SignalPROBE?",
    ],
)
def test_unknown_owner_or_parameter_asks_for_the_declaration(index, question):
    page = add(index, "probe", CONFIG)
    answer = knowledge.query(index, [page], {"q": "UIFlow2 " + question, "limit": 3}, "search")
    assert answer["outcome"] == "ambiguous" and not answer["results"]
    assert "类名.方法名" in answer["clarification"]


def test_unrelated_range_questions_do_not_become_parameter_requests():
    for q in (
        "SignalProbe 下载文件的范围",
        "SignalProbe.delay 取值范围",
        "USB port 的范围",
        "其他手册的 SignalProbe port 的范围",
        "SignalProbe 还有 delay 和 port 的范围",
        "SignalProbeOldport的范围",
        "SignalProbe port 范围并给出例子",
    ):
        assert uiflow_lookup.parameter_request(q) is None


def test_large_class_can_put_the_only_declaration_after_many_unrelated_entries(index):
    pad = "\n\n".join(
        f"### SignalProbe.read_{i}(delay)\n\n- param int delay: Wait time (0-8)." for i in range(280)
    )
    page = add(index, "probe", pad + "\n\n" + CONFIG)
    docs = {"probe": page}
    query = "SignalProbe 的 port 参数范围是多少?"
    focus = uiflow_lookup.parameter_bounds(index, docs, query)
    assert focus.method == "SignalProbe.route"
    assert search(index, [page], query)[0]["snippet"].endswith("(1 to 4).")
    docs["more"] = add(index, "more", "### SignalProbe.stop(port)")
    assert not uiflow_lookup.parameter_bounds(index, docs, query).pages


def test_inconsistent_declaration_is_not_a_choice_or_proof_of_another_method(index):
    extra = "### SignalProbe.start(speed)\n\n- param int port: Input port (1-8)."
    page = add(index, "probe", CONFIG + "\n\n" + extra)
    q = "UIFlow2 SignalProbe 的 port 有效范围"
    reply = knowledge.query(index, [page], {"q": q, "limit": 3}, "search")
    assert reply["outcome"] == "ambiguous" and not reply["results"]
    assert "SignalProbe.start" not in reply["clarification"]
    assert not search(index, [page], "SignalProbe.start 的 port 有效范围")


@pytest.mark.parametrize(
    "question,index_in_group",
    [
        ("PanelUnit.set_lamp 的 level 取值范围是多少？", 1),
        ("PanelUnit.set_lamp 的 num 取值范围是多少？", 0),
        ("PanelUnit.set_lamp 里 level 参数可以填哪些值？", 1),
        ("What is the valid range for level in PanelUnit.set_lamp?", 1),
    ],
)
def test_grouped_parameters_preserve_only_the_requested_declaration(index, question, index_in_group):
    params = ["- param int num: Lamp index (0-7).", "- param int level: Intensity (0-255)."]
    page = add(index, "panel", "### PanelUnit.set_lamp(num, level)\n\n" + "\n".join(params))
    assert uiflow.explicit("UIFlow2 " + question)
    assert uiflow.unsupported_api("UIFlow3 " + question)
    hit = search(index, [page], question)[0]
    assert hit["snippet"] == params[index_in_group]
    assert hit["citation"]["line_start"] == hit["citation"]["line_end"] == 5 + index_in_group
    assert {"bm25_title", "bm25_content"} <= hit["scores"].keys()


def test_range_question_keeps_file_suffix_and_line_boundaries(index):
    assert not uiflow.explicit("UIFlow2 Other.pdf 的 level 取值范围是多少？")
    assert not uiflow.explicit("UIFlow2 SignalProbe.route 第一个参数范围是多少？")
    page = add(
        index,
        "args",
        CONFIG.replace("\n\n- param int delay", "\n![diagram](plot.png)\n- param int delay"),
    )
    assert not search(index, [page], "SignalProbe.route 的 delay 取值范围是多少？")


def test_parameter_lookup_across_tutorials_and_api_via_http_and_mcp(store, admin, monkeypatch):
    from kb.app import create_app
    from kb.center import CENTER
    from kb.db import transaction
    from kb.worker import run
    from tests.test_center_api import item, tool
    from tests.test_lan import HOST, session
    from tests.test_models import seed

    api = "uiflow2-docs"
    first = "- param int num: Lamp index (0-7)."
    second = "- param int brightness: Intensity (0-255)."
    seed(
        store,
        f"# Panel\n\n### PanelUnit.set_led_brightness(num, brightness)\n\n{first}\n{second}",
        collection=api,
        product="UIFlow2",
        family="unit",
        role="api_reference",
        locale="en",
        subject="Panel Unit",
    )
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (CENTER,))
    item(store, "zh_CN/uiflow2/overview.md", "# UIFlow2 教程\n\nPanelUnit.set_led_brightness 示例。")
    assert run(store, once=True) == {"ready": 1}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{CENTER},{api}")
    q = "UIFlow2 PanelUnit.set_led_brightness 的 brightness 取值范围是多少？"
    with session(create_app(store)) as h:
        for opts in ({}, {"collections": [api]}):
            for field in ("brightness", "unknown"):
                pasted = q.replace(" 的 brightness", f"(num, brightness) 的 {field}")
                args = dict(q=pasted, limit=1, retrieval="local", **opts)
                answer = h.post("/api/v1/search", json=args).raise_for_status().json()
                assert answer == tool(h, "search", **args)
                assert answer["outcome"] == "ambiguous" and not answer["results"]
                assert "括号" in answer["clarification"]
        for question, expected, number in [
            (q, second, 6),
            (q.replace("的 brightness", "的 num"), first, 5),
        ]:
            for opts in ({}, {"collections": [api]}):
                args = dict(q=question, limit=1, context_chars=800, **opts)
                answer = h.post("/api/v1/search", json=args).raise_for_status().json()
                assert answer == tool(h, "search", **args)
                row = answer["results"][0]
                cite = row["citation"]
                assert {"title", "content", "bm25_title", "bm25_content"} <= row["scores"].keys()
                assert cite["collection"] == api and row["snippet"] == expected
                assert cite["line_start"] == cite["line_end"] == number
                pin = {k: cite[k] for k in ("doc_id", "asset_id", "revision")}
                read = tool(h, "search", read=dict(pin, line=number, limit=len(expected)))["read"]
                assert read["text"] == expected
        for bad in (q.replace("的 brightness", "的 distance"), q.replace("PanelUnit", "OtherUnit")):
            assert not tool(h, "search", q=bad)["results"]
        shorthand = q.replace(".set_led_brightness", "")
        for opts in ({}, {"collections": [api]}):
            for field in ("brightness", "index"):
                args = dict(q=shorthand.replace("brightness", field), limit=1, **opts)
                answer = h.post("/api/v1/search", json=args).raise_for_status().json()
                assert answer == tool(h, "search", **args)
                if field == "index":
                    assert answer["outcome"] == "ambiguous" and answer["results"] == []
                    assert "参数" in answer["clarification"]
                else:
                    assert answer["results"][0]["snippet"] == second
        assert not tool(h, "search", q=q, filters={"locale": "zh_CN"})["results"]
        for row in tool(h, "search", q=q, collections=[CENTER])["results"]:
            assert row["citation"]["collection"] == CENTER
    monkeypatch.setenv("KB_LAN_COLLECTIONS", CENTER)
    with session(create_app(store)) as h:
        assert h.post("/api/v1/search", json={"q": q, "collections": [api]}).status_code == 403
        assert all(r["citation"]["collection"] == CENTER for r in tool(h, "search", q=q)["results"])


@pytest.mark.parametrize(
    "text",
    [
        CONFIG.replace("(1 to 4)", ""),
        CONFIG.replace("int port:", "int port_count:"),
        CONFIG.replace("(port, delay=0)", "(slot, delay=0)"),
        CONFIG + "\n\n- param int port: alternate port range 2 to 7.",
        CONFIG + "\n\n" + CONFIG,
    ],
)
def test_unproved_parameter_refuses_a_near_field_or_conflict(index, text):
    page = add(index, "args", text)
    assert not search(index, [page], "SignalProbe.route 的 port 取值范围是多少？")


def test_unnamed_arguments_are_not_reconstructed(index):
    page = add(index, "args", CONFIG)
    assert not search(index, [page], "SignalProbe.route 的 priority 参数可以填哪些值？")
    assert not search(index, [page], "SignalProbe.route 的 portid 参数最多能填几？")
    direct = search(index, [page], "SignalProbe.route")
    assert direct and direct[0]["citation"]["line_start"] == 3
    for q in (
        "SignalProbe.route 第一个参数范围是多少？",
        "SignalProbe.route 的 port 设为 0 后怎么启动？",
        "SignalProbe.route 的 port 和 delay 取值范围是多少？",
        "SignalProbe.route 的 port 2",
        "SignalProbe.route 的 port2",
    ):
        assert uiflow_lookup.parameter_bounds(index, {"args": page}, q) is None
    assert not uiflow.explicit("UIFlow2 SignalProbe.route 第一个参数范围是多少？")


def test_declared_parameter_can_lack_a_signature_but_not_an_owner(index):
    page = add(index, "args", CONFIG.replace("(port, delay=0)", ""))
    q = "SignalProbe.route 的 port 取值范围是多少？"
    assert search(index, [page], q)[0]["citation"]["line_start"] == 7
    assert not search(index, [page], q.replace("port", "port_id"))
    assert not search(index, [dict(page, role="example")], q)
    assert not search(index, [dict(page, indexed_revision=3)], q)
    other = add(index, "other", CONFIG.replace("SignalProbe", "OtherSignal"))
    assert not search(index, [other], q)


def test_qualified_scope_never_combines_revisions_or_inherits_a_foreign_range(index):
    en = add(index, "en", CONFIG, path_in_repo="probe.rst")
    zh = add(
        index,
        "zh",
        CONFIG.replace("1 to 4", "1 到 4").replace("0-200", "0~200"),
        locale="zh_CN",
        path_in_repo="probe.rst",
    )
    q = "SignalProbe.route 的 port 最多能填多少？"
    found = search(index, [en, zh], q)
    assert found and {r["citation"]["asset_id"] for r in found} == {"en", "zh"}
    assert not search(index, [en, dict(zh, source_rev="other")], q)
    assert not search(index, [en, dict(zh, path_in_repo="different.rst")], q)
    disagree = add(
        index, "conflict", CONFIG.replace("1 to 4", "2 到 5"), locale="zh_CN", path_in_repo="probe.rst"
    )
    assert not search(index, [en, disagree], q)
    assert {r["citation"]["asset_id"] for r in search(index, [en], q)} == {"en"}


def test_a_formal_parameter_and_a_prose_only_signature_are_distinct(index):
    standard = add(index, "std", CONFIG)
    prose_only = add(
        index, "p", "### `SignalProbe.read(delay=0)`\n\nNegative values of delay raise an error."
    )
    assert (
        uiflow_lookup.parameter_bounds(
            index, {"p": prose_only}, "SignalProbe.read 的 delay 允许填负数吗？"
        )
        is None
    )
    assert not search(index, [standard, prose_only], "SignalProbe.read 的 port 允许填负数吗？")
    assert uiflow_lookup._bounds("0, 2, 4, or 6") == uiflow_lookup._bounds("0、2、4 或 6")
    assert uiflow_lookup._bounds("0, 2, 4, or 6") != uiflow_lookup._bounds("0、2、4 或 7")
    assert uiflow_lookup._bounds("-3 到 4") == uiflow_lookup._bounds("-3~4")
    assert uiflow_lookup._bounds("1 to 2") != uiflow_lookup._bounds("-1 to 2")
    assert uiflow_lookup._bounds("0, 2, 4") != uiflow_lookup._bounds("0-4")


@pytest.fixture
def meter(index):
    calls = {
        "get_voltage": "Get the voltage.",
        "set_voltage": "Set the voltage.",
        "save_voltage": "Save the voltage.",
        "get_mode": "Get the mode.",
        "get_next_character": "Get the next character from the buffer.",
        "get_previous_character": "Get the previous character.",
        "get_next_string": "Get the next value as a string.",
        "next_page": "Go to the next page.",
        "get_spo2": "Get the SpO2 reading.",
    }
    source = "\n\n".join(
        f"### PulseMeter.{name}()\n\n{description}" for name, description in calls.items()
    )
    return add(index, "meter", source)


@pytest.mark.parametrize(
    ("question", "method"),
    [
        ("我想取电压", "get_voltage"),
        ("在哪取电压", "get_voltage"),
        ("想取模式", "get_mode"),
        ("我需要取血氧饱和度", "get_spo2"),
        ("从缓冲区取下一个字符", "get_next_character"),
        ("拿出上一个字符", "get_previous_character"),
        ("把下一个值读成字符串", "get_next_string"),
        ("切换到下一页", "next_page"),
        ("怎么写入电压", "set_voltage"),
        ("怎样保存电压", "save_voltage"),
    ],
)
def test_spoken_read_keeps_the_property_and_direction(index, meter, question, method):
    rows = search(index, [meter], "PulseMeter " + question)
    assert rows and {r["heading"] for r in rows} == {f"PulseMeter.{method}()"}


@pytest.mark.parametrize(
    "question",
    [
        "想取消读取电压",
        "从缓冲区取上一个字符",
        "把下一个值读成字符串并保存",
        "要取电压，不是要设置电压",
        "想取电压随后取模",
        "怎么把电压取反",
        "想取整电压",
        "不要取电压",
        "不需要取电压",
        "读取电压后再设置电压",
        "需要取电压后调整它",
        "想取电压并保存",
        "我想取电压和转速",
        "只在离线时才想取电压",
        "V99 想取电压",
    ],
)
def test_an_ordinary_read_does_not_prove_an_extra_operation(index, meter, question):
    assert not search(index, [meter], "PulseMeter " + question)


def test_short_reads_do_not_open_the_mixed_collection_route(index, meter):
    query = "UIFlow2 PulseMeter 我想取电压"
    assert not uiflow.explicit(query)
    foreign = dict(meter, collection="products-docs")
    assert uiflow.operation_focus(index, {"m": meter, "other": foreign}, query) is None
    hidden = add(index, "other", "### Gauge.get_voltage()\n\nGet the voltage.")
    assert not search(index, [hidden], "PulseMeter 我想取电压")
    assert not search(index, [meter], "PulseMeter 我想取温度")


@pytest.mark.parametrize(
    "question,description,unrelated",
    [
        ("罗盘朝向的读数用哪个方法取？", "Read the compass heading.", "Read the compass status."),
        ("电压的读数用什么函数取？", "Read the voltage.", "Read the current."),
        ("如何查看累计用了多少度电？", "Read accumulated energy in kWh.", "Read power in kW."),
        ("怎么读取累计千瓦时？", "读取累计电量，单位为 kWh。", "读取瞬时功率。"),
        (
            "怎么读到换行符就返回一行？",
            "Read a line ending in a newline.",
            "Read a byte after the newline.",
        ),
        ("一直读到换行符就返回这一行？", "读取一行，以换行符结尾。", "读取换行符。"),
    ],
)
def test_reading_phrases_require_evidence(index, question, description, unrelated):
    page = add(index, "supported", "### TestReader.get_sample()\n\n" + description)
    other = add(index, "unrelated", "### TestReader.get_sample()\n\n" + unrelated)
    rows = search(index, [page], "TestReader " + question)
    assert rows and {row["heading"] for row in rows} == {"TestReader.get_sample()"}
    assert not search(index, [other], "TestReader " + question)


@pytest.mark.parametrize(
    "question",
    [
        "传感器的磨损等级用哪个方法读取？",
        "传感器的标定次数用哪个方法取？",
        "传感器的磨损等级的读数用哪个方法取？",
        "如何读取传感器的磨损等级？",
    ],
)
def test_reading_phrase_does_not_mask_an_unknown_property(index, question):
    page = add(index, "meter", "### TestReader.get_sample()\n\n读取传感器的电压。")
    assert not search(index, [page], "TestReader " + question)


@pytest.mark.parametrize(
    "question,expected",
    [
        ("累计用了多少度电，哪个方法能查？", "energy"),
        ("怎么读取累计电量？", "energy"),
        ("怎样获取累计用电量？", "energy"),
        ("哪个方法能读取累计耗电量？", "energy"),
        ("如何读取电量？", "level"),
        ("累计用了多少元电费，哪个方法能查？", None),
        ("如何读取累计税费？", None),
        ("怎么获取累计用电量的电费？", None),
        ("怎么读取累计电量的校准批号？", None),
        ("如何读取累计故障次数？", None),
    ],
)
def test_energy_is_not_a_fee_or_battery_level(index, question, expected):
    page = add(
        index,
        "supply",
        "### SupplyMeter.get_energy()\n\nRead the accumulated energy in kWh.\n\n"
        "### SupplyMeter.get_level()\n\nRead the battery level.",
    )
    assert uiflow.explicit("UIFlow2 SupplyMeter " + question)
    hits = search(index, [page], "SupplyMeter " + question)
    assert {h["heading"] for h in hits} == ({f"SupplyMeter.get_{expected}()"} if expected else set())


@pytest.mark.parametrize(
    "question,expected",
    [
        ("获取罗盘的读数用什么方法？", "compass"),
        ("获取罗盘的标定次数用什么方法？", None),
        ("怎样读取一行数据？", "line"),
        ("怎么获取行数？", "rows"),
    ],
)
def test_reading_phrases_preserve_word_boundaries(index, question, expected):
    page = add(
        index,
        "reader",
        "### TestReader.get_compass()\n\nRead the compass heading.\n\n"
        "### TestReader.get_line()\n\nRead one line ending in a newline.\n\n"
        "### TestReader.get_rows()\n\nRead the row count.",
    )
    hits = search(index, [page], "TestReader " + question)
    assert {h["heading"] for h in hits} == ({f"TestReader.get_{expected}()"} if expected else set())


def test_cumulative_measurement_needs_explicit_support(index):
    page = add(index, "now", "### TestReader.get_energy()\n\nRead energy in kWh.")
    total = add(index, "total", "### TestReader.get_total()\n\nRead cumulative energy in kWh.")
    question = "TestReader 如何读取累计能量？"
    assert not search(index, [page], question)
    result = search(index, [page, total], question)
    assert {r["heading"] for r in result} == {"TestReader.get_total()"}


def test_cumulative_measurement_cannot_fall_back_to_board_battery(index):
    power = add(
        index,
        "power",
        "### Power.getBatteryLevel()\n\nOn Orchid, read the battery level.",
        subject="Power",
        family="system",
    )
    assert search(index, [power], "Orchid 如何读取电量？")
    assert not search(index, [power], "Orchid 如何读取累计电量？")
    assert not search(index, [power], "Orchid 如何读取累计用电量的校准批号？")
