"""End-to-end rule publication and lookup on isolated, authenticated manifests."""

import concurrent.futures
import hashlib
import json

import pytest
from fastapi import HTTPException

from kb.access import identify
from kb.importer import Source, sync
from kb.originals import blob_path
from kb.rules import RulesQuery, applicable_rules

ADMIN = "/api/v1/admin/rules"
LOOKUP = "/api/v1/rules"
SCOPE = {
    "repos": ["demo/firmware"],
    "actions": ["commit"],
    "paths": ["src/**"],
    "branches": ["main", "release/*"],
}
CONTEXT = {
    "repo": "demo/firmware",
    "paths": ["src/core/display.cpp", "test/screen.cpp"],
    "action": "commit",
    "branch": "main",
    "as_of": "2026-12-18",
}


def rule(rule_id="quality", **kwargs):
    return {
        "rule_id": rule_id,
        "title": "检查提交标题",
        "severity": "must",
        "priority": 10,
        "scope": SCOPE,
        "effective_from": "2026-12-01",
        "owner": "dev-team",
        "review_at": "2026-12-19",
        "status": "active",
    } | kwargs


@pytest.fixture
def reader(key):
    return key(scopes=["search"], search_collections=["rules"])


def publish(client, admin, body):
    response = client.post(ADMIN, headers=admin, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def inspect_rules(client, reader, **changes):
    response = client.get(LOOKUP, headers=reader, params=CONTEXT | changes)
    assert response.status_code == 200, response.text
    return response.json()


def rpc(client, reader, method="tools/call", name="applicable_rules", args=None):
    params = (
        {"name": name, "arguments": CONTEXT if args is None else args} if method == "tools/call" else {}
    )
    response = client.post(
        "/mcp", headers=reader, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )
    assert response.status_code == 200
    return response.json()


def test_only_published_rules_can_apply(client, key, admin, reader, store, tmp_path):
    writer = key(scopes=["write"], write_collections=["rules", "progress"])
    view = key(scopes=["admin.read"])
    for identity in (writer, view, reader):
        assert client.post(ADMIN, headers=identity, json=rule()).status_code == 403
    for identity in (admin, view, writer, key(scopes=["search"], search_collections=["progress"])):
        assert client.get(LOOKUP, headers=identity, params=CONTEXT).status_code == 403

    same_text = {"markdown": json.dumps(rule())}
    regular = "/api/v1/collections/progress/docs/sample"
    assert client.put(regular, headers=writer, json=same_text).status_code == 200
    protected = "/api/v1/collections/rules"
    assert client.put(protected + "/docs/sample", headers=writer, json=same_text).status_code == 403
    assert (
        client.post(
            protected + "/files", headers=writer, files={"file": ("sample.json", same_text["markdown"])}
        ).status_code
        == 403
    )
    file = tmp_path / "sample.json"
    file.write_text(same_text["markdown"])
    source = Source(
        source="simulated",
        collection="rules",
        source_rev="one",
        root=".",
        entries=[{"path": file.name}],
    )
    with pytest.raises(HTTPException) as error:
        sync(store, source, tmp_path)
    assert error.value.status_code == 403
    assert inspect_rules(client, reader)["outcome"] == "not_found"
    publisher = key(scopes=["admin.write"])
    receipt = publish(client, publisher, rule())
    assert receipt["revision"] == 1 and receipt["status"] == "published"
    assert inspect_rules(client, reader)["total"] == 1


def test_projection_original_permissions_and_audit(client, key, admin, reader, store):
    body = rule(title="内部管理字段", statement="检查版本号", constraint_id="identifier-only")
    receipt = publish(client, admin, body)
    response = inspect_rules(client, reader)
    row = response["results"][0]
    assert row["statement"] == body["statement"] and row["stale"] is False
    assert row["matched_paths"] == ["src/core/display.cpp"]
    assert not {"title", "scope", "constraint_id", "links", "path"}.intersection(row)
    cite = row["citation"]
    assert cite["revision"] == row["revision"] == 1
    assert cite["collection"] == "rules" and cite["asset_id"] == receipt["asset_id"]
    assert cite["doc_id"] == receipt["doc_id"] and cite["line_start"] == cite["line_end"] == 1
    assert not {"path", "links"}.intersection(cite)
    direct = f"/api/v1/files/{cite['asset_id']}/original"
    assert client.get(direct, headers=reader).status_code == 403
    assert client.get(direct, headers=admin).status_code == 403
    read_all = key(
        scopes=["search", "files.read"], search_collections=["rules"], files_collections=["rules"]
    )
    projected = inspect_rules(client, read_all)["results"][0]["citation"]
    assert projected["links"] == {"original": direct}
    raw = client.get(direct, headers=read_all)
    assert raw.status_code == 200 and hashlib.sha256(raw.content).hexdigest() == cite["sha256"]
    assert json.loads(raw.content)["scope"] == body["scope"]
    updated = client.patch("/api/v1/admin/collections/rules", headers=admin, json={"show_path": True})
    assert updated.status_code == 200
    assert inspect_rules(client, reader)["results"][0]["citation"]["path"] == "quality.json"

    with store.connect() as db:
        use = [dict(r) for r in db.execute("SELECT * FROM audit WHERE action='rules.use:quality'")]
        assert len(use) == 3
        for item in use:
            assert item["revision"] == 1 and item["doc_id"] == receipt["doc_id"]
            assert item["timestamp"] and len(item["query_hash"]) == 64
        assert CONTEXT["repo"] not in json.dumps(use)
        assert body["statement"] not in json.dumps(use, ensure_ascii=False)


def test_globs_are_anchored_and_results_are_a_union(client, admin, reader):
    publish(client, admin, rule("common"))
    publish(client, admin, rule("specific", scope=SCOPE | {"paths": ["src/core/**"]}))
    publish(client, admin, rule("tests", priority=30, scope=SCOPE | {"paths": ["test/*.cpp"]}))
    publish(client, admin, rule("wild", priority=5, scope=SCOPE | {"paths": ["src/**/board?.cpp"]}))
    paths = [
        "src/board1.cpp",
        "src/core/board2.cpp",
        "src/core/board2.cpp",
        "test/a.cpp",
        "test/core/b.cpp",
        "src-old/file.cpp",
    ]
    response = inspect_rules(client, reader, paths=paths, branch="release/1.2")
    assert [r["rule_id"] for r in response["results"]] == ["tests", "specific", "common", "wild"]
    assert [r["matched_paths"] for r in response["results"]] == [
        ["test/a.cpp"],
        ["src/core/board2.cpp"],
        paths[:2],
        paths[:2],
    ]
    assert response["resolved_filters"]["paths"] == list(dict.fromkeys(paths))
    for change in (
        {"repo": "other/firmware"},
        {"branch": "release/1/fix"},
        {"branch": "dev"},
        {"paths": ["src-old/file.cpp"]},
        {"action": "merge"},
        {"paths": ["SRC/core.c"]},
    ):
        assert inspect_rules(client, reader, **change)["outcome"] == "not_found"


def test_open_interval_and_scheduled_replacement(client, admin, reader):
    publish(client, admin, rule())
    assert inspect_rules(client, reader, as_of="2026-11-30")["total"] == 0
    assert inspect_rules(client, reader, as_of="2026-12-01")["results"][0]["stale"] is False
    assert inspect_rules(client, reader, as_of="2026-12-19")["results"][0]["stale"] is True
    assert inspect_rules(client, reader, as_of="2031-01-01")["total"] == 1
    second = rule(
        expected_revision=1, effective_from="2027-01-01", effective_to="2027-02-01", title="新版"
    )
    assert publish(client, admin, second)["revision"] == 2
    assert inspect_rules(client, reader)["results"][0]["revision"] == 1
    assert inspect_rules(client, reader, as_of="2027-01-01")["results"][0]["revision"] == 2
    assert inspect_rules(client, reader, as_of="2027-02-01")["total"] == 0
    publish(client, admin, rule(expected_revision=2, status="retired", effective_from="2027-01-17"))
    assert inspect_rules(client, reader, as_of="2027-01-16")["results"][0]["revision"] == 2
    assert inspect_rules(client, reader, as_of="2027-01-17")["total"] == 0


def test_conditional_update_rollback_and_withdrawal(client, admin, reader):
    first = publish(client, admin, rule())
    assert client.post(ADMIN, headers=admin, json=rule()).status_code == 428
    assert client.post(ADMIN, headers=admin, json=rule(expected_revision=0)).status_code == 409
    headers = {**admin, "If-Match": '"1"'}
    assert client.post(ADMIN, headers=headers, json=rule(expected_revision=2)).status_code == 400
    same = client.post(ADMIN, headers=headers, json=rule()).json()
    assert same["status"] == "unchanged" and same["asset_id"] == first["asset_id"]

    def race(title):
        return client.post(ADMIN, headers=headers, json=rule(title=title))

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        updates = list(pool.map(race, ["first", "second"]))
    assert sorted(response.status_code for response in updates) == [200, 409]
    assert inspect_rules(client, reader)["results"][0]["revision"] == 2
    url = "/api/v1/admin/docs/" + first["doc_id"]
    rollback = client.post(
        url + "/rollback", headers=admin, json={"expected_revision": 2, "revision": 1}
    )
    assert rollback.status_code == 200 and rollback.json()["revision"] == 3
    restored = inspect_rules(client, reader)["results"][0]
    assert restored["statement"] == rule()["title"] and restored["revision"] == 3
    assert client.delete(url, headers={**admin, "If-Match": '"3"'}).status_code == 200
    assert inspect_rules(client, reader, as_of="2026-12-02")["results"] == []
    assert client.post(ADMIN, headers=admin, json=rule()).status_code == 409


def test_conflicts_require_shared_paths_and_are_symmetric(client, admin, reader):
    publish(client, admin, rule("sign", constraint_id="signed"))
    publish(
        client,
        admin,
        rule("forbid", severity="must_not", constraint_id="signed", priority=1, title="禁用签名"),
    )
    publish(client, admin, rule("explicit", conflicts_with=["sign", "off-scope"]))
    publish(
        client,
        admin,
        rule(
            "test-only",
            severity="must_not",
            constraint_id="signed",
            scope=SCOPE | {"paths": ["test/**"]},
        ),
    )
    publish(client, admin, rule("advice", severity="should", constraint_id="signed"))
    response = inspect_rules(client, reader)
    assert response["outcome"] == "conflict"
    conflicts = {r["rule_id"]: set(r["conflicts_with"]) for r in response["results"]}
    assert conflicts == {
        "sign": {"forbid", "explicit"},
        "forbid": {"sign"},
        "explicit": {"sign"},
        "test-only": set(),
        "advice": set(),
    }


def test_raw_statement_is_not_executed_and_failed_original_is_not_an_empty_set(
    client, admin, reader, store, tmp_path
):
    marker = tmp_path / "untouched"
    text = f"touch {marker}"
    publish(client, admin, rule(statement=text))
    response = inspect_rules(client, reader)
    assert not marker.exists() and response["results"][0]["statement"] == text
    blob_path(store, response["results"][0]["citation"]["sha256"]).unlink()
    for _ in range(2):
        failed = client.get(LOOKUP, params=CONTEXT, headers=reader)
        assert failed.status_code == 503 and "results" not in failed.json()


@pytest.mark.parametrize("missing", CONTEXT)
def test_required_context(client, reader, missing):
    args = dict(CONTEXT)
    del args[missing]
    assert client.get(LOOKUP, headers=reader, params=args).status_code == 400


def test_invalid_context_and_rule_payloads(client, reader, admin):
    for changes in (
        {"paths": ["../bad"]},
        {"action": ""},
        {"branch": "release/*"},
        {"paths": ["/abs"]},
        {"as_of": "20261201"},
        {"as_of": "2026-02-29"},
        {"repo": "other//repo"},
        {"extra": "ignored"},
    ):
        assert client.get(LOOKUP, headers=reader, params=CONTEXT | changes).status_code == 400
    for changes in (
        {"effective_to": "2026-12-01"},
        {"review_at": 1691846200},
        {"severity": "forbid"},
        {"scope": SCOPE | {"paths": []}},
        {"scope": SCOPE | {"paths": ["src/**.txt"]}},
        {"rule_id": "../x"},
        {"statement": " "},
        {"owner": " "},
        {"statement": "x" * 257},
        {"priority": True},
        {"conflicts_with": ["quality"]},
        {"command": "untrusted"},
    ):
        assert client.post(ADMIN, headers=admin, json=rule(**changes)).status_code == 400
    assert inspect_rules(client, reader)["results"] == []


def test_mcp_and_three_argument_helper_match_http(client, admin, reader, key, store):
    publish(client, admin, rule())
    http = inspect_rules(client, reader)
    with store.connect() as db:
        identity = identify(db, token=reader["Authorization"].removeprefix("Bearer "))
        assert applicable_rules(db, identity, RulesQuery(**CONTEXT)) == http
    result = rpc(client, reader)["result"]
    assert not result["isError"] and result["structuredContent"] == http
    assert json.loads(result["content"][0]["text"]) == http
    assert rpc(client, reader, args={})["result"]["structuredContent"]["status"] == 400
    unrelated = key(scopes=["search"], search_collections=["products-docs"])
    assert rpc(client, unrelated)["result"]["structuredContent"]["status"] == 403
    for actor, visible in ((reader, True), (unrelated, False), (admin, False)):
        tools = rpc(client, actor, method="tools/list")["result"]["tools"]
        assert ("applicable_rules" in {t["name"] for t in tools}) is visible
        assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert rpc(client, admin, name="publish_rule")["error"]["code"] == -32602


def test_live_mcp_sdk_matches_http(store, admin):
    """Use a fresh loopback server and the official Streamable HTTP client."""
    import asyncio

    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from benchmarks.replay_files import service

    async def compare(base, reader, expected):
        async with (
            httpx.AsyncClient(headers=reader, trust_env=False) as http,
            streamable_http_client(base + "/mcp", http_client=http) as (rx, tx, _),
            ClientSession(rx, tx) as mcp,
        ):
            await mcp.initialize()
            tools = await mcp.list_tools()
            rule_tool = next(tool for tool in tools.tools if tool.name == "applicable_rules")
            assert set(rule_tool.inputSchema["required"]) == set(CONTEXT)
            assert rule_tool.annotations.readOnlyHint is True
            response = await mcp.call_tool("applicable_rules", CONTEXT)
            assert not response.isError and response.structuredContent == expected
            missing = await mcp.call_tool("applicable_rules", {})
            assert missing.isError and missing.structuredContent["status"] == 400

    with service(store, live=True) as client:
        publish(client, admin, rule("one"))
        publish(client, admin, rule("two", severity="must_not"))
        created = client.post(
            "/api/v1/admin/keys",
            headers=admin,
            json={"name": "mcp", "scopes": ["search"], "search_collections": ["rules"]},
        )
        assert created.status_code == 201
        reader = {"Authorization": "Bearer " + created.json()["token"]}
        expected = inspect_rules(client, reader)
        assert expected["outcome"] == "conflict"
        asyncio.run(compare(str(client.base_url).rstrip("/"), reader, expected))
