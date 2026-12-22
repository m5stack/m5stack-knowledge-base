"""Check natural requests against per-page bindings and strict filters."""

import pytest

from kb import attachment_words, catalog
from kb import linked_attachments as linked
from kb.app import create_app
from kb.files import FileQuery
from tests import test_media_sync as media
from tests.test_lan import HOST, session
from tests.test_unified import ask


def row(sku="X7", product="Unit Sky7", label="LU451 data sheet", **extra):
    defaults = {
        "product": product,
        "sku": sku,
        "collection": "datasheets",
        "role": "component",
        "source": "product-media",
        "kind": "datasheet",
        "availability": "available",
        "asset_id": "a" + sku,
        "path": sku + "/sheet.pdf",
        "filename": "sheet.pdf",
        "media": {"label": label},
        "ext": "pdf",
        "evidence_collection": "products-docs",
        "sha256": "e" * 64,
        "evidence_line": 8,
    }
    return defaults | extra


def choose(rows, q, **options):
    query = FileQuery(q=q, **options)
    t = linked.target(query)
    if not t:
        return None
    visible = catalog.CatalogView([r for r in rows if r["collection"] in t.names])
    return linked.select(visible, query, t)


def test_lookup_on_real_guest_protocols_and_scopes(store, tmp_path, admin, monkeypatch):
    source = "# Point\n" + media.CHIP
    other = "# Tool\n## 数据手册\n[Chip7](Chip7.PDF)\n[Chip71](long.pdf)\n"
    directory = media.bundle(tmp_path, monkeypatch, source, other)
    media.sync_products(store, directory)
    target = media.pdf("Chip7")
    media.pack(directory, {"Chip7.PDF": target, "long.pdf": media.pdf("Chip71")})
    media.apply(store, directory)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,datasheets")
    with session(create_app(store)) as http:
        for q in [
            "I need the Chip7 datasheet linked under Point.",
            "Point の資料にある Chip7 のデータシートをください。",
        ]:
            result = ask(http, q=q, retrieval="local")["files"]
            assert result["outcome"] == "found"
            [first] = result["results"]
            assert first["source_citation"]["sha256"] == media.sha(source.encode())
            assert first["source_citation"]["line_start"] == 3
            assert http.get(first["links"]["original"]).content == target
            for args in [
                {"filters": {"sku": "U1"}},
                {"filters": {"product": "Tool"}},
                {"filters": {"ext": "zip"}},
                {"collections": ["products-docs"]},
            ]:
                assert not ask(http, q=q, **args)["files"]["results"]
            assert not ask(http, q=q.replace("Chip7", "Chip71"))["files"]["results"]


@pytest.mark.parametrize(
    "request_text",
    [
        "Can I download the LU451 datasheet linked from Unit Sky7?",
        "Unit Sky7 产品页列的 LU451 手册能发我一份吗？",
        "Unit Sky7 の資料にある LU451 のデータシートをください。",
    ],
)
def test_exact_component_and_owner(request_text):
    good = row()
    other = row("X8", "Unit Sky8", "LU451A")
    assert choose([other, good], request_text)["results"] == [good]
    assert not choose([other], request_text)
    for value in ("LU451A", "LU45", "LU451-B", "LU451-a", "LU451+", "LU451/X", "LU451 Ｘ２"):
        assert not choose([other, good], request_text.replace("LU451", value))
    assert not choose([row(label="LU451R")], request_text)
    assert not choose([row(label="wrong", path="X7/LU451/a.pdf")], request_text)


@pytest.mark.parametrize(
    "opt",
    [
        {"filters": {"sku": "X8"}},
        {"filters": {"product": "Unit Sky8"}},
        {"filters": {"asset_id": "else"}},
        {"filters": {"role": "pinout"}},
        {"filters": {"version": "V2.0"}},
        {"filters": {"hardware_version": "V2.0"}},
        {"include_history": True},
        {"evidence_collections": ["unrelated"]},
    ],
)
def test_explicit_limits_always_win(opt):
    assert not choose([row()], "I need the LU451 datasheet linked from Unit Sky7.", **opt)


@pytest.mark.parametrize(
    "change",
    [
        {"deleted": True},
        {"lifecycle": "deleted"},
        {"current_revision": 3, "revision": 1},
        {"media": {"legacy": True, "label": "LU451"}},
        {"source": "copied"},
        {"availability": "reference_only"},
        {"availability": "withdrawn"},
        {"evidence_collection": "other"},
    ],
)
def test_no_guess_from_a_past_or_nonproduct_binding(change):
    assert not choose([row(**change)], "Unit Sky7 的 LU451 手册在哪下载？")


def test_product_editions_do_not_inherit_each_others_parts():
    good = row(product="Cloud-Plus2")
    sibling = row("X5", "Cloud", "LU451")
    request = "I need the LU451 datasheet linked under Cloud Plus2."
    assert choose([sibling, good], request)["results"] == [good]
    for q in ["Cloud Plus3", "Cloud Plus2 Pro", "Cloud Plus2 v4.1", "Cloud Plus2 X5", "Cloud-Plus20"]:
        assert not choose([sibling, good], request.replace("Cloud Plus2", q))
    assert not choose([sibling], request)


