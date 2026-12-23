"""Natural questions still need a literal field on the requested product reference."""

import pytest

from kb.center import LANGUAGES
from kb.product_languages import search
from tests.test_product_language_source import BODY, JA, _put
from tests.test_product_language_source import docs as source_docs  # noqa: F401
from tests.test_product_language_sync import EN, JP, ask
from tests.test_product_language_sync import live as live  # noqa: PLC0414

ENGLISH = (
    BODY
    + """
Peak output current is mentioned here before the table. Startup voltage is prose only.

## Technical Specifications

| Parameter | Value |
| --- | --- |
| Peak output current / limit | For a different mode |
| **Peak output current** | 180 mA |
| Field of view | 92 degrees |
| Idle current | 6 mA |
| Example | Expected |
| - | - |
| Stale reading | 17 mA |

| Parameter | Value | Value |
| --- | --- | --- |
| Repeated reading | 5 mA | 6 mA |

| Parameter | Value | Value |
| --- | --- | --- |
| SKU | Q7 | Q8 |
| Qualified reading | 7 mA | 8 mA |
"""
)
JAPANESE = (
    JA
    + """
## 仕様

| 項目 | 詳細 |
| --- | --- |
| 電源管理 IC | SAMPLE12 |
| 中心周波数 | 24 MHz |
"""
)


@pytest.fixture
def docs(source_docs):  # noqa: F811
    _put(source_docs, EN, ENGLISH)
    _put(source_docs, JP, JAPANESE)
    return source_docs


def test_chinese_field_questions_retain_printed_text_and_exact_lines(live):
    for question, expected, line in (
        ("Q7 英文产品页里的 Peak output current 是多少？", EN, "| **Peak output current** | 180 mA |"),
        (
            "请问 Sample One 的英文产品页中的 Field of view 是什么？",
            EN,
            "| Field of view | 92 degrees |",
        ),
        ('Q7 英文产品页上 "Idle current" 标注的是多少？', EN, "| Idle current | 6 mA |"),
        ("Q7 英文产品页里Idle current的值是多少？", EN, "| Idle current | 6 mA |"),
        ("Sample One 日文产品页的「電源管理 IC」写的是什么？", JP, "| 電源管理 IC | SAMPLE12 |"),
        ("Q7 日文产品页上的中心周波数是多少？", JP, "| 中心周波数 | 24 MHz |"),
    ):
        answer = ask(live, q=question, limit=1)
        assert answer["outcome"] == "found", question
        row = answer["results"][0]
        assert row["type"] == "passage" and row["reference_match"] == "passage"
        assert row["review_required"] and "value" not in row
        assert row["snippet"] == line.replace("**", "")
        cite = row["citation"]
        assert cite["path"] == "static/" + expected and cite["sku"] == "Q7"
        assert cite["locale"] == expected.split("/")[0] and cite["collection"] == LANGUAGES
        text = ENGLISH if expected == EN else JAPANESE
        assert cite["line_start"] == cite["line_end"] == text.splitlines().index(line) + 1
        assert row["table_header"] == text.splitlines()[cite["header_line"] - 1]


def test_field_questions_need_a_complete_header_in_the_same_table(live):
    for term in ("Example", "Stale reading", "Repeated reading"):
        answer = ask(live, q=f"Q7 英文产品页的 {term} 是多少？", limit=1)
        assert answer["outcome"] == "insufficient_evidence" and not answer["results"], term
    answer = ask(live, q="Q7 英文产品页的 Qualified reading 是多少？", limit=1)
    (row,) = answer["results"]
    assert row["table_skus"] == "| SKU | Q7 | Q8 |" and row["review_required"]
    assert row["snippet"] == "| Qualified reading | 7 mA | 8 mA |"


def test_missing_or_qualified_fields_do_not_turn_into_page_introductions(live):
    for question in (
        "Q7 英文产品页写的是什么？",
        "Q7 英文产品页的 Parameter 是什么？",
        "Q7 日文产品页的「項目」写的是什么？",
        "Q7 英文产品页的是什么？",
        "Q7 Pro 英文产品页 Idle current 是多少？",
        "Q7 英文产品页 Idle current V2.0 是多少？",
        "Q7 英文产品页 Idle current 6 mA 是多少？",
        "Q7 英文产品页 Idle current 是多少 mA？",
        "Q7 英文产品页 低温下的 Idle current 是多少？",
        "Q7 英文产品页 Output current 是多少？",
        "Q7 英文产品页 Startup voltage 是多少？",
        "Q7 日文产品页的「電源 IC」写的是什么？",
        "Q7 日文产品页「電源管理 IC 是什么」",
        "Q7 日文产品页「電源管理 IC 是什么？",
        "Q70 日文产品页「電源管理 IC」是什么？",
    ):
        answer = ask(live, q=question)
        assert answer["outcome"] == "insufficient_evidence" and not answer["results"], question


def test_field_request_respects_explicit_scope_and_text_grants(live, key):
    question = "「電源管理 IC」写的是什么？"
    request = {"q": question, "collections": [LANGUAGES], "filters": {"sku": "Q7", "locale": "ja"}}
    assert ask(live, **request)["results"][0]["citation"]["path"] == "static/" + JP
    for filters in ({"locale": "en"}, {"sku": "Q70"}, {"hardware_version": "2.0"}):
        assert not ask(live, **(request | {"filters": filters}))["results"]
    limited = key(scopes=["search"], search_collections=[LANGUAGES])
    response = live.post("/api/v1/search", json=request, headers=limited).raise_for_status().json()
    cite = response["results"][0]["citation"]
    assert "links" not in cite and "zh_reference" not in cite
    denied = key(scopes=["search"], search_collections=["products-docs"])
    assert live.post("/api/v1/search", json=request, headers=denied).status_code == 403


def test_field_question_requires_a_product_and_preserves_shared_sku_ambiguity(monkeypatch):
    a = {"product": "Panel", "title": "Panel", "sku": "X77", "locale": "en", "asset_id": "first"}
    b = a | {"product": "Gauge", "title": "Gauge", "asset_id": "second"}
    c = a | {"product": "Dial", "title": "Dial", "sku": "X78", "asset_id": "third"}

    def introductions(db, assets, rest, limit, **options):
        assert set(assets) == {"first", "second"} and options["only_first"] and not rest
        return [{"product": a["product"]}, {"product": b["product"]}], 2

    monkeypatch.setattr("kb.knowledge._passages", introductions)
    scope = [a, b, c]
    assert not search(None, scope, "英文产品页的 Idle current 是多少？", 2)["results"]
    shared = search(None, scope, "X77 英文产品页的 Idle current 是多少？", 2)
    assert shared["outcome"] == "ambiguous"
    assert all(item["reference_match"] == "candidate" for item in shared["results"])
    assert not search(None, scope, "X77 Dial 英文产品页的 Idle current 是多少？", 2)["results"]


@pytest.mark.parametrize("locale", [[], {}, 1, True, None])
def test_locale_type_checked_before_content_and_file_routing(live, locale):
    args = {"q": "Board Seven", "filters": {"locale": locale}}
    for path in ("search", "facts", "files/search"):
        assert live.post("/api/v1/" + path, json=args).status_code == 400
    assert live.post("/api/v1/search", json={"q": "Board Seven", "files": args}).status_code == 400
