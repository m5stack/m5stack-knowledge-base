"""Exercise the independent frozen-cell probe with a real HTTP and MCP service."""

import hashlib
from types import SimpleNamespace

import pytest

from benchmarks import check_labels
from benchmarks.check_cells import COLLECTION, REVISION, cells, evaluate, fingerprint, probe
from benchmarks.replay_files import service
from kb import worker
from kb.access import Policy, issue
from kb.db import transaction
from kb.originals import publish, stage
from ops.product_sync import Page

SPEC = "## 规格参数\n| 参数 | 说明 |\n| --- | --- |\n"


def test_separate_keeps_the_page_and_the_same_pairs_in_one_request(monkeypatch):
    cases = [
        (page, SimpleNamespace(product="Sample A"), n, name, "v")
        for page, n, name in ((1, 4, "A"), (1, 6, "B"), (1, 8, "C"), (2, 7, "D"))
    ]
    requests = []
    monkeypatch.setattr(check_labels, "_facts", lambda _, body: requests.append(body))
    result = check_labels.adjacent(None, cases, rate=40, template=check_labels.SEPARATE)
    assert requests == [
        {"q": f"Sample A 的{a}是什么？{b}是什么？", "collections": [COLLECTION], "retrieval": "local"}
        for a, b in [("A", "B"), ("B", "C")]
    ]
    assert result["template"] == check_labels.SEPARATE
    assert result["counts"] == {"parity": 2}
    assert [r["lines"] for r in result["other"]] == [[4, 6], [6, 8]]
    requests.clear()
    complete = check_labels.adjacent(
        None, cases, rate=40, template=check_labels.SEPARATE, all_readable=True
    )
    assert complete["scope"] == "all_readable"
    assert requests == [
        {"q": f"Sample A 的{a}是什么？{b}是什么？", "retrieval": "local"}
        for a, b in [("A", "B"), ("B", "C")]
    ]


def test_reject_duplicate_or_empty_labels():
    with pytest.raises(ValueError, match="Repeated"):
        cells(SPEC + "|毛重|8g|\n| 毛重 | 10g |")
    with pytest.raises(ValueError, match="empty"):
        cells(SPEC + "| 毛重 | |")
    assert cells("## 使用说明\n|毛重|15g|\n" + SPEC + "|手册|8g|\n|毛重|9g|注释|") == {}


def test_plain_label_scope_excludes_repeated_labels_and_formatted_text():
    rows = check_labels.fields(
        SPEC
        + "|颜色|蓝色|\n|颜色|红色|\n|材料|[合金](file.md)|\n"
        + "|转速|未知|\n|输出  类型|数字|\n|输出 类型|模拟|\n|接口|UART|\n"
        + "## 调用方法\n|项目|参数|\n|--|--|\n|电源|12 V|\n"
    )
    assert rows == [(10, "接口", "UART")]


def test_paired_raw_citations_across_line_endings(store, admin):
    text = (
        "# Demo9 🧪\n"
        + SPEC
        + "| 产品重量 | 12.5g |\n"
        + "| 毛重 | 31g |\n"
        + "| 颜色 | 红色 |\n"
        + "| 包装尺寸 | 10 x 20 mm<br/>含附件 30 x 20 mm |\n"
        + "## 操作说明\n| 参数 | 说明 |\n| --- | --- |\n| 毛重 | 130g |\n"
    )
    data = text.replace("\n", "\r\n").encode()
    page = Page(
        path="demo.md",
        product="Demo9",
        sku="Q99",
        series="Test",
        sha256=hashlib.sha256(data).hexdigest(),
    )
    expected = cells(text)
    assert expected["包装尺寸"] == (8, "10 x 20 mm / 含附件 30 x 20 mm")
    with store.connect() as db, transaction(db):
        publish(
            db,
            COLLECTION,
            "demo",
            {"path": page.path, "product": page.product, "sku": page.sku, "source_rev": REVISION},
            stage(store, page.path, data),
            expected=0,
        )
        token = issue(
            db,
            Policy(
                name="reader",
                scopes=["text.read", "search"],
                search_collections=[COLLECTION],
                text_collections=[COLLECTION],
            ),
            actor="test",
        )["token"]
    assert worker.run(store, once=True) == {"ready": 1}
    with service(store, live=True) as http:
        case = (3, page, text, expected)
        denied = evaluate(http, [case])
        assert denied["failures"] == [{"entry": 3, "reason": "request_error"}]
        http.headers.update({"Authorization": "Bearer " + token})
        verified = evaluate(http, [case])
        assert verified["passed"] == 1 and verified["cells_on_verified_pages"] == 3
        wrong = page.model_copy(update={"sha256": "a" * 64})
        assert fingerprint([page]) != fingerprint([wrong])
        assert probe(http, wrong, text, expected) == "location"
        assert probe(http, page, text, {**expected, "毛重": (6, "35g")}) == "cell"
        assert probe(http, page, text.replace("红色", "绿色"), expected) == "raw_text"
        labels = [(3, page, *v) for v in check_labels.fields(text)]
        answer = check_labels.evaluate(http, labels, rate=40)
        assert answer["counts"] == {"first_cell": 4}
        assert answer["distinct_labels"] == 4 and answer["pages"] == 1
        all_readable = check_labels.evaluate(http, labels, rate=40, all_readable=True)
        assert all_readable["counts"] == {"first_cell": 4}
        assert all_readable["scope"] == "all_readable" and all_readable["retrieval"] == "local"
        bad = [(3, page, 7, "颜色", "黑色")]
        assert check_labels.evaluate(http, bad, rate=40)["counts"] == {"different_cell": 1}
        paired = check_labels.adjacent(http, [*labels, (4, wrong, 6, "毛重", "35g")], rate=40)
        assert paired["counts"] == {"both_cells": 3}
        assert paired["total"] == 3 and paired["pages"] == 1
        assert check_labels.adjacent(http, [labels[1], *bad])["counts"] == {"different_cell": 1}
        partial = check_labels.adjacent(http, labels, template=check_labels.SEPARATE, missing=True)
        assert partial["counts"] == {"partial_verified": 2}
        assert partial["total"] == partial["passed"] == 2 and partial["pages"] == 1
        wrong = check_labels.adjacent(http, bad, template=check_labels.SEPARATE, missing=True)
        assert wrong["passed"] == 0
        assert [x["lines"] for x in wrong["other"]] == [[7, None], [None, 7]]


@pytest.mark.parametrize("outcome", ["found", "conflict", "insufficient_evidence", "ambiguous"])
def test_omitted_gap_or_wrong_outcome_does_not_pass_missing_probe(outcome):
    body = {
        "retrieval": {"requested": "local", "route": "local", "judge": False, "embedding": False},
        "results": [],
        "total": 0,
        "outcome": outcome,
    }
    real, absent = (4, "颜色", "红色"), (None, check_labels.PLACEHOLDER, None)
    assert check_labels._assess_pair(body, None, real, absent) == outcome
