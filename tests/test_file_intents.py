"""Intent parsing on synthetic mixed catalogs, including topic collisions."""

import pytest

from kb import catalog, center_search, media, unified, worker
from tests import test_unified
from tests.test_center_api import item, tool

mixed_site = test_unified.site


def design(name, role="mechanical", **extra):
    return {
        "asset_id": name,
        "path": "Designs/" + name,
        "role": role,
        "kind": "design_source",
        "collection": "shapes",
        "product": "Orchid Driver",
        "sku": "Q711",
        **extra,
    }


@pytest.mark.parametrize("wrap", [list, catalog.CatalogView])
@pytest.mark.parametrize(
    "product, sku, filename, old",
    [
        ("Orchid Driver AC", "Q711-B", "Driver_AC_Shell.stl", "Orchid Driver"),
        ("Unit Viola2", "Q718-B", "Unit_Viola2_Face.stl", "Unit Viola"),
        ("Pocket v2.7", "Q732-V27", "Pocket_v2.7_Button.stl", "Pocket"),
    ],
)
def test_older_model_not_visible_does_not_bind_a_new_design(wrap, product, sku, filename, old):
    # A file-only grant may lack every other edition. The path is not
    # evidence of an exact model, even when the filename is correct.
    path = "Products/" + sku + "_Edition/Structures/" + filename
    rows = wrap(
        [design(filename, path=path, subject=filename[:-4].replace("_", " "), product=product, sku=sku)]
    )

    def ask(q):
        return catalog.select_files(rows, {"q": q})

    base = sku.split("-")[0]
    for label in (old, base):
        for suffix in ("STL", "的结构设计", filename):
            assert not ask(label + " " + suffix)["results"], (label, suffix)
    for q in (filename, path, sku + " STL", product + " STL", sku + " " + filename):
        assert ask(q)["outcome"] == "found", q


@pytest.mark.parametrize("wrap", [list, catalog.CatalogView])
def test_named_mechanical_parts_are_qualified_by_file_stem_and_model(wrap):
    names = [
        "Bottom_Shell",
        "Side_Button",
        "Button",
        "Middle_Frame",
        "Servo_Claw_B_Version_Left_Arm",
        "Servo_Claw_B_Version_Right_Arm",
    ]
    rows = wrap(
        [
            design(
                f"Orchid_{name}.stl",
                path=f"Left_Arm/Orchid_{name}.stl",
                product="Orchid Driver AC",
                sku="Q711-B",
                subject="Bottom Shell",
            )
            for name in names
        ]
    )

    def ask(q):
        return catalog.select_files(rows, {"q": q})

    for q, i in [
        ("Orchid Driver AC 的底壳结构件", 0),
        ("Q711-B 侧键 STL", 1),
        ("Q711-B 的中框结构模型", 3),
        ("Q711-B 夹爪的左臂结构文件", 4),
        ("Q711-B 舵机夹爪右臂 STL", 5),
    ]:
        result = ask(q)
        assert result["outcome"] == "found"
        assert [x["asset_id"] for x in result["results"]] == [f"Orchid_{names[i]}.stl"]
    buttons = ask("Q711-B 按键 STL")
    assert buttons["outcome"] == "ambiguous" and len(buttons["results"]) == 2
    assert len(ask("Q711-B 结构件")["results"]) == len(names)
    for q in (
        "Orchid Driver 底壳 STL",
        "Q711 底壳 STL",
        "Q711-B 加长右臂 STL",
        "Q711-B 左臂右臂 STL",
        "Q711-B 左臂底壳 STL",
        "Q711-B 面壳 STL",
    ):
        assert not ask(q)["results"], q


