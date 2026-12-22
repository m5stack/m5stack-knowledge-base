"""Natural picture requests over synthetic, explicitly authorized catalogs."""

from copy import deepcopy

import pytest

from kb import catalog, media, picture_requests
from kb.files import FileQuery


def image(
    line,
    role="gallery",
    name=None,
    *,
    product="Aster-Deck",
    sku="Z987",
    caption="",
    context=None,
    **changes,
):
    filename = name or f"photo{line}.png"
    info = {"role": role, "label": filename}
    if caption:
        info["reviewed_caption"] = caption
    if context:
        info["context"] = context
    ext = filename.rsplit(".", 1)[1]
    return {
        "collection": media.IMAGES,
        "source": "product-media",
        "kind": "image",
        "asset_id": f"{sku}-{line}-{filename}",
        "availability": "available",
        "product": product,
        "sku": sku,
        "role": role,
        "media": info,
        "path": f"{sku}/{role}/{filename}",
        "filename": filename,
        "ext": ext,
        "mime": f"image/{ext}",
        "evidence_path": f"{product}.md",
        "evidence_line": line,
        "evidence_sha256": "1" * 64,
    } | changes


def select(q, rows, *, drawings=(), **options):
    return picture_requests.select(
        catalog.CatalogView(rows), FileQuery(q=q, **options), drawings=drawings
    )


def only(q, rows, target, **options):
    answer = select(q, rows, **options)
    assert answer["outcome"] == "found"
    (row,) = answer["results"]
    assert row is target
    return answer


@pytest.mark.parametrize(
    "q",
    [
        "能帮我拿 Aster Deck 产品相册里第二张照片吗？",
        "Z987 相册里的第 2 张原图",
        "Can you send the second image in the Aster-Deck gallery?",
        "Aster-Deck のアルバムの２枚目の写真をください。",
    ],
)
def test_gallery_ordinals_follow_the_source_before_pagination(q):
    first, second = image(5, name="z.png"), image(6, name="a.png")
    other = image(3, sku="Z987-P", product="Aster-Deck Pro")
    rows = [second, image(1, "tutorial"), other, first, image(9)]
    before = deepcopy(rows)
    answer = only(q, rows, second, limit=1)
    assert answer["resolved_filters"]["role"] == "gallery"
    assert rows == before


def test_filters_do_not_renumber_the_album_or_expand_the_authorized_view():
    first, second = image(6), image(7, name="rear.webp")
    rows = [second, first]
    q = "Aster-Deck 产品相册第一张图"
    assert (
        only(q, rows, first, filters={"sku": "Z987", "ext": ".PNG"})["resolved_filters"]["ext"] == "png"
    )
    for filters in [
        {"product": "Aster-Deck Pro"},
        {"sku": "Z987-A"},
        {"role": "manual"},
        {"kind": "document"},
        {"asset_id": second["asset_id"]},
        {"ext": "webp"},
        {"filename": "rear.webp"},
        {"path": second["path"]},
        {"hardware_version": "1.1"},
        {"version": "v4"},
    ]:
        assert select(q, rows, filters=filters)["outcome"] == "not_found"
    assert select(q + " WebP", rows)["outcome"] == "not_found"
    assert select(q, rows, collections=[media.PDFS])["outcome"] == "not_found"
    with pytest.raises(ValueError, match="unsupported file filter"):
        select(q, rows, filters={"unrecognized": "value"})


def test_visibility_provenance_and_scope_are_not_recovered_from_other_documents():
    q = "Orchid 的相册第一张"
    item = image(10)
    for fields in [
        {"deleted": True},
        {"current_revision": 3, "revision": 2},
        {"collection": media.PDFS},
        {"lifecycle": "superseded"},
        {"source": "custom"},
        {"availability": "missing"},
    ]:
        shadow = image(8, aliases=["Orchid"], **fields)
        assert select(q, [item, shadow])["outcome"] == "not_found"
    assert select("Z987 相册第一张", [item | {"sku": None}])["outcome"] == "not_found"
    assert select("Aster-Deck 相册第二张", [item])["outcome"] == "not_found"
    assert select("相册第一张", [item])["outcome"] == "not_found"
    only("相册第一张", [item], item, filters={"sku": "Z987"})


