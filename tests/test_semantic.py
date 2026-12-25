"""Use synthetic documents, mock only the upstream models. All other paths are real."""

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from benchmarks import check_counts
from kb import models, vectors
from kb.access import revoke
from kb.app import create_app
from kb.client import query
from kb.db import transaction
from tests.test_models import DOC, PRODUCTS, seed, settings, simulate

SOURCE = (
    DOC
    + """
## 产品简介
Board Seven 配有彩色墨水屏和可更换键盘。

## 功耗测试

| 模式 | DC 5V 下电流值 |
| --- | --- |
| PX7 | 12.6mA |
| PX8 | 26.0mA |
"""
)
Q = "Board Seven 在 5 V 下调到 PX7 档，电流是多少？"
FIND = "带彩色墨水屏的产品重量是多少"
URL = "/api/v1/search"


class Probe:
    def __init__(self):
        self.requests = []
        self.on_call = lambda packet: None
        self.status = 200
        self.enough = 0.99
        self.pick = "PX7"
        self.identify_all = False

    def __call__(self, req):
        packet = json.loads(req.content)
        self.requests.append(packet)
        self.on_call(packet)
        if self.status != 200:
            return httpx.Response(self.status, text="private upstream diagnostics")
        response = simulate(req)
        if packet["model"] != models.JUDGE:
            return response
        data = response.json()
        identify = "识别" in packet["questions"]["enough"]["instructions"]
        state = json.loads(packet["state"])
        for name, value in state["evidence"].items():
            if identify:
                matched = self.identify_all or "墨水屏" in value
            else:
                matched = self.pick in value
            data["answers"][name]["noul"] = 0.98 if matched else 0.02
        data["answers"]["enough"]["noul"] = self.enough
        return httpx.Response(200, json=data)


@pytest.fixture
def live(store, tmp_path, admin, key):
    probe = Probe()
    cfg = settings(tmp_path)
    rt = models.Runtime(store.root, cfg, transport=httpx.MockTransport(probe))
    seed(store, SOURCE)
    seed(
        store,
        "# Something Hidden\n\n## 产品简介\n\nUnapproved prose\n",
        key="other",
        product="Other",
        collection="uiflow2-docs",
    )
    user = key(scopes=["search"], search_collections=[PRODUCTS])
    assert vectors.refresh(store, rt)["embedded"] > 0
    assert not any(
        "12.6mA" in word or "PX7" in word or "Unapproved" in word or "墨水屏" in word
        for req in probe.requests
        for word in req["input"]
    )
    probe.requests.clear()
    with TestClient(create_app(replace(store, models=rt)), headers=user) as client:
        yield client, probe, rt


def ask(client, q=Q, **more):
    body = client.post(URL, json=dict(q=q, **more))
    assert body.status_code == 200
    return body.json()


def test_same_search_over_http_and_mcp_with_header_and_scoped_egress(live):
    client, probe, rt = live
    body = ask(client)
    assert body["outcome"] == "found" and body["retrieval"]["route"] == "hybrid"
    assert body["retrieval"]["embedding"] and body["retrieval"]["judge"]
    (row,) = body["results"]
    assert row["review_required"] is True
    assert "DC 5V" in row["table_header"] and "12.6mA" in row["snippet"]
    assert row["citation"]["header_line"] < row["citation"]["line_start"]
    assert "links" not in row["citation"] and "path" not in row["citation"]
    assert row["scores"]["jev"] == 0.98 and "title_cosine" in row["scores"]
    assert len(probe.requests) == 2
    emb, judge = probe.requests
    assert emb["model"] == models.EMBEDDING and len(emb["input"]) == 1
    assert "12.6" not in emb["input"][0] and "12.6" in judge["state"]
    assert "26.0" not in judge["state"] and "Unapproved" not in judge["state"]
    assert not any(
        x in judge["state"] for x in ("asset_id", "doc_id", "revision", "collection", "secret", ".md")
    )
    assert client.headers["authorization"].split()[1] not in str(probe.requests)
    assert query.evidence(row)["scores"] == row["scores"]
    packet = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "search", "arguments": {"q": Q}},
    }
    res = client.post("/mcp", json=packet).json()["result"]
    assert res["structuredContent"] == json.loads(res["content"][0]["text"]) == body
    assert len(probe.requests) == 2 and not rt.usage.today()["failed"]


def test_missing_document_title_is_a_damaged_index_not_a_bad_query(live, store):
    client, probe, _ = live
    with store.connect(index=True) as db:
        db.execute("DELETE FROM titles WHERE kind='document'")
    result = ask(client, "Board Seven 的产品重量")
    assert result["degraded"] == "index_unavailable"
    assert result["outcome"] == "insufficient_evidence" and result["results"] == []
    assert not probe.requests


