"""Pin product summaries and variant statements to one readable page."""

import pytest

from kb import worker
from kb.app import create_app
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_lan import HOST, session
from tests.test_unified import ask

DOC = """# Guide Rail

<span class="product-sku">SKU:X320/X320-B</span>

## 描述

**Guide Rail** 用于固定模块，方便搭建模型。

## 应用场景

- 温室监测
- 室内教学

## 包装内容

- X320：导轨（2pcs，10cm）
- X320-B：导轨（1pcs，40cm）
"""


def add(store, text=DOC, *, name="Guide Rail", code="X320", key="rail", expected=None):
    with store.connect() as db, transaction(db):
        path = f"{key}.md"
        info = {"path": path, "product": name, "kind": "document", "sku": code}
        item = publish(
            db, "products-docs", key, info, stage(store, path, text.encode()), expected=expected
        )
    assert worker.run(store, once=True) == {"ready": 1}
    return item


@pytest.fixture
def library(store, admin, monkeypatch):
    add(store)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs")
    with session(create_app(store)) as http:
        yield http


@pytest.mark.parametrize("query", ["列出 Guide Rail 的所有资料", "Guide Rail 全部文件"])
def test_product_name_before_guide_vocabulary_in_inventory(library, query):
    result = ask(library, q=query)["files"]
    assert result["total"] == 1
    assert result["resolved_filters"] == {"product": "Guide Rail"}


def test_shared_page_is_an_inventory_lead_not_a_sibling_file(library):
    args = {"q": "列出 X320-B 的全部资料"}
    result = ask(library, **args)["files"]
    assert result["outcome"] == "ambiguous" and result["total"] == 1
    assert result["match_scope"] == "product_page" and result["review_required"]
    assert result["requested_sku"] == "X320-B"
    assert result["resolved_filters"] == {"sku": "X320-B"}
    assert result["results"][0]["collection"] == "products-docs"
    assert "X320-B" in result["clarification"]
    for extra in ({"filters": {"sku": "X320-B"}}, {"include_history": True}):
        assert not ask(library, **args, **extra)["files"]["results"]
    for term in ("X320-BC", "X320-B XL", "X320-B v2", "X320-B Lite", "X320-B 的固件"):
        assert not ask(library, q=f"列出 {term} 的全部资料")["files"]["results"]


@pytest.mark.parametrize("grant", [None, "search", "text.read"])
def test_page_inventory_lead_needs_access_to_cited_text(store, client, key, grant):
    add(store)
    policy = {"scopes": ["files.read"], "files_collections": ["products-docs"]}
    if grant:
        policy["scopes"].append(grant)
        policy["search_collections" if grant == "search" else "text_collections"] = ["products-docs"]
    response = client.post(
        "/api/v1/search",
        headers=key(**policy),
        json={"q": "列出 X320-B 所有资料", "mode": "files"},
    )
    assert response.status_code == 200
    info = response.json()["files"]
    assert info["outcome"] == "not_found" and not info["results"]


def test_inventory_never_guesses_between_shared_pages_or_uses_an_old_heading(library, store):
    q = "X320-B 资料列表"
    assert ask(library, q=q)["files"]["total"] == 1
    other = add(store, name="Second Rail", key="second")
    assert ask(library, q=q)["files"]["total"] == 0
    add(
        store,
        DOC.replace("X320-B", "X320-C"),
        name="Second Rail",
        key="second",
        expected=other["revision"],
    )
    result = ask(library, q=q)["files"]
    assert result["total"] == 1 and result["results"][0]["product"] == "Guide Rail"


@pytest.mark.parametrize(
    "q",
    [
        "Guide Rail 是做什么的？",
        "X320-B 的主要用途是什么？",
        "X320 的产品介绍",
        "What is x320-b used for?",
        "请介绍一下 Guide Rail",
        "Guide Rail は何ですか？",
    ],
)
def test_section_not_a_matching_header(library, q):
    result = ask(library, q=q)
    assert result["outcome"] == "found" and result["retrieval"]["reason"] == "product_page"
    first = result["results"][0]
    assert first["heading"] == "描述" and "固定模块" in first["snippet"]
    assert first["citation"]["line_start"] == 7
    assert first["scores"].keys() >= {"title", "content"}
    if "320" in q:
        assert first["review_required"] and first["page_skus"] == ["X320", "X320-B"]
        code = result["identification"][0]
        for row, index in [(first, 7), (code, 3)]:
            ref = row["citation"]
            assert ref["line_start"] == index
            pin = {k: ref[k] for k in ("doc_id", "asset_id", "revision")}
            raw = ask(library, read={**pin, "line": index})["read"]
            assert raw["text"].splitlines()[0] == DOC.splitlines()[index - 1]
            assert pin["asset_id"] == first["citation"]["asset_id"]


