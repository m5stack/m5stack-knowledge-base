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


def test_protocol_title_is_not_a_product_alias_without_the_pinned_parent(pages):
    add, ask = pages
    file = add(
        "Serial.pdf",
        ["Signals", "LOAD_TIME"],
        role="protocol",
        product="Reference serial protocol",
        source="product-media",
        evidence_collection=media.PROTOCOLS,
        evidence_source_rev="a" * 40,
        evidence_path="parent.md",
        evidence_sha256="1" * 64,
    )
    parent = {
        "collection": media.PROTOCOLS,
        "source": "product-media",
        "source_rev": "a" * 40,
        "sha256": "1" * 64,
        "path": "parent.md",
        "product": "Scout7",
        "sku": "K700",
    }
    q = "Scout7 的串口通信协议里 LOAD_TIME 在哪一页？"
    assert not ask(q, file)["results"]
    for change in (
        {"collection": "unrelated"},
        {"source": "upload"},
        {"source_rev": "b" * 40},
        {"path": "other.md"},
        {"sha256": "2" * 64},
        {"sku": "K701"},
    ):
        assert not media.protocol_owners([file], [parent | change])
    assert not media.protocol_owners([file], [])
    assert not media.protocol_owners([file], [parent, parent])
    scoped = media.protocol_owners([file], [parent])[file["asset_id"]]
    (row,) = ask(q, scoped)["results"]
    assert row["citation"] == knowledge._citation(file, 2, 2, 2)
    assert scoped["product"] == "Scout7" and file["product"] == "Reference serial protocol"


def test_shared_protocol_cannot_combine_a_product_with_another_sku(pages):
    add, ask = pages
    file = add(
        "Shared.pdf",
        ["Signals", "LOAD_TIME"],
        role="protocol",
        product="Serial notes",
        sku="K700/K701",
        source="product-media",
        evidence_collection=media.PROTOCOLS,
        evidence_source_rev="a" * 40,
        evidence_path="parent.md",
        evidence_sha256="1" * 64,
    )
    parent = {
        "collection": media.PROTOCOLS,
        "source": "product-media",
        "source_rev": "a" * 40,
        "sha256": "1" * 64,
        "path": "parent.md",
        "protocol_sources": [
            {"product": "Scout7", "sku": "K700"},
            {"product": "Scout8", "sku": "K701"},
        ],
        "related_products": ["Scout7", "Scout8"],
    }
    scoped = media.protocol_owners([file], [parent])[file["asset_id"]]
    assert not media.protocol_owners([file | {"sku": "K700"}], [parent])
    assert ask("Scout8 K701 协议 LOAD_TIME 在哪页？", scoped)["total"] == 1
    assert not ask("Scout8 K700 协议 LOAD_TIME 在哪页？", scoped)["results"]
    assert not ask("Scout8 K799 协议 LOAD_TIME 在哪页？", scoped)["results"]


def test_manual_label_narrows_pages_but_cannot_establish_a_new_board_revision(pages):
    add, ask = pages
    named = add("AX700_Timing_Manual.pdf", ["Cover", "signal delay"])
    sibling = add("AX700X_Timing_Manual.pdf", ["signal delay", "Notes"], product="Scout8")
    q = "Which page of the AX700 manual explains signal delay?"
    (hit,) = ask(q, named, sibling)["results"]
    assert hit["citation"] == knowledge._citation(named, 2, 2, 2)
    assert not ask(q.replace("AX700", "AX70"), named, sibling)["results"]
    assert not ask("AX700 manual page 1", named, sibling)["results"]


def test_specific_board_revision_never_routed_to_wrong_or_grouped_edition(pages):
    add, ask = pages

    def board(name, label, **kw):
        return add(
            name,
            ["Cover", label],
            collection=media.DRAWINGS,
            role="mainboard",
            kind="schematic_pdf",
            **kw,
        )

    original = board("Original.pdf", "CHIP801", version="v1.0")
    revised = board("Latest.pdf", "CHIP802", sku="K700-V2A")
    grouped = board("Other.pdf", "CHIP801", sku="K700/K700-V2A", media={"grouped": True})
    assert ask("Scout7 v2a 的原理图哪页有 CHIP802？", original, revised)["total"] == 1
    assert ask("Scout7 v1.0 原理图中 CHIP801 在第几页？", original, revised)["total"] == 1
    for q in (
        "Scout7 v1.0 的原理图哪页有 CHIP802？",
        "Scout7 v2a 原理图里 CHIP801 在第几页？",
        "Scout7 v4b 原理图中 CHIP801 在第几页？",
        "Scout7 V2A V1.0 原理图第2页",
    ):
        assert not ask(q, original, revised, grouped)["results"]