@pytest.fixture(params=[list, catalog.CatalogView])
def mixed(request):
    rows = [
        design("A.stl"),
        design("B.stl", product="Marigold", sku="Q712"),
        design("C.PcbDoc", "template", subject="Accessory 扩展模块总线"),
        design("D.PcbDoc", "template", subject="Battery"),
        design("E.PcbDoc", "template", subject="Expansion card", lifecycle="deleted"),
    ]
    # Topic names from other authorized collections may be ordinary words.
    for i, subject in enumerate(("CAN", "模块", "Module")):
        rows.append(
            {
                "collection": "papers",
                "asset_id": f"paper-{i}",
                "subject": subject,
                "path": f"{i}.md",
                "kind": "document",
            }
        )
    return request.param(rows)


@pytest.mark.parametrize(
    "q",
    [
        "Can you share the original CAD file for Orchid Driver, please?",
        "Could you please fetch the STL file for Q711?",
        "I need a copy of Q711's 3D model.",
        "I'm looking for Orchid Driver’s STL model.",
        "Is the Orchid Driver STL available for download?",
        "Where can I download the Orchid Driver mechanical model?",
        "Please provide Q711 in STL format.",
        "I would like the Orchid Driver 3D file.",
        "Is it possible to get a 3D model for Q711?",
        "Can you help me locate a mechanical file for Q711?",
        "Where can I access an STL file for Q711?",
        "Q711 3D model?",
    ],
)
def test_english_design_delivery(mixed, q):
    assert unified._file_request(q) and not center_search.intent(q)
    assert unified._pair(q) is None
    result = catalog.select_files(mixed, {"q": q})
    assert result["outcome"] == "found"
    assert [r["asset_id"] for r in result["results"]] == ["A.stl"]


@pytest.mark.parametrize(
    "q",
    [
        "Can you share a STEP file for Orchid Driver?",
        "Can I have the Marigold CAD file for Q711?",
        "I need a Q711 Orchid Driver CAD file for Marigold",
        "Send me the Q711-QX STL",
        "I'd like the Orchid Driver Mini STL",
        "Please provide an STL file for Q711 hardware 8.7",
        "I need a copy of Q711-Q7’s 3D model",
        "Q711 扩展模块 PCB 工程",
        "Q711 主板 PCB 模板",
        "Q711 扩展板 PCB 模板 V8.7",
        "Orchid Driver 主板 PCB 源文件",
        "Can you get Q712's expansion board PCB template?",
        "Where is the Orchid Driver mainboard PCB template?",
        "Orchid Driver expansion module PCB template for Marigold",
        "Orchid Driver expansion module PCB template with QX123 connector",
    ],
)
def test_unavailable_or_conflicting_design_constraints(mixed, q):
    assert catalog.select_files(mixed, {"q": q})["outcome"] == "not_found"


@pytest.mark.parametrize(
    "q",
    [
        "给我 Q711 扩展模块 PCB 模板",
        "Orchid Driver 扩展板 PCB 模板",
        "Can I get an expansion module PCB template for Q711?",
        "Orchid Driver expansion-board PCB template",
    ],
)
def test_only_verified_expansion_templates(mixed, q):
    assert unified._file_request(q)
    result = catalog.select_files(mixed, {"q": q})
    assert result["outcome"] == "found"
    assert [r["asset_id"] for r in result["results"]] == ["C.PcbDoc"]
    assert (
        catalog.select_files(mixed, {"q": q, "filters": {"subject": "Battery"}})["outcome"]
        == "not_found"
    )
    assert catalog.select_files(mixed, {"q": q, "filters": {"sku": "Q712"}})["outcome"] == "not_found"


def test_keep_literal_terms_and_source_constraints(mixed):
    assert catalog.resolve_query(mixed, "CAN") == {"subject": "CAN"}
    assert catalog.resolve_query(mixed, "模块") == {"subject": "模块"}
    assert catalog.resolve_query(mixed, "Designs/A.stl") == {"path": "Designs/A.stl"}
    assert catalog.resolve_query([design("download.stl")], "download.stl") == {
        "filename": "download.stl"
    }
    assert not catalog.design_delivery("Can I convert a CAD file into STL?")
    assert not catalog.design_delivery("I need a guide to install the CAD driver.")
    assert not unified._file_request("How do I open a STEP file?")
    assert unified._file_request("Q711 主板 PCB 模板")
    assert unified._file_request("Marigold mainboard PCB template")
    assert not unified._file_request("How do I use a PCB template?")


