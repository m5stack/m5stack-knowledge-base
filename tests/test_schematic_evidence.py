"""Revision- and permission-bound circuit evidence from synthetic drawings."""

from dataclasses import replace
from hashlib import sha256

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kb import parsers, worker
from kb.app import create_app
from kb.db import transaction
from kb.originals import metadata, publish, stage
from kb.pdf_review import Review
from tests.test_media_sync import pdf

PRODUCT = "products-docs"
DESC = "schematic-desc"
PROTOCOL = "product-protocols"
SOURCE = "M5Stack schematic-desc"
PRODUCT_NAME = "Lab Board"
PAGE = """# Lab Board
## 规格参数
| 规格 | 参数 |
| --- | --- |
| 麦克风 | PDM @AUDIO1234 |
| Flash | 16 MB |
| 通信接口 | I2C 通信 @ 0x34 |
## 原理图
[主板原理图 PDF](drawing.pdf)

## 引脚定义
| 部件 | AUDIO_CLK | AUDIO_DATA |
| --- | --- | --- |
| 扩展口 | G43 | G8 |

- PB_OUT 引脚连接扩展口。

## 其他器件
- 外部 Flash 使用 NOR4001。
"""
PDF = pdf("synthetic schematic")
ART = sha256(PDF).hexdigest()
SHEET = """# Lab Board 原理图描述

## 主要器件
| 位号 | 型号 | 作用 | 证据 |
| --- | --- | --- | --- |
| U12 | AUDIO2222 | PDM 麦克风 | 图 aaaaaaaaaaaa / 第 2 页 / U12 |
| U1 | ENERGY301 | 麦克风音频 ADC | 图 aaaaaaaaaaaa / 第 2 页 / U1 |
| U3 | IMX901 | 可选六轴 IMU 位置，标为 NC | 图 aaaaaaaaaaaa / 第 1 页 / U3 |
| U5 | DNP | 未装配的可选 IMU 器件位 | 图 aaaaaaaaaaaa / 第 1 页 / U5 |
| U6 | PM1000 | 到 IMU 的 LDO | 图 aaaaaaaaaaaa / 第 1 页 / U6 |
| U8 | NOR4001 | 外部 Flash 芯片 | 图 aaaaaaaaaaaa / 第 1 页 / U8 |
| U9 | OTHER3001 | 外置存储器 | 图 aaaaaaaaaaaa / 第 8 页 / U9 |
| R1 / R2 | 4.7K | I2C 上拉电阻 | 图 aaaaaaaaaaaa / 第 1 页 / R1、R2 |
| R10 | 330Ω | 麦克风支路配置电阻 | 图 aaaaaaaaaaaa / 第 1 页 / R10 |
| U15 | CHIP123 | 信号放大器 | 图 bbbbbbbbbbbb / 第 1 页 / U15 |

## 关键网络
### U12 串行时钟

U12 的 AUDIO_CLK 连接 GPIO43，AUDIO_DATA 连接 GPIO7，AUDIO_SEL 未连接。

- 参数与网络：`clock=AUDIO_CLK -> GPIO43`；`data=AUDIO_DATA -> GPIO7`
- 证据：图 aaaaaaaaaaaa / 第 2 页 / U12 配线

### I2C 地址

I2C 从机地址为 7 位 0x34。

- 证据：图 aaaaaaaaaaaa / 第 2 页 / 设备地址

## 待确认事项
- `bus.unknown`：U16 可能为 NOTAPPROVED900（证据：图 aaaaaaaaaaaa / 第 1 页 / U16）
""".replace("aaaaaaaaaaaa", ART[:12])


def artwork(store, db, product, links, body=PDF, expected=0):
    path = "lab/drawing.pdf"
    attrs = {
        **product,
        **links,
        "source": "product-media",
        "source_rev": "c" * 40,
        "path": path,
        "role": "main",
        "kind": "schematic_pdf",
        "media": {
            "role": "schematic",
            "method": "empty",
            "link_sha256": "8" * 64,
            "pages": 2,
            "filename": "drawing.pdf",
        },
    }
    publish(db, "schematics", "lab-art", attrs, stage(store, path, body), expected=expected)


