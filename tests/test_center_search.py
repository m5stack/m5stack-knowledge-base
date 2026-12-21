"""Independent synthetic center pages. No network, model, or production corpus is needed."""

import sqlite3

import pytest

from kb import center_search, knowledge, titles
from kb.parsers import Parsed, Passage


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    knowledge.init_index(conn)
    try:
        yield conn
    finally:
        conn.close()


def page(db, path, title, text, *, parsed=None, **metadata):
    locale, family, *_ = path.split("/")
    asset = {
        "asset_id": "a-" + path,
        "doc_id": "d-" + path,
        "revision": 4,
        "path": path,
        "locale": locale,
        "title": title,
        "family": family,
        "role": "tutorial",
        "collection": "docs-center",
        "source_url": "https://example.org/private",
        **metadata,
    }
    knowledge.publish(db, asset, parsed or knowledge.parse(asset, text.encode()))
    return asset


@pytest.mark.parametrize(
    "query",
    [
        "EzData 2.0 设备注册",
        "M5Burner 串口助手",
        "下载 USB 驱动",
        "M5Stack 云服务",
        "如何使用 Arduino 读取按键",
        "如何恢复出厂固件？",
        "M5Stack アカウント登録方法",
        "UiFlow2 で始めたい",
        "CoreS3 ESP-IDF BSP",
        "AIFlow モデル設定",
        "How to set up a Home Assistant voice satellite?",
        "StackFlow API",
        "Getting started with USB",
    ],
)
def test_intent_detects_instructions(query):
    assert center_search.intent(query)


@pytest.mark.parametrize(
    "query",
    [
        "CoreS3 Flash 和 PSRAM 各有多少？",
        "Tab5 原理图",
        "CoreS3 支持 Arduino 吗？",
        "UIFlow2 M5.Display.fillRect()",
        "UIFlow2 如何调用 M5.Display.fillRect()?",
        "What is the API?",
        "Does Board9 support Arduino?",
        "What is the flash size of Board9?",
        "电源接口",
        "Board7 の仕様",
    ],
)
def test_intent_leaves_hardware_and_bare_method_lookups_alone(query):
    assert not center_search.intent(query)


def test_chapter_inside_manual_beats_generic_title_and_retains_lines(db):
    source = "# Portal\n\n## 设备注册\n\n输入确认码后启用测试模式。\n\n## Token 管理\n\nRotate."
    portal = page(db, "zh_CN/service/portal.md", "Portal", source)
    other = page(db, "zh_CN/service/owner.md", "授权设备", "# 授权设备\n\n配置默认网络。")
    hidden = page(
        db, "zh_CN/hidden/portal.md", "设备注册", "# 设备注册\n\n输入确认码。", collection="progress"
    )
    for query in ("设备注册", "确认码", "启用测试模式", "输入确认码后启用测试模式"):
        result = center_search.search(db, [other, portal, hidden], query, 3)
        assert result["outcome"] == "found"
        first = result["results"][0]
        assert first["type"] == "passage" and first["heading"] == "设备注册"
        assert "source_url" not in first and "path" not in first
        assert first["citation"] == knowledge._citation(portal, 5, 5)
        assert first["snippet"] == source.splitlines()[4]
        titles.score(db, query, [first], knowledge._tokens)
        assert first["title"] == "Portal › 设备注册"
        assert first["title_source"]["section_line"] == 3
        if query == "确认码":
            assert first["scores"]["title"] == 0
            assert first["scores"]["content"] == 1
    assert center_search.search(db, [hidden], "设备注册", 4)["outcome"] == "not_found"
    assert center_search.rank_files([portal], "确认码") == []


def test_visible_rank_does_not_depend_on_private_frequency_or_order(db):
    rows = [
        page(db, f"en/lab/{name}.md", "Steps", f"# Steps\n\n## Robot cable\n\nUse cable {name}.")
        for name in ("B", "A")
    ]
    before = center_search.search(db, rows, "robot cable", 5)
    assert [r["citation"]["asset_id"] for r in before["results"]] == [
        r["asset_id"] for r in reversed(rows)
    ]
    for n in range(40):
        page(db, f"en/lab/private{n}.md", "Robot cable", "# Robot cable\n\nrobot cable " * 5)
    assert center_search.search(db, rows[::-1], "robot cable", 5) == before
    assert center_search.search(db, rows, "robot cable", 1)["results"] == before["results"][:1]