def test_an_ordinal_requires_a_unique_source_line_and_original_page():
    for q in ("第零张", "第10张", "第1张和第2张", "2th photo"):
        assert select("Z987 相册 " + q, [image(5), image(6)])["outcome"] == "not_found"
    duplicate_line = [image(10), image(10, name="other.png")]
    two_pages = [image(3), image(9, evidence_path="different.md")]
    for rows in (duplicate_line, two_pages):
        answer = select("Z987 相册第一张", rows, limit=1)
        assert answer["outcome"] == "ambiguous" and len(answer["results"]) == 2
        assert answer["clarification"]
    assert select("Z987 相册第一张", [image(5), image(None)])["outcome"] == "not_found"


def test_listing_order_is_stable_and_shared_skus_still_need_page_review():
    rows = [image(i) for i in range(16, 3, -1)]
    assert select("列出 Z987 相册中的原图", rows)["results"] == rows[::-1]
    assert select("Z987 相册", rows, selection="one")["outcome"] == "ambiguous"
    only("Z987 相册第十二张", rows, rows[1])
    only("Z987 相册最后一张", rows, rows[0])
    shared = image(3, sku="Z987/Z987-B", media={"grouped": True})
    assert select("Z987-B 相册第一张", [shared]) is None
    assert select("Aster-Deck 相册第一张", [shared], filters={"sku": "Z987"})["outcome"] == "not_found"
    package = image(7, media={"language_proof": {"purpose": "packaging_reference"}})
    assert select("列出 Z987 相册中的原图", [package, *rows]) is None
    only("Z987 相册第一张", [package, *rows], rows[-1])


@pytest.mark.parametrize(
    "model",
    [
        "Aster",
        "Aster-Deck S",
        "Aster-Deck ＰＲＯ",
        "Aster-Deck v1.2",
        "Aster-Deck‐Max",
        "Aster-Deck++",
        "Aster-Deck 2",
        "Aster-Deck Z987-X",
        "Z987-X",
        "Z987.1",
        "Z987-Z987",
        "Z987 和 Z988",
        "Z987 Aster-Deck Pro",
    ],
)
def test_variants_and_contradictory_codes_do_not_inherit_an_album(model):
    base = image(5, title=f"also fits {model}", caption=f"{model} 产品照片")
    other = image(6, product="Aster-Deck Pro", sku="Z988")
    rows = [base, other] if model in ("Z987 和 Z988", "Z987 Aster-Deck Pro") else [base]
    assert select(f"{model} 产品相册第一张", rows)["outcome"] == "not_found"


def test_explicit_identity_takes_precedence_over_nearby_products_and_aliases():
    a = image(4, aliases=["Petal"])
    b = image(3, product="Aster-Deck v2.0", sku="Z987-V2", aliases=["Petal"])
    only("Ａｓｔｅｒ－Ｄｅｃｋ v2.0 相册第一张", [a, b], b)
    only("Z987-V2 相册第一张", [a, b], b)
    assert select("Petal 相册第一张", [a, b])["outcome"] == "ambiguous"
    only("Petal 相册第一张", [a, b], a, filters={"sku": "Z987"})
    assert select("Z987 相册第一张", [a, b], filters={"sku": "Z987-V2"})["outcome"] == "not_found"


def test_manual_uses_only_illustrated_pages_in_source_order():
    manual = [image(line, "manual", context="illustrated_manual") for line in (33, 40)]
    other = [image(2), image(11, "manual", context="protocol_section"), image(12, "manual")]
    rows = other + manual[::-1]
    only("请发我 Aster-Deck 使用说明书中的第二张图", rows, manual[-1])
    only("First figure from the Aster-Deck user manual", rows, manual[0])
    assert select("Aster-Deck 手册图片", rows)["outcome"] == "ambiguous"
    assert not select("Z987 手册第一张图", other)["results"]
    assert not select("Z987 手册第三张图", rows)["results"]


