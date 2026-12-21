"""Document locale requests at the two catalogue boundaries."""

from contextlib import contextmanager
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from kb import center_search, originals, worker
from kb.app import create_app
from kb.db import Store, transaction
from kb.guide_review import GuideReview


@pytest.mark.parametrize(
    ("question", "locale"),
    [
        ("从英文版的指南查 Orchard。", "en"),
        ("请找日语原文。", "ja"),
        ("英文快速开始指南在哪里？", "en"),
        ("安装教程有日文版吗？", "ja"),
        ("Get the Chinese quick-start manual.", "zh_CN"),
        ("Show the tutorial's English version.", "en"),
        ("取扱説明書に中国語版はありますか？", "zh_CN"),
        ("日本語版の公式ガイドを確認します。", "ja"),
        ("Button input 的日文版指南", "ja"),
        ("I need the English guide to drawing labels.", "en"),
        ("英文版用户指南", "en"),
        ("I'm looking for the Japanese tutorial.", "ja"),
        ("Find the Chinese edition of the user guide.", "zh_CN"),
        ("英語版のユーザーガイド", "en"),
        ("中文版使用手册里有哪些选项？", "zh_CN"),
        ("Please show the Japanese-language tutorial.", "ja"),
        ("Find the guide written in Chinese.", "zh_CN"),
        ("Orchard ＥＮＧＬＩＳＨ documentation", "en"),
        ("中国語版のドキュメントを読みたいです。", "zh_CN"),
        ("操作ガイドを英語版で見せてください。", "en"),
        ("日本語の説明書で確認できますか？", "ja"),
    ],
)
def test_explicit_language_of_document(question, locale):
    filters = {"family": "guide"}
    assert center_search.document_filters(question, filters) == {**filters, "locale": locale}
    assert filters == {"family": "guide"}
    for specified in ("en", "ja", "zh_CN", "", None):
        given = {"locale": specified}
        assert center_search.document_filters(question, given) == {"locale": specified}


@pytest.mark.parametrize(
    "question",
    [
        "如何将操作界面设置为日语？",
        "显示中文字体的教程在哪里？",
        "设置里的「英文文档」按钮无效",
        "把英文手册翻译一下",
        "请用英文回答。教程里怎么设置环境？",
        "不要日文教程",
        "中文环境里的安装教程在哪里？",
        "我不需要日文版快速开始教程",
        "Installation guide for the Chinese version of the editor.",
        "The Japanese setup guide button is broken.",
        "英語版アプリの手順書を見たいです。",
        "日本語の入門ガイドを翻訳してください。",
        "别给我中文说明书",
        "别看英文手册",
        "英語のガイドは要らない",
        "Switch to the English manual mode.",
        "Read the docs in Japanese mode.",
        "The label says Japanese documentation.",
        "I can use a German or Japanese guide.",
        "Where is the Japanese guide button?",
        "中文语音模型的参考文档",
        "中文、日语和英文指南的区别",
        "Switch to the Japanese UI in the setup tutorial.",
        "Show the C++ examples for printing Chinese strings in the guide.",
        "Please explain this guide in English.",
        "Give a summary of the tutorial in Japanese.",
        "How can I display the labels in Chinese?",
        "Is the button labelled English documentation?",
        "Is the English guide label available?",
        "Translate the English original.",
        "Which Japanese voice model should I select?",
        "Do not use the English guide.",
        'The label says "Japanese tutorial".',
        "Which code path sets the en flag?",
        "中国語で答えてください。",
        "英語の手順を日本語に翻訳してください。",
        "日本語版のメニューに切り替えるには？",
        "日本語マニュアルは使わないでください。",
        "英語版と中国語版のマニュアルを比較してください。",
        "画面の「英語版のガイド」をタップできません。",
        "Python で日本語の文字を表示する方法は？",
    ],
)
def test_language_of_ui_answer_or_translation_is_not_a_filter(question):
    assert center_search.document_filters(question, {}) == {}


def content(locale):
    return f"# Orchard\n\nOrchard setup and sensor notes ({locale}).\n".encode()


@contextmanager
def reader(tmp_path, monkeypatch, *, locales=("en", "ja", "zh_CN"), hold=None, allow=True, twins=False):
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", "testserver")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "docs-center" if allow else "products-docs")
    review = {"ja/guide/orchard.md": {sha256(content("ja")).hexdigest(): hold}} if hold else {}
    store = Store(tmp_path, guide_review=GuideReview(review))
    store.migrate()
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel,show_path) VALUES('docs-center','sync',1)")
        for i, locale in enumerate(locales * (2 if twins else 1)):
            name = "orchard" if i < len(locales) else "orchard_more"
            path = f"{locale}/guide/{name}.md"
            fields = {
                "path": path,
                "path_in_repo": "static/" + path,
                "locale": locale,
                "title": "Orchard",
                "source": "docs-center",
                "source_rev": "a" * 40,
                "family": "guide",
                "role": "guide",
            }
            blob = originals.stage(store, path, content(locale))
            originals.publish(db, "docs-center", locale + name, fields, blob, create=True)
    assert worker.run(store, once=True) == {"ready": len(locales) * (2 if twins else 1)}
    with TestClient(create_app(store), client=("127.0.0.1", 12532)) as client:
        yield client


