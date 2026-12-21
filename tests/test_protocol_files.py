"""Exercise the published product -> embedded protocol -> original file path."""

import io
import json
import sys

import pytest

from kb import worker
from kb.app import create_app
from kb.client import fetch_original as files
from kb.client import read
from kb.db import transaction
from kb.originals import publish, stage
from ops.media_bundle import IMAGES, PDFS, PRODUCTS, PROTOCOLS
from tests import test_media_sync as fixture
from tests.test_lan import HOST, session
from tests.test_unified import ask

ALL = [PRODUCTS, PROTOCOLS, IMAGES, PDFS]
SECTION = "## 通信协议\n"
TEXT = """# Point

## 通信协议

#### 主控与扩展板

| 指令 | 说明 |
| --- | --- |
| Motor | 0x19 |
| Motor2 | 0x27 |

#### 参数

![Image](size.png)
[Point RS485 Protocol](serial.pdf)

## 固件

| 指令 | 说明 |
| --- | --- |
| Reset | 0x22 |

![Other](not-a-protocol.png)
"""
PROTOCOL = """# ModuleCAN UART 控制协议

## 1. 串口设置

| 项目 | 值 |
| --- | --- |
| 接口 | UART |

[Registers](commands.pdf)
![Examples](plot.png)
"""


@pytest.fixture
def catalog(store, admin, monkeypatch, tmp_path):
    monkeypatch.setattr(fixture, "PROTOCOL", PROTOCOL.encode())
    folder = fixture.bundle(
        tmp_path,
        monkeypatch,
        TEXT.replace("#### 参数", fixture.EMBED + "\n#### 参数"),
        "# Tool\n" + SECTION + fixture.EMBED,
    )
    fixture.sync_products(store, folder)
    fixture.pack(
        folder,
        {
            "size.png": fixture.png(),
            "not-a-protocol.png": fixture.png(3),
            "serial.pdf": fixture.pdf("RS485"),
        },
    )
    fixture.pack(
        folder, {"commands.pdf": fixture.pdf("UART"), "plot.png": fixture.png(4)}, part="protocol-media"
    )
    fixture.apply(store, folder)
    assert not worker.run(store, once=True).get("failed")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", ",".join(ALL))
    with session(create_app(store)) as http:
        yield http


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("列出 Point 的通信协议附件", {"size.png", "serial.pdf", "commands.pdf", "plot.png"}),
        (
            "List T1 communication protocol attachments",
            {"size.png", "serial.pdf", "commands.pdf", "plot.png"},
        ),
        ("列出 T1 产品页通信协议章节的图片附件", {"size.png"}),
        ("列出 Tool 的 UART 协议页引用的 PDF 附件", {"commands.pdf"}),
        ("T1 通信协议里的参数附图", {"size.png"}),
        ("T1 RS485 Protocol PDF", {"serial.pdf"}),
        ("U1 的通信协议图片", {"plot.png"}),
        ("下载 T1 的 UART 协议 Markdown 文件", {"UART.md"}),
    ],
)
def test_two_distinct_layers(catalog, q, expected):
    data = ask(catalog, q=q)["files"]
    assert data["outcome"] == "found" and data["match_scope"] == "protocol_section"
    assert data["review_required"]
    results = data["results"]
    assert len(results) == len(expected)
    assert {x.get("media", {}).get("filename", x["filename"]) for x in results} == expected
    assert all(row["links"]["original"] for row in results)
    for row in results:
        cite = row["source_citation"]
        if cite["collection"] == PROTOCOLS:
            origin = row["protocol_origin"]
            assert origin["citation"]["collection"] == PRODUCTS
            assert origin["sku"] == ("U1" if "Tool" in q or "U1" in q else "T1")
            assert origin["citation"]["asset_id"] != cite["asset_id"]
        else:
            assert cite["collection"] == PRODUCTS and "protocol_origin" not in row


@pytest.mark.parametrize(
    "q",
    [
        "T1 CAN 版协议 PDF",
        "T1X 通信协议附件",
        "T1-Pro 通信协议附件",
        "T1 通信协议中的寄存器时序图",
        "T1 通信协议里的芯片用户手册",
        "T1 整机控制协议 PDF",
        "Point 的 I2C 协议页引用的图片附件",
        "U1 的 RS485 通信协议 PDF",
        "U1 RUI3 固件 AT 协议附件",
        "Tool 通信协议的参数图",
    ],
)
def test_no_guess_from_an_adjacent_board_or_part(catalog, q):
    packet = ask(catalog, q=q)
    assert packet["outcome"] == "not_found" and not packet["files"]["results"]


