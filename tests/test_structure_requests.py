"""Product and part identity must survive natural mechanical file requests."""

from copy import deepcopy

import pytest

from kb import catalog, structure_requests
from kb.files import FileQuery


def design(piece="", product="Orchid AC", sku="Q711-B", **extra):
    stem = product.replace(" ", "_") + ("_" + piece if piece else "")
    name = f"{stem}.stl"
    return {
        "collection": "design-sources",
        "kind": "design_source",
        "role": "mechanical",
        "evidence_collection": "products-docs",
        "availability": "available",
        "sha256": "c" * 64,  # Equal bytes do not establish interchangeable products or parts.
        "sku": sku,
        "product": product,
        "filename": name,
        "path": f"Left_Arm/{name}",
        "asset_id": stem,
        "subject": "Left Arm",
        "ext": "stl",
        **extra,
    }


def choose(rows, q, **kwargs):
    return structure_requests.select(catalog.CatalogView(rows), FileQuery(q=q, **kwargs))


def blocked(rows, text):
    result = choose(rows, text)
    assert result["outcome"] == "not_found"
    assert result["results"] == []
    assert result["resolved_filters"]["product"] == rows[0]["product"]
    assert result["resolved_filters"]["role"] == "mechanical"


@pytest.mark.parametrize(
    "text",
    [
        "我想要 Orchid AC 的 STL，用来设计支架。",
        "Orchid AC 装到机箱上之前想检查一下间隙，有 STL 文件吗？",
        "给我 Q711-B 的机械模型，STL 就行。",
        "Could you send the Orchid AC STL for a clearance check?",
        "Please give me an STL file for Q711-B.",
        "Orchid AC の STL ファイルはどこですか？",
        "Q711-B 3D 模型",
    ],
)
def test_delivery_with_purpose_matches_only_the_named_product(text):
    target = design(distribution_notice="source_only", license_ref={"path": "license.md"})
    before = deepcopy(target)
    sibling = design(product="Orchid", sku="Q711")
    result = choose([target, sibling], text)
    assert result["outcome"] == "found"
    assert result["results"] == [before]
    assert result["results"][0] is target
    assert result["resolved_filters"]["product"] == "Orchid AC"
    assert target == before and "links" not in target


def test_a_bracket_as_a_part_is_different_from_a_purpose():
    model = design()
    bracket = design("Support_Bracket")
    blocked([model], "找下 Orchid AC 单独的支架 STL")
    assert choose([model, bracket], "找下 Orchid AC 单独的支架 STL")["results"] == [bracket]
    assert choose([model], "我想拿 Q711-B 的 STL，方便做个支架。")["results"] == [model]


def test_repair_must_retain_part_and_ask_when_unspecified():
    face, bottom = design("Face_Shell"), design("Bottom_Shell")
    rows = [design("Building_Block"), face, bottom]
    text = "Orchid AC 底壳摔坏了，想重新打印一个，帮我找下 STL。"
    assert choose(rows, text)["results"] == [bottom]
    blocked([face], text)
    q = "Orchid AC 想补打一个壳，没写哪半边，该拿哪个 STL？"
    result = choose(rows, q, limit=1)
    assert result["outcome"] == "ambiguous"
    assert result["results"] == [bottom, face]
    assert all(x in result["clarification"] for x in ["底壳", "面壳"])
    assert choose(rows, q, selection="list")["outcome"] == "found"
    assert choose([face], q)["outcome"] == "ambiguous"
    assert choose(rows, "列出 Orchid AC 所有外壳 STL")["outcome"] == "found"
    assert choose(rows, "列出 Orchid AC 所有外壳 STL", selection="one")["outcome"] == "ambiguous"


def test_part_revision_and_side_must_both_appear_on_the_original_basename():
    left = design("Servo_Claw_C_Version_Left_Arm")
    right = design("Servo_Claw_C_Version_Right_Arm")
    other = design("Servo_Claw_B_Version_Right_Arm")
    wrong_use = design("Servo_Clamp_C_Version_Right_Arm")
    rows = [left, right, other, wrong_use]
    text = "Q711-B 的 C 版夹爪，我缺右臂，能发那一件的 STL 吗？"
    assert choose(rows, text)["results"] == [right]
    assert choose(rows, text.replace("右", "左"))["results"] == [left]
    blocked([right], text.replace("右", "左"))
    blocked([other, wrong_use], text)
    for qualifier in ["D 版夹爪", "C 型夹爪", "左臂右臂", "夹爪的底壳"]:
        blocked(rows, f"给我 Q711-B 的 {qualifier} STL")
    for qualifier in ["加长右臂", "C 版"]:
        assert choose(rows, f"给我 Q711-B 的 {qualifier} STL") is None
    result = choose(rows, "需要 Q711-B C 版夹爪的 STL")
    assert result["results"] == [left, right]
    assert "左臂" in result["clarification"] and "右臂" in result["clarification"]


