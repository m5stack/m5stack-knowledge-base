"""One entry point, separate scopes and exact evidence for each caller."""

import json
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from fastapi import HTTPException

from kb import indexes, knowledge, models, recovery, semantic, vectors, worker
from kb.app import create_app
from kb.center import CENTER, INTERNAL, portal_url
from kb.client import center as directory_client
from kb.client import fetch_original
from kb.db import advance, transaction
from kb.originals import publish, stage
from tests.test_center_api import BODY, GUIDE, item, tool
from tests.test_knowledge import _pdf
from tests.test_lan import HOST, session
from tests.test_models import seed, settings
from tests.test_semantic import Probe

URL = "/api/v1/search"
ORIGIN = "http://manuals.example.test:9000"
PORTAL = "Orbit/安装 1.md"
STAFF = "# Orbit 安装指南\n\n## Windows 安装\n\n打开启动程序，在设置中选择工作区。\n"
SPEC = "# Magnolia\n\n## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n| 产品重量 | 32g |\n"


def publish_docs(store):
    with store.connect() as db, transaction(db):
        db.executemany(
            "INSERT INTO collections VALUES(?, 'sync', 1)",
            [(INTERNAL,), (CENTER,), ("shapes",)],
        )
        for i, (path, text) in enumerate(
            [
                (PORTAL, STAFF),
                ("Orbit/config.md", "# Orbit 配置\n\n复制 [REDACTED] 到专用输入框。"),
                ("Orbit/media.md", "# 培训课件下载\n\n选择培训日期查看课件。"),
            ]
        ):
            meta = {
                "source": INTERNAL,
                "repo": INTERNAL,
                "source_rev": "e" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "family": "Orbit",
                "title": text.splitlines()[0][2:],
                "locale": "zh_CN",
                "role": "tutorial",
            }
            if i == 1:
                meta["original_sha256"] = "d" * 64
            publish(db, INTERNAL, f"staff-{i}", meta, stage(store, path, text.encode()))
        for name in ("Magnolia", "Jasmine"):
            path = name + ".step"
            publish(
                db,
                "shapes",
                name,
                {"path": path, "kind": "design_source", "role": "mechanical", "product": name},
                stage(store, path, b"ISO-10303-21;\nEND-ISO-10303-21;"),
            )
    item(store, GUIDE, BODY, related_products=["Magnolia"])
    assert worker.run(store, once=True)["ready"] == 4


