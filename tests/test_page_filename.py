"""Resolve literal product-page originals without using the filename as owner evidence."""

from copy import deepcopy

import pytest

from kb import catalog, page_filename
from kb.files import FileQuery


def binding(product="Unit Cloud", sku="U011", line=15):
    return {
        "product": product,
        "sku": sku,
        "evidence_path": f"static/zh_CN/unit/{product}.md",
        "evidence_source_rev": "b" * 40,
        "evidence_line": line,
        "evidence_sha256": "c" * 64,
    }


def item(filename="Q7.pdf", **changes):
    return {
        **binding(),
        "source": "product-media",
        "asset_id": "a1",
        "sha256": "a" * 64,
        "collection": "datasheets",
        "kind": "datasheet",
        "role": "component",
        "subject": "Q7",
        "filename": filename,
        "ext": filename.rsplit(".", 1)[-1].lower(),
        "path": "U011/" + filename,
        "availability": "available",
        "evidence_collection": "products-docs",
        "media": {"label": "Q7 manual", "filename": filename, "grouped": False},
        **changes,
    }


def choose(rows, q="给我 Unit Cloud 产品页上的 Q7.pdf 原件", **options):
    return page_filename.select(catalog.CatalogView(rows), FileQuery(q=q, **options))


@pytest.mark.parametrize(
    "q",
    [
        "给我 Unit Cloud 产品页上的 Q7.pdf 原件",
        "发我 Unit Cloud 的产品页面里列出的《Q7.pdf》原件",
        "请把 Unit Cloud 产品页链接的 \x60Q7.pdf\x60 发给我",
        "请从 Unit Cloud 的产品页下载 Q7.pdf",
        "给我 Q7.pdf 原件，来自 Unit Cloud 产品页。",
        "Download Q7.PDF from the Unit Cloud product page.",
        "Can you send me the original file “Q7.pdf” linked on Unit Cloud’s product page?",
        "Please fetch Q7.pdf linked from Unit Cloud.",
        "From the Unit Cloud product page, download Q7.pdf.",
        "Unit Cloud の製品ページにある Q7.pdf をください。",
        "Unit Cloudの製品ページに掲載されている「Q7.pdf」の原本を送ってください。",
        "Q7.pdf を Unit Cloud の製品ページからダウンロードしてください。",
    ],
)
def test_explicit_page_and_filename_in_either_order(q):
    target = item()
    sibling = item(asset_id="a2", **binding("Unit Cloud v1.1", "U011-V11"))
    assert page_filename.requested(q)
    result = choose([sibling, target], q)
    assert result["outcome"] == "found"
    assert result["results"] == [target]
    assert result["results"][0] is target
    assert result["resolved_filters"]["product"] == target["product"]


@pytest.mark.parametrize(
    "q",
    [
        "Q7.pdf",
        "Download Q7.pdf",
        "Download docs/Q7.pdf from the Unit Cloud product page.",
        r"Download assets\Q7.pdf from the Unit Cloud product page.",
        "请给我 Unit Cloud 产品页里的 https://example.org/Q7.pdf 原件",
        "Unit Cloud 产品页上 Q7.pdf 的供电电压是多少？",
        "Unit Cloud 产品页里的 Q7.pdf 第 2 页说了什么？",
        "How do I download Q7.pdf from the Unit Cloud product page?",
        "Download Q7.pdf from the user guide for Unit Cloud.",
        "给我历史版 Unit Cloud 产品页上的 Q7.pdf 原件",
        "Unit Cloud の旧バージョンの製品ページにある Q7.pdf をください。",
        "Download Q7.pdf from the previous Unit Cloud product page.",
        "Download Q7.pdf and Q8.pdf from the Unit Cloud product page.",
        "Download Q7.pdf.zip from the Unit Cloud product page.",
        "Download Q7.pdf from Unit Cloud.",
        "给我 Unit Cloud 产品页上的“Q7.pdf》原件",
        "下载 Unit Cloud 产品页中的说明文档",
    ],
)
def test_other_routes_kept(q):
    assert not page_filename.requested(q)
    assert choose([item()], q) is None


@pytest.mark.parametrize(
    "options",
    [
        {"include_history": True},
        {"filters": {"path": "U011/Q7.pdf"}},
        {"filters": {"commit": "d" * 40}},
        {"collections": ["docs-center"]},
    ],
)
def test_structured_route_precedence(options):
    assert choose([item()], **options) is None


@pytest.mark.parametrize(
    "name",
    [
        "Q7 V0.2 (Rev1).PDF",
        "U099_Unit_Cloud_Pro_2026.03.07.pdf",
        "Unit Cloud v1.1 (U011-V11).pdf",
        "Q7数据手册_中文.pdf",
        "Q7 & Q8.pdf",
        "Q7.pdf.pdf",
    ],
)
def test_basename_is_a_complete_literal_not_a_second_product_or_edition(name):
    target = item(name, collection="product-pdfs", kind="document", role="manual")
    assert choose([target], f"给我 Unit Cloud 产品页上的 {name} 原件")["results"] == [target]
    for wrong in ("Q7.pdf", "prefix " + name, "x-" + name, name[:-4] + ".png"):
        assert choose([target], f"给我 Unit Cloud 产品页上的 {wrong} 原件")["outcome"] == "not_found"


