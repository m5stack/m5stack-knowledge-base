"""Physical-page context is optional. Source identity and offsets are mandatory."""

import hashlib
import json
import sqlite3

import pytest

from kb import knowledge, media, pdf_layout
from kb.client import query
from kb.parsers import pdf_pages
from ops.pdf_layout import SCHEMA

pytest_plugins = ("tests.test_pdf_queries",)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    idx = sqlite3.connect(":memory:")
    idx.row_factory = sqlite3.Row
    knowledge.init_index(idx)
    original = {
        "asset_id": "original",
        "doc_id": "manual",
        "revision": 1,
        "path": "part.pdf",
        "collection": "datasheets",
        "sha256": "b" * 64,
        "media": {"pages": 3, "text_sha256": "c" * 64},
    }
    body = "Current sensor\nFast operation\nPin Name Type\n1 RX Input\n2 TX Output"
    knowledge.publish(idx, original, pdf_pages(original, ["First page\nline two", "", body]))
    row = knowledge.read_text(idx, original, 0, 400, page=3)
    path = tmp_path / "layout.sqlite"
    monkeypatch.setenv("KB_PDF_LAYOUT", str(path))
    with sqlite3.connect(path) as db:
        db.execute(SCHEMA)
        blocks = [
            {
                "page": 3,
                "first": 1,
                "last": 2,
                "kind": "paragraph",
                "heading": "Current sensor",
                "header": "",
            },
            {
                "page": 3,
                "first": 3,
                "last": 5,
                "kind": "table",
                "heading": "Current sensor",
                "header": "Pin Name Type",
            },
        ]
        db.execute(
            "INSERT INTO layout VALUES(?,?,?,?,?)",
            ("b" * 64, "c" * 64, 3, hashlib.sha256(body.encode()).hexdigest(), json.dumps(blocks)),
        )
    db.close()

    def lookup(term="TX", focus=None, asset=original, cite=None):
        doc = {**row, "citation": cite or row["citation"]}
        pdf_layout.annotate(idx, {"original": asset}, [doc], term, knowledge._tokens, focus=focus)
        assert doc["text"] == body
        return doc.get("pdf_block")

    yield path, lookup, row
    idx.close()


def test_match_only_current_revision_and_physical_page(sample):
    _, lookup, row = sample
    assert row["citation"]["line_start"] == 4
    assert lookup() == {
        "heading": "Current sensor",
        "line_start": 6,
        "line_end": 8,
        "kind": "table",
        "header": "Pin Name Type",
    }
    assert lookup(focus=5)["kind"] == "paragraph"
    assert lookup(cite={**row["citation"], "page_end": 4}) is None
    assert lookup(cite={**row["citation"], "line_start": 3}) is None


@pytest.mark.parametrize("bad", ["digest", "sha", "extraction", "blocks", "corrupt", "missing"])
def test_unavailable_or_wrong_index_uses_only_raw_labels(sample, bad):
    path, lookup, _ = sample
    if bad == "missing":
        path.unlink()
    elif bad == "corrupt":
        path.write_bytes(b"damaged")
    else:
        with sqlite3.connect(path) as db:
            db.execute(f"UPDATE layout SET {bad}='wrong'")
        db.close()
    assert lookup() == {"line_start": 6, "line_end": 8, "kind": "table", "header": "Pin Name Type"}


def test_off_page_label_is_never_exposed(sample):
    path, lookup, _ = sample
    with sqlite3.connect(path) as db:
        db.execute("UPDATE layout SET blocks=replace(blocks,'Current sensor','Different manual')")
    db.close()
    assert not lookup()


def test_supported_section_can_win_only_in_the_same_original():
    def hit(asset, label):
        return {"citation": {"asset_id": asset}, "pdf_block": {"heading": label}}

    hits = [hit("a", "Setup"), hit("a", "2. Pin assignments")]
    pdf_layout.prefer_section(hits, ["pin", "assignments"])
    assert hits[0]["pdf_block"]["heading"].startswith("2.")
    hits.append(hit("b", "Function"))
    pdf_layout.prefer_section(hits, ["function"])
    assert hits[-1]["citation"]["asset_id"] == "b"


