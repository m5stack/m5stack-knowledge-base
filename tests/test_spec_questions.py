"""Bilingual local HTTP requests with distinct owners, conditions and evidence types."""

import pytest

from tests.test_knowledge import SPEC
from tests.test_models import seed

POND = "Unit Pond"
RANGE = "0–500 g"
BATTERY = "开机：仅电池供电时，按下按键。"
USB = "开机：仅 USB 供电时，按下蓝色按键。"


def product(store, name=POND, grams=13, hardware="v1.0", extra=""):
    seed(
        store,
        SPEC + f"| 产品重量 | {grams}g |\n| Flash | {grams}MB |\n" + extra,
        key=name.lower().replace(" ", "-"),
        product=name,
        version="2.0",
        hardware_version=hardware,
    )


@pytest.fixture(params=["search", "facts"])
def check(client, key, request):
    headers = key(scopes=["search"], search_collections=["products-docs"])

    def verify(q, expected=None, *, owner=POND, line=None, ambiguous=False):
        body = {"q": q, "mode": request.param, "retrieval": "local"}
        r = client.post("/api/v1/search", headers=headers, json=body).raise_for_status().json()
        if ambiguous:
            assert r["outcome"] == "ambiguous" and not r["results"], (q, r)
            return
        # Operating instructions are passages and cannot be used as structured facts.
        if expected is None or (line and request.param == "facts"):
            assert r["outcome"] in {"not_found", "insufficient_evidence"} and not r["results"], (q, r)
            return
        assert r["outcome"] == "found" and r["total"] == 1, (q, r)
        (item,) = r["results"]
        assert item["product"] == owner and item["snippet" if line else "value"] == expected, (q, r)
        if expected == RANGE:
            assert item["key"] != "product_weight" and item["matched_key"] == "weighing_capacity", q
        if line:
            assert item["citation"]["line_start"] == item["citation"]["line_end"] == line, (q, r)

    return verify


CAPACITY = (
    "What is the maximum weight that can be measured by Unit Pond?",
    "What is the maximum weight measurable by Unit Pond?",
    "What is the weight measurement range of Unit Pond?",
    "How much weight can the Unit Pond measure?",
    "Unit Pond 能测量的最大重量是多少？",
    "Unit Pond 可测的最大重量是多少？",
    "What is the maximum weight that can be weighed by Unit Pond?",
    "How much weight can be measured with Unit Pond?",
    "What weight can the Unit Pond weigh?",
    "How many grams can the Unit Pond measure?",
    "What is the maximum mass that Unit Pond can measure?",
    "Unit Pond weight it can measure",
    "Unit Pond measurement range",
    "Unit Pond measurement capacity",
    "Unit Pond weighing range",
    "Unit Pond weighing capacity",
    "Unit Pond 量程是多少？",
    "Unit Pond 称量范围",
    "Unit Pond 最大称量",
    "Unit Pond 最大称量重量",
    "Unit Pond 最大称重",
    "Unit Pond 称重量程",
    "Unit Pond 最大称量量程",
    "Unit Pond 可测最大重量",
    "Unit Pond 能称重的最大重量",
    "Unit Pond 能测量多重？",
    "Unit Pond 最大可以称量多少克？",
    "Unit Pond 重量测量范围是多少？",
    "Unit Pond 最多能测多少克？",
    "Unit Pond 最大可测物体重量是多少？",
    "Unit Pond 能测量的物品最大重量是多少？",
    "Unit Pond 测量重量的范围是多少？",
    "What is the measurement range of the Unit Pond?",
    "What is the maximum weight that Unit Pond is able to measure?",
    "What is the maximum weight Unit Pond can accurately measure?",
    "What is the maximum measurable weight of Unit Pond?",
    "What is the maximum weight that is measurable with Unit Pond?",
    "How much weight can be accurately weighed by Unit Pond?",
    "What is the weight range of Unit Pond?",
    "What is the upper limit of the weight range of Unit Pond?",
    "What is the lower limit of the weight range of Unit Pond?",
    "What is the weighing range of Unit Pond?",
    "What is the upper limit of the weighing range of Unit Pond?",
    "How much weight can I measure with Unit Pond?",
    "How many grams can we measure with Unit Pond?",
    "How much can I weigh with Unit Pond?",
    "How much weight may I measure with Unit Pond?",
    "How heavy an object can I measure with Unit Pond?",
    "Unit Pond 能测量的物体有多重？",
    "Unit Pond 可以测的物体有多重？",
    "Unit Pond 可以测量的物体重量是多少？",
    "Unit Pond 能测多重的物体？",
    "Unit Pond 能称的物品有多重？",
    "Unit Pond 可以测量的物体能有多重？",
    "Unit Pond 能称的物件有多重？",
    "Unit Pond 能测量的物体到底有多重？",
    "Unit Pond 所测物体有多重？",
    "Unit Pond 可测的物品有多沉？",
    "What is the max weight I can measure with Unit Pond?",
    "What is the largest weight Unit Pond can weigh?",
    "Unit Pond 可称的东西最多有多重？",
    "Unit Pond 被测物体有多重？",
    "Unit Pond 的被测物体最重有多少克？",
    "Unit Pond 称重下限是多少？",
    "Unit Pond 重量测量下限是多少？",
)


