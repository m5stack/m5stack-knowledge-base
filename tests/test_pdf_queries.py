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


@pytest.mark.parametrize(
    "query",
    [
        "Scout7.pdf 第 2 页提到 Scout7 了吗？",
        "Scout7.pdf 第 2 页有 Scout7 吗？",
        "在 Scout7.pdf 第 2 页能找到 K700 吗？",
        "Scout7.pdf 第 2 页提到 Power On 了吗？",
        "Which page of Scout7.pdf mentions Guide-2?",
        "Which page of Scout7.pdf mentions three missing words?",
        "Scout7.pdf 哪页同时有 AX_STATUS 和校准矩阵？",
        "Scout7.pdf 中哪一页列出了校准矩阵与 AX_STATUS 两项？",
        "Scout7.pdf 哪一页标有 AX_STATUS 和 AX_FAKE？",
        "Scout7.pdf 里，哪页讲了 AX_STATUS 和 AX_CMD？",
        "Scout7.pdf 哪一页有 AX_STATUS 和 AX_CMD 的设置？",
        "Scout7.pdf 哪一页有 AX_STATUS 和 AX_MISSING 的设置？",
        "Scout7.pdf 中哪个页码提供 AT+CONFIG=?",
        "Scout7.pdf 哪页标明“轴向压力”和 RX_CTRL？",
    ],
)
def test_title_names_and_context_cannot_satisfy_missing_words(pages, query):
    add, ask = pages
    original = add("Scout7.pdf", ["AX_CMD\n轴向压力", "Power Off 2\nAX_STATUS\nRX_CTRL\nAT+CONFIG=1"])
    result = ask(query, original)
    assert result["outcome"] == "insufficient_evidence"
    assert result["total"] == 0 and not result["results"]


def test_only_unquoted_topic_lookup_can_expand_technical_vocabulary(pages):
    add, ask = pages
    original = add("Delta.pdf", ["Mode", "Blue LED on port G3"])
    (hit,) = ask("Delta.pdf 蓝色指示灯接线表在哪一页？", original)["results"]
    assert hit["review_required"] is True
    assert hit["snippet"] == "Blue LED on port G3"
    assert hit["citation"] == knowledge._citation(original, 2, 2, 2)
    for query in (
        "Delta.pdf 哪一页有“蓝色指示灯”？",
        "Delta.pdf 第 2 页有没有蓝色指示灯？",
        "Delta.pdf 的 G8 蓝色指示灯接线表在哪一页？",
    ):
        assert not ask(query, original)["results"]


def test_named_port_may_be_a_power_or_data_signal_but_never_a_model_suffix(pages):
    add, ask = pages
    original = add("Delta.pdf", ["Mode", "供电开关 PWR42", "AX42 供电开关", "PWR142 供电开关"])
    (hit,) = ask("Delta.pdf 里 42 端口的供电方向是在哪页说明的？", original)["results"]
    assert hit["review_required"] is True
    assert hit["citation"]["page"] == 2
    assert not ask("Delta.pdf 哪页提到“42”？", original)["results"]


def test_searching_a_chip_family_never_treats_a_partial_name_as_an_alias(pages):
    add, ask = pages
    original = add("S01.pdf", ["Cover", "XK4400 safety threshold"], subject="XK4400A")
    variants = [
        add(f"XK4400_{n}.pdf", [f"XK4400X {n} safety threshold"], subject="XK4400X") for n in range(20)
    ]
    q = "Which page of XK4400 manual describes the safety threshold?"
    (hit,) = ask(q, original, *variants)["results"]
    assert hit["citation"]["asset_id"] == original["asset_id"]
    assert not ask(q, *variants)["results"]


@pytest.mark.parametrize(
    "term", ["AX719", "AX719-F", "V1.2", "U123", "12.7", "AT+LEVEL=?", "AT+LEVEL=1"]
)
def test_topic_matching_cannot_truncate_identifiers_numbers_or_command_forms(pages, term):
    add, ask = pages
    original = add(
        "Delta.pdf",
        ["AX719-FL V1.21 AB-U123 112.7\nAT+LEVEL=10 AT+LEVEL=1,2", "Blue LED"],
    )
    for q in (
        f"Delta.pdf 里的 {term} 参数在哪一页？",
        f"Delta.pdf 第 1 页能看到“{term}”吗？",
    ):
        assert not ask(q, original)["results"]


