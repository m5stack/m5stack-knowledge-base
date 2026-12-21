"""Synthetic tutorial snippets, local SQLite and no service credentials."""

import sqlite3
from contextlib import closing

import pytest

from kb import center_search, knowledge, titles
from kb.parsers import MAX_SNIPPET, Parsed, Passage
from tests.test_center_search import page


@pytest.fixture()
def db():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


def lookup(db, assets, question):
    return center_search.search(db, assets, question, 5)["results"]


@pytest.mark.parametrize(
    "question",
    [
        "How can I update the firmware on Board9?",
        "How to compute the UART frame checksum for U755?",
        "Board9 のファームウェア更新手順",
        "Board9 の要求フレームの書式は？",
        "K461 通过 ESP-NOW 读取状态时怎么发送？",
        "进入 USB 编程模式后怎么配置网络",
        "How do I connect an Arduino sketch to the cloud?",
    ],
)
def test_tutorial_actions(question):
    assert center_search.intent(question)


@pytest.mark.parametrize(
    "question",
    [
        "How much flash storage does Board9 support?",
        "Does this display support SPI read?",
        "How many GPIO pins does Board9 expose?",
        "Board9 的串口支持多高的输入电压？",
        "Board9 の UART ピン配置は？",
        "Panel.render()",
        "UIFlow2 Panel.render() 示例",
    ],
)
def test_hardware_and_python_references_keep_their_routes(question):
    assert not center_search.intent(question)


def test_product_words_do_not_create_a_second_accessory(db):
    source = page(
        db,
        "en/protocol/U911/I2C.md",
        "Unit Compass",
        "# Controls\n\nSet the RGB lamp.",
        related_products=["Unit Compass"],
    )
    lamp = page(
        db,
        "en/protocol/U912/I2C.md",
        "Unit RGB Lamp",
        "# Light\n\nSet the RGB lamp.",
        related_products=["Unit RGB Lamp"],
    )
    q = "How do I set the RGB lamp of the Unit Compass?"
    assert [r["citation"]["asset_id"] for r in lookup(db, [source, lamp], q)] == [source["asset_id"]]
    assert not lookup(db, [lamp], q.replace("Unit Compass", "U911"))


def test_letter_variant_is_checked_before_article_removal(db):
    base = page(db, "en/guide/board7/start.md", "Board7", "# Start\n\nUpdate now.")
    suffix = page(db, "en/guide/board7-a/start.md", "Board7-A", "# Start\n\nUpdate now.")
    for model, target in [("Board7", base), ("Board7-A", suffix)]:
        rows = lookup(db, [suffix, base], f"Update {model} firmware")
        assert [r["citation"]["asset_id"] for r in rows] == [target["asset_id"]]
    assert not lookup(db, [base, suffix], "Board7-XY firmware update")


def test_first_generation_route_and_explicit_successor_are_disjoint(db):
    old = page(db, "en/uiflow/blockly/graph.md", "Graph", "# Editor\n\nInsert a graph.")
    new = page(db, "en/uiflow2/blockly/graph.md", "Graph", "# Editor\n\nInsert a graph.")
    for version, target in [("UIFlow 1.0", old), ("UIFlow2", new)]:
        rows = lookup(db, [new, old], f"Insert a graph in {version}")
        assert [r["citation"]["asset_id"] for r in rows] == [target["asset_id"]]
    assert not lookup(db, [new, old], "Insert a graph in UIFlow 3.0")
    assert not lookup(db, [new, old], "Insert a graph in UIFlow 2.1")


def test_minor_version_is_not_two_independent_words(db):
    first = page(
        db, "en/guide/scope/scope_v1.0.md", "Scope v1.0", "# Start\n\nStep 2. Upload your project."
    )
    second = page(
        db, "en/guide/scope/scope_v1.1.md", "Scope v1.1", "# Start\n\nStep 2. Upload your project."
    )
    for version, doc in [("v1.0", first), ("v1.1", second)]:
        q = f"Scope {version} upload"
        assert center_search.rank_files([first, second], q) == [doc]
        (row,) = lookup(db, [first, second], q)
        assert row["citation"]["asset_id"] == doc["asset_id"]
    assert not lookup(db, [first, second], "Scope v1.2 upload")


