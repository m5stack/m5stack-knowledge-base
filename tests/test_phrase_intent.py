"""Two questions about a synthetic product page, with local-only retrieval."""

import pytest

from tests.test_models import PRODUCTS, seed

NAME = "Magnolia Q4"
SPEC = f"# {NAME}\n\n## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n"


@pytest.fixture
def page(store, client, key):
    user = key(scopes=["search"], search_collections=[PRODUCTS])

    def publish(rows):
        seed(store, SPEC + rows, product=NAME)

        def ask(question, mode="search", **options):
            args = dict(q=NAME + " " + question, retrieval="local", **options)
            response = client.post("/api/v1/" + mode, json=args, headers=user)
            assert response.status_code == 200, response.text
            rpc = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": mode, "arguments": args},
            }
            actual = client.post("/mcp", json=rpc, headers=user).json()
            assert actual["result"]["structuredContent"] == response.json()
            return response.json()

        return ask

    return publish


ROWS = (
    "| 外壳材质 | 聚碳酸酯 |\n| 电池接口 | JST-X |\n| 电池容量 | 390 mAh |\n"
    "| 通信协议 | XR |\n| 外壳 | ABS |\n| LED 颜色 | 青色 |\n"
    "| Enclosure material | polycarbonate |\n| Battery connector | JST-X |\n"
    "| Charging port | Type-Z |\n| 工作电流 | 5 V 30 mA |\n| 待机电流 | 5 V 10 μA |\n"
    "| 接收灵敏度 | -89 dBm |\n| 输入电压 | 5 V |\n| 电源及信号隔离芯片 | QR100 |\n"
    "| 显示屏 | LCD |\n| 发射频率 | 42 mA |\n"
)


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_companion_does_not_erase_second_question(store, client, key, mode):
    other = "uiflow2-docs"
    seed(store, SPEC + ROWS, product=NAME)
    seed(store, "# API\n\nExample code.", key="api", collection=other, product=NAME)
    headers = key(scopes=["search"], search_collections=[PRODUCTS, other])

    def ask(query, **options):
        args = {"q": NAME + " 的" + query, "retrieval": "local", **options}
        http = client.post("/api/v1/" + mode, json=args, headers=headers)
        assert http.status_code == 200
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": mode, "arguments": args},
        }
        mcp = client.post("/mcp", json=rpc, headers=headers)
        assert mcp.json()["result"]["structuredContent"] == http.json()
        return http.json()

    for query in ("电池接口是什么？备用接口是什么？", "备用接口和电池接口分别是什么？"):
        answer = ask(query)
        assert answer["outcome"] == "insufficient_evidence"
        assert answer["coverage"]["missing_attributes"] == {NAME: ["备用接口"]}
        assert [item["value"] for item in answer["results"]] == ["JST-X"]
        scoped = ask(query, collections=[PRODUCTS])
        for name in ("outcome", "coverage", "results"):
            assert answer[name] == scoped[name]
        assert not ask(query, collections=[other])["results"]
    pair = ask("外壳材质是什么？电池接口是什么？")
    assert [item["value"] for item in pair["results"]] == ["聚碳酸酯", "JST-X"]
    assert pair["outcome"] == "found"
    assert [item["value"] for item in ask("电池接口是什么？")["results"]] == ["JST-X"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_each_question_binds_a_whole_label(page, mode):
    ask = page(ROWS)
    for q, lines in (
        ("外壳材质和电池接口分别是什么？", [7, 8]),
        ("外壳材质是什么，电池接口是什么？", [7, 8]),
        ("外壳材质是啥？电池接口呢？", [7, 8]),
        ("外壳材质是什么？那电池接口呢？", [7, 8]),
        ("电池接口是什么；通信协议呢？", [8, 10]),
        ("电源及信号隔离芯片是什么？电池接口是什么？", [8, 20]),
        ("接收灵敏度是多少？外壳材质是什么？", [7, 18]),
        ("外壳材质是什么？输入电压几伏？", [7, 19]),
        ("工作电流是多少？电池接口是什么？工作电流是多少？", [8, 16]),
        ("LED 颜色是什么？工作电流多少毫安？", [12, 16]),
        ("What is the enclosure material and what is the battery connector?", [13, 14]),
        ("What is the enclosure material? What's the battery connector?", [13, 14]),
        ("What is the enclosure material, and what is the charging port?", [13, 15]),
        ("What is the enclosure material? 电池接口是什么？", [8, 13]),
        ("What is the battery connector? What is the battery capacity?", [9, 14]),
    ):
        answer = ask(q, mode)
        assert answer["outcome"] == "found", q
        assert [r["citation"]["line_start"] for r in answer["results"]] == lines, q
        assert all(r["type"] == "fact" and r["citation"]["column"] == 2 for r in answer["results"])
        assert "missing_attributes" not in answer["coverage"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_constraints_and_coverage_are_local_to_each_question(page, mode):
    ask = page(ROWS)
    for q in ("工作电流是多少？待机电流是多少？", "工作电流多少毫安，待机电流多少微安？"):
        answer = ask(q, mode, limit=1)
        assert answer["outcome"] == "found" and answer["total"] == 2, q
        assert [r["value"] for r in answer["results"]] == ["5 V 30 mA"]
    for q, value, missing in (
        ("工作电流多少微安，待机电流多少微安？", "5 V 10 μA", "current"),
        ("工作电流多少毫安？待机电流多少毫安？", "5 V 30 mA", "standby_current"),
        ("工作电流多少伏，待机电流多少微安？", "5 V 10 μA", "current"),
        ("外壳材质是什么，工作电流多少毫安时？", "聚碳酸酯", "current"),
        ("外壳材质是什么？保护级别是什么？", "聚碳酸酯", "保护级别"),
        ("电池接口是什么？发射频率是多少？", "JST-X", "发射频率"),
        ("电池接口是什么？备用接口是什么？", "JST-X", "备用接口"),
        (
            "What is the enclosure material? What is the battery terminal?",
            "polycarbonate",
            "battery terminal",
        ),
    ):
        answer = ask(q, mode)
        assert answer["outcome"] == "insufficient_evidence", q
        assert [r["value"] for r in answer["results"]] == [value]
        assert answer["coverage"]["missing_attributes"] == {NAME: [missing]}
    for q in (
        "外壳材质是什么？ZP9901 电池接口是什么？",
        "What is the charging port? What is ZP9901 display?",
    ):
        unknown = ask(q, mode)
        assert unknown["outcome"] != "found" and not unknown["results"]


def test_an_operating_point_is_checked_in_the_original_measurement(page):
    values = "5 V 30 mA / 12 V 25 mA"
    ask = page(f"| 工作电流 | {values} |\n| 电池接口 | JST-X |\n")
    complete = ask("电池接口是什么？12 V 时工作电流多少毫安？")
    assert complete["outcome"] == "found"
    current, connector = complete["results"]
    assert current["value"] == values and current["matched_condition"] == "12 V 25 mA"
    assert connector["value"] == "JST-X"
    wrong = ask("电池接口是什么？9 V 时工作电流多少毫安？")
    assert wrong["outcome"] == "insufficient_evidence"
    assert [r["value"] for r in wrong["results"]] == ["JST-X"]
    assert wrong["coverage"]["missing_attributes"] == {NAME: ["current"]}
    assert ask("电池接口是什么？工作电流多少毫安？")["outcome"] == "ambiguous"


def test_an_invalid_printed_reading_does_not_fall_back_to_a_matching_keyword(page):
    ask = page("| 工作电流 | 30 mW |\n| 电池容量 | 390 mAh |\n")
    answer = ask("工作电流是多少？电池容量是多少？")
    assert answer["outcome"] == "insufficient_evidence"
    assert [r["value"] for r in answer["results"]] == ["390 mAh"]
    assert answer["coverage"]["missing_attributes"] == {NAME: ["current"]}


def test_conflicting_observations_are_not_hidden_by_a_second_question(page):
    ask = page(ROWS + "| Flash | 2 MB |\n| SPI Flash | 4 MB |\n| 输入电压 | 12 V |\n")
    answer = ask("电池接口是什么？Flash 多大？")
    assert answer["outcome"] == "conflict"
    assert [r["value"] for r in answer["results"]] == ["JST-X", "2 MB", "4 MB"]
    duplicate = ask("电池容量是多少？输入电压是多少？")
    assert duplicate["outcome"] == "conflict"
    assert [r["value"] for r in duplicate["results"]] == ["390 mAh", "5 V", "12 V"]


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_an_independent_current_question_does_not_constrain_a_count(page, mode):
    ask = page("| 麦克风 | 双麦克风 |\n| 工作电流 | 5 V 30 mA |\n")
    for q in (
        "how many microphones and what is its operating current at 5V?",
        "what is its operating current at 5 V and how many microphones?",
        "麦克风有几个，5V 下工作电流多少？",
    ):
        result = ask(q, mode)
        assert result["outcome"] == "found", q
        assert [r["value"] for r in result["results"]] == ["双麦克风", "5 V 30 mA"]
    wrong = ask("how many microphones and what is its operating current at 12V?", mode)
    assert wrong["outcome"] == "insufficient_evidence"
    assert [r["value"] for r in wrong["results"]] == ["双麦克风"]
    assert wrong["coverage"]["missing_attributes"] == {NAME: ["current"]}
    for q in (
        "at 5 V, how many microphones and what is its operating current?",
        "at 5 V what is its operating current and how many microphones?",
        "how many microphones at 5 V and what is its operating current?",
        "how many microphones and operating current at 5 V?",
    ):
        result = ask(q, mode)
        assert result["outcome"] == "insufficient_evidence", q
        assert "microphone_count" in result["coverage"]["missing_attributes"][NAME], q


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_failed_measurement_label_cannot_complete_two_untyped_questions(page, mode):
    ask = page("| 通信频率范围 | 频道 A，频道 B |\n| 插座材质 | 塑料 |\n")
    for q in ("通信频率范围是什么？外壳颜色是什么？", "外壳颜色是什么？通信频率范围是什么？"):
        result = ask(q, mode)
        assert result["outcome"] == "insufficient_evidence"
        assert not result["results"]
        assert set(result["coverage"]["missing_attributes"][NAME]) == {"外壳颜色", "通信频率范围"}


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_whole_labels_keep_named_mode_lists_and_widths_with_time_units(page, mode):
    ask = page(
        "| 支持工作模式 | 有源触发 / 无源触发 |\n"
        "| 继电器通道数 | 2x (COM, NO 接口) |\n"
        "| 死区宽度 | 12 μs |\n"
        "| 脉冲宽度 | 0.5 ms |\n"
        "| 输出扭矩 | 2.7 kg·cm |\n"
    )
    for a, b, expected in (
        ("支持工作模式", "继电器通道数", [7, 8]),
        ("死区宽度", "输出扭矩", [9, 11]),
        ("脉冲宽度", "输出扭矩", [10, 11]),
    ):
        for q in (f"{a}是什么？{b}是什么？", f"{a}和{b}分别是什么？"):
            body = ask(q, mode)
            assert body["outcome"] == "found", q
            assert [r["citation"]["line_start"] for r in body["results"]] == expected
    for q in ("死区宽度多少毫米？输出扭矩是什么？", "脉冲宽度多少米？输出扭矩是什么？"):
        body = ask(q, mode)
        assert body["outcome"] != "found"
        assert not any("宽度" in item.get("attribute", "") for item in body["results"])


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_mode_names_and_timed_width_cannot_license_unrelated_readings(page, mode):
    ask = page(
        "| 工作模式 | 有负载 2 A / 无负载 1 A |\n"
        "| 外壳宽度 | 12 μs |\n"
        "| 脉冲宽度 | 8 mA |\n"
        "| 接口材质 | 铜 |\n"
    )
    for label in ("工作模式", "外壳宽度", "脉冲宽度"):
        body = ask(f"{label}是什么？接口材质是什么？", mode)
        assert body["outcome"] == "insufficient_evidence", label
        assert [r["value"] for r in body["results"]] == ["铜"]
