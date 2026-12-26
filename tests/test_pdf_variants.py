"""Only explicitly marked page suggestions may use printed spelling variants."""

import pytest

from kb import agent_view, knowledge, pdf_text
from kb.db import transaction
from kb.worker import run
from tests.test_product_pdf import DIGEST, URL, pair

pytest_plugins = ("tests.test_pdf_queries",)

ASK = 'Which page of Guide.pdf mentions "{}"?'
ZH = "Guide.pdf 中，哪一页提到“{}”？"


@pytest.mark.parametrize(
    "label, text, printed",
    [
        ("Application Notes", "ZX8 Series_Audio_Application\nNote_V1.02", "Application Note"),
        ("Pin Description", "PIN DESCRIPTIONS", "PIN DESCRIPTIONS"),
        ("Register Maps", "8.2 Register Map", "Register Map"),
        ("Pull-up Resistor", "External pull-up resistors.", "pull-up resistors"),
        ("Absolute Maximum Ratings", "absolute maximum rating system", "absolute maximum rating"),
        ("Typical Application", "Typical Applications:", "Typical Applications"),
        ("Wake Up", "Deep Sleep / Wakeup", "Wakeup"),
        ("Baud Rate", "baudrate 9600", "baudrate"),
        (
            "Operating Temperature",
            "Table\noperating temperaturea\na. Sensor limits",
            "operating temperaturea",
        ),
        ("Supply Voltage", "Supply Voltageb\nb. Nominal", "Supply Voltageb"),
    ],
)
def test_candidates_show_actual_print_and_preserve_original_citation(pages, label, text, printed):
    add, ask = pages
    original = add("Guide.pdf", ["Cover", text])
    for question in (ASK, ZH):
        result = ask(question.format(label), original)
        assert result["outcome"] == "found" and result["total"] == 1
        (hit,) = result["results"]
        assert hit["match_scope"] == "pdf_variant" and hit["review_required"] is True
        assert hit["matched_text"] == printed and hit["snippet"] == text
        assert hit["citation"] == knowledge._citation(original, 2, 2 + text.count("\n"), 2)


def test_literal_page_always_precedes_approximate_and_never_mixes(pages):
    add, ask = pages
    doc = add("Guide.pdf", ["PIN DESCRIPTIONS", "Pin Description"])
    r = ask(ASK.format("Pin Description"), doc)
    assert r["total"] == 1
    (hit,) = r["results"]
    assert "match_scope" not in hit and "matched_text" not in hit
    assert hit["citation"]["page"] == 2


def test_authorized_document_and_matching_chunks_only(pages):
    add, ask = pages
    q = ASK.format("Pin Description")
    original = add("Guide.pdf", ["Cover", "Pin Descriptions\n\nPin Descriptions", "Pin Descriptions"])
    sibling = add("Other.pdf", ["Pin Description"])
    duplicate = add("Guide.pdf", ["Pin Descriptions"], asset_id="other", path="other/Guide.pdf")
    assert not ask(q, sibling)["results"]
    assert not ask(q, original, duplicate)["results"]
    result = ask(q, sibling, original)
    assert result["total"] == 2
    assert [r["citation"]["page"] for r in result["results"]] == [2, 3]
    assert {r["citation"]["asset_id"] for r in result["results"]} == {original["asset_id"]}


@pytest.mark.parametrize(
    "query",
    [
        "Guide.pdf 第 1 页是否包含“Pin Description”？",
        "Guide.pdf 哪页有“Pin Description”和“Pin Description”？",
        "Guide.pdf 哪页有“Pin Description”和“Other”？",
        "Guide.pdf 哪页有“Pin Description”和 Other？",
        "Guide.pdf 哪页没有“Pin Description”？",
        "Guide.pdf 哪页逐字包含“Pin Description”？",
        "Guide.pdf 哪页有“Pin Description” v3？",
        "Guide.pdf 中 Scout7 哪页有“Pin Description”？",
        "Guide.pdf 哪页写有“Pin Description”且标注电流？",
        "Guide.pdf.bak 哪页提到“Pin Description”？",
        "Other/Guide.pdf 哪页提到“Pin Description”？",
        "Guide.pdf 和 Other.pdf 哪页提到“Pin Description”？",
        "Which page of Guide.pdf mentions Pin Description?",
        "Which page of Guide.pdf mentions \x60Pin Description\x60?",
        'Which page of Guide.pdf does not mention "Pin Description"?',
        'Which page of Guide.pdf mentions exactly "Pin Description"?',
        'Which page mentions "Pin Description" in Scout7?',
    ],
)
def test_does_not_drop_or_infer_conditions(pages, query):
    add, ask = pages
    original = add("Guide.pdf", ["Pin Descriptions"])
    assert not ask(query, original)["results"]


