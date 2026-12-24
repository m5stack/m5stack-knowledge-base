"""One synthetic product per test. Only embedding and relevance votes are mocked."""

from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import models, vectors
from kb.app import create_app
from tests.test_models import PRODUCTS, seed, settings
from tests.test_semantic import Probe, ask

NAME = "Orchid R2"
SPEC = "## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n"
MODES = "## 实测电气性能\n\n| 工作模式 | 电流 (mA) |\n| --- | --- |\n"


@pytest.fixture
def page(store, tmp_path, admin, key):
    probe = Probe()
    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    user = key(scopes=["search"], search_collections=[PRODUCTS])
    with TestClient(create_app(replace(store, models=rt)), headers=user) as client:

        def publish(markdown, *, pick=""):
            # By default all candidates receive 0.98, the whole packet 0.99.
            probe.pick = pick
            seed(store, f"# {NAME}\n\n" + markdown, product=NAME)
            assert vectors.refresh(store, rt)["embedded"] > 0
            return client

        yield publish


def paired(client, query, mode="auto", limit=5):
    arguments = {"q": NAME + " " + query, "retrieval": mode, "limit": limit}
    http = ask(client, **arguments)
    rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "search", "arguments": arguments},
    }
    assert client.post("/mcp", json=rpc).json()["result"]["structuredContent"] == http
    return http


def facts(rows):
    return [(r.get("matched_key", r["key"]), r["value"], r["citation"]) for r in rows]


@pytest.mark.parametrize("mode", ["auto", "semantic"])
def test_high_votes_for_one_fact_cannot_complete_a_partial_answer(page, mode):
    client = page(
        SPEC
        + "| Flash | 8 MB |\n| 电池容量 | 500 mAh |\n| 工作温度 | -10 ~ 60 °C |\n"
        + "| 工作电流 | 41 mA |\n| 待机电流 | 1.2 mA |\n"
    )
    for question, missing in (
        ("Flash 和 PSRAM 分别多大？", "psram"),
        ("Flash PSRAM capacities?", "psram"),
        ("电池容量和续航时间是多少？", "runtime"),
        ("输入电压与工作温度分别是多少？", "voltage"),
        ("工作电流与待机电流和 PSRAM 分别是多少？", "psram"),
    ):
        local = paired(client, question, "local")
        result = paired(client, question, mode)
        if mode == "semantic":
            assert result["retrieval"]["support"] == 0.99
            assert result["results"][0]["scores"]["jev"] == 0.98
        else:
            assert result["retrieval"]["reason"] == "insufficient_support"
            assert not result["retrieval"]["judge"] and not result["retrieval"]["embedding"]
        assert result["outcome"] == local["outcome"] == "insufficient_evidence"
        assert result["coverage"] == local["coverage"]
        assert result["coverage"]["missing_attributes"] == {NAME: [missing]}
        assert result["results"] and facts(result["results"]) == facts(local["results"])


def test_distinct_fields_precede_duplicates_without_losing_evidence(page):
    client = page(SPEC + "| Flash | 8 MB |\n| SPI Flash | 8 MB |\n| PSRAM | 2 MB |\n")
    question = "Flash and PSRAM capacities?"
    for mode in ("local", "auto", "semantic"):
        result = paired(client, question, mode, 2)
        assert result["outcome"] == "found" and result["total"] == 3
        assert [(r["key"], r["value"]) for r in result["results"]] == [
            ("flash", "8 MB"),
            ("psram", "2 MB"),
        ]
    for endpoint in ("search", "facts"):
        full = client.post("/api/v1/" + endpoint, json={"q": NAME + " " + question}).json()
        assert [r["citation"]["line_start"] for r in full["results"]] == [7, 9, 8]