def test_browse_prefers_original_intro_without_concatenating_sections(db):
    a = page(db, "en/lab/start.md", "Start", "# Start\n\nCalibrate first.\n\n## Plug in\n\nStart.")
    b = page(db, "ja/lab/start.md", "開始", "# 開始\n\nはじめに")
    result = center_search.search(db, [b, a], " ", 1)
    assert result["total"] == 2
    assert result["results"][0]["snippet"] == "Calibrate first."
    assert result["results"][0]["citation"] == knowledge._citation(a, 3, 3)
    assert center_search.rank_files([b, a], "") == [a, b]


def test_preferred_language_and_explicit_locale_match_filtered_scope(db):
    rows = [
        page(db, f"{lang}/lab/robot.md", "Robot", f"# Robot\n\n## firmware\n\nFlash robot ({lang})")
        for lang in ("ja", "zh_CN", "en")
    ]
    for q, lang in [
        ("Robot firmware 怎么烧录", "zh_CN"),
        ("Robot firmware の使い方", "ja"),
        ("Robot firmware", "en"),
        ("Robot firmware 英文版", "en"),
        ("Robot firmware 日本語", "ja"),
    ]:
        result = center_search.search(db, rows, q, 1)["results"][0]
        assert result["locale"] == lang
        assert center_search.rank_files(rows, q)[0]["locale"] == lang
    assert (
        center_search.search(db, [rows[0]], "Robot firmware 英文版", 1)["results"][0]["locale"] == "ja"
    )


def test_model_constraints_are_whole_and_apply_before_top_k(db):
    target = page(
        db,
        "zh_CN/arduino/m5cores3_se/touch.md",
        "CoreS3-SE 触摸",
        "# Touch\n\n## 配置\n\n设置触摸屏比例。",
        aliases=["K999-SE"],
    )
    base = page(
        db,
        "zh_CN/arduino/m5cores3/touch.md",
        "CoreS3 触摸屏配置",
        "# 触摸屏配置\n\n不适用于 CoreS3-SE。",
        aliases=["K999"],
    )
    for q in ("CoreS3 SE Arduino 触摸", "K999-SE Arduino 触摸", "M5CoreS3-SE 触摸"):
        result = center_search.search(db, [base, target], q, 1)
        assert (
            result["total"] == 1 and result["results"][0]["citation"]["asset_id"] == target["asset_id"]
        )
        assert center_search.rank_files([base, target], q) == [target]
    for q in (
        "CoreS30 Arduino 触摸",
        "K999-B 触摸",
        "K998 触摸",
        "测试 " * 90 + "CoreS99 Arduino 触摸",
    ):
        assert not center_search.search(db, [base, target], q, 1)["results"]
        assert not center_search.rank_files([base, target], q)
    for q in ("K999 Arduino 触摸", "CoreS3 触摸"):
        assert center_search.rank_files([target, base], q) == [base]


def test_software_versions_and_linked_non_numeric_product_names_do_not_mix(db):
    a = page(
        db,
        "zh_CN/uiflow2/orchid-adv/program.md",
        "UiFlow 2.0 固件烧录",
        "# 编译\n\n烧录固件。",
        related_products=["Orchid-Adv"],
    )
    b = page(
        db,
        "zh_CN/uiflow2/orchid/program.md",
        "UiFlow2 烧录固件",
        "# 编译\n\n烧录固件。",
        related_products=["Orchid"],
    )
    for q, expected in [("Orchid ADV UiFlow2 烧录", a), ("Orchid UiFlow 2.0 烧录", b)]:
        assert center_search.rank_files([a, b], q) == [expected]
        assert center_search.search(db, [a, b], q, 3)["total"] == 1
    assert center_search.search(db, [a, b], "UiFlow 3.0 烧录", 3)["outcome"] == "not_found"


