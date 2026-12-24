"""Authorization, evidence and abstention on API suggestion paths."""

import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from benchmarks import check_uiflow_methods
from kb import models
from kb.access import revoke
from kb.app import create_app
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from tests.test_center_api import rpc, tool
from tests.test_models import seed, settings
from tests.test_semantic import Probe, ask

API = "uiflow2-docs"
Q = "UIFlow2 BeaconUnit 怎么知道有新访客到达？"
BUS_Q = "UIFlow2 I2C 怎么拿总线上所有应答设备的地址列表？"
BUS_DOC = """# I2C

### I2C.scan()

Scan the bus and list the addresses of all responding devices.

### I2C.writeto(addr, data)

Write to a device.
"""
SOURCE = "UIFlow2 programming guide / Git"
DOC = """# BeaconUnit

### BeaconUnit.arrivals()

Find out if someone has just arrived.

### BeaconUnit.count()

Count all visitors.

### AnotherUnit.hello()

Other class.

~~~python
### BeaconUnit.example()

Fenced code.
~~~
"""


def reference(store, name, text=DOC, **extra):
    meta = {
        "collection": API,
        "product": "UIFlow2",
        "family": "unit",
        "locale": "en",
        "subject": "BeaconUnit",
        "role": "api_reference",
        "source": SOURCE,
        "repo": "uiflow_micropython",
    }
    return seed(store, text, key=name, **(meta | extra))


@pytest.fixture
def reader(store, tmp_path, admin, key):
    probe = Probe()
    probe.pick = "arrived"
    cfg = replace(settings(tmp_path), collections=frozenset([API]))
    rt = models.Runtime(store.root, cfg, transport=httpx.MockTransport(probe))
    credentials = key(scopes=["search"], search_collections=[API])
    with TestClient(create_app(replace(store, models=rt)), headers=credentials) as client:
        yield client, probe


@pytest.fixture
def bus(store, reader):
    client, probe = reader
    reference(store, "bus", BUS_DOC, subject="I2C", family="hardware")
    probe.pick = "scan()"
    return client, probe


def test_auto_fills_only_the_public_method_gap_without_embedding(bus):
    client, probe = bus
    for q in (BUS_Q, BUS_Q.replace("UIFlow2 ", "")):
        result = ask(client, q, collections=[API], retrieval="local")
        assert not result["results"]
    assert not probe.requests
    for result in (ask(client, BUS_Q), tool(client, "search", q=BUS_Q, collections=[API])):
        route = result["retrieval"]
        assert route["requested"] == "auto" and route["reason"] == "method_candidate"
        assert route["judge"] and not route["embedding"]
        (row,) = result["results"]
        assert row["review_required"] and row["heading"] == "I2C.scan()"
        assert row["citation"]["line_start"] == 3 and row["citation"]["line_end"] == 5
        assert "links" not in row["citation"] and "path" not in row["citation"]
        assert row["snippet"] == "\n".join(BUS_DOC.splitlines()[2:5])
    assert len(probe.requests) == 1  # The second protocol reuses the identical judgment.
    for packet in probe.requests:
        assert packet["model"] == models.JUDGE
        assert json.loads(packet["state"])["question"] == BUS_Q.removeprefix("UIFlow2 ")


def test_method_benchmark_compares_both_protocols_using_only_public_questions(bus, monkeypatch):
    client, probe = bus
    suite = check_uiflow_methods
    cases = [case for case in suite.CASES if case[0] != "direct" or case[2] == "I2C.scan"]
    monkeypatch.setattr(suite, "CASES", cases)
    report = suite.evaluate(client)
    assert report["passed"] == len(cases), report["cases"]
    assert len(probe.requests) == 1


def test_auto_checks_a_different_class_and_topic(store, reader):
    client, probe = reader
    reference(
        store,
        "telemetry",
        "# SensorUnit\n\n### SensorUnit.get_range()\n\nGet the distance to the target.",
        family="unit",
        subject="SensorUnit",
    )
    probe.pick = "get_range"
    result = ask(client, "UIFlow2 SensorUnit 怎么拿传感器测量的距离？")
    assert result["retrieval"]["reason"] == "method_candidate"
    assert result["results"][0]["heading"] == "SensorUnit.get_range()"