@pytest.mark.parametrize("source", ["mass", "load", "scale"])
def test_weighing_requires_a_measurement(store, check, source):
    extra = "" if source == "mass" else "| 最大负载 | 7 kg |\n"
    if source == "scale":
        extra += f"| 称量范围 | {RANGE} |\n"
    product(store, extra=extra)
    for q in CAPACITY:
        check(q, RANGE if source == "scale" else None)
    check("Unit Pond 标称重量是多少克？", "13g")
    check("Unit Pond 的实测重量是多少？", "13g")
    check("How much weight can the ghostboard measure?")
    check("What is the maximum weight ghostboard can measure?")
    check("What is the weight range of Unit Pond and ghostboard?")
    check("How much weight can I measure with Unit Pond and ghostboard?")
    check("What is the weight of Unit Pond?", "13g")
    check("Unit Pond 最大承重", "7 kg" if source != "mass" else None)


SUBJECTS = (
    ("请问 {} 本身有多重？", "13g"),
    ("{} 这款模块的重量是多少？", "13g"),
    ("How much does {} itself weigh?", "13g"),
    ("How much flash is built into {}?", "13MB"),
    ("How much flash is {} equipped with?", "13MB"),
    ("请问 {} 上有多少 Flash？", "13MB"),
    ("{} 这款产品的重量是多少？", "13g"),
    ("How much flash is on {}?", "13MB"),
    ("{} 的实际重量是多少？", "13g"),
    ("How much does the {} board weigh?", "13g"),
    ("How much flash memory does {} offer?", "13MB"),
    ("What is the weight of one {}?", "13g"),
    ("What is the listed weight of {}?", "13g"),
    ("{} 自己到底有多重？", "13g"),
    ("{} 这台设备本身有多少板载闪存？", "13MB"),
    ("How much flash comes with the {} module?", "13MB"),
    ("How much flash is fitted to the {} board?", "13MB"),
    ("How much flash is included with {}?", "13MB"),
    ("How much flash does {} ship with?", "13MB"),
    ("How much does {} weigh on its own?", "13g"),
    ("请问 {} 上一共配备了多少 Flash？", "13MB"),
    ("{} 这个模组的自身重量是多少？", "13g"),
    ("{} 板上有多大的 Flash？", "13MB"),
)


@pytest.mark.parametrize("name", [POND, "ghostboard", "unknown_board", "ghost_board", "phantom board"])
def test_subject_in_a_single_product_catalog(store, check, name):
    product(store)
    for template, value in SUBJECTS:
        check(template.format(name), value if name == POND else None)


def test_register_symbols_do_not_request_board_fields(store, check):
    product(store)
    check("Unit Pond 普通模式 FLASH_SIZE，地址 2，默认值应为 1")
    check("Unit Pond 普通模式 FLASH_SIZE，地址 2×3，默认值应为 1")
    check("Unit Pond Flash", "13MB")


