"""Generic questions against synthetic, mutually distinguishable spec cells."""

import sqlite3

import pytest

from kb import knowledge
from kb.packaging import CUES
from kb.parsers_facts import requested_keys

PRODUCT = "product_weight"
GROSS = "gross_weight"
SIZE = "dimensions"
BOX = "package_size"
VALUES = {PRODUCT: "41g", GROSS: "75g", SIZE: "29 x 31 x 8 mm", BOX: "65 x 40 x 23 mm"}
CN = ("产品重量", "毛重", "产品尺寸", "包装尺寸")
EN = ("Net weight", "Shipping weight", "Product dimensions", "Package size")


@pytest.fixture
def query():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    knowledge.init_index(db)

    def run(q, *, labels=CN, omit=(), extra=(), section="", mode="facts", **params):
        table = "## 规格参数\n| 项目 | 参数 |\n| --- | --- |\n"
        cells = [(k, VALUES[v]) for k, v in zip(labels, VALUES, strict=True) if v not in omit]
        table += "".join(f"| {k} | {v} |\n" for k, v in [*cells, *extra])
        page = {
            "product": "Meter23",
            "asset_id": "one",
            "doc_id": "page",
            "revision": 1,
            "collection": "products-docs",
            "path": "test.md",
        }
        knowledge.publish(db, page, knowledge.parse(page, (table + section).encode()))
        return knowledge.query(db, [page], {"q": "Meter23 " + q, **params}, mode)

    try:
        yield run
    finally:
        db.close()


@pytest.mark.parametrize("contains", (True, False))
def test_ask_what_is_in_the_box_requires_that_list(query, contains):
    section = "\n## 包装内容\n- Meter23 主机\n" + ("- 电池 x 1\n" if contains else "")
    result = query("随附电池吗", mode="search", extra=[("电池", "350mAh")], section=section)
    if contains:
        hit = result["results"][0]
        assert "电池 x 1" in hit["snippet"] and "350mAh" not in hit["snippet"]
    else:
        assert not result["results"] and result["outcome"] == "insufficient_evidence"


@pytest.mark.parametrize(
    "q,wanted",
    [
        ("产品有多沉", [PRODUCT]),
        ("不含外包装是多少克", [PRODUCT]),
        ("去掉纸盒后有多重", [PRODUCT]),
        ("拆封以后机身的净重", [PRODUCT]),
        ("不算包装的重量", [PRODUCT]),
        ("扣除包装后的重量", [PRODUCT]),
        ("机身重量有多大", [PRODUCT]),
        ("我要寄快递，净重多少", [PRODUCT]),
        ("重多少克（去盒）", [PRODUCT]),
        ("带盒发快递有多沉", [GROSS]),
        ("一盒多少克", [GROSS]),
        ("快递寄出时有多重", [GROSS]),
        ("产品含包装的重量", [GROSS]),
        ("净重和毛重", [PRODUCT, GROSS]),
        ("重量含包装/不含包装", [PRODUCT, GROSS]),
        ("长×宽×高（不带包装）", [SIZE]),
        ("去盒后的外形尺寸", [SIZE]),
        ("装盒后的三围", [BOX]),
        ("纸箱有多大", [BOX]),
        ("快递包装长、宽、高分别多少", [BOX]),
        ("包装尺寸和净重", [PRODUCT, BOX]),
        ("机身重量包装尺寸", [PRODUCT, BOX]),
        ("主机尺寸和打包后的重量", [SIZE, GROSS]),
        ("不含包装，重量、尺寸分别是多少", [PRODUCT, SIZE]),
        ("含包装的重量和长宽高", [GROSS, BOX]),
        ("打包后多大多重", [GROSS, BOX]),
        ("带盒多重、多大", [GROSS, BOX]),
        ("含包装的总重和尺寸", [GROSS, BOX]),
        ("含与不含包装，尺寸和重量都列出", list(VALUES)),
        ("不含/含包装的总重", [PRODUCT, GROSS]),
        ("本体和包装的重量与尺寸", list(VALUES)),
        ("产品重量、毛重、产品尺寸、包装尺寸", list(VALUES)),
        ("只问产品重量，不要毛重", [PRODUCT]),
        ("How much does it weigh out of the box?", [PRODUCT]),
        ("What is the weight excluding the packaging?", [PRODUCT]),
        ("shipping weight", [GROSS]),
        ("how heavy is it with the retail box?", [GROSS]),
        ("net and gross weight", [PRODUCT, GROSS]),
        ("size and weight without packaging", [PRODUCT, SIZE]),
        ("packaged weight and dimensions", [GROSS, BOX]),
        ("dimensions and weight including the box", [GROSS, BOX]),
        ("unit weight and shipping dimensions", [PRODUCT, BOX]),
        ("length, width and height of the box", [BOX]),
        ("weight with and without packaging", [PRODUCT, GROSS]),
        ("weight without and with packaging", [PRODUCT, GROSS]),
        ("unpacked and packed dimensions and weights", list(VALUES)),
    ],
)
def test_bind_role_and_quantity_without_crossing_citations(query, q, wanted):
    assert set(requested_keys(q, "")) == set(wanted)
    for mode in ("facts", "search"):
        labels = EN if mode == "search" else CN
        result = query(q, mode=mode, labels=labels)
        assert result["outcome"] == "found" and result["total"] == len(wanted)
        actual = {r["key"]: r for r in result["results"]}
        assert set(actual) == set(wanted)
        for k, row in actual.items():
            index = list(VALUES).index(k)
            assert (row["attribute"], row["value"]) == (labels[index], VALUES[k])
            assert row["citation"]["line_start"] == row["citation"]["line_end"] == 4 + index


