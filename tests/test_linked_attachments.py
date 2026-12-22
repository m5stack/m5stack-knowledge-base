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


@pytest.mark.parametrize(
    "phrasing",
    [
        "Could you find the LU451 datasheet on the Unit Sky7 page?",
        "请问 Unit Sky7 那颗 LU451 的手册哪里有？",
        "Unit Sky7 上的 LU451 那份手册我想看下。",
        "给我一份 Unit Sky7 里面列的 LU451 数据手册。",
    ],
)
def test_require_a_single_exact_topic_even_with_extra_words(phrasing):
    exact = row(label="LU451", subject="LU451")
    wrong = row(label="LU451P", subject="LU451P")
    assert choose([wrong, exact], phrasing)["results"] == [exact]
    for suffix in ["+", ".2", "-P", " RevD", " Pro", " β", "/X", " U211"]:
        assert not choose([exact], phrasing.replace("LU451", "LU451" + suffix))


@pytest.mark.parametrize(
    "text",
    [
        "Unit Sky7 用の ZX147 AT コマンドマニュアルを探しています。",
        "需要 Unit Sky7 的 ZX147 AT Command 手册。",
        "我要 Unit Sky7 用的 ZX147 AT Command 那本手册。",
    ],
)
def test_keep_communication_module_identifiers_and_terms(text):
    a = row(
        label="ZX147 Series_AT Command Manual_V2.0",
        collection="product-pdfs",
        role="manual",
        kind="document",
    )
    assert choose([a], text)["results"] == [a]
    for x in ["ZX14", "ZX148", "ZX147-2", "ZX147+", "ZX147 V3"]:
        assert not choose([a], text.replace("ZX147", x))
    assert not choose([dict(a, media={"label": "ZX147 AT Overview"})], text)


def test_request_particular_bus_even_when_hyphenated():
    a = row(label="Sky7-I2C 用户手册 PDF", collection="product-pdfs", role="manual", kind="document")
    b = row(label="Sky7-SPI 用户手册 PDF", collection="product-pdfs", role="manual", kind="document")
    q = "我走 I²C 控制 Unit Sky7，能发我这个接口的用户手册吗？"
    assert choose([a, b], q)["results"] == [a]
    assert not choose([b], q)
    assert not choose([dict(a, media={"label": "Sky7-I2C2 用户手册 PDF"})], q)
    r = choose([a, b], "Unit Sky7 的通信手册要发给同事，接口还不清楚，能确定是哪本吗？")
    assert r["outcome"] == "ambiguous" and len(r["results"]) == 2
    assert not choose([a, b], q.replace("I²C", "I²C V4"))


def test_independent_language_cue_never_erases_part_number():
    a = row(label="LU451", subject="LU451", filename="LU451_datasheet_CN.pdf")
    b = row(label="LU451", subject="LU451", filename="LU451_datasheet_EN.pdf")
    for lang, good in [("中文", a), ("英文", b)]:
        q = f"找一下 Unit Sky7 里列的 LU451 {lang}手册"
        assert choose([a, b], q)["results"] == [good]
        assert not choose([dict(good, filename="MODEL-EN-CN.pdf")], q)
        assert not choose([dict(good, filename="LU451.pdf")], q)
        assert not choose([dict(good, locale="ja")], q)
        assert not choose([a, b], q.replace("LU451", "LU451EN"))


def test_hardware_variants_and_sub_board_are_independent():
    a = row(
        label="Sky7 Sub 原理图 PDF",
        product="Base Sky7",
        subject="Base Sky7",
        collection="schematics",
        role="base",
        kind="schematic_pdf",
    )
    b = dict(a, media={"label": "Sky7 原理图 PDF"})
    q = "我只需要 Base Sky7 子板那张原理图 PDF。"
    assert choose([a, b], q)["results"] == [a]
    assert not choose([b], q)
    assert not choose([a], q.replace("子板", "子板 v2"))
    assert choose([b], "Base Sky7 の回路図の PDF はありますか？")["results"] == [b]
    assert choose([b], "Base Sky7 的电路图 PDF 哪里有？")["results"] == [b]