BASIC = (
    ("How much does {} weigh exactly?", "32g"),
    ("What is the listed weight of {}?", "32g"),
    ("How much flash memory does {} offer?", "32MB"),
    ("What are the physical dimensions of {}?", "32×20×8mm"),
    ("Which MCU does {} use?", "ESP32-S3"),
    ("How much does the {} board weigh?", "32g"),
    ("What is the weight of one {}?", "32g"),
    ("What are the overall dimensions of the {} module?", "32×20×8mm"),
    ("What is the specified weight of {} in grams?", "32g"),
    ("{} 的重量是多少？", "32g"),
    ("{} 板载 Flash 有多大？", "32MB"),
    ("{} 外形尺寸是多少？", "32×20×8mm"),
    ("{} 用的 MCU 是什么？", "ESP32-S3"),
    ("请问 {} 搭载的是哪款 MCU？", "ESP32-S3"),
    ("What is the official weight of {}?", "32g"),
    ("Which MCU powers {}?", "ESP32-S3"),
)


@pytest.mark.parametrize("name", ["Lime", "DemoS3", "ProbeX7"])
def test_basic_bilingual_specs(store, check, name):
    product(store)
    product(store, name, 32, "v2.0", "| 产品尺寸 | 32×20×8mm |\n| MCU | ESP32-S3 |\n")
    for template, value in BASIC:
        check(template.format(name), value, owner=name)
        check(template.format("ghostboard"))
    check(f"What is the weight of {name} and ghostboard?")
    check(f"请问 {name} 和 ghostboard 这款模块各自的重量？")


def test_exclusion_modifiers_are_local_to_a_whole_group(store, check):
    product(store)
    product(store, "Lime", 32, "v2.0")
    product(store, "Plum", 57, "v3.0")
    for group, suffixes, request in [
        (
            "Unit Pond 和 Plum",
            (
                "也请不要返回",
                "都请不要返回",
                "请全部排除",
                "都不用返回",
                "请均不返回",
                "全部一起请排除",
                "也请都别返回",
                "均请一起不用返回",
            ),
            "查 Lime 重量",
        ),
        (
            "Unit Pond and Plum",
            (
                "should be excluded",
                "should not be returned",
                "excluded",
                "do not return",
                "omit",
                "exclude",
            ),
            "Lime weight",
        ),
    ]:
        for suffix in suffixes:
            for q in (
                f"{request.removeprefix('查 ')}，{group} {suffix}",
                f"{group} {suffix}，{request}",
            ):
                check(q, "32g", owner="Lime")
    check("Lime weight, Unit Pond and Plum should be excluded", "32g", owner="Lime")
    check("Lime 重量，Lime 和 Plum 也请不要返回", ambiguous=True)


def test_independent_revision_requirements(store, check):
    product(store)
    product(store, "Lime", 32, "v2.0")
    for condition, good, bad in [
        ("资料版本要求为 {} 的重量", "2.0", "9.9"),
        ("document version is equal to {} weight", "2.0", "9.9"),
        ("HW ver. {} weight", "1.0", "2.0"),
        ("的硬件修订版为 {}，重量多少？", "1.0", "2.0"),
        ("硬件版本号为 1.0，资料版本要求为 {} 的重量", "2.0", "9.9"),
        ("文档修订版要求等于 {} 的重量", "2.0", "1.0"),
        ("document ver. should equal {} weight", "2.0", "1.0"),
        ("hardware revision is equal to {} weight", "1.0", "2.0"),
        ("rev. {} weight", "1.0", "2.0"),
        ("硬件版本号需为 {} 的重量", "1.0", "2.0"),
    ]:
        check("Unit Pond " + condition.format(bad))
        check("Unit Pond " + condition.format(good), "13g")
    check("硬件版本应为 2.0 的重量", "32g", owner="Lime")
    for invalid in (
        "资料版本不低于 2.0",
        "文档版本为未知",
        "HW ver. at least 1.0",
        "document version is pending",
        "硬件修订版恰好对应 1.0",
        "资料版本为 2.0+1",
        "硬件版本 1.0 文档版本大约是 2.0",
        "资料版本要求为",
        "硬件版本为 1.0 或 2.0",
        "硬件版本为 1.0 以上",
        "document version 2.0 or later",
    ):
        check(f"Unit Pond {invalid} 的重量")