def add_bundle(store, *, sku="K961", scoped="K961", description=SHEET, protocol=True, eol=False):
    product = {"product": PRODUCT_NAME, "sku": sku}
    doc = {"path": "static/zh_CN/core/Lab.md", "source": "products", "source_rev": "a" * 40, **product}
    blob = stage(store, doc["path"], PAGE.encode())
    links = {
        "evidence_path": doc["path"],
        "evidence_collection": PRODUCT,
        "evidence_line": 9,
        "evidence_sha256": blob.sha256,
        "evidence_source_rev": doc["source_rev"],
    }
    attrs = {
        **product,
        **links,
        "path": "static/zh_CN/schematic/Lab.md",
        "is_current": not eol,
        "source": SOURCE,
        "source_rev": "d" * 64,
        "role": "schematic-description",
        "schematic_skus": [scoped],
        "schematic_sources": [{"role": "pdf", "pages": [1, 2], "sha256": ART}],
    }
    with store.connect() as db, transaction(db):
        publish(db, PRODUCT, "owner", doc, blob)
        artwork(store, db, product, links)
        publish(
            db,
            DESC,
            "drawing",
            metadata(DESC, "drawing", attrs),
            stage(store, attrs["path"], description.encode()),
        )
        if protocol:
            db.execute("INSERT INTO collections VALUES (?, 'sync', 1)", (PROTOCOL,))
            path = "static/zh_CN/protocol/I2C.md"
            info = {
                **product,
                **links,
                "path": path,
                "source": "product-media",
                "source_rev": "b" * 40,
                "role": "protocol",
            }
            body = "## I2C\n| 参数 | 值 |\n|---|---|\n| 默认 I2C 从机地址（7 位） | 0x35 |\n| 寄存器地址 | 0x40 |"
            publish(db, PROTOCOL, "i2c", info, stage(store, path, body.encode()))
    assert worker.run(store, once=True) == {"ready": 2 + int(protocol)}
    return doc, attrs


def test_discontinued_product_requires_an_exact_name(store, client, key):
    add_bundle(store, eol=True)
    ask = access(client, key, [PRODUCT, DESC])
    for q in ("Lab Board 的麦克风型号", "K961 原理图中 U12 和产品页麦克风型号一致吗？"):
        answer = ask(q)
        assert answer["outcome"] == "conflict", answer
        cite = answer["results"][0]["citation"]
        assert cite["is_current"] is False and cite["lifecycle_notice"] == "EOL"
    assert not ask("Lab U12 型号", collections=[DESC])["results"]
    assert not ask("U12 型号", collections=[DESC])["results"]


def access(client, key, grants):
    auth = key(scopes=["search"], search_collections=grants)

    def ask(q, **request):
        result = client.post(
            "/api/v1/search", headers=auth, json={"q": q, "retrieval": "local", **request}
        )
        return result.raise_for_status().json()

    return ask


def test_sheet_row_identity_and_role(store, client, key):
    add_bundle(store)
    ask = access(client, key, [PRODUCT, DESC, PROTOCOL])
    for q, expected, line in [
        ("Lab Board U1 型号是什么？", "ENERGY301", 7),
        ("Lab Board U12 麦克风的料号是什么？", "AUDIO2222", 6),
        ("Lab Board 外置 Flash 用的哪款？", "NOR4001", 11),
        ("K961 I2C 上拉电阻 R1 和 R2 是多少欧姆？", "4.7K", 13),
        ("K961 AUDIO_CLK 接哪个 GPIO？", "GPIO43", 18),
        ("K961 AUDIO_DATA 接哪个 GPIO？", "GPIO7", 18),
    ]:
        r = ask(q)
        assert r["results"], str((q, r))
        hit = r["results"][0]
        assert expected in hit["snippet"], (q, r)
        assert hit["review_required"]
        cite = hit["citation"]
        assert cite["collection"] == DESC and cite["line_start"] == line
        assert hit["snippet"] == "\n".join(SHEET.splitlines()[line - 1 : cite["line_end"]])
        assert cite["drawing_references"] == [
            {"sha256": ART, "page": 2 if line in (6, 7, 18) else 1, "role": "pdf"}
        ]
        assert "links" not in cite
    assert ask("Lab Board 的 Flash 有多大？")["results"][0]["value"] == "16 MB"
    for q in [
        "Lab Board U2 型号",
        "Lab Board U9 型号",
        "Lab Board U15 型号",
        "Lab Board U16 型号",
        "Lab Board U1 麦克风型号",
        "Lab Board U12 译码器型号",
        "Lab Board R1 下拉电阻阻值",
        "Lab Board v9.9 U1 型号",
        "Lab Board K992 U1 型号",
        "Lab Board AUDIO_SEL 接哪个 GPIO？",
        "Lab Board AUDIO_CLK 接的是 GPIO7 吗？",
        "Lab Board 的 Flash 接哪个 GPIO？",
        "Lab Board U3 标 DNP 吗？",
        "Lab Board U5 标 NC 吗？",
    ]:
        response = ask(q)
        assert not response["results"], (q, response)


