"""通过 HTTP 检查规格查询在路由前后都保留产品约束。"""

import pytest

from tests.test_knowledge import SPEC
from tests.test_models import seed


@pytest.fixture(params=["search", "facts"])
def specs(store, client, key, request):
    for name, value, hardware in [("Unit Pond", 13, "v1.0"), ("Lime", 32, "v2.0")]:
        seed(
            store,
            SPEC
            + f"| 产品重量 | {value}g |\n| Flash | {value}MB |\n"
            + ("| 产品尺寸 | 32×20×8mm |\n| MCU | ESP32-S3 |\n" if name == "Lime" else ""),
            key=name.lower().replace(" ", "-"),
            product=name,
            version="2.0",
            hardware_version=hardware,
        )
    headers = key(scopes=["search"], search_collections=["products-docs"])

    def query(q, **extra):
        body = {"q": q, "mode": request.param, "retrieval": "local", **extra}
        result = client.post("/api/v1/search", headers=headers, json=body).raise_for_status().json()
        if result["results"]:
            assert result["outcome"] == "found", q
        else:
            assert result["outcome"] in {"ambiguous", "insufficient_evidence"}, q
        return {(r["product"], r["value"]) for r in result["results"]}

    return query


WEIGHTS = {("Unit Pond", "13g"), ("Lime", "32g")}
FLASH = {("Unit Pond", "13MB"), ("Lime", "32MB")}


def test_unknown_subject_in_spec_questions(specs):
    for q in (
        "what is ghostboard weight?",
        "how much flash does ghostboard have?",
        "How much Flash does gHostBoard have?",
        "how many MB of flash does ghostboard have?",
        "what is the weight of GhostBoard?",
        "请告诉我 ghostboard 的重量",
        "帮我查一下 ghostboard 的重量",
        "weight of Lime and ghostboard",
        "compare the Flash of ghostboard and Unit Pond",
        "ghostboard's weight",
        "how heavy is ghostboard?",
        "what is the weight of ghostboard in grams?",
        "how much flash does ghostboard support?",
        "ghostboard has how much flash?",
        "请问ghostboard有多重？",
        "ghostboard有多少Flash",
    ):
        assert not specs(q), q
    assert specs("what is Lime weight?") == {("Lime", "32g")}
    assert specs("how much flash does Unit Pond have?") == {("Unit Pond", "13MB")}
    assert specs("how many MB of flash does Unit Pond have?") == {("Unit Pond", "13MB")}
    assert specs("what is the total weight of Lime?") == {("Lime", "32g")}


def test_spec_comparisons_and_bare_fields(specs):
    for q in (
        "weight of Lime and Unit Pond",
        "Unit Pond and Lime weight",
        "what is the product weight of Unit Pond and Lime?",
        "重量是多少",
        "分别查 Lime 和 Unit Pond 的重量",
        "区别 Lime 和 Unit Pond 的重量",
        "product weight",
    ):
        assert specs(q) == WEIGHTS, q
    for q in ("compare the Flash of Lime and Unit Pond", "how much SPI flash?", "Flash"):
        assert specs(q) == FLASH, q


def test_hyphenated_edition_requires_whole_model(specs, store):
    for q in (
        "Unit Pond-MAX 重量",
        "Unit Pond-ADV Flash",
        "Unit Pond-ADV版的重量",
        "Unit Pond–ADV 的重量",
        "Unit Pond -ADV 的重量",
        "Unit Pond-ADV 和 Lime 重量",
    ):
        assert not specs(q), q
    seed(store, SPEC + "| 产品重量 | 77g |", key="adv", product="Unit Pond-ADV")
    for q in ("Unit Pond-ADV版的重量", "Unit Pond ADV 重量", "Unit Pond–ADV 重量"):
        assert specs(q) == {("Unit Pond-ADV", "77g")}, q


def test_explicit_hardware_version_connectors(specs):
    for label in (
        "硬件版本为 ",
        "硬件版本是 ",
        "硬件版本应为 ",
        "硬件版本号应为 ",
        "硬件版本=",
        "硬件版本：",
        "硬件版本等于 ",
        "hardware version ",
        "hardware version is ",
        "HW rev. ",
        "hw rev ",
        "HW revision: ",
    ):
        assert not specs(f"Unit Pond {label}2.0 的重量"), label
        assert specs(f"Unit Pond {label}1.0 的重量") == {("Unit Pond", "13g")}, label
        assert specs(f"{label}2.0 的重量") == {("Lime", "32g")}, label
    assert specs("资料版本为 2.0 的重量") == WEIGHTS
    assert not specs("Lime HW rev 2.0 重量", filters={"hardware_version": "1.0"})