def test_command_location_keeps_both_argument_and_operator(pages):
    add, ask = pages
    original = add("Delta.pdf", ["AT+LEVEL=10", "AT+LEVEL=1", "AT+LEVEL=?"])
    for n, command in enumerate(("AT+LEVEL=10", "AT+LEVEL=1", "AT+LEVEL=?"), 1):
        (hit,) = ask(f"Delta.pdf 中执行 {command} 的例子在哪一页？", original)["results"]
        assert hit["citation"]["page"] == n


def test_no_color_substitution_on_a_technical_drawing(pages):
    add, ask = pages
    original = add("Delta.pdf", ["Red LED"])
    assert not ask("Delta.pdf 蓝色指示灯接线表在哪一页？", original)["results"]


@pytest.mark.parametrize("indexed", [True, False])
def test_expanded_context_never_crosses_an_adjacent_physical_page(
    store, client, key, indexed, monkeypatch
):
    from kb import pdf_index

    grants = {"search_collections": ["datasheets"]}
    limited = key(scopes=["search"], **grants)
    full = key(scopes=["search", "text.read"], text_collections=["datasheets"], **grants)
    data = [
        "foreign heading",
        "",
        "RDX_1\n找到了\npage three",
        "foreign notes",
        "長" * (MAX_SNIPPET + 512) + "\n\n" + "RDX_2\n" + "终" * 4096,
        "foreign appendix",
        "長" * 5000 + " RDX_3 " + "尾" * 80,
        "other appendix",
    ]
    with store.connect() as db, transaction(db):
        pair(store, db, *pdf_text.encode(DIGEST, data, [3]))
    assert run(store, once=True) == {"ready": 1}
    if not indexed:
        monkeypatch.setattr(pdf_index, "read", lambda *args: None)

    def ask(label, size=120):
        body = {"q": f"BMP280.pdf 的哪一页有“{label}”？", "retrieval": "local", "context_chars": size}
        return (
            client.post(URL + "/search", headers=full, json=body)
            .raise_for_status()
            .json()["results"][0]
        )

    body = {"q": "BMP280.pdf 第 3 页", "retrieval": "local", "context_chars": 120}
    assert client.post(URL + "/search", headers=limited, json=body).status_code == 403
    for n, label in [(3, "RDX_1"), (5, "RDX_2")]:
        hit = ask(label)
        context = hit["context"]
        cite = context["citation"]
        assert hit["citation"]["page"] == cite["page"] == cite["page_end"] == n
        assert hit["citation"]["sha256"] == cite["sha256"] == DIGEST
        assert label in context["text"] and context["text"] in data[n - 1]
        start = context["offset"]
        if n == 3:
            assert context["text"] == data[2] and context["next_offset"] is None
        else:
            assert context["next_offset"] == start + 120
            ref = {k: cite[k] for k in ("asset_id", "doc_id", "revision", "page")}
            resp = client.post(
                URL + "/search",
                headers=full,
                json={"read": {**ref, "offset": context["next_offset"], "limit": 16000}},
            )
            tail = resp.raise_for_status().json()["read"]
            assert tail["next_offset"] is None
            assert data[4].endswith(context["text"] + tail["text"])
            assert tail["citation"]["page"] == tail["citation"]["page_end"] == 5
    long = ask("RDX_3", size=600)
    assert long["citation"]["page"] == 7
    assert long["snippet"] in long["context"]["text"]
    assert long["context"]["text"] in data[6]
    assert long["context"]["next_offset"] is None


@pytest.mark.parametrize(
    "q,labels",
    [
        ("Scout7 主机板上的板载天线和闪存接法在哪一页原理图？", ("ANT2", "FLASH_CS0")),
        (
            "Which page of the Scout7 schematic shows the microphone and headphones?",
            ("MIC_BIAS", "HP_DET"),
        ),
        ("Scout7 的原理图哪页有麦克风和耳机音频电路？", ("MIC2P", "HP_DET AUDIO_VDD")),
        ("Scout7 原理图的扬声器和麦克风在哪页？", ("SPK_L", "MIC_IN")),
    ],
)
def test_signal_names_need_independent_support_on_one_schematic_sheet(pages, q, labels):
    add, ask = pages
    drawing = add(
        "Board.pdf",
        ["\n".join(["XX" + i for i in labels]), *labels, "\n".join(labels)],
        source="product-media",
        collection=media.DRAWINGS,
        kind="schematic_pdf",
        role="mainboard",
    )
    response = ask(q, drawing)
    (match,) = response["results"]
    assert match["citation"]["page"] == 4
    assert match["review_required"] and not response.get("identification")
    assert all(s in match["snippet"] for s in labels)