def test_preserve_the_requested_bus_and_edition():
    def pdf(code, ver):
        return row(
            code,
            label="Sky7 I2C Protocol " + ver,
            collection="product-pdfs",
            role="other",
            kind="document",
            sha256=(code[-1] * 64),
            filename="wire_" + ver + ".pdf",
        )

    rows = [pdf("X1", "v1"), pdf("X2", "v2")]
    q = "请给我 Unit Sky7 的 I2C 协议 PDF"
    reply = choose(rows, q)
    assert reply["outcome"] == "ambiguous" and "版本" in reply["clarification"]
    listed = choose(rows, q, selection="list")
    assert listed["outcome"] == "found" and len(listed["results"]) == 2
    assert len(reply["results"]) == 2
    assert choose(rows, q + " v2")["results"] == [rows[1]]
    assert not choose(rows, q + " v3")
    assert not choose(rows, q.replace("I2C", "SPI"))


def test_every_part_in_a_combined_caption_is_required():
    article = row(
        label="ZT102_ZT103_ZT105 Series AT Command Manual_V1.08",
        collection="product-pdfs",
        kind="document",
        role="manual",
    )
    q = "Can I download the ZT102/103/105 AT Command Manual V1.08 linked from Unit Sky7?"
    assert choose([article], q)["results"] == [article]
    for old, new in [("105", "106"), ("103", "104"), ("ZT102", "YT102"), ("1.08", "1.09")]:
        assert not choose([article], q.replace(old, new))


def test_only_an_explicit_certification_link_satisfies_a_named_request():
    def cert(label):
        return row(label=label, collection="product-pdfs", role="other", kind="document")

    q = "Unit Sky7 的 CE 证书有 PDF 吗？"
    assert choose([cert("CE")], q)["results"] == [cert("CE")]
    assert not choose([cert("ROHS")], q)
    assert not choose([cert("CE adapter")], q)
    assert not choose([cert("CE")], q.replace("CE", "FCC"))


def test_no_board_substitution_without_matching_label():
    def drawing(label, role):
        return row(label=label, role=role, collection="schematics", kind="schematic_pdf")

    lamp = drawing("Sky LED 灯板原理图", "accessory")
    full = drawing("Sky 主板原理图", "mainboard")
    assert choose([lamp, full], "求 Unit Sky7 那块 LED 灯板的原理图 PDF")["results"] == [lamp]
    assert not choose([lamp], "求 Unit Sky7 原理图 PDF")
    base = dict(drawing("Base Wind 原理图", "base"), product="Base Wind", subject="Base Wind")
    assert choose([base], "Base Wind の回路図を PDF で入手できますか？")["results"] == [base]
    assert not choose([full], "求 Unit Sky7 灯板的原理图 PDF")
    assert not choose([full], "求 Unit Sky7 原理图 PDF，不要主板")


@pytest.mark.parametrize(
    "q",
    [
        "Unit Sky7 的 LU451 手册第 3 页的输入电压是多少？",
        "How do I get the calibration parameters from the LU451 datasheet?",
        "按 Unit Sky7 的用户手册应该如何下载固件？",
        "找一下 Unit Sky7 旧版手册 PDF",
        "请下载 Unit Sky7 硬件设计源文件，原理图工程",
        "Unit Sky7 固件压缩包能给我下载吗？",
    ],
)
def test_delivery_fallback_never_interprets_prose_or_an_unavailable_archive(q):
    assert not linked.target(FileQuery(q=q))


@pytest.mark.parametrize(
    "sku,filename,label,requested",
    [
        ("T057", "v8.7_schema.pdf", "Aurora board", "v8.7"),
        ("T057", "T058_schema.pdf", "Aurora board", "T058"),
        ("T057", "normal.pdf", "Aurora or T058", "T058"),
        ("T057", "normal.pdf", "Aurora v8.7 schematic", "v8.7"),
        ("T057", "normal.pdf", "Aurora 8.7 schematic", "8.7"),
        ("T057", "normal.pdf", "Aurora XL schematic", "T058-XL"),
    ],
)
def test_a_missing_assignment_cannot_be_made_from_a_serial_number(sku, filename, label, requested):
    a = row(
        sku,
        "Aurora",
        label,
        collection="schematics",
        kind="schematic_pdf",
        role="mainboard",
        filename=filename,
        version="v1.0",
        hardware_version="v1.2",
    )
    q = f"给我 Aurora {requested} 原理图"
    assert not choose([a], q)
    assert not choose([a], q, filters={"version": "v1.0"})
    assert not choose([a], q, filters={"hardware_version": "v1.2"})