def test_protocol_version_in_caption_but_never_board_identity():
    a = row(label="Sky7 I2C Protocol V3", collection="product-pdfs", role="other", kind="document")
    q = "Unit Sky7 配套的 v3 通信协议 PDF，在什么地方下？"
    assert choose([a], q)["results"] == [a]
    assert not choose([a], q.replace("v3", "v4"))
    assert not choose([a], q.replace("v3", "v3.2"))
    assert not choose([a], q.replace("Sky7", "Sky7 v3"))


def test_never_answer_how_to_use_a_document_by_returning_the_file():
    for question in [
        "Unit Sky7 手册需要怎么更新？",
        "结合 Unit Sky7 原理图解释一下 R120 的用途",
        "请看 Unit Sky7 规格书，哪里有电流数据？",
        "我需要 Unit Sky7 的手册才能安装插件吗？",
        "Unit Sky7 のマニュアルを参考に配線を教えてください。",
        "下载 Unit Sky7 的用户手册后怎么配置？",
        "How do I find the gain in the LU451 datasheet on the Unit Sky7 page?",
    ]:
        assert not attachment_words.requested(question), question


def test_wrong_model_name_and_product_page_do_not_satisfy_one_another():
    data = row(label="LU451 cable", subject="LU451", product="Module13.2 Cord7")
    assert choose([data], "请给我 Cord7 那份 LU451 数据手册")["results"] == [data]
    assert not choose([data], "请给我 Unit Cord7 那份 LU451 数据手册")
    assert not choose([data], "请给我 Module13.2 Cord7-Lite 那份 LU451 数据手册")
    peer = dict(data, product="Module Cord7")
    assert not choose([data, peer], "请给我 Cord7 那份 LU451 数据手册")


def test_tutorial_and_handbook_terms_do_not_take_a_named_component_request(
    store, tmp_path, admin, monkeypatch
):
    from kb import center, handbook_terms
    from kb.db import transaction

    with store.connect() as db, transaction(db):
        db.executemany(
            "INSERT OR IGNORE INTO collections VALUES(?, 'sync', 1)",
            [(center.CENTER,), (center.HANDBOOK,)],
        )

    source = "# Point\n" + media.CHIP
    directory = media.bundle(tmp_path, monkeypatch, source, "# Tool\n")
    media.sync_products(store, directory)
    media.pack(directory, {"Chip7.PDF": media.pdf("Chip7")})
    media.apply(store, directory)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,datasheets,embedded-handbook,docs-center")
    with session(create_app(store)) as http:
        q = "能给我 Point 产品页上的 Chip7 芯片手册吗？"
        with monkeypatch.context() as m:
            m.setattr(handbook_terms, "preferred", lambda *a: True)
            assert ask(http, q=q)["files"]["results"][0]["subject"] == "Chip7"
        with monkeypatch.context() as m:
            m.setattr(center, "manual", lambda *a, **b: center.CENTER)
            r = ask(http, q="Could you find the Chip7 datasheet on the Point page?")
            assert r["files"]["results"][0]["subject"] == "Chip7"
        for wrong in ["Chip7-P", "Chip71", "CHIP7+"]:
            answer = ask(http, q=q.replace("Chip7", wrong))
            assert not answer.get("files", {}).get("results")


@pytest.mark.parametrize(
    ("term", "expected"),
    [("外形寸法図", "outline.pdf"), ("寸法図", "outline.pdf"), ("回路図", "circuit.pdf")],
)
def test_board_pdf_outranks_incidental_labels_in_staff_guides(
    store, tmp_path, admin, monkeypatch, term, expected
):
    from kb import worker
    from ops import portal_source
    from tests.test_portal_source import commit, repository
    from tests.test_portal_sync import _apply

    repo = repository(tmp_path)
    guide = tmp_path / "staff"
    rev = commit(
        repo,
        {
            "Point.md": "# Point 工作区\n\n打开导出菜单。\n",
            "PDF.md": "# PDF 阅读工具\n\n在工作区打开材料。\n",
        },
    )
    portal_source.prepare(guide, repo, rev, None)
    assert _apply(store, guide)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    source = "# Point\n## 尺寸图\n[Point 模型尺寸PDF](outline.pdf)\n## 原理图\n[Point 原理图 PDF](circuit.pdf)\n"
    directory = media.bundle(tmp_path, monkeypatch, source)
    media.sync_products(store, directory)
    originals = {name: media.pdf(name) for name in ("outline.pdf", "circuit.pdf")}
    media.pack(directory, originals)
    media.apply(store, directory)
    worker.run(store, once=True)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,product-pdfs,schematics,internal-docs")
    with session(create_app(store)) as http:
        q = f"Point の{term}の PDF を探しています。"
        for extra in ({}, {"mode": "files"}):
            answer = ask(http, q=q, retrieval="local", **extra)["files"]
            assert answer["outcome"] == "found"
            [item] = answer["results"]
            assert item["filename"] == expected
            assert item["source_citation"]["sha256"] == media.sha(source.encode())
            assert http.get(item["links"]["original"]).content == originals[expected]
        limited = ask(http, q=q, mode="files", collections=["internal-docs"])
        assert not limited["files"]["results"]
        assert not ask(http, q=q.replace("Point", "Point Pro"), mode="files")["files"]["results"]
        guide = ask(http, q="Point 工作区", mode="files")["files"]["results"]
        assert [row["collection"] for row in guide] == ["internal-docs"]


