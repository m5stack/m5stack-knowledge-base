"""Only an explicit partial-model hint can disambiguate an exact base name."""

from copy import deepcopy

import pytest

from kb import originals, variants, worker
from kb.db import transaction


def entry(product, sku, **extra):
    return {
        "collection": "products-docs",
        "product": product,
        "series": "仪表",
        "sku": sku,
        "revision": 1,
        **extra,
    }


GAUGES = ["Unit Gauge", "Unit Gauge-Data", "Unit Gauge-Lite"]
HATS = ["Hat X8", "Hat X8 v1.1"]
ROWS = [entry(name, f"Z14{i}") for i, name in enumerate([*GAUGES, *HATS, "Unit Orbit", "Unit Orbit2"])]


@pytest.mark.parametrize(
    "hint,names",
    [
        ("Unit Gauge 的尾号磨掉了", GAUGES),
        ("只能辨认出 Gauge，看不到后面的字母", GAUGES),
        ("ＧＡＵＧＥ 系列，图片上的型号不完整", GAUGES),
        ("记不清是哪个版本的 Gauge", GAUGES),
        ("Gauge 可能带 -Lite", [GAUGES[0], GAUGES[2]]),
        ("Unit Gauge 不确定是不是 Lite 版", [GAUGES[0], GAUGES[2]]),
        ("只看得清 Gauge，后面好像是 -Data", GAUGES[:2]),
        ("Gauge 的后缀可能是 Data", GAUGES[:2]),
        ("Hat X8 系列，无法分辨版本", HATS),
        ("X8 不知道是不是 v1.1 版", HATS),
        ("X8 版本不确定", HATS),
        ("Hat X8 的旧版和 v1.1 混装了", HATS),
        ("Hat X8 新旧版分不清", HATS),
        ("Hat X8 没记版次", HATS),
        ("Gauge 没说是哪一款", GAUGES),
        ("Gauge 后缀有没有 -Data 不确定", GAUGES[:2]),
        ("Unit Gauge 和带 Data 后缀的弄混了", GAUGES[:2]),
        ("Orbit 看不清尾码", ["Unit Orbit", "Unit Orbit2"]),
        ("Gauge 后缀不清，Z142", [GAUGES[2]]),
        ("Gauge 型号不清，可能是 SPI 接口", GAUGES),
        ("不确定是不是 Gauge，版本看不清", GAUGES),
        ("Unit Gauge -20℃ 时的功耗，尾号忘了", GAUGES),
    ],
)
def test_only_real_variants_and_conditions_survive(hint, names):
    rows = ROWS + [
        deepcopy(ROWS[0]),
        entry("Unit Gauge-C", "Z200", deleted_at="yesterday"),
        entry("Unit Gauge-D", "Z201", current_revision=2),
        entry("Unit Gauge-E", "Z202", lifecycle="deleted"),
        entry("Unit Gauge-F", "Z203", collection="firmware"),
        entry("Unit Gauge-G", "Z204", aliases=["Gauge-H"], series="转接器"),
        entry("Unit GaugeBox", "Z205"),
    ]
    original = deepcopy(rows)
    condition = "USB-C 5V、负载 450g 时的功耗"
    q = hint + "，" + condition
    result = variants.partial_family(rows, q)
    assert result is not None and result[0] == names
    assert condition in result[1]
    if "SPI" in hint:
        assert "SPI" in result[1]
    assert result == variants.partial_family(rows[::-1], q)
    assert rows == original


@pytest.mark.parametrize(
    "q",
    [
        "Unit Gauge 有多重？",
        "Unit Gauge-Lite 有多重？",
        "Hat X8 v1.1 有多重？",
        "Unit Gauge 的蓝牙版本不确定，电流多少？",
        "Unit Gauge 的固件版本没记，电流多少？",
        "Unit Gauge 芯片型号看不清，重量多少？",
        "Unit Gauge 可能是 SPI 接口吗？",
        "Unit Gauge 可能是 ARM 架构吗？",
        "Unit Gauge 的序列号看不清，重量多少？",
        "Unit Gauge 和 Unit Gauge-Data 哪款重量更轻？",
        "请对比 Hat X8 的旧版和 v1.1，混装时能否区分",
        "Z142 型号不清，重量多少？",
    ],
)
def test_complete_identifiers_and_non_model_uncertainty_are_untouched(q):
    assert variants.partial_family(ROWS, q) is None