def test_model_exclusions_with_intervening_words(specs):
    for q in (
        "查 Lime 的重量，别给我 Unit Pond",
        "Lime 的重量，不要给我 Unit Pond 的",
        "排除 Unit Pond，只看 Lime 的重量",
        "除了 Unit Pond 以外，查 Lime 的重量",
        "除了 Unit Pond，Lime 的重量",
        "不是 Unit Pond 而是 Lime 的重量",
        "Lime weight except for Unit Pond",
        "Lime weight without Unit Pond",
        "Lime weight, exclude the Unit Pond",
        "weight of Lime, not Unit Pond",
        "Lime 的重量，Unit Pond 不要",
    ):
        assert specs(q) == {("Lime", "32g")}, q
    assert specs("Lime 和 Unit Pond 的重量，不要给我毛重") == WEIGHTS


@pytest.mark.parametrize(
    "question",
    [
        "Weight of Lime and {} respectively",
        "What are the actual weights of both {} and Lime, respectively?",
        "Compare the product weight of Lime and {} in grams",
        "Both Lime and {} total weight",
        "Lime 和 {} 各自的实际重量是多少？",
    ],
)
def test_comparison_adverbs_preserve_subjects(specs, question):
    assert specs(question.format("Unit Pond")) == WEIGHTS
    assert not specs(question.format("ghostboard"))


@pytest.mark.parametrize(
    "question",
    [
        "What are the respective weights of Lime and {}?",
        "What is the weight of not only Lime, but also {}?",
        "What is the weight of not only {}, but also Lime?",
        "Compare the exact weights of {} and Lime",
    ],
)
def test_coordinated_subjects_must_all_resolve(specs, question):
    assert specs(question.format("Unit Pond")) == WEIGHTS
    for unknown in ("ghostboard", "unknown_board"):
        assert not specs(question.format(unknown)), unknown


@pytest.mark.parametrize(
    ("question", "value"),
    [
        ("What is the exact weight of {}?", "32g"),
        ("How much does {} actually weigh?", "32g"),
        ("How much does {} really weigh?", "32g"),
        ("How much flash does {} include?", "32MB"),
        ("How much flash does {} actually include?", "32MB"),
        ("How much embedded flash does {} have?", "32MB"),
        ("How much integrated flash does {} contain?", "32MB"),
        ("请问 {} 上有多少 Flash？", "32MB"),
        ("请问 {} 上配备了多少 Flash？", "32MB"),
        ("请问 {} 上 有多少 Flash？", "32MB"),
        ("请帮忙查一下{}板上有多少内置闪存？", "32MB"),
        ("{} 这款产品的重量是多少？", "32g"),
        ("请问 {} 这款开发板的实际重量是多少？", "32g"),
        ("请问{}这块板子的实际重量是多少？", "32g"),
        ("What is the actual weight of {}?", "32g"),
        ("What is the actual product weight of {} in grams?", "32g"),
        ("The nominal weight for the {}?", "32g"),
        ("{} 的实际重量是多少？", "32g"),
        ("请告诉我{}的标称重量是多少？", "32g"),
        ("帮我查一下{}实际的产品重量", "32g"),
        ("请问 {} 的实际净重是多少？", "32g"),
        ("{}的总重量是多少", "32g"),
        ("How much internal flash does {} have?", "32MB"),
        ("How much flash is on {}?", "32MB"),
        ("How much external flash is in the {}?", "32MB"),
        ("How much usable flash is available for {}?", "32MB"),
        ("How many MB of onboard SPI flash does {} have?", "32MB"),
        ("How much flash is installed on {} in total?", "32MB"),
        ("How much built-in flash does the {} provide?", "32MB"),
        ("{}'s usable internal flash capacity", "32MB"),
        ("{} 的实际可用闪存容量是多少？", "32MB"),
        ("请告诉我 {} 有多少板载 Flash", "32MB"),
    ],
)
def test_modified_fields_bind_only_known_subjects(specs, question, value):
    assert specs(question.format("Lime")) == {("Lime", value)}
    for unknown in ("ghostboard", "unlisted-board", "unknown_board", "ghost_board"):
        assert not specs(question.format(unknown)), unknown


def test_modified_fields_without_a_model(specs):
    for q in ("actual weight", "实际重量是多少", "total product weight"):
        assert specs(q) == WEIGHTS, q
    for q in ("internal flash", "How much usable onboard flash?", "实际可用闪存"):
        assert specs(q) == FLASH, q