def test_cli_keeps_reviewed_visual_label_separate_and_checks_ranges(sample):
    _, lookup, row = sample
    block = lookup()
    hit = {
        "type": "passage",
        "citation": {**row["citation"], "extraction": "ocr"},
        "snippet": row["text"],
        "match_scope": "pdf_visual",
        "review_required": True,
        "visual_match": "RX 1",
        "pdf_block": block,
    }
    result = query.evidence(hit)
    assert result["visual_match"] == "RX 1" and result["pdf_block"] == block
    for invalid in (
        {"review_required": False},
        {"visual_match": 42},
        {"pdf_block": {**block, "line_start": 10, "line_end": 15}},
    ):
        with pytest.raises(query.Failure):
            query.evidence({**hit, **invalid})


def test_questions_across_schematic_sheet_names_and_technical_identifiers(pages):
    add, ask = pages
    board = add(
        "Board.pdf",
        ["A1-BRIDGE_USB.SchDoc\nPWR9", "VSEL5 JW356W#TR", "RTC901 1 2"],
        product="Widget5",
        collection=media.DRAWINGS,
        kind="schematic_pdf",
        role="module",
    )
    for page, q in enumerate(
        [
            "Widget5 的原理图里查 BRIDGE_USB，页码是多少？",
            "Widget5 电路图上 JW356W 的 VSEL5 接线是在哪页？",
            "Board.pdf 里面哪一页标注了 RTC901 这颗芯片？",
        ],
        1,
    ):
        assert ask(q, board)["results"][0]["citation"]["page"] == page
    assert not ask("Widget5 的原理图里查 BRIDGE_US，页码是多少？", board)["results"]
    assert not ask("Board.pdf 里面哪一页标注了 RTC90 这颗芯片？", board)["results"]
    assert (
        ask("帮忙找找 Board.pdf 的第 2 页原文，能给到出处吗？", board)["results"][0]["citation"]["page"]
        == 2
    )


def test_chip_diagram_and_description_are_inside_the_manual(pages):
    add, ask = pages
    doc = add(
        "QC713.pdf",
        [
            "方框图",
            "Figure 4. Functional block diagram",
            "Figure 4 is a functional block diagram of the transmitter.",
        ],
        collection=media.MANUALS,
        kind="datasheet",
        subject="QC713",
    )
    assert ask("QC713 芯片的方框图在哪页能查到？", doc)["results"][0]["citation"]["page"] == 1
    q = "Which page in the QC713 datasheet describes the functional block diagram in Figure 4?"
    assert ask(q, doc)["results"][0]["citation"]["page"] == 3
    assert not ask(q.replace("QC713", "QC714"), doc)["results"]


def test_numeric_table_entries_are_not_sections():
    from kb.pdf_sections import segment

    raw = "0 Remove lock\n1 Enabled\n15 中 国\n1.2 POWER . . . . 56\n3.2 General Description 1245\nTable 42. Power . . . 3"
    assert not any(x["heading"] for x in segment([raw]))


def test_variant_in_section_is_not_a_sibling_prefix():
    hits = [
        {"citation": {"asset_id": "a"}, "pdf_block": {"heading": v}}
        for v in ("CT-906A1 pinout", "CT-906A pinout")
    ]
    pdf_layout.prefer_section(hits, ["ct-906a", "dimensions"])
    assert hits[0]["pdf_block"]["heading"] == "CT-906A pinout"


def test_filename_does_not_hide_an_exact_section_from_compact_search():
    # The .pdf extension itself is a stop word, so remove the filename before focus.
    result = {
        "resolved_filters": {"filename": "xc711.pdf"},
        "results": [
            {"citation": {"asset_id": "a"}, "pdf_block": {"heading": name}}
            for name in ("See also", "Thermal Characteristics (continued)", "Thermal Characteristics")
        ],
    }
    pdf_layout.rank(
        None,
        {},
        result,
        "XC711.pdf 中哪一页写了“Thermal Characteristics”？",
        1,
        knowledge._tokens,
        knowledge._WORD,
    )
    assert len(result["results"]) == 1
    assert result["results"][0]["pdf_block"]["heading"] == "Thermal Characteristics"


def test_cli_variant_keeps_only_the_printed_match(sample):
    _, _, row = sample
    hit = {
        "type": "passage",
        "citation": {**row["citation"], "extraction": "text"},
        "snippet": "2.1 Pin\nDescriptions",
        "match_scope": "pdf_variant",
        "review_required": True,
        "matched_text": "Pin Descriptions",
    }
    assert query.evidence(hit)["matched_text"] == "Pin Descriptions"
    for change in (
        {"review_required": False},
        {"matched_text": "Pin Assignment"},
        {"matched_text": None},
        {"match_scope": "pdf_visual"},
    ):
        with pytest.raises(query.Failure):
            query.evidence(hit | change)