@pytest.mark.parametrize(
    "q,omit,found",
    [
        ("不含包装多少克", PRODUCT, []),
        ("含外盒多重", GROSS, []),
        ("产品的长宽高", SIZE, []),
        ("包装尺寸", BOX, []),
        ("净重和毛重", GROSS, [PRODUCT]),
        ("包装尺寸和重量", BOX, [GROSS]),
    ],
)
def test_absent_counterpart_is_not_replaced(query, q, omit, found):
    for mode in ("facts", "search"):
        answer = query(q, mode=mode, omit=[omit])
        assert answer["outcome"] == "insufficient_evidence"
        assert answer["coverage"]["missing_attributes"] == {"Meter23": [omit]}
        assert [row.get("key") for row in answer["results"] if row["type"] == "fact"] == found


@pytest.mark.parametrize(
    "q",
    [
        "盒子里有什么配件",
        "包装内容清单",
        "包装内有多少个螺丝",
        "包装盒本身的重量",
        "包装中配件的尺寸和重量",
        "螺母尺寸",
        "镜头重量",
        "包装附带的网线多重",
        "USB 插头尺寸",
        "充电线尺寸",
        "weight of the included charger",
        "plug dimensions",
        "电池大小",
        "芯片封装尺寸",
        "引脚尺寸图",
        "去皮后最多能称多少克",
        "最多可以称重多少克",
        "能抓起多重的东西",
        "多重保护功能",
        "weight of the empty box",
        "what weight can it lift?",
        "weight capacity",
        "weight with and without battery",
        "重量含/不含电池",
        "shipping rates based on weight",
        "计费重量",
        "display size",
        "file size",
    ],
)
def test_mentioning_a_box_or_another_physical_object_is_not_a_product_measurement(query, q):
    assert not set(requested_keys(q, "")) & CUES.keys()
    # Even literal 重量/尺寸 labels must not become an accessory measurement.
    for mode in ("facts", "search"):
        answer = query(q, mode=mode, labels=("重量", "毛重", "尺寸", "包装尺寸"))
        assert not any(r.get("key") in CUES for r in answer["results"])


def test_bare_mass_still_requires_an_explicit_source(query):
    assert query("裸机有多重")["outcome"] == "insufficient_evidence"
    answer = query("裸机有多重", labels=("裸机重量", *CN[1:]))
    assert [row["attribute"] for row in answer["results"]] == ["裸机重量"]


