"""Delivery wording must preserve the requested owner, evidence, and file role."""

import pytest

from kb import catalog, center, media, portal, unified
from kb.app import create_app
from kb.db import transaction
from tests import test_media_sync as fixtures
from tests import test_unified as mixed
from tests.test_lan import HOST, session
from tests.test_unified import ask

site = mixed.site


def test_gallery_and_pinout_originals_use_their_own_source_lines(store, admin, tmp_path, monkeypatch):
    text = fixtures.PHOTO + "## 引脚图\n![Pins](pinout.png)"
    folder = fixtures.bundle(tmp_path, monkeypatch, text)
    fixtures.sync_products(store, folder)
    fixtures.pack(folder, {"board.jpg": fixtures.png(), "pinout.png": fixtures.png(2)})
    fixtures.apply(store, folder)
    rows = {row["role"]: row for row in fixtures.current(store, media.IMAGES)}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{media.PRODUCTS},{media.IMAGES}")
    with session(create_app(store)) as http:
        for question, role, line, data in [
            ("Could you share the product pictures for Point?", "gallery", 3, fixtures.png()),
            ("我需要一张 Point 的实物图，放进展示页面", "gallery", 3, fixtures.png()),
            ("Please send me the pinout picture for Point.", "pinout", 7, fixtures.png(2)),
        ]:
            result = ask(http, q=question)["files"]
            assert result["total"] == 1
            row = result["results"][0]
            assert row["asset_id"] == rows[role]["asset_id"]
            assert row["source_citation"]["line_start"] == line
            assert row["source_citation"]["sha256"] == fixtures.sha(text.encode())
            assert http.get(row["links"]["original"]).content == data
        for restriction in [
            {"collections": [media.PRODUCTS]},
            {"filters": {"role": "pinout"}},
            {"filters": {"sku": "U1"}},
        ]:
            result = ask(http, q="Please send Point product pictures.", **restriction)
            assert not result["files"]["results"]


def image(name="Ambient Quality", *, role="gallery", identifier="asset"):
    return {
        "collection": media.IMAGES,
        "asset_id": identifier,
        "path": f"en/{identifier}.png",
        "kind": "image",
        "role": role,
        "availability": "available",
        "product": name,
        "sku": "E333",
    }


@pytest.mark.parametrize(
    "question",
    [
        "Do you have any pictures of Ambient Quality?",
        "Can I have a product picture for Ambient Quality?",
        "I’d like a copy of the product pictures of Ambient Quality.",
        "Show Ambient Quality's product photos.",
        "Where can I find Ambient Quality product pictures?",
        "我想要 Ambient Quality 的产品图片",
        "我想看看 Ambient Quality 的外观照",
    ],
)
def test_only_requested_product_photos_qualify(question):
    where, query = media.files([media.IMAGES, media.PDFS], {"q": question}, False)
    assert where == [media.IMAGES]
    assert query["filters"] == {"role": "gallery"}
    rows = [
        image(),
        image("Ambient Quality V2", identifier="new"),
        image(role="tutorial", identifier="t"),
    ]
    for assets in (rows, catalog.CatalogView(rows)):
        assert catalog.select_files(assets, query)["results"] == [rows[0]]


@pytest.mark.parametrize(
    ("question", "role"),
    [
        ("Where is the dimension picture for Azalea?", "dimension"),
        ("Can I get a schematic picture of Azalea?", "schematic"),
        ("I would like the pinout pictures of Azalea.", "pinout"),
    ],
)
def test_explicit_drawing_is_never_a_gallery_or_a_pdf(question, role):
    allowed, criteria, _, _ = media.media_terms(question)
    assert allowed == {media.IMAGES} and criteria == {"role": role}


@pytest.mark.parametrize(
    "question",
    [
        "Can this sensor take pictures?",
        "Where are pictures saved on Azalea?",
        "Where can I find pictures taken by the camera?",
        "How do I display product pictures on Azalea?",
        "How many product pictures fit on a display?",
        "What picture resolution can I get?",
        "UIFlow2 camera.picture()",
        "picture.png",
    ],
)
def test_camera_operations_and_literals_are_not_product_photos(question):
    assert not media.media_terms(question)


@pytest.mark.parametrize(
    ("label", "owner"),
    [("Azalea S", "Azalea"), ("Azalea Pro", "Azalea"), ("Azalea", "Azalea Pro")],
)
def test_a_caption_does_not_prove_an_undeclared_model(label, owner):
    raw = {"q": f"Could you send the product pictures of {label}?"}
    _, query = media.files([media.IMAGES], raw, False)
    row = image(owner) | {"title": f"{owner} product photos, studio edition"}
    assert not catalog.select_files([row], query)["results"]


@pytest.mark.parametrize("suffix", ["S", "Pro", "Max"])
def test_an_accessory_named_in_the_caption_does_not_establish_an_edition(suffix):
    label = f"Azalea {suffix}"
    mention = {"title": f"Azalea shown with an {label} accessory"}
    _, q = media.files([media.IMAGES], {"q": f"Give me {label} product pictures."}, False)
    assert not catalog.select_files([image("Azalea") | mention], q)["results"]
    request = {"q": f"给我 {label} 的 PCB 模板"}
    assert not catalog.select_files([template() | mention], request)["results"]