@pytest.mark.parametrize(
    "question",
    [
        "What is the maximum weight Unit Pond can measure?",
        "Unit Pond maximum weight it can measure?",
        "what is the max weight Unit Pond can weigh?",
        "Unit Pond 最大称量重量",
        "Unit Pond 最大可称重量",
        "Unit Pond 量程是多少",
    ],
)
def test_capacity_and_mass_in_the_same_catalog(three_products, question):
    assert not three_products(question)
    assert three_products("What is the weight of Unit Pond?") == {("Unit Pond", "13g")}


def test_weighing_capacity_cannot_use_the_catalog_weight(specs):
    assert specs("Unit Pond 的标称重量是多少？") == {("Unit Pond", "13g")}
    assert not specs("Unit Pond 最大可以称量多少克？")


@pytest.mark.parametrize(
    "label",
    [
        "硬件版本号为 ",
        "硬件版本号需为 ",
        "硬件版本号应当为 ",
        "硬件版次需要等于 ",
        "硬件版本号必须是 ",
        "hardware revision should equal ",
        "hardware version must equal ",
        "hardware revision needs to be ",
        "硬件版本应为 ",
        "硬件版本号应该是 ",
        "硬件版次应等于 ",
        "硬件版本应为？",
        "硬件版本号：",
        "硬件版本号 = ",
        "hardware version should be ",
        "hw version number is ",
        "hardware revision must be ",
        "HW rev. equals ",
        "rev: ",
        "rev. 应为 ",
    ],
)
def test_hardware_revision_assignments(specs, label):
    assert not specs(f"Unit Pond {label}2.0 的重量")
    assert specs(f"Unit Pond {label}1.0 的重量") == {("Unit Pond", "13g")}
    assert specs(f"{label}v2.0 的重量") == {("Lime", "32g")}
    assert not specs(f"Lime {label}2.0 重量", filters={"hardware_version": "1.0"})


def test_hardware_version_is_not_optional_or_a_document_version(specs):
    assert specs("Unit Pond hardware revision should equal 1.0 weight") == {("Unit Pond", "13g")}
    assert specs("Unit Pond 资料版本号需为 2.0 的重量") == {("Unit Pond", "13g")}
    for question in (
        "Unit Pond 硬件版本号需为 9.9 的重量",
        "Unit Pond hardware revision should equal 2.0 weight",
        "Unit Pond 硬件版本号恰好对应 2.0 的重量",
        "Unit Pond 硬件版本号不小于 2.0 资料版本的重量",
        "Unit Pond hardware revision no earlier than 2.0 weight",
        "硬件版本号大于 1.0 的重量",
        "Unit Pond 资料版本为 2.0 硬件版本不低于 2.0 的重量",
    ):
        assert not specs(question), question


@pytest.mark.parametrize(
    "label",
    [
        "资料版本号为 ",
        "图纸版本应为 ",
        "文档版本号是 ",
        "document rev. is ",
        "版本号应为 ",
        "version = ",
    ],
)
def test_document_revision_keeps_hardware_independent(specs, label):
    assert specs(f"{label}2.0 的重量") == WEIGHTS
    assert not specs(f"Unit Pond {label}1.0 的重量")
    assert specs(f"Unit Pond {label}2.0 硬件版本号为 1.0 重量") == {("Unit Pond", "13g")}
    assert not specs(f"Unit Pond 硬件版本号为 1.0 {label}1.0 重量")


@pytest.mark.parametrize(
    "cue",
    [
        "不要返回",
        "别给我返回",
        "不要给我列出",
        "不需要显示",
        "别查一下",
        "排除掉",
        "除去",
        "除了",
        "去掉",
        "不含",
        "不包括",
        "not",
        "except for",
        "exclude",
        "without",
        "omit",
        "do not return",
        "don't show me",
    ],
)
def test_exclusion_phrases_before_and_after_a_request(specs, cue):
    assert specs(f"请告诉我 Lime 的重量，{cue} Unit Pond") == {("Lime", "32g")}
    assert specs(f"{cue} Unit Pond，Lime 重量") == {("Lime", "32g")}
    assert specs(f"Unit Pond flash, {cue} Lime") == {("Unit Pond", "13MB")}
    assert not specs(f"{cue} Unit Pond，只看 Unit Pond 的重量")


@pytest.mark.parametrize(
    "postfix", ["不要返回", "别给我显示", "排除掉", "去掉", "除外", "excluded", "omitted"]
)
def test_postfix_exclusion_stops_at_clause_end(specs, postfix):
    assert specs(f"Lime 的重量，Unit Pond {postfix}") == {("Lime", "32g")}
    assert specs(f"Unit Pond {postfix}，查 Lime 的重量") == {("Lime", "32g")}