def test_avoid_global_suppression_of_independent_subjects(query):
    for q, wanted in [
        ("最大承重和产品自重", {"payload", PRODUCT}),
        ("毛重与最大承重", {"payload", GROSS}),
        ("机身尺寸和螺丝尺寸", {"accessory_size", SIZE}),
        ("包装尺寸和螺丝尺寸", {"accessory_size", BOX}),
    ]:
        result = query(q, extra=[("最大负载", "3 kg"), ("螺丝尺寸", "4 mm")])
        assert result["outcome"] == "found" and result["total"] == 2
        assert {r.get("matched_key", r["key"]) for r in result["results"]} == wanted


def test_explicit_attribute_and_conflicts_are_preserved(query):
    answer = query("不含包装的重量", attribute="包装尺寸")
    assert [row["key"] for row in answer["results"]] == [BOX]
    conflict = query("不含包装的重量", extra=[("净重", "43g")])
    assert conflict["outcome"] == "conflict"
    assert [r["value"] for r in conflict["results"]] == ["41g", "43g"]


@pytest.mark.parametrize(
    "question",
    [
        "最大可以称量多少克？",
        "最多能称量几公斤？",
        "称量范围是多少克？",
        "可以称多重的东西？",
        "最大称量重量",
        "最大可称重量",
        "maximum weight it can measure?",
        "maximum weight it can weigh",
        "max weight it can measure",
        "maximum load it can measure",
        "largest weight it can weigh",
        "how much weight can it measure?",
        "how much can it weigh?",
        "weighing capacity",
        "measurement capacity",
        "can weigh up to",
    ],
)
def test_weighing_capacity_is_not_the_device_mass(query, question):
    assert not set(requested_keys(question, "")) & CUES.keys()
    for mode in ("facts", "search"):
        missing = query(question, mode=mode, extra=[("最大负载", "7 kg")])
        assert missing["outcome"] in {"not_found", "insufficient_evidence"}
        assert not missing["results"]
        result = query("标称重量是多少克？", mode=mode)
        assert [r["value"] for r in result["results"]] == ["41g"]


@pytest.mark.parametrize("mode", ["facts", "search"])
def test_weighing_range_requires_its_own_measurement(query, mode):
    cells = [("最大负载", "7 kg"), ("称量范围", "0–500 g")]
    for q, value in [
        ("maximum weight it can measure?", "0–500 g"),
        ("最大称量重量", "0–500 g"),
        ("最大承重", "7 kg"),
        ("How much does it weigh?", "41g"),
    ]:
        result = query(q, mode=mode, extra=cells)
        assert result["outcome"] == "found"
        assert [row["value"] for row in result["results"]] == [value]
    assert not query("最大称量重量", mode=mode, extra=[("称量范围", "7 kg·cm")])["results"]
    for phrase in ("product weight and maximum weight it can measure", "weight range and net weight"):
        both = query(phrase, mode=mode, extra=cells)
        assert both["outcome"] == "found"
        assert {row["value"] for row in both["results"]} == {"41g", "0–500 g"}


@pytest.mark.parametrize("mode", ["search", "facts"])
def test_weighing_limits_and_units_remain_distinct(query, mode):
    for bound, direction, value in [("上限", "upper", "500 g"), ("下限", "lower", "5 g")]:
        q = f"what is the {direction} limit of the weight range?"
        cells = [("称量上限", "500 g"), ("称量下限", "5 g")]
        answer = query(q, mode=mode, extra=cells)
        assert answer["outcome"] == "found"
        assert [(r["attribute"], r["value"]) for r in answer["results"]] == [("称量" + bound, value)]
        assert not query(q, mode=mode, extra=[("Weight range", "7 kg·cm")])["results"]
        result = query(q, mode=mode, extra=[("Weight range", "0–500 g")])
        assert [r["value"] for r in result["results"]] == ["0–500 g"]