def test_dependency_must_be_visible_in_the_same_product_guide(db):
    target = page(
        db,
        "zh_CN/arduino/board9/power.md",
        "Board9 电源",
        "# 电源\n\n## 依赖\n\n安装 M5Unified 库。\n\n## 电量\n\n读取电池电量。",
    )
    other = page(
        db, "zh_CN/arduino/board3/power.md", "Board3 M5Unified 电源", "# 电源\n\n读取电池电量。"
    )
    unrelated = page(db, "zh_CN/arduino/board9/display.md", "Board9 显示屏", "# 电量\n\n读取电池电量。")
    q = "如何用 M5Unified 读取 Board9 的电池电量？"
    result = center_search.search(db, [target, other, unrelated], q, 5)
    assert result["total"] == 1
    row = result["results"][0]
    assert row["citation"] == knowledge._citation(target, 9, 9)
    assert row["review_required"] is True and row["type"] == "passage"
    assert not center_search.rank_files([target, other, unrelated], q)
    assert not center_search.search(db, [other, unrelated], q, 5)["results"]


def test_account_registration_is_not_inferred_from_other_services(db):
    target = page(db, "ja/guide/portal.md", "ログイン", "# 登録\n\nM5Stack アカウントを登録します。")
    other = page(
        db,
        "ja/guide/device.md",
        "アカウントの登録方法",
        "# アカウントの登録方法\n\n他社のアカウントを登録してください。",
    )
    sign_in = page(
        db, "ja/guide/login.md", "ログイン", "# ログイン\n\nM5Stack アカウントでログインしてください。"
    )
    q = "M5Stack アカウントの登録方法"
    result = center_search.search(db, [target, other, sign_in], q, 10)
    assert result["total"] == 1
    assert result["results"][0]["citation"] == knowledge._citation(target, 3, 3)
    assert not center_search.search(db, [other], q, 10)["results"]


def test_body_match_outside_metadata_window_and_absent_topics(db):
    pages = [
        page(
            db,
            f"zh_CN/arduino/p{i:03}/program.md",
            f"Board{i} Arduino",
            "# 示例\n\n" + ("调试传感器零漂。" if i == 125 else "演示简单动画。"),
        )
        for i in range(128)
    ]
    result = center_search.search(db, pages, "Arduino 调试传感器零漂", 5)
    assert result["total"] == 1
    assert result["results"][0]["citation"] == knowledge._citation(pages[125], 3, 3)
    assert not center_search.search(db, pages, "Arduino zzyyunsupported", 5)["results"]


@pytest.mark.parametrize("q", ["?", "🙂", '" OR title:* NOT (foo)', "无关内容", "x" * 2048])
def test_raw_fts_operators_never_execute(db, q):
    page1 = page(db, "en/guide/intro.md", "Home", "# Home\n\nHi.")
    assert center_search.search(db, [page1], q, 2)["outcome"] == "not_found"


@pytest.mark.parametrize("q,limit", [("abc", 0), ("abc", True), ("a" * 2049, 3), ("a", 101)])
def test_bounds(db, q, limit):
    with pytest.raises(ValueError):
        center_search.search(db, [], q, limit)


@pytest.fixture
def download(db):
    names = [
        ("M5Burner", "M5Burner MacOS x64 v3.0"),
        ("M5Burner", "M5Burner Win10 x64 v3.0"),
        ("M5Burner", "M5Burner Linux x64 v3.0"),
        ("Camera", "TimerCam App Android"),
        ("USB Driver", "CH9102_VCP_Windows"),
        ("USB Driver", "CH9102_VCP_MacOS"),
        ("USB Driver", "CH9102 MacOS (M1 Silicon)"),
        ("USB Driver", "CP210x_VCP_Linux"),
    ]
    data = Parsed("")
    for i, (group, name) in enumerate(names, 1):
        # A misleading filename belongs to this item; it confers no compatibility.
        data.passages.append(
            Passage(i, i, None, group + " › " + name, name + " https://example.org/android")
        )
    return page(
        db,
        "json/download.json",
        "Software catalog",
        "",
        parsed=data,
        locale="multi",
        family="download",
        role="service",
        aliases=["USB Driver", *(name for _, name in names)],
    )


