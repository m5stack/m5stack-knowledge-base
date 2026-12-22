"""Staff support needs both an identified service and local source evidence."""

import pytest

from kb import portal, semantic
from tests import test_portal_search as guides
from tests import test_unified as mixed

db = guides.db
site = mixed.site


@pytest.mark.parametrize(
    "question",
    [
        "代理订阅最多能绑定几台电脑？",
        "申请的临时凭据多少天后过期？",
        "碰到 HTTP 403 该联系谁？",
        "服务提示 502，是不是只有一种原因？",
        "418 该找谁处理？",
        "身份认证错误怎么解决？",
        "这个账号是哪个应用的？",
        "临时凭证能用多久？",
        "错误代码 410，应该怎么处理？",
        "用户凭据是谁发的？",
        "登录时身份验证未通过，要找谁？",
        "哪个系统的 apiKey？",
        "这个令牌属于哪种平台？",
        "[REDACTED] 是哪家平台的密钥？",
        "DewPort 的帐号要去哪里激活？",
        "同事说 DewPort 就是 Orbit，注册后能找谁激活？",
        "账号没开通，需要谁审核？",
        "服务认证失败，谁能处理？",
        "登录失败需要联系哪个管理员？",
    ],
)
def test_unresolved_access_stays_local_even_without_a_matching_guide(db, question):
    desk = guides.add(
        db,
        "desk.md",
        "Orbit 智能服务",
        "申请开通账号后联系管理员激活。\n\n服务认证失败时收到 HTTP 403，请检查是否登录。"
        "\n\n代理订阅绑定后检查电脑设置。",
    )
    docs = [desk]
    assert portal.local_request(question)
    assert not portal.preferred([], question, passages=lambda _: True)
    assert portal.preferred(docs, question, passages=lambda _: False)
    assert not portal.search(db, docs, question, 2)["results"]


def test_access_action_alone_cannot_supply_an_authority_or_a_lifetime(db):
    org = guides.add(
        db,
        "account.md",
        "Vega 接入",
        "申请开通账号后联系管理员激活。\n\n服务认证失败时联系管理员。"
        "\n\n临时凭据申请完成后，操作日志保留 30 天。"
        "\n\n临时凭据过期后操作日志保留 20 天。"
        "\n\n接口状态显示 500 mA 时请重启设备。",
    )
    for q in (
        "账号找谁开通？",
        "服务认证失败，联系管理员吗？",
        "Vega 临时凭据的有效期是多少天？",
        "Vega 临时凭据多久过期？",
        "Vega 接口报 500，应该怎么做？",
    ):
        assert not portal.search(db, [org], q, 2)["results"]
    guides._paired_excerpt(db, [org], "Vega 账号找谁开通？", org, 3)
    guides._paired_excerpt(db, [org], "Vega 服务认证失败，联系管理员吗？", org, 5)
    valid = guides.add(db, "grant.md", "Vega 授权", "临时凭据的有效期是 14 天。")
    for q in ("Vega 临时凭据的有效期是多少天？", "Vega 临时凭据多久过期？"):
        guides._paired_excerpt(db, [org, valid], q, valid, 3)
    other = guides.add(db, "other.md", "Vega 令牌", "临时凭据 14 天后过期。")
    guides._paired_excerpt(db, [org, other], "Vega 临时凭据多久过期？", other, 3)


def test_a_subscription_limit_is_not_the_observed_count_or_a_different_operation(db):
    q = "Orbit 代理订阅最多能绑定几台电脑？"
    notes = guides.add(
        db,
        "usage.md",
        "Orbit 代理订阅",
        "目前已绑定 3 台电脑。\n\n至少绑定 2 台电脑。\n\n最多激活 4 台电脑。"
        "\n\n最多绑定 6 台手机。\n\n代理订阅最多绑定 8 台电脑。",
    )
    guides._paired_excerpt(db, [notes], q, notes, 11)
    for i, count in enumerate(("目前已绑定 3 台电脑", "至少绑定 2 台电脑", "最多激活 4 台电脑")):
        other = guides.add(db, f"usage-{i}.md", "Orbit 代理订阅", f"代理订阅{count}。")
        assert not portal.search(db, [other], q, 1)["results"]
    guides._paired_excerpt(db, [notes], q.replace("最多", "至少"), notes, 5)


