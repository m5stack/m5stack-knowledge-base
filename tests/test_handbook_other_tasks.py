"""Reader support, programming and attachment questions retain their own scope."""

from types import SimpleNamespace

import pytest

from kb import handbook_terms as terms
from tests.handbook_fixture import H, P, ask, dataset, identity


def body(q):
    return SimpleNamespace(q=q, criteria=None, collections=[], filters={}, include_history=False)


@pytest.mark.parametrize(
    "q",
    [
        "How can I check an open support ticket?",
        "How do I verify my repair request?",
        "售后服务的检测要求和日志上传步骤",
        "怎么取消设备测试预约",
        "我提交的测试任务怎么查进度",
        "预约在线演示，设备测试如何排队",
        "测试串口，ESP-IDF 监听哪个事件",
        "Python 测试例子用了什么库",
        "Arduino test example code for the wake event",
        "气压传感器量程下限是多少",
        "电流采样率能到多少",
    ],
)
def test_other_user_tasks_do_not_implicitly_select_tests(q):
    assert not terms.requested(body(q))


@pytest.mark.parametrize(
    "q",
    [
        "嵌软手册里 Arduino 库合并测试的要求",
        "物料验证中 ADC 的精度应该怎么验",
        "量程上限在校准时怎么验收",
        "Arduino 库合并前要完成的测试",
        "功耗台架采样报告的格式",
    ],
)
def test_preserve_an_explicit_process(q):
    assert terms.requested(body(q)) and terms.private(q)


@pytest.mark.parametrize(
    "q",
    [
        "Orbit93 规范 PDF 在哪",
        "Orbit93 测试报告有没有附件",
        "Orbit93 的出厂固件压缩包",
        "Orbit93 出厂固件电流采样电路",
    ],
)
def test_an_authorized_product_file_can_mention_a_process(q):
    with dataset() as (store, db, _):
        assert not terms.preferred(store, db, [P, H], body(q))
        assert terms.preferred(store, db, [H], body(q))
        assert not terms.preferred(store, db, [P], body(q))
        forced = body(q)
        forced.criteria = {}
        assert terms.preferred(store, db, [P, H], forced)
        result = ask(store, db, identity(db, [P, H]), q=q)
        assert result["retrieval"]["reason"] != "handbook"
        assert not store.models.called


def test_an_explicit_request_can_keep_a_support_case_in_the_handbook():
    q = "嵌软手册，设备测试任务的合格判据"
    with dataset() as (store, db, _):
        result = ask(store, db, identity(db, [P, H]), q=q)
        assert result["retrieval"]["reason"] == "handbook"
        assert not store.models.called
