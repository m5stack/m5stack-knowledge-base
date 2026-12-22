"""A component name is not always the title of the applicable test."""

from types import SimpleNamespace

import pytest

from kb import handbook_evidence, handbook_search, handbook_terms
from kb.handbook_terms import norm
from tests.test_handbook_measurement import multi
from tests.test_handbook_scope import case, feature, find


def identify(q, pages, limit=5, role=None):
    body = SimpleNamespace(q=q, filters={"role": role} if role else {}, criteria=None, limit=limit)
    return handbook_search._matches(pages, body, pages)


def names(result):
    return [p.asset["asset_id"] for _, p in result[0]]


@pytest.mark.parametrize(
    "q",
    [
        "开关管是不是要求裕量大于 6 dB",
        "导轨要不要承受 39 N",
        "量产时需不需要记录阻值 12 Ω",
    ],
)
def test_a_yes_no_question_keeps_the_requirement(q):
    assert handbook_search._clauses(q) == (q, [])


@pytest.mark.parametrize("negative", ["不要", "不需要", "不是"])
def test_explicit_exclusions_still_work(negative):
    raw, negative_parts = handbook_search._clauses("蓝色，" + negative + "红色")
    assert raw == "蓝色" and negative_parts == ["红色"]


@pytest.mark.parametrize(
    "q,source",
    [
        ("照度正负 30 lx", "照度 ±30 勒克斯"),
        ("接触电阻 85 mΩ", "电阻 0.085 欧姆"),
        ("绝缘 8 MΩ", "绝缘 8000 kΩ"),
        ("拉力 4 N", "拉力 4000 毫牛顿"),
        ("强度 7kN", "强度 7000 牛顿"),
        ("功率检查上一次的记录", "检查功率"),
        ("速度没定下限时应怎么报告", "另行填写"),
    ],
)
def test_unit_and_context_equivalence(q, source):
    assert handbook_evidence.supported(norm(q), norm(source))


@pytest.mark.parametrize(
    "q,source",
    [
        ("照度正负 30 lx", "照度 30 lx"),
        ("接触电阻 85 mΩ", "长度 85 m"),
        ("绝缘 8 MΩ", "绝缘 8 mΩ"),
        ("拉力 4 N", "4次"),
        ("阻燃如何验", "模具外观"),
        ("磁吸安装", "安装支座"),
        ("拔脱力", "从左向右反复移动"),
        ("速度下限多少", "项目没定下限"),
        ("要至少一次测量", "检查功率"),
    ],
)
def test_missing_property_should_not_supply_evidence(q, source):
    assert not handbook_evidence.supported(norm(q), norm(source))


def test_test_title_must_yield_to_a_more_specific_operation():
    ordinary = feature("Node", "主站连接", "接线")
    over = feature("输入", "Node 过压保护", "检查输入电路")
    other = feature("副机", "过压保护", "输入电路")
    q = "Node 输入过压保护怎么验"
    assert names(find(q, [ordinary, over, other])) == ["输入"]
    assert not find(q, [ordinary, over, other], visible=[ordinary, other])[0]
    assert not find(q + "，必须高于 17 V", [ordinary, over, other])[0]
    assert not identify(q, [ordinary, over, other], role="chip")[0]


def test_assembly_does_not_reuse_the_interface_communication_check():
    unit = feature("Slot", "数据传输", "连接检查")
    body = feature("装配验证", "Slot 插拔", "插拔 87 次")
    spare = feature("装配工序", "Key 插拔", "需试 91 次")
    q = "Slot 装壳后插拔要测几次"
    assert names(find(q, [unit, body, spare])) == ["装配验证"]
    assert not find(q, [unit, body, spare], visible=[unit, spare])[0]


def test_direction_queries_do_not_assume_supply_is_reversible():
    cards = [
        feature("Dock", "Dock 输出供电", "主机输出"),
        feature("Base", "Dock 输入供电", "主机输入"),
        feature("Other", "输入供电", "电源输入"),
        feature("Extra", "Dock io 连通性", "供电已开启"),
    ]
    q = "Dock 两个供电方向分别怎么验"
    assert set(names(find(q, cards))) == {"Dock", "Base"}
    assert identify(q, cards, 1)[1] == "insufficient_evidence"
    assert find(q, cards, visible=cards[:1])[1] == "insufficient_evidence"
    rows, state, hint = find("Dock 没标供电方向，按什么要求验", cards)
    assert state == "ambiguous" and "方向" in hint
    assert {p.asset["asset_id"] for _, p in rows} == {"Dock", "Base"}


def test_assembly_locking_and_lifecycle_validation_need_both_operations():
    lock = ("卡扣锁止", "检查拆装后的释放")
    life = ("拆装寿命", "检查寿命结束后的裂纹")
    q = "Latch 装好后先查一次卡扣，拆装寿命后再查一次，前后两次分别验什么"
    page = multi("Latch", lock, life)
    rows, state, _ = find(q, [page])
    assert state == "found" and [p.first for _, p in rows] == [1, 3]
    assert not find(q, [multi("Latch", lock)])[0]
    assert not find(q + "，寿命必须 777 次", [page])[0]
    assert not find(q, [multi("Latch", lock), multi("Panel", life)])[0]


@pytest.mark.parametrize(
    "q,tip,options",
    [
        (
            "未说明加工方式，装配检查怎么验",
            "加工方式",
            [("加工甲", "装配检查", "记录"), ("加工乙", "装配检查", "记录")],
        ),
        (
            "没有标用途，拨动开关误切换怎么验",
            "用途",
            [("拨动开关", "误切换", "未操作"), ("拨动电源开关", "误切换", "未动")],
        ),
        (
            "辅助 MCU 烧录后没写验收阶段",
            "阶段",
            [("辅助控制器", "烧录与 I/O", "核对"), ("其他", "烧录辅助控制器", "核对输入和输出")],
        ),
        (
            "外置 Flash 容量识别没注明测试组",
            "测试组",
            [("外置 Flash", "物理容量", "检查"), ("Flash", "外置 Flash 容量", "检查地址")],
        ),
    ],
)
def test_ambiguous_scope_keeps_only_qualified_operations(q, tip, options):
    pages = [feature(*row) for row in options] + [feature("Unrelated", "时序", "工艺")]
    rows, state, prompt = find(q, pages)
    assert state == "ambiguous" and tip in prompt
    assert {p.asset["title"] for _, p in rows} == {key for key, _, _ in options}


def test_do_not_confuse_manufacturing_with_individual_controller_test():
    process = feature("工序", "辅助控制器量产烧录", "脱机观察")
    component = feature("辅助控制器", "辅助控制器烧录", "单步操作")
    assert names(find("辅助控制器量产烧录怎么验", [component, process])) == ["工序"]
    assert names(find("辅助控制器烧录测试", [component, process])) == ["辅助控制器"]


def test_post_write_bus_behavior_does_not_authorize_a_register_claim():
    unit = feature("BusX", "写入和恢复值", "核实异常")
    assert names(find("BusX 恢复寄存器后排查哪些异常", [unit])) == ["BusX"]
    assert not find("BusX 寄存器是什么", [unit])[0]
    assert not find("BusX 恢复寄存器后排查异常，寄存器是多少", [unit])[0]


def test_qualification_workflow_is_distinct_from_a_metric():
    query = "物料验证中 SPI 时钟怎么验"
    assert handbook_terms.direction(query) == "procedure"
    procedure = case("procedure", "物料验证", "## SPI\n时钟")
    assert names(find(query, [procedure, feature("通用", "SPI 时钟")])) == ["物料验证"]