def test_animated_action_and_button_both_bind_to_reviewed_image():
    first = image(60, "illustration", "flow.gif", caption="长按 AUX 按键进入下载模式")
    second = image(65, "illustration", "flow2.gif", caption="按 AUX2 按键进入下载模式")
    static = image(20, "illustration", caption=first["media"]["reviewed_caption"])
    weak = image(30, "illustration", "aux_download_mode.gif", title="长按 AUX 按键进入下载模式")
    rows = [second, static, weak, first]
    only("给我 Aster-Deck 长按 AUX 进下载模式的动图", rows, first)
    assert select("Can I get the Aster-Deck download mode GIF?", rows)["outcome"] == "ambiguous"
    for wrong in [
        [weak],
        [static],
        [second],
        [first | {"mime": "image/png"}],
        [image(15, "illustration", "wrong.gif", caption="按 AUX 按键进入下载模式")],
    ]:
        assert not select("Aster-Deck 长按 AUX 进下载模式的动图", wrong)["results"]


def test_one_animation_is_not_evidence_of_multiple_actions():
    start = image(30, "illustration", "on.gif", caption="开机操作")
    end = image(31, "illustration", "off.gif", caption="关机说明")
    both = image(34, "illustration", "both.gif", caption="开机、关机和复位")
    assert select("Z987 开关机动画", [start, end])["outcome"] == "not_found"
    only("Z987 开关机动画", [start, end, both], both)
    only("Show the Z987 power off GIF", [start, end], end)
    assert not select("Z987 组装动图", [both])["results"]


def test_controller_installation_and_axis_orientation_are_not_interchangeable():
    cpu = image(31, "illustration", "build.gif", caption="安装 Nova 系列主控")
    other = image(32, "illustration", "another.gif", caption="安装 NovaX 主控")
    axis = image(39, "illustration", caption="IMU 三轴方向")
    blade = image(25, "illustration", caption="旋翼安装方向")
    only("Nova 主机怎么装进 Aster-Deck，想看安装动画。", [cpu, other], cpu)
    assert not select("Z987 的 Nova 主控安装动图", [other])["results"]
    only("Aster-Deck IMU 三轴方向示意图", [axis, blade], axis)
    assert not select("Aster-Deck 的 IMU 三轴方向图", [blade])["results"]


def test_specific_wiring_requires_wiring_proof_and_the_exact_signal():
    high = image(30, "diagram", caption="高电平信号输入传感器接线方式")
    low = image(31, "diagram", caption="低电平信号输入传感器接线方式")
    topology = image(32, "diagram", caption="模块内部拓扑")
    only("Z987 高电平接线示意图", [low, high, topology], high)
    only("Z987 低电平传感器接线图", [low, high, topology], low)
    assert not select("Z987 接线图", [topology])["results"]
    assert not select("Z987 低电平接线图", [high])["results"]
    addon = image(
        44, "diagram", product="Oriole NC", sku="B451", caption="Oriole 与 Oriole NC 的连接图"
    )
    bare = image(55, "diagram", product="Oriole", sku="B450", caption="连接示意图")
    only("Oriole 搭配 NC 扩展板的连接示意图", [bare, addon], addon)
    assert not select("Oriole 搭配 RS 扩展板的连接示意图", [bare, addon])["results"]


def test_pinout_can_only_serve_a_component_when_it_is_explicitly_covered():
    main = image(51, "pinout")
    switch = image(52, "pinout", caption="DIP Switch 开关的引脚分布")
    only("请给我一张 Aster-Deck 的 PinMap", [main], main)
    only("Aster Deck のピン配置図をください。", [main], main)
    only("Z987 的 DIP 开关引脚图，能给我吗？", [main, switch], switch)
    assert not select("想找 Z987 的 DIP 开关引脚示意图", [main])["results"]
    assert not select("Z987 底板管脚映射图，发张图吧", [main, switch])["results"]


def test_accessory_identity_and_parts_overview_require_independent_evidence():
    parent = image(8, "illustration", product="Birch", caption="旋翼安装方向")
    kit = image(5, "illustration", product="Birch Accessory Kit", sku="Z456", caption="旋翼安装方向")
    only("Birch 配件套装的旋翼安装方向图", [parent, kit], kit)
    assert not select("Birch 配件包的旋翼安装方向图", [parent])["results"]
    fields = {"product": "Birch Fold Stand", "sku": "Z457", "caption": "机械装配步骤"}
    all_parts = image(12, "illustration", "frame_all_parts.png", **fields)
    assembly = image(9, "illustration", "assembly-01.png", **fields)
    only("Fold Stand 这套支架，求 Birch 的零件一览图。", [parent, all_parts, assembly], all_parts)
    assert not select("Birch Fold Stand 零件总览图", [assembly])["results"]
    assert not select("Birch Fold Stand 零件总览图", [all_parts | {"media": {}}])["results"]