@pytest.mark.parametrize(
    "battery,usb,usb_line",
    [
        (BATTERY, None, None),
        (None, USB, 10),
        (BATTERY, USB, 11),
        (BATTERY, USB, 12),
        (BATTERY, "开机：USB 供电时，按住按键。", 11),
    ],
    ids=["battery", "usb", "both", "paragraphs", "plain_usb"],
)
def test_power_conditions_bind_to_the_requested_line(store, check, battery, usb, usb_line):
    separator = "\n\n" if usb_line == 12 else "\n"
    text = separator.join(line for line in (battery, usb) if line)
    product(store, extra="| 电池容量 | 180mAh |\n\n## 开关机说明\n\n" + text)
    for q in (
        "Unit Pond 只用 USB 线供电，如何开机？",
        "Unit Pond 只用 USB 线供电时如何开机？",
        "Unit Pond 只连 USB，如何开机？",
        "Unit Pond 在 USB 供电下如何开机？",
        "Unit Pond 仅靠 USB 线供电，怎么开机？",
        "Unit Pond 仅用 USB 数据线供电时，如何开机？",
        "Unit Pond 只用USB供电如何开机？",
        "Unit Pond 只连着 USB 线如何开机？",
        "Unit Pond 只用 USB 充电线供电怎么开机呀？",
        "Unit Pond 在 USB 供电下开机的步骤是什么？",
        "Unit Pond 开机的步骤是什么？只靠 USB 线供电",
        "Unit Pond 在只靠 USB 供电时，怎么开机？",
        "Unit Pond 无电池，只靠 USB 供电，怎么开机？",
        "Unit Pond 只接 USB 怎么开机？",
        "Unit Pond 只接 USB 供电时如何开机？",
        "Unit Pond 只靠 USB 供电的情况下如何开机？",
        "Unit Pond 只靠 USB 供电，怎么开机？",
        "Unit Pond 如果仅用 USB 供电，如何开机？",
        "Unit Pond 在只使用 USB 供电的情况下如何开机？",
        "Unit Pond 如果没有电池，只接 USB 时怎么开机？",
        "Unit Pond 在仅接 USB 时怎样开机？",
        "Unit Pond 当仅使用 USB 供电时，怎么开机？",
        "Unit Pond 如果只靠 USB 供电的话，怎么开机？",
        "Unit Pond 在只接 USB 供电的条件下怎么开机？",
    ):
        check(q, usb, line=usb_line)
    for q in (
        "Unit Pond 通过特殊转换器接 USB 供电，如何开机？",
        "Unit Pond 在未知电源供电下如何开机？",
        "Unit Pond 只连 USB 转接头，如何开机？",
        "Unit Pond 使用外接电源供电如何开机？",
        "Unit Pond 只连 USB 转接头，开机该按哪个键？",
        "Unit Pond 只连 USB 转接头，开机时该怎么操作？",
        "Unit Pond 只连 USB 转换器，开机的步骤是什么？",
        "Unit Pond 只插外部电源，开机用哪个按键？",
    ):
        check(q)
    for q in (
        "Unit Pond 只靠电池供电，怎么开机？",
        "Unit Pond 仅电池时如何开机？",
        "Unit Pond 在电池供电下如何开机？",
    ):
        check(q, battery, line=10)


MEASUREMENTS = (
    "Unit Pond 能测到的最大重量是多少？",
    "Unit Pond 最多能测出多重的物体？",
    "Unit Pond 能测量的物体最重是多少克？",
    "Unit Pond 能测的物件最多有多少克？",
    "Unit Pond 最大可测物体重量",
    "Unit Pond 的称重量程",
    "Unit Pond 量程上限是多少？",
    "Unit Pond 的量程下限",
    "Unit Pond 量程上限是多少克？",
    "Unit Pond 的最大量程是多少克？",
    "Unit Pond 最多能测多少？",
    "How much can I measure with Unit Pond?",
    "Unit Pond 能称多少？",
    "Unit Pond 最多可称多少？",
    "Unit Pond 最重能称多少克？",
    "What is the heaviest weight I can measure with Unit Pond?",
    "What is the heaviest object that Unit Pond can weigh?",
    "What's the heaviest I can weigh with Unit Pond?",
    "How heavy an item can you measure with Unit Pond?",
    "What is the maximum weight I can weigh using Unit Pond?",
    "How many grams can Unit Pond measure?",
    "What is the weight range of Unit Pond?",
    "What is the weighing range of Unit Pond?",
    "What is the heaviest load that can be measured by Unit Pond?",
    "How much weight can be weighed on Unit Pond?",
)