@pytest.mark.parametrize(
    ("q", "numbers"),
    [
        ("M5Burner 下载", [1, 2, 3]),
        ("M5Burner Mac OS 下载", [1]),
        ("M5Burner Windows 下载", [2]),
        ("Download M5Burner Windows 10", [2]),
        ("M5Burner 苹果电脑 下载", [1]),
        ("M5Burner Linux ダウンロード", [3]),
        ("USB 驱动下载", [5, 6, 7, 8]),
        ("Download USB drivers for Linux", [8]),
        ("CH9102 driver download macOS", [6, 7]),
        ("CH9102 M1 ドライバー ダウンロード", [7]),
    ],
)
def test_catalog_entries_are_independent_and_readable_by_line(db, download, q, numbers):
    result = center_search.search(db, [download], q, 10)
    assert result["total"] == len(numbers)
    assert [r["citation"]["line_start"] for r in result["results"]] == numbers
    assert all(r["type"] == "passage" and r["review_required"] for r in result["results"])
    assert all("links" not in r and "source_url" not in r for r in result["results"])
    assert center_search.search(db, [download], q, 1)["total"] == len(numbers)
    assert center_search.rank_files([download], q) == [download]


@pytest.mark.parametrize(
    "q",
    [
        "M5Burner Windows 11 下载",
        "M5Burner Android 下载",
        "M5Burner MacOS M1 下载",
        "CH9102 Linux 驱动下载",
    ],
)
def test_never_merge_unrelated_tool_os_or_hardware_variants(db, download, q):
    intro = page(db, "zh_CN/guide/intro.md", "M5Burner", "# M5Burner\n\nBuild firmware.")
    assert not center_search.search(db, [download, intro], q, 3)["results"]
    assert not center_search.rank_files([download, intro], q)


def test_case_exact_titles_and_acronyms(db):
    rows = [
        page(db, "en/lab/a.md", "YOLO11", "# YOLO11\n\nEnglish"),
        page(db, "en/lab/b.md", "Yolo11", "# Yolo11\n\nAnother"),
        page(db, "en/lab/c.md", "CAN", "# CAN\n\nWiring"),
    ]
    for a in rows:
        q = a["title"]
        assert center_search.rank_files(rows, q)[0] == a
        assert (
            center_search.search(db, rows, q, 1)["results"][0]["citation"]["asset_id"] == a["asset_id"]
        )


@pytest.mark.parametrize(
    ("keyword", "role"),
    [
        ("指南", "guide"),
        ("references", "reference"),
        ("tutorial", "tutorial"),
        ("服务", "service"),
        ("サンプル", "example"),
    ],
)
def test_role_only_query(db, keyword, role):
    rows = [
        page(db, f"en/lab/{i}.md", "Setup", "# Intro\n\nStart", role=i)
        for i in ("guide", "reference", "tutorial", "service", "example")
    ]
    assert [a["role"] for a in center_search.rank_files(rows, keyword)] == [role]
    assert [a["role"] for a in center_search.search(db, rows, keyword, 5)["results"]] == [role]


def test_start_page_uses_the_matching_link_group(db):
    data = Parsed("")
    for i, name in enumerate(["Intro"] * 8 + ["Arduino", "M5Burner"], 1):
        data.passages.append(Passage(i, i, None, "开发工具 › " + name, name + " 说明。"))
    portal = page(
        db,
        "json/start_page_cn.json",
        "快速入口",
        "",
        parsed=data,
        locale="zh_CN",
        family="start",
        aliases=["Arduino", "M5Burner"],
    )
    first = center_search.search(db, [portal], "M5Burner", 1)["results"][0]
    assert first["snippet"] == "M5Burner 说明。"
    assert first["citation"] == knowledge._citation(portal, 10, 10)
    assert not center_search.search(db, [portal], "M5Burner Arduino", 1)["results"]