@pytest.mark.parametrize(
    "q",
    [
        "Aster-Deck 支持 GIF 动画吗？",
        "怎么用 Aster-Deck 显示图片？",
        "GIF 播放速度能调吗？",
        "Aster-Deck 的 PinMap",
        "给我 Aster-Deck 的 PinMap",
        "Aster-Deck 引脚图",
        "Aster-Deck 的 PinMap 里 SDA 对应哪一脚？",
        "引脚图中 UART 电压是多少？",
        "参考这张接线图怎么连接？",
        "Aster-Deck 连接图在哪一页？",
        "根据引脚图，SDA 接哪里？",
        "Aster-Deck 用户手册",
        "Aster-Deck 说明书里的电流参数",
        "Aster-Deck 用户手册 PDF 的图",
        "原理图 PNG",
        "外壳尺寸图",
        "Aster-Deck 产品相册包装照",
        "Aster-Deck 新旧版对比图",
        "UIFlow2 相册中的相机照片",
        "知识库如何下载相册原图",
        "显示屏上如何播放 GIF？",
        "GIF の使い方",
        "どのピンを使うか教えてください",
        "Get manual.png",
        "download_mode.gif",
        "Can this sensor take pictures?",
        "What is the pinout?",
        "Does this board support GIF?",
        "Show me how to display a GIF",
        "Where can I find pictures taken by the camera?",
        "How do I put this board into download mode?",
        "How many pictures are in the gallery?",
    ],
)
def test_ordinary_questions_other_delivery_routes_and_filenames_are_untouched(q):
    assert not picture_requests.requested(q)
    assert select(q, [image(5)]) is None


@pytest.mark.parametrize("model", ["Module Display", "Arduino Violet", "Display 2.1"])
def test_a_visible_product_name_can_contain_a_programming_term(model):
    original = image(15, product=model)
    only(f"{model} 相册第一张原图", [original], original)


def test_destination_is_not_an_attachment_owner_or_source_role():
    item = image(2, name="outside.webp")
    manual = image(6, "manual", context="illustrated_manual")
    only("Z987 产品照片 WebP，放进产品手册", [manual, item], item)


def test_an_illustration_subject_requires_an_exact_reviewed_caption():
    plant = image(8, "illustration", caption="传动机构示意图")
    unknown = image(10, "illustration", title="传动机构示意图")
    other = image(12, "illustration", caption="电机驱动框图")
    only("发我 Z987 的传动机构示意图", [unknown, other, plant], plant)
    assert not select("Z987 传动机构示意图", [unknown, other])["results"]


@pytest.mark.parametrize(
    "q",
    [
        "照片存在哪个文件夹？",
        "怎么安装图像库",
        "Arduino 里怎么播放动画？",
        "Display the GIF on this board",
        "Can I display a product photo on this board?",
        "设备的引脚图标是什么意思？",
        "这份用户手册里图像传感器有哪些配置？",
    ],
)
def test_the_picture_is_not_an_input_to_a_procedure(q):
    assert not picture_requests.requested(q)


@pytest.mark.parametrize("condition", ["CAN", "I", "A", "IN", "ON", "ANY"])
def test_english_filler_words_are_not_silently_removed_after_an_owner(condition):
    plain = image(5, "diagram", caption="设备的连接示意图")
    q = f"Aster-Deck {condition} 接线图"
    assert not select(q, [plain])["results"]
    if condition == "CAN":
        bus = image(8, "diagram", caption="CAN 总线连接示意图")
        only(q, [plain, bus], bus)


def test_an_sku_prefix_and_article_do_not_change_the_owner():
    item = image(22)
    only("求 SKU: Z987 的相册第一张图", [item], item)
    only("Could you give me a product picture of Aster-Deck?", [item], item)


def test_a_file_filter_cannot_resolve_an_unordered_pair_on_the_same_line():
    rows = [image(5), image(5, name="blue.png")]
    answer = select("Aster-Deck 产品首图", rows, filters={"filename": "blue.png"})
    assert answer["results"] == [rows[1]]
    assert answer["outcome"] == "ambiguous"