@pytest.fixture
def site(store, admin, monkeypatch):
    seed(store, SPEC, product="Magnolia")
    publish_docs(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{CENTER},{INTERNAL},shapes")
    monkeypatch.setenv("KB_PORTAL_ORIGIN", ORIGIN)
    with session(create_app(store)) as client:
        yield client


def ask(http, **args):
    response = http.post(URL, json=args)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data == tool(http, "search", **args)
    return data


def test_full_tool_names_route_using_only_readable_current_guides(site, store):
    name = "orbit-firmware-search"
    body = f"# 使用指南\n\n选择 `{name}` 查看设备版本。"
    path = "Orbit/tool.md"
    meta = {
        "source": INTERNAL,
        "repo": INTERNAL,
        "path_in_repo": "doc/" + path,
        "family": "Orbit",
        "source_rev": "d" * 40,
        "path": path,
        "role": "guide",
        "title": "使用指南",
        "locale": "zh_CN",
    }
    with store.connect() as db, transaction(db):
        publish(db, INTERNAL, "staff-tool", meta, stage(store, path, body.encode()))
    assert ask(site, q=name)["retrieval"]["reason"] != "internal_docs"
    assert worker.run(store, once=True) == {"ready": 1}
    for q in [name, "如何使用 " + name, "MCP " + name]:
        hit = ask(site, q=q)
        assert hit["retrieval"]["reason"] == "internal_docs"
        row = hit["results"][0]
        assert row["citation"]["line_start"] == 3 and name in row["snippet"]
    for options in ({"collections": ["products-docs"]}, {"filters": {"locale": "en"}}):
        assert ask(site, q=name, **options)["retrieval"]["reason"] != "internal_docs"
    assert "files" in ask(site, q="下载 " + name + ".bin")
    assert not ask(site, q=name, mode="files", collections=[INTERNAL])["files"]["results"]


def test_service_navigation_is_not_an_implicit_firmware_delivery(site, store):
    label = "固件模拟器"
    path = "Orbit/simulator.md"
    meta = {
        "source": INTERNAL,
        "repo": INTERNAL,
        "path_in_repo": "doc/" + path,
        "family": "Orbit",
        "source_rev": "d" * 40,
        "path": path,
        "role": "guide",
        "title": "浏览器预览与测试",
        "aliases": [label],
        "locale": "zh_CN",
    }
    data = "# 浏览器预览与测试\n\n选择固件模拟器打开预览工作区。".encode()
    with store.connect() as db, transaction(db):
        publish(db, INTERNAL, "preview", meta, stage(store, path, data))
    assert worker.run(store, once=True) == {"ready": 1}
    for suffix in ("", " 入口", " 接入说明", "教程"):
        reply = ask(site, q=label + suffix)
        assert reply["retrieval"]["reason"] == "internal_docs" and "files" not in reply
        assert reply["results"][0]["citation"]["path"] == meta["path_in_repo"]
    for q in ("下载固件模拟器.bin", "固件模拟器 原件", "Magnolia 固件"):
        assert "files" in ask(site, q=q)
    assert "files" in ask(site, q=label, mode="files")
    for options in ({"collections": ["products-docs"]}, {"filters": {"locale": "en"}}):
        assert ask(site, q=label, **options)["retrieval"]["reason"] != "internal_docs"


def test_search_preamble_keeps_scope_and_delivery_intent(site, monkeypatch):
    q = "Magnolia 的产品重量是多少？"
    for intro in ("请在知识库里搜索一下", "用企业知识库查", "帮我通过内部知识库查询"):
        result = ask(site, q=intro + q)
        assert result["results"] == ask(site, q=q, retrieval="local")["results"]
        assert result["retrieval"]["route"] == "local"
        restricted = ask(site, q=intro + q, collections=[INTERNAL])
        assert not restricted["results"]
    download = ask(site, q="用企业知识库查看 Magnolia 的结构文件")
    assert download["files"]["results"][0]["path"] == "Magnolia.step"
    from kb import unified

    plan = unified._plan
    question = "在知识库搜索不到正文怎么办"

    def check(store, db, user, body):
        assert body.q == question
        return plan(store, db, user, body)

    monkeypatch.setattr(unified, "_plan", check)
    ask(site, q=question)


def test_editor_steps_and_privacy_never_turn_into_a_download_or_a_hardware_api(site, monkeypatch):
    def external(*args, **kwargs):
        pytest.fail("An editing workflow reached the fallback model route")

    monkeypatch.setattr(semantic, "apply", external)
    for q in (
        "用 Orbit 给产品图画几个标注才能提交？",
        "PencilPad 代码库的隐私模式怎么开启？",
    ):
        hit = ask(site, q=q)
        assert "files" not in hit and hit["retrieval"]["reason"] == "internal_docs"
        assert not hit["results"]


def test_question_only_and_scoped_context(site, store, monkeypatch):
    def external(*args, **kwargs):
        pytest.fail("Guide or file unexpectedly reached product models")

    monkeypatch.setattr(semantic, "apply", external)
    hit = ask(site, q="Orbit 在 Windows 上怎么安装", context_chars=500)
    assert hit["retrieval"]["reason"] == "internal_docs"
    row = hit["results"][0]
    cite = row["citation"]
    assert cite["path"] == "doc/" + PORTAL
    assert cite["collection"] == INTERNAL and cite["source_url"] == ORIGIN + "/docs/" + quote(PORTAL)
    assert "工作区" in row["context"]["text"]
    assert row["context"]["citation"]["sha256"] == cite["sha256"]
    pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
    text = ask(site, read={**pin, "limit": 1200})["read"]
    assert text == tool(site, "read", **pin, limit=1200)
    assert text["text"] == STAFF
    assert site.post(URL, json={"read": {**pin, "asset_id": "wrong"}}).status_code == 409
    assert ask(site, q="Magnolia Arduino 快速上手")["results"][0]["citation"]["collection"] == CENTER
    files = ask(site, q="Magnolia.step")["files"]
    assert files == tool(site, "find_files", q="Magnolia.step")
    assert files["results"][0]["path"] == "Magnolia.step"
    with store.connect() as db:
        settings = SimpleNamespace(collections=[INTERNAL, CENTER, "products-docs"])
        assert vectors.allowed_sources(db, settings) == {"products-docs"}


@pytest.mark.parametrize(
    "q",
    [
        "Board Seven 文档细节说明",
        "UIFlow2 I2C.is_ready(0x38)",
        "UIFlow2 ADC.read_u16",
        "UIFlow2 RTC.datetime",
        "UIFlow2 AtomicStepmotorBase.step",
        "UIFlow2 DetectionResult.h",
        "UIFlow2 Response.json",
        "UIFlow2 qrcode.h",
        "Board Seven v1.1",
        "公司 PPT 下载",
        "Magnolia 的 PCB 上有哪些接口？",
        "Does Magnolia need updated firmware?",
        "Magnolia 的固件版本？",
        "请查 Magnolia 的原理图说明",
        "What is the first step?",
    ],
)
def test_text_prompts_are_not_filenames(site, q):
    assert "files" not in ask(site, q=q)


def test_product_question_with_a_staff_tool_name_stays_local(site, store, tmp_path):
    probe = Probe()
    runtime = models.Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(probe))
    assert vectors.refresh(store, runtime)["embedded"]
    probe.requests.clear()
    scope = {"collections": ["products-docs"], "retrieval": "semantic"}
    with session(create_app(replace(store, models=runtime))) as h:
        question = "Magnolia 在 Orbit 中显示的重量是多少"
        mixed = ask(h, q=question, **scope)
        local = ask(h, q=question, collections=scope["collections"], retrieval="local")
        assert not probe.requests
        assert mixed["retrieval"]["reason"] == "input_policy"
        assert (mixed["outcome"], mixed["results"]) == (local["outcome"], local["results"])
        ask(h, q="Magnolia 含包装的重量是多少", **scope)
        assert probe.requests