def test_real_words_in_titles_and_filenames_are_preserved():
    image = item(
        "下载图.png",
        product="Guide Rail",
        collection="product-images",
        kind="image",
        role="illustration",
        media={"filename": "下载图.webp", "context": "comparison"},
    )
    wrong = dict(image, asset_id="a2", filename="图.png")
    for q in [
        "给我 Guide Rail 产品页上的下载图.png 原件",
        "下载图.png 来自 Guide Rail 产品页，请发给我",
        "Download 下载图.png from the Guide Rail product page.",
    ]:
        assert choose([image, wrong], q)["results"] == [image]
    # The visible Markdown label can have a different extension from the bytes.
    r = choose([image], "请给我 Guide Rail 产品页上的 下载图.webp 原件")
    assert r["outcome"] == "not_found"
    assert image["media"]["context"] == "comparison"


@pytest.mark.parametrize(
    "owner",
    [
        "Cloud",
        "Unit Cloud Pro",
        "Unit Cloud v1.1",
        "Unit Cloud v1.2",
        "Unit Cloud (SKU U099)",
        "U011-X",
    ],
)
def test_owner_and_sku_cannot_be_replaced_by_a_near_match(owner):
    target = item()
    other = item("different.pdf", asset_id="a2", **binding("Unit Cloud v1.1", "U011-V11"))
    res = choose([target, other], f"发我 {owner} 产品页上的 Q7.pdf 原件")
    assert res["outcome"] == "not_found"
    assert not res["results"]


@pytest.mark.parametrize(
    "filters",
    [
        {"sku": "U011-Pro"},
        {"product": "Unit Cloud Pro"},
        {"filename": "Q7-new.pdf"},
        {"version": "v0.31"},
        {"hardware_version": "v0.3"},
        {"asset_id": "A1"},
        {"ext": "png"},
        {"kind": "image"},
        {"role": "manual"},
        {"source": "external"},
        {"subject": "Q7-Pro"},
        {"locale": "en"},
    ],
)
def test_no_silent_override_of_user_filters(filters):
    before = deepcopy(filters)
    target = item(version="V0.3")
    result = choose([target], filters=filters, selection="list")
    assert result["outcome"] == "not_found"
    assert not result["results"]
    assert filters == before
    assert result["resolved_filters"].items() >= filters.items()


@pytest.mark.parametrize(
    "change",
    [
        {"deleted": True},
        {"lifecycle": "superseded"},
        {"is_current": False},
        {"current_revision": 2, "revision": 1},
        {"source": "other"},
        {"evidence_collection": "product-protocols"},
        {"evidence_sha256": None},
        {"evidence_line": None},
        {"sha256": None},
        {"media": {"legacy": True}},
        {"availability": "reference_only"},
        {"availability": "withdrawn"},
    ],
)
def test_current_original_and_product_page_evidence_required(change):
    assert choose([item(**change)])["outcome"] == "not_found"


def test_scope_and_multiple_references_keep_their_identity():
    first = item()
    second = item(
        collection="product-pdfs",
        kind="document",
        role="manual",
        asset_id="a2",
        evidence_line=2,
        media={"context": "protocol_section"},
        review_required=True,
    )
    original = deepcopy(second)
    response = choose([first, second], limit=1)
    assert response["outcome"] == "found" and response["distinct_originals"] == 1
    assert response["results"] == [second, first]  # The caller paginates, after disambiguation.
    assert response["results"][0] is second and second == original
    assert choose([first, second], collections=["product-pdfs"])["results"] == [second]
    assert choose([first], collections=["product-pdfs"])["outcome"] == "not_found"
    assert choose([first], evidence_collections=["product-protocols"])["outcome"] == "not_found"
    assert choose([])["outcome"] == "not_found"


@pytest.mark.parametrize(
    "key", ["sha256", "version", "hardware_version", "locale", "distribution_notice"]
)
def test_same_basename_different_content_or_release_is_never_auto_selected(key):
    rows = [item(), item(asset_id="a2", **{key: "d" * 64})]
    result = choose(rows, limit=1)
    assert result["outcome"] == "ambiguous" and result["clarification"]
    assert result["results"] == rows and "distinct_originals" not in result
    assert choose(rows, filters={"asset_id": "a1"})["results"] == rows[:1]
    assert choose(rows, selection="list")["results"] == rows


@pytest.mark.parametrize("key", ["product_sources", "drawing_sources"])
def test_explicit_shared_references_never_mix_product_and_sku(key):
    host = binding("Base Wind", "A001")
    refs = [host, binding()]
    row = item(**host, related_products=["Unit Cloud"], **{key: refs})
    if key == "drawing_sources":
        row.update(collection="schematics", kind="schematic_pdf", role="base")
    else:
        row.update(product=None, sku=None, evidence_collection=None)
    q = "请给我 Unit Cloud（SKU：U011）产品页上的 Q7.pdf 原件"
    result = choose([row], q)
    assert result["results"] == [row]
    assert result["resolved_filters"]["product"] == "Unit Cloud"
    assert result["resolved_filters"]["sku"].casefold() == "u011"
    assert not choose([row], q, filters={"sku": "A001"})["results"]
    assert not choose([row], filters={"sku": "A001"})["results"]
    assert not choose([dict(row, **{key: refs[:1]})])["results"]
    assert not choose([item(**host, related_products=["Unit Cloud"])])["results"]


def test_combined_sku_is_not_per_board_evidence():
    row = item(sku="U011/U012", media={"grouped": True})
    assert choose([row])["results"] == [row]
    assert not choose([row], filters={"sku": "U011"})["results"]
    assert not choose([row], "给我 U011 产品页上的 Q7.pdf 原件")["results"]
    assert choose([item()], "给我 U011 产品页上的 Q7.pdf 原件")["results"] == [item()]