@pytest.mark.parametrize(
    "q",
    [
        BUS_Q.replace("UIFlow2 ", ""),
        BUS_Q.replace("I2C", "i2c"),
        BUS_Q.replace("I2C", "I2C I2C"),
        BUS_Q.replace("I2C", "I2C BeaconUnit"),
        BUS_Q.replace("I2C", "Nonexistent"),
        BUS_Q.replace("拿", "拿内网"),
        BUS_Q.replace("拿", "拿公司的"),
        BUS_Q.replace("拿", "拿私有客户"),
        BUS_Q.replace("拿", "拿项目代号"),
        BUS_Q.replace("拿", "拿 orbit "),
        BUS_Q.replace("设备", "设备 0x42"),
        BUS_Q.replace("设备", "两台设备"),
        BUS_Q.replace("设备", "上一次的设备"),
        BUS_Q.replace("设备", "指定设备"),
        BUS_Q.replace("地址", "平均地址"),
        BUS_Q.replace("地址", "地址和温度"),
        BUS_Q.replace("地址", "地址再写入数据"),
        BUS_Q.replace("地址", "地址 user@example.org"),
        BUS_Q.replace("地址", "地址 192.168.0.1"),
        BUS_Q.replace("地址", "地址 https://example.org"),
        BUS_Q.replace("UIFlow2", "UIFlow2-coder"),
        "UIFlow2 I2C 如何获取？",
        "UIFlow2 I2C 怎么拿环境温度？",
        "UIFlow2 I2C how can I retrieve private addresses?",
        "UIFlow2 I2C how can I retrieve addresses without scanning?",
    ],
)
def test_auto_keeps_unrecognized_or_constrained_questions_local(bus, q):
    client, probe = bus
    ask(client, q, collections=[API], retrieval="auto")
    assert not probe.requests


def test_auto_keeps_exact_method_filters_and_prior_revisions_local(bus):
    client, probe = bus
    result = ask(client, "UIFlow2 I2C.scan()")
    assert result["results"] and not result["retrieval"]["judge"]
    ask(client, BUS_Q, filters={"locale": "en"})
    ask(client, BUS_Q, include_history=True)
    assert not probe.requests


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "foreign"},
        {"source": SOURCE + " / screened copy"},
        {"role": "example"},
        {"locale": "zh_CN"},
    ],
)
def test_auto_rejects_non_public_or_non_reference_sources(store, reader, change):
    client, probe = reader
    reference(store, "bus", BUS_DOC, subject="I2C", family="hardware", **change)
    assert not ask(client, BUS_Q)["results"]
    assert not probe.requests


def test_auto_does_not_guess_between_two_eligible_pages_for_the_class(store, bus):
    client, probe = bus
    reference(store, "second", BUS_DOC + "\nExtra notes.", subject="I2C", family="hardware")
    assert not ask(client, BUS_Q)["results"]
    assert not probe.requests


def test_auto_never_turns_an_implicit_read_into_a_write(bus):
    client, probe = bus
    probe.pick = "writeto"
    result = ask(client, BUS_Q)
    assert result["retrieval"]["judge"]
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize("pick,enough", [("I2C.", 0.99), ("scan()", 0.89)])
def test_auto_tie_and_low_confidence_leave_the_local_gap(bus, pick, enough):
    client, probe = bus
    probe.pick, probe.enough = pick, enough
    result = ask(client, BUS_Q)
    assert result["retrieval"]["reason"] == "insufficient_support"
    assert not result["results"]


@pytest.mark.parametrize("change", [{"strategy": "legacy"}, {"judge": False}])
def test_auto_method_dispatch_must_be_enabled(store, tmp_path, admin, key, change):
    probe = Probe()
    cfg = replace(settings(tmp_path), collections=frozenset([API]), **change)
    rt = models.Runtime(store.root, cfg, transport=httpx.MockTransport(probe))
    credentials = key(scopes=["search"], search_collections=[API])
    reference(store, "bus", BUS_DOC, subject="I2C", family="hardware")
    with TestClient(create_app(replace(store, models=rt)), headers=credentials) as client:
        result = ask(client, BUS_Q)
        assert not result["results"] and not probe.requests