def test_explicit_revision_wins_over_an_inconsistent_printed_title():
    a = row(label="TB96 User Manual V8.7", role="manual", collection="product-pdfs", kind="document")
    q = "Can I get the TB96 User Manual V8.7 linked from Unit Sky7?"
    assert choose([a], q)["results"] == [a]
    assert not choose([dict(a, version="v7")], q)
    assert not choose([dict(a, version="v7")], q, filters={"version": "v7"})


@pytest.mark.parametrize(
    "q",
    [
        "Aurora 原理图需要接哪些引脚？",
        "根据 Aurora 原理图，帮我找出 UART TX 接的是哪个引脚？",
        "根据 Aurora 数据手册，给我一个 SPI 初始化示例",
        "UIFlow 中 Aurora 怎么下载固件 bin？",
        "参考 Aurora 用户手册，固件需要哪个版本？",
        "根据 Aurora 手册，怎么给它供电？",
        "Aurora 原理图需要多大尺寸的线？",
        "读完 Aurora 原理图后应该怎么给它接线？",
        "从 Aurora 用户手册中找出复位方法",
        "Using the Aurora datasheet, can you give me an example?",
        "Aurora のデータシートを参考にして設定を教えてください。",
    ],
)
def test_usage_questions_preserve_the_evidence_route(q):
    assert not attachment_words.requested(q)


@pytest.mark.parametrize("place", ["协议页的附件", "协议文档列出的附件", "协议正文引用的附件"])
def test_protocol_relationship_requires_the_nested_document(place):
    article = row(label="Sky7 I2C Protocol", role="other", collection="product-pdfs", kind="document")
    assert not choose([article], "给我 Unit Sky7 的 I2C " + place + " PDF")


@pytest.mark.parametrize(
    "description,caption",
    [
        ("用户手册", "LU451 User Manual"),
        ("使用说明书", "LU451 使用说明书"),
        ("快速指南", "LU451 Quick Start"),
    ],
)
def test_do_not_substitute_a_component_guide(description, caption):
    component = row(label=caption)
    assert not choose([component], "给我 Unit Sky7 的" + description + " PDF")
    assert choose([component], "给我 Unit Sky7 的 LU451 " + description + " PDF")["results"] == [
        component
    ]


def test_keep_an_actual_question_alongside_a_polite_file_request():
    from kb.unified import _pair

    assert _pair("想看看 Sky7 板子怎么接的，能找到它的原理图 PDF 吗？") == (
        "想看看 Sky7 板子怎么接的",
        "原理图 PDF",
    )


def test_specific_part_order_never_hides_another_edition():
    brief = row("A6", label="LU451 Product Brief", subject="LU451 Product Brief", evidence_line=2)
    sheet = row("A8", label="LU451 datasheet", subject="LU451", evidence_line=15)
    r = choose([brief, sheet], "Please get the LU451 datasheet linked from Unit Sky7.")
    assert r["outcome"] == "ambiguous" and r["results"] == [sheet, brief]


@pytest.mark.parametrize("part", ["T058", "K210", "MAX232", "MAX30102"])
def test_component_shaped_like_sku_or_model_suffix_needs_its_own_label(part):
    positive = row(label=f"{part} Datasheet", subject=part)
    q = f"Please get the {part} datasheet linked from Unit Sky7."
    assert choose([positive], q)["results"] == [positive]
    assert not choose([dict(positive, subject=f"Part for {part}")], q)
    assert not choose([dict(positive, media={"label": part + "B"})], q)
    assert not choose([positive], q.replace(part, "SKU " + part))


@pytest.mark.parametrize(
    "words",
    [
        "Unit Sky7 v2 的用户手册 PDF",
        "Unit Sky7 的用户手册 PDF v2",
        "Unit Sky7 v2 产品页的 LU451 用户手册 PDF",
    ],
)
def test_a_product_revision_cannot_become_a_component_name_or_edition(words):
    component = row(label="LU451 User Manual v2", subject="LU451")
    assert not choose([component], "给我 " + words)


def test_only_a_version_does_not_name_a_daughterboard():
    x = row(
        label="Sky7 Wing",
        collection="schematics",
        kind="schematic_pdf",
        role="accessory",
        hardware_version="v1.2",
    )
    for q in ["给我 Unit Sky7 v1.2 的原理图 PDF", "给我 Unit Sky7 的原理图 PDF v1.2"]:
        assert not choose([x], q)


@pytest.mark.parametrize("q", ["请给我 Aurora 手册中 SPI 的命令地址", "Aurora 怎么下载固件 bin？"])
def test_route_question_not_artifact(q):
    assert not attachment_words.requested(q)


@pytest.mark.parametrize("term", ["T058", "U211", "K014", "Mini", "Pro", "V3", "Lite", "XL", "MAX232"])
def test_caption_does_not_establish_a_new_edition(term):
    label = "Sky " + term + " board"
    a = row(
        "T057",
        "Sky",
        label,
        collection="schematics",
        role="accessory",
        kind="schematic_pdf",
        subject=label,
    )
    assert not choose([a], "求 Sky " + term + " 原理图")
    assert not choose([a], "给我 Sky SKU " + term + " 的原理图 PDF")
