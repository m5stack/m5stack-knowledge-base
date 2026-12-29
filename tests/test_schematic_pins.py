"""End-to-end cases for physical pin numbers, isolated from production drawings."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from kb.app import create_app
from kb.client import query
from kb.client.fetch_original import Failure
from kb.pdf_review import Review
from tests.test_schematic_evidence import ART, DESC, PRODUCT, SHEET, access, add_bundle


def sheet(extra=""):
    rows = """| M4 | BRIDGE342 | 核心模组 | 图 SHA / 第 1 页 / M4 |
| D9 | D-PART | DATA_P 保护二极管 | 图 SHA / 第 1 页 / D9 DATA_N 附近 |
| S2 | SWITCH32 | 复位按键 | 图 SHA / 第 1 页 / S2 |
| J8 | FPC8/NC | 备用接口 | 图 SHA / 第 1 页 / J8 |
| J4 | FPC4 | 主接口 | 图 SHA / 第 1 页 / J4 |
"""
    maps = """## 接口
### M4 模组

M4 pin3=TX，M4 pin7=VIN_5V，M4 pin19=GPIO0，M4 pin20=RX。

- 参数与网络：`pin3=TX`；`pin7=VIN_5V`；`pin19=GPIO0`；`pin20=RX`
- 证据：图 SHA / 第 1 页 / 主板 M4

### J8 备用接口

J8 器件标注 /NC，按图载明各焊盘接线。

- 参数与网络：`reference=J8`；`assembly=NC`；`pin1=U4.VOUT`；`pin2=GND`；`pin3=LCD_RST`；`pin4=TX`
- 证据：图 SHA / 第 1 页 / J8

### J4 主接口

J4 的 pin1 悬空，pin2=TEST_EN。

- 参数与网络：`pin1=NC`；`pin2=TEST_EN`
- 证据：图 SHA / 第 2 页 / J4

### 稳压器输入

两个端子同接 VIN_5V。

- 参数与网络：`reference=U6`；`pin7=VIN_5V`；`pin7_name=IN`；`pin3=VIN_5V`；`pin3_name=EN`
- 证据：图 SHA / 第 2 页 / U6 regulator

"""
    return SHEET.replace(
        "## 关键网络", (rows + "\n" + maps + extra + "\n## 关键网络").replace("SHA", ART[:12])
    )


@pytest.fixture
def pin_search(store, client, key):
    doc = sheet()
    add_bundle(store, description=doc)
    return access(client, key, [PRODUCT, DESC]), doc


def test_numbered_usb_connector(store, client, key):
    extra = """### USB1 接口

USB1 接口的供电与差分信号。

- 参数与网络：`reference=USB1`；`pin1=USB_5V`；`pin2=USB1_D_N`；`pin3=USB1_D_P`；`pin4=GND`
- 证据：图 SHA / 第 1 页 / USB1