@pytest.mark.parametrize(
    "name,label,value",
    [
        ("Arduino Bloom N7", "产品重量", "32g"),
        ("Guide Rail", "产品重量", "32g"),
        ("Magnolia", "内部温度传感器精度", "±1 ℃"),
        ("Magnolia", "通讯协议", "485"),
        ("Magnolia", "USB 驱动芯片", "PX123"),
    ],
)
def test_product_labels_win_over_incidental_guide_vocabulary(
    store, admin, monkeypatch, key, name, label, value
):
    seed(store, SPEC.replace("产品重量", label).replace("32g", value), product=name)
    publish_docs(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{CENTER},{INTERNAL}")
    q = f"{name} 的{label}是什么？"
    with session(create_app(store)) as h:
        expected = ask(h, q=q, collections=["products-docs"], retrieval="local")
        result = ask(h, q=q, retrieval="local")
        assert result["results"] == expected["results"]
        assert result["results"][0]["value"] == value
        for source in (CENTER, INTERNAL):
            answer = ask(h, q=q, collections=[source])
            assert all(row["citation"]["collection"] == source for row in answer["results"])
        auth = key(scopes=["search"], search_collections=[CENTER, INTERNAL])
        limited = h.post(URL, json={"q": q}, headers=auth).raise_for_status().json()
        assert all(row["citation"]["collection"] in {CENTER, INTERNAL} for row in limited["results"])


@pytest.mark.parametrize(
    "q",
    [
        "Magnolia 有多沉？把结构文件也给我",
        "Magnolia 的重量，顺便发一下结构文件。",
        "Magnolia 的产品重量和结构文件",
        "Magnolia 的结构文件和产品重量",
        "Magnolia 的产品重量是多少，给我结构文件",
        "Magnolia 的产品重量是多少？还要结构文件",
        "Magnolia 结构文件，顺便查一下产品重量",
        "Magnolia 的产品重量是多少，结构文件也发一下",
        "查 Magnolia 的产品重量，另外下载结构文件",
        "Magnolia 的产品重量是多少，把结构文件发给我",
        "Magnolia 的产品重量，再给我它的结构文件",
    ],
)
def test_a_measured_value_and_a_file_in_either_order(site, q):
    data = ask(site, q=q, retrieval="local")
    assert [r.get("value") for r in data["results"]] == ["32g"]
    assert data["files"]["outcome"] == "found"
    assert [r["path"] for r in data["files"]["results"]] == ["Magnolia.step"]


@pytest.mark.parametrize(
    "q",
    [
        "Magnolia 的重量，另找结构文件",
        "Magnolia 重量是多少，顺便要结构文件",
        "Magnolia 的产品重量是多少？并提供结构文件",
        "Magnolia 的产品重量是多少？请同时给我结构文件。",
        "查 Magnolia 的重量，能把它的结构文件也给我么？",
        "How much does Magnolia weigh and send the mechanical file",
        "Magnolia 的产品重量是多少？请下载 STEP",
        "Magnolia 多少克，给我 STEP 文件",
        "Magnolia 的产品重量是多少？结构文件在哪儿？",
        "Magnolia 的结构文件在哪里下载，产品重量是多少？",
        "给我 Magnolia 的结构文件下载链接，还有产品重量",
        "How much does Magnolia weigh? Where can I download the mechanical file?",
    ],
)
def test_composite_request_with_connective(site, q):
    data = ask(site, q=q)
    assert data["results"][0]["value"] == "32g"
    assert [r["path"] for r in data["files"]["results"]] == ["Magnolia.step"]


def test_exact_file_names_and_non_ascii_paths_take_precedence_over_guide_terms(site, store):
    name = "SCH_Magnolia_v1.0.pdf"
    with store.connect() as db, transaction(db):
        publish(
            db,
            "shapes",
            "map",
            {"path": name, "kind": "schematic_pdf", "product": "Jasmine"},
            stage(store, name, _pdf(["SPI RAM", "", "SPI FLASH"])),
        )
        advance(db, "catalog_generation")
    assert worker.run(store, once=True)["ready"] == 1
    page = ask(site, q=f"Which page of {name} lists Flash?", context_chars=80)
    assert page["results"][0]["citation"]["page"] == 3
    assert "FLASH" in page["results"][0]["context"]["text"]
    for q, expected in [(name, name), (PORTAL, PORTAL), (GUIDE, GUIDE), ("doc/" + PORTAL, PORTAL)]:
        entry = ask(site, q=q)["files"]
        assert [r["path"] for r in entry["results"]] == [expected]
        assert entry == tool(site, "find_files", q=q)
    for q in ["SCH_Unknown_v1.0.pdf", "config-missing.md", "Orbit/未发布.md"]:
        assert not ask(site, q=q)["files"]["results"]
    explicit = ask(site, q="Magnolia 的重量是多少，再给我 " + name)
    assert explicit["results"][0]["value"] == "32g"
    assert [f["path"] for f in explicit["files"]["results"]] == [name]
    assert not ask(site, q=name, collections=[INTERNAL], mode="files")["files"]["results"]


@pytest.mark.parametrize(
    "q",
    [
        "Magnolia 的重量在原理图哪一页？",
        "帮我查一下原理图里，Magnolia 的重量在第几页",
        "What page of the schematic lists the weight of Magnolia?",
        "Magnolia 结构文件，顺便查一下不存在的板子的重量",
        "另外一个型号的重量，给我 Magnolia 结构文件",
    ],
)
def test_no_fact_substitution_for_an_unknown_target_or_document_location(site, q):
    response = ask(site, q=q)
    assert response["outcome"] == "insufficient_evidence"
    assert not response["results"]
    if "结构文件" in q:
        assert response["files"]["results"][0]["path"] == "Magnolia.step"
    else:
        assert "files" not in response


def test_file_verbs_in_a_procedure_do_not_request_a_second_result(site):
    for q in (
        "如何设置 Orbit 和下载文件？",
        "Magnolia 支持蓝牙和固件下载吗？",
        "如何在公司登录 Orbit 和下载资料包？",
        "怎么配置 Orbit，下载文件？",
    ):
        assert "files" not in ask(site, q=q)
        assert "files" not in ask(site, q=q, collections=[INTERNAL])


@pytest.mark.parametrize(
    "q",
    [
        "Magnolia 电压多少，可以部署本地模型",
        "Magnolia 的 Flash 多大，结构文件中记录的值准确吗",
        "Magnolia 有多重，是不是要先下载",
        "Magnolia 适配了 v2.1 固件，容量和电压是多少",
        "Magnolia 使用 v1.0 外壳结构，产品重量是多少",
        "Magnolia 配套的 PDF 描述，尺寸多大",
        "Magnolia 硬件设计，包含哪个控制器",
        "Magnolia 固件支持哪些功能，开源吗",
        "请核对 Magnolia 电路图纸，工作电压是多少？",
        "帮我对照 Magnolia 手册，产品重量和包装重量各是多少？",
        "查阅 Magnolia 原理图，可以确认产品重量吗？",
        "Consult the Magnolia manual, what is the operating voltage?",
        "According to the Magnolia schematic, what is the weight?",
    ],
)
def test_contextual_file_words_do_not_split_an_ordinary_question(site, q):
    # A version or file keyword in the premise does not request a separate download.
    result = ask(site, q=q, retrieval="local")
    assert "files" not in result
    assert result == ask(site, q=q, retrieval="local", mode="search")


def test_composite_requests_preserve_targets_and_respect_a_content_only_request(site):
    data = ask(site, q="Magnolia 的重量是多少，把 Jasmine 的结构文件发给我")
    assert data["results"][0]["value"] == "32g"
    assert [r["path"] for r in data["files"]["results"]] == ["Jasmine.step"]
    q = "Magnolia 的重量，给我结构文件"
    assert "files" not in ask(site, q=q, mode="search")
    assert not ask(site, q="Magnolia 的重量，给我 UnknownCube17 的结构文件")["files"]["results"]
    assert "files" not in ask(site, q="根据 Magnolia 结构文件，能得到重量吗？")
    assert "files" not in ask(site, q="Magnolia 的重量和尺寸是多少")
    assert "files" not in ask(site, q="Magnolia 的 Flash 在原理图第几页")
    staff = ask(site, q="在公司怎么安装 Orbit，给我 Jasmine 的结构文件")
    assert staff["results"][0]["citation"]["collection"] == INTERNAL
    assert staff["files"]["results"][0]["path"] == "Jasmine.step"
    multiple = ask(site, q="Magnolia 和 Jasmine 的产品重量，并给我结构文件")
    assert multiple["files"]["outcome"] == "ambiguous"
    assert not any("links" in r for r in multiple["files"]["results"])


@pytest.mark.parametrize(
    "label",
    ["Magnolia XL71", "Magnolia D-007-X", "Magnolia Ｄ－００７－Ｘ", "Magnolia Pro"],
)
def test_shared_unknown_variant_never_delivers_the_base_file(site, label):
    direct = ask(site, q=f"{label} 的结构文件")
    assert not direct["files"]["results"]
    for q in (f"{label} 的产品重量是多少，结构文件也给我", f"给我结构文件，{label} 的产品重量是多少"):
        combined = ask(site, q=q, retrieval="local")
        assert not combined["files"]["results"]
        assert combined["files"]["outcome"] == "not_found"
    reverse = ask(site, q=f"给我 {label} 的结构文件，产品重量是多少", retrieval="local")
    assert not reverse["files"]["results"]
    assert not reverse["results"]


def test_shared_sku_survives_a_product_page_expanding_to_a_new_variant(site, store):
    # One page covers both SKUs. Only the base hardware drawing was approved.
    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "sample",
            {"path": "sample.md", "kind": "document", "product": "Magnolia", "sku": "D-007/D-007-B"},
            stage(store, "sample.md", SPEC.encode()),
            expected=1,
        )
        publish(
            db,
            "shapes",
            "Magnolia",
            {
                "path": "Magnolia.step",
                "kind": "design_source",
                "role": "mechanical",
                "product": "Magnolia",
                "sku": "D-007",
            },
            stage(store, "Magnolia.step", b"ISO-10303-21;\nEND-ISO-10303-21;"),
            expected=1,
        )
    worker.run(store, once=True)
    for label in ("D-007-B", "Magnolia D-007-B", "Ｄ－００７－Ｂ"):
        direct = ask(site, q=f"{label} 的结构文件")["files"]
        assert direct["outcome"] == "not_found"
        result = ask(site, q=f"{label} 的产品重量是多少，结构文件也给我", retrieval="local")
        assert result["results"][0]["value"] == "32g"
        assert not result["files"]["results"]
        assert result["files"]["resolved_filters"]["sku"] == "D-007-B"
    base = ask(site, q="D-007 的产品重量是多少，结构文件也给我", retrieval="local")
    assert base["files"]["results"][0]["path"] == "Magnolia.step"
    assert base["files"]["resolved_filters"]["sku"] == "D-007"
    other = ask(site, q="D-007-B 的重量是多少，给我 Jasmine 的结构文件", retrieval="local")
    assert other["files"]["results"][0]["path"] == "Jasmine.step"