@pytest.mark.parametrize(
    "q",
    [
        "Scout7 原理图，天线和闪存电路在哪页？",
        "Scout7 原理图的麦克风和耳机音频电路在哪页？",
        "Scout7 原理图中“天线”是哪一页？",
        "Scout7 原理图，天线和 PX_739 在哪页？",
        "Scout7 原理图第 1 页提到了耳机吗？",
        "Scout7 原理图，天线 ANT5 在哪页？",
        "Scout7 原理图，麦克风和耳机音频和蓝牙在哪一页？",
    ],
)
def test_similar_pin_names_or_disjoint_sheets_do_not_prove_circuits(pages, q):
    add, ask = pages
    target = add(
        "Board.pdf",
        [
            "ANT1 FLASH_LED HP_DET MICROSD",
            "FLASH_CLK XANT3 MIC1P HP_DET",
            "FLASH_WP MIC_N HPF AUDIO_VDD",
        ],
        source="product-media",
        collection=media.DRAWINGS,
        kind="schematic_pdf",
        role="mainboard",
    )
    assert not ask(q, target)["results"]


def test_named_subject_alone_still_needs_to_be_printed_in_the_named_original(pages):
    add, ask = pages
    guide = add(
        "Board.pdf",
        ["Cover XQ33-A10B", "Drawings XQ33-A10"],
        collection=media.MANUALS,
        kind="datasheet",
        role="component",
        subject="XQ33-A10",
    )
    wrong = add(
        "Other.pdf",
        ["Cover XQ33-A10B"],
        collection=media.MANUALS,
        kind="datasheet",
        role="component",
        subject="XQ33-A10",
    )
    q = "Board.pdf XQ33-A10 第几页？"
    (hit,) = ask(q, guide, wrong)["results"]
    assert hit["citation"]["page"] == 2 and hit["citation"]["asset_id"] == guide["asset_id"]
    assert not ask("Other.pdf XQ33-A10 第几页？", guide, wrong)["results"]
    assert not ask("Board.pdf XQ33-A10 以及 MAGIC3B 第几页？", guide, wrong)["results"]


def test_command_format_and_state_changes_prefer_more_complete_bilingual_topics(pages):
    add, ask = pages
    guide = add(
        "Flight.pdf",
        [
            "如何设置亮度？设置亮度的命令用于改变亮度。仅介绍配置过程。",
            "Brightness command format. Calibration instructions.",
            "低功耗状态，初始上电处于低功耗状态。",
            "Switching to low power. Status display and current draw.",
        ],
    )
    syntax = ask("Flight.pdf 设置亮度的指令格式在哪一页？", guide)
    assert syntax["results"][0]["citation"]["page"] == 2
    state = ask("Flight.pdf 切换到低功耗状态时的电流在哪一页？", guide)
    assert state["results"][0]["citation"]["page"] == 4
    for response in [syntax, state]:
        assert response["results"][0]["review_required"] is True
    assert not ask("Flight.pdf 第 1 页提到“格式”吗？", guide)["results"]
    assert not ask("Flight.pdf 的哪一页出现“设置亮度的指令格式”？", guide)["results"]


def test_protocol_operands_are_not_independent_optional_keywords(pages):
    add, ask = pages
    data = [
        "GS f n 指令\nr",
        "指令 GS n r",
        "DLE x m 指令",
        "指令 GS r n",
        "DLE a m 指令",
        "GS R n 指令",
    ]
    original = add("Flow.pdf", data)
    for packet, n in (("GS r n", 4), ("DLE a m", 5)):
        q = f"Flow.pdf 中 {packet} 指令在哪一页？"
        assert {hit["citation"]["page"] for hit in ask(q, original)["results"]} == {n}
    assert not ask("Flow.pdf 中 GS q n 指令在哪一页？", original)["results"]
    (upper,) = ask("Flow.pdf 的哪一页有“GS R n”？", original)["results"]
    assert upper["citation"]["page"] == 6
    assert not ask("Flow.pdf 第 4 页有“GS R n”吗？", original)["results"]
    title = add("GS r n handbook.pdf", ["cover in the named original"])
    assert (
        ask("GS r n handbook.pdf 第 1 页", title)["results"][0]["snippet"]
        == "cover in the named original"
    )