@pytest.mark.parametrize(
    "ask",
    [
        "Please share product photo number 2 for Aurora Display 3.",
        "Could you send photo No. 2 of Aurora Display 3?",
        "Aurora Display 3 product image #2",
        "Can I get product picture 2 of Aurora Display 3?",
        "Aurora Display 3 の製品写真を２枚目だけダウンロードしたいです。",
        "Aurora Display 3 の製品画像の二枚目を見せてください。",
        "Aurora Display 3 のギャラリーで 2 番目の写真を送ってください。",
        "Aurora Display 3 の写真、２枚目をお願いします。",
    ],
)
def test_numbered_photo_is_not_a_model_suffix_or_an_instruction_to_a_screen(ask):
    owner = "Aurora Display 3"
    first = image(9, product=owner, name="two.webp")
    second = image(13, product=owner, name="one.png")
    sibling = image(1, product="Aurora Display", sku="Z987-B")
    only(ask, [sibling, second, first], second, filters={"sku": "Z987"})


def test_japanese_product_images_belong_to_the_whole_exact_album():
    a, b = image(4), image(7)
    other = image(1, sku="Z987-V2", product="Aster-Deck v2")
    rows = [other, b, image(2, "illustration"), a]
    answer = select("Aster-Deck の製品画像が欲しいです。", rows)
    assert answer["outcome"] == "found" and answer["results"] == [a, b]
    only("Aster-Deck v2 の製品の写真を見たいです。", rows, other)
    assert not select("Aster-Deck v2.1 の製品写真をください。", rows)["results"]


@pytest.mark.parametrize(
    "ask",
    [
        "Aster-Deck の製品写真を２枚目だけ、PNG の原本でください。",
        "Send the product photo #2 of Aster-Deck in original PNG format only.",
        "Aster-Deck 相册第二张图片，只接受 PNG 原图。",
    ],
)
def test_spoken_format_cannot_pick_the_next_photo(ask):
    first, second, third = image(4), image(7, name="other.webp"), image(9)
    rows = [first, second, third]
    assert not select(ask, rows)["results"]
    only(ask.replace("PNG", "WebP"), rows, second)
    assert not select(ask.replace("PNG", "WebP"), rows, filters={"ext": "png"})["results"]


@pytest.mark.parametrize(
    "phrase,role",
    [
        ("の回路図の画像を送ってください。", "schematic"),
        ("の外形寸法図の画像が欲しいです。", "dimension"),
        ("の寸法図を画像でお願いします。", "dimension"),
        ("のピン配置図を見せてください。", "pinout"),
        ("的尺寸图图片，只要原图。", "dimension"),
        ("的电路图的原图", "schematic"),
        ("schematic picture", "schematic"),
        ("dimension drawing image", "dimension"),
    ],
)
def test_explicit_drawing_needs_its_own_picture_role(phrase, role):
    q = "Aster-Deck " + phrase
    target = image(10, role)
    others = [image(5, r) for r in ("gallery", "pinout", "dimension", "schematic") if r != role]
    others += [
        image(11, role, collection=media.PDFS),
        image(12, role, product="Aster-Deck Pro", sku="Z999"),
    ]
    only(q, others + [target], target)
    assert select(q, others)["outcome"] == "not_found"
    assert select(q, [target], filters={"role": "gallery"})["outcome"] == "not_found"


@pytest.mark.parametrize(
    "q",
    [
        "Aster-Deck の製品写真の解像度は？",
        "Aster-Deck の製品画像を画面に表示したいです。",
        "製品写真をダウンロードする方法を教えてください。",
        "Aster-Deck の製品画像を作成してください。",
        "Aster-Deck の製品画像の形式は何ですか？",
        "Aster-Deck の回路図をください。",
        "Aster-Deck の寸法図の PDF",
        "Aster-Deck 手册里的尺寸图在哪一页？",
        "Aster-Deck 的尺寸图和原理图 PDF",
        "What format is the second photo in the Aster-Deck gallery?",
    ],
)
def test_other_document_routes_and_image_questions_are_not_reinterpreted(q):
    assert not picture_requests.requested(q)


