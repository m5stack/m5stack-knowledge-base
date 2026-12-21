"""UIFlow2 sample delivery must stay distinct from API evidence and unrelated originals."""

import pytest

from kb import uiflow_examples
from kb.db import transaction
from kb.media import UIFLOW
from kb.originals import publish, stage
from tests.test_mcp_write import rpc
from tests.test_uiflow_formats import BLOCKS

PYTHON = b"# example only\n"
SOURCE = "examples/hardware/canvas/probe7_draw_image_example.py"
BLOCK = "examples/hardware/canvas/probe7_draw_image_example.m5f2"


@pytest.fixture
def library(client, key, store):
    paths = [
        SOURCE,
        BLOCK,
        "examples/hardware/canvas/probe7_pro_draw_image_example.py",
        "examples/hardware/canvas/probe7_draw_image_scroll_example.py",
        "examples/network/probe7_http_get_example.m5f2",
        "examples/network/probe7_send_receive_example.py",
        "examples/controllers/probe7_list_example.py",
        "examples/controllers/probe7_canvas_example.m5f2.py",
        "examples/controllers/probe7_can_send_example.py",
        "examples/controllers/probe7_can_receive_example.py",
        "examples/hardware/probe7_key_example.py",
        "examples/unit/probe7_key_example.py",
    ]
    with store.connect() as db, transaction(db):
        for i, path in enumerate(paths):
            publish(
                db,
                UIFLOW,
                f"example-{i}",
                {
                    "path": path,
                    "role": "example",
                    "kind": "source_code",
                    "family": path.split("/")[1],
                    "product": "UIFlow2",
                },
                stage(store, path.rsplit("/", 1)[-1], BLOCKS if path.endswith(".m5f2") else PYTHON),
            )
    return key(scopes=["search", "files.read"], search_collections=[UIFLOW], files_collections=[UIFLOW])


def files(client, headers, q, **options):
    args = dict(q=q, retrieval="local", **options)
    response = client.post("/api/v1/search", headers=headers, json=args)
    assert response.status_code == 200
    body = response.json()
    assert rpc(client, headers, "search", args) == body
    return body["files"]


@pytest.mark.parametrize(
    "q,expected",
    [
        ("Download UIFlow2 sample probe7_draw_image_example.py", SOURCE),
        ("Please download UIFlow2 sample probe7_draw_image_example.py.", SOURCE),
        ("下载 UIFlow2 里 Probe7 draw image 示例代码", SOURCE),
        ("下载 UIFlow2 里 Probe7 draw image 示例的 .m5f2 文件", BLOCK),
        ("UIFlow 2.0 Probe7 draw image 示例工程，想要 .py 原文件", SOURCE),
        ("给我 UIFlow2 的 Probe7 draw image Blockly 示例原件 .m5f2", BLOCK),
        ("UIFlow2 下载 Probe7 image draw 示例代码 .py", SOURCE),
        ("UIFlow2 Probe7 draw image MicroPython 示例原件 .py", SOURCE),
        ("Download UIFlow2 sample " + BLOCK, BLOCK),
        (
            "下载 UIFlow2 示例 examples/unit/probe7_key_example.py",
            "examples/unit/probe7_key_example.py",
        ),
        (
            "Download UIFlow2 sample probe7_canvas_example.m5f2.py",
            "examples/controllers/probe7_canvas_example.m5f2.py",
        ),
        ("UIFlow2 Probe7 HTTP GET 示例的 .m5f2 文件", "examples/network/probe7_http_get_example.m5f2"),
        (
            "下载 UIFlow2 Probe7 send receive 示例 .py",
            "examples/network/probe7_send_receive_example.py",
        ),
        ("下载 UIFlow2 Probe7 list 示例 .py", "examples/controllers/probe7_list_example.py"),
    ],
)
def test_exact_project_identity_and_download(client, library, q, expected):
    found = files(client, library, q)
    assert found["outcome"] == "found"
    assert [r["path"] for r in found["results"]] == [expected]
    response = client.get(found["results"][0]["links"]["original"], headers=library)
    assert response.status_code == 200
    assert response.content == (BLOCKS if expected.endswith(".m5f2") else PYTHON)