def test_clarification_and_conflicting_constraints(catalog):
    prompt = "T1 通信协议附件"
    data = ask(catalog, q=prompt)["files"]
    assert data["outcome"] == "ambiguous" and data["total"] == 4 and data["clarification"]
    assert not any("links" in row for row in data["results"])
    for spec in [{"sku": "U1"}, {"product": "Tool"}, {"sku": "T1", "product": "Tool"}]:
        assert not ask(catalog, q=prompt, filters=spec)["files"]["results"]
    for kw in [
        {"collections": [IMAGES]},
        {"evidence_collections": [PRODUCTS]},
        {"evidence_collections": [PROTOCOLS]},
        {"filters": {"ext": "png"}},
    ]:
        assert not ask(catalog, q="T1 UART 协议 PDF", **kw)["files"]["results"]


@pytest.mark.parametrize("text", [[PRODUCTS], [PROTOCOLS], []])
def test_no_derived_relationship_without_both_proofs(catalog, client, key, text):
    auth = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=[PDFS],
        text_collections=text,
        search_collections=ALL,
    )
    answer = (
        client.post("/api/v1/search", headers=auth, json={"q": "Tool 通信协议 PDF"})
        .raise_for_status()
        .json()
    )
    assert answer["outcome"] == "not_found" and not answer["files"]["results"]


@pytest.mark.parametrize("mcp", [False, True])
def test_follow_both_sources_and_refuse_a_stale_binding(catalog, monkeypatch, mcp):
    answer = ask(catalog, q="Tool 通信协议 PDF")["files"]
    data = files.file_results(answer)
    (item,) = data["results"]
    assert item["protocol_origin"]["sku"] == "U1"

    def parse(*options):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
        return read.parse(["--from-file", "1", *(["--mcp"] if mcp else []), *options])

    direct = read.request(catalog, parse())
    assert direct["text"].startswith("[Registers]") and direct["citation"]["collection"] == PROTOCOLS
    result = read.request(catalog, parse("--source-sku", "U1"))
    assert result["source_sku"] == "U1" and result["text"].startswith("<MarkdownPreview")
    with pytest.raises(SystemExit):
        parse("--source-sku", "T1")
    item["source_citation"]["revision"] += 1
    with pytest.raises(files.Failure, match="source_changed_or_unavailable"):
        read.request(catalog, parse("--source-sku", "U1"))
    item["source_citation"]["revision"] -= 1
    item["protocol_origin"]["citation"]["sha256"] = "e" * 64
    with pytest.raises(files.Failure, match="source_changed_or_unavailable"):
        read.request(catalog, parse("--source-sku", "U1"))


def test_replaced_product_suppresses_only_its_own_binding(catalog, store):
    for q in ("T1 UART 协议 Markdown", "T1 UART 通信协议"):
        assert ask(catalog, q=q)["outcome"] == "found"
    by_name = {a["product"]: a for a in fixture.current(store, PRODUCTS)}
    page = by_name["Point"]
    with store.connect() as db, transaction(db):
        fields = {k: page[k] for k in ("path", "sku", "product", "source_rev", "kind")}
        publish(
            db,
            PRODUCTS,
            page["doc_key"],
            fields,
            stage(store, page["path"], b"# New\n"),
            expected=page["revision"],
        )
    assert worker.run(store, once=True) == {"ready": 1}
    assert not ask(catalog, q="T1 通信协议附件")["files"]["results"]
    assert ask(catalog, q="U1 通信协议 PDF")["files"]["total"] == 1
    for q in ("{} UART 协议 Markdown", "{} UART 通信协议", "{} 通信协议"):
        assert ask(catalog, q=q.format("T1"))["outcome"] != "found"
        assert ask(catalog, q=q.format("U1"))["outcome"] == "found"
    assert "_published_codes" not in json.dumps(ask(catalog, q="U1 UART 协议 Markdown"))


def test_filter_and_query_must_refer_to_the_same_owner_even_in_text(catalog):
    for q in ("T1 通信协议", "T1 UART 通信协议", "T1 UART 协议 Markdown"):
        for filters in ({"sku": "U1"}, {"product": "Tool"}):
            assert ask(catalog, q=q, filters=filters)["outcome"] != "found"
    for evidence in (PDFS, PROTOCOLS):
        assert not ask(catalog, q="T1 UART 协议 Markdown", evidence_collections=[evidence])["files"][
            "results"
        ]
    assert ask(catalog, q="T1 UART 协议 Markdown", evidence_collections=[PRODUCTS])["files"]["results"]