@pytest.mark.parametrize("source", ["mass", "load", "scale", "non_mass"])
def test_measurement_roles_and_evidence(store, check, source):
    extra = "| 最大负载 | 7 kg |\n" if source == "load" else ""
    if source in {"scale", "non_mass"}:
        extra += f"| 称量范围 | {RANGE if source == 'scale' else '0–500 mV'} |\n"
    product(store, extra=extra)
    wanted = RANGE if source == "scale" else None
    for q in MEASUREMENTS:
        check(q, wanted)
    # Change both the measuring verb and the order of the quantity and the limit.
    for verb in ("测到", "测出", "测得", "测量", "量出", "称出"):
        for clause in ("最多能{}多重的东西", "可{}的物体最重有几克", "最大重量能{}多少"):
            check(f"Unit Pond {clause.format(verb)}？", wanted)
    for q in ("标称重量", "实测重量", "产品重量", "实际净重"):
        check(f"Unit Pond {q}是多少克？", "13g")
    check("How much does Unit Pond weigh?", "13g")
    check("What is the measured weight of Unit Pond?", "13g")
    check("What is the measured weight of ghostboard?")
    check("Unit Pond 最大承重", "7 kg" if source == "load" else None)
    check("Unit Pond 最大负载", "7 kg" if source == "load" else None)
    check("What is the heaviest weight I can measure with Unit Pond and ghostboard?")
    check("What is the heaviest weight ghostboard can measure with Unit Pond?")


PLAIN_USB = "开机：USB 供电时，按住按键。"
DUAL = "开机：必须同时使用电池和 USB 供电，按住按键。"
POWER_QUERIES = (
    "Unit Pond 只靠 USB 供电，怎么开机？",
    "Unit Pond 只接 USB 怎么开机？",
    "Unit Pond 无电池，只靠 USB 供电，怎么开机？",
    "Unit Pond 只用 USB 线供电，如何开机？",
    "Unit Pond 只连 USB 怎么开机？",
    "Unit Pond 在 USB 供电下如何开机？",
    "Unit Pond 仅由 USB 供电时如何开机？",
    "Unit Pond 插上 USB 线怎么开机？",
    "Unit Pond 仅靠 USB 怎么开机？",
    "Unit Pond 只用 USB 线供电时如何开机？",
    "Unit Pond 仅插上 USB 数据线怎么开机？",
    "Unit Pond 单靠 USB 供电时怎样开机？",
    "Unit Pond 只接 USB，不接电池怎么开机？",
    "Unit Pond 仅靠 USB 供电，不需要电池怎么开机？",
    "Unit Pond 只连USB，没电池怎么开机？",
    "Unit Pond 单独使用 USB 供电时如何开机？",
    "Unit Pond 没有电池，接上 USB 线后怎么开机？",
    "How do I turn on Unit Pond using only USB power?",
    "How do I turn on Unit Pond when powered by USB alone?",
)


@pytest.mark.parametrize(
    "second",
    [
        None,
        PLAIN_USB,
        DUAL,
        "开机：USB 供电时仍需要电池，按住按键。",
        "开机：USB 供电时，按住按键。仍需要电池。",
        "开机：必须同时使用 USB 和电池供电，按住按键。",
        "开机：没有 USB 供电时，按住按键。",
    ],
    ids=["battery", "usb", "dual", "requires_battery", "caveat", "reverse_dual", "no_usb"],
)
def test_supply_constraints_apply_to_one_direction(store, check, second):
    text = BATTERY + ("\n" + second if second else "")
    product(store, extra="| 电池容量 | 180mAh |\n\n## 开关机说明\n\n" + text)
    for q in POWER_QUERIES:
        check(q, PLAIN_USB if second == PLAIN_USB else None, line=11)
    check("Unit Pond 只用电池供电怎么开机？", BATTERY, line=10)
    for clause in ("同时使用电池和 USB 供电", "USB 和电池同时供电"):
        check(f"Unit Pond {clause}怎么开机？", second if second and "同时" in second else None, line=11)
    for q in (
        "Unit Pond 无电池，只用电池供电怎么开机？",
        "Unit Pond 只用 USB 和电池供电怎么开机？",
        "Unit Pond 插上 USB 转接器怎么开机？",
        "Unit Pond 仅由未知供电模块供电时如何开机？",
        "Unit Pond 和 ghostboard 只接 USB，不用电池怎么开机？",
    ):
        check(q)
