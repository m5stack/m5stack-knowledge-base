"""Exercise the actual application through both protocols, including legacy guest discovery."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kb import indexes, knowledge, parsers, recovery, worker
from kb.app import create_app
from kb.center import CENTER
from kb.client import center, fetch_original, query, read
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_lan import HOST, rpc, session
from tests.test_models import seed

GUIDE = "zh_CN/arduino/magnolia/demo.md"
BODY = "# Magnolia Arduino 快速上手\n\n## 连接\n\n选择开发板，再上传示例程序。\n\n## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n| 产品重量 | 1024g |\n"
SCREENED = "en/guide/sync.md"


def item(store, path, text, **more):
    props = {
        "path": path,
        "path_in_repo": "static/" + path,
        "source": CENTER,
        "source_rev": "b" * 40,
        "role": "tutorial",
        "family": path.split("/")[1],
        "locale": path.split("/")[0],
        "title": text.splitlines()[0].strip("# "),
    }
    with store.connect() as db, transaction(db):
        return publish(
            db, CENTER, "key-" + path.replace("/", "-"), props | more, stage(store, path, text.encode())
        )


@pytest.fixture
def live(store, admin, monkeypatch):
    seed(
        store,
        "# Magnolia\n\n## 规格参数\n\n| 参数 | 说明 |\n| --- | --- |\n| 产品重量 | 32g |\n",
        product="Magnolia",
    )
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (CENTER,))
    item(store, GUIDE, BODY, related_products=["Magnolia"])
    item(store, SCREENED, "# Demo sync\n\nSupply [REDACTED] via settings.\n", original_sha256="e" * 64)
    assert worker.run(store, once=True) == {"ready": 2}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"products-docs,{CENTER}")
    with session(create_app(store)) as c:
        yield c


def tool(http, name, **args):
    result = rpc(http, "tools/call", name=name, arguments=args)
    assert not result["isError"], result
    assert result["structuredContent"] == json.loads(result["content"][0]["text"])
    return result["structuredContent"]


def test_directory_discovery_scope_and_backwards_compatibility(live, admin):
    assert live.get("/api/v1/center", headers=admin).status_code == 403
    assert live.get("/api/v1/center", headers={"Authorization": "Bearer invalid"}).status_code == 401
    tools = rpc(live, "tools/list")["tools"]
    assert len(tools) == 7 and "docs_center" in {t["name"] for t in tools}
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    schemas = {t["name"]: t["inputSchema"]["properties"] for t in tools}
    for name in ["find_files", "search", "facts"]:
        assert CENTER in schemas[name]["collections"]["anyOf"][0]["items"]["enum"]
    assert CENTER in schemas["list_files"]["collection"]["enum"]
    del live.headers["user-agent"]
    legacy = live.post(
        "/mcp",
        headers={"Accept-Encoding": "identity"},
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
    ).json()
    assert len(legacy["result"]["tools"]) == 6
    doc = live.get("/api/v1/center").json()
    assert doc == tool(live, "docs_center")
    assert doc["total"] == doc["indexed"] == 2 and doc["redacted"] == 1
    assert center.directory(doc)["facets"]["locale"] == {"zh_CN": 1, "en": 1}
    published = "2026-12-15T04:05:06.000+00:00"
    assert center.directory(doc | {"published_at": published})["published_at"] == published
    for bad in [{"coverage_sha256": "b" * 40}, {"published_at": "yesterday"}]:
        with pytest.raises(center.Failure):
            center.directory(doc | bad)
    assert rpc(live, "tools/call", name="docs_center", arguments={"collection": "rules"})["isError"]
    assert live.post("/api/v1/admin/reindex", json={"collection": CENTER}).status_code == 403


def test_product_and_tutorial_are_separate_sources(live, store):
    for mode in ("facts", "search"):
        r = tool(live, mode, q="Magnolia 产品重量")
        assert r["outcome"] == "found" and [a["value"] for a in r["results"]] == ["32g"]
    explicit = tool(live, "facts", q="Magnolia 产品重量", collections=[CENTER])
    assert explicit["outcome"] == "insufficient_evidence" and not explicit["results"]
    absent = tool(live, "search", q="Magnolia QZAP 设备注册教程")
    assert not absent["results"] and absent["retrieval"]["reason"] == "docs_center"
    for scope in ({"collections": [CENTER]}, {}):
        args = dict(q="Magnolia Arduino 快速上手教程", filters={"locale": "zh_CN"}, **scope)
        result = live.post("/api/v1/search", json=args).json()
        assert result == tool(live, "search", **args)
        assert result["retrieval"]["reason"] == "docs_center" and result["total"] == 1
        row = result["results"][0]
        assert row["type"] == "passage" and {"title", "content"} <= row["scores"].keys()
        location = query.evidence(row)["citation"]
        assert location["path"] == "static/" + GUIDE and location["locale"] == "zh_CN"
        assert location["source_url"] == "https://docs.m5stack.com/" + GUIDE[:-3]
        assert row["title_source"]["document"] == "Magnolia Arduino 快速上手"
        args = {k: location[k] for k in ("doc_id", "revision", "asset_id")}
        response = tool(live, "read", line=location["line_start"], before=3, **args)
        assert (
            "示例程序" in response["text"]
            and response["citation"]["source_url"] == location["source_url"]
        )
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=0 WHERE id=?", (CENTER,))
    for cite in [
        tool(live, "read", **args)["citation"],
        tool(live, "search", collections=[CENTER], filters={"locale": "zh_CN"})["results"][0][
            "citation"
        ],
    ]:
        assert "path" not in cite and "source_url" not in cite


def test_explicit_locators_do_not_need_collection_or_intent(live):
    expected = tool(live, "find_files", collections=[CENTER], filters={"path": GUIDE})["results"][0]
    for filters in (
        {"path": GUIDE},
        {"path": "static/" + GUIDE},
        {"path_in_repo": "static/" + GUIDE},
        {"asset_id": expected["asset_id"]},
        {"family": "arduino"},
    ):
        assert tool(live, "find_files", filters=filters)["results"] == [expected]
        hits = tool(live, "search", filters=filters)["results"]
        assert hits and {r["citation"]["asset_id"] for r in hits} == {expected["asset_id"]}
    assert not tool(live, "search", filters={"path": GUIDE, "locale": "ja"})["results"]


def test_scoped_reader_never_gains_collection_access(store, client, key):
    who = key(scopes=["search"], search_collections=["products-docs"])
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?,'sync',1)", (CENTER,))
    item(store, GUIDE, BODY)
    assert worker.run(store, once=True) == {"ready": 1}
    client.headers.update(who)
    assert client.get("/api/v1/center").status_code == 403
    assert (
        client.post("/api/v1/search", json={"q": "上手教程", "collections": [CENTER]}).status_code
        == 403
    )
    assert "docs_center" not in {r["name"] for r in rpc(client, "tools/list")["tools"]}
    available = rpc(client, "tools/list")["tools"]
    assert CENTER not in json.dumps(available)
    schema = next(t["inputSchema"] for t in available if t["name"] == "search")
    assert schema["properties"]["collections"]["anyOf"][0]["items"]["enum"] == ["products-docs"]
    assert (
        rpc(client, "tools/call", name="docs_center", arguments={})["structuredContent"]["status"]
        == 403
    )
    assert not tool(client, "search", q="Magnolia Arduino 快速上手教程")["results"]


@pytest.mark.parametrize("detected", [None, "text/plain"])
def test_markdown_metadata_is_independent_of_host_mime_registry(live, monkeypatch, detected):
    monkeypatch.setattr("kb.originals.mimetypes.guess_type", lambda name: (detected, None))
    result = tool(
        live, "find_files", collections=[CENTER], selection="list", filters={"product": "Magnolia"}
    )
    (row,) = result["results"]
    assert row["path"] == GUIDE and row["mime"] == "text/markdown"
    item = live.get("/api/v1/files/" + row["asset_id"]).json()
    assert item["sha256"] == row["sha256"] and item["mime"] == row["mime"]


def test_directory_metadata_download_and_redacted_copy(live):
    full = tool(
        live, "find_files", collections=[CENTER], selection="list", filters={"product": "Magnolia"}
    )
    assert len(full["results"]) == 1 and full["results"][0]["path"] == GUIDE
    args = {"collections": [CENTER], "filters": {"locale": "en"}}
    result = tool(live, "search", **args)
    assert result["total"] == 1
    row = result["results"][0]
    ref = query.evidence(row)["citation"]
    assert ref["redacted"] and "source_url" not in ref
    page = tool(live, "get_original_file", asset_id=ref["asset_id"])
    assert page["redacted"] and "source_url" not in page and "original_sha256" not in page
    assert live.get(page["links"]["original"]).content.endswith(b"Supply [REDACTED] via settings.\n")
    loc = {k: ref[k] for k in ("doc_id", "revision", "asset_id")}
    for via in (True, False):
        got = read.request(
            live, SimpleNamespace(**loc, mcp=via, limit=400, offset=0, before=0, line=None)
        )
        assert got["citation"]["redacted"] and "[REDACTED]" in got["text"]
        args = fetch_original.parse(
            ["find", "--collection", CENTER, "--filters", '{"locale":"en"}']
            + (["--mcp"] if via else [])
        )
        got = fetch_original.find(live, args)
        assert got["results"][0]["redacted"]
    with pytest.raises(fetch_original.Failure):
        fetch_original.guide_fields(dict(page, source_url="https://docs.m5stack.com/en/guide/sync"))


def test_isolated_fts_survives_rebuild_and_rejects_wrong_partition(live, store):
    assert recovery.rebuild(store)["ready"] == 3
    with store.connect() as db, store.connect(index=True) as idx:
        rows = indexes.inventory(db)
        indexes.validate(idx, rows, knowledge.PARSER_VERSION)
        with (
            pytest.raises(HTTPException, match="Incomplete documentation page index"),
            transaction(idx),
        ):
            idx.execute("DELETE FROM center_terms")
            indexes.validate(idx, rows, knowledge.PARSER_VERSION)
        with pytest.raises(HTTPException, match="Incomplete full-text index"), transaction(idx):
            idx.execute(
                "INSERT INTO chunks_fts(rowid,title,heading,body) SELECT rowid,title,heading,body FROM center_fts"
            )
            idx.execute("DELETE FROM center_fts")
            indexes.validate(idx, rows, knowledge.PARSER_VERSION)
    assert tool(live, "search", collections=[CENTER], filters={"family": "arduino"})["total"] == 1


def test_each_download_has_one_name_and_one_url(live, store):
    path = "json/download.json"
    entries = [
        {"Name": "Example " + system, "Type": "link", "Link": "https://docs.example.org/" + system}
        for system in ["Linux", "macOS", "Windows"]
    ]
    raw = json.dumps({"resource": {"Tools": {"list": entries}}}, indent=2)
    item(store, path, raw, title="Downloads", role="service", family="download", locale="multi")
    assert worker.run(store, once=True) == {"ready": 1}
    with store.connect(index=True) as db:
        chunks = db.execute(
            "SELECT heading,snippet,line_start,line_end FROM chunks WHERE heading LIKE 'Tools%' ORDER BY line_start"
        ).fetchall()
        assert len(chunks) == len(entries)
        for (heading, snippet, start, end), entry in zip(chunks, entries, strict=True):
            assert heading.endswith(entry["Name"])
            assert entry["Link"] in snippet and snippet.count("https://") == 1
            assert entry["Link"] in "\n".join(raw.splitlines()[start - 1 : end])
    result = tool(live, "search", collections=[CENTER], filters={"family": "download"})
    assert result["results"][0]["citation"]["source_url"] == "https://docs.m5stack.com/en/download"


def test_json_cites_repeated_objects_and_ignores_braces_in_strings():
    entry = {"title": 'A { "quoted" } name', "link": "/a"}
    data = {
        "Contents": [{"category": key, "detail": [entry]} for key in ["Alpha", "Beta"]],
        "Introduction": {"title": "Intro", "desc": "late"},
    }
    raw = json.dumps(data, indent=2)
    parsed = parsers.parse({"path": "json/start_page_en.json", "collection": CENTER}, raw.encode())
    assert len(parsed.passages) == 3
    for p, label in zip(parsed.passages, ["Alpha", "Beta", "Intro"], strict=True):
        assert p.heading.startswith(label)
        lines = raw.splitlines()[p.line_start - 1 : p.line_end]
        if label == "Intro":
            assert lines[0].strip() == '"Introduction": {'
        obj = json.loads("{" + "\n".join(lines).partition("{")[2])
        assert obj == json.loads(p.snippet)
        assert obj == (entry if label != "Intro" else data["Introduction"])


@pytest.mark.parametrize(
    "text", ["[]", "null", "{}", '{"resource": null}', '{"resource": {}, "resource": {}}']
)
def test_malformed_directories_rejected(text):
    with pytest.raises(ValueError):
        parsers.parse({"path": "json/download.json", "collection": CENTER}, text.encode())
