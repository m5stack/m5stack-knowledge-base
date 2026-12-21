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
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_center_api import BODY, GUIDE, item, tool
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
