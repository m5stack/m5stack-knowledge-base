"""Combined content/file client against real loopback HTTP and MCP endpoints."""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

from benchmarks.replay_files import FIXTURE, seed, service
from kb.access import Policy, issue, revoke
from kb.client import query
from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run

QUESTION = "DemoBoard 的 Flash 多大"
MIXED = [
    QUESTION,
    "--facts",
    "--collection",
    "products-docs",
    "--filters",
    '{"sku":"TEST-B"}',
    "--files",
    "找一下 TEST-B 的原理图",
    "--file-collection",
    "schematics",
    "--file-filters",
    '{"hardware_version":"v2.0"}',
]
SPEC = "## 规格参数\n| 项目 | 参数 | 条件 |\n| --- | --- | --- |\n"


@pytest.fixture(params=[False, True], ids=["http", "mcp"])
def live(request):
    mcp = request.param
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        store = Store(root / "store")
        fixture = json.loads(FIXTURE.read_text())
        keys, assets = seed(store, fixture)
        with store.connect() as db, transaction(db):
            keys["both"] = issue(
                db,
                Policy(
                    name="both",
                    scopes=["files.read", "search"],
                    files_collections=["products-docs", "schematics", "firmware", "datasheets"],
                    search_collections=["products-docs"],
                ),
                actor="fixture",
            )
            for key, product, sku, size in (
                ("base", "DemoBoard", "TEST-B", 12),
                ("older", "Clash7", "CL7", 3),
                ("other", "Clash7", "CL7", 6),
            ):
                page = f"hidden-folder/{key}.md"
                body = (
                    SPEC + f"| Flash | {size}MB | 标准配置 |\n"
                    "| 待机电流 | USB 5V@23mA / Grove 3V@12mA | 待机 |\n"
                    "\n## 引脚\n信号 CTRL_ENABLE 控制输出。\n"
                    "\n## 规格参数\n|项目|参数|\n|---|---|\n| 机械端子间距 | 2.8 mm |\n"
                )
                publish(
                    db,
                    "products-docs",
                    key,
                    {"path": page, "product": product, "sku": sku},
                    stage(store, page, body.encode()),
                )
            db.execute("UPDATE collections SET show_path=1")
        run(store, once=True)
        token_file = root / "token"
        with service(store, live=True) as svc:

            def invoke(*args, who="both", code=0):
                token_file.write_text(keys[who]["token"])
                result = subprocess.run(
                    [sys.executable, "-m", "ops.query", *args, *(["--mcp"] if mcp else [])],
                    env={"BASE_URL": str(svc.base_url), "KB_TOKEN_FILE": str(token_file)},
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                text = result.stdout + result.stderr
                for private in (
                    keys[who]["token"],
                    str(root),
                    str(svc.base_url),
                    "/api/",
                    "links",
                    "next_cursor",
                    "hidden-folder",
                    "resolved_filters",
                    "doc_key",
                    "traceback",
                ):
                    assert private not in text
                assert result.returncode == code and not result.stderr
                return json.loads(result.stdout)

            yield invoke, store, assets, keys, mcp
        with store.connect() as db:
            # A missing blob emits original.unavailable without any download.
            assert not db.execute(
                "SELECT 1 FROM audit WHERE action LIKE '%/original' OR action='mcp.get_original_file'"
            ).fetchone()


def test_missing_power_is_a_clarification_and_selection_retains_original(live):
    invoke, *_ = live
    first = invoke("DemoBoard 待机电流")["content"]
    assert first["outcome"] == "ambiguous" and "电压" in first["clarification"]
    assert "matched_condition" not in first["results"][0]
    second = invoke("DemoBoard 3V 待机电流", "--facts")["content"]
    assert second["outcome"] == "found"
    (item,) = second["results"]
    assert item["matched_condition"] == "Grove 3V@12mA"
    assert item["value"] == "USB 5V@23mA / Grove 3V@12mA"
    assert first["results"][0]["citation"] == item["citation"]
    assert invoke("DemoBoard USB 3V 待机电流")["content"]["outcome"] == "insufficient_evidence"


def test_electrical_reading_keeps_the_selected_property_and_table_location(live):
    invoke, store, *_ = live
    path = "readings.md"
    with store.connect() as db, transaction(db):
        body = (
            "## 规格参数\n|项目|参数|\n|---|---|\n|功耗|待机状态: DC 5V@23mA<br>工作状态: DC 5V@41mA|\n"
        )
        publish(
            db,
            "products-docs",
            "readings",
            {"path": path, "product": "MeterBoard", "sku": "E924"},
            stage(store, path, body.encode()),
        )
    assert run(store, once=True) == {"ready": 1}
    for state, key, value in [("待机", "standby_current", "23mA"), ("工作", "current", "41mA")]:
        result = invoke(f"MeterBoard 在 5 V 供电时的{state}电流是多少毫安")["content"]
        assert result["outcome"] == "found"
        (row,) = result["results"]
        assert row["attribute"] == "功耗" and row["matched_key"] == key
        assert row["key"] != row["matched_key"] and row["unit"] == "mA"
        assert row["matched_condition"] == f"{state}状态: DC 5V@{value}"
        assert row["citation"]["header_line"] == 2 and row["citation"]["line_start"] == 4
    assert (
        invoke("MeterBoard 在 9V 供电时的工作电流是多少")["content"]["outcome"]
        == "insufficient_evidence"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [("matched_key", 5), ("key", []), ("matched_key", " "), ("header_line", 0), ("header_line", 4)],
)
def test_invalid_table_metadata_is_rejected(field, value):
    row = {
        "type": "fact",
        "attribute": "功耗",
        "value": "工作 41mA",
        "citation": {
            "doc_id": "d_doc",
            "asset_id": "a_file",
            "revision": 1,
            "collection": "products-docs",
            "line_start": 4,
            "line_end": 4,
        },
    }
    target = row["citation"] if field == "header_line" else row
    target[field] = value
    with pytest.raises(query.Failure):
        query.evidence(row)


def test_family_choice_survives_limit_and_keeps_an_unanswered_variant(live):
    invoke, store, *_ = live
    with store.connect() as db, transaction(db):
        for index, model in enumerate(["Unit Bench-10", "Unit Bench-20"], 1):
            path = f"family/{index}.md"
            body = SPEC + ("| Flash | 8MB | 默认 |" if index == 1 else "| 产品重量 | 20g | 默认 |")
            publish(
                db,
                "products-docs",
                f"model-{index}",
                {"path": path, "product": model, "sku": f"B400-{index}", "series": "Bench"},
                stage(store, path, body.encode()),
            )
    assert run(store, once=True) == {"ready": 2}
    for q in ["Unit Bench 的 Flash 多大", "B400 的 Flash 多大"]:
        first = invoke(q, "--facts", "--limit", "1")["content"]
        assert first["outcome"] == "ambiguous" and first["total"] == 1
        assert first["candidate_products"] == ["Unit Bench-10", "Unit Bench-20"]
        assert first["coverage"]["missing_products"] == ["Unit Bench-20"]
        absent = invoke(q, "--filters", '{"product":"Unit Bench-20"}')["content"]
        assert absent["outcome"] == "insufficient_evidence" and not absent["results"]
        match = invoke(q, "--filters", '{"sku":"B400-1"}')["content"]
        assert match["outcome"] == "found" and match["results"][0]["value"] == "8MB"


@pytest.mark.parametrize("missing", [None, 1, "", "  ", []])
def test_malformed_clarifications_are_rejected(missing):
    body = {"outcome": "ambiguous", "total": 0, "results": [], "clarification": missing}
    with (
        httpx.Client(
            base_url="http://localhost",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)),
        ) as client,
        pytest.raises(query.Failure),
    ):
        query.content(client, query.parse(["technical"]))