def test_owner_conflicts_and_scope(store, client, key):
    add_bundle(store)
    full = access(client, key, [PRODUCT, DESC, PROTOCOL])
    desc = access(client, key, [DESC])
    product = access(client, key, [PRODUCT])
    for q, collections in [
        ("Lab Board 麦克风型号", {PRODUCT, DESC}),
        ("Lab Board I2C 地址是多少？", {PRODUCT, DESC, PROTOCOL}),
    ]:
        result = full(q)
        assert result["outcome"] == "conflict", result
        assert full(q, limit=1)["outcome"] == "conflict"
        assert {h["citation"]["collection"] for h in result["results"]} == collections
        for ask, which in [(desc, DESC), (product, PRODUCT)]:
            r = ask(q)
            assert r["outcome"] == "found", r
            assert {h["citation"]["collection"] for h in r["results"]} == {which}
        assert full(q, collections=[DESC])["outcome"] == "found"
    assert full("Lab Board I2C 地址是多少？", collections=[PRODUCT, DESC])["outcome"] == "found"
    assert full("Lab Board I2C 地址是多少？", collections=[PROTOCOL, DESC])["outcome"] == "conflict"
    assert full("K961 U12 型号")["outcome"] == "conflict"
    assert full("K961 I2C 协议里的寄存器地址是什么？")["retrieval"]["reason"] == "product_protocol"


def test_edition_and_withdrawal(store, client, key):
    doc, _ = add_bundle(store, sku="K961/K961-V2", scoped="K961-V2")
    ask = access(client, key, [PRODUCT, DESC])
    assert ask("K961-V2 U12 是什么型号？")["results"][0]["citation"]["schematic_skus"] == ["K961-V2"]
    assert not ask("K961 U12 是什么型号？", collections=[DESC])["results"]
    generic = ask("Lab Board 的原理图中 U3 是什么？")
    assert generic["outcome"] == "ambiguous"
    assert "仅覆盖 K961-V2" in generic["clarification"]
    assert generic["results"][0]["sku"] == generic["results"][0]["citation"]["sku"] == "K961-V2"
    assert ask("K961-V2 的原理图中 U3 标 NC 吗？")["outcome"] == "found"
    for selector in ({"sku": "K961"}, {"hardware_version": "v2.1"}, {"version": "v3.0"}):
        assert not ask("Lab Board U12 型号", filters=selector, collections=[DESC])["results"]
    with store.connect() as db, transaction(db):
        publish(
            db,
            PRODUCT,
            "owner",
            {**doc, "source_rev": "b" * 40},
            stage(store, doc["path"], PAGE.encode()),
            expected=1,
        )
    assert not ask("K961-V2 U12 是什么型号？")["results"]


def test_product_evidence_requires_the_same_column_or_part(store, client, key):
    add_bundle(store)
    ask = access(client, key, [PRODUCT, DESC])
    for q, scope in [
        ("Lab Board U8 型号", "part_reference"),
        ("Lab Board AUDIO_CLK 接哪个 GPIO？", "pin_mapping"),
    ]:
        hit = ask(q)["results"][1]
        assert hit["citation"]["collection"] == PRODUCT
        assert hit["evidence_scope"] == scope and hit["review_required"]
        assert hit["snippet"] in PAGE
    assert all(
        r["citation"]["collection"] == DESC
        for r in ask("Lab Board AUDIO_DATA 接哪个 GPIO？")["results"]
    )


def test_population_is_a_marking_not_a_spec(store, client, key):
    add_bundle(store)
    ask = access(client, key, [PRODUCT, DESC])
    assert ask("Lab Board IMU 型号")["outcome"] != "found"
    for location, mark in [("U3", "NC"), ("U5", "DNP")]:
        hit = ask(f"Lab Board 图上 {location} 是否标 {mark}？")
        assert hit["outcome"] == "found"
        assert hit["results"][0]["assembly_notice"] == "check_population"
        assert ask(f"Lab Board {location} 型号？")["outcome"] == "insufficient_evidence"
    assert not ask("Lab Board IMU 型号", mode="facts")["results"]
    # Legacy input must not infer a role from a nearby word either.
    rows = parsers.parse(
        {"path": "x.md", "collection": DESC, "product": PRODUCT_NAME}, SHEET.encode()
    ).facts
    assert [(r.refdes, r.value) for r in rows] == [("U12", "AUDIO2222")]