@pytest.mark.parametrize(
    "label,n",
    [
        ("第十页", 10),
        ("第二十六页", 26),
        ("第一百零三页", 103),
        ("第二百二十页", 220),
        ("第二千一百页", 2100),
        ("第一千零三十页", 1030),
        ("第一千零二页", 1002),
        ("第８１９２页", 8192),
        ("物理页码 23", 23),
        ("页码：17", 17),
        ("page No. 51", 51),
        ("p. ４", 4),
        ("pg.7", 7),
        ("Page number 9", 9),
    ],
)
def test_explicit_physical_page_spelling(label, n):
    assert media.page_number(f"Part-1.pdf {label}") == n


@pytest.mark.parametrize(
    "label",
    [
        "第一百二页",
        "第三十十页",
        "第零页",
        "第三零页",
        "第十百页",
        "第千二页",
        "第三页和第四页",
        "页码 3 或 5",
        "p. 3.2",
        "page 3-B",
        "p. 3 and p. 4",
    ],
)
def test_invalid_or_multiple_page_labels_are_never_guessed(pages, label):
    add, ask = pages
    target = add("Point.pdf", ["text"] * 450)
    assert not ask(f"Point.pdf {label}", target)["results"]


@pytest.mark.parametrize(
    "q",
    [
        "麻烦帮我翻一下 Point.pdf，能告诉我“XW_SIGNAL”出现在哪一页吗？",
        "我想核对 Point.pdf 里的“XW_SIGNAL”，该翻到哪页？",
        "麻烦帮我把 Point.pdf 翻到第三页。",
        "Point.pdf 的物理页码 3，请打开原文。",
        'Could you tell me which page of Point.pdf contains "XW_SIGNAL"?',
        'Please point me to the page in Point.pdf with "XW_SIGNAL".',
        "Open page no. 3 of Point.pdf.",
        "Please show me Point.pdf, p. 3.",
        'Does Point.pdf, p. 3, contain "XW_SIGNAL"?',
    ],
)
def test_spoken_requests_still_need_the_correct_physical_page(pages, q):
    add, ask = pages
    target = add("Point.pdf", ["XW_SIGNAL_B", "text", "XW_SIGNAL"])
    (row,) = ask(q, target)["results"]
    assert row["citation"]["page"] == 3


@pytest.mark.parametrize(
    "q",
    [
        "麻烦告诉我 Point.pdf 的第三页是否有 XW_UNKNOWN？",
        "Point.pdf 第三页有 XW_UNKNOWN 吗？",
        'Could you tell me which page of Point.pdf for Board73 contains "XW_SIGNAL"?',
        'Please point me to the page in Point.pdf with "XW_SIGNAL" and "XW_UNKNOWN".',
        'Does Point.pdf, p. 3, contain "XW_UNKNOWN"?',
        'Does Point.pdf, p. 2, contain "XW_SIGNAL"?',
    ],
)
def test_spoken_requests_preserve_unknown_identifiers_and_all_quoted_terms(pages, q):
    add, ask = pages
    target = add("Point.pdf", ["XW_UNKNOWN", "text", "XW_SIGNAL"])
    assert not ask(q, target)["results"]


@pytest.mark.parametrize("name", ["Page 2 release.pdf", "第十四页 版次说明.pdf", "p. 1 draft.pdf"])
def test_numbers_in_a_document_name_never_replace_the_requested_physical_page(pages, name):
    add, ask = pages
    source = add(name, ["wrong sheet", "wrong page", "approved original"])
    (hit,) = ask(f"{name} 第三页", source)["results"]
    assert hit["citation"]["page"] == 3 and hit["snippet"] == "approved original"
    assert not ask(f"{name} 第三页和第一页", source)["results"]
    (hit,) = ask(f'Which page of {name} mentions "approved original"?', source)["results"]
    assert hit["citation"]["page"] == 3


@pytest.mark.parametrize(
    "label", ["第３至５页", "第2-4页", "第十、十一页", "第-1页", "page -3", "p. -3"]
)
def test_page_ranges_and_signed_offsets_do_not_degrade_to_file_lookup(pages, label):
    add, ask = pages
    source = add("Panel.pdf", ["text"] * 12)
    assert not ask(f"Panel.pdf {label}", source)["results"]