def test_do_not_hide_conflicting_observations(page):
    client = page(SPEC + "| Flash | 8 MB |\n| SPI Flash | 16 MB |\n| PSRAM | 2 MB |\n")
    result = paired(client, "Flash 和 PSRAM 多大？", "semantic", 2)
    assert result["outcome"] == "conflict" and result["total"] == 3
    assert [r["value"] for r in result["results"]] == ["8 MB", "16 MB"]
    assert result["retrieval"]["route"] == "local"


def test_current_states_can_share_a_noun_or_voltage_but_not_borrow_a_unit(page):
    client = page(
        SPEC + "| 工作电流 | 5 V，41 mA |\n| 待机电流 | 5 V，70 µA |\n| 休眠电流 | 5 V，6 µA |\n"
    )
    for question, expected in (
        ("工作和待机电流各是多少？", {"current", "standby_current"}),
        ("operating and standby current?", {"current", "standby_current"}),
        ("5 V 时工作电流和休眠电流各是多少？", {"current", "sleep_current"}),
        ("工作、待机和睡眠电流分别多少？", {"current", "standby_current", "sleep_current"}),
    ):
        result = paired(client, question)
        assert result["outcome"] == "found" and result["retrieval"]["route"] == "local"
        assert {k for k, _, _ in facts(result["results"])} == expected
    for mode in ("local", "semantic"):
        partial = paired(client, "工作和待机电流分别多少毫安？", mode)
        assert partial["outcome"] == "insufficient_evidence"
        assert partial["coverage"]["missing_attributes"] == {NAME: ["standby_current"]}
        assert paired(client, "12 V 下工作和待机电流各是多少？", mode)["results"] == []


@pytest.mark.parametrize(
    "markdown",
    [
        SPEC + "| 待机电流 | 3 mA |\n",
        MODES + "| 待机 | 3 |\n",
        SPEC + "| 功耗 | 工作和待机：5V @ 19mA |\n",
    ],
)
def test_one_measurement_cannot_prove_two_states(page, markdown):
    client = page(markdown)
    for mode in ("auto", "semantic"):
        answer = paired(client, "工作和待机电流分别是多少？", mode)
        if mode == "semantic":
            assert answer["retrieval"]["support"] == 0.99
        else:
            assert not answer["retrieval"]["judge"] and not answer["retrieval"]["embedding"]
            assert answer["retrieval"]["reason"] == "insufficient_support"
        assert answer["outcome"] == "insufficient_evidence"
        assert "current" in answer["coverage"]["missing_attributes"][NAME]


def test_a_new_passage_cannot_replace_a_typed_reading(page):
    client = page(SPEC + "| 工作电流 | 41 mA |\n\n" + MODES + "| 待机 | 3 |\n", pick="| 3 |")
    query = "工作电流和待机电流各是多少？"
    local = paired(client, query, "local")
    result = paired(client, query)
    assert result["outcome"] == "found" and result["structured_coverage"] == local["coverage"]
    known, new = result["results"]
    assert known["type"] == "fact" and facts([known]) == facts(local["results"])
    assert new["type"] == "passage" and new["review_required"]
    assert new["scores"]["jev"] == 0.98 and "| 待机 | 3 |" in new["snippet"]
    assert new["citation"]["header_line"] < new["citation"]["line_start"]


@pytest.mark.parametrize(
    ("markdown", "limit", "values"),
    [
        (MODES + "| 工作 | 40 |\n| 工作 | 40 |\n| 待机 | 3 |\n", 2, ["40", "3"]),
        ("## 测试\n\n| 工作电流 (mA) | 待机电流 (μA) |\n|---|---|\n| 45 | 78 |\n", 1, ["45 | 78"]),
        (SPEC + "| 功耗 | 工作：5V @ 19mA<br>待机：12V @ 70µA |\n", 1, ["19mA / 待机"]),
    ],
)
def test_distinct_readings_can_share_a_citation(page, markdown, limit, values):
    client = page(markdown)
    answer = paired(client, "工作和待机电流分别多少？", limit=limit)
    assert answer["outcome"] == "found" and answer["retrieval"]["support"] == 0.99
    for row, expected in zip(answer["results"], values, strict=True):
        assert row["type"] == "passage" and row["review_required"]
        assert row["scores"]["jev"] == 0.98 and expected in row["snippet"]
        assert row["citation"]["header_line"] < row["citation"]["line_start"]
    wrong = paired(client, "5 V 下工作和待机电流分别多少？")
    assert wrong["outcome"] == "insufficient_evidence"


