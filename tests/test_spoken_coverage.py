"""Synthetic product pages exercised through the normal API, with mock models only."""

import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import models, vectors
from kb.app import create_app
from kb.client import query
from tests.test_models import PRODUCTS, seed, settings, simulate

SPEC = "## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n"


@pytest.fixture
def product(store, tmp_path, admin, key):
    sent = []

    def simulate_vote(request):
        response = simulate(request)
        payload = json.loads(request.content)
        if payload["model"] != models.JUDGE:
            return response
        evidence = json.loads(payload["state"])["evidence"]
        sent.append(list(evidence.values()))
        data = response.json()
        for name, text in evidence.items():
            data["answers"][name]["noul"] = 0.98 if endorse(text) else 0.03
        data["answers"]["enough"]["noul"] = enough
        return httpx.Response(200, json=data)

    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(simulate_vote))
    user = key(scopes=["search"], search_collections=[PRODUCTS])
    with TestClient(create_app(replace(store, models=rt)), headers=user) as client:
        endorse, enough = bool, 0.99

        def publish(name, text, *, vote=bool, packet=0.99):
            nonlocal endorse, enough
            endorse, enough = vote, packet
            seed(store, f"# {name}\n\n" + text, product=name)
            assert vectors.refresh(store, rt)["embedded"] > 0

            def ask(question, retrieval="auto", limit=5, *, cli=None):
                args = {"q": f"{name} {question}", "retrieval": retrieval, "limit": limit}
                if cli is not None:
                    options = [args["q"], "--retrieval", retrieval, "--limit", str(limit)]
                    if cli == "mcp":
                        options.append("--mcp")
                    return query.content(client, query.parse(options))
                raw = client.post("/api/v1/search", json=args).raise_for_status().json()
                rpc = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": args},
                }
                result = client.post("/mcp", json=rpc).raise_for_status().json()["result"]
                assert result["structuredContent"] == raw
                for row in raw["results"]:
                    assert query.evidence(row)["citation"]["asset_id"] == row["citation"]["asset_id"]
                return raw

            return ask, sent

        yield publish


def locations(answer):
    return [(r["type"], r["citation"]["line_start"]) for r in answer["results"]]


@pytest.mark.parametrize(
    ("field", "questions"),
    [
        (
            "电池容量 | 630 mAh，连续工作 26 小时",
            ["电池容量和续航都能到多少？", "battery capacity and battery life?"],
        ),
        ("Flash | 32 MB，PSRAM 4 MB", ["内置闪存和 PSRAM 容量各多少？", "flash and psram capacities?"]),
    ],
)
def test_same_cell_preserves_the_typed_value_citation_and_semantic_review(product, field, questions):
    ask, _ = product("Helix C9", SPEC + f"| {field} |\n")
    for question in questions:
        local = ask(question, "local")
        assert local["outcome"] == "insufficient_evidence"
        (original,) = local["results"]
        for mode in ("auto", "semantic"):
            result = ask(question, mode)
            assert result["outcome"] == "found"
            assert result["structured_coverage"] == local["coverage"]
            assert result["total"] == 1 and locations(result) == [("fact", 7)]
            (row,) = result["results"]
            for attr in ("key", "attribute", "value", "unit", "condition", "citation"):
                assert row[attr] == original[attr]
            assert row["review_required"] and row["scores"]["jev"] == 0.98
            assert query.evidence(row)["review_required"] is True
            with pytest.raises(query.Failure):
                query.evidence({**row, "review_required": "true"})
            assert not {"bm25_title", "bm25_content"}.intersection(row["scores"])
            assert row["citation"]["column"] == 2 and row["citation"]["header_line"] == 5


@pytest.mark.parametrize("cli", ["http", "mcp"])
def test_cli_preserves_the_gap_when_the_same_cell_is_a_review_lead(product, cli):
    ask, _ = product("Helix C9", SPEC + "| Flash | 32 MB，PSRAM 4 MB |\n")
    q = "内置闪存和 PSRAM 容量各多少？"
    expected = ask(q, "local", cli=cli)
    result = ask(q, cli=cli)
    assert result["outcome"] == "found"
    assert result["structured_coverage"] == expected["coverage"]
    assert "coverage" not in result
    (item,) = result["results"]
    assert item["type"] == "fact" and item["review_required"] is True
    assert item["value"] == "32 MB，PSRAM 4 MB"


