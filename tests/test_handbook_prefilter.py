"""Keep the handbook's cheap rejection checks semantically transparent."""

import pytest

from kb import handbook_search as search
from kb import handbook_terms as terms


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("USB type-C 9USB-C xUSB-A", "usbc 9usb-c xusb-a"),
        ("Wi-Fi Wi-Fi7 Xwi-fi Wi-Fix", "wifi wi-fi7 xwi-fi wi-fix"),
        ("开箱演示 开箱体验 开箱", "开箱 出厂 开箱 出厂 开箱 出厂"),
        ("蓝牙低功耗与低功耗蓝牙", "ble 与 ble"),
        ("touch point touch screen 触摸面板", "触点 触摸屏 触摸屏"),
        ("power consumption power on", "功耗 开机"),
    ],
)
def test_rewrite_order_and_identifier_boundaries(raw, expected):
    assert terms.norm(raw) == expected


@pytest.mark.parametrize("rule", ["x?sample", "[xy]ample"])
def test_nonliteral_starts_still_match(monkeypatch, rule):
    monkeypatch.setattr(terms, "_PHRASES", ((rule, "matched"),))
    assert terms._compile().search("sample" if rule.startswith("x") else "yample")


def test_skip_unrelated_passages_but_keep_evidence_checks_for_named_features(monkeypatch):
    p = search.Passage(
        {"role": "test", "title": "Moonlit"}, 1, 2, "时长 7 min", "显示", {"important": True}
    )
    called = []
    original = search.handbook_evidence.supported

    def observe(*args, **kwargs):
        called.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(search.handbook_evidence, "supported", observe)

    def score(raw, focused=False):
        query = terms.norm(raw)
        return search._score(p, query, terms.tokens(query), [], focused, "test")

    assert score("") == 1.0
    assert score("indigo") == 0.0
    assert not called
    assert score("indigo", focused=True) > 0.0
    assert score("Moonlit") > 0.0
    assert score("时长 8 min", focused=True) == 0.0
    assert len(called) == 3