@pytest.mark.parametrize(
    "phrase",
    [
        "photo number 0",
        "photo #3",
        "photo 2.1",
        "photo 1+",
        "photo No. 2 and the first photo",
        "photo #2 of the adapter",
        "の製品写真を1枚目と2枚目だけください。",
        "の製品写真を第３枚目だけください。",
        "の底板の寸法図の画像をください。",
        "の追加基板の回路図の画像をください。",
    ],
)
def test_conflicting_position_or_component_is_not_ignored(phrase):
    q = "Aster-Deck product " + phrase if phrase.isascii() else "Aster-Deck " + phrase
    rows = [image(3), image(4), image(10, "dimension"), image(15, "schematic")]
    assert select(q, rows)["outcome"] == "not_found"


@pytest.mark.parametrize(
    "field,a,b",
    [
        ("version", "1.0", "v2.0"),
        ("hardware_version", "v1.0", "2.0"),
        ("commit", "1" * 40, "2" * 40),
    ],
)
def test_each_release_has_its_own_sequence_even_on_an_identical_page(field, a, b):
    def entry(line, edition):
        return image(line, **{field: edition})

    old = [entry(10, a), entry(12, a)]
    new = [entry(11, b), entry(14, b)]
    rows = old + new
    q = "Z987 相册第二张"
    result = select(q, rows, include_history=True)
    assert result["outcome"] == "ambiguous"
    assert result["results"] == [old[1], new[1]]
    for pair, edition in ((old, a), (new, b)):
        first, second = pair
        only(q, rows, second, filters={field: edition}, include_history=True)
        only(q, rows, second, filters={"asset_id": second["asset_id"]})
        only("相册第二张", rows, second, filters={"path": second["path"]})
        for key in ("filename", "asset_id", "path"):
            assert not select(q, rows, include_history=True, filters={key: first[key]})["results"]
    assert not select(q, rows, filters={field: a, "asset_id": new[1]["asset_id"]})["results"]


def test_a_release_pin_never_revives_a_withdrawn_revision_or_the_wrong_owner():
    retired = [image(n, version="1", lifecycle="superseded") for n in (3, 7)]
    head = [image(n, version="2") for n in (6, 10)]
    rows = retired + head
    q = "Aster-Deck 相册第二张"
    only(q, rows, head[1])
    only(q, rows, retired[1], filters={"version": "v1"})
    only(q, rows, retired[1], filters={"asset_id": retired[1]["asset_id"]})
    for bad in [
        image(11, product="Aster-Deck SE", sku="Z987-SE"),
        image(11, deleted=True),
        image(11, revision=2, current_revision=3),
        image(11, collection="product-languages"),
    ]:
        answer = select(
            q,
            [*rows, bad],
            filters={"asset_id": bad["asset_id"]},
            collections=[media.IMAGES, "product-languages"],
            include_history=True,
        )
        assert not answer["results"]


def test_sku_scope_precedes_numbering_and_one_pinned_row_cannot_break_a_tie():
    first, second = image(10), image(12)
    other = image(11, sku="Z987-C")
    rows = [second, other, first]
    q = "Aster-Deck の製品写真の２枚目をください。"
    only(q, rows, other)
    only(q, rows, second, filters={"sku": "Z987"})
    assert not select(q, rows, filters={"sku": "Z987-C"})["results"]
    tie = image(12, name="alt.webp")
    for when in ({}, {"selection": "list"}, {"include_history": True}):
        result = select(q, [first, second, tie], filters={"asset_id": tie["asset_id"]}, **when)
        assert result["outcome"] == "ambiguous"


@pytest.mark.parametrize("signal", ["IN", "AS"])
def test_format_prepositions_do_not_consume_signals_or_full_product_names(signal):
    plain = image(7, "diagram", caption="设备连接示意图")
    exact = image(8, "diagram", caption=f"{signal} 连接示意图")
    q = f"Aster-Deck {signal} PNG 接线图"
    only(q, [plain, exact], exact)
    assert select(q, [plain])["outcome"] == "not_found"
    model = image(9, product=f"Aster-Deck {signal}", sku="Z987-F")
    only(f"Send product photo #1 of Aster-Deck {signal} PNG", [image(1), model], model)


@pytest.mark.parametrize("role,noun", [("dimension", "尺寸图"), ("schematic", "原理图")])
def test_ordered_drawing_image_checks_the_spoken_or_structured_format_last(role, noun):
    first = image(10, role)
    second = image(13, role, name="rear.webp")
    rows = [second, first]
    request = f"给我 Aster-Deck 的第一张{noun}图片"
    only(request + "，PNG 格式。", rows, first)
    only(request.replace("第一张", "第二张") + "，WebP格式", rows, second)
    assert select(request + "，WebP 格式", rows)["outcome"] == "not_found"
    assert select(request, rows, filters={"ext": "webp"})["outcome"] == "not_found"