def test_repeated_point_does_not_displace_a_different_field_before_the_limit(product):
    ask, _ = product("Granite P6", SPEC + "| Flash | 8 MB，PSRAM 4 MB |\n| 片上资源 | SRAM 384 KB |\n")
    for question in ("Flash、PSRAM 和 SRAM 各自多少？", "flash, psram and sram capacities?"):
        result = ask(question, limit=2)
        assert result["outcome"] == "found"
        assert locations(result) == [("fact", 7), ("passage", 8)] and result["total"] == 2
        assert all(row["review_required"] for row in result["results"])


def test_count_evidence_alone_cannot_be_an_electrical_reading(product):
    ask, _ = product("Quartz U8", SPEC + "| 麦克风 | 工作模式 双麦克风 |\n")
    for question in (
        "麦克风有几个，工作电流多少？",
        "how many microphones and what is its operating current?",
    ):
        local = ask(question, "local")
        result = ask(question)
        assert not result["retrieval"]["judge"] and not result["retrieval"]["embedding"]
        assert result["outcome"] == "insufficient_evidence" and result["coverage"] == local["coverage"]
        assert locations(result) == [("fact", 7)]
        explicit = ask(question, "semantic")
        assert explicit["retrieval"]["support"] == 0.99
        assert (
            explicit["outcome"] == "insufficient_evidence" and explicit["coverage"] == local["coverage"]
        )
        assert locations(explicit) == [("fact", 7)]


def test_current_is_bound_to_the_requested_operating_point_despite_a_count_elsewhere(product):
    ask, _ = product("Quartz U8", SPEC + "| 麦克风 | 双麦克风 |\n| 耗电测试 | 工作 5V@31mA |\n")
    for question in (
        "麦克风有几个，5V 下工作电流多少？",
        "how many microphones, what is its operating current at 5V?",
    ):
        local = ask(question, "local")
        known = locations(local)
        result = ask(question, "semantic")
        assert result["outcome"] == "found"
        assert locations(result) == (known or [("passage", 7)]) + [("passage", 8)]
        assert result["results"][1]["review_required"]
        other = ask(question.replace("5V", "12V"))
        assert other["outcome"] == "insufficient_evidence" and locations(other) == known


@pytest.mark.parametrize(
    "source",
    ["Flash 4 MB，PSRAM 2 MB", "4 MB Flash + 2 MB PSRAM", "4 MB of Flash and 2 MB of PSRAM"],
)
def test_an_established_processor_does_not_disable_capacity_checks(product, source):
    ask, _ = product("Amber V5", SPEC + f"| 主控 | X8U32 |\n| 板载存储 | {source} |\n")
    for question in (
        "处理器是哪款，Flash 和 PSRAM 分别多大？",
        "processor, flash and psram capacities?",
    ):
        result = ask(question)
        assert result["outcome"] == "found" and locations(result) == [("fact", 7), ("passage", 8)]
        assert source in result["results"][1]["snippet"]
        assert result["results"][1]["review_required"]


@pytest.mark.parametrize(
    "source",
    [
        "4 MB Flash + PSRAM",
        "4 MB Flash + 160 MHz PSRAM",
        "4 MB Flash PSRAM",
        "Flash 8 MB，PSRAM 未公布",
    ],
)
def test_no_borrowing_a_size_or_clock_between_memory_types(product, source):
    ask, _ = product("Amber V5", SPEC + f"| 主控 | X8U32 |\n| 板载存储 | {source} |\n")
    result = ask("processor, flash and psram capacities?")
    assert result["outcome"] == "insufficient_evidence" and locations(result) == [("fact", 7)]


def test_new_evidence_only_fills_the_requested_gap(product):
    ask, _ = product(
        "Lime T6", SPEC + "| 外形尺寸 | 20 × 30 × 4 mm |\n| 储能 | 内置 650 mAh 锂电池 |\n"
    )
    for question in ("机身长宽高和电池容量各是多少？", "product dimensions and battery capacity?"):
        answer = ask(question)
        assert answer["outcome"] == "found" and locations(answer) == [("fact", 7), ("passage", 8)]
        assert answer["results"][0]["value"] == "20 × 30 × 4 mm"


