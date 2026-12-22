"""A bus in the model name does not turn a printed property into a protocol request."""

import pytest

from kb import worker
from kb.db import transaction
from kb.originals import publish, stage

PRODUCTS = "products-docs"
PROTOCOLS = "product-protocols"
SPEC = "## 规格参数\n|项目|参数|\n|---|---|\n"


@pytest.fixture
def query_bus(store, client, key):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (PROTOCOLS,))

        def add(name, sku, rows, collection=PRODUCTS):
            path = sku + ".md"
            meta = {"path": path, "product": name, "sku": sku, "source_rev": "a" * 40}
            if collection == PROTOCOLS:
                meta.update(title=name + " 控制协议", role="protocol", source="product-media")
            publish(db, collection, sku, meta, stage(store, path, rows.encode()), expected=0)

        add("Bench SPI", "G610", SPEC + "|协议标准|ABC 901|\n|通信协议|SPI|\n")
        add("Bench RS485", "G611", SPEC + "|协议版本|2.1|\n")
        add("Bench UART", "G612", SPEC + "|协议标准|ABC 501|\n|协议标准|ABC 502|\n")
        add("Bench CAN", "G613", SPEC + "|传输速率|1 Mbps|\n")
        add("Bench I2S", "G614", SPEC + "|协议类型|A|\n")
        add("Bench I2S", "G615", SPEC + "|协议类型|B|\n")
        add("Bench SPI", "G610", "## 控制协议\n\nSPI 协议原文和控制命令。\n", PROTOCOLS)
    assert worker.run(store, once=True) == {"ready": 7}
    auth = key(
        scopes=["search", "files.read"],
        search_collections=[PRODUCTS, PROTOCOLS],
        files_collections=[PROTOCOLS],
    )

    def ask(q, *, headers=None, **options):
        response = client.post(
            "/api/v1/search", headers=headers or auth, json=dict(q=q, retrieval="local", **options)
        )
        return response.raise_for_status().json()

    return ask


def test_bus_in_owner_keeps_the_exact_printed_cell(query_bus):
    for q, field, value in (
        ("Bench SPI 的协议标准是什么？", "协议标准", "ABC 901"),
        ("请问 bench rs485 协议版本是多少？", "协议版本", "2.1"),
    ):
        result = query_bus(q)
        assert result["outcome"] == "found"
        (cell,) = result["results"]
        assert (cell["type"], cell["attribute"], cell["value"]) == ("fact", field, value)
        cite = cell["citation"]
        assert (cite["collection"], cite["line_start"], cite["column"]) == (PRODUCTS, 4, 2)


def test_bus_properties_do_not_bypass_identity_or_permissions(query_bus, key):
    q = "Bench SPI 的协议标准是什么？"
    limited = key(scopes=["search"], search_collections=[PROTOCOLS])
    for options in (
        {"headers": limited},
        {"collections": [PROTOCOLS]},
        {"include_history": True},
    ):
        result = query_bus(q, **options)
        assert result["retrieval"]["reason"] == "product_protocol"
        assert all(row["citation"]["collection"] == PROTOCOLS for row in result["results"])
    assert not query_bus(q, filters={"sku": "G611"})["results"]
    # Two rows on one page or two pages with the same name are insufficient.
    for ambiguous in ("Bench UART 的协议标准是什么？", "Bench I2S 的协议类型是什么？"):
        result = query_bus(ambiguous)
        assert result["retrieval"]["reason"] == "product_protocol"
        assert not result["results"]


def test_explicit_bus_conditions_and_delivery_keep_the_protocol_path(query_bus):
    for q in (
        "Bench SPI 通信协议",
        "Bench SPI 协议原文",
        "Bench SPI 的 SPI 协议标准是什么？",
        "Bench SPI UART 协议标准是什么？",
        "Bench SPI 协议寄存器 0x37",
        "Bench SPI 协议标准和地址是什么？",
        "Bench SPI 的协议版本是什么？",
        "Bench CAN 的协议标准是什么？",
        "Bench SPI Lite 的协议标准是什么？",
    ):
        assert query_bus(q)["retrieval"]["reason"] == "product_protocol"
    delivery = query_bus("下载 G610 的 SPI 协议 Markdown 文件")
    assert [row["collection"] for row in delivery["files"]["results"]] == [PROTOCOLS]
