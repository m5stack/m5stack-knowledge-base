import json
from dataclasses import replace
from itertools import product

import httpx
import pytest
from fastapi.testclient import TestClient

from kb import models, vectors
from kb.app import create_app
from kb.pdf_review import Review
from tests.handbook_fixture import (
    ART,
    REF,
    D,
    H,
    Offline,
    P,
    ask,
    dataset,
    identity,
    makepdf,
    publish,
    sha,
)


@pytest.fixture
def corpus():
    with dataset() as data:
        yield data


def check_visible(payload, ids, visible):
    encoded = json.dumps(payload)
    assert '"bindings"' not in encoded
    for collection, name, blob in [(H, "private-pdf", ART), (D, "ref-pdf", REF)]:
        assert (ids[name]["asset_id"] in encoded) == (collection in visible)
        assert (sha(blob) in encoded) == (collection in visible)


def test_disjoint_rights_across_catalog_search_original_and_mcp(corpus):
    store, db, ids = corpus
    with TestClient(create_app(store)) as client:
        for search, own, sibling, text in product((False, True), repeat=4):
            allowed = ([H] if own else []) + ([D] if sibling else [])
            headers = identity(db, [P, H] if search else [P], allowed, [H] if text else [], token=True)
            page = ids["procedure"]
            pin = {k: page[k] for k in ("doc_id", "asset_id", "revision")}
            q = {"collections": [H], "q": "NimbusA launch guide", "filters": {"role": "procedure"}}

            def request(headers=headers, **args):
                return client.post("/api/v1/search", headers=headers, json=args)

            def mcp(name, headers=headers, **args):
                resp = client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    },
                )
                assert resp.status_code == 200
                return resp.json()["result"]

            catalog = request(mode="catalog", collections=[H])
            assert catalog.status_code == (200 if search else 403)
            if search:
                assert catalog.json()["catalog"]["criteria"]["total"] == 4
            criteria = request(criteria={})
            assert criteria.status_code == (200 if search else 403)
            if search:
                assert criteria.json()["total"] == 4
            lookup = request(**q)
            assert lookup.status_code == (200 if search else 403)
            rpc = mcp("search", **q)
            assert rpc["isError"] != search
            if search:
                assert lookup.json()["total"] >= 1
                check_visible(lookup.json(), ids, allowed)
                check_visible(rpc["structuredContent"], ids, allowed)
            read = request(read=pin)
            assert read.status_code == (200 if text else 403)
            if text:
                check_visible(read.json(), ids, allowed)
            path = client.get(
                "/api/v1/files", params={"collection": H, "path": "procedure"}, headers=headers
            )
            assert path.status_code == (200 if own else 403)
            if own:
                assert path.json()["total"] == 1
                check_visible(path.json(), ids, allowed)
            for collection, name, blob in [(H, "private-pdf", ART), (D, "ref-pdf", REF)]:
                sid = ids[name]["asset_id"]
                actual = client.get(f"/api/v1/files/{sid}/original", headers=headers)
                if collection in allowed:
                    assert actual.status_code == 200 and actual.content == blob
                else:
                    assert actual.status_code in (403, 404) and actual.content != blob
            cross = request(collections=[P, H], criteria={})
            assert cross.status_code == 400
        assert not store.models.called


@pytest.mark.parametrize("rule", ["source_only", "intranet_only", "approved", None])
def test_review_visibility_ignores_warm_catalog(corpus, rule):
    store, db, ids = corpus
    user = identity(db, [H], [H, D])
    body = {"collections": [H], "q": "launch guide", "filters": {"role": "procedure"}}
    original = ask(store, db, user, **body)
    check_visible(original, ids, [H, D])
    changed = replace(store, pdf_review=Review({sha(ART): rule} if rule else None))
    result = ask(changed, db, user, **body)
    check_visible(result, ids, [H, D] if rule in ("approved", "intranet_only") else [D])
    attachments = result["results"][0]["citation"]["handbook"]["attachments"]
    if rule == "intranet_only":
        assert any(a.get("distribution_notice") == "intranet_only" for a in attachments)


def test_criteria_context_contains_only_the_matched_test(corpus):
    store, db, _ = corpus
    result = ask(
        store,
        db,
        identity(db, [H], text=[H]),
        collections=[H],
        q="NimbusA",
        criteria={"important": True},
        context_chars=300,
    )
    assert result["total"] == 1
    row = result["results"][0]
    assert "5ms" in row["snippet"] and "90ms" not in row["snippet"]
    if "context" in row:
        context = row["context"]
        assert "90ms" not in context["text"]
        assert context["citation"]["line_start"] >= row["citation"]["line_start"]
        assert context["citation"]["line_end"] <= row["citation"]["line_end"]