@pytest.mark.parametrize(
    "extra",
    [
        "using a service called Andromeda",
        "with the ZXT plugin",
        "using the Polaris CLI",
        "for the FLD extension",
        "via /v3/catalog/restore",
        "using the restore_unsupported option",
        "in 17.2.9",
    ],
)
def test_absent_route_version_or_tool_is_not_explained_by_shared_words(db, extra):
    doc = page(
        db,
        "en/guide/board7/restore.md",
        "Board7 restore",
        "# Restore\n\nRestore with the tool via /v3/catalog/restore_all in 17.2.8.",
    )
    assert not lookup(db, [doc], "How to restore Board7 " + extra)


def test_topic_title_order_and_locale_are_distinct(db):
    pages = [
        page(db, f"{lang}/lab/{path}.md", title, "# API\n\nRequest parameter details.")
        for lang in ("zh_CN", "en")
        for path, title in (("ab", "Audio-to-Words API"), ("ba", "Words-to-Audio API"))
    ]
    for lang, q, target in [
        ("en", "Audio to Words parameters", pages[2]),
        ("en", "Words-to-Audio parameters", pages[3]),
        ("zh_CN", "Audio-to-Words 有哪些参数？", pages[0]),
    ]:
        first = lookup(db, pages[::-1], q)[0]
        assert first["locale"] == lang and first["citation"]["asset_id"] == target["asset_id"]


def test_visible_command_follows_its_intro_in_the_same_section(db):
    setup = page(
        db,
        "en/guide/tool7.md",
        "Tool7",
        "# Tool7\n\n## Compilation\n\nExecute this build command:\n\n~~~sh\nexample --build\n~~~"
        "\n\n## Unrelated\n\nOther build commands.\n",
    )
    q = "Tool7 compilation build command"
    row = lookup(db, [setup], q)[0]
    assert row["citation"] == knowledge._citation(setup, 5, 8)
    assert row["snippet"] == "Execute this build command:\n\n\nexample --build"
    assert "scores" not in row
    titles.score(db, q, [row], knowledge._tokens)
    assert set(row["scores"]) == {"title", "content"}
    assert row["title_source"]["section_line"] == 3


@pytest.mark.parametrize("boundary", ["<!-- hidden -->", "![diagram](secret.png)", "## A new task"])
def test_hidden_content_and_other_sections_cannot_extend_an_instruction(db, boundary):
    text = "# Topic\n\n## Setup\n\nRun this setup command:\n" + boundary + "\n~~~sh\nforeign-call\n~~~"
    doc = page(db, "en/guide/widget.md", "Widget", text)
    row = lookup(db, [doc], "Widget setup command")[0]
    assert row["citation"] == knowledge._citation(doc, 5, 5)
    assert row["snippet"] == "Run this setup command:"


def test_table_parameter_rows_stop_at_block_boundary(db):
    doc = page(
        db,
        "en/guide/cloud.md",
        "Cloud",
        "# Service\n\n## Quota\n\nRequest parameters:\n\n| Field | Example |\n| --- | --- |\n"
        "| first | Alpha |\n| second | Beta |\n\n| Next | Something |\n| --- | --- |\n| third | Gamma |",
    )
    row = lookup(db, [doc], "Cloud quota request parameters")[0]
    assert "Alpha" in row["snippet"] and "Beta" in row["snippet"]
    assert "Gamma" not in row["snippet"] and len(row["snippet"]) <= MAX_SNIPPET
    assert row["citation"]["line_end"] == 10


def test_faq_answer_belongs_to_the_same_question(db):
    doc = page(
        db,
        "en/guide/agent.md",
        "Agent",
        "# Issues\n\n## Error: invalid frame\n\n### Cause\n\nA loose cable.\n\n### Solution\n\nReconnect the cable."
        "\n\n## Error: invalid profile\n\n### Details\n\nTry another profile."
        "\n\n## Error: invalid format\n\n### Solution\n\nChange the encoding.",
    )
    one = lookup(db, [doc], "Invalid frame error")[0]
    assert one["citation"] == knowledge._citation(doc, 11, 11)
    assert one["snippet"] == "Reconnect the cable."
    assert "encoding" not in lookup(db, [doc], "Invalid profile error")[0]["snippet"]