"""
    add_bundle(store, description=sheet(extra))
    ask = access(client, key, [PRODUCT, DESC])
    for query, pin, net in [
        ("USB1 第 1 脚是什么？", 1, "USB_5V"),
        ("usb1 pin 2", 2, "USB1_D_N"),
        ("USB1 第 3 脚", 3, "USB1_D_P"),
        ("USB1 pin 4", 4, "GND"),
    ]:
        hit = ask("Lab Board " + query)["results"][0]
        assert hit["citation"]["refdes"] == "USB1"
        assert [(x["pin"], x["value"]) for x in hit["pin_connections"]] == [(pin, net)]
    for q in ("USB2 pin 2", "USB1 pin 8"):
        assert not any(x.get("pin_connections") for x in ask("Lab Board " + q)["results"])


def test_precise_mapping_and_reverse(pin_search):
    ask, doc = pin_search
    for tail, ref, expected in [
        ("M4 第 7 脚是什么？", "M4", [(7, "VIN_5V")]),
        ("M4 第十九脚是什么？", "M4", [(19, "GPIO0")]),
        ("M4 引脚7 是什么？", "M4", [(7, "VIN_5V")]),
        ("M4.7 接什么？", "M4", [(7, "VIN_5V")]),
        ("M4 第 7、19 个引脚分别连接什么？", "M4", [(7, "VIN_5V"), (19, "GPIO0")]),
        ("M4 第 19/20/3 脚分别是哪些信号？", "M4", [(19, "GPIO0"), (20, "RX"), (3, "TX")]),
        ("M4 的 RX 是哪个脚？", "M4", [(20, "RX")]),
        ("M4 的 GPIO0 接哪个引脚？", "M4", [(19, "GPIO0")]),
        ("M4 VIN_5V 接哪一脚？", "M4", [(7, "VIN_5V")]),
        ("M4 第 3、20 脚对应 TX、RX 吗？", "M4", [(3, "TX"), (20, "RX")]),
        ("which pin on M4 is RX?", "M4", [(20, "RX")]),
        ("J8 pin1 接 U4.VOUT 吗？", "J8", [(1, "U4.VOUT")]),
        ("LCD_RST 是哪个脚？", "J8", [(3, "LCD_RST")]),
        ("J8 的 1/2/4 号脚接什么？", "J8", [(1, "U4.VOUT"), (2, "GND"), (4, "TX")]),
        ("M4 pinout", "M4", [(3, "TX"), (7, "VIN_5V"), (19, "GPIO0"), (20, "RX")]),
    ]:
        answer = ask("Lab Board " + tail)
        assert answer["outcome"] == "found", (tail, answer)
        hit = answer["results"][0]
        assert hit["review_required"] and hit["citation"]["refdes"] == ref
        assert [(x["pin"], x["value"]) for x in hit["pin_connections"]] == expected
        assert hit["citation"]["drawing_references"] == [{"sha256": ART, "page": 1, "role": "pdf"}]
        assert hit["snippet"] == "\n".join(
            doc.splitlines()[hit["citation"]["line_start"] - 1 : hit["citation"]["line_end"]]
        )
        assert query.evidence(hit)["pin_connections"] == hit["pin_connections"]


def test_component_function_and_net_are_independent(pin_search):
    ask, _ = pin_search
    for q in ["U6 的 IN 和 EN 分别是几号引脚？", "U6 的 VIN_5V 接哪几个管脚？"]:
        answer = ask("K961 " + q)
        assert answer["outcome"] == "found"
        pins = answer["results"][0]["pin_connections"]
        assert {p["name"]: (p["pin"], p["value"]) for p in pins} == {
            "IN": (7, "VIN_5V"),
            "EN": (3, "VIN_5V"),
        }
    result = ask("K961 U6 的 EN 接哪个网络？")["results"][0]
    assert result["pin_connections"] == [{"name": "EN", "pin": 3, "value": "VIN_5V"}]
    with pytest.raises(Failure):
        query.evidence({**result, "pin_connections": [{"name": "EN", "pin": 7, "value": "VIN_5V"}]})


def test_assembly_never_substitutes_for_an_electrical_connection(pin_search):
    ask, _ = pin_search
    for tail in ("J8 pin2", "J8 第 2 脚是否接地？", "J8 的 LCD_RST 是哪个引脚？"):
        hit = ask("K961 " + tail)["results"][0]
        assert hit["assembly_notice"] == "check_population"
    for tail in ("J4 的 NC 引脚是哪个？", "J4 第 1 脚是否未连接？"):
        hit = ask("K961 " + tail)["results"][0]
        assert "assembly_notice" not in hit
        assert hit["pin_connections"] == [{"pin": 1, "value": "NC"}]
    assert ask("K961 图中 J8 是否标了 NC？")["results"][0]["assembly_notice"] == "check_population"
    for tail in (
        "J8 第 1 脚是 NC 吗？",
        "J8 有哪些 NC 引脚？",
        "J8 第 1 脚是否未连接？",
        "J8 第 2 脚实装了吗？",
    ):
        assert not ask("K961 " + tail)["results"], tail


def test_measured_pin_requires_more_than_a_drawing(pin_search):
    from kb import schematic_evidence

    ask, _ = pin_search
    for q in ("K961 J8 第 1 脚实测电压是多少？", "K961 measured voltage at J8 pin 1?"):
        assert schematic_evidence.interested(q)
        result = ask(q)
        assert not result["results"] and result["outcome"] != "found"
    for q in ("K961 J8 实测电压", "K961 实测引脚 1", "K961 J8 第 1 脚实测示例代码"):
        assert not schematic_evidence.interested(q)


def test_wrong_pair_cannot_fall_back_to_a_component_or_other_row(pin_search):
    ask, _ = pin_search
    for tail in (
        "J8 第 3 脚是 TX 吗？",
        "J8 第 2 脚是否接 U4.VOUT？",
        "J8 的 1 和 8 脚分别接什么？",
        "J8 第 1/2 脚是 GND、U4.VOUT 吗？",
        "J8 和 J4 的第 2 脚接什么？",
        "M4 第 19 脚是 RX 吗？",
        "U6 第 7 脚是 EN 吗？",
        "U6 的 IN 和 TX 是什么引脚？",
        "M4 引脚是否有 GPIO1？",
        "M4 第 999 脚是什么？",
        "M4 的第 3、20 脚对应 RX、TX 吗？",
        "主板 J4 第 2 脚是什么？",
        "底座 M4 3号脚是什么？",
        "K962 M4 第7脚是什么？",
        "v9.9 M4 第 7 脚是什么？",
    ):
        result = ask("Lab Board " + tail)
        assert not result["results"], (tail, result)
    for filters in [{"sku": "K962"}, {"version": "9.9"}, {"hardware_version": "v1"}]:
        assert not ask("Lab Board J8 pin1", filters=filters)["results"]


def test_designators_do_not_require_the_word_schematic(pin_search):
    ask, _ = pin_search
    for ref, value in (("M4", "BRIDGE342"), ("S2", "SWITCH32")):
        answer = ask(f"K961 {ref} 型号是什么？")
        assert answer["outcome"] == "found" and value in answer["results"][0]["snippet"]


def test_pin_map_is_scoped_to_the_drawing_and_its_edition(store, client, key):
    add_bundle(store, description=sheet(), sku="K961/K961-V2", scoped="K961-V2")
    ask = access(client, key, [DESC])
    assert not access(client, key, [PRODUCT])("K961-V2 M4 pin20", collections=[PRODUCT])["results"]
    assert not ask("K961 M4 pin20")["results"]
    assert ask("Lab Board M4 pin20")["outcome"] == "ambiguous"
    assert ask("K961-V2 M4 pin20")["outcome"] == "found"
    with TestClient(create_app(replace(store, pdf_review=Review({ART: "source_only"})))) as restricted:
        assert not access(restricted, key, [DESC])("K961-V2 M4 pin20")["results"]


def test_shared_signal_requires_a_connector(pin_search):
    ask, _ = pin_search
    answer = ask("Lab Board TX 是哪个引脚？", limit=1)
    assert answer["outcome"] == "ambiguous" and answer["clarification"] and answer["total"] == 2


def test_contradiction_is_not_filtered_by_the_proposed_connection(store, client, key):
    other = """### M4 第二接口