@pytest.mark.parametrize("q", ["NimbusA 重点项 90ms", "NimbusA 排除已确认", "NimbusA 999ms"])
def test_contradictory_constraints_are_not_found(corpus, q):
    store, db, _ = corpus
    result = ask(store, db, identity(db, [H]), collections=[H], q=q, criteria={})
    assert result["outcome"] != "found"


@pytest.mark.parametrize(
    "q,criteria",
    [
        ("NimbusA 高亮支路", {"important": False}),
        ("NimbusA 低亮支路", {"important": True}),
        ("NimbusA 高亮支路 90ms", {}),
    ],
)
def test_explicit_criterion_heading_cannot_be_replaced_by_a_sibling(corpus, q, criteria):
    store, db, _ = corpus
    result = ask(store, db, identity(db, [H]), q=q, criteria=criteria)
    assert result["outcome"] != "found"
    assert not result["results"]


@pytest.mark.parametrize(
    "q",
    ["NimbusA 不要重点项", "去掉重点项，只查 NimbusA", "NimbusA 过滤掉重点测试", "NimbusA 剔除重点项"],
)
def test_negative_priority_filters_the_same_point(corpus, q):
    store, db, _ = corpus
    result = ask(store, db, identity(db, [H]), q=q, criteria={})
    assert result["outcome"] == "found"
    assert [row["heading"] for row in result["results"]] == ["低亮支路"]


def test_priority_exclusion_never_relaxes_an_explicit_priority_request(corpus):
    store, db, _ = corpus
    for q in ("去掉重点项，NimbusA", "NimbusA 重点测试但不要重点项"):
        result = ask(store, db, identity(db, [H]), q=q, criteria={"important": True})
        assert result["outcome"] == "insufficient_evidence" and not result["results"]


@pytest.mark.parametrize("q", ["Nebula93 控制接口是什么", "Nebula93 属于哪类方案", "Nebula93 bus type"])
def test_interface_uses_an_exact_visible_handbook_component(corpus, q):
    store, db, ids = corpus
    result = ask(store, db, identity(db, [P, H]), q=q, retrieval="local")
    assert result["outcome"] == "found"
    assert result["results"][0]["citation"]["asset_id"] == ids["chip"]["asset_id"]
    for scope, question in (([P], q), ([P, H], q.replace("93", "93Z"))):
        other = ask(store, db, identity(db, scope), q=question, retrieval="local")
        assert all(r["citation"]["collection"] != H for r in other["results"])


@pytest.mark.parametrize("q", ["有没有 NimbusA 的检测报告", "嵌软手册里办公租赁的公司规定"])
def test_test_criteria_alone_do_not_prove_actual_results_or_unrelated_company_rules(corpus, q):
    store, db, _ = corpus
    result = ask(store, db, identity(db, [H]), collections=[H], q=q)
    assert result["outcome"] in {"insufficient_evidence", "not_found"}
    assert not result["results"]


@pytest.mark.parametrize("name,q", [("procedure", "NimbusA launch guide"), ("chip", "Nebula93")])
def test_named_handbook_file(corpus, name, q):
    store, db, ids = corpus
    result = ask(store, db, identity(db, files=[H]), collections=[H], q=q, mode="files")
    assert result["outcome"] == "found"
    assert result["files"]["results"][0]["asset_id"] == ids[name]["asset_id"]


def test_auto_filename_bypasses_handbook_paragraph_search(corpus):
    store, db, ids = corpus
    result = ask(store, db, identity(db, [H], [H]), collections=[H], q="NimbusManual.pdf")
    assert result["outcome"] == "found"
    assert result["files"]["results"][0]["asset_id"] == ids["private-pdf"]["asset_id"]


def test_handbook_not_embedded_even_by_direct_configuration(corpus):
    store, db, _ = corpus
    rt = Offline(store.root, [H])
    try:
        vectors.refresh(store, rt)
    except models.Unavailable:
        pass
    assert not rt.called
    assert H not in vectors.allowed_sources(db, rt.settings)


@pytest.mark.parametrize(
    "suffix",
    [
        "How should I use Orbit93 Boot setup?",
        "How can I check Orbit93 Boot setup?",
        "Orbit93 Boot setup 怎么验证",
    ],
)
def test_handbook_permission_does_not_hide_named_product(corpus, suffix):
    store, db, ids = corpus
    for scope in ([P], [H, P]):
        result = ask(store, db, identity(db, scope), q=suffix, retrieval="local")
        assert result["outcome"] == "found"
        assert result["results"][0]["citation"]["asset_id"] == ids["public"]["asset_id"]


@pytest.mark.parametrize(
    "topic",
    ["Orbit93 内置固件支持 Boot setup 吗？", "Z999 的出厂固件是否支持 Boot setup？"],
)
def test_firmware_capability_stays_with_authorized_product(corpus, topic):
    store, db, ids = corpus
    for scope in ([P], [H, P]):
        answer = ask(store, db, identity(db, scope), q=topic)
        assert answer["outcome"] == "found", (scope, answer.get("retrieval"))
        assert answer["results"][0]["citation"]["asset_id"] == ids["public"]["asset_id"]
    restricted = ask(store, db, identity(db, [H]), q=topic)
    assert restricted["retrieval"]["reason"] == "handbook"
    assert not store.models.called


