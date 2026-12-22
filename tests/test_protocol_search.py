"""A shared protocol identifies applicable hosts, not every board of a family."""

import pytest

from kb import catalog, packaging
from kb.db import transaction
from kb.originals import publish, stage
from kb.unified import _pair
from kb.worker import run

PROTOCOLS = "product-protocols"
ADDR = """
# Meter controller

## Basic information

| 参数 | 值 |
| --- | --- |
| 默认 I2C 从机地址（7 位） | 0x13 |
| 可配置地址范围 | 0x08 ~ 0x76 |
| 寄存器地址宽度 | 8 bit |

## I2C Address

- 0xFF I2C Address (R/W) 修改地址
""".strip()


def shared(*pairs):
    return {
        "related_products": [p for p, _ in pairs],
        "protocol_sources": [
            {
                "product": p,
                "sku": code,
                "evidence_path": code + ".md",
                "evidence_line": 21,
                "evidence_sha256": "d" * 64,
                "evidence_source_rev": "a" * 40,
            }
            for p, code in pairs
        ],
    }


@pytest.fixture
def protocols(store, client, key):
    with store.connect() as db, transaction(db):
        for collection in (PROTOCOLS, "docs-center"):
            db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (collection,))

        def put(name, title, text, meta):
            path = "static/zh_CN/protocol/" + name + ".md"
            return publish(
                db,
                PROTOCOLS,
                name.replace("/", "-"),
                dict(
                    path=path,
                    role="protocol",
                    title=title,
                    source="product-media",
                    source_rev="d" * 40,
                    **meta,
                ),
                stage(store, path, text.encode()),
                expected=0,
            )

        put("K990/I2C", "Scout8 I2C 控制协议", ADDR, {"product": "Scout8", "sku": "K990"})
        put(
            "K990/UART",
            "Scout8 UART 控制协议",
            "## 基本信息\n\n串口波特率为 115200 bps。\n",
            {"product": "Scout8", "sku": "K990"},
        )
        put(
            "Sensor3/I2C",
            "Sensor3 I2C 控制协议",
            ADDR.replace("0x13", "0x25"),
            shared(("Base15", "K991"), ("Sensor3", "U991")),
        )
        put(
            "MX20",
            "MX20 I2C 控制协议",
            ADDR.replace("0x13", "0x27"),
            shared(("Base15", "K991"), ("Base16", "K992")),
        )
    assert run(store, once=True) == {"ready": 4}
    auth = key(
        scopes=["files.read", "search", "text.read"],
        files_collections=[PROTOCOLS],
        search_collections=[PROTOCOLS, "products-docs", "docs-center"],
        text_collections=[PROTOCOLS],
    )

    def ask(q, **kwargs):
        packet = (
            client.post("/api/v1/search", headers=auth, json=dict(q=q, **kwargs))
            .raise_for_status()
            .json()
        )
        return packet

    return ask


@pytest.mark.parametrize(
    "q,line,word",
    [
        ("根据 Scout8 I2C 控制协议，从机地址是多少？", 7, "0x13"),
        ("查找 K990 的 I²C 协议 7 位地址", 7, "0x13"),
        ("What is the I2C device address in the K990 protocol?", 7, "0x13"),
        ("K990 I2C 协议地址范围", 8, "0x76"),
        ("K990 I2C 协议 寄存器地址宽度", 9, "8 bit"),
        ("Scout8 I2C 寄存器 0xFF", 13, "0xFF"),
        ("Base15 Sensor3 I2C 协议地址", 7, "0x25"),
        ("K992 I2C 协议地址", 7, "0x27"),
        ("K991 MX20 I2C 协议地址", 7, "0x27"),
        ("K990 UART 协议波特率", 3, "115200"),
        ("K990 UART 协议波特率 115200", 3, "115200"),
    ],
)
def test_field_uses_the_right_bus_and_original_line(protocols, q, line, word):
    response = protocols(q)
    assert response["retrieval"]["reason"] == "product_protocol" and response["outcome"] == "found"
    item = response["results"][0]
    assert word in item["snippet"]
    assert item["citation"]["line_start"] == line
    assert item["citation"]["collection"] == PROTOCOLS and "links" in item["citation"]
    assert not response["retrieval"]["judge"]
    assert "scores" in item


@pytest.mark.parametrize(
    "q",
    [
        "K990 I2C 协议 8 位地址",
        "K990 I2C 寄存器 0x55",
        "K990 UART I2C 协议地址",
        "Scout8 K993 I2C 协议地址",
        "K993 I2C 协议地址",
        "Base16 U991 I2C 协议地址",
        "K991 和 K992 的 I2C 协议地址",
        "K991 与 Sensor3 的 I2C 协议地址",
        "K990 I2C 协议 不存在的型号 地址",
        "K990 I2C 控制协议 FooChip 地址",
        "K990 UART 协议 ProbePad 波特率",
        "K990 UART 协议波特率 9600",
        "K990 UART 协议 CMD_FAKE 波特率",
    ],
)
def test_wrong_version_bus_host_or_missing_support_is_not_a_hit(protocols, q):
    packet = protocols(q)
    assert packet["outcome"] != "found" and not packet["results"]


def test_multiple_peripherals_need_a_choice_and_exact_filter_cannot_be_overridden(protocols):
    answer = protocols("K991 I2C 协议 7 位地址")
    assert answer["outcome"] == "ambiguous" and not answer["results"]
    assert "MX20" in answer["clarification"] and "Sensor3" in answer["clarification"]
    assert not protocols("K990 I2C 协议地址", filters={"sku": "K991"})["results"]
    reply = protocols("下载 K990 的 I2C 协议 Markdown 文件")
    files = reply["files"]["results"]
    assert len(files) == 1 and files[0]["filename"] == "I2C.md"


def test_protocol_fields_remain_within_authorized_collections(protocols, client, key):
    user = key(scopes=["search"], search_collections=["products-docs"])
    path = "/api/v1/search"
    body = {"q": "K990 I2C 协议地址"}
    assert not client.post(path, headers=user, json=body).raise_for_status().json()["results"]
    assert client.post(path, headers=user, json={**body, "collections": [PROTOCOLS]}).status_code == 403


@pytest.mark.parametrize("indexed", [False, True])
def test_shared_protocol_has_no_cross_product_sku(indexed):
    row = {
        "asset_id": "asset",
        "path": "a.md",
        "collection": PROTOCOLS,
        **shared(("A", "K91"), ("B", "K92")),
    }
    items = catalog.CatalogView([row]) if indexed else [row]
    assert catalog.filter_assets(items, {"product": "A", "sku": "K91"}) == [row]
    assert catalog.filter_assets(items, {"product": "A", "sku": "K92"}) == []


def test_an_archived_filename_keeps_the_product_and_measurement_is_not_a_packing_list():
    assert _pair("Scout8 旧版资料，下载 board-v1.0.pdf 原件") is None
    assert not packaging.asks_contents("随附探头能测几度到几度？")
