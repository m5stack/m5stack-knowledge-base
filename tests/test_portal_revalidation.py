"""A reported code change is distinct from an API operation on a device."""

import pytest

from kb import db, portal, semantic, worker
from kb.app import create_app
from kb.originals import publish, stage
from tests.test_lan import HOST, session
from tests.test_models import seed
from tests.test_uiflow_queries import button_manual
from tests.test_unified import ask

STAFF, API = portal.COLLECTION, "uiflow2-docs"
GUIDES = {
    "run": """# OrbitLab 和 UIFlow2 预览

## OrbitLab 预览 UIFlow2

更新脚本或改动代码后，重新生成快照。上次截图不得作为验收证据。
""",
    "split": """# Lumen 和 UIFlow2 预览

## Lumen 预览 UIFlow2

改动代码后点击运行。

## 其他应用

上次截图已失效。
""",
    "other": """# Tempo 和 UIFlow2 预览

## 导出图片

改动代码后显示上次截图的文件名。
""",
    "question": """# Solace 和 UIFlow2 预览

## Solace 预览 UIFlow2

修改代码后旧截图是否有效？请联系相关人员。
""",
    "adjacent": """# ElmLab 和 UIFlow2 预览

## ElmLab 预览 UIFlow2

修改代码后显示上次截图的文件名。验收时确认设备授权仍有效。
""",
    "general": """# 企业知识库使用指南

## 多款共用产品页如何选图

多款共用产品页要如何选择图纸？先核实图例和产品型号。
""",
    "files": """# 企业知识库文件指南

## 选择结构件

不同型号的结构件需要核对产品页上的版本和完整文件名。
""",
}


@pytest.fixture
def library(store, monkeypatch):
    store.migrate()
    seed(
        store,
        button_manual(),
        collection=API,
        product="UIFlow2",
        family="hardware",
        role="api_reference",
        locale="en",
        subject="Button",
    )
    with store.connect() as conn, db.transaction(conn):
        conn.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (STAFF,))
        for key, text in GUIDES.items():
            path = key + ".md"
            meta = {
                "source": STAFF,
                "repo": STAFF,
                "source_rev": "a" * 40,
                "path": path,
                "path_in_repo": "doc/" + path,
                "title": text.splitlines()[0][2:],
                "family": "综合",
                "locale": "zh_CN",
                "role": "guide",
            }
            publish(conn, STAFF, key, meta, stage(store, path, text.encode()))
    assert worker.run(store, once=True) == {"ready": len(GUIDES)}
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{API},{STAFF}")
    with session(create_app(store)) as http:
        yield http


def test_preview_review_needs_joint_evidence_and_stays_local(library, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("An authorized staff result must stay local")

    monkeypatch.setattr(semantic, "apply", forbidden)
    for q in (
        "OrbitLab 预览 UIFlow2 后修改了代码，旧截图还能用来验收吗？",
        "OrbitLab 里 UIFlow2 脚本更新后可以沿用上次的画面吗？",
        "OrbitLab 和 UIFlow2 改动代码后要不要重新生成快照？",
    ):
        assert portal.local_request(q)
        for scope in (None, [STAFF]):
            hit = ask(library, q=q, collections=scope, retrieval="auto", context_chars=350, limit=1)
            row = hit["results"][0]
            assert row["citation"]["collection"] == STAFF
            assert row["citation"]["line_start"] == 5
            assert "不得作为验收证据" in row["context"]["text"]


def test_no_alias_or_cross_section_substitute_for_a_repeat_rule(library):
    for name in ("Lumen", "Tempo", "Nimbus", "Solace", "ElmLab"):
        q = f"{name} 的 UIFlow2 预览修改代码后，旧截图还算数吗？"
        hit = ask(library, q=q, retrieval="local")
        assert not hit["results"] and hit["retrieval"]["reason"] != "internal_docs"


@pytest.mark.parametrize(
    "q",
    [
        "UIFlow2 预览后的代码有变化，还能用原来的截图验收吗？",
        "陌生应用 UIFlow2 代码改了，原来的截图还能作验收证据吗？",
        "OtherLab 的 UIFlow2 代码改了，旧截图能继续使用吗？",
    ],
)
def test_no_service_rule_asks_for_the_platform_not_a_device_method(library, monkeypatch, q):
    def forbidden(*_args, **_kwargs):
        pytest.fail("An unresolved service validation question should skip semantic retrieval")

    monkeypatch.setattr(semantic, "apply", forbidden)
    for scope in (None, [API]):
        response = ask(library, q=q, collections=scope)
        assert not response["results"] and response["outcome"] == "ambiguous"
        assert response["retrieval"]["route"] == "local"
        assert "服务名称" in response["clarification"]
        assert "OrbitLab" not in str(response)


def test_preserve_scopes_and_api_precedence(library, monkeypatch, store):
    def forbidden(*args, **kwargs):
        pytest.fail("Do not probe a staff guide for this scope or method")

    monkeypatch.setattr(portal, "search", forbidden)
    monkeypatch.setattr(portal, "document_index", forbidden)
    q = "OrbitLab 用 UIFlow2 修改代码后，上次截图是否有效？"
    for options in [{"collections": [API]}, {"filters": {"subject": "Button"}}]:
        assert not ask(library, q=q, retrieval="local", **options)["results"]
    for end in ["调用 BtnA.isPressed() 截图复测", "调用哪个函数抓取上次截图作为证据？"]:
        answer = ask(library, q="OrbitLab 用 UIFlow2 改了代码，" + end, retrieval="local")
        assert answer["retrieval"]["reason"] != "internal_docs"
    method = ask(library, q="UIFlow2 判断 BtnA 是否被按下用什么方法？")
    assert method["results"][0]["heading"] == "Button.isPressed()"
    monkeypatch.setenv("KB_LAN_COLLECTIONS", API)
    with session(create_app(store)) as only_api:
        assert not ask(only_api, q=q, retrieval="local")["results"]
        assert only_api.post("/api/v1/search", json={"q": q, "collections": [STAFF]}).status_code == 403


@pytest.mark.parametrize(
    "end",
    [
        "上次截图可以保存几天作为证据？",
        "旧截图还能用来验收电池寿命吗？",
        "预览需要复测几次？",
        "上次的运行结果能上传云端验收吗？",
        "之前的运行结果可以保留吗？",
        "要重新运行并生成快照吗？",
        "应该用什么接口读取之前的截图？",
        "想知道之前截图的分辨率是否有效。",
        "如何下载截图示例？",
        "上次截图是否有效，另外请给我原理图。",
    ],
)
def test_output_keywords_do_not_erase_qualifiers(end):
    assert not portal.run_review("OrbitLab 的 UIFlow2 代码改了，" + end)


def test_explicit_staff_scope_ranks_the_requested_object_without_hiding_other_guides(library):
    q = "多款共用产品页要如何选择结构件？"
    for scope in (None, [STAFF]):
        hit = ask(library, q=q, collections=scope)
        assert "完整文件名" in hit["results"][0]["snippet"]
        if scope:
            assert any("图例" in row["snippet"] for row in hit["results"][1:])