@pytest.mark.parametrize(
    "topic",
    [
        "Orbit93 内置固件支持功能的验收规范",
        "Orbit93 出厂固件怎么测",
        "内置固件支持什么？",
        "Orbit93 出厂固件支持配合认证吗？",
        "嵌软 Orbit93 内置固件支持 Boot setup 吗？",
    ],
)
def test_firmware_checklist_remains_in_handbook(corpus, topic):
    store, db, _ = corpus
    answer = ask(store, db, identity(db, [H, P]), q=topic)
    assert answer["retrieval"]["reason"] == "handbook"
    assert not store.models.called


@pytest.mark.parametrize("name,q", [("procedure", "NimbusA launch guide"), ("chip", "Nebula93")])
def test_handbook_only_search_uses_only_authorized_collection(corpus, name, q):
    store, db, ids = corpus
    result = ask(store, db, identity(db, [H]), q=q)
    assert result["outcome"] == "found"
    assert result["results"][0]["citation"]["asset_id"] == ids[name]["asset_id"]


def test_record_locator_respects_grants_and_explicit_scope(corpus):
    store, db, ids = corpus
    pin = ids["procedure"]["asset_id"]
    selector = {"filters": {"asset_id": pin}, "mode": "search"}
    all_sources = identity(db, [H, P])
    unseen = ask(store, db, identity(db, [P]), **selector)
    assert not unseen["results"]
    scoped = ask(store, db, all_sources, collections=[P], **selector)
    assert not scoped["results"]
    result = ask(store, db, all_sources, **selector)
    assert result["results"] and all(r["citation"]["asset_id"] == pin for r in result["results"])


def test_updated_manual_cannot_inherit_retired_digest(corpus):
    store, db, ids = corpus
    user = identity(db, [H], [H, D])
    query = {"collections": [H], "q": "launch guide", "filters": {"role": "procedure"}}
    check_visible(ask(store, db, user, **query), ids, [H, D])
    newer = publish(
        store,
        db,
        D,
        "xref",
        makepdf("revised"),
        expected=ids["ref-pdf"]["revision"],
        path="reference/manual.pdf",
        kind="datasheet",
        role="component",
        title="New independent revision",
    )
    result = ask(store, db, user, **query)
    check_visible(result, ids, [H])
    assert newer["asset_id"] not in json.dumps(result)
    manuals = result["results"][0]["citation"]["handbook"]["manuals"]
    assert any(m["title"] == "Related manual" and m["status"] == "review" for m in manuals)
    fresh = publish(
        store,
        db,
        D,
        "relocated",
        REF,
        path="reference/fresh.pdf",
        kind="datasheet",
        role="component",
        title="Relocated manual",
    )
    assert fresh["asset_id"] != ids["ref-pdf"]["asset_id"]
    result = ask(store, db, user, **query)
    assert ids["ref-pdf"]["asset_id"] not in json.dumps(result)
    check_visible(result, {**ids, "ref-pdf": fresh}, [H, D])
    check_visible(ask(store, db, identity(db, [H], [H]), **query), ids, [H])


@pytest.mark.parametrize(
    "args",
    [
        {"q": "Orbit93 embedded-handbook"},
        {"q": "Orbit93 重点项", "collections": [P]},
        {"q": "Orbit93 批次判据", "filters": {"product": "Orbit93"}},
    ],
)
def test_private_query_never_reaches_provider(corpus, args):
    store, db, _ = corpus
    rt = models.Runtime(
        store.root,
        store.models.settings,
        transport=httpx.MockTransport(lambda request: pytest.fail("Unexpected model HTTP")),
    )
    store = replace(store, models=rt)
    calls = []

    def capture(route, operation, payload, deadline, parser, *, before_send):
        before_send()
        calls.append(operation)
        if "input" in payload:
            vector = models.unit_vector([1.0] * models.DIMENSIONS)
            return [vector] * len(payload["input"]) if operation == "titles" else vector
        raise models.Unavailable("fixture")

    rt.call = capture
    try:
        vectors.refresh(store, rt)
        reader = identity(db, [P, H])
        ask(store, db, reader, q="Orbit93 Boot setup")
        assert calls == ["titles", "query", "judge"]
        calls.clear()
        ask(store, db, reader, **args)
        assert not calls
    finally:
        rt.close()


def test_criteria_only_exclusions_apply_to_subject_and_title(corpus):
    store, db, _ = corpus
    for q, word in (("排除高亮支路", "低亮支路"), ("排除 NimbusA", "NimbusB")):
        result = ask(store, db, identity(db, [H]), q=q, criteria={})
        assert result["total"] == 2
        assert all(word in str(r) for r in result["results"])