def test_auto_does_not_spend_on_exact_facts_and_semantic_preserves_them(live):
    client, probe, _ = live
    q = "Board Seven 的产品重量"
    assert ask(client, q)["retrieval"]["reason"] == "structured"
    assert ask(client, q, retrieval="local")["retrieval"]["reason"] == "requested"
    assert not probe.requests
    probe.enough = 0
    r = ask(client, q, retrieval="semantic")
    assert r["results"][0]["value"] == "7.1g"
    assert r["results"][0]["type"] == "fact" and r["retrieval"]["judge"]
    assert len(probe.requests) == 2


def test_no_egress_from_private_sources_denied_requests_or_credentials(live, key):
    client, probe, _ = live
    foreign = key(scopes=["search"], search_collections=["uiflow2-docs"])
    for q in [Q, "Unknown9948 多少克", "Board Seven " + "kb_" + "A" * 48]:
        assert (
            client.post(URL, headers=foreign, json={"q": q, "retrieval": "semantic"}).status_code == 200
        )
    for q in [
        "Board Seven 密钥为测试",
        "Board Seven 令牌为" + "kb_" + "A" * 48,
        "Board Seven 见https://example.org",
        "Board Seven 公司账号操作",
        "Board Seven 内网开发板固件",
        "Board Seven internal instructions",
    ]:
        assert ask(client, q, retrieval="semantic")["retrieval"]["route"] == "local"
    assert ask(client, retrieval="local")["retrieval"]["route"] == "local"
    for args in [{"include_history": True}, {"attribute": "产品重量"}, {"related": True}]:
        assert ask(client, retrieval="semantic", **args)["retrieval"]["route"] == "local"
    assert client.post(URL, json={"q": Q, "collections": ["uiflow2-docs"]}).status_code == 403
    assert client.post(URL, json={"q": Q, "retrieval": "arbitrary"}).status_code == 400
    assert not probe.requests


def test_identification_is_separate_evidence_and_not_an_extra_result(live):
    client, probe, rt = live
    probe.pick = "7.1g"
    body = ask(client, FIND, limit=1)
    assert body["outcome"] == "found"
    (evidence,) = body["identification"]
    assert evidence["review_required"] and "墨水屏" in evidence["snippet"]
    (row,) = body["results"]
    assert "7.1g" in row["snippet"] and row["review_required"]
    assert row["citation"]["asset_id"] == evidence["citation"]["asset_id"]
    assert "墨水屏" in json.loads(probe.requests[-1]["state"])["product_evidence"]
    assert rt.usage.today()["operations"]["identify"]["completed"] == 1


def test_similar_products_trigger_clarification_before_looking_up_values(live, store):
    client, probe, _ = live
    seed(
        store,
        "# Board Other\n\n## 描述\n\n彩色墨水屏和可更换键盘。",
        key="other-public",
        product="Board Other",
    )
    probe.identify_all = True
    body = ask(client, FIND)
    assert body["outcome"] == "ambiguous" and not body["results"]
    assert set(body["candidate_products"]) == {"Board Seven", "Board Other"}
    assert len(probe.requests) == 1 and probe.requests[0]["model"] == models.JUDGE


def test_query_cannot_escape_an_unknown_model_with_similarity(live):
    client, probe, _ = live
    assert ask(client, "Z988-X 的彩色墨水屏，重量是多少？")["outcome"] != "found"
    assert not probe.requests


def test_missing_duration_cannot_be_inferred_from_weight_or_power(live):
    client, probe, _ = live
    probe.pick = "7.1g"
    result = ask(client, "Board Seven 满电能工作多久？")
    assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert result["retrieval"]["reason"] == "insufficient_support"
    assert not probe.requests


@pytest.mark.parametrize(
    "detail",
    [
        "电池容量 500mAh，ESP32S3 芯片，I2S 功放，I2S_MCLK 引脚。",
        "WPN3012H2R2MT 电感，SDA2S 引脚，ADC_5h_data，USB 2.0。",
        "续航时间（小时）尚未公布。电池容量 500mAh。",
        "充电时间为 2 小时。按住按键 3s 后关机。",
        "2025年11月30日改用 2S 锂电池，不支持 4S LiPo。",
    ],
)
def test_duration_needs_a_measurement_not_a_part_number_or_charging_interval(live, store, detail):
    client, probe, rt = live
    seed(store, SOURCE + "\n## 供电\n\n" + detail + "\n", expected=1)
    vectors.refresh(store, rt)
    probe.pick = detail[:3]
    probe.requests.clear()
    for mode in ("auto", "semantic"):
        result = ask(client, "Board Seven 一次充电能撑多久", retrieval=mode)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
        assert result["retrieval"]["reason"] == "insufficient_support"
    assert not probe.requests