@pytest.mark.parametrize("mime", ["application/pdf", "image/jpeg"])
def test_a_mistyped_first_picture_is_not_replaced_by_a_later_one(mime):
    rows = [image(2, mime=mime), image(4), image(6, name="tiny.jpg", mime="image/jpeg")]
    assert select("Aster-Deck 相册第一张 PNG", rows)["outcome"] == "not_found"
    only("Aster-Deck 相册第二张 PNG", rows, rows[1])
    only("Aster-Deck 相册第三张 JPG", rows, rows[2])


@pytest.mark.parametrize(
    "ask", ["製品画像はどんな形式？", "製品画像の圧縮率は？", "製品写真を撮ってほしいです。"]
)
def test_an_image_property_or_camera_task_is_not_delivery(ask):
    assert not picture_requests.requested("Aster-Deck の" + ask)


def sheet(line, name, **changes):
    return (
        image(
            line,
            "schematic",
            name,
            evidence_collection=media.PRODUCTS,
            evidence_source_rev="2" * 40,
            source_rev="3" * 40,
        )
        | changes
    )


def pdf(stem, role="mainboard", label="原理图 PDF", **changes):
    return (
        sheet(
            10,
            stem + ".pdf",
            role=role,
            collection=media.DRAWINGS,
            kind="schematic_pdf",
            mime="application/pdf",
            media={"role": "schematic", "label": label},
        )
        | changes
    )


@pytest.mark.parametrize(
    "ask",
    [
        "给我 Aster-Deck 的主板原理图图片",
        "下载 Aster-Deck 主机原理图预览图",
        "Aster-Deck のメイン基板の回路図の画像をください。",
        "Please send the main board schematic image of Aster-Deck.",
    ],
)
def test_role_is_proven_by_the_exact_owned_link_and_never_serves_the_pdf(ask):
    first = sheet(20, "sheet_v2_page_01.png")
    second = sheet(21, "sheet_v2_page_02.png")
    bottom = sheet(22, "sound.png")
    rows = [second, bottom, first]
    main = pdf("sheet_v2", "mainboard")
    proofs = catalog.CatalogView([pdf("sound", "accessory", "底板原理图 PDF"), main])
    before = deepcopy([*rows, *proofs])
    assert picture_requests.needs_drawings(ask)
    result = select(ask, rows, drawings=proofs)
    assert result["outcome"] == "found" and result["results"] == [first, second]
    assert result["resolved_filters"]["role"] == "schematic"
    assert select(ask, rows, drawings=proofs, selection="one")["outcome"] == "ambiguous"
    assert select(ask, rows)["outcome"] == "not_found"
    for key in ("asset_id", "filename", "path"):
        assert not select(ask, rows, drawings=proofs, filters={key: bottom[key]})["results"]
    for noun in ("配件", "底板"):
        only(f"Z987 的{noun}原理图图片", rows, bottom, drawings=proofs)
    assert not select("Aster-Deck 的灯板原理图图片", rows, drawings=proofs)["results"]
    assert [*rows, *proofs] == before


def test_drawing_proof_cannot_cross_a_scope_source_or_model():
    ask = "Aster-Deck 的主板原理图图片"
    target = sheet(15, "front.png")
    binding = pdf("front")
    only(
        ask,
        [target],
        target,
        drawings=[binding],
        collections=[media.IMAGES, media.DRAWINGS],
        evidence_collections=[media.DRAWINGS],
    )
    for options in ({"collections": [media.IMAGES]}, {"evidence_collections": [media.PRODUCTS]}):
        assert select(ask, [target], drawings=[binding], **options)["outcome"] == "not_found"
    for invalid in (
        {"source": "custom"},
        {"availability": "missing"},
        {"deleted": True},
        {"lifecycle": "superseded"},
        {"revision": 1, "current_revision": 2},
        {"collection": media.PDFS},
        {"kind": "document"},
        {"mime": "image/png"},
        {"sku": "Z987-X"},
        {"product": "Aster-Deck X"},
        {"evidence_path": "other.md"},
        {"evidence_collection": "product-languages"},
        {"evidence_source_rev": "4" * 40},
        {"source_rev": "4" * 40},
        {"evidence_line": 0},
        {"evidence_sha256": "5" * 64},
        {"media": {"role": "schematic", "grouped": True}},
        {"media": {"role": "schematic", "legacy": True}},
    ):
        assert not select(ask, [target], drawings=[binding | invalid], include_history=True)["results"]
    for field in ("version", "hardware_version", "commit"):
        assert not select(ask, [target | {field: "1"}], drawings=[binding | {field: "2"}])["results"]


