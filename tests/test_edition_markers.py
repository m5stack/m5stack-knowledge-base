"""A suffix outside an attested model or a literal file is a real constraint."""

import pytest

from kb import catalog, identity
from tests.test_catalog import record


def view(*names):
    return [
        record(f"board{i}", product=name, sku=f"T0{i}", subject=name) for i, name in enumerate(names)
    ]


@pytest.mark.parametrize(
    "suffix", ["Ⅸ", "Ⅹ", "Ⅲ", "Ⅴ", "Ⅶ", "ミニ", "プラス", "プロ", "ツー", "ライト", "ウルトラ"]
)
@pytest.mark.parametrize("indexed", [True, False])
def test_unrecognized_suffix_cannot_fall_back_to_existing_product(indexed, suffix):
    rows = view("Unit Pond")
    rows[0]["title"] = "Unit Pond " + suffix
    rows = catalog.CatalogView(rows) if indexed else rows
    for q in [
        f"Send me the schematic PDF for Unit Pond {suffix}.",
        f"给我 Unit Pond {suffix} 的原理图 PDF",
        f"Unit Pond {suffix} の board0.pdf",
    ]:
        assert not catalog.select_files(rows, {"q": q})["results"]
        assert not catalog.select_files(rows, {"q": q, "filters": {"sku": "T00"}})["results"]


@pytest.mark.parametrize(
    "title, marker",
    [
        ("Unit Pond2", "Ⅱ"),
        ("Unit Pond2", "ツー"),
        ("Unit Pond-II", "Ⅱ"),
        ("Unit Pond-II", "ツー"),
        ("Unit Pond3", "スリー"),
        ("Unit Pond3", "Ⅲ"),
        ("Unit Pond-Pro", "プロ"),
        ("Unit Pond Plus", "プラス"),
        ("Unit Pond Lite", "ライト"),
    ],
)
@pytest.mark.parametrize("indexed", [True, False])
def test_only_an_attested_sibling_can_resolve_an_edition(indexed, title, marker):
    rows = view("Unit Pond", title)
    rows = catalog.CatalogView(rows) if indexed else rows
    q = f"给我 Unit Pond {marker} 的原理图 PDF"
    assert catalog.names_in_query(rows, q) == [title]
    [row] = catalog.select_files(rows, {"q": q})["results"]
    assert row["product"] == title
    for filters in ({"product": "Unit Pond"}, {"sku": "T00"}, {"filename": "board0.pdf"}):
        assert not catalog.select_files(rows, {"q": q, "filters": filters})["results"]


def test_colliding_siblings_do_not_pick_an_edition_or_part_number():
    q = "Unit Pond Ⅱ 原理图"
    rows = view("Unit Pond", "Unit Pond2", "Unit Pond-II")
    assert not catalog.select_files(rows, {"q": q})["results"]
    rows.append(record("d", product="Unit Pond Ⅱ", sku="Q432", subject="Unit Pond Ⅱ"))
    assert catalog.names_in_query(rows, q) == ["Unit Pond Ⅱ"]
    assert not catalog.select_files(view("Unit Pond", "Pond2"), {"q": q})["results"]
    assert not catalog.select_files(view("Unit Pond3"), {"q": "Unit Pond Ⅲ 原理图"})["results"]


def test_markers_inside_titles_and_literal_names_are_not_edition_requests():
    assert not identity.edition_marker("通信プロトコル一覧とツールチップ、ライトセンサー")
    rows = view("Unit Pond")
    rows[0]["path"] = "board/Unit Pond Ⅷ.pdf"
    for q in ("Unit Pond Ⅷ.pdf", "Unit Pond の Unit Pond Ⅷ.pdf"):
        assert catalog.select_files(rows, {"q": q})["results"] == rows


@pytest.mark.parametrize("suffix", ["Ⅱ", "ツー"])
def test_short_japanese_drawing_requests_keep_product_and_format(suffix):
    from kb import media

    rows = view("Unit Pond", "Unit Pond2")
    drawing = rows[-1]
    preview = drawing | {
        "collection": media.IMAGES,
        "kind": "image",
        "role": "schematic",
        "asset_id": "preview",
        "path": "preview.png",
    }
    extra = preview | {"role": "pinout", "asset_id": "pin"}
    dimension = preview | {"role": "dimension", "asset_id": "size"}
    earlier = dimension | {
        "product": "Unit Pond",
        "sku": "T00",
        "subject": "Unit Pond",
        "asset_id": "size0",
        "path": "base.png",
    }
    all_rows = rows + [preview, extra, dimension, earlier]

    def resolve(q):
        scope, raw = media.files({media.IMAGES, media.PDFS, media.DRAWINGS}, {"q": q}, False)
        rows = media.matching_attachments(
            [r for r in all_rows if r["collection"] in scope], set(scope), q
        )
        return catalog.select_files(rows, raw)

    base = f"Unit Pond {suffix} の"
    result = resolve(base + "回路図")
    assert result["outcome"] == "ambiguous"
    assert {r["asset_id"] for r in result["results"]} == {"preview", drawing["asset_id"]}
    assert resolve(base + "回路図の PDF")["results"] == [drawing]
    assert resolve(base + "寸法図")["results"] == [dimension]
    assert not resolve(base + "外形寸法図 PDF")["results"]
    for q in ["Unit Pond Ⅷ の回路図", "Unit Pond ミニ の寸法図"]:
        assert not resolve(q)["results"]
    assert not media.media_terms("Unit Pond の回路図の読み方は？")


@pytest.mark.parametrize("marker", ["Pro", "Plus", "Lite", "Adv", "SE", "Mini", "Max", "Ultra"])
def test_space_before_a_printed_edition_only_on_an_exact_visible_title(marker):
    rows = view("Unit Pond", f"Unit Pond-{marker}")
    q = f"Unit Pond {marker} 原理图"
    for assets in [rows, catalog.CatalogView(rows)]:
        [match] = catalog.select_files(assets, {"q": q})["results"]
        assert match["product"] == f"Unit Pond-{marker}"
        assert not catalog.select_files(assets, {"q": q, "filters": {"sku": "T00"}})["results"]
        for extra in ("-B", "2", "-v3", "/lite"):
            assert not catalog.select_files(assets, {"q": q.replace(marker, marker + extra)})["results"]
    exact = record("exact", product=f"Unit Pond {marker}", sku="Q56")
    assert catalog.names_in_query(rows + [exact], q) == [exact["product"]]
    assert not catalog.select_files(rows[:1], {"q": q})["results"]


def test_edition_alias_never_rewrites_explicit_product_or_sku_filter():
    rows = view("Unit Pond", "Unit Pond-Pro")
    assert not catalog.filter_assets(rows, {"product": "Unit Pond Pro"})
    assert not catalog.select_files(rows, {"q": "T00 Pro 原理图"})["results"]