@pytest.mark.parametrize("label", ["Azalea", "Azalea S", "Azalea Pro"])
def test_gallery_uses_exact_authorized_edition(label):
    raw = {"q": f"Could you send the product pictures of {label}?"}
    _, query = media.files([media.IMAGES], raw, False)
    rows = [image(name, identifier=name) for name in ["Azalea", "Azalea S", "Azalea Pro"]]
    result = catalog.select_files(rows, query)
    assert [r["product"] for r in result["results"]] == [label]


def template(name="Azalea", sku="K978"):
    return {
        "collection": "design-sources",
        "asset_id": "board-" + name,
        "kind": "design_source",
        "role": "template",
        "sku": sku,
        "product": name,
        "subject": name + " 扩展模块",
        "path": f"{name}/expansion.PcbDoc",
        "availability": "available",
    }


@pytest.mark.parametrize(
    "question",
    [
        "我想要 Azalea 扩展模块 PCB 模板",
        "我需要一份 K978 的 PCB 模板",
        "我想找 Azalea 扩展板 PCB 模板",
        "能否提供 Azalea 扩展板 PCB 模板？",
        "请问能否给我一份 Azalea 的扩展模块 PCB 模板？",
        "Could you send the expansion board PCB template for Azalea?",
        "I would like a copy of the PCB template for Azalea.",
    ],
)
def test_templates_do_not_escape_authorized_design_scope(question):
    assert unified._file_request(question)
    requested = template()
    other = template("Azalea Pro", "K987")
    for assets in ([requested, other], catalog.CatalogView([requested, other])):
        assert catalog.select_files(assets, {"q": question})["results"] == [requested]
        assert not catalog.select_files(assets, {"q": question, "filters": {"sku": "K987"}})["results"]
    assert not catalog.select_files([other], {"q": question})["results"]


@pytest.mark.parametrize(
    "question",
    [
        "我想要 Azalea 主板 PCB 模板",
        "我想要 Azalea 主机 PCB 工程",
        "我想要 Azalea 扩展模块 PCB 模板 v999",
        "我需要 Azalea Pro 扩展模块 PCB 模板",
        "给我 K987 的 PCB 模板",
        "Can you share the PCB template for Azalea S?",
        "I would like the Azalea expansion template for revision 999.",
    ],
)
def test_no_template_when_board_or_revision_is_wrong(question):
    assert not catalog.select_files([template()], {"q": question})["results"]


def test_compatible_template_requires_the_explicit_relationship():
    q = "我想要 Azalea 扩展模块 PCB 模板"
    shared = template("Azalea Pro", "K987") | {"related_products": ["Azalea"]}
    unrelated = template("Azalea Plus", "K988")
    for rows in ([shared, unrelated], catalog.CatalogView([shared, unrelated])):
        assert catalog.select_files(rows, {"q": q})["results"] == [shared]
        assert not catalog.select_files(rows, {"q": q, "filters": {"sku": "K988"}})["results"]


@pytest.mark.parametrize(
    ("question", "role", "ext"),
    [
        ("我需要 Azalea 的主板原理图 PDF", "mainboard", "pdf"),
        ("我想找 Azalea 的结构文件", "mechanical", "stl"),
        ("我想要 Azalea 的 STL 模型", "mechanical", "stl"),
        ("能否提供 Azalea 的 3D 模型？", "mechanical", "stl"),
    ],
)
def test_design_targets_include_the_requested_file_format(question, role, ext):
    drawing = {
        **template(),
        "asset_id": role,
        "path": f"boards/Azalea.{ext}",
        "role": role,
        "subject": "Azalea",
    }
    if role == "mainboard":
        drawing.update(kind="schematic_pdf", collection=media.DRAWINGS)
    assert unified._file_request(question)
    assert catalog.select_files([template(), drawing], {"q": question})["results"] == [drawing]
    if role == "mechanical":
        assert not catalog.select_files([drawing], {"q": "我想要 Azalea 的 STEP 模型"})["results"]


def test_delivery_language_is_not_a_question_about_a_manual():
    where, terms, q, _ = media.media_terms("请问能否提供 Azalea 的用户手册 PDF？")
    assert where == {media.PDFS} and terms == {"role": "manual"} and "Azalea" in q
    assert not media.media_terms("Azalea 的用户手册能否解释这个故障？")