def test_english_part_can_contain_a_different_complete_product_name():
    frame = design("Middle_Frame")
    other = design(product="Frame", sku="Q989")
    result = choose([frame, other], "Can you send me the middle frame STL for Orchid AC?")
    assert result["results"] == [frame]
    assert choose([frame, other], "Please send me the Frame STL")["results"] == [other]
    # The word 'button' in an owner's name cannot establish a separate part.
    blocked([design(product="Unit Button")], "Unit Button 按键有单独的 STL 吗？")


def test_edition_embedded_in_the_owner_remains_mandatory():
    target = design("Side_Button", product="Pocket v3.1", sku="K025-V31")
    other = design("Button", product="Pocket v3.1", sku="K025-V31")
    rows = [target, other]
    text = "Pocket v3.1 侧键有单独的 STL 吗？"
    assert choose(rows, text)["results"] == [target]
    assert choose(rows, text.replace("Pocket v3.1", "K025-V31"))["results"] == [target]
    assert choose(rows, "单独的侧键 STL", filters={"sku": "K025-V31"})["results"] == [target]
    blocked(rows, text.replace("Pocket v3.1", "Pocket v3.1 Pro"))
    for other_label in ["Pocket", "Pocket v3.0", "K025", "K025-V31-B"]:
        assert not choose(rows, text.replace("Pocket v3.1", other_label))


@pytest.mark.parametrize(
    "text",
    [
        "Orchid AC Ｘ２ STL",
        "Q711-B 和 Q711 的结构文件",
        "Orchid AC Q711 STL",
        "Orchid AC 更新版 STL",
        "Q711-B 结构模型，只要 STEP",
        "给我 Q711-B 的 STL，不要侧键",
        "给我 Q711-B 的 STL 和 PCB 模板",
        "Q711-B の背面カバー STL ファイルをください",
    ],
)
def test_uncertain_requests_defer_to_the_ordinary_catalog(text):
    assert choose([design(), design(product="Orchid", sku="Q711")], text) is None


@pytest.mark.parametrize(
    "text",
    [
        "给我 Orchid AC v2 的 STL",
        "Orchid AC A STL",
        "Q711-B Mini 的 STL 发给我",
        "请给我 Q711-B 左臂 STL",
        "请给我 Q711-B 底壳 STL",
    ],
)
def test_unavailable_explicit_model_and_part_qualifiers_block_loose_matches(text):
    blocked([design(), design(product="Orchid", sku="Q711")], text)


def test_do_not_override_originals_inventories_or_metadata_editions():
    row = design(version="1.7", hardware_version="2.0")
    for text in (
        "Orchid AC v1.7 STL",
        "Orchid AC v2.0 STL",
        "Orchid_AC.stl",
        "Q711-B 结构文件 Orchid_AC.stl",
        "列出 Q711-B 的底壳 STL",
    ):
        assert choose([row], text) is None
    for options in (
        {"selection": "list"},
        {"filters": {"asset_id": row["asset_id"]}},
        {"filters": {"filename": row["filename"]}},
        {"filters": {"path": row["path"]}},
    ):
        assert choose([row], "Q711-B 底壳 STL", **options) is None
    assert choose([row], "Q711-B 的 STL", filters={"hardware_version": "V2.0"})["results"] == [row]


def test_exact_sku_cannot_inherit_an_unmarked_design_from_a_sibling():
    bound = design("Bottom_Shell")
    other = design("Face_Shell", sku=None)
    assert choose([bound, other], "Q711-B 结构件")["results"] == [bound]
    blocked([bound, other], "Q711-B 面壳 STL")


@pytest.mark.parametrize(
    "options",
    [
        {"filters": {key: value}}
        for key, value in [
            ("role", "template"),
            ("kind", "document"),
            ("ext", ".step"),
            ("product", "Orchid"),
            ("sku", "Q711-C"),
            ("hardware_version", "V2"),
            ("version", "5.4"),
            ("asset_id", "different"),
            ("path", "unrelated.stl"),
        ]
    ]
    + [
        {"include_history": True},
        {"collections": ["other"]},
        {"evidence_collections": ["other"]},
    ],
)
def test_explicit_scope_is_not_relaxed(options):
    assert not choose([design()], "想要 Orchid AC 的 STL，用来做支架。", **options)


@pytest.mark.parametrize(
    "change",
    [
        {"deleted": True},
        {"is_current": False},
        {"current_revision": 2, "revision": 1},
        {"availability": "reference_only"},
        {"availability": "unavailable"},
        {"role": "template"},
        {"ext": "pcbdoc"},
        {"kind": "document"},
        {"collection": "other"},
        {"evidence_collection": "other"},
        {"sha256": None},
    ],
)
def test_only_authorized_current_mechanical_originals(change):
    assert not choose([design(**change)], "请给我 Q711-B 的 STL")