def test_matching_document_title_shows_its_intro_and_keeps_the_source_heading(db):
    a = page(
        db,
        "zh_CN/guide/robot.md",
        "Robot 快速上手",
        "# Robot 快速上手\n\n## 1. 功能说明\n\n这是机器人控制工具。\n\n## 2. 激活\n\n按下确认按钮。",
    )
    query = "Robot 快速上手"
    first = center_search.search(db, [a], query, 1)["results"][0]
    assert first["snippet"] == "这是机器人控制工具。"
    assert first["citation"] == knowledge._citation(a, 5, 5)
    titles.score(db, query, [first], knowledge._tokens)
    assert first["title"] == "Robot 快速上手 › 1. 功能说明"
    assert first["scores"]["title"] == 1 and first["scores"]["content"] == 0


def test_short_field_label_does_not_hide_more_useful_sibling_passage(db):
    a = page(
        db,
        "zh_CN/guide/portal9.md",
        "Portal9",
        "# Portal9\n\n## 设备注册\n\n请求接口：\n\n- URL: https://example.org/register\n\n## 下一节\n\n其他内容。",
    )
    first = center_search.search(db, [a], "Portal9 设备注册接口", 1)["results"][0]
    assert first["citation"] == knowledge._citation(a, 7, 7)
    assert first["heading"] == "设备注册"


def test_one_incidental_word_in_a_tutorial_is_weak_evidence(db):
    a = page(db, "zh_CN/arduino/board9.md", "Board9 示例", "# Board9 示例\n\n所需硬件产品为 Board9。")
    first = center_search.search(db, [a], "Board9 的产品重量是多少？", 1)["results"][0]
    assert first["review_required"] is True
    assert first["type"] == "passage"


@pytest.mark.parametrize(
    ("q", "number"),
    [
        ("Where can I get the USB driver for Windows?", 5),
        ("Linux 版本 M5Burner 软件安装包", 3),
        ("M5Burner を MacOS で入手したい", 1),
        ("Is there a download link for M5Burner for Windows 10?", 2),
        ("Please give me a link to the latest Linux CP210x driver download", 8),
    ],
)
def test_natural_download_questions(db, download, q, number):
    assert center_search.intent(q)
    result = center_search.search(db, [download], q, 5)
    assert [row["citation"]["line_start"] for row in result["results"]] == [number]


@pytest.mark.parametrize(
    "q",
    [
        "U602 用哪些 I2C 寄存器控制？",
        "U602 の I2C レジスタマップ",
        "What is the UART protocol for U602?",
        "Where are the commands in the UART communication protocol?",
        "出荷時のファームウェアに復元するには？",
        "OpenAI compatible chat completions API",
        "设备的 API 如何获得 access token？",
        "AWS IoT の使い方",
    ],
)
def test_protocol_and_service_routes(q):
    assert center_search.intent(q)


@pytest.mark.parametrize(
    "q",
    [
        "U602 的 I2C 地址",
        "U602 的 UART 引脚",
        "Which protocol does U602 support?",
        "U602 支持什么通讯协议？",
        "U602 I2C address",
        "CoreS3 电池接口",
    ],
)
def test_register_manual_does_not_steal_product_specs(q):
    assert not center_search.intent(q)


def test_protocol_selects_register_value_in_same_sku(db):
    a = page(
        db,
        "en/protocol/U602/UART.md",
        "U602 UART Protocol",
        "# U602 UART Protocol\n\nProtocol details.\n\n## Configuration\n\nWrite control register 0x4A to set brightness.\n\nUse 9600 baud by default.",
    )
    b = page(
        db,
        "en/protocol/U602-B/UART.md",
        "U602-B UART Protocol",
        "# U602-B UART Protocol\n\n## Register 0x4A\n\nControl brightness.",
    )
    found = center_search.search(
        db, [a, b], "Which UART command controls brightness on U602 at 0x4A?", 3
    )
    assert [row["citation"]["line_start"] for row in found["results"]] == [7]
    assert "0x4A" in found["results"][0]["snippet"]
    assert not center_search.search(db, [a, b], "U602 UART command at 0x9C", 3)["results"]


