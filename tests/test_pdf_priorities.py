"""Exercise PDF page ordering through the same indexed passage lookup as search."""

import pytest

from kb import media

pytest_plugins = ("tests.test_pdf_queries",)


def test_standalone_dimension_sheet_survives_dense_blade_and_case_terms(pages):
    add, ask = pages
    drawing = (
        "第 3 页 共 6 页\n7. 外观尺寸图（Outline Dimension）\n"
        "8. .P-Q 特性曲线测试(P-Q Characteristic curve test)： 测试条件及方法（ Test conditions and methods）\n85mm"
    )
    data = [
        "第 1 页 共 6 页\n风扇扇叶外形尺寸 风扇叶片材料 外壳设计",
        "其它规格",
        drawing,
        "风量曲线",
        "第 5 页 共 6 页\n风扇外形尺寸及外壳设计 扇叶型号",
        "Revision",
    ]
    manual = add("Fan.pdf", data, product="Module Fan v1.1")
    q = "要给 Module Fan v1.1 设计外壳，风扇的外形尺寸画在资料的哪一页？"
    for request in (q, q.replace("要给", "").replace("设计外壳，", "")):
        hit = ask(request, manual)["results"][0]
        assert hit["citation"]["page"] == 3 and hit["snippet"] == drawing
        assert hit["review_required"]
    assert not ask(q.replace("风扇", "HT84 风扇"), manual)["results"]
    quoted = ask(q.replace("风扇的外形尺寸", "“风扇外形尺寸”"), manual)["results"]
    assert all(item["citation"]["page"] != 3 for item in quoted)


@pytest.mark.parametrize("label", ["Figure 3", "Fig. 3", "图 3"])
def test_indexed_number_is_attached_to_the_figure(label, pages):
    add, ask = pages
    topic = "Functional block diagram"
    data = [
        "Introduction",
        f"Figure 13. {topic}",
        f"Figure 3.1 {topic}",
        f"Figure 3a {topic}",
        f"3 {topic}\nFigure 4",
        f"Figure 2. {topic} at 3 V",
        f"See Figure 4. {topic}",
        f"Figure 8. {topic}. Step 3",
        f"{label}. {topic}",
    ]
    manual = add("SYN115_DS.pdf", data, collection=media.MANUALS, kind="datasheet", subject="SYN115")
    q = "Which page in the SYN115 datasheet describes the functional block diagram in Figure 3?"
    (hit,) = ask(q, manual)["results"]
    assert hit["citation"]["page"] == 9 and hit["snippet"] == data[-1]
    assert not ask(q.replace("Figure 3", "Figure 1"), manual)["results"]
    assert not ask(q.replace("SYN115", "SYN116"), manual)["results"]
    assert not ask(q.replace("functional", "unrelated"), manual)["results"]


def test_figure_must_anchor_the_excerpt_even_when_support_is_split(pages):
    add, ask = pages
    data = [
        "Functional block diagram\n" + " ".join(["Signal"] * 60) + "\nFigure 3. Stages",
        "Functional block diagram. See Figure 3 for details.",
        "Figure 4. Functional block diagram. Table 3",
    ]
    manual = add("Panel.pdf", data)
    q = "Which page of Panel.pdf describes the functional block diagram in Figure 3?"
    response = ask(q, manual)
    assert response["total"] == 2
    assert [hit["citation"]["page"] for hit in response["results"]] == [1, 2]
    assert all("Figure 3" in hit["snippet"] for hit in response["results"])


def test_topic_fallback_cannot_drop_the_requested_figure_number(pages):
    add, ask = pages
    data = ["Figure 8. Functional block\n3 V", "Fig. 3. Functional block"]
    manual = add("Panel.pdf", data)
    q = "Which page of Panel.pdf describes the functional block diagram in Figure 3?"
    (hit,) = ask(q, manual)["results"]
    assert hit["review_required"] and hit["citation"]["page"] == 2
    assert not ask(q.replace("Figure 3", "Figure 7"), manual)["results"]


@pytest.mark.parametrize("count", ["单个", "多个"])
@pytest.mark.parametrize("operation", ["写入", "读取"])
def test_parameter_command_needs_both_qualifiers_in_the_same_protocol(pages, count, operation):
    add, ask = pages
    text = "单个参数写入（通信类型 0x12） （掉电丢失）\n数据域 29位ID 8Byte数据区\n大小 bit28~24 bit23~8 bit7~0 Byte0~Byte7\n描述 0x12 bit15~8: 用来标识主机CAN ID 目标电机CAN ID"
    label = count + "参数" + operation
    other_count = "单个" if count == "多个" else "多个"
    other_action = "写入" if operation == "读取" else "读取"
    product = "Unit RollerCAN-Lite"
    manual = add("Bus.pdf", [text.replace("单个参数写入", label)], product=product, role="protocol")
    wrong = add(
        "Other.pdf",
        [
            f"CAN {other_count}参数{operation}命令定义 CAN CAN",
            f"CAN {count}参数{other_action}命令定义 CAN",
            f"CAN 参数{operation}命令定义 CAN CAN CAN",
            f"{label}（I2C）",
        ],
        product=product,
        role="protocol",
    )
    q = f"{product} 走 CAN 的{label}命令定义在第几页？"
    (hit,) = ask(q, wrong, manual)["results"]
    assert hit["citation"]["asset_id"] == manual["asset_id"] and label in hit["snippet"]
    assert not ask(q, wrong)["results"]


@pytest.mark.parametrize("query", ["单个参数的写入", "单个 参数 写入", "写入 单个 参数"])
def test_split_terms_do_not_combine_distinct_commands_on_one_page(pages, query):
    add, ask = pages
    manual = add("Bus.pdf", ["CAN 单个参数读取 多个参数写入", "CAN 写入单个参数"], role="protocol")
    (hit,) = ask(f"Scout7 CAN {query}在哪一页？", manual)["results"]
    assert hit["citation"]["page"] == 2