M4 pin7=GND。

- 参数与网络：`pin7=GND`
- 证据：图 SHA / 第 2 页 / 扩展板 M4
"""
    add_bundle(store, description=sheet(other))
    ask = access(client, key, [DESC])
    for q in ["M4 的第 7 脚接什么？", "M4 pin7 是 GND 吗？", "M4 VIN_5V 接哪一脚？"]:
        answer = ask("K961 " + q)
        assert answer["outcome"] == "ambiguous"
        assert {hit["pin_connections"][0]["value"] for hit in answer["results"]} == {"GND", "VIN_5V"}
    assert ask("K961 主板 M4 pin7")["results"][0]["pin_connections"] == [{"pin": 7, "value": "VIN_5V"}]


def test_only_named_terminal_can_supply_the_network(store, client, key):
    supply = """### U18 供电

U18 输入接 VIN_5V，输出接 VCC_3V3。

- 参数与网络：`reference=U18`；`input=VIN_5V`；`output=VCC_3V3`
- 证据：图 SHA / 第 1 页 / U18 与 U17 相邻
"""
    add_bundle(store, description=sheet(supply))
    ask = access(client, key, [DESC])
    for q in ["U18 输入网络是什么？", "U18 输出网络是 VCC_3V3 吗？"]:
        result = ask("K961 " + q)
        assert result["outcome"] == "found"
        hit = result["results"][0]
        assert "pin_connections" not in hit and hit["citation"]["refdes"] == "U18"
        assert "output=VCC_3V3" in hit["snippet"]
    for q in ["U17 输入网络是什么？", "U18 的输出网络是 VIN_5V 吗？", "U18 的使能网络是什么？"]:
        assert not ask("K961 " + q)["results"]


def test_malformed_or_uncertain_maps_do_not_answer(store, client, key):
    malformed = """### J9 接线

J9 pin1=VDD。

- 参数与网络：`pin1=GND`
- 证据：图 SHA / 第 2 页 / J9

### J10 接线

J10 接口。

- 参数与网络：`reference=J11`；`pin1=GND`
- 证据：图 SHA / 第 1 页 / J10

### J12 引脚

J12 接口。

- 参数与网络：`pin1=VDD`；`pin1=GND`
- 证据：图 SHA / 第 2 页 / J12

### J13 接线

J13 引脚待确认。

- 参数与网络：`pin1=VDD`
- 证据：图 SHA / 第 1 页 / J13

### J14 接线

J14 引脚。