def test_file_requests_need_only_one_question_and_one_endpoint(live):
    invoke, store, _, _, mcp = live
    ambiguous = invoke("DemoBoard 原理图", "--limit", "1")
    assert set(ambiguous) == {"files"}
    assert ambiguous["files"]["outcome"] == "ambiguous"
    assert ambiguous["files"]["truncated"] is True and ambiguous["files"]["clarification"]
    single = invoke("TEST-B 原理图", "--filters", '{"hardware_version":"v2.0"}')
    assert set(single) == {"files"} and single["files"]["outcome"] == "found"
    assert single["files"]["results"][0]["hardware_version"] == "v2.0"
    missing = invoke("ghost123.bin")
    assert missing["files"] == {"outcome": "not_found", "results": [], "total": 0}
    with store.connect() as db:
        actions = [r[0] for r in db.execute("SELECT action FROM audit ORDER BY id")]
        assert actions[-3:] == (["mcp.search"] if mcp else ["POST /api/v1/search"]) * 3


def test_two_authorized_queries_are_scoped_independently(live):
    invoke, store, assets, _, mcp = live
    both = invoke(*MIXED)
    assert both["content"]["outcome"] == both["files"]["outcome"] == "found"
    (fact,) = both["content"]["results"]
    assert fact["type"] == "fact" and fact["value"] == "12MB" and fact["unit"] == "MB"
    assert fact["condition"] == "标准配置" and "snippet" not in fact
    cite = fact["citation"]
    assert cite["collection"] == "products-docs"
    assert cite["revision"] == 1 and cite["doc_id"] and cite["asset_id"]
    assert cite["line_start"] == cite["line_end"] == 4 and cite["column"] == 2
    _, receipt, data = assets["a02"]
    (row,) = both["files"]["results"]
    assert row["asset_id"] == receipt["asset_id"] and row["hardware_version"] == "v2.0"
    assert row["sha256"] == hashlib.sha256(data).hexdigest()
    with store.connect() as db:
        actions = [r[0] for r in db.execute("SELECT action FROM audit ORDER BY id")]
        assert actions[-2:] == (
            ["mcp.facts", "mcp.find_files"]
            if mcp
            else ["POST /api/v1/facts", "POST /api/v1/files/search"]
        )

    only = invoke("DemoBoard CTRL_ENABLE", "--collection", "products-docs")
    assert set(only) == {"content"} and only["content"]["outcome"] == "found"
    hit = only["content"]["results"][0]
    assert hit["type"] == "passage" and "CTRL_ENABLE" in hit["snippet"]
    assert hit["citation"]["line_start"] <= 7 <= hit["citation"]["line_end"]