@pytest.mark.parametrize("version", ["硬件版本 2.0", "hardware version 2.0", "v2.0", "2.0 版"])
def test_shared_hardware_revision_does_not_disappear(site, version):
    label = "Magnolia " + version
    direct = ask(site, q=f"{label} 的结构文件")["files"]
    assert direct["outcome"] == "not_found"
    combined = ask(site, q=f"{label} 的产品重量是多少，给我结构文件", retrieval="local")
    assert combined["files"]["outcome"] == "not_found"
    assert combined["files"]["resolved_filters"] == direct["resolved_filters"]


def test_paired_product_preserves_technical_questions_and_independent_targets(site):
    for q in ("Magnolia 的 I2C 地址是多少，给我结构文件", "Magnolia 的重量是 32g 吗，给我结构文件"):
        assert ask(site, q=q, retrieval="local")["files"]["outcome"] == "found"
    result = ask(site, q="Magnolia XL71 的产品重量，给我 Jasmine 的结构文件", retrieval="local")
    assert result["files"]["results"][0]["path"] == "Jasmine.step"


@pytest.mark.parametrize(
    "q",
    [
        "K128 原理图",
        "Magnolia.step",
        "CoreS3 固件",
        "CoreS3 固件？",
        "Magnolia 结构文件",
        "找一下 Magnolia 源码",
    ],
)
def test_explicit_files_use_the_catalog(site, q):
    assert ask(site, q=q)["files"] == tool(site, "find_files", q=q)