def test_download_architecture_alias_must_describe_the_same_name(db):
    data = Parsed("")
    for i, name in enumerate(["Tools Win10 x64", "Tools Linux ARM"], 1):
        data.passages.append(Passage(i, i, None, name, name))
    docs = page(
        db,
        "json/download.json",
        "Catalog",
        "",
        parsed=data,
        family="download",
        locale="multi",
        aliases=["Tools Win10 x64", "Tools Linux ARM"],
    )
    for arch in ("x86_64", "amd64"):
        q = f"Please point me to the Tools Windows 10 {arch} download URL"
        assert lookup(db, [docs], q)[0]["citation"] == knowledge._citation(docs, 1, 1)
        assert center_search.rank_files([docs], q) == [docs]
        assert not lookup(db, [docs], q.replace("Windows 10", "Linux"))


def test_guide_snapshot_keeps_the_callers_transaction(db):
    doc = page(db, "en/lab/robot.md", "Robot", "# Robot\n\nUpload gestures.")
    for own in (True, False):
        if not own:
            db.execute("BEGIN")
        assert lookup(db, [doc], "Robot upload")
        assert db.in_transaction is not own
        if not own:
            db.rollback()


def test_dependency_in_chapter_survives_an_unrelated_article_with_tool_in_title(db):
    manual = page(
        db,
        "ja/guide/camera8/use.md",
        "Camera8",
        "# Setup\n\n## Arduino での MotionDetector の設定\n\n光量を指定します。",
        related_products=["Camera8"],
    )
    unrelated = page(
        db,
        "ja/arduino/camera8/intro.md",
        "Camera8 Arduino",
        "# Setup\n\nInstall the driver.",
        related_products=["Camera8"],
    )
    wrong = page(
        db,
        "ja/guide/camera9/use.md",
        "Camera9",
        "# Setup\n\n## MotionDetector\n\nUse the Arduino example.",
        related_products=["Camera9"],
    )
    q = "Camera8 で Arduino の MotionDetector を設定する方法"
    assert not lookup(db, [unrelated, wrong], q)
    (row,) = lookup(db, [unrelated, manual, wrong], q)
    assert row["citation"]["asset_id"] == manual["asset_id"]
    assert row["review_required"]
    assert manual not in center_search.rank_files([manual, wrong, unrelated], q)


def test_literal_survives_generic_articles_outside_initial_passage_budget(db):
    docs = [
        page(
            db,
            f"en/arduino/board7/doc{i}.md",
            "Frame position",
            "# Frame position\n\nFrame position raw setting.\n\nFrame position initial setting.",
        )
        for i in range(45)
    ]
    target = page(
        db, "en/arduino/board7/zz.md", "Control", "# Control\n\nSet sensor.frame_position = 1."
    )
    q = "Board7 Arduino frame_position setup"
    assert not lookup(db, docs, q)
    (row,) = lookup(db, docs + [target], q)
    assert row["citation"] == knowledge._citation(target, 3, 3)


def test_exact_multiword_service_outweighs_incidental_japanese_bigrams(db):
    cloud = page(db, "ja/uiflow/cloud.md", "Orchid Cloud", "# Orchid Cloud\n\nCreate a new device.")
    stray = page(
        db, "ja/uiflow/misc.md", "機能設定", "# プロジェクトに接続\n\nブロックのライブラリを追加する。"
    )
    q = "UiFlow1 で Orchid Cloud に接続するためのブロックを知りたい"
    assert lookup(db, [stray, cloud], q)[0]["citation"]["asset_id"] == cloud["asset_id"]


def test_plus_and_dash_editions_are_distinct(db):
    old = page(db, "en/guide/orchid.md", "Orchid", "# Orchard\n\nAdd a map.")
    new = page(db, "en/guide/orchid+.md", "Orchid+", "# Orchard\n\nAdd a map.")
    special = page(
        db,
        "en/guide/orchid-se.md",
        "Orchid-SE",
        "# Orchard\n\nAdd a map.",
        related_products=["Orchid-SE"],
    )
    for name, edition in [("Orchid+", new), ("Orchid‑SE", special)]:
        result = lookup(db, [old, new, special], name + " add a map")
        assert [r["citation"]["asset_id"] for r in result] == [edition["asset_id"]]


@pytest.mark.parametrize("end", ["4. Another action", "1. Restart", "## Another action"])
def test_step_sequences_stop_at_numbering_and_section_boundaries(db, end):
    doc = page(
        db,
        "en/lab/robot.md",
        "Robot",
        "# Motion\n\n1. Add a gesture.\n\n2. Start the preview.\n\n" + end,
    )
    row = lookup(db, [doc], "Robot gesture steps")[0]
    assert row["citation"] == knowledge._citation(doc, 3, 5)
    assert row["snippet"] == "1. Add a gesture.\n\n2. Start the preview."
    assert lookup(db, [doc], "Robot gesture")[0]["citation"] == knowledge._citation(doc, 3, 3)