def test_explicit_bus_is_more_specific_than_an_inventory_request(store, admin, tmp_path, monkeypatch):
    doc = """# Scanner UART 协议 v2.11

## 基本信息

- 波特率 115200

## 寄存器表

| 地址 | 功能 |
| --- | --- |
| 0x81 | 运行 |

[Point I2C Protocol](commands.pdf)
[Tool 通信协议](tool.pdf)
"""
    point = """# Point

## 通信协议

### 固件更新

![示例](flash.png)
[Unit Scanner](scanner.pdf)
"""
    monkeypatch.setattr(fixture, "PROTOCOL", doc.encode())
    folder = fixture.bundle(
        tmp_path, monkeypatch, point + fixture.EMBED, "# Tool\n" + SECTION + fixture.EMBED
    )
    fixture.sync_products(store, folder)
    fixture.pack(folder, {"flash.png": fixture.png(), "scanner.pdf": fixture.pdf("debug")})
    fixture.pack(
        folder,
        {"commands.pdf": fixture.pdf("i2c"), "tool.pdf": fixture.pdf("tool")},
        part="protocol-media",
    )
    fixture.apply(store, folder)
    assert not worker.run(store, once=True).get("failed")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", ",".join(ALL))
    with session(create_app(store)) as http:
        for q in (
            "T1 UART 协议 PDF",
            "T1 协议中的 CAN PDF",
            "T1 协议图",
            "T1 的 V2.1 协议 Markdown",
            "T1 通信协议 V2.1 PDF",
            "T1 帧格式",
        ):
            assert ask(http, q=q)["outcome"] != "found"
        for bus in ("SPI", "I2S", "RS485", "CAN 和 UART", "CAN", "旧版 UART"):
            for field in ("寄存器 0x81", "波特率"):
                assert ask(http, q=f"U1 {bus} 协议{field}")["outcome"] != "found"
        assert "运行" in ask(http, q="U1 UART 协议寄存器 0x81")["results"][0]["snippet"]
        assert "115200" in ask(http, q="U1 UART 协议波特率")["results"][0]["snippet"]
        assert ask(http, q="U1 UART 协议 PDF")["files"]["total"] == 1
        assert ask(http, q="列出 T1 UART 协议页引用的 PDF")["files"]["total"] == 2
        manual = ask(http, q="T1 使用手册", selection="list")["files"]
        assert manual["outcome"] == "ambiguous" and not any(x.get("links") for x in manual["results"])


def test_text_uses_only_the_matching_section_and_table_key(catalog):
    packet = ask(catalog, q="T1 的通信协议原文")
    assert packet["retrieval"]["reason"] == "product_protocol"
    assert packet["results"][0]["citation"]["collection"] == PRODUCTS
    packet = ask(catalog, q="Point 主控与扩展板 Motor 控制的通信帧格式")
    assert packet["results"][0]["snippet"] == "| Motor | 0x19 |"
    for label in ("Motor3", "tor", "Reset", "错误小节 Motor"):
        assert not ask(catalog, q=f"Point {label} 控制的通信帧格式")["results"]
    assert "UART" in ask(catalog, q="Tool 的 UART 协议")["results"][0]["snippet"]
    assert not ask(catalog, q="Tool 的 UART 协议波特率是多少")["results"]


def test_version_in_shared_title_cannot_replace_the_product_version(
    store, client, key, tmp_path, monkeypatch
):
    # Both revisions really do link the same bytes at different lines.
    products = fixture.products
    monkeypatch.setattr(products, "BASE", [products.item(), products.item("Point v1.1", "T1-V11")])
    monkeypatch.setattr(fixture, "PROTOCOL", PROTOCOL.replace("ModuleCAN", "Point v1.1").encode())
    root = fixture.bundle(
        tmp_path,
        monkeypatch,
        "# Point\n" + SECTION + fixture.EMBED,
        "# Point v1.1\n\n" + SECTION + fixture.EMBED,
    )
    fixture.sync_products(store, root)
    fixture.pack(root, {})
    fixture.pack(
        root, {"commands.pdf": fixture.pdf("v1.1"), "plot.png": fixture.png()}, part="protocol-media"
    )
    fixture.apply(store, root)
    assert not worker.run(store, once=True).get("failed")

    auth = key(
        scopes=["search", "text.read", "files.read"],
        text_collections=ALL,
        files_collections=ALL,
        search_collections=ALL,
    )

    def fetch(name, **kw):
        query = {"q": f"列出 {name} 的通信协议附件", **kw}
        return (
            client.post("/api/v1/search", headers=auth, json=query).raise_for_status().json()["files"]
        )

    first = fetch("Point")["results"]
    second = fetch("Point v1.1")["results"]
    assert len(first) == len(second) == 2
    for a, b in zip(first, second, strict=True):
        assert a["source_citation"] == b["source_citation"] and a["asset_id"] == b["asset_id"]
        assert a["protocol_origin"]["sku"] == "T1" and b["protocol_origin"]["sku"] == "T1-V11"
        assert a["protocol_origin"]["citation"]["line_start"] == 3
        assert b["protocol_origin"]["citation"]["line_start"] == 4
    assert not fetch("Point v1.1", filters={"sku": "T1"})["results"]
    assert not fetch("Point v1")["results"]