def test_related_source_only_is_preserved_by_the_client(live):
    invoke, *_ = live
    content = invoke("DemoBoard 接线端子之间的间距是多少毫米", "--collection", "products-docs")[
        "content"
    ]
    assert content["outcome"] == "found"
    (row,) = content["results"]
    assert row["type"] == "passage" and row["review_required"] is True
    assert "2.8 mm" in row["snippet"]
    assert "value" not in row and "matched_condition" not in row
    assert row["citation"]["line_start"] == row["citation"]["line_end"] == 13


def test_explicit_related_cannot_become_a_structured_answer(live):
    invoke, *_ = live
    # DemoBoard also has a PDF guide. Pin one of its two pages explicitly.
    assert invoke(QUESTION, "--related")["content"]["outcome"] == "not_found"
    content = invoke(QUESTION, "--related", "--limit", "1", "--filters", '{"filename":"base.md"}')[
        "content"
    ]
    assert content["outcome"] == "found" and content["related"] is True
    (row,) = content["results"]
    assert row["review_required"] and row["type"] == "passage" and "12MB" in row["snippet"]
    assert "attribute" not in row and "value" not in row
    assert row["citation"]["line_start"] == 4
    assert invoke("Clash7 Flash", "--related")["content"]["outcome"] == "not_found"