def test_product_title_can_itself_look_like_a_model_question(library, store):
    add(
        store,
        DOC.replace("Guide Rail", "XYZ32-CAM PSRAM").replace("X320", "U310"),
        name="XYZ32-CAM PSRAM",
        code="U310",
        key="cam",
    )
    for suffix in ("是做什么的", "的主要用途是什么", "是什么"):
        reply = ask(library, q="XYZ32-CAM PSRAM " + suffix)
        assert reply["outcome"] == "found"
        assert reply["results"][0]["heading"] == "描述"
        assert reply["results"][0]["product"] == "XYZ32-CAM PSRAM"


def test_application_and_catalog_separation(library):
    r = ask(library, q="X320-B 能用在哪些场景？", retrieval="local")
    assert "温室监测" in r["results"][0]["snippet"]
    assert not ask(library, q="X320-B 是做什么的", filters={"sku": "X320-B"})["results"]
    assert not ask(library, q="X320-B 产品介绍", filters={"product": "Other"})["results"]
    for q in (
        "X320-C 是做什么的",
        "X320-B+ 是做什么的",
        "X320-B V9 是什么产品",
        "Guide Rail 有多少颗芯片",
    ):
        assert ask(library, q=q, retrieval="local")["retrieval"]["reason"] != "product_page"


def test_only_current_heading_can_supply_a_code(library, store):
    old = ask(library, q="X320-B 的介绍")
    assert old["results"][0]["citation"]["revision"] == 1
    changed = DOC.replace("SKU:X320/X320-B", "SKU:X320/X320-C")
    add(store, changed, expected=1)
    assert ask(library, q="X320-C 用途")["results"][0]["citation"]["revision"] == 2
    # A mention in the packing list is not a substitute for the header.
    assert ask(library, q="X320-B 的介绍")["retrieval"]["reason"] != "product_page"


def test_ambiguous_sku_never_decides_between_two_products(library, store):
    add(store, DOC.replace("Guide Rail", "Guide Rail New"), name="Guide Rail New", key="new")
    result = ask(library, q="X320 是做什么的", limit=1)
    assert result["outcome"] == "ambiguous" and result["total"] == 2
    assert len(result["results"]) == 1


@pytest.mark.parametrize(
    ("q", "start", "expected"),
    [
        ("X320-B 多长，几根", 17, ["1pcs", "40cm"]),
        ("X320 的长度是多少", 16, ["2pcs", "10cm"]),
        ("Guide Rail X320-B 长度", 17, ["1pcs", "40cm"]),
        ("X320 和 X320-B 有什么区别", 16, ["10cm", "40cm"]),
        ("How long is X320-B?", 17, ["1pcs", "40cm"]),
    ],
)
def test_literal_edition_line(library, q, start, expected):
    result = ask(library, q=q, limit=1)
    assert result["outcome"] == "found" and result["retrieval"]["reason"] == "product_page"
    (row,) = result["results"]
    assert row["match_scope"] == "sku" and row["citation"]["line_start"] == start
    assert all(word in row["snippet"] for word in expected)
    assert row["scores"].keys() >= {"title", "content"}
    assert row["source_lines"] == ([16, 17] if "区别" in q else [start])
    for n in row["source_lines"]:
        assert DOC.splitlines()[n - 1] in row["snippet"]
    assert not ask(library, q=q, filters={"product": "Other"})["results"]


@pytest.mark.parametrize(
    "q",
    [
        "X320-B 和 X320-C 的区别",
        "X320-B 的净重是多少",
        "X320-B v3 的长度是多少",
        "X320-B 跟 X320+ 的长度对比",
        "X320-B 有 BMM151 吗",
    ],
)
def test_edition_qualifiers_never_disappear(library, q):
    assert not ask(library, q=q, retrieval="local")["results"]