def test_exclusion_words_do_not_remove_positive_comparisons(specs):
    for q in (
        "区别 Lime 和 Unit Pond 的重量",
        "分别返回 Lime 和 Unit Pond 的重量",
        "分别给我列出 Unit Pond 与 Lime 的重量",
        "Lime 和 Unit Pond 不要返回毛重，查产品重量",
        "Lime 和 Unit Pond 的重量，不含包装",
        "Weight of Lime and Unit Pond without packaging",
        "Compare Lime and Unit Pond weight",
    ):
        assert specs(q) == WEIGHTS, q


@pytest.fixture
def three_products(specs, store):
    seed(
        store,
        SPEC + "| 产品重量 | 57g |\n| Flash | 57MB |\n",
        key="plum",
        product="Plum",
        version="2.0",
        hardware_version="v3.0",
    )
    return specs


@pytest.mark.parametrize(
    "postfix", ["请不要返回", "也不要返回", "请别返回", "也排除", "请排除", "也别返回", "请都不要返回"]
)
def test_modified_exclusions_bind_only_complete_clauses(three_products, postfix):
    ask = three_products
    lime = {("Lime", "32g")}
    assert ask(f"Lime 重量，Unit Pond 和 Plum {postfix}") == lime
    assert ask(f"Unit Pond 和 Plum {postfix}，查 Lime 的重量") == lime
    assert ask(f"Lime 重量，Plum {postfix}，Unit Pond {postfix}") == lime
    assert ask(f"Lime 和 Unit Pond 重量，Plum {postfix}") == WEIGHTS
    assert ask(f"Lime 重量，{postfix} Unit Pond 和 Plum") == lime
    assert not ask(f"Unit Pond 和 Plum {postfix}，只看 Plum 的重量")


def test_positive_lists_and_multiple_exclusions(three_products):
    specs = three_products
    for q in (
        "Compare the weight of not only Lime but also Unit Pond",
        "除了 Lime 还要 Unit Pond 的重量",
    ):
        assert specs(q) == WEIGHTS, q
    for q in (
        "Lime 重量，排除掉 Unit Pond、Plum",
        "Lime weight, omit Unit Pond and Plum",
        "Lime weight, exclude Unit Pond, Plum",
        "排除掉 Unit Pond 和 Plum，Lime 重量",
        "Lime 重量，Unit Pond 和 Plum 不要返回",
        "Unit Pond 和 Plum 不要返回，查 Lime 的重量",
        "Lime weight, exclude both Unit Pond and Plum",
        "Lime weight, exclude both the Unit Pond and the Plum",
        "Lime weight, exclude Unit Pond as well as Plum",
        "Lime 重量，排除掉 Unit Pond 以及 Plum",
        "Lime 重量，Unit Pond、Plum 都不要返回",
        "Unit Pond 以及 Plum 除外，查 Lime 的重量",
        "Omit both Unit Pond and Plum, show Lime weight",
        "Lime weight, Unit Pond and Plum excluded",
        "Unit Pond 和 Lime，只看 Lime 的重量",
    ):
        assert specs(q) == {("Lime", "32g")}, q
    for q in (
        "Lime、Unit Pond 以及 Plum 的重量",
        "Lime 和 Unit Pond 以及 Plum 请不要返回毛重，查产品重量",
        "Lime、Unit Pond 和 Plum 也别返回毛重，查产品重量",
        "Lime 和 Unit Pond 以及 Plum 不要返回毛重，查产品重量",
        "Compare the weights of both Lime and Unit Pond, and Plum",
    ):
        assert specs(q) == WEIGHTS | {("Plum", "57g")}, q
    assert specs("Lime 和 Plum 的重量，Unit Pond 不要返回") == {("Lime", "32g"), ("Plum", "57g")}
    assert specs("Lime、Unit Pond 和 Plum，只看 Lime 和 Unit Pond 的重量") == WEIGHTS
    assert not specs("Unit Pond 和 Plum 不要返回，只查 Unit Pond 的重量")