@pytest.mark.parametrize(
    "mutation", ["marker", "role", "value", "matched_key", "type", "collection", "asset"]
)
def test_disallow_unmarked_or_mixed_review_results(mutation):
    row = {
        "type": "passage",
        "review_required": True,
        "snippet": "Check the source",
        "citation": {
            "doc_id": "d1",
            "asset_id": "a1",
            "revision": 1,
            "collection": "products-docs",
            "line_start": 2,
            "line_end": 2,
        },
    }
    response = {"outcome": "found", "related": True, "total": 1, "results": [row]}
    if mutation == "marker":
        del response["related"]
    elif mutation == "role":
        row["review_required"] = False
    elif mutation == "value":
        row.update(value="3V")
    elif mutation == "matched_key":
        row.update(matched_key="voltage")
    elif mutation == "type":
        row.update(type="fact", attribute="voltage", value="3V")
    elif mutation == "collection":
        row["citation"]["collection"] = "progress"
    else:
        response.update(total=2)
        response["results"].append({**row, "citation": {**row["citation"], "asset_id": "a2"}})
    with (
        httpx.Client(
            base_url="http://localhost",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=response)),
        ) as http,
        pytest.raises(query.Failure),
    ):
        query.content(http, query.parse([QUESTION, "--related"]))


def test_one_denied_side_does_not_drop_or_widen_the_other(live):
    invoke, _, _, _, _ = live
    for actor, denied, ok in (
        ("text_reader", "files", "content"),
        ("schematic_reader", "content", "files"),
    ):
        body = invoke(*MIXED, who=actor, code=1)
        assert body[denied]["status"] == 403 and body[denied]["outcome"] == "denied"
        assert set(body[denied]) == {"outcome", "error", "status"}
        assert body[ok]["outcome"] == "found" and body[ok]["total"] == 1
    bad = invoke(QUESTION, "--filters", '{"unsupported":"x"}', "--files", "TEST-M 原理图", code=1)
    assert bad["content"]["status"] == 400 and bad["files"]["outcome"] == "found"
    other = invoke(QUESTION, "--files", "TEST-M 原理图", "--file-collection", "rules", code=1)
    assert other["content"]["outcome"] == "found" and other["files"]["status"] == 403


def test_insufficient_conflict_ambiguity_and_missing_originals(live):
    invoke, _, _, _, _ = live
    partial = invoke("DemoBoard 的 Flash 和续航", "--files", "DemoBoard 原理图", "--limit", "1")
    content, files = partial["content"], partial["files"]
    assert content["outcome"] == "insufficient_evidence" and content["results"][0]["value"] == "12MB"
    assert content["coverage"]["missing_attributes"] == {"DemoBoard": ["runtime"]}
    assert files["outcome"] == "ambiguous" and files["clarification"]
    assert len(files["results"]) == 1 and files["total"] == 2 and files["truncated"] is True
    conflict = invoke("Clash7 的 Flash 多大", "--facts", "--files", "DemoSensor 数据手册")
    assert conflict["content"]["outcome"] == "conflict"
    assert {r["value"] for r in conflict["content"]["results"]} == {"3MB", "6MB"}
    assert len({r["citation"]["asset_id"] for r in conflict["content"]["results"]}) == 2
    assert conflict["files"]["results"][0]["availability"] == "reference_only"
    limited = invoke("Clash7 Flash", "--limit", "1", "--files", "DemoBoard 固件")
    assert limited["content"]["outcome"] == "conflict" and limited["content"]["truncated"] is True
    assert limited["files"]["results"][0]["availability"] == "unavailable"
    empty = invoke("DemoBoard 的续航", "--files", "ghost123.bin")
    assert empty["content"]["outcome"] == "insufficient_evidence"
    assert empty["files"] == {"outcome": "not_found", "results": [], "total": 0}


def test_revocation_is_checked_on_both_branches(live):
    invoke, store, _, keys, _ = live
    assert invoke(*MIXED)["content"]["outcome"] == "found"
    with store.connect() as db, transaction(db):
        revoke(db, "fixture", keys["both"]["id"])
    denied = invoke(*MIXED, code=1)
    assert set(denied) == {"content", "files"}
    assert all(
        result == {"outcome": "denied", "status": 401, "error": "http_error"}
        for result in denied.values()
    )