def test_shared_titles_do_not_override_explicit_attachment_evidence(
    store, admin, tmp_path, monkeypatch
):
    protocol = """# Devices UART 协议 V2.1

## 寄存器表

| 地址 | 说明 |
| --- | --- |
| 0x81 | SPEED |

[Point 专用 UART 协议](point_only.pdf)
[T1 专用 UART 协议](sku_only.pdf)
[Point 专用 I2C 协议](other_bus.pdf)
[Tool UART V2.11 专用协议](other_version.pdf)
"""
    point = "# Point\n" + SECTION + "固定总线地址为 0x41。\n\n" + fixture.EMBED
    tool = "# Tool\n" + SECTION + fixture.EMBED
    monkeypatch.setattr(fixture, "PROTOCOL", protocol.encode())
    folder = fixture.bundle(tmp_path, monkeypatch, point, tool)
    fixture.sync_products(store, folder)
    fixture.pack(folder, {})
    fixture.pack(
        folder,
        {
            f"{name}.pdf": fixture.pdf(name)
            for name in ("point_only", "sku_only", "other_bus", "other_version")
        },
        part="protocol-media",
    )
    fixture.apply(store, folder)
    assert not worker.run(store, once=True).get("failed")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{PRODUCTS},{PDFS},{PROTOCOLS}")
    with session(create_app(store)) as http:

        def selected(q):
            result = ask(http, q=q, selection="list")
            assert "_published_" not in json.dumps(result)
            return {r["media"]["filename"] for r in result["files"]["results"]}

        assert selected("T1 UART 协议 PDF") == {"point_only.pdf", "sku_only.pdf"}
        assert not ask(http, q="T1 的通信帧格式")["results"]
        for stage_no in (1, 2):
            if stage_no == 2:
                updated = fixture.bundle(tmp_path, monkeypatch, "# Point\n没有协议。\n", tool, rev="2")
                fixture.sync_products(store, updated)
                assert not selected("T1 UART 协议 PDF")
                assert "_published_" not in json.dumps(ask(http, q="U1 UART 协议 Markdown"))
            for term in ("协议", "协议文档", "协议正文"):
                assert selected(f"U1 UART {term} PDF") == {"other_version.pdf"}, (stage_no, term)
            assert not selected("U1 UART V2.1 协议 PDF")
            assert not selected("U1 V2.1 协议 PDF")
            assert selected("U1 UART V2.11 协议 PDF") == {"other_version.pdf"}
            assert len(selected("列出 U1 UART 协议页引用的 PDF 附件")) == 4
            assert (
                "SPEED"
                in ask(http, q="Can I read register 0x81 in the U1 UART protocol?")["results"][0][
                    "snippet"
                ]
            )
            assert not ask(http, q="U1 UART 和 CAN 协议寄存器 0x81")["results"]


def test_joint_page_with_two_concrete_sku_bindings(store, admin, tmp_path, monkeypatch):
    point = "# Point\n\n" + SECTION + "\n[T2 专用 UART 协议](T2-uart.pdf)\n\n" + fixture.EMBED
    protocol = "# Point UART 控制协议\n\n[T2 专用 UART 通信协议](T2-guide.pdf)\n"
    monkeypatch.setattr(fixture, "PROTOCOL", protocol.encode())
    folder = fixture.bundle(tmp_path, monkeypatch, point, sku="T1/T2")
    fixture.sync_products(store, folder)
    fixture.pack(folder, {"T2-uart.pdf": fixture.pdf("direct")})
    fixture.pack(folder, {"T2-guide.pdf": fixture.pdf("embedded")}, part="protocol-media")
    fixture.apply(store, folder)
    assert not worker.run(store, once=True).get("failed")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{PRODUCTS},{PDFS},{PROTOCOLS}")
    with session(create_app(store)) as http:
        for query in ("T2 UART 协议 PDF", "Point UART 协议 PDF", "T1/T2 UART 协议 PDF"):
            data = files.file_results(ask(http, q=query, selection="list")["files"])
            assert data["outcome"] == "found" and len(data["results"]) == 2
            assert {x["sku"] for x in data["results"]} == {"T2"}
            idx, item = next((i, x) for i, x in enumerate(data["results"], 1) if "protocol_origin" in x)
            assert item["protocol_origin"]["sku"] == "T1/T2"
            monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
            via = read.request(http, read.parse(["--from-file", str(idx), "--source-sku", "T1/T2"]))
            assert via["text"].startswith("<MarkdownPreview")
        assert not ask(http, q="T1 UART 协议 PDF")["files"]["results"]
        assert not ask(http, q="T2 UART 协议 PDF", filters={"sku": "T1"})["files"]["results"]
        assert not ask(http, q="T2 UART 协议 Markdown")["files"]["results"]
        assert ask(http, q="T1/T2 UART 协议 Markdown")["files"]["total"] == 1