def test_matrix_must_keep_sku_column_order_and_heading(library, store):
    page = (
        DOC
        + """
## 产品对比
| 硬件 | 主板 | 标准版 | 套件版 |
| ---- | ---- | ---- | ---- |
| SKU | X320-SE | X320 | X320-B |
| 摄像头 | ✅ | ✅ | ✅ |
| 磁力计 (BMM150) | ❌ | ✅ | ❌ |
"""
    )
    item = add(store, page, expected=1)
    for q in ("X320-B 有磁力计吗", "X320 和 X320-B 有什么区别", "X320-B 是否带 BMM150"):
        result = ask(library, q=q, limit=1)
        (row,) = result["results"]
        assert row["citation"]["asset_id"] == item["asset_id"]
        assert row["citation"]["revision"] == 2
        assert "X320-SE | X320 | X320-B" in row["snippet"]
        assert "BMM150" in row["snippet"] and "❌ | ✅ | ❌" in row["snippet"]
        assert "摄像头" not in row["snippet"]


def test_combined_note_and_packing_list_never_infer_absence_from_omission(library, store):
    page = (
        DOC.split("## 包装内容")[0]
        + """## 包装内容
#> 提示 | 标准版不含电池，套件含一块电池。
### 标准版 (SKU:X320)
- 1 x 主机
### 套件 (SKU:X320-B)
- 1 x 主机
- 1 x 2000mAh 电池
"""
    )
    add(store, page, expected=1)
    reply = ask(library, q="X320 出厂带电池吗")["results"][0]
    assert "标准版不含电池" in reply["snippet"] and "### 标准版 (SKU:X320)" in reply["snippet"]
    assert "2000mAh" not in reply["snippet"]
    reply = ask(library, q="X320-B 出厂带电池吗")["results"][0]
    assert "2000mAh" in reply["snippet"] and "### 套件 (SKU:X320-B)" in reply["snippet"]
    add(store, page.replace("#> 提示 | 标准版不含电池，套件含一块电池。", ""), expected=2)
    assert not ask(library, q="X320 出厂带电池吗")["results"]


def test_typed_facts_also_respect_the_model_printed_in_the_cell(library, store):
    page = (
        DOC
        + """
## 规格参数
| 规格 | 参数 |
| ---- | ---- |
| 内存 | 2GB LPDDR4X (X320-B 版本) |
| 产品重量 | 标准版: 120.9g <br/> 套件: 217.6g |
"""
    )
    add(store, page, code="X320/X320-B", expected=1)
    for args in (
        {"q": "X320 内存多大"},
        {"q": "内存多大", "filters": {"sku": "X320"}},
        {"q": "X320 产品重量"},
        {"q": "X320-B 产品重量"},
    ):
        answer = ask(library, mode="facts", **args)
        assert not answer["results"] and answer["outcome"] == "insufficient_evidence"
    hit = ask(library, q="X320-B 内存多大", mode="facts")
    assert hit["outcome"] == "found"
    assert hit["results"][0]["selected_sku"] == "X320-B"
    assert "LPDDR4X" in hit["results"][0]["value"]


def test_gaps_are_not_values_and_shared_colors_cannot_be_distributed(library, store):
    page = (
        DOC
        + """
## 产品对比
| SKU | X320/X320-B | X320-SE |
| --- | --- | --- |
| 内存 | / | 4GB |
| 外壳颜色 | 黑色、蓝色 | 黄色 |
"""
    )
    add(store, page, expected=1)
    for q in ["X320-B 外壳是什么颜色", "X320-B 有多少内存"]:
        result = ask(library, q=q)
        assert result["outcome"] == "insufficient_evidence"
        assert all(r["review_required"] and "selected_sku" not in r for r in result["results"])


def test_measurement_requires_the_printed_package_key(library, store):
    page = (
        DOC
        + """
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 40cm (1pcs) 重量 | 71.0g |
| 10cm (2pcs) 重量 | 32.0g |
"""
    )
    add(store, page, expected=1)
    r = ask(library, q="X320-B 净重")["results"][0]
    assert r["snippet"].startswith("- X320-B") and "71.0g" in r["snippet"]
    assert r["source_lines"] == [17, 22]
    add(store, page.replace("40cm (1pcs)", "40cm (3pcs)"), expected=2)
    assert not ask(library, q="X320-B 净重")["results"]