@pytest.mark.parametrize("mcp", [False, True])
@pytest.mark.parametrize("problem", ["diagnostic", "token", "bad_location", "timeout", "rejected"])
def test_untrusted_diagnostics_never_reach_output(monkeypatch, capsys, mcp, problem):
    token = "ephemeral-test-identity"
    private = "server-note-not-for-display"
    calls = []

    def reply(request):
        calls.append(request.url.path)
        file_side = len(calls) == 2
        assert request.method == "POST" and "original" not in request.url.path
        if file_side:
            body = {"outcome": "not_found", "results": [], "total": 0, "debug": private}
        elif problem == "timeout":
            raise httpx.ReadTimeout(token + private, request=request)
        elif problem == "rejected":
            if not mcp:
                return httpx.Response(403, json={"detail": token + private})
            body = {"status": 403, "detail": token + private}
        else:
            cite = {
                "doc_id": "d_doc",
                "asset_id": "a_file",
                "revision": 2,
                "collection": "source",
                "line_start": 0 if problem == "bad_location" else 2,
                "line_end": 6,
                "page": 7,
                "links": {"original": private},
                "path": private,
            }
            body = {
                "outcome": "found",
                "total": 1,
                "detail": private,
                "results": [
                    {
                        "type": "passage",
                        "snippet": token if problem == "token" else "sample",
                        "citation": cite,
                        "trace": private,
                    }
                ],
            }
        if mcp:
            body = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "structuredContent": body,
                    "content": [{"type": "text", "text": private}],
                    "isError": not file_side and problem == "rejected",
                },
            }
        return httpx.Response(200, json=body)

    monkeypatch.setattr(
        query,
        "client",
        lambda: httpx.Client(
            base_url="http://localhost",
            transport=httpx.MockTransport(reply),
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
        ),
    )
    assert query.main([*MIXED, *(["--mcp"] if mcp else [])]) == int(problem != "diagnostic")
    stream = capsys.readouterr()
    assert not stream.err and token not in stream.out and private not in stream.out
    result = json.loads(stream.out)
    assert len(calls) == 2 and result["files"]["outcome"] == "not_found"
    if problem == "diagnostic":
        assert result["content"]["results"][0]["citation"]["page"] == 7
    elif problem == "rejected":
        assert result["content"]["outcome"] == "denied" and result["content"]["status"] == 403
    else:
        assert result["content"]["outcome"] == "error"


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["  "],
        ["q", "--files", ""],
        ["q", "--file-filters", "{}"],
        ["q", "--file-collection", "test"],
        ["q", "--limit", "101"],
        ["q", "--limit", "0"],
        ["q", "--related", "--facts"],
        ["q", "--filters", "[]"],
        ["q", "--files", "f", "--file-filters", "null"],
        ["q", "--filters", "invalid"],
        ["q", "--token", "sensitive-value"],
    ],
)
def test_options_rejected_before_access(args, capsys):
    with pytest.raises(SystemExit) as err:
        query.parse(args)
    assert err.value.code == 2 and "sensitive-value" not in capsys.readouterr().err


def test_bad_configuration_is_local_and_redacted(monkeypatch, capsys):
    monkeypatch.setenv("BASE_URL", "http://never-used.invalid")
    monkeypatch.setenv("KB_TOKEN_FILE", "private")
    assert query.main(MIXED) == 2
    stream = capsys.readouterr()
    assert not stream.out and json.loads(stream.err) == {"error": "invalid_configuration"}


def test_lookup_prefix_preserves_requested_retrieval(live):
    invoke, *_ = live
    for requested in ("auto", "semantic", "local"):
        route = invoke("在知识库查询 DemoBoard", "--retrieval", requested)["content"]["retrieval"]
        assert route["requested"] == requested
        assert route["route"] == "local" and not route["embedding"] and not route["judge"]
        if requested != "local":
            assert route["forced_local"] == "lookup_prefix"


def test_local_routing_rejects_external_model_flags():
    route = {
        "requested": "local",
        "route": "local",
        "reason": "requested",
        "embedding": False,
        "judge": False,
    }
    for change in ({"route": "hybrid"}, {"embedding": True}, {"judge": True}):
        with pytest.raises(query.Failure):
            query.routing({**route, **change})
