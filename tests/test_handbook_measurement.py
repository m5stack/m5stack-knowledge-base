"""Resolve natural acceptance questions without widening access to the handbook."""

from types import SimpleNamespace

import pytest

from kb import handbook_terms as terms
from tests.handbook_fixture import H, P, ask, dataset, identity
from tests.test_handbook_scope import case, feature, find


@pytest.mark.parametrize(
    "q",
    [
        "静止时偏差怎么判",
        "温度上限",
        "流量传感器出错率怎么统计",
        "如何测量 ADC 误差",
        "插拔冲突怎么算",
        "冷启怎么计时",
        "走时偏差按什么算",
    ],
)
def test_acceptance_needs_a_metric_and_a_method(q):
    assert terms.measurement(q)
    assert terms.direction(q) == "test"
    assert terms.private(q)


@pytest.mark.parametrize(
    "q",
    [
        "延迟",
        "下载温度上限对应的资料",
        "SDK 温度上限",
        "怎么判定",
        "示例代码测多少次",
        "UIFlow2 温度上限",
        "Python 如何测量走时偏差",
        "原理图电流上限",
        "开发环境烧录怎么处理",
        "串口有没有",
        "允许访问知识库的电流上限",
        "烧录怎么写代码",
        "怎么判断 API 电流值",
        "如何测量时钟，见第 6 页",
        "充电器怎么处理",
        "温度上限" * 150,
    ],
)
def test_method_is_a_weak_signal(q):
    assert not terms.measurement(q)


@pytest.mark.parametrize(
    "q,word",
    [
        ("网线", "以太网"),
        ("出错率", "错误率"),
        ("TF 卡", "tfcard"),
        ("SD 卡", "tfcard"),
        ("冷启", "冷启动"),
        ("热启动", "热启动"),
        ("接近传感器", "接近检测"),
        ("叫醒", "唤醒"),
    ],
)
def test_common_terms_have_stable_aliases(q, word):
    assert terms.norm(q) == word == terms.norm(terms.norm(q))


def test_weak_acceptance_language_stays_local_with_an_authorized_subject():
    with dataset() as (store, db, _):
        for allowed in ([P, H], [P]):
            user = identity(db, allowed)
            result = ask(store, db, user, q="Orbit93 温度上限")
            assert result["retrieval"]["reason"] != "handbook"
            assert not store.models.called
        query = "怎么统计静止时的偏差"
        result = ask(store, db, identity(db, [P, H]), q=query)
        assert result["retrieval"]["reason"] == "handbook"
        result = ask(store, db, identity(db, [P]), q=query)
        assert result["retrieval"]["reason"] != "handbook"
        assert not store.models.called


def multi(name, *points):
    page = feature(name)
    page["_body"] = "\n".join("## " + heading + "\n" + text for heading, text in points)
    page["handbook"]["tests"] = [
        {"line_start": 2 * i + 1, "line_end": 2 * i + 2, "important": i == 0}
        for i in range(len(points))
    ]
    return page


EVENT = ("插拔检测", "插入后上报事件，拔出后标记不可用")
CYCLE = ("反复插拔", "插拔后接口仍能正常使用")
BOTH = "Socket 插拔检测和插拔耐久怎么验"


def test_two_operations_must_be_supported_by_the_same_authorized_asset():
    paired = multi("Socket", EVENT, CYCLE, ("传输速率", "按速率记录"))
    rows, state, _ = find(BOTH, [paired])
    assert state == "found"
    assert [p.first for _, p in rows] == [1, 3]
    assert not find(BOTH, [paired], visible=[])[0]
    assert not find(BOTH, [paired], criteria=SimpleNamespace(status="confirmed", important=True))[0]
    assert not find(BOTH, [paired], criteria=SimpleNamespace(status="unreviewed", important=None))[0]
    assert not find(BOTH + "需要 7180 次", [paired])[0]


@pytest.mark.parametrize("points", [(EVENT,), (CYCLE,)])
def test_a_single_heading_cannot_substitute_for_a_pair(points):
    assert not find(BOTH, [multi("Socket", *points)])[0]