@pytest.mark.parametrize("positive", [True, False])
def test_each_missing_field_has_a_chance_within_the_existing_candidate_budget(product, positive):
    rows = "".join(f"| Flash 和 PSRAM 容量说明{i} | 板载闪存资料请参考手册 |\n" for i in range(28))
    ask, sent = product(
        "Nickel K7",
        SPEC + "| Flash | 8 MB |\n" + rows + "| 高速缓存 | PSRAM 4 MB |\n",
        vote=lambda text: positive or "PSRAM 4 MB" not in text,
    )
    answer = ask("Flash and PSRAM capacity?")
    assert not answer["retrieval"]["embedding"]
    assert len(sent) == 1 and len(sent[0]) <= models.MAX_CANDIDATES
    assert any("PSRAM 4 MB" in value for value in sent[0])
    if positive:
        assert answer["outcome"] == "found" and locations(answer) == [("fact", 7), ("passage", 36)]
    else:
        assert answer["outcome"] == "insufficient_evidence" and locations(answer) == [("fact", 7)]


def test_private_or_low_confidence_evidence_cannot_be_counted(product):
    ask, sent = product(
        "Nickel K7",
        SPEC + "| Flash | 8 MB |\n| 高速缓存 | PSRAM 4 MB，https://example.invalid/test |\n",
    )
    answer = ask("Flash and PSRAM capacity?")
    assert not sent and not answer["retrieval"]["embedding"]
    assert answer["outcome"] == "insufficient_evidence" and locations(answer) == [("fact", 7)]
    answer = ask("Flash and PSRAM capacity?", "semantic")
    assert sent and all("example.invalid" not in row for row in sent[0])
    assert answer["outcome"] == "insufficient_evidence" and locations(answer) == [("fact", 7)]


def test_a_failed_whole_packet_preserves_the_exact_local_fact(product):
    ask, _ = product("Helix C9", SPEC + "| 电池容量 | 630 mAh，连续工作 26 小时 |\n", packet=0.25)
    answer = ask("电池容量和续航都能到多少？")
    assert answer["outcome"] == "insufficient_evidence" and locations(answer) == [("fact", 7)]
    assert "review_required" not in answer["results"][0]


@pytest.mark.parametrize(
    ("first", "second", "question"),
    [
        ("工作电流 | 41mA", "麦克风 | X820", "有几个麦克风，工作电流是多少？"),
        ("主控 | ZP281", "外部电池 | 仅可选 600 mAh", "主控和电池容量？"),
        ("主控 | ZP281", "电池接口 | 不支持 430 mAh 电池", "主控和电池容量？"),
        ("主控 | ZP281", "外接存储 | 4 MB Flash + 16 MB PSRAM", "主控和内置闪存的配置？"),
        ("电池容量 | 800 mAh", "续航测试 | 充电 3 小时", "电池容量和续航时间分别多少？"),
        ("产品重量 | 29g", "储存 | 8 MB Flash", "产品重量、闪存容量和输入电压分别是多少？"),
    ],
)
def test_missing_specs_do_not_inherit_values_from_unrelated_measurements(
    product, first, second, question
):
    ask, _ = product("Aurora S6", SPEC + f"| {first} |\n| {second} |\n")
    local = ask(question, "local")
    answer = ask(question)
    assert answer["outcome"] == "insufficient_evidence" and locations(answer) == [("fact", 7)]
    assert answer["coverage"] == local["coverage"]


def test_an_independent_part_name_must_not_be_required_on_the_current_reading(product):
    ask, _ = product("Glacier N4", SPEC + "| 处理器 | MP43 |\n| 工作功耗 | 5V@45mA |\n")
    for question in ("工作电流以及主控型号各是多少？", "processor and operating current?"):
        result = ask(question)
        assert result["outcome"] == "found" and locations(result) == [("fact", 7), ("passage", 8)]
        assert result["results"][1]["review_required"]
