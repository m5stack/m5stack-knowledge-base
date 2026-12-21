"""Pin product summaries and variant statements to one readable page."""

import pytest

from kb import worker
from kb.app import create_app
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_lan import HOST, session
from tests.test_unified import ask

DOC = """# Guide Rail

<span class="product-sku">SKU:X320/X320-B</span>

## 描述

**Guide Rail** 用于固定模块，方便搭建模型。

## 应用场景

- 温室监测
- 室内教学

## 包装内容

- X320：导轨（2pcs，10cm）
- X320-B：导轨（1pcs，40cm）
"""


def add(store, text=DOC, *, name="Guide Rail", code="X320", key="rail", expected=None):
    with store.connect() as db, transaction(db):
        path = f"{key}.md"
        info = {"path": path, "product": name, "kind": "document", "sku": code}
        item = publish(
            db, "products-docs", key, info, stage(store, path, text.encode()), expected=expected
        )
    assert worker.run(store, once=True) == {"ready": 1}
    return item


@pytest.fixture
def library(store, admin, monkeypatch):
    add(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs")
    with session(create_app(store)) as http:
        yield http


@pytest.mark.parametrize(
    "q",
    [
        "Guide Rail 是做什么的？",
        "X320-B 的主要用途是什么？",
        "X320 的产品介绍",
        "What is x320-b used for?",
        "请介绍一下 Guide Rail",
        "Guide Rail は何ですか？",
    ],
)
def test_section_not_a_matching_header(library, q):
    result = ask(library, q=q)
    assert result["outcome"] == "found" and result["retrieval"]["reason"] == "product_page"
    first = result["results"][0]
    assert first["heading"] == "描述" and "固定模块" in first["snippet"]
    assert first["citation"]["line_start"] == 7
    assert first["scores"].keys() >= {"title", "content"}
    if "320" in q:
        assert first["review_required"] and first["page_skus"] == ["X320", "X320-B"]
        code = result["identification"][0]
        for row, index in [(first, 7), (code, 3)]:
            ref = row["citation"]
            assert ref["line_start"] == index
            pin = {k: ref[k] for k in ("doc_id", "asset_id", "revision")}
            raw = ask(library, read={**pin, "line": index})["read"]
            assert raw["text"].splitlines()[0] == DOC.splitlines()[index - 1]
            assert pin["asset_id"] == first["citation"]["asset_id"]


def test_application_and_catalog_separation(library):
    r = ask(library, q="X320-B 能用在哪些场景？", retrieval="local")
    assert "温室监测" in r["results"][0]["snippet"]
    assert not ask(library, q="X320-B 是做什么的", filters={"sku": "X320-B"})["results"]
    assert not ask(library, q="X320-B 产品介绍", filters={"product": "Other"})["results"]
    for q in (
        "X320-C 是做什么的",
        "X320-B+ 是做什么的",
        "X320-B V9 是什么产品",
        "Guide Rail 有多少颗芯片",
    ):
        assert ask(library, q=q, retrieval="local")["retrieval"]["reason"] != "product_page"


def test_only_current_heading_can_supply_a_code(library, store):
    old = ask(library, q="X320-B 的介绍")
    assert old["results"][0]["citation"]["revision"] == 1
    changed = DOC.replace("SKU:X320/X320-B", "SKU:X320/X320-C")
    add(store, changed, expected=1)
    assert ask(library, q="X320-C 用途")["results"][0]["citation"]["revision"] == 2
    # A mention in the packing list is not a substitute for the header.
    assert ask(library, q="X320-B 的介绍")["retrieval"]["reason"] != "product_page"


def test_ambiguous_sku_never_decides_between_two_products(library, store):
    add(store, DOC.replace("Guide Rail", "Guide Rail New"), name="Guide Rail New", key="new")
    result = ask(library, q="X320 是做什么的", limit=1)
    assert result["outcome"] == "ambiguous" and result["total"] == 2
    assert len(result["results"]) == 1