def responses(client, q, *, filters=None, denied=False):
    args = {"q": q, "filters": filters or {}}
    if denied:
        args["collections"] = ["docs-center"]
    for mode in ("auto", "search", "files"):
        query = {**args, "mode": mode, "retrieval": "local"}
        if mode != "auto":
            query["collections"] = ["docs-center"]
        http = client.post("/api/v1/search", json=query)
        rpc = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search", "arguments": query},
            },
        )
        assert rpc.status_code == 200
        tool = rpc.json()["result"]
        assert tool["isError"] is denied
        if denied:
            assert http.status_code == tool["structuredContent"]["status"] == 403
            continue
        assert http.status_code == 200
        for data in (http.json(), tool["structuredContent"]):
            yield data["files"] if mode == "files" else data
    direct = client.post("/api/v1/files/search", json=args)
    assert direct.status_code == (403 if denied else 200)
    if not denied:
        yield direct.json()


def test_document_request_at_read_only_entrypoints(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch) as client:
        for q, requested in (
            ("Orchard 日文教程", "ja"),
            ("Orchard 英語版のガイド", "en"),
            ("Orchard Chinese guide", "zh_CN"),
        ):
            for override in (None, "en"):
                expected = override or requested
                filters = {"locale": override} if override else {}
                for data in responses(client, q, filters=filters):
                    assert data["resolved_filters"] == {"locale": expected}
                    assert data["total"] == len(data["results"]) == 1
                    row = data["results"][0]
                    cite = row.get("citation", row)
                    assert cite["locale"] == expected
                    assert cite["sha256"] == sha256(content(expected)).hexdigest()
                    assert cite["revision"] == 1


@pytest.mark.parametrize(
    "options",
    [
        {"locales": ("en",)},
        {"locales": ("en", "zh_CN")},
        {"hold": "wrong_example"},
        {"hold": "check_claim"},
        {"hold": "check_title"},
    ],
)
def test_no_other_language_when_target_unavailable(tmp_path, monkeypatch, options):
    with reader(tmp_path, monkeypatch, **options) as client:
        for data in responses(client, "Orchard Japanese tutorial"):
            assert data["resolved_filters"] == {"locale": "ja"}
            assert data["results"] == []
            assert data["total"] == 0
            assert data["outcome"] in ("not_found", "insufficient_evidence")


def test_document_filter_cannot_override_collection_policy(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch, allow=False) as client:
        assert list(responses(client, "Orchard Chinese guide", denied=True)) == []


def test_explicit_path_and_language_must_both_match(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch) as client:
        filters = {"path": "ja/guide/orchard.md"}
        for data in responses(client, "Orchard English guide", filters=filters):
            assert data["resolved_filters"] == {**filters, "locale": "en"}
            assert data["results"] == []
        filters["locale"] = "ja"
        for data in responses(client, "Orchard English guide", filters=filters):
            assert data["resolved_filters"] == filters
            assert len(data["results"]) == 1
            assert data["results"][0]["locale"] == "ja"


def test_document_language_on_file_cursor(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch, twins=True) as client:
        target = "/api/v1/files/search"
        args = {"q": "Orchard Japanese tutorial", "selection": "list", "limit": 1}
        first = client.post(target, json=args).json()
        assert first["total"] == 2
        args["cursor"] = first["next_cursor"]
        second = client.post(target, json=args).json()
        assert second["next_cursor"] is None
        assert {r["results"][0]["path"] for r in [first, second]} == {
            "ja/guide/orchard.md",
            "ja/guide/orchard_more.md",
        }
        args["filters"] = {"locale": "zh_CN"}
        assert client.post(target, json=args).status_code == 409


def test_answer_language_does_not_scope_documents(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch) as client:
        for data in responses(client, "Orchard guide, answer in English."):
            assert data["resolved_filters"] == {}


def test_invalid_locale_is_not_repaired_from_the_question(tmp_path, monkeypatch):
    with reader(tmp_path, monkeypatch) as client:
        for path in ("/api/v1/search", "/api/v1/files/search"):
            payload = {"q": "Orchard English guide", "filters": {"locale": ""}}
            assert client.post(path, json=payload).status_code == 400