@pytest.mark.parametrize(
    "q", ["列出 Magnolia 的所有资料", "Magnolia 全部产品资料？", "Magnolia 资料列表", "D-007 所有资料"]
)
def test_whole_product_inventory_is_a_file_list_in_the_single_search_tool(site, q):
    result = ask(site, q=q)
    assert result["retrieval"]["reason"] == "files"
    assert result["files"] == tool(site, "find_files", q=q)
    assert result["outcome"] == "found"
    assert {x["product"] for x in result["files"]["results"]} == {"Magnolia"}
    assert "Magnolia.step" in {x["path"] for x in result["files"]["results"]}


def test_product_inventory_preserves_missing_and_explicit_constraints(site):
    question = "列出这个产品的所有资料"
    task = ask(site, q=question)
    assert task["outcome"] == "ambiguous"
    assert not task["files"]["results"] and "型号" in task["files"]["clarification"]
    assert task["files"] == tool(site, "find_files", q=question)
    narrowed = ask(site, q=question, filters={"product": "Magnolia"}, limit=1)
    assert narrowed["outcome"] == "found"
    assert narrowed["files"]["total"] > 1
    assert narrowed["files"]["next_cursor"]
    assert ask(site, q="列出 Magnolia XL71 的所有资料")["outcome"] == "not_found"
    assert (
        ask(site, q="列出 Magnolia 所有资料", filters={"product": "Jasmine"})["outcome"] == "not_found"
    )