@pytest.mark.parametrize(
    "text",
    [
        "Orchid AC 的结构原理是什么？",
        "Orchid AC 有多沉？把结构文件也给我",
        "我想知道 Orchid AC 的结构件用的什么材料",
        "如何下载和打印 Orchid AC 的 STL？",
        "Orchid AC 的 STL 文件怎么打开？",
        "Orchid AC 结构文件的尺寸是多少？",
        "请给我 Orchid AC 的结构件打印教程",
        "根据 Orchid AC 的结构文件能算出重量吗？",
        "Orchid AC 的 3D 模型许可支持商用吗？",
        "给我 Orchid AC 的模型训练代码",
        "Can I print the Orchid AC STL?",
        "How do I check the fit of an STL file?",
        "Can you convert the CAD file into STL?",
        "STL ファイルの印刷方法を教えてください",
    ],
)
def test_questions_about_models_are_not_delivery_requests(text):
    assert not structure_requests.requested(text)
    assert not choose([design()], text)


def test_product_title_and_stl_extension_use_the_recorded_filename():
    names = ["Orchid AC", "Orchid AC v1.3", "Orchid AC-2", "Module LLM", "Unit 8Servos"]
    rows = [design(product=name, sku=f"U00{i}") for i, name in enumerate(names)]
    view = catalog.CatalogView(rows)
    for i, name in enumerate(names):
        query = FileQuery(q=name + ".STL", filters={"sku": rows[i]["sku"]})
        response = structure_requests.model_filename(view, query)
        assert response["results"] == [rows[i]]
        assert response["resolved_filters"]["filename"] == rows[i]["filename"]
        assert response["resolved_filters"]["sku"] == rows[i]["sku"]
        assert query.filters == {"sku": rows[i]["sku"]}


def test_spaced_name_uses_whole_product_only_and_preserves_real_basenames():
    shape = design()
    view = catalog.CatalogView([shape, design(piece="Bottom_Shell")])
    for q in (
        "Orchid AC Bottom Shell.stl",
        "Orchid AC v1.1.stl",
        "Orchid_AC.stl",
        "Orchid AC.step",
        "Other/Orchid AC.stl",
        "Orchid-AC.stl",
        "AC.stl",
        "Orchid AC.stl 旧版",
    ):
        assert structure_requests.model_filename(view, FileQuery(q=q)) is None
    literal = dict(shape, filename="Orchid AC.stl", asset_id="other")
    both = catalog.CatalogView([shape, literal])
    query = FileQuery(q="Orchid AC.stl")
    assert structure_requests.model_filename(both, query) is None
    assert catalog.select_files(both, {"q": query.q})["results"] == [literal]


@pytest.mark.parametrize(
    "change",
    [
        {"product": "Orchid"},
        {"role": "template"},
        {"kind": "source_code"},
        {"collection": "products-docs"},
        {"availability": "reference_only"},
        {"deleted": True},
        {"revision": 1, "current_revision": 2},
        {"evidence_collection": "product-protocols"},
        {"sha256": None},
        {"sku": None},
        {"ext": "step"},
    ],
)
def test_spaced_stl_declines_unverified_and_unrelated_records(change):
    shape = dict(design(), **change)
    assert (
        structure_requests.model_filename(catalog.CatalogView([shape]), FileQuery(q="Orchid AC.stl"))
        is None
    )


@pytest.mark.parametrize(
    "options",
    [
        {"include_history": True},
        {"evidence_collections": ["design-sources"]},
        {"collections": ["products-docs"]},
        {"filters": {"filename": "Orchid AC.stl"}},
        {"filters": {"filename": "AC.stl"}},
        {"filters": {"ext": "pdf"}},
        {"filters": {"product": "Orchid AC Plus"}},
        {"filters": {"sku": "Q711-C"}},
        {"filters": {"role": "footprint"}},
        {"filters": {"path": "wrong/Orchid_AC.stl"}},
    ],
)
def test_spaced_model_does_not_relax_explicit_conditions(options):
    result = structure_requests.model_filename(
        catalog.CatalogView([design()]), FileQuery(q="Orchid AC.stl", **options)
    )
    assert not result or not result["results"]


def test_similar_model_names_cannot_silently_choose_one_edition():
    left = design(sku="Q707")
    right = dict(left, sku="Q708", path="Other/Orchid_AC.stl", asset_id="right")
    view = catalog.CatalogView([left, right])
    match = structure_requests.model_filename(view, FileQuery(q="Orchid AC.stl"))
    assert match["outcome"] == "ambiguous" and len(match["results"]) == 2
    only = structure_requests.model_filename(
        view, FileQuery(q="Orchid AC.stl", filters={"sku": "Q708"})
    )
    assert only["results"] == [right]