@pytest.mark.parametrize(
    "markdown",
    [
        SPEC + "| 存储 | Flash 8 MB，PSRAM 2 MB |\n",
        "## 规格参数\n\n| Flash | PSRAM |\n| --- | --- |\n| 8 MB | 2 MB |\n",
    ],
)
def test_two_named_capacities_keep_the_original_row_and_header(page, markdown):
    client = page(markdown)
    answer = paired(client, "Flash 和 PSRAM 分别多大？", limit=1)
    assert answer["outcome"] == "found"
    (row,) = answer["results"]
    assert row["review_required"] and row["type"] == "passage"
    assert row["citation"]["header_line"] == 5 and row["citation"]["line_start"] == 7
    assert "8 MB" in row["snippet"] and "2 MB" in row["snippet"]


@pytest.mark.parametrize("entry", ["Flash 8 MB，PSRAM 未公布", "Flash 8 MB，PSRAM 2 MHz"])
def test_another_memory_type_or_frequency_is_not_a_capacity(page, entry):
    client = page(SPEC + f"| 存储 | {entry} |\n")
    result = paired(client, "Flash 和 PSRAM 分别多大？")
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize("detail", ["充电需要 3 小时，续航尚未公布。", "待机可连续工作 12 小时。"])
def test_runtime_must_have_its_own_operating_duration(page, detail):
    client = page(SPEC + "| 电池容量 | 450 mAh |\n\n## 续航测试\n\n" + detail + "\n")
    answer = paired(client, "电池容量和续航时间分别多少？")
    known, *review = answer["results"]
    assert known["type"] == "fact" and known["value"] == "450 mAh"
    if "充电" in detail:
        assert answer["outcome"] == "insufficient_evidence" and not review
    else:
        assert answer["outcome"] == "found" and len(review) == 1
        assert review[0]["review_required"] and review[0]["snippet"] == detail


def test_mislabeled_watts_do_not_complete_current_request(page):
    client = page(SPEC + "| 工作电流 | 30 mW |\n| 待机电流 | 3 mA |\n")
    for mode in ("local", "semantic"):
        result = paired(client, "工作和待机电流各多少？", mode)
        assert result["outcome"] == "insufficient_evidence"
        assert result["coverage"]["missing_attributes"] == {NAME: ["current"]}
        assert [r["value"] for r in result["results"]] == ["3 mA"]


def test_filling_one_gap_cannot_choose_an_unresolved_operating_point(page):
    client = page(SPEC + "| 工作电流 | 5 V 41 mA / 12 V 35 mA |\n\n" + MODES + "| 待机 | 3 |\n")
    question = "工作和待机电流各是多少？"
    result = paired(client, question, "semantic")
    local = paired(client, question, "local")
    assert result["outcome"] == local["outcome"] == "insufficient_evidence"
    assert result["coverage"] == local["coverage"] and result["results"] == local["results"]
    assert result["retrieval"]["reason"] == "clarification"


def test_one_slot_prefers_one_complete_citation_to_an_individual_reading(page):
    client = page(SPEC + "| 工作功耗 | 5V@41mA |\n| 功耗 | 工作：5V@41mA<br>待机：5V@3mA |\n")
    answer = paired(client, "工作和待机电流分别是多少？", limit=1)
    assert answer["outcome"] == "found"
    (source,) = answer["results"]
    assert source["citation"]["line_start"] == 8
    assert "工作：5V@41mA / 待机：5V@3mA" in source["snippet"] and source["review_required"]