@pytest.mark.parametrize("name", ["Unit Key", "Module LLM", "AI Station"])
def test_model_terms_require_one_matching_authorized_shape(name):
    q = f"能否提供 {name} 的 3D 模型？"
    shape = {
        **template(name),
        "path": "drawings/enclosure.stl",
        "role": "mechanical",
        "subject": name,
        "hardware_version": "v2",
    }
    rows = catalog.CatalogView([shape])
    assert catalog.shape_request(q) and catalog.available_shape(rows, q, {}, False)
    assert not catalog.available_shape(rows, q, {"hardware_version": "v3"}, False)
    assert not catalog.available_shape(rows, q.replace("3D", "STEP"), {}, False)
    assert not catalog.available_shape(rows, q.replace(name, name + " Pro"), {}, False)
    assert not catalog.available_shape([shape | {"availability": "unavailable"}], q, {}, False)
    assert not catalog.available_shape([shape | {"deleted": True}], q, {}, False)
    assert not catalog.available_shape([template(name)], q, {}, False)
    assert not catalog.shape_request(f"How do I configure the {name} model?")


def test_shape_and_service_overlap_respects_lookup_type_and_scope(site, monkeypatch):
    monkeypatch.setattr(portal, "preferred", lambda *args, **kwargs: True)
    q = "我需要 Magnolia 的 3D 模型"
    files = ask(site, q=q)["files"]
    assert [r["path"] for r in files["results"]] == ["Magnolia.step"]
    for restrictions in [
        {"collections": [center.INTERNAL, media.PRODUCTS]},
        {"filters": {"source": center.INTERNAL}},
        {"filters": {"filename": "安装 1.md"}},
    ]:
        rows = ask(site, q=q, mode="files", **restrictions)["files"]["results"]
        assert all(r["collection"] != "shapes" for r in rows)

    def forbidden(*args, **kwargs):
        pytest.fail("An ordinary staff guide lookup consulted the physical file catalog")

    monkeypatch.setattr(catalog, "available_shape", forbidden)
    answer = ask(site, q="我应该如何在网页上查看 Magnolia 的 3D 模型？")
    assert answer["retrieval"]["reason"] == "internal_docs"
    assert "files" not in answer
    mixed.tool(site, "find_files", q="Orbit 安装教程")


@pytest.mark.parametrize(
    "question",
    [
        "我需要 Azalea PCB 模板的尺寸",
        "我需要 Azalea PCB 模板吗？",
        "我需要 Azalea PCB 模板的引脚定义",
        "Azalea 的 PCB 模板怎么用？",
        "I need help converting a PCB template. How do I use it?",
    ],
)
def test_design_questions_stay_in_text_search(question):
    assert not unified._file_request(question)


def test_original_page_order_survives_name_sorting_and_filtering(store, admin, tmp_path, monkeypatch):
    text = fixtures.PHOTO.replace("![Face](board.jpg)", "![Face](z.jpg)\n![Back](a.jpg)")
    folder = fixtures.bundle(tmp_path, monkeypatch, text)
    fixtures.sync_products(store, folder)
    fixtures.pack(folder, {"z.jpg": fixtures.png(), "a.jpg": fixtures.png(2)})
    fixtures.apply(store, folder)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    with store.connect() as db, transaction(db):
        db.execute("INSERT OR IGNORE INTO collections VALUES(?, 'sync', 1)", (center.LANGUAGES,))
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{media.PRODUCTS},{media.IMAGES},{center.LANGUAGES}")
    with session(create_app(store)) as http:
        for q in ["想要 Point 产品相册的第二张图。", "Show me the second photo in the Point album."]:
            answer = ask(http, q=q)
            (row,) = answer["files"]["results"]
            assert row["source_citation"]["line_start"] == 4
            assert http.get(row["links"]["original"]).content == fixtures.png(2)
            for settings in [{"sku": "U2"}, {"filename": "z.png"}, {"ext": "gif"}]:
                assert not ask(http, q=q, filters=settings)["files"]["results"]
        first = "给我 Point 的第1张产品图"
        second = row
        for options in [
            {},
            {"include_history": True},
            {"collections": [media.IMAGES, center.LANGUAGES]},
            {"include_history": True, "collections": [media.IMAGES, center.LANGUAGES]},
        ]:
            [original] = ask(http, q=first, **options)["files"]["results"]
            assert original["source_citation"]["line_start"] == 3
            assert http.get(original["links"]["original"]).content == fixtures.png()
            for filters in [
                {"filename": second["filename"]},
                {"asset_id": second["asset_id"]},
                {"ext": "gif"},
            ]:
                assert not ask(http, q=first, filters=filters, **options)["files"]["results"]
            for q in [
                "求 Point 产品相册的第三张图",
                "给我 Point Plus 产品相册第一张图",
                "给我 Point 的第1张第2张产品图",
            ]:
                assert not ask(http, q=q, **options).get("files", {}).get("results")
        [scoped] = ask(http, q=first, evidence_collections=[media.IMAGES])["files"]["results"]
        assert scoped["asset_id"] == original["asset_id"]
        assert not {
            "source_citation",
            "source_citations",
            "source_references",
            "evidence_collection",
            "evidence_path",
            "evidence_line",
        } & set(scoped)
        [full] = ask(http, q=first, evidence_collections=[media.PRODUCTS])["files"]["results"]
        assert full["source_citation"] == original["source_citation"]