def test_unknown_technical_identifiers_are_not_supported_by_generic_titles(db):
    a = page(db, "en/guide/start.md", "AWS Cloud", "## Configuration\n\nConfigure an AWS device.")
    for q in [
        "Cloud configuration using XyzMissingService",
        "Cloud configuration using SpaceWizard",
        "AWS device guide for NO_SUCH_DEVICE",
        "Cloud API for QZAP",
    ]:
        assert not center_search.search(db, [a], q, 3)["results"]


def test_non_title_component_in_a_platform_guide(db):
    a = page(
        db,
        "en/arduino/start.md",
        "Arduino Quick Start",
        "# Arduino Quick Start\n\n## Board Manager\n\nAdd ESP32 with the board manager URL.",
    )
    found = center_search.search(db, [a], "How to add the ESP32 board manager URL in Arduino IDE?", 5)
    assert found["results"][0]["citation"]["asset_id"] == a["asset_id"]
    assert found["results"][0]["citation"]["line_start"] == 5
    assert not center_search.search(db, [a], "How to add ESP32S9 to the Arduino IDE?", 5)["results"]


def test_technical_codes_may_name_a_body_section_instead_of_the_device(db):
    manual = page(
        db,
        "en/protocol/U907/I2C.md",
        "U907 I2C Protocol",
        "# U907 single-channel protocol\n\n## Diagnostic commands\n\nSend CODE72 to query state.\n\nCheck the board label.",
    )
    other = page(
        db,
        "en/protocol/U908/I2C.md",
        "U908 I2C",
        "# U908\n\nCODE72 reads brightness.\n\nDo not use this page with U907.",
    )
    for assets in ([other, manual], [manual, other]):
        out = center_search.search(db, assets, "What does CODE72 do in the U907 I2C protocol?", 5)
        assert len(out["results"]) == 1
        assert "query state" in out["results"][0]["snippet"]
        assert not center_search.search(db, assets, "U907 command CODE82", 3)["results"]
    assert not center_search.search(db, [other], "U907 command CODE72", 5)["results"]
    assert not center_search.rank_files([other, manual], "U907 command CODE72")


def test_page_term_recall_and_scoped_rarity(db):
    target = page(
        db,
        "en/guide/record.md",
        "Using a portal",
        "# Portal\n\n## Log in\n\nAuthorize a private workspace.\n\n## Actions\n\nSave the calibration record.",
    )
    noise = [
        page(db, f"en/guide/p{i}.md", f"Workspace {i}", "# Workspace\n\nYour workspace.")
        for i in range(110)
    ]
    q = "How can I save the calibration record in my workspace?"
    result = center_search.search(db, [*noise, target], q, 3)
    assert "calibration record" in result["results"][0]["snippet"]
    page(db, "en/guide/hidden.md", q, "# Private\n\nDo not include this calibration record.")
    assert center_search.search(db, [target, *noise], q, 3) == result


def test_goal_in_manual_and_model_example_have_distinct_subjects(db):
    manual = page(
        db,
        "en/guide/robot/driver.md",
        "Robot driver manual",
        "# Robot driver manual\n\n## Example boards\n\nSelect Board9 for the calibration demo.",
    )
    mismatch = page(
        db,
        "en/arduino/board8/program.md",
        "Board8 programming",
        "# Board8 programming\n\nDo not use Board9 for the calibration demo.",
    )
    result = center_search.search(db, [manual, mismatch], "Board9 calibration demo", 5)
    assert len(result["results"]) == 1
    row = result["results"][0]
    assert row["citation"]["line_start"] == 5 and row["review_required"]
    assert "Board9" in row["snippet"]
    assert not center_search.search(db, [mismatch], "Board9 calibration demo", 5)["results"]
    assert not center_search.search(db, [manual], "Board9-Z calibration demo", 5)["results"]


