"""Only a mass stated for the requested assembly can fill the product field."""

from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import models, vectors
from kb.app import create_app
from kb.parsers_facts import key_for
from tests import test_technical
from tests.test_models import PRODUCTS, seed, settings
from tests.test_semantic import Probe, ask
from tests.test_technical import SPEC, absent

sandbox = test_technical.sandbox
NORMAL = "| 产品重量 | 34g |\n| 毛重 | 68g |\n| 产品尺寸 | 12 x 8 x 6 mm |\n"


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_a_plain_net_weight_and_packaging_are_not_assembly_measurements(sandbox, mode):
    add, query = sandbox
    add(SPEC + NORMAL + "| 底座重量 | 8g |\n| 电池容量 | 520mAh |")
    for q in (
        "机身重量，不含底座",
        "只有主机多少克",
        "裸机有多重",
        "加上底座的重量",
        "把底座拆掉后多重",
        "不带电池有多沉",
        "去掉天线的重量",
        "weight of the bare unit",
        "how much does it weigh without the base?",
        "weight including the battery",
    ):
        answer = query("Probe7 " + q, mode=mode)
        absent(answer)
        assert answer["coverage"]["missing_attributes"] == {"Probe7": ["product_weight"]}
    absent(query("Probe7 不带底座多少克", mode=mode, attribute="产品重量"))
    for q in ("Probe7 不含底座", "Probe7 裸机"):
        absent(query(q, mode=mode, attribute="产品重量"))
    for q in ("机身有多沉", "不含包装是多少克", "重量（去盒）"):
        (row,) = query("Probe7 " + q, mode=mode)["results"]
        assert row["value"] == "34g"
    for q in ("裸机尺寸和产品重量", "裸机尺寸和毛重"):
        answer = query("Probe7 " + q, mode=mode)
        assert answer["outcome"] == "found" and answer["total"] == 2


@pytest.mark.parametrize(
    "label, value, question, wrong",
    [
        ("产品重量", "37g（含底座）", "加上底座多重", "不含底座多重"),
        ("产品重量", "20g（不含天线）", "拆掉天线多少克", "包含天线多少克"),
        ("产品重量", "18g（主机）", "仅主机有多沉", "不含电池多少克"),
        ("产品重量", "65g (without battery)", "不含电池的重量", "装上电池后的重量"),
        ("产品重量（不含底座）", "39g", "去掉底座后的重量", "带底座共多少克"),
        ("主机重量", "16g", "只有主机多少克", "带上支架多少克"),
        ("Weight including the stand", "25g", "带支架的重量", "weight with the dock"),
    ],
)
def test_source_can_state_qualifier_in_a_label_or_reading(sandbox, label, value, question, wrong):
    add, query = sandbox
    add(SPEC + NORMAL + f"| {label} | {value} |")
    for mode in ("facts", "search"):
        answer = query("Probe7 " + question, mode=mode)
        assert answer["outcome"] == "found", answer
        (row,) = answer["results"]
        assert row["key"] == key_for(label)
        assert row.get("matched_key", row["key"]) == "product_weight"
        assert row["attribute"] == label and row["value"] == value
        assert row["citation"]["line_start"] == 7
        absent(query("Probe7 " + wrong, mode=mode))


def test_do_not_join_conditions_across_rows_or_observations(sandbox):
    add, query = sandbox
    value = "含底座：36g / 不含底座：29g"
    add(SPEC + f"| 产品重量 | {value} |\n| 配置 | 不含天线 |")
    (item,) = query("Probe7 不含底座重量")["results"]
    assert item["value"] == value
    assert item["matched_condition"] == "不含底座：29g"
    (filtered,) = query("Probe7 不含底座", attribute="产品重量")["results"]
    assert filtered["matched_condition"] == "不含底座：29g"
    absent(query("Probe7 不含天线重量"))
    absent(query("Probe7 不含底座和天线重量"))
    absent(query("Probe7 含和不含底座分别多重"))


def test_a_separate_condition_column_can_disambiguate_identical_fields(sandbox):
    add, query = sandbox
    add(
        "## 规格参数\n| 项目 | 参数 | 条件 |\n| --- | --- | --- |\n"
        "| 产品重量 | 44g | 含支架 |\n| 产品重量 | 33g | 未包含支架 |"
    )
    answer = query("Probe7 不含支架时的机身重量")
    assert answer["outcome"] == "found"
    (item,) = answer["results"]
    assert item["value"] == "33g" and item["condition"] == "未包含支架"


def test_apply_a_shared_qualifier_to_every_accessory(sandbox):
    add, query = sandbox
    add(
        SPEC + "| 产品重量 | 45g（不含底座） |\n"
        "| 产品重量 | 24g（不含底座、天线和电池） |\n| 电池容量 | 520mAh |"
    )
    for q in ("不含底座、天线和电池多重", "weight without base and antenna and battery"):
        response = query("Probe7 " + q)
        assert response["outcome"] == "found"
        (item,) = response["results"]
        assert "24g" in item["value"]
    absent(query("Probe7 含底座、天线和电池的重量"))


def test_a_second_catalog_label_must_not_consume_the_mass_request(sandbox):
    add, query = sandbox
    add(SPEC + NORMAL)
    add(SPEC + NORMAL, name="Device Weight")
    absent(query("Probe7 bare device weight"))


def test_prose_needs_an_explicit_measurement_in_the_same_sentence(sandbox):
    add, query = sandbox
    add("## 说明\n底座可以拆下。产品重量为 34g。\n\n拆掉底座后，机身重量为 26g。\n\n" + SPEC + NORMAL)
    answer = query("Probe7 不含底座多重，含包装多重")
    assert answer["outcome"] == "found"
    fact, passage = answer["results"]
    assert fact["key"] == "gross_weight"
    assert passage["type"] == "passage" and passage["review_required"]
    assert passage["matched_keys"] == ["product_weight"] and "26g" in passage["snippet"]
    absent(query("Probe7 不含底座多重", mode="facts"))
    absent(query("Probe7 装上底座多重"))


def test_prose_does_not_confuse_gross_mass_and_the_unboxed_body(sandbox):
    add, query = sandbox
    add("## 说明\n带底座的包装总重为 64g。\n\n裸机不含包装的重量为 31g。\n")
    absent(query("Probe7 加上底座有多重"))
    (row,) = query("Probe7 仅主机有多重")["results"]
    assert row["review_required"] and "31g" in row["snippet"]


def test_high_votes_cannot_erase_a_structured_gap(store, tmp_path, admin, key):
    probe = Probe()
    probe.pick = ""  # Every proposed passage would score 0.98 with overall support 0.99.
    rt = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    seed(store, "# Board Seven\n\n底座可以拆卸，另有支架可用。\n\n" + SPEC + NORMAL)
    vectors.refresh(store, rt)
    headers = key(scopes=["search"], search_collections=[PRODUCTS])
    with TestClient(create_app(replace(store, models=rt)), headers=headers) as client:
        probe.requests.clear()
        for route in ("local", "auto", "semantic"):
            absent(ask(client, "Board Seven 加上底座的重量", retrieval=route))
            answer = ask(client, "Board Seven 裸机不含包装多少克、含包装多重", retrieval=route)
            assert answer["outcome"] == "insufficient_evidence" and answer["total"] == 1
            assert answer["coverage"]["missing_attributes"] == {"Board Seven": ["product_weight"]}
            assert answer["results"][0]["value"] == "68g"
        assert not probe.requests