@pytest.mark.parametrize(
    "detail",
    [
        "I2S 音频播放时，满电能连续使用 3.5 小时。",
        "充电需要 2 小时，电池续航可达六小时。",
        "Battery life is about 40 min when running.",
    ],
)
def test_duration_still_admits_readings_with_units(live, store, detail):
    client, probe, rt = live
    seed(store, SOURCE + "\n## 电池\n\n" + detail + "\n", expected=1)
    vectors.refresh(store, rt)
    probe.pick = detail[:4]
    result = ask(client, "Board Seven 一次充电能撑多久")
    assert result["outcome"] == "found" and detail in result["results"][0]["snippet"]


def test_unsupported_operating_point_is_not_a_match_even_with_high_model_scores(live):
    client, probe, _ = live
    result = ask(client, Q.replace("5 V", "12 V"))
    assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert result["retrieval"]["reason"] == "insufficient_support"
    assert not probe.requests


def test_unrelated_point_in_another_paragraph_cannot_qualify_power_table(live, store):
    client, _, rt = live
    seed(store, SOURCE + "\n## 接线\n\n若使用外部稳压器，可接在 12 V 转接线一侧。\n", expected=1)
    vectors.refresh(store, rt)
    result = ask(client, Q.replace("5 V", "12 V"))
    assert result["retrieval"].get("judge") and result["retrieval"]["support"] == 0.99
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_cold_title_cache_does_not_bill_for_an_unusable_query_vector(live):
    client, probe, rt = live
    (rt.root / "title_vectors.sqlite").unlink()
    result = ask(client)
    assert result["degraded"] == "models_unavailable"
    assert result["retrieval"]["reason"] == "warming"
    assert not probe.requests


def test_failure_keeps_local_result_and_redacts_private_diagnostics(live):
    client, probe, _ = live
    probe.status = 503
    local = ask(client, retrieval="local")
    r = ask(client)
    assert r["retrieval"]["route"] == "fallback" and r["degraded"] == "models_unavailable"
    assert local["results"] == r["results"] and local["outcome"] == r["outcome"]
    assert "private upstream" not in str(r)
    assert len(probe.requests) == 1


def test_budget_stops_second_hop_and_preserves_originals(live):
    client, probe, rt = live
    rt.usage.settings = replace(rt.settings, per_day=rt.usage.today()["requests"] + 1)
    body = ask(client)
    assert body["retrieval"]["reason"] == "budget"
    assert len(probe.requests) == 1
    assert ask(client, "Board Seven 的产品重量")["results"][0]["value"] == "7.1g"


def test_benchmark_differentiates_budget_from_transport_and_answer_errors(live):
    client, _, rt = live
    rt.usage.settings = replace(rt.settings, per_day=rt.usage.today()["requests"])
    with pytest.raises(check_counts.PairError, match="^model_budget$"):
        check_counts.paired(client, "search", "Board Seven", Q.removeprefix("Board Seven "))
    result = check_counts.paired(client, "facts", "Board Seven", "的产品重量")
    assert result["results"][0]["value"] == "7.1g"


def test_benchmark_paces_pairs_without_masking_protocol_or_model_errors(live, monkeypatch):
    client, _, _ = live
    pauses = []
    clock = SimpleNamespace(sleep=pauses.append, monotonic=lambda: 0.0)
    monkeypatch.setattr(check_counts, "time", clock)
    result = check_counts.paired(client, "search", "Board Seven", "的产品重量", rate=1)
    assert result["outcome"] == "found" and pauses == [1.0]
    for expected, reply in [
        ("protocol_mismatch", {"results": []}),
        ("degraded", {"degraded": "private detail"}),
    ]:
        monkeypatch.setattr(check_counts, "metadata", lambda *a, body=reply: body)
        with pytest.raises(check_counts.PairError, match=f"^{expected}$"):
            check_counts.paired(client, "search", "Board Seven", "的产品重量", rate=1)
    assert len(pauses) == 1


@pytest.mark.parametrize("phase", [models.EMBEDDING, models.JUDGE])
def test_revocation_between_hops_or_during_review_is_effective_immediately(live, store, phase):
    client, probe, _ = live
    uid = client.get("/api/v1/me").json()["id"]

    def on_call(packet):
        if packet["model"] == phase:
            with store.connect() as db, transaction(db):
                revoke(db, "operator", uid)

    probe.on_call = on_call
    result = client.post(URL, json={"q": Q})
    assert result.status_code == 401 and "12.6mA" not in result.text
    assert len(probe.requests) == (1 if phase == models.EMBEDDING else 2)