def test_semantic_only_cites_the_exact_original_and_uses_no_vector(store, reader):
    client, probe = reader
    reference(store, "primary")
    reference(store, "translation", DOC.replace("arrived", "PRIVATE"), locale="zh_CN")
    reference(store, "code", DOC.replace("arrived", "PRIVATE"), role="example")
    for mode in ("local", "auto"):
        result = ask(client, Q, retrieval=mode)
        assert not result["results"] and result["outcome"] == "insufficient_evidence"
    assert not probe.requests
    body = {"q": Q, "retrieval": "semantic", "collections": [API]}
    answer = ask(client, **body)
    assert answer == tool(client, "search", **body)
    assert answer["retrieval"]["reason"] == "method_candidate"
    assert answer["retrieval"]["judge"] and not answer["retrieval"]["embedding"]
    assert answer["total"] == 1 and answer["outcome"] == "found"
    (row,) = answer["results"]
    assert row["review_required"] and row["heading"] == "BeaconUnit.arrivals()"
    assert row["snippet"] == "\n".join(DOC.splitlines()[2:5])
    assert row["citation"]["line_start"] == 3 and row["citation"]["line_end"] == 5
    assert "path" not in row["citation"] and "links" not in row["citation"]
    assert row["scores"]["jev"] == 0.98 and "title_cosine" not in row["scores"]
    assert {"title", "content"} <= row["scores"].keys()
    assert all(p["model"] == models.JUDGE for p in probe.requests)
    for req in probe.requests:
        state = json.loads(req["state"])
        assert state["question"] == Q.removeprefix("UIFlow2 ")
        assert set(state["evidence"].values()) == {
            "BeaconUnit.arrivals() Find out if someone has just arrived.",
            "BeaconUnit.count() Count all visitors.",
        }


def test_parameter_clarification_and_method_retry_guidance_stay_local(store, reader):
    client, probe = reader
    reference(store, "primary", DOC.replace("arrivals()", "arrivals(delay=10)"))
    tools = rpc(client, "tools/list")["tools"]
    desc = next(t["description"] for t in tools if t["name"] == "search")
    assert "Class.method" in desc and "method_candidate" in desc
    assert "retrieval=auto" in desc and "retrieval=local" in desc
    assert "explicitly authorized" in desc and "Never retry automatically" in desc
    q = "UIFlow2 BeaconUnit.arrivals(delay=10) 的 delay 取值范围是多少？"
    for mode in ("local", "auto", "semantic"):
        args = {"q": q, "collections": [API], "retrieval": mode, "limit": 1}
        response = ask(client, **args)
        assert response == tool(client, "search", **args)
        assert response["outcome"] == "ambiguous" and not response["results"]
        assert "括号" in response["clarification"]
    assert not probe.requests


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "foreign"},
        {"source": SOURCE + " / screened copy"},
        {"source": "other"},
        {"locale": "zh_CN"},
        {"role": "example"},
    ],
)
def test_never_send_unapproved_pages(store, reader, change):
    client, probe = reader
    reference(store, "other", **change)
    ask(client, Q, retrieval="semantic")
    assert not probe.requests


@pytest.mark.parametrize(
    "extra",
    [
        " UIFlow2 BeaconUnit",
        " Pro",
        " 10ms",
        " 第二个版本",
        " GPIO",
        " OtherUnit",
        " _unknown",
        " user@example.org",
        " 192.168.0.1",
        " https://example.org",
        " v3",
        " 切换引脚",
    ],
)
def test_literal_constraints_and_private_text_do_not_leave(store, reader, extra):
    client, probe = reader
    reference(store, "primary")
    ask(client, Q + extra, retrieval="semantic")
    assert not probe.requests


def test_duplicate_class_and_local_matches_stay_local(store, reader):
    client, probe = reader
    reference(store, "primary")
    exact = ask(client, "UIFlow2 BeaconUnit.arrivals()", retrieval="semantic")
    assert exact["results"] and not probe.requests
    reference(store, "secondary", DOC + "\nMore information.\n")
    ask(client, Q, retrieval="semantic")
    assert not probe.requests


@pytest.mark.parametrize("pick,support", [("BeaconUnit", 0.99), ("absent", 0.99), ("arrived", 0.89)])
def test_never_promote_ties_or_low_confidence(store, reader, pick, support):
    client, probe = reader
    reference(store, "primary")
    probe.pick = pick
    probe.enough = support
    r = ask(client, Q, retrieval="semantic")
    assert r["retrieval"]["reason"] == "insufficient_support"
    assert r["outcome"] == "insufficient_evidence" and not r["results"]
    assert len(probe.requests) == 1


def test_unavailable_does_not_fall_back_to_prose(store, reader):
    client, probe = reader
    reference(store, "primary")
    probe.status = 503
    r = ask(client, Q, retrieval="semantic")
    assert r["retrieval"]["route"] == "fallback" and not r["results"]
    assert r["degraded"] == "models_unavailable"


def test_revocation_during_review_cannot_return_the_suggestion(store, reader):
    client, probe = reader
    reference(store, "primary")
    user = client.get("/api/v1/me").json()["id"]

    def during_review(_):
        with store.connect() as db, transaction(db):
            revoke(db, "operator", user)

    probe.on_call = during_review
    reply = client.post("/api/v1/search", json={"q": Q, "retrieval": "semantic"})
    assert reply.status_code == 401 and "arrived" not in reply.text
    assert len(probe.requests) == 1