def test_distinct_namespaces_and_legacy_canonical_titles():
    other = entry("Hat Gauge", "P210")
    q = "Gauge 型号残缺，重量多少？"
    assert variants.partial_family([*ROWS, other], q) == ([], q)
    assert variants.partial_family([*ROWS, other], "Unit " + q)[0] == GAUGES
    assert variants.partial_family([*ROWS, entry("Gauge", "C001"), entry("Gauge2", "C002")], q)[0] == [
        "Gauge",
        "Gauge2",
    ]
    assert variants.partial_family([ROWS[0]], q)[0] == GAUGES[:1]
    assert variants.partial_family([ROWS[2]], q) == ([], q)
    assert variants.partial_family([ROWS[2]], q, selected=True)[0] == GAUGES[2:]
    assert variants.partial_family(ROWS, "仪表系列，尾号不清", series="仪表") is None
    assert variants.partial_family(ROWS, "Gauge系列，尾号不清", series="Gauge")[0] == GAUGES


def test_abbreviated_sku_keeps_its_own_route():
    rows = [entry("Unit Gauge-A", "T411-A"), entry("Unit Gauge-B", "T411-B")]
    q = "T411 后缀不清，产品重量多少？"
    assert variants.partial_family(rows, q) is None
    assert variants.variant_candidates(rows, q)[0] == ["Unit Gauge-A", "Unit Gauge-B"]
    q = "T411-Unknown 后缀不清，产品重量多少？"
    assert variants.partial_family(rows, q) == ([], q)


def test_only_listed_code_requires_distinct_visible_exact_owners():
    first, second = entry("Meter East", "P777"), entry("Meter West", "P777")
    rows = [first, second, entry("Meter North", "P777-B"), entry("Meter South", "P777", deleted_at="1")]
    q = "包装只印了 Ｐ７７７，电池多大？"
    assert variants.partial_family(rows, q)[0] == ["Meter East", "Meter West"]
    # Fullwidth spelling still resolves the single remaining visible owner.
    assert variants.partial_family(rows[1:], q)[0] == ["Meter West"]
    assert variants.partial_family(rows, q + " 确定是 Meter East") is None
    assert variants.partial_family(rows, q.replace("Ｐ７７７", "P777-B")) is None
    assert variants.partial_family(rows, "P777 的电池容量分别是多少") is None
    assert variants.partial_family(rows, "P777 后缀是否带 -B 看不清")[0] == [
        "Meter East",
        "Meter North",
        "Meter West",
    ]
    assert variants.partial_family(rows, "P777 后缀是否带 -C 看不清")[0] == []


@pytest.mark.parametrize(
    "q",
    [
        "Gauge-Extra 后缀不清",
        "Gauge 后缀可能是 -Extra",
        "Unit Gauge 可能是 -Extra",
        "X8 不知道是不是 v1.8",
        "Gauge 型号不全，另一块是 Unit Orbit",
        "Gauge 型号不全，另一块是 Orbit",
        "Gauge 型号不全，另一块是 Unit Ghost",
        "Unit Gauge -9 尾号不确定",
        "Unit Gauge 型号不全，尾号是 -Extra",
        "Gauge 可能是 -Data，标签上写了 Z142",
    ],
)
def test_other_models_and_unseen_suffixes_do_not_turn_into_known_models(q):
    result = variants.partial_family(ROWS, q)
    assert result is not None and result[0] == []