def test_replaced_page_during_judgment_cannot_publish_a_stale_snippet(live, store):
    client, probe, _ = live

    def replace_page(packet):
        if packet["model"] == models.JUDGE:
            probe.on_call = lambda packet: None
            seed(store, SOURCE.replace("12.6mA", "14.9mA"), expected=1)

    probe.on_call = replace_page
    result = ask(client)
    assert "12.6mA" not in str(result) and "14.9mA" in result["results"][0]["snippet"]
    assert result["results"][0]["citation"]["revision"] == 2
    assert len(probe.requests) == 3


@pytest.mark.parametrize("bad", [True, -1, 2, "0.7", float("nan"), float("inf")])
def test_cli_rejects_invalid_rank(bad):
    with pytest.raises(query.Failure):
        query.explanation({"scores": {"jev": bad}})


def test_same_line_chunks_reach_judge_independently(live, store, key):
    client, probe, runtime = live
    line = "amber amber amber original " + "test " * 95 + "cobalt secondary signal"
    seed(store, "# Kale\n\n## Notes\n\n" + line, key="kale", product="Kale")
    vectors.refresh(store, runtime)
    probe.requests.clear()
    probe.pick = "amber"
    client.headers.update(
        key(scopes=["search", "text.read"], search_collections=[PRODUCTS], text_collections=[PRODUCTS])
    )
    rows = ask(client, "Kale amber cobalt", retrieval="local")["results"]
    assert len(rows) == 2 and all(r["citation"]["line_start"] == 5 for r in rows)
    result = ask(client, "Kale amber cobalt", retrieval="semantic")
    state = next(r["state"] for r in probe.requests if r["model"] == models.JUDGE)
    assert "amber" in state and "cobalt" in state
    assert result["outcome"] == "found" and "amber" in result["results"][0]["snippet"]
    for n in (300, 60):
        row = ask(client, "Kale cobalt", retrieval="local", context_chars=n)["results"][0]
        assert "cobalt" in row["context"]["text"]
        assert row["context"]["citation"]["line_start"] == 5


def test_explicit_strategy_and_rollback(monkeypatch):
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", PRODUCTS)
    monkeypatch.delenv("KB_RETRIEVAL_STRATEGY", raising=False)
    assert models.Settings.from_env().strategy == "hybrid_jev"
    monkeypatch.setenv("KB_RETRIEVAL_STRATEGY", "legacy")
    assert models.Settings.from_env().strategy == "legacy"
    monkeypatch.setenv("KB_RETRIEVAL_STRATEGY", "vector")
    with pytest.raises(ValueError, match="retrieval strategy"):
        models.Settings.from_env()


def test_local_measurement_checks_avoid_both_calls_and_keep_partial_facts(live):
    client, probe, rt = live
    question = "Board Seven 工作电流与待机电流分别是多少？"
    local = ask(client, question, retrieval="local")
    auto = ask(client, question)
    assert auto["outcome"] == local["outcome"] == "insufficient_evidence"
    assert auto["results"] == local["results"] and auto["coverage"] == local["coverage"]
    assert not probe.requests
    rt.settings = replace(rt.settings, strategy="legacy")
    old = ask(client, question)
    assert old["outcome"] == auto["outcome"] and old["coverage"] == auto["coverage"]
    assert old["retrieval"]["embedding"] and old["retrieval"]["judge"]


def test_distinct_clauses_nominate_individual_originals():
    from kb.ranking import Candidate, _representatives

    first = Candidate({"snippet": "连接电脑"})
    second = Candidate({"snippet": "查看日志"})
    ranked = [first, Candidate({"snippet": "连接电脑的步骤"}), second]
    assert list(_representatives("如何连接电脑以及查看日志？", ranked)) == [first, second]
    assert not list(_representatives("如何连接电脑？", ranked))
    assert not list(_representatives("连接电脑和它", ranked))


def test_operating_usage_counts_provider_receipts_once_across_cached_searches(live, admin):
    client, probe, _ = live
    for _ in range(2):
        assert ask(client)["retrieval"]["judge"]
    assert len(probe.requests) == 2
    report = client.get("/api/v1/admin/insights", headers=admin).raise_for_status().json()
    assert report["meter"] == {"calls": 2, "input_tokens": 22, "output_tokens": 6}
    assert report["retrieval"]["embedding"] == report["retrieval"]["judge"] == 2