@pytest.mark.parametrize(
    "q",
    [
        "U602 I2C 0xF2 读写",
        "K501 UART packet format",
        "Where is the REST endpoint for cloud device authentication?",
        "How do I use the AI console?",
        "M5Stack のデバイス管理画面を開く",
    ],
)
def test_instruction_topics_without_explicit_word_tutorial(q):
    assert center_search.intent(q)


@pytest.mark.parametrize(
    "q",
    [
        "Arduino 按钮初始化示例中 Panel.readState() 的参数是什么？",
        "In ESP-IDF, which argument should I pass to status.begin()?",
    ],
)
def test_explicit_native_toolchain_disambiguates_qualified_methods(q):
    assert center_search.intent(q)


@pytest.mark.parametrize(
    "q",
    [
        "Panel.readState()",
        "UIFlow2 里 Panel.readState() 与 Arduino 的示例一致吗？",
        "Micropython 里的传感器接口 probe.start() 对应哪一个 ESP-IDF 方法？",
        "Does Python support the Arduino example's status.begin() method?",
    ],
)
def test_bare_and_python_method_queries_stay_out_of_native_guides(q):
    assert not center_search.intent(q)


def test_qualified_method_passage_outranks_a_short_instruction(db):
    manual = page(
        db,
        "zh_CN/arduino/board7/button.md",
        "Board7 按钮状态",
        "# Board7 按钮状态\n\nBoard7 读取按钮状态的例程。"
        "\n\n## readState\n\n- 初始化按钮\n\n调用 Panel.readState(true) 可以捕获边沿。",
    )
    q = "Board7 Arduino 按钮状态教程中 Panel.readState() 怎么完成初始化？"
    result = center_search.search(db, [manual], q, 1)
    first = result["results"][0]
    assert first["citation"] == knowledge._citation(manual, 9, 9)
    assert "Panel.readState(true)" in first["snippet"]
    for other in ("Display.readState", "Panel.readStateFast"):
        assert not center_search.search(db, [manual], q.replace("Panel.readState", other), 1)["results"]


def test_native_code_field_requires_a_whole_identifier_on_an_authorized_page(db):
    actual = page(
        db,
        "en/arduino/board7/capture.md",
        "Board7 Capture",
        "# Board7 Capture\n\nBoard7 Capture examples for your project."
        "\n\n## Settings\n\nThe frame position controls how many rows to skip."
        "\n\n~~~cpp\nsensor.frame_position = PIXEL_CENTER;\n~~~",
    )
    other = page(
        db,
        "en/arduino/board7/fast.md",
        "Board7 Capture",
        "# Board7 Capture\n\nSet frame position using the frame_position_raw member.",
    )
    hidden = page(
        db,
        "en/arduino/board7/notes.md",
        "Board7 Capture",
        "# Board7 Capture\n\nSet frame_position = INVALID;",
        collection="internal-docs",
    )
    q = "Board7 Arduino capture example code: where do I assign frame_position?"
    assert not center_search.search(db, [other, hidden], q, 5)["results"]
    rows = center_search.search(db, [other, actual, hidden], q, 5)["results"]
    assert [r["citation"] for r in rows] == [knowledge._citation(actual, 10, 10)]
    assert rows[0]["snippet"] == "sensor.frame_position = PIXEL_CENTER;"


def test_menu_choice_uses_the_requested_task_beyond_a_repeated_article_title(db):
    manual = page(
        db,
        "zh_CN/guide/board7/audio.md",
        "Board7 语音播报播放器",
        "# Board7 语音播报播放器\n\n使用下载器为 Board7 语音播报播放器烧录固件。"
        "\n\n## 固件烧录\n\n- 1. 选择设备类型为开发版，选取固件名为录音机。"
        "\n\n- 2. 选择设备端口并烧录。",
    )
    for q, n in [
        ("给 Board7 语音播报播放器烧录固件，下载器里该选什么设备类型和固件名？", 7),
        ("Board7 语音播报播放器应该选择哪个设备端口？", 9),
        ("Board7 语音播报播放器", 3),
    ]:
        row = center_search.search(db, [manual], q, 1)["results"][0]
        assert row["citation"] == knowledge._citation(manual, n, n)