def test_pack_mass_never_implies_piece_mass(library, store):
    page = (
        DOC
        + """
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 10cm (2pcs) | 32.0g |
| 40cm (1pcs) | 71.0g |
"""
    )
    add(store, page, expected=1)
    for q in ["X320 整包多重", "X320 每条多长，一包两条总共多重", "X320 这两根合计多少克，不是单根"]:
        result = ask(library, q=q)
        assert result["outcome"] == "found", q
        first = result["results"][0]
        assert first["source_lines"] == [16, 22] and "32.0g" in first["snippet"]
    for q in [
        "X320 每根多重",
        "X320 单件重量",
        "X320 一条线有多少克",
        "X320 五根有多重",
        "X320 一百二十二根有多重",
        "单品和整包各重多少 X320",
        "X320 每根多长、多少克",
        "X320 外包装本身重量",
        "X320 空盒重量",
        "X320 每条平均多重",
        "X320 weight per piece",
        "X320 毛重",
    ]:
        assert ask(library, q=q)["outcome"] == "insufficient_evidence", q
    add(store, page.replace("32.0g", "32.0mm"), expected=2)
    assert not ask(library, q="X320 合计多重")["results"]


def test_dimensions_and_weight_exclusions_are_local_to_a_clause(library, store):
    page = (
        DOC
        + """
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 产品重量 | X320: 32.0g <br> X320-B: 71.0g |
| 毛重 | X320: 34.0g <br> X320-B: 73.0g |
| 产品尺寸 | X320: 10 x 1cm <br> X320-B: 40 x 1cm |
| 包装尺寸 | X320: 15 x 3cm <br> X320-B: 45 x 3cm |
"""
    )
    add(store, page, expected=1)
    for q, lines in [
        ("净重和毛重", [22, 23]),
        ("要净重，不想知道包装重量", [22]),
        ("不要产品自重，问毛重", [23]),
        ("不是问包装尺寸，问本体尺寸", [24]),
        ("不要机身尺寸，给包装长宽高和毛重", [23, 25]),
        ("不问产品本身的重量，只看包装尺寸", [25]),
        ("不含包装重量是多少", [22]),
        ("外包装长宽高，别给我机器尺寸", [25]),
    ]:
        result = ask(library, q="X320 " + q)
        assert result["outcome"] == "found" and result["results"][0]["source_lines"] == lines, q


def test_examples_and_other_headers_are_not_edition_evidence(library, store):
    page = (
        DOC
        + """
## 规格参数
~~~
| 净重 | X320: 6g |
~~~
| 电池 | 待确认 |

## 版本变更
| 2025.02.01 | 发布 SKU:X320-B，移除三轴磁力计 |
"""
    )
    add(store, page, expected=1)
    assert not ask(library, q="X320 净重")["results"]
    assert not ask(library, q="X320 什么时候移除了磁力计")["results"]
    assert "2025.02.01" in ask(library, q="X320-B 哪天移除了磁力计")["results"][0]["snippet"]


def test_scoped_parts_and_their_own_weight_cannot_be_interchanged(library, store):
    page = (
        DOC.split("## 包装内容")[0]
        + """
## 包装内容
### 主机 (SKU:X320)
- 1 x 主机
### 套装 (SKU:X320-B)
- 1 x 主机（已安装好控制器）
- 1 x 电池
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 产品重量 | 主机: 12g<br>套装(含电池): 32g |
| 毛重 | 主机: 16g<br>套装(含电池): 34g |
"""
    )
    add(store, page, expected=1)
    answer = ask(library, q="X320-B 预装的是什么")
    assert "控制器" in answer["results"][0]["snippet"]
    for q in ["X320-B 不含电池重量", "X320-B 电池多重", "X320 含电池净重"]:
        assert ask(library, q=q)["outcome"] == "insufficient_evidence"
    result = ask(library, q="X320-B 含电池净重")
    assert result["outcome"] == "found"
    assert "32g" in result["results"][0]["snippet"]
    assert "34g" not in result["results"][0]["snippet"]