def test_new_revision_discards_an_inflight_judgment(store, reader):
    client, probe = reader
    reference(store, "primary")

    def replace_evidence(_):
        probe.on_call = lambda _: None
        reference(store, "primary", DOC.replace("someone", "a visitor"), expected=1)

    probe.on_call = replace_evidence
    reply = ask(client, Q, retrieval="semantic")
    (row,) = reply["results"]
    assert "someone" not in row["snippet"] and "a visitor" in row["snippet"]
    assert row["citation"]["revision"] == 2 and len(probe.requests) == 2


def test_untrusted_prose_not_sent_even_with_public_header(store, reader):
    client, probe = reader
    reference(store, "primary", DOC.replace("someone", "visitor@example.org"))
    result = ask(client, Q, retrieval="semantic")
    assert not result["results"]
    assert all("example.org" not in req["state"] for req in probe.requests)


def test_contradictory_method_direction_survives_a_high_model_score(store, reader):
    client, _probe = reader
    reference(store, "primary", DOC.replace(".arrivals()", ".get_arrivals()"))
    result = ask(client, "UIFlow2 BeaconUnit 如何设置进门通知？", retrieval="semantic")
    assert result["retrieval"]["judge"]
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_literal_identifier_must_not_be_inferred_from_a_neighbor(store, reader):
    client, _probe = reader
    reference(store, "primary")
    result = ask(client, "UIFlow2 BeaconUnit 如何读取来访者 UID？", retrieval="semantic")
    assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_duplicate_declaration_within_a_page_cannot_be_selected(store, reader):
    client, probe = reader
    reference(
        store, "primary", DOC + "\n### BeaconUnit.arrivals(threshold)\n\nFind out if someone arrived.\n"
    )
    result = ask(client, Q, retrieval="semantic")
    assert not result["results"]
    assert all("arrivals(" not in p["state"] for p in probe.requests)


def test_shared_platform_label_does_not_hide_other_services(store, tmp_path, admin, key):
    # A reader can see both the internal workflow guide and the public API.
    # Only the stand-alone platform marker may be removed from the question.
    internal = "internal-docs"
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (internal,))
        path = "Orbit/Guide.md"
        publish(
            db,
            internal,
            "orbit",
            {
                "source": internal,
                "repo": internal,
                "source_rev": "e" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "family": "Orbit",
                "title": "Orbit 搭配 UIFlow2",
                "aliases": ["UIFlow2", "Orbit", "uiflow2-coder"],
                "locale": "zh_CN",
                "role": "tutorial",
            },
            stage(store, path, "# Orbit 搭配 UIFlow2\n\nInternal instructions.".encode()),
        )
    assert run(store, once=True) == {"ready": 1}
    reference(store, "primary")
    probe = Probe()
    probe.pick = "arrived"
    cfg = replace(settings(tmp_path), collections=frozenset([API]))
    rt = models.Runtime(store.root, cfg, transport=httpx.MockTransport(probe))
    headers = key(scopes=["search"], search_collections=[API, internal])
    with TestClient(create_app(replace(store, models=rt)), headers=headers) as h:
        for q in (
            Q + " orbit",
            Q + " 内网服务",
            "UIFlow2-coder " + Q,
            Q.replace("UIFlow2", "UIFlow2-coder"),
        ):
            ask(h, q, collections=[API], retrieval="semantic")
        assert not probe.requests
        found = ask(h, Q, collections=[API], retrieval="semantic")
        assert found["retrieval"]["reason"] == "method_candidate"
        assert len(probe.requests) == 1
        packet = probe.requests[0]["state"]
        assert json.loads(packet)["question"] == Q.removeprefix("UIFlow2 ")
        assert "Internal instructions" not in packet and "Orbit" not in packet


def test_public_method_panel_checks_exact_name_even_with_localized_heading():
    from benchmarks.check_uiflow_methods import _declaration

    row = {
        "heading": "说明 · SensorUnit.get_range() -> float",
        "snippet": "返回测量距离。",
        "citation": {
            "collection": API,
            "asset_id": "a",
            "doc_id": "d",
            "revision": 1,
            "line_start": 4,
            "line_end": 4,
        },
    }
    data = {"outcome": "found", "results": [row]}
    assert _declaration(data, "SensorUnit.get_range")
    assert not _declaration(data, "Unit.get_range")
    assert not _declaration(data, "SensorUnit.get")
    row["citation"]["line_start"] = 0
    assert not _declaration(data, "SensorUnit.get_range")