@pytest.mark.parametrize(
    "q",
    [
        "如何用相机拍照并保存到卡里？",
        "在屏幕上画一张图片，该用什么函数？",
        "How do I take a picture with the camera?",
        "When saving images on a card, what controls exposure?",
        "How do I flash an OS image?",
        "写真を撮影して、画像を保存するにはどうすればよいですか？",
    ],
)
def test_image_processing_is_instructional(q):
    assert center_search.intent(q)
    assert media.media_terms(q) is None
    assert unified._pair(q) is None
    assert not unified._file_request(q)


@pytest.mark.parametrize(
    "q",
    [
        "UIFlow2 Image.draw_line",
        "UIFlow2 Image.setVisible",
        "UIFlow2 Image.save()",
        "UIFlow2 Image.find_qrcodes 怎么用？",
        "UIFlow2 Image.draw_rectangle() 需要哪些参数？",
        "Image.format()",
    ],
)
def test_class_name_is_not_an_attachment(q):
    assert not unified._file_request(q)
    assert not media.media_terms(q)
    assert not unified._pair(q)


def test_dotted_image_names_keep_real_files_and_combined_requests():
    assert unified._file_request("Image.png")
    assert unified._file_request("UIFlow2 Image.py")
    assert unified._file_request("UIFlow2 Image.m5f2")
    assert unified._pair("UIFlow2 Image.save()，再给我 Q711 原理图") == (
        "UIFlow2 Image.save()",
        "Q711 原理图",
    )


def test_photo_assets_api_and_separate_requests(mixed):
    q = "Can you send me a product photo of Orchid Driver?"
    where, terms, rest, _ = media.media_terms(q)
    assert where == {media.IMAGES} and terms == {"role": "gallery"}
    assert catalog.resolve_query(mixed, rest) == {"product": "Orchid Driver"}
    for q in ("我需要 Orchid 显示器的照片", "Where can I download a photo of the display?"):
        assert unified._file_request(q)
    assert not center_search.intent("UIFlow2 M5.Display.drawPng() 如何加载图片？")
    assert not center_search.intent("How many images can the camera save on the board?")
    assert not center_search.intent("哪些模块可以拍照？")
    assert not center_search.intent("Which devices can capture images?")
    assert unified._pair("如何拍照？给我产品图片") == ("如何拍照", "产品图片")
    assert unified._pair("How do I capture photos? Get the CAD file.") == (
        "How do I capture photos",
        "the CAD file",
    )


def test_both_protocols_route_designs_and_camera_questions(mixed_site, store):
    http = mixed_site
    ask = test_unified.ask
    q = "Can you share the 3D file for Magnolia?"
    files = ask(http, q=q)["files"]
    assert files == tool(http, "find_files", q=q)
    assert [r["path"] for r in files["results"]] == ["Magnolia.step"]
    assert ask(http, q=q, collections=["products-docs"])["files"]["outcome"] == "not_found"
    for q in ("Magnolia 主板 PCB 模板", "Magnolia mainboard PCB template"):
        data = ask(http, q=q)
        assert data["outcome"] == data["files"]["outcome"] == "not_found"
    item(
        store,
        "en/arduino/magnolia/photos.md",
        "# Magnolia Arduino Camera\n\n## Camera\n\nCapture photos with the shutter button.\n",
        related_products=["Magnolia"],
    )
    assert worker.run(store, once=True)["ready"] == 1
    data = ask(http, q="How do I capture photos with the Magnolia Arduino camera?")
    assert not data.get("files") and data["retrieval"]["reason"] == "docs_center"
    assert data["results"][0]["citation"]["path"].endswith("/magnolia/photos.md")