def test_title_and_code_references_require_one_edition():
    a = row(label="LU451 User Manual", subject="LU451 User Manual")
    b = row(
        label="LU451 User Manual",
        subject=None,
        role="manual",
        collection="product-pdfs",
        kind="document",
    )
    q = "Can I get the LU451 User Manual linked from Unit Sky7?"
    assert choose([a, b], q)["distinct_originals"] == 1
    for edit in [
        {"version": "v2"},
        {"sha256": "5" * 64},
        {"hardware_version": "B"},
        {"locale": "ja"},
        {"distribution_notice": "intranet_only"},
        {"media": {"label": "LU451 User Manual", "context": "protocol_section"}},
    ]:
        assert choose([a, dict(b, **edit)], q)["outcome"] == "ambiguous"


def test_request_does_not_ignore_battery_sizes_or_disputed_editions():
    a = row(
        product="Base Dual 18650",
        label="Base Dual 18650 模型尺寸PDF",
        role="dimension",
        collection="product-pdfs",
        kind="document",
    )
    q = "给双节 18650 底座画外壳，求 Base Dual 18650 的尺寸 PDF。"
    assert choose([a], q)["results"] == [a]
    assert not choose([a], q.replace("18650", "16340", 1))
    assert not choose([a], q.replace("双节", "三节"))
    assert not choose([dict(a, product="Base 18650")], q.replace("Dual ", ""))


@pytest.mark.parametrize(
    "q",
    [
        "我走 UART 控制 Unit Sky7，发我这个接口的用户手册",
        "想核一下 X7 电池模块的安装尺寸，发下图纸 PDF？",
        "Unit Sky7 手册在什么地方下载？",
    ],
)
def test_delivery_context_stays_with_the_file(q):
    assert attachment_words.one_request(q)


@pytest.mark.parametrize(
    "q",
    [
        "Unit Sky7 的安装尺寸是多少，发下图纸 PDF？",
        "我走 UART 控制 Unit Sky7，默认地址是什么，给我 PDF 手册？",
        "给我 EasyLoader 的使用说明 PDF",
        "如何下载 EasyLoader？",
        "Where can I get the EasyLoader manual?",
        "给我 EasyLoader 对应的 bin 文件",
    ],
)
def test_separate_questions_and_documentation_are_not_binaries(q):
    assert not attachment_words.one_request(q)
    assert not attachment_words.executable(q)


def test_binary_must_not_resolve_to_a_guide_or_flash_image(admin, store, monkeypatch):
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    from kb import center
    from kb.db import transaction

    with store.connect() as db, transaction(db):
        db.execute("INSERT OR IGNORE INTO collections VALUES(?, 'sync', 1)", (center.CENTER,))
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,datasheets,docs-center")
    # A matching flashing tutorial cannot satisfy a request for a binary.
    monkeypatch.setattr(center, "manual", lambda *a, **kw: center.CENTER)
    with session(create_app(store)) as http:
        for q in ("日历应用的 EasyLoader 程序能给我一个吗？", "控制器烧录 EXE 在哪下？"):
            assert attachment_words.executable(q)
            f = ask(http, q=q)["files"]
            assert f["outcome"] == "not_found" and f["results"] == []
            assert "EXE" in f["clarification"]