@pytest.mark.parametrize(
    "q",
    [
        "下载 UIFlow2 Probe7X draw image 示例 .py",
        "下载 UIFlow2 Probe7 draw image v9 示例 .py",
        "UIFlow2 下载 Probe7 mini draw image 示例 .m5f2",
        "Download UIFlow2 sample probe7_draw_image_example_v2.py",
        "Download UIFlow2 sample probe7_draw_image_example.pyw",
        "下载 UIFlow2 Probe7 draw image 示例 .ino 文件",
        "下载 UIFlow2 示例 probe7_canvas_example.m5f2",
        "下载 UIFlow2 Probe7 draw image 示例 .m5f2 .py",
        "UIFlow2 下载 Blockly 示例 probe7_draw_image_example.py",
        "下载 UIFlow2 例程 Probe8 probe7_draw_image_example.py",
        "下载 UIFlow2 示例 examples/other/probe7_key_example.py",
        "下载 UIFlow2 示例 ../probe7_key_example.py",
        "UIFlow2 下载示例 probe7_can_send_example.py probe7_can_receive_example.py",
    ],
)
def test_never_substitute_a_neighbor_or_wrong_format(client, library, q):
    result = files(client, library, q)
    assert result["outcome"] == "not_found"
    assert result["results"] == []


def test_no_default_when_a_qualifier_is_missing(client, library):
    for name, count in [
        ("Probe7 can 示例 .py", 2),
        ("Probe7 draw 示例 .m5f2", 1),
        ("示例 probe7_key_example.py", 2),
    ]:
        result = files(client, library, "UIFlow2 下载 " + name)
        assert result["outcome"] == "ambiguous"
        assert len(result["results"]) == count
        assert all("links" not in r for r in result["results"])
    exact = files(
        client, library, "下载 UIFlow2 示例 probe7_key_example.py", filters={"family": "unit"}
    )
    assert exact["outcome"] == "found" and exact["results"][0]["path"].startswith("examples/unit/")


def test_two_formats_are_one_logical_example_only_in_the_same_folder(client, library):
    q = "下载 UIFlow2 里 Probe7 draw image 示例文件"
    pair = files(client, library, q)
    assert pair["outcome"] == "found"
    assert {r["path"] for r in pair["results"]} == {BLOCK, SOURCE}
    assert files(client, library, q, selection="one")["outcome"] == "ambiguous"
    missing = files(client, library, "下载 UIFlow2 里 Probe7 unknown draw image 示例文件")
    assert missing["outcome"] == "not_found"
    repeated = files(client, library, "下载 UIFlow2 里 Probe7 key 示例文件")
    assert repeated["outcome"] == "ambiguous"
    assert not any(r.get("links") for r in repeated["results"])


def test_explicit_filters_pagination_and_permissions(client, library, key):
    q = "下载 UIFlow2 示例 probe7_draw_image_example.py"
    for filters in [{"ext": ".m5f2"}, {"role": "api_reference"}, {"family": "unit"}]:
        assert files(client, library, q, filters=filters)["outcome"] == "not_found"
    other = key(
        scopes=["files.read", "search"],
        files_collections=["products-docs"],
        search_collections=["products-docs"],
    )
    assert files(client, other, q)["outcome"] == "not_found"
    forbidden = client.post("/api/v1/search", headers=other, json={"q": q, "collections": [UIFLOW]})
    assert forbidden.status_code == 403
    q = "列出 UIFlow2 Probe7 can 示例 .py"
    first = files(client, library, q, limit=1)
    second = files(client, library, q, limit=1, cursor=first["next_cursor"])
    assert first["outcome"] == second["outcome"] == "found"
    assert first["total"] == second["total"] == 2
    assert first["results"][0]["path"] != second["results"][0]["path"]


@pytest.mark.parametrize(
    "question",
    [
        "UIFlow2 如何运行示例工程 .m5f2？",
        "UIFlow2 M5.Display.drawImage() 如何使用？",
        "UIFlow2 示例下载失败怎么处理",
        "UIFlow2 安装教程",
        "UIFlow 1.0 示例工程 .py",
        "UIFlow2.5 示例工程 .py",
        "Probe7 产品相册",
        "UIFlow2 Probe7 原理图 PDF",
    ],
)
def test_non_examples_stay_in_their_original_route(question):
    assert uiflow_examples.request(question) is None