def test_rest_fields_are_bounded_by_the_next_endpoint(db):
    doc = page(
        db,
        "en/lab/robot.md",
        "Robot",
        "# Endpoints\n\n- URL: /gripper\n\n- Method: POST\n\n- URL: /camera\n\n- Method: GET",
    )
    row = lookup(db, [doc], "Robot gripper endpoint")[0]
    assert row["citation"] == knowledge._citation(doc, 3, 5)
    assert "/camera" not in row["snippet"]


def test_specific_client_command_over_intro(db):
    doc = page(
        db,
        "en/lab/robot.md",
        "Robot",
        "# Reports\n\nThis command obtains a list of all available reports using curl."
        "\n\n## Curl\n\n~~~sh\ncurl https://example.org/reports\n~~~",
    )
    row = lookup(db, [doc], "Which curl command lists available reports?")[0]
    assert row["citation"] == knowledge._citation(doc, 8, 8)


def test_requested_width_and_cpu_family_are_separate_constraints(db):
    names = ["Toolkit Windows x64", "Toolkit Windows ARM64", "Toolkit macOS M1 Silicon"]
    data = Parsed("")
    for i, name in enumerate(names, 1):
        data.passages.append(Passage(i, i, None, name, name))
    catalog = page(
        db,
        "json/download.json",
        "Catalog",
        "",
        parsed=data,
        family="download",
        locale="multi",
        aliases=names,
    )
    for spec, lines in [
        ("Windows 64-bit", [1, 2]),
        ("Windows AMD64", [1]),
        ("Windows ARM64", [2]),
        ("Mac OS X Apple Silicon", [3]),
        ("Windows x86", []),
        ("macOS AMD64", []),
    ]:
        q = "Toolkit download for " + spec
        rows = lookup(db, [catalog], q)
        assert [r["citation"]["line_start"] for r in rows] == lines
        assert bool(center_search.rank_files([catalog], q)) == bool(lines)


def test_protocol_section_applies_only_to_its_descendants(db):
    doc = page(
        db,
        "en/lab/robot.md",
        "Robot",
        "# Robot\n\n## MQTT\n\n### Authentication\n\n#### Credentials\n\nUse the session key."
        "\n\n## HTTP\n\n### Credentials\n\nUse the session key or a permanent password.",
    )
    q = "Robot MQTT credentials session key"
    row = lookup(db, [doc], q)[0]
    assert row["citation"] == knowledge._citation(doc, 9, 9)
    titles.score(db, q, [row], knowledge._tokens)
    assert row["title_source"]["section"] == "MQTT › Authentication › Credentials"
    second = lookup(db, [doc], "Robot HTTP credentials session key")[0]
    assert second["citation"] == knowledge._citation(doc, 15, 15)


def test_ancestor_cannot_lend_another_register_its_address(db):
    doc = page(
        db,
        "en/lab/robot.md",
        "Robot",
        "# Robot\n\n## Register 0x20\n\n### Values\n\nRead brightness at 0x25.",
    )
    rows = lookup(db, [doc], "Robot 0x20 brightness")
    assert all("0x25" not in r["snippet"] for r in rows)


def test_named_software_manual_only_quotes_its_exact_platform_declaration(db):
    owner = page(
        db,
        "en/guide/station.md",
        "Studio Station",
        "# Overview\n\nConnect a display.",
        related_products=["Studio Station"],
    )
    manual = page(
        db,
        "en/stackflow/models/noise.md",
        "Noise Filter",
        "# Noise Filter\n\n#### Supported Platforms: Studio Station\n\n### Installation\n\nInstructions.",
    )
    wrong = page(
        db,
        "en/stackflow/models/noise2.md",
        "Noise Filter",
        "# Noise Filter\n\n#### Supported Platforms: Studio Station Pro\n\n### Installation\n\nInstructions.",
    )
    q = "Install the Noise Filter on Studio Station with StackFlow"
    (row,) = lookup(db, [owner, manual, wrong], q)
    assert row["citation"] == knowledge._citation(manual, 3, 3)
    assert row["review_required"] and "Instructions" not in row["snippet"]
    assert not lookup(db, [owner, wrong], q)
    assert not lookup(db, [owner, manual], q.replace("Install", "Calibrate"))
    assert not lookup(db, [owner, manual], q + " using the MissingPlugin")