- 参数与网络：`pin1=null`
- 证据：图 SHA / 第 1 页 / J14
"""
    add_bundle(store, description=sheet(malformed))
    ask = access(client, key, [DESC])
    for n in range(9, 15):
        assert not ask(f"K961 J{n} pin1")["results"]
    for q in ("M4 第 3-7 脚", "M4 pin3-7", "M4 第 7 脚电压是多少？", "M4 第 7 脚上拉电阻多大？"):
        assert not ask("K961 " + q)["results"], q


def test_pin_names_and_gpio_do_not_establish_population_or_other_networks(pin_search):
    ask, _ = pin_search
    assert not ask("K961 J8 第 1 脚是哪个 GPIO？")["results"]
    assert not ask("K961 J8 的 NC 表示已经贴装了吗？")["results"]
    assert ask("K961 M4 第 19 脚接哪个 GPIO？")["results"][0]["pin_connections"] == [
        {"pin": 19, "value": "GPIO0"}
    ]


def test_agent_keeps_order_warnings_and_evidence(store, client, key):
    from tests.test_agent_view import rpc

    add_bundle(store, description=sheet())
    access_key = key(scopes=["search"], search_collections=[DESC])
    for tail, pins in (
        ("J8 第 4、1 脚分别是什么？", [4, 1]),
        ("U6 的 IN 和 EN 分别是几号脚？", [7, 3]),
    ):
        answer = rpc(
            client,
            access_key,
            "search",
            {"q": "K961 " + tail, "retrieval": "local", "detail": "compact"},
        )
        assert answer["outcome"] == "found"
        hit = answer["results"][0]
        assert [x["pin"] for x in hit["pin_connections"]] == pins
        assert hit["citation"]["drawing_references"][0]["sha256"] == ART
        assert hit["review_required"]
        if tail.startswith("J8"):
            assert hit["assembly_notice"] == "check_population"


def test_mechanical_sizes_and_brands_are_not_schematic_designators():
    from kb import schematic_evidence, schematic_pins

    for q in ("M5 手机连接", "M3 螺丝孔尺寸", "M12 镜头支持吗", "M5 开发库", "ESP32-C6"):
        assert not schematic_evidence.interested(q)
        assert not schematic_evidence.hardware(q)
    for q in ("M4.7 接什么？", "M1 是 STAMP-S3-SMD 吗？", "S1 型号", "M1 第 7 脚"):
        assert schematic_evidence.interested(q)
    assert "6" not in schematic_pins.query_text("共有 6 个引脚")
    assert "第 6 个引脚" in schematic_pins.query_text("J8 第 6 个引脚")


def test_diode_model_requires_signal_in_function(pin_search):
    ask, _ = pin_search
    hit = ask("K961 DATA_P 的保护二极管是什么型号？")
    assert hit["results"][0]["citation"]["refdes"] == "D9"
    assert not ask("K961 DATA_N 的保护二极管是什么型号？")["results"]


def test_designator_routing_preserves_wrong_owners_and_model_suffixes():
    from kb import schematic_pins

    for q in (
        "M9 上的 RX 接哪个引脚？",
        "M9 上哪个引脚是 RX？",
        "M9 对应的 RX 在几号脚？",
        "M9 接 RX 的是第几脚？",
        "M1 和 J1 第 5 脚",
        "S1/S2 型号",
        "M1 是 STAMP-S3-SMD 吗？",
        "M1 是 STAMP-S9-SMD 吗？",
    ):
        assert schematic_pins.query_text(q) == q
    assert not schematic_pins.REFERENCE.search("ESP32-C6")
    assert not schematic_pins.REFERENCE.search("M5-Series")


def test_named_net_does_not_force_guide_scope(store, client, key):
    from kb import center

    add_bundle(store, description=sheet().replace("DATA_P", "USB_DATA_P"))
    with store.connect() as db:
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (center.CENTER,))
    ask = access(client, key, [PRODUCT, DESC, center.CENTER])
    question = "Lab Board USB_DATA_P 的保护二极管是什么型号？"
    answer = ask(question)
    assert answer["results"][0]["citation"]["refdes"] == "D9", answer
    assert not ask(question, collections=[center.CENTER])["results"]


def test_separate_roles_require_all_cited_rows(pin_search):
    ask, _ = pin_search
    q = "K961 D9 和 S2 作用是什么？"
    answer = ask(q)
    assert answer["outcome"] == "found", answer
    assert [h["citation"]["refdes"] for h in answer["results"]] == ["D9", "S2"]
    assert not ask(q, limit=1)["results"]
    for tail in ("D9 和 S9 作用是什么？", "D9 和 J8 型号", "D9 和 S2 的引脚连接是什么？"):
        assert not ask("K961 " + tail)["results"]