@pytest.mark.parametrize(
    "q", ["如何上传所有资料", "Magnolia 所有资料里的重量是多少？", "如何导出全部资料？"]
)
def test_inventory_words_alone_cannot_override_a_question(site, q):
    assert "files" not in ask(site, q=q, retrieval="local")


@pytest.mark.parametrize(
    "q",
    [
        "Magnolia 结构文件在哪？",
        "Magnolia 结构文件在哪个目录？",
        "Magnolia 的结构文件在哪里下载？",
        "给我 Magnolia 结构文件的下载地址",
        "Where can I find the Magnolia mechanical file?",
        "Where is the mechanical file for Magnolia?",
    ],
)
def test_file_locations_use_the_same_catalog_and_preserve_unknown_terms(site, q):
    files = ask(site, q=q)["files"]
    assert files == tool(site, "find_files", q=q)
    assert [r["path"] for r in files["results"]] == ["Magnolia.step"]
    missing = q.replace("Magnolia", "Magnolia XL71")
    assert not ask(site, q=missing)["files"]["results"]


def test_one_request_includes_files_and_keeps_fact_conditions(site):
    content = ask(site, q="Magnolia 的产品重量是多少")
    assert content["results"][0]["value"] == "32g"
    facts = ask(site, q="Magnolia 的产品重量是多少", mode="facts")
    assert facts == tool(site, "facts", q="Magnolia 的产品重量是多少")
    for args in (
        {"q": "Magnolia 的产品重量是多少，再给我 Magnolia.step"},
        {"q": "Magnolia 的产品重量是多少，同时查找结构文件"},
        {"q": "Magnolia 的产品重量是多少", "files": {"q": "Magnolia.step"}},
    ):
        data = ask(site, **args)
        assert data["results"] == content["results"]
        selected = data["files"]
        assert selected["outcome"] == "found" and selected["total"] == 1
        assert selected["results"][0]["path"] == "Magnolia.step"