def test_a_support_topic_in_a_title_does_not_name_the_service(db):
    access = guides.add(db, "a.md", "Orbit 账号开通", "请联系管理员开通账号。")
    login = guides.add(
        db, "b.md", "Vega 登录失败", "登录失败后请联系管理员。\n\nAPI Key 过期后请重建。"
    )
    local = guides.add(db, "c.md", "远行助手", "登录失败后请重试。")
    docs = [access, login, local]
    for q in ("申请账号找谁开通？", "登录失败怎么办？", "API Key 过期怎么办？"):
        assert not portal.search(db, docs, q, 3)["results"]
    for service, doc in (("Vega", login), ("远行助手", local)):
        q = f"{service} 登录失败怎么办？"
        guides._paired_excerpt(db, docs, q, doc, 3)
        assert portal.search(db, docs, q, 3)["total"] == 1


@pytest.mark.parametrize(
    "question",
    [
        "接口返回 500 mA 是过流吗？",
        "接口显示 500 次，最多支持多少条记录？",
        "固件请求 HTTP 404 怎么调试？",
        "开发板开机显示 502 错误",
        "屏幕显示 401 是传感器故障吗？",
        "UIFlow2 提示 HTTP 403，怎么处理？",
        "用 Python 解析 HTTP 503 返回值",
        "K987X 接口报错 418 谁负责维护？",
        "Magnolia API 返回 HTTP 404？",
        "如何订阅 MQTT 主题或更换凭据？",
        "如何激活设备账号？",
        "如何申请云平台账号？",
        "M5Stack 账号如何注册？",
        "如何申请 Azure API Key？",
        "I2C 寄存器接口报 500",
        "下载报错 403 的操作手册",
    ],
)
def test_status_numbers_and_auth_words_do_not_claim_technical_questions(db, question):
    doc = guides.add(db, "help.md", "Orbit 接入", "请检查账号是否已激活。")
    assert not portal.preferred([doc], question, passages=lambda _: False)


@pytest.mark.parametrize(
    "question",
    [
        "接口返回 500 mA",
        "接口显示 502 kHz",
        "固件升级返回 504，如何调试？",
        "UIFlow2 解析 HTTP 401",
        "设备启动时 MQTT 订阅失败",
        "驱动代码里如何处理 HTTP 403？",
    ],
)
def test_technical_diagnostic_alone_does_not_block_normal_retrieval(question):
    assert not portal.local_request(question)


def test_missing_authority_does_not_fall_through_to_product_search(site, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(semantic, "apply", lambda *a, **kw: pytest.fail("Unexpected product path"))
        for q in (
            "登录接口提示 503，找谁处理？",
            "临时凭据有效期是多少天？",
            "谁来激活 GlowKit 的账号？",
        ):
            for collection in (None, [portal.COLLECTION]):
                r = mixed.ask(site, q=q, collections=collection, retrieval="auto")
                assert r["retrieval"] == semantic.local("auto", "internal_docs")
                assert r["outcome"] == "not_found" and not r["results"]
    for options in (
        {"collections": ["products-docs"]},
        {"filters": {"locale": "en"}},
        {"filters": {"product": "Magnolia"}},
    ):
        r = mixed.ask(site, q="登录服务失败，应该找谁？", **options)
        assert r["retrieval"]["reason"] != "internal_docs"

    for q in ("Magnolia 的接口返回 HTTP 404", "升级固件时出现 413 怎么处理？"):
        r = mixed.ask(site, q=q, retrieval="local")
        assert r["retrieval"]["reason"] != "internal_docs"