def test_metadata_rejects_unbound_sheets(store, admin):
    _, attrs = add_bundle(store)
    for override in (
        {"schematic_skus": ["K962"]},
        {"evidence_source_rev": None},
        {"schematic_sources": [{"sha256": ART, "role": "image", "pages": [2]}]},
        {"schematic_sources": [{"sha256": ART, "role": "pdf", "pages": [0]}]},
        {"schematic_sources": [{"sha256": ART, "role": "pdf", "pages": [2, 1]}]},
    ):
        with pytest.raises(HTTPException):
            metadata(DESC, "drawing", {**attrs, **override})
    with pytest.raises(ValidationError):
        metadata(
            DESC,
            "drawing",
            {**attrs, "schematic_sources": [{"sha256": ART, "role": "pdf", "pages": [True]}]},
        )


def test_resistor_and_address_associations(store, client, key):
    extras = """| R3/R4 | 10K | RESET/ALERT 上拉电阻 | 图 aaaaaaaaaaaa / 第 1 页 / R3 接 RESET，R4 接 ALERT |
| U33 | HOLD500 | I2C 缓冲器，标注 0x74 地址 | 图 aaaaaaaaaaaa / 第 1 页 / U33 |
""".replace("aaaaaaaaaaaa", ART[:12])
    add_bundle(store, description=SHEET.replace("## 关键网络", extras + "\n## 关键网络"))
    ask = access(client, key, [PRODUCT, DESC, PROTOCOL])
    assert ask("K961 R3 RESET 上拉电阻是多少")["outcome"] == "found"
    assert not ask("K961 R4 RESET 上拉电阻是多少")["results"]
    assert not ask("K961 U33 I2C 8 位地址是什么")["results"]
    answer = ask("K961 I2C 地址是多少？")
    assert answer["outcome"] == "ambiguous" and answer["clarification"]
    assert ask("K961 HOLD500 I2C 地址是多少？")["outcome"] == "found"


@pytest.mark.parametrize("condition", ["source_only", "intranet_only", "replaced"])
def test_policy_propagates_to_direct_reads(store, client, key, condition):
    _, attrs = add_bundle(store)
    auth = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[DESC],
        text_collections=[DESC],
        files_collections=[DESC],
    )
    request = {"q": "K961 U12 型号", "retrieval": "semantic"}

    def ask(h):
        return h.post("/api/v1/search", headers=auth, json=request).raise_for_status().json()

    # Warm the ordinary catalog before a replacement or a policy reload.
    cite = ask(client)["results"][0]["citation"]
    original = cite["links"]["original"]
    path = f"/api/v1/docs/{cite['doc_id']}/revisions/{cite['revision']}/text"
    if condition == "replaced":
        product = {k: attrs[k] for k in ("sku", "product")}
        links = {k: v for k, v in attrs.items() if k.startswith("evidence_")}
        with store.connect() as db, transaction(db):
            artwork(store, db, product, links, pdf("new"), expected=1)
        app_store = store
    else:
        app_store = replace(store, pdf_review=Review({ART: condition}))
    with TestClient(create_app(app_store)) as restricted:
        answer = ask(restricted)
        read = restricted.get(path, headers=auth)
        fetch = restricted.get(original, headers=auth)
        if condition == "intranet_only":
            assert fetch.status_code == 200
            assert read.json()["citation"]["distribution_notice"] == condition
            assert answer["results"][0]["citation"]["distribution_notice"] == condition
            assert not answer["retrieval"]["embedding"] and not answer["retrieval"]["judge"]
        else:
            assert not answer["results"]
            assert read.status_code == 409 and fetch.status_code == 410


@pytest.mark.parametrize(
    "q",
    [
        "Lab Board 的扩展口引脚定义",
        "Lab Board 扩展口的 PB_OUT 引脚有什么用途？",
        "Lab Board pinout for external connector",
        "Lab Board WiFi with STA_IF",
        "Lab Board ESP32-C6 communication",
    ],
)
def test_general_pin_queries_keep_authorized_product_search(store, client, key, q):
    add_bundle(store)
    original = access(client, key, [PRODUCT])(q)
    current = access(client, key, [PRODUCT, DESC])(q)
    assert current.get("evidence_scope") != "schematic_description"
    assert [(x["snippet"], x["citation"]["asset_id"]) for x in original["results"]] == [
        (x["snippet"], x["citation"]["asset_id"]) for x in current["results"]
    ]
    assert not access(client, key, [DESC])(q)["results"]