def test_separate_file_request_inherits_scope_and_limit_unless_explicit(site):
    query = {"q": "Magnolia 重量", "collections": ["products-docs"], "limit": 1}
    implicit = ask(site, **query, files={"q": "Magnolia.step"})
    assert implicit["files"]["outcome"] == "not_found"
    explicit = ask(
        site, **query, files={"collections": ["shapes"], "q": "结构文件", "selection": "list"}
    )
    assert explicit["files"]["total"] == 2 and len(explicit["files"]["results"]) == 1
    assert explicit["files"]["next_cursor"]


def test_unbound_install_questions_require_the_tool_in_the_evidence(site):
    result = ask(site, q="FalconBoarding 的产品重量是多少", retrieval="local")
    assert not result["results"]
    assert not ask(site, q="LemonArchive 如何设置工作区")["results"]


def test_discovery_copies_and_catalog_cursors(site):
    guide = ask(site, q="培训课件下载", context_chars=400)
    assert "files" not in guide and "培训日期" in guide["results"][0]["context"]["text"]
    selected = ask(site, q="培训课件下载", mode="files")
    assert selected["files"]["results"][0]["path"] == "Orbit/media.md"
    directory = ask(site, mode="catalog", collections=[INTERNAL])["catalog"]
    assert directory["total"] == directory["indexed"] == 3
    assert directory["redacted"] == 1 and directory["facets"]["family"] == {"Orbit": 3}
    assert ask(site, mode="catalog", collections=[CENTER])["catalog"] == tool(site, "docs_center")
    args = {"q": "Orbit", "mode": "files", "collections": [INTERNAL], "selection": "list", "limit": 1}
    first = ask(site, **args)["files"]
    second = ask(site, **args, cursor=first["next_cursor"])["files"]
    third = ask(site, **args, cursor=second["next_cursor"])["files"]
    rows = first["results"] + second["results"] + third["results"]
    assert len({r["asset_id"] for r in rows}) == 3
    redacted = next(r for r in rows if r.get("redacted"))
    assert "source_url" not in redacted and "original_sha256" not in redacted
    assert fetch_original.guide_fields(redacted)["redacted"] is True
    assert fetch_original.guide_fields(next(r for r in rows if not r.get("redacted")))[
        "source_url"
    ].startswith(ORIGIN)
    with pytest.raises(fetch_original.Failure):
        fetch_original.guide_fields({**redacted, "source_url": ORIGIN + "/docs/Orbit/config.md"})
    with pytest.raises(fetch_original.Failure):
        fetch_original.guide_fields({**rows[0], "source_url": "javascript:alert(1)"})
    assert (
        site.post(URL, json={**args, "q": "changed", "cursor": first["next_cursor"]}).status_code == 409
    )


@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_internal_directory_cli_uses_search(site, monkeypatch, capsys, flags):
    monkeypatch.setattr(directory_client, "client", lambda **kwargs: nullcontext(site))
    expected = ask(site, mode="catalog", collections=[INTERNAL])["catalog"]
    assert directory_client.directory(expected, INTERNAL) == expected
    assert directory_client.main(["--internal", "--lan-readonly", *flags]) == 0
    response = json.loads(capsys.readouterr().out)
    assert response == expected


def test_grants_are_checked_per_operation(site, key):
    file_key = key(scopes=["files.read"], files_collections=["shapes"])
    text_key = key(scopes=["text.read"], text_collections=[INTERNAL])
    spec_key = key(scopes=["search"], search_collections=["products-docs"])
    for h in (file_key, text_key, spec_key):
        tools = site.post(
            "/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        ).json()["result"]["tools"]
        assert "search" in {t["name"] for t in tools}
    assert site.post(URL, headers=file_key, json={"q": "Magnolia.step"}).json()["files"]["total"] == 1
    assert site.post(URL, headers=file_key, json={"q": "Magnolia 产品重量"}).status_code == 403
    cite = ask(site, q="Orbit 安装指南")["results"][0]["citation"]
    pin = {k: cite[k] for k in ("doc_id", "revision", "asset_id")}
    assert site.post(URL, headers=text_key, json={"read": pin}).json()["read"]["text"] == STAFF
    for args in [
        {"q": "Orbit 安装指南", "collections": [INTERNAL]},
        {"collections": [INTERNAL], "mode": "catalog"},
        {"q": "Magnolia", "mode": "files"},
        {"q": "Magnolia", "files": {"q": "Magnolia.step"}},
        {"read": pin},
        {"q": "Magnolia", "context_chars": 600},
    ]:
        r = site.post(URL, headers=spec_key, json=args)
        assert r.status_code == 403 and "Orbit" not in r.text
        m = site.post(
            "/mcp",
            headers=spec_key,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search", "arguments": args},
            },
        ).json()["result"]
        assert m["isError"] and m["structuredContent"]["status"] == 403


