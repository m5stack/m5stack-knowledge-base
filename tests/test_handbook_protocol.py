"""A weak test hint cannot hide the visible meaning of a device packet."""

import pytest

from kb import worker
from kb.db import transaction
from kb.media import PROTOCOLS
from tests.handbook_fixture import H, P, ask, dataset, identity
from tests.test_protocol_context import put

FRAME = """# Module13.2 PulseMeter UART 控制协议

## 数据包说明

标志字段为读数有效标志。后续一个字节存放读数。

### 读数

串口返回的读数需要结合有效标志判断。
"""


@pytest.fixture
def paired():
    with dataset() as (store, db, _):
        with transaction(db):
            db.execute("INSERT INTO collections VALUES(?,'sync',1)", (PROTOCOLS,))
            put(db, store, "M912", FRAME.splitlines()[0][2:], FRAME)
        assert worker.run(store, once=True) == {"ready": 1}

        def run(q, scopes=(PROTOCOLS, H, P), **kw):
            return ask(store, db, identity(db, list(scopes)), q=q, retrieval="local", **kw)

        yield run
        assert not store.models.called


@pytest.mark.parametrize(
    "question",
    [
        "PulseMeter 模块串口包怎么判断读数有效？标志必须等于 1 吗？",
        "M912 的返回帧怎么判断读数是否有效？",
        "Module13.2 PulseMeter 怎么判断串口包的有效标志？",
    ],
)
def test_visible_packet_meaning_is_independent_of_handbook_permission(paired, question):
    plain = paired(question, [PROTOCOLS])
    assert plain["results"] and "protocol_review" in plain
    for scopes in ([PROTOCOLS, H], [PROTOCOLS, P, H]):
        mixed = paired(question, scopes)
        assert mixed["retrieval"]["reason"] == "product_protocol"
        assert mixed["results"] == plain["results"]
        assert mixed["outcome"] == plain["outcome"]
        assert mixed["protocol_review"] == plain["protocol_review"]


@pytest.mark.parametrize(
    "question,options",
    [
        ("PulseMeter 模块串口包怎么判断读数有效？", {"criteria": {}}),
        ("PulseMeter 模块串口包怎么判断读数有效？", {"collections": [H]}),
        ("PulseMeter 模块串口包怎么判断读数有效？", {"filters": {"role": "test"}}),
        ("嵌软对 M912 返回帧怎么判断读数有效？", {}),
        ("PulseMeter 串口包怎么判断读数有效的验收标准？", {}),
        ("M912 串口包怎么判断读数有效，有哪些测试规范？", {}),
        ("M912 串口包怎么判断读数有效？出厂测试有哪些约束？", {}),
        ("不存在的设备串口包怎么判断读数有效？", {}),
    ],
)
def test_criteria_and_scope_take_precedence(paired, question, options):
    result = paired(question, **options)
    assert result["retrieval"]["reason"] == "handbook"
    assert "protocol_review" not in result


def test_an_unauthorized_protocol_cannot_affect_routing(paired):
    q = "PulseMeter 模块串口包怎么判断读数有效？"
    for scope in ([H], [P, H]):
        result = paired(q, scope)
        assert result["retrieval"]["reason"] == "handbook"
        assert "protocol_review" not in result