def test_ambiguous_length_or_named_package_cannot_select_a_mass(library, store):
    page = (
        DOC.replace("10cm", "40cm")
        + """
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 长度 / 产品重量 | 40cm / 71.0g，10cm / 32.0g |
"""
    )
    add(store, page, expected=1)
    assert not ask(library, q="X320-B 产品重量")["results"]
    other = DOC.replace("- X320：导轨", "### 标准版 (SKU:X320)\n- 1 x 导轨").replace(
        "- X320-B：导轨", "### 套件 (SKU:X320-B)\n- 1 x 导轨"
    )
    other += """
## 规格参数
| 参数 | 数值 |
| ---- | ---- |
| 毛重 | 标准版: 14.0g <br/>套件: 75.0g |
"""
    add(store, other, expected=2)
    r = ask(library, q="X320-B 毛重")["results"][0]
    assert r["snippet"].startswith("### 套件") and "75.0g" in r["snippet"]
    add(store, other.replace("### 标准版", "### 套件"), expected=3)
    assert not ask(library, q="X320-B 毛重")["results"]


@pytest.mark.parametrize("flags", [[], ["--mcp"]])
def test_agent_cli_keeps_exact_and_page_level_qualifiers(library, flags):
    from kb.client import query

    result = query.content(library, query.parse(["X320-B 多长", *flags]))
    first = result["results"][0]
    assert first["matched_skus"] == ["X320-B"]
    assert first["selected_sku"] == "X320-B" and first["source_lines"] == [17]
    assert first["match_scope"] == "sku"
    intro = query.content(library, query.parse(["X320-B 是做什么的", *flags]))
    assert intro["identification"][0]["review_required"]
    assert intro["results"][0]["page_skus"] == ["X320", "X320-B"]
    assert intro["results"][0]["page_header_line"] == 3
    assert intro["results"][0]["requested_sku"] == "X320-B"
    assert intro["results"][0]["match_scope"] == "product_page"
    with pytest.raises(query.Failure):
        query.evidence(first | {"source_lines": [2, 6, 17]})
    with pytest.raises(query.Failure):
        query.evidence(first | {"selected_sku": "X320"})


def test_shared_page_requires_all_requested_skus_within_filter(library):
    filters = {"sku": "x320"}
    for q in (
        "X320-B 多长，几根",
        "X320 和 X320-B 的长度",
        "X320 和 X320-C 的长度",
        "X320-B 的用途是什么",
    ):
        answer = ask(library, q=q, filters=filters, retrieval="local")
        assert answer["outcome"] == "insufficient_evidence" and not answer["results"]
    row = ask(library, q="X320 的长度是多少", filters=filters)["results"][0]
    assert row["selected_sku"] == "X320" and "10cm" in row["snippet"]


def test_shared_page_filter_blocks_sibling_before_passage_search(library):
    filters = {"sku": "X320"}
    for q in ("X320-B 每根多少 cm", "x320-b 导轨", "X320-B", "Ｘ３２０－Ｂ 导轨"):
        result = ask(library, q=q, filters=filters, retrieval="local")
        assert result["outcome"] == "insufficient_evidence" and not result["results"], q
    for code, length, options in [("X320", "10cm", filters), ("X320-B", "40cm", {})]:
        result = ask(library, q=f"{code} 每根多少 cm", filters=options)
        (row,) = result["results"]
        assert row["selected_sku"] == code and length in row["snippet"]


def test_capacity_belongs_to_named_edition_and_component(library, store):
    note = (
        "#> 版本说明 | (SKU:X320) 包含计算单板 (2GB LPDDR4X + 16GB eMMC)。"
        "(SKU:X320-B) 为扩展套件，不包含计算单板。需自备 2GB 或 4GB 版计算单板并自行安装。"
    )
    page = DOC.replace("## 包装内容", "## 包装内容\n\n" + note)
    add(store, page, expected=1)
    for q in ("X320-B 支持 4 GB 吗", "X320-B 4GB", "X320 2GB 内存", "X320 16GB eMMC"):
        r = ask(library, q=q, retrieval="local")
        assert r["outcome"] == "found", (q, r)
        hit = r["results"][0]
        assert hit["snippet"] == note and hit["selected_sku"] == q.split()[0]
        assert page.splitlines()[hit["citation"]["line_start"] - 1] == note
    for q in (
        "X320 是否标配 4GB",
        "X320-B 16GB eMMC",
        "X320 16GB 内存",
        "X320-B 4GB TF 卡",
        "X320-B 4GB 保修",
        "X320-B 4GB 蓝牙",
        "X320-B 4GB SSD",
        "X320-B 64GB",
        "X320-B 4 GB 出厂标配",
        "X320-B 和 X320 支持 4GB 吗",
    ):
        assert ask(library, q=q, retrieval="local")["outcome"] != "found", q