def test_portal_search_never_converts_examples_to_facts(site, store):
    assert not ask(site, mode="facts", collections=[INTERNAL], q="Orbit 重量")["results"]
    assert recovery.rebuild(store)["ready"] == 5
    with store.connect() as db, store.connect(index=True) as index:
        rows = indexes.inventory(db)
        indexes.validate(index, rows, knowledge.PARSER_VERSION)
        with pytest.raises(HTTPException, match="Incomplete full-text"), transaction(index):
            index.execute("DELETE FROM portal_fts")
            indexes.validate(index, rows, knowledge.PARSER_VERSION)
    assert ask(site, q="Orbit 安装指南")["total"] >= 1


@pytest.mark.parametrize(
    "origin",
    [
        "",
        None,
        "javascript:evil",
        "http://user@host",
        "https://host/foo",
        "https://host:0",
        "https://host:99999",
        "https://host#hash",
        "https://host?x",
        "https://host\\evil",
    ],
)
def test_origin_safety(origin):
    assert portal_url(PORTAL, origin) is None


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "catalog"},
        {"mode": "catalog", "collections": [INTERNAL, CENTER]},
        {"mode": "read", "q": "Orbit"},
        {"read": {"doc_id": "a", "revision": 1}, "q": "Orbit"},
        {"mode": "files", "q": "Orbit", "attribute": "weight"},
        {"mode": "files", "q": "Orbit", "files": {"q": "other"}},
        {"mode": "facts", "q": "Orbit", "related": True},
        {"q": "Orbit", "context_chars": 4001},
        {"mode": "search", "cursor": "unrelated", "q": "Orbit"},
    ],
)
def test_conflicting_options_are_rejected(site, args):
    assert site.post(URL, json=args).status_code == 400


def test_model_exclusion_precedes_limit_and_title_overlap(site, store):
    seed(store, SPEC, key="base", product="Point")
    seed(store, SPEC.replace("32g", "99g"), key="pro", product="Point Pro")
    row = ask(site, q="不要 Point Pro，只要 Point 的重量", limit=1)["results"][0]
    assert row["product"] == "Point" and row["value"] == "32g"


def test_explicit_file_only_collection_uses_catalog(site, key):
    headers = key(
        scopes=["files.read", "search", "text.read"],
        files_collections=["shapes"],
        search_collections=["products-docs"],
        text_collections=[INTERNAL],
    )
    for args in ({"q": "Magnolia"}, {"filters": {"sku": "TEST-B"}}):
        body = {"collections": ["shapes"], **args}
        response = site.post(URL, headers=headers, json=body)
        assert response.status_code == 200
        assert response.json() == site.post(URL, headers=headers, json=dict(body, mode="files")).json()
        assert response.json()["retrieval"]["reason"] == "files"
        assert site.post(URL, headers=headers, json=dict(body, mode="search")).status_code == 403
    assert (
        site.post(URL, headers=headers, json={"q": "Orbit", "collections": [INTERNAL]}).status_code
        == 403
    )


def test_nested_file_cursor_stays_with_file_query(site):
    files = {"collections": ["shapes"], "q": "结构文件", "selection": "list", "limit": 1}
    query = {"q": "Magnolia 重量", "collections": ["products-docs"], "files": files}
    first = ask(site, **query)["files"]
    cursor = first["next_cursor"]
    second = ask(site, **dict(query, files=dict(files, cursor=cursor)))["files"]
    assert first["results"][0]["asset_id"] != second["results"][0]["asset_id"]
    assert site.post(URL, json=dict(query, cursor=cursor)).status_code == 400


def test_lookup_prefix_keeps_context_on_inline_hit(site, store):
    text = "# Guide\n\n" + "word " * 110 + "FrostSignal " + "tail " * 25
    seed(store, text, key="long", product="Cedar")
    hit = ask(site, q="在知识库查询 FrostSignal", retrieval="semantic", context_chars=32)
    row = hit["results"][0]
    assert "FrostSignal" in row["context"]["text"]
    assert row["context"]["citation"]["asset_id"] == row["citation"]["asset_id"]
    route = hit["retrieval"]
    assert route["requested"] == "semantic" and route["route"] == "local"
    assert route["forced_local"] == "lookup_prefix" and not route["embedding"] and not route["judge"]