@pytest.mark.parametrize(
    "label, text",
    [
        ("Wake Up", "wakeup_all_low, wakeup_any, GPIO_WAKEUP, X.wakeup, sleep-wakeup-mode"),
        ("Wake Up", "wakeup(), wakeup[0], obj.wakeup, wakeup.any"),
        ("Baud Rate", "baudrate8 baudrate_2 ultra_baudrate"),
        ("Fall Time", "If all times out"),
        ("Operating Temperature", "Operating Temperaturea"),
        ("Operating Temperature", "Operating Temperaturea\nb. Other marker"),
        ("Operating Temperature", "Operating Temperaturea\nA. Uppercase"),
        ("Operating Temperature", "Operating TemperatureA\nA. Uppercase"),
        ("Operating Temperature", "Operating Temperaturea\na.Parameter"),
        ("Operating Temperature", "Operating Temperaturea\nDetails\na. Other marker"),
        ("Operating Temperature", "Operating Temperaturea\n\na. Other chunk"),
        ("Operating Temperature", "Other operating temperaturea\na. Not a separate label"),
        ("Output Register", "Output Registers_EXT"),
        ("Output Register", "Output Registers.v3"),
        ("Output Register", "Output_Registers"),
        ("GPIO2 Register", "GPIO2 Registers"),
        ("AX Register", "AX_Registers"),
        ("Version", "Versions"),
        ("Pitch Value", "Pitchvalue"),
        ("Pin Description", "Pin Assignment Descriptions"),
    ],
)
def test_does_not_stem_identifiers_or_arbitrarily_close_word_boundaries(pages, label, text):
    add, ask = pages
    original = add("Guide.pdf", [text])
    assert not ask(ASK.format(label), original)["results"]


def test_variant_warning_and_visibility_survive_http_and_compact_output(store, client, key):
    docs = key(scopes=["search"], search_collections=["products-docs"])
    user = key(scopes=["search"], search_collections=["datasheets"])
    data = ["Cover", "Pin Descriptions\nVerify the pinout."]
    with store.connect() as db, transaction(db):
        asset, *_ = pair(store, db, *pdf_text.encode(DIGEST, data, [2]))
    assert run(store, once=True) == {"ready": 1}
    request = {"q": 'Which page of BMP280.pdf mentions "Pin Description"?', "retrieval": "local"}

    def search(headers):
        return client.post(URL + "/search", headers=headers, json=request).raise_for_status().json()

    assert not search(docs)["results"]
    result = search(user)
    for body in (result, agent_view.compact("search", result)):
        (hit,) = body["results"]
        assert hit["match_scope"] == "pdf_variant" and hit["review_required"] is True
        assert hit["matched_text"] == "Pin Descriptions" and hit["snippet"] == data[1]
        cite = hit["citation"]
        assert cite["asset_id"] == asset["asset_id"] and cite["revision"] == asset["revision"]
        assert cite["page"] == 2 and cite["extraction"] == "ocr"


@pytest.mark.parametrize(
    "label,code",
    [
        ("SP485EEN", "SP485EEN-L/TR"),
        ("LTDC_R4", "PD14-LTDC_R4"),
        ("SMD_16P", "FPC-SMD_16P-P0.50"),
        ("SI2302", "SI2302-N-Ch-MOSFET"),
    ],
)
def test_complete_delimited_component_on_drawing_only(pages, label, code):
    add, ask = pages
    q = ASK.format(label)
    a = add("Guide.pdf", [code], kind="schematic_pdf", collection="schematics")
    (hit,) = ask(q, a)["results"]
    assert hit["matched_text"] == code and hit["review_required"]
    assert not ask(q, {**a, "kind": "document"})["results"]
    assert not ask(ASK.format(label[:-1]), a)["results"]
    assert not ask(ASK.format(label + "X"), a)["results"]


def test_page_boundary_is_not_a_word_boundary(pages):
    add, ask = pages
    a = add("Guide.pdf", ["x " * 180 + "register\nmaps " + "y " * 50, "register", "maps"])
    (hit,) = ask(ASK.format("Register Map"), a)["results"]
    assert hit["citation"]["page"] == 1 and hit["citation"]["line_end"] == 2
    assert hit["matched_text"] == "register maps"
    assert "register\nmaps" in hit["snippet"]


def test_qualified_filename_or_copied_html(pages):
    add, ask = pages
    a = add("A & B.pdf", ["Pin Descriptions"])
    for name in ["A &amp; B.pdf", "Scout7 A & B.pdf"]:
        (hit,) = ask(ASK.format("Pin Description").replace("Guide.pdf", name), a)["results"]
        assert hit["matched_text"] == "Pin Descriptions"
    for name in ["Scout8 A & B.pdf", "Scout7 extra A & B.pdf"]:
        assert not ask(ASK.format("Pin Description").replace("Guide.pdf", name), a)["results"]
