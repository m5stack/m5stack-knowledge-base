"""Physical PDF lookup through the same authorized data path as ordinary search."""

import sqlite3

import pytest

from kb import knowledge, media, pdf_text
from kb.db import transaction
from kb.parsers import MAX_SNIPPET, pdf_pages
from kb.worker import run
from tests.test_product_pdf import DIGEST, URL, pair


@pytest.fixture
def pages():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def add(name, data, **metadata):
        sid = metadata.pop("asset_id", name)
        asset = {
            "asset_id": sid,
            "doc_id": "doc-" + sid,
            "revision": 1,
            "current_revision": 1,
            "product": "Scout7",
            "sku": "K700",
            "collection": media.PDFS,
            "kind": "document",
            "role": "manual",
            "path": "parts/" + name,
            "filename": name,
            "media": {"pages": len(data)},
            **metadata,
        }
        knowledge.publish(db, asset, pdf_pages(asset, data))
        return asset

    def ask(q, *assets):
        assert media.page_request(q)
        return media.page_hits(db, list(assets), {"q": q}, 5)

    try:
        yield add, ask
    finally:
        db.close()


@pytest.mark.parametrize(
    "q",
    [
        "麻烦给我看看 Delta.pdf 的第 3 页，想核对一下原文。",
        "Could you show me the text on page 3 of Delta.pdf?",
        "Delta.pdf 第 3 页能找到“AX_SIGNAL”吗？",
        'Does page 3 of Delta.pdf contain "AX_SIGNAL"?',
        "Delta.pdf 中，哪一页提到了“AX_SIGNAL”？",
        "Delta.pdf 哪一页写了「通信协议」？",
        "Delta.pdf 哪页介绍了“RX端口电压”？",
        'Which page of Delta.pdf mentions "User Manual"?',
        "请查找 Delta.pdf 引用“原理图”的页码",
    ],
)
def test_locate_term_at_a_physical_page_with_its_own_metadata(pages, q):
    add, ask = pages
    original = add(
        "Delta.pdf",
        ["Cover AX_SIGNAL_2", "", "User Manual  通 信 协 议\nRX 端口电\n压\n原理图 AX_SIGNAL"],
    )
    result = ask(q, original)
    assert result["outcome"] == "found"
    assert result["total"] == len(result["results"]) == 1
    item = result["results"][0]
    assert item["citation"] == knowledge._citation(original, 3, 6, 3)
    assert "AX_SIGNAL" in item["snippet"]


@pytest.mark.parametrize(
    "q",
    [
        "Delta.pdf 中的第 1 页有没有“AX_SIGNAL”？",
        "Delta.pdf 第 3 页能找到“AX_OTHER”吗？",
        "Delta.pdf 第 3 页能找到“AX_SIGN”吗？",
        "Delta.pdf 哪页提到“AX_SIGNAL”和“AX_UNKNOWN”？",
        'Which page of Delta.pdf mentions "Fall Time"?',
        'Does page 3 of Delta.pdf contain "AX_OTHER"?',
        "Page 3 of Delta.pdf for Scout8",
        "Delta.pdf 第 3 页 K99999",
        "Delta.pdf 第 3 页和第 1 页",
        "Unknown/Delta.pdf 第 3 页",
        r"Unknown\Delta.pdf 第 3 页",
        "Delta.pdf.bak 第 3 页",
        "Delta.pdf 第 2 页",
        "第 99 页，查 Delta.pdf",
    ],
)
def test_wrong_pages_partial_names_or_missing_phrases_never_return_a_page(pages, q):
    add, ask = pages
    target = add("Delta.pdf", ["AX_SIGNAL_2", "", "AX_SIGNAL if all times out"])
    sibling = add("Other.pdf", ["AX_SIGNAL", "", "AX_OTHER AX_UNKNOWN"], product="Scout8")
    result = ask(q, target, sibling)
    assert result["outcome"] == "insufficient_evidence"
    assert result["total"] == 0 and not result["results"]


def test_escaped_ampersand_does_not_override_exact_original(pages):
    add, ask = pages
    plain = add("A & B.pdf", ["A"])
    escaped = add("A &amp; B.pdf", ["B"])
    q = "Please open page 1 of A &amp; B.pdf."
    assert ask(q, plain)["results"][0]["snippet"] == "A"
    assert ask(q, plain, escaped)["results"][0]["snippet"] == "B"


def test_distant_labels_need_one_authorized_sheet_and_one_real_excerpt(pages):
    add, ask = pages
    text = ["U1 ABC234", "U4 XYZ456", "U1 ABC234\n\n" + "X " * MAX_SNIPPET + "\n\nU4 XYZ456"]
    target = add("Board.pdf", text, collection=media.DRAWINGS, kind="schematic_pdf", role="mainboard")
    block = add(
        "Overview.pdf",
        ["ABC234 XYZ456"],
        collection=media.DRAWINGS,
        kind="schematic_pdf",
        role="block_diagram",
    )
    q = "Scout7 的原理图哪页同时画了 ABC234 和 XYZ456？"
    result = ask(q, target, block)
    assert result["total"] == 1
    (row,) = result["results"]
    assert row["citation"] == knowledge._citation(target, 3, 3, 3)
    assert row["snippet"] == text[0]
    assert not ask("Board.pdf 第 1 页有“ABC234”和“XYZ456”吗？", target)["results"]


def test_term_page_readback_is_revision_pinned_and_search_only_cannot_read(store, client, key):
    scopes = {"search_collections": ["datasheets"]}
    limited = key(scopes=["search"], **scopes)
    full = key(scopes=["search", "text.read"], text_collections=["datasheets"], **scopes)
    data = ["AX_SIGNAL original", "", "RXD\n\nA B\n\n端口输出 AX_SIGNAL end"]
    with store.connect() as db, transaction(db):
        pdf, *_ = pair(store, db, *pdf_text.encode(DIGEST, data, [3]))
    assert run(store, once=True) == {"ready": 1}
    query = {"q": "BMP280.pdf 第 3 页能找到“AX_SIGNAL”吗？", "retrieval": "local"}
    (item,) = (
        client.post(URL + "/search", headers=limited, json=query).raise_for_status().json()["results"]
    )
    cite = item["citation"]
    assert cite["sha256"] == DIGEST and cite["asset_id"] == pdf["asset_id"]
    assert cite["page"] == 3 and cite["extraction"] == "ocr"
    assert item["snippet"] == "端口输出 AX_SIGNAL end"
    read = {"read": {k: cite[k] for k in ("asset_id", "doc_id", "revision", "page")}}
    assert client.post(URL + "/search", headers=limited, json=read).status_code == 403
    checked = client.post(URL + "/search", headers=full, json=read).raise_for_status().json()["read"]
    assert checked["text"] == data[2]
    assert checked["citation"]["page"] == checked["citation"]["page_end"] == 3