def test_unproven_roles_conflicting_stems_and_different_revisions_never_win():
    ask = "Aster-Deck 的主板原理图图片"
    target = sheet(15, "trace_v2_page_01.png")
    main = pdf("trace_v2")
    only(ask, [target], target, drawings=[main])
    for ambiguous in (
        [pdf("trace_v1")],
        [pdf("trace")],
        [pdf("trace_v2", "module")],
        [pdf("trace_v2", "mainboard", "底板原理图 PDF")],
        [main, pdf("trace_v2", "base")],
        [main, pdf("trace_v2_page_01", "accessory")],
    ):
        assert not select(ask, [target], drawings=ambiguous)["results"]
    labeled = sheet(24, "main_board_schematic_page_01.png")
    only(ask, [labeled], labeled)
    wrong = pdf("main_board_schematic", "accessory")
    assert not select(ask, [labeled], drawings=[wrong])["results"]
    assert not select("Z987 底座原理图图片", [sheet(5, "module_base_V2.png")])["results"]


def test_a_component_sequence_cannot_skip_a_sheet_of_unknown_role():
    a, b, c = sheet(5, "one.png"), sheet(6, "two.png"), sheet(7, "three.png")
    rows = [c, b, a]
    ask = "Z987 第一张主板原理图图片"
    assert not select(ask, rows, drawings=[pdf("two")])["results"]
    proofs = [pdf("one", "base"), pdf("two"), pdf("three")]
    only(ask, rows, b, drawings=proofs)
    only("Z987 底座原理图图片", rows, a, drawings=proofs)
    assert not select(ask, rows, drawings=proofs, filters={"filename": c["filename"]})["results"]
    assert not select("Z987 主板和底座原理图图片", rows, drawings=proofs)["results"]


def test_only_a_printed_expansion_board_is_an_expansion_board():
    x = sheet(5, "control.png")
    y = sheet(6, "unit.png")
    proof = pdf("control", "expansion", "嵌入式控制模组原理图 PDF")
    declared = pdf("unit", "expansion", "Ext Board 原理图 PDF")
    q = "Z987 扩展板原理图图片"
    only(q, [x, y], y, drawings=[proof, declared])
    assert not select(q, [x], drawings=[proof])["results"]
    assert not select("Z987 底板原理图图片", [y], drawings=[declared])["results"]


def test_schematic_image_lists_require_the_exact_role_and_one_source_album():
    a, b = image(3, "schematic"), image(8, "schematic")
    block = image(2, "schematic", "X_Block_Diagram.png")
    rows = [b, block, a]
    q = "给我 Aster-Deck 的原理图图片"
    result = select(q, rows)
    assert result["outcome"] == "found" and result["results"] == [a, b]
    only("Aster-Deck 第一张原理图图片", rows, a)
    assert select(q, rows, selection="one")["outcome"] == "ambiguous"
    assert select(q, [a, b | {"evidence_path": "other.md"}])["outcome"] == "ambiguous"
    assert not select(q, [block])["results"]
    for other in (q, "Aster-Deck 主板原理图 PDF", "Aster-Deck 主板相册", "Aster-Deck 的底座原理图"):
        assert not picture_requests.needs_drawings(other)


def test_a_delivery_article_does_not_consume_a_product_edition():
    base = image(5, "schematic", product="Base Fern")
    revision = image(6, "schematic", product="Base Fern A", sku="Z987-A")
    q = "Send me a schematic image of Base Fern, PNG only."
    only(q, [base, revision], base)
    ask = q.replace("Fern", "Fern A")
    only(ask, [base, revision], revision)
    assert not select(ask, [base])["results"]
    for qualifier in ("WebP only.", "anything except PNG.", "only the second one."):
        assert not select(q.replace("PNG only.", qualifier), [base])["results"]