def test_visible_candidates_before_http_and_mcp_prefilter(client, store, key):
    def add(a):
        path = a["sku"] + ".md"
        data = (
            "## 规格参数\n| 项目 | 参数 |\n| --- | --- |\n| 产品重量 | 15g |\n| 通信接口 | I2C |\n"
        ).encode()
        meta = {k: a[k] for k in ("sku", "product", "series")}
        blob = originals.stage(store, path, data)
        with store.connect() as db, transaction(db):
            originals.publish(db, a["collection"], a["sku"], dict(path=path, **meta), blob, create=True)

    for a in ROWS:
        add(a)
    add(entry("Unit Gauge-Plus", "Z209", collection="schematic-desc"))
    worker.run(store, once=True)
    add(entry("Unit Gauge-Pending", "Z208"))
    visible = key(scopes=["search"], search_collections=["products-docs"])

    def ask(q, tool="search", *, headers=visible, **opts):
        request = dict(q=q, limit=1, **opts)
        response = client.post("/api/v1/" + tool, json=request, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    q = "我只看得清 Unit Gauge 系列，尾号看不清，产品重量多少？"
    result = ask(q)
    expected = [*GAUGES, "Unit Gauge-Pending"]
    assert result["outcome"] == "ambiguous" and result["candidate_products"] == expected
    assert result["index_status"] == {"ready": 3, "pending": 1}
    assert len(result["results"]) == 1 and result["coverage"]["unindexed_products"] == expected[-1:]
    assert "Gauge-Plus" not in str(result)
    assert ask(q.replace(" 系列", ""), "facts")["candidate_products"] == expected
    assert ask(q.replace("Unit Gauge", "Gauge"))["candidate_products"] == expected
    bus = ask("Gauge 尾号模糊，I2C 接口有哪些？")
    assert bus["outcome"] == "ambiguous" and bus["candidate_products"] == expected
    assert not bus["results"] and not bus["total"]
    rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "search", "arguments": {"q": q, "limit": 1}},
    }
    assert (
        client.post("/mcp", headers=visible, json=rpc).json()["result"]["structuredContent"] == result
    )
    assert ask("只看得清 X8，版本不确定，产品重量多少？")["candidate_products"] == HATS
    assert ask("Unit Gauge 可能是 -Lite，产品重量多少？")["candidate_products"] == GAUGES[::2]
    for name in GAUGES[::2]:
        chosen = ask("Unit Gauge 可能是 -Lite，产品重量多少？", filters={"product": name})
        assert chosen["outcome"] == "found" and chosen["results"][0]["product"] == name
    for filters in [{"product": GAUGES[2]}, {"sku": "Z142"}, {"path": "Z140.md"}]:
        selected = ask(q, filters=filters)
        assert selected["outcome"] == "found" and "candidate_products" not in selected
        assert selected["results"][0]["product"] == (GAUGES[0] if "path" in filters else GAUGES[2])
        assert selected["index_status"] == {"ready": 1}
    assert ask("Gauge 型号不清，Z142，产品重量多少？")["results"][0]["product"] == GAUGES[2]
    assert ask(q, filters={"series": "其它"})["results"] == []
    assert ask(q, filters={"product": "Unit Orbit"})["results"] == []
    assert ask(q.replace("尾号看不清", "后缀可能是 -Data"), filters={"sku": "Z142"})["results"] == []
    for bad in [
        "Unit Gauge-Other 尾号看不清",
        "Gauge 尾号看不清，U018X",
        "Gauge 尾号看不清，U018X 的 I2C 接口",
        "Gauge 尾号看不清，Unit Orbit",
    ]:
        wrong = ask(bad + "，产品重量多少？")
        assert not wrong["results"] and "candidate_products" not in wrong
    for a in ROWS:
        full = ask(a["product"] + " 的产品重量多少？")
        assert full["outcome"] == "found" and full["results"][0]["product"] == a["product"]
    assert ask("仪表系列，产品重量多少？")["resolved_filters"]["series"] == "仪表"
    hidden = key(scopes=["search"], search_collections=["schematic-desc"])
    limited = ask(q, headers=hidden)
    assert not limited["results"] and "candidate_products" not in limited
    assert not ask("Gauge 尾号不清，产品重量多少？", headers=hidden)["results"]