@pytest.mark.parametrize(
    "cue,group",
    [
        ("都不要列出来", "Unit Pond 和 Plum"),
        ("请别列", "Unit Pond 和 Plum"),
        ("都不列出", "Unit Pond 和 Plum"),
        ("都不要列进去", "Unit Pond 和 Plum"),
        ("都不要列在结果里", "Unit Pond 和 Plum"),
        ("都不要显示在结果里", "Unit Pond 和 Plum"),
        ("请忽略", "Unit Pond 和 Plum"),
        ("请略去", "Unit Pond 和 Plum"),
        ("please leave out", "Unit Pond and Plum"),
        ("please ignore", "Unit Pond and Plum"),
        ("please omit", "Unit Pond and Plum"),
        ("do not include", "Unit Pond and Plum"),
        ("do not list", "Unit Pond and Plum"),
    ],
)
def test_exclusion_actions_apply_to_the_whole_group(three_products, cue, group):
    lime = {("Lime", "32g")}
    assert three_products(f"查 Lime 重量，{group} {cue}") == lime
    assert three_products(f"{cue} {group}，查 Lime 重量") == lime
    assert three_products(f"Lime weight, {cue} {group}") == lime
    assert three_products(f"Lime 的重量是多少？{cue} {group}") == lime
    assert not three_products(f"{cue} {group}，只看 Plum 的重量")


def test_list_complements_do_not_exclude_positive_targets(three_products):
    for q in (
        "分别列出 Lime 和 Unit Pond 的重量",
        "Lime 和 Unit Pond 不要列出毛重，查产品重量",
        "Lime 和 Unit Pond 请忽略毛重，查产品重量",
        "What is the weight of not only Lime but also Unit Pond?",
    ):
        assert three_products(q) == WEIGHTS


@pytest.mark.parametrize(
    ("question", "value"),
    [
        ("How much flash is on the {}?", "13MB"),
        ("How much flash does {} come with?", "13MB"),
        ("How much internal flash does the {} have?", "13MB"),
        ("What is the actual weight of {} in grams?", "13g"),
        ("{} 实际有多少板载 Flash？", "13MB"),
        ("{} 的 实际 的 重量是多少？", "13g"),
    ],
)
def test_compound_subject_and_modifier_order(specs, question, value):
    assert specs(question.format("Unit Pond")) == {("Unit Pond", value)}
    for unknown in ("phantom pond", "unlisted board", "ghostboard"):
        assert not specs(question.format(unknown)), unknown


@pytest.mark.parametrize(
    "cues,joiners",
    [
        (
            (
                "跳过",
                "略过",
                "避开",
                "去掉",
                "移除",
                "删掉",
                "不包含",
                "不含",
                "不要包含",
                "不需要",
                "不用列",
                "忽略",
            ),
            ("和", "与", "以及", "和 the"),
        ),
        (
            (
                "skip",
                "ignore",
                "omit",
                "leave out",
                "leave off",
                "drop",
                "remove",
                "exclude",
                "without",
                "do not include",
                "not include",
                "except",
            ),
            ("and", "and the"),
        ),
    ],
)
def test_model_group_polarity(three_products, cues, joiners):
    for verb in cues:
        for join in joiners:
            group = f"Unit Pond {join} Plum"
            cue = f"please {verb}" if verb.isascii() else f"请{verb}"
            for question in (
                f"查 Lime 重量，{cue} {group}",
                f"Lime weight, {cue} {group}",
                f"{cue} {group}；查 Lime 重量",
                f"{group} {cue}，查 Lime 重量",
                f"Lime weight, {group} {cue}",
            ):
                assert three_products(question) == {("Lime", "32g")}, question


def test_model_operator_boundaries(three_products):
    lime = {("Lime", "32g")}
    for q in (
        "查 Lime 重量，请也都一起全部均跳过 Unit Pond 和 Plum",
        "查 Lime 重量，Unit Pond 与 Plum 均全部一起都也请移除",
        "请跳过 Unit Pond 和 Plum。查 Lime 重量",
        "Unit Pond 以及 Plum 都请略过；查 Lime 重量",
        "Lime weight, Unit Pond and Plum should both be skipped",
        "Lime weight, please leave off both the Unit Pond and the Plum",
        "Lime weight, Unit Pond and Plum should be left off",
        "Lime weight, Unit Pond and Plum must not be included",
        "查 Lime 重量，请把 Unit Pond 和 Plum 都跳过",
        "Lime weight please skip Unit Pond and Plum",
        "Lime weight without Unit Pond and Plum",
    ):
        assert three_products(q) == lime, q
    for q in (
        "请分别列出 Lime 和 Unit Pond 以及 Plum 的重量",
        "Lime 和 Unit Pond 以及 Plum 的重量，不含包装",
        "Compare the weights of not only Lime but also Unit Pond and Plum",
        "Compare Lime and Unit Pond and Plum weight without packaging",
        "Lime weight, do not skip Unit Pond and Plum",
        "除了 Lime 还要 Unit Pond 和 Plum 的重量",
    ):
        assert three_products(q) == WEIGHTS | {("Plum", "57g")}, q
    assert not three_products("请跳过 Lime 与 Unit Pond，只看 Lime 重量")