def test_do_not_combine_two_different_devices_or_claim_lifetime():
    assert not find("插拔检测和反复插拔怎么验", [feature("Dock", *EVENT), feature("Clip", *CYCLE)])[0]
    assert not find(BOTH + "和额定寿命", [multi("Socket", EVENT, CYCLE)])[0]


@pytest.mark.parametrize(
    "q,term",
    [
        ("没写测距方案，误差怎么判", "测距"),
        ("没标输出口带载条件，怎么验", "供电"),
        ("未注明接口吞吐怎么验", "接口"),
        ("没说总线，通信冲突怎么验", "通信"),
    ],
)
def test_ask_for_scope_only_with_distinct_eligible_sources(q, term):
    heading = "测距误差、输出口带载、接口吞吐、通信冲突"
    pages = [
        multi(s, (heading, "核对记录"), ("输出口带载补充", "另查输出口")) for s in ("EntryA", "EntryB")
    ]
    rows, state, hint = find(q, pages)
    assert state == "ambiguous" and term in hint
    assert {p.asset["asset_id"] for _, p in rows} == {"EntryA", "EntryB"}
    assert {p.heading for _, p in rows} == {heading}
    assert find(q, pages, visible=[pages[0]])[1] != "ambiguous"


def test_iperf_needs_an_explicit_reference_and_must_not_pick_a_workflow():
    bad = [
        feature("Radio", "吞吐量", "测量网络速率"),
        case("procedure", "测速", "## 汇总\n用 iperf 测速"),
    ]
    assert not find("iperf 吞吐怎么验", bad)[0]
    good = feature("Line", "吞吐量", "使用 iperf 记录网络速率")
    rows, state, _ = find("iperf 吞吐怎么验", [*bad, good])
    assert state == "found" and [p.asset["asset_id"] for _, p in rows] == ["Line"]


@pytest.mark.parametrize(
    "q,passage",
    [
        ("同一台机器的频率", "记录工作频率"),
        ("温度几分钟记录一次", "每 12 分钟记录指定位置温度"),
        ("多久读取一次", "每 1.3 秒读取信号"),
        ("控制器扫频", "输入 48 Hz 至 87 kHz，检查响应"),
        ("吞吐按哪个速率下限", "吞吐要求按规格书中规定的下限"),
        ("按什么带宽上限", "吞吐按相关合同的上限"),
    ],
)
def test_sampling_and_project_qualifiers_can_be_resolved(q, passage):
    from kb.handbook_evidence import supported

    assert supported(terms.norm(q), terms.norm(passage))


@pytest.mark.parametrize(
    "q,passage",
    [
        ("确认 1 台样机", "记录工作频率"),
        ("要求一次通过", "需要三次通过"),
        ("几分钟记录一次", "每隔一段时间记录一次"),
        ("控制器扫频", "检查 49 Hz 响应"),
        ("吞吐速率下限多少", "吞吐满足规格书的下限"),
        ("按什么速率上限", "吞吐满足规格书的下限"),
        ("按什么带宽上限 22Mbps", "带宽按合同的上限"),
        ("按什么速率上限", "按确认书的上限"),
    ],
)
def test_reference_is_not_a_number(q, passage):
    from kb.handbook_evidence import supported

    assert not supported(terms.norm(q), terms.norm(passage))


def test_asset_label_can_supply_a_channel_but_not_the_number_or_an_override():
    from kb.handbook_evidence import supported

    q = terms.norm("输出电流 871mA")
    assert supported(q, terms.norm("负载 0.871 A"), subject="输出供电")
    assert not supported(q, terms.norm("输入 0.871 A"), subject="输出供电")
    assert not supported(q, terms.norm("待定"), subject=q)


def test_user_limit_does_not_misrepresent_a_partial_pair():
    page = multi("Socket", EVENT, CYCLE)
    query = SimpleNamespace(q=BOTH, filters={}, criteria=None, limit=1)
    from kb.handbook_search import _matches

    rows, state, note = _matches([page], query, [page])
    assert state == "insufficient_evidence"
    assert rows == [] and "limit" in note
