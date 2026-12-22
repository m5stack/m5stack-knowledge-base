"""Title anchors and split lexical evidence are derived from the approved revision."""

import sqlite3
from contextlib import closing

import pytest

from kb import knowledge, titles
from kb.originals import metadata


def page(**changes):
    return dict(
        {
            "asset_id": "s1",
            "doc_id": "d1",
            "revision": 4,
            "path": "group/Guide.md",
            "collection": "products-docs",
        },
        **changes,
    )


DOC = """<!--
# hidden heading
-->
~~~
# not a title
~~~
# **Board Seven** <!-- editor only -->
## Device
### 规格参数
| 规格 | 参数 |
| --- | --- |
| 产品重量 | 7.1g |
| 毛重 | 12.2g |
## Details
This is prose, never a title.
"""


def test_no_values_body_paths_fences_or_comments_in_title_inputs():
    asset = page()
    anchors = list(titles.derive(asset, knowledge.parse(asset, DOC.encode())))
    assert [r.label for r in anchors] == [
        "Board Seven",
        "Board Seven",
        "Device",
        "规格参数",
        "Details",
        "产品重量",
        "毛重",
    ]
    assert anchors[0].line == 7 and anchors[3].breadcrumb == "Device › 规格参数"
    assert anchors[4].breadcrumb == "Details" and anchors[-1].line == 13
    assert len({titles.hash_label(t.label) for t in anchors}) == 6
    assert metadata("products-docs", "x", {"title": "产品甲", "path": "x.md"})["title"] == "产品甲"


@pytest.mark.parametrize(
    "data,options,expected",
    [
        (DOC, {"title": "[Named](https://example.org/) **Guide**"}, "Named Guide"),
        (DOC, {"product": "Model 1"}, "Board Seven"),
        ("# [Overview](https://example.org)\nbody", {}, "Overview"),
        ("Manual text", {"product": "Example U"}, "Example U"),
        ("# heading in plain text", {"path": "notes.txt", "subject": "Sensor"}, "Sensor"),
        ("## Chapter\nSome text", {"sku": "U099"}, "U099"),
        ("A secret first sentence", {}, "Guide"),
    ],
)
def test_title_precedence(data, options, expected):
    asset = page(**options)
    assert titles.document(asset, knowledge.parse(asset, data.encode())).label == expected


def test_method_lookup_prioritizes_declaration_without_repeating_heading_in_body():
    asset = page(collection="uiflow2-docs", product="UIFlow2", subject="Probe")
    text = b"# Probe\n## API\n### Probe.sample()\n\nprint(Probe.sample(), Probe.sample())\n"
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        knowledge.publish(db, asset, knowledge.parse(asset, text))
        for q in ("UIFlow2 Probe.sample", "Probe.sample()"):
            result = knowledge.query(db, [asset], {"q": q, "limit": 1}, "search")
            assert result["total"] == 2
            (row,) = result["results"]
            assert row["citation"]["line_start"] == 3
            assert row["scores"]["bm25_content"] == 0
        example = knowledge.query(db, [asset], {"q": "UIFlow2 Probe.sample print"}, "search")
        assert example["results"][0]["citation"]["line_start"] == 5


def test_republish_drops_old_anchors_and_fields_are_scored_separately():
    asset = page(product="Board Seven")
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        assert titles.valid(db, ["s1"])
        rows = knowledge.query(db, [asset], {"q": "Board Seven 产品重量"}, "facts")["results"]
        titles.score(db, "产品重量", rows, knowledge._tokens)
        row = rows[0]
        assert row["scores"] == {"title": 1.0, "content": 0.0}
        assert row["title"] == "Board Seven › Device › 规格参数 › 产品重量"
        assert row["title_source"]["section_line"] == 9
        assert row["citation"]["line_start"] == 12
        rows, _ = knowledge._passages(db, {"s1": asset}, "Details prose", 10)
        both = next(r for r in rows if "never a title" in r["snippet"])
        fields = both["scores"]
        assert fields["bm25_content"] > 0 and fields["bm25_title"] > 0
        assert sum(fields.values()) == pytest.approx(both["score"], abs=1.1e-6)
        titles.score(db, "prose", rows, knowledge._tokens)
        assert both["scores"]["content"] == 1 and both["scores"]["title"] == 0
        knowledge.publish(db, asset, knowledge.parse(asset, b"# New\ntext"))
        assert {r[0] for r in db.execute("SELECT label FROM titles")} == {"New"}
        db.execute("UPDATE titles SET label='incorrect'")
        assert not titles.valid(db, ["s1"])


@pytest.mark.parametrize(
    "text",
    ["https://example.invalid/a", "token=example", "abc@demo.test", "password: hidden", "Bearer xyz"],
)
def test_sensitive_title_not_exported(text):
    assert not titles.public_text(text)


@pytest.mark.parametrize("sealed", [True, False])
def test_subset_validation_only_visits_requested_assets(sealed):
    with closing(sqlite3.connect(":memory:")) as db:
        knowledge.init_index(db)
        for sid in ("s1", "excluded", "s3"):
            asset = page(asset_id=sid)
            knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))

        # Observe actual SQLite row visits, independently of query text or timing.
        seen = set()

        def visited(table, sid):
            seen.add((table, sid))
            return True

        db.create_function("visited", 2, visited)
        tables = ("extracted", "titles", "table_headers", "title_seals")
        for table in tables:
            db.execute(
                f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} "
                f"WHERE visited('{table}', asset_id)"
            )
        db.execute("PRAGMA query_only=ON")
        assert titles.valid(db, [], sealed=sealed)
        assert not seen
        requested = ["s1", "s3", "s1"]
        assert titles.valid(db, iter(requested), sealed=sealed)
        read = tables if sealed else tables[:2]
        assert seen == {(table, sid) for table in read for sid in requested}
        assert not titles.valid(db, requested, exact=True, sealed=sealed)
        assert titles.valid(db, [*requested, "excluded"], exact=True, sealed=sealed)


@pytest.mark.parametrize(
    "orphan",
    [
        "INSERT INTO table_headers VALUES('other', 2, 1)",
        "INSERT INTO title_seals VALUES('other', 'bad')",
    ],
)
def test_only_exact_sealed_validation_rejects_unrelated_header_or_seal(orphan):
    with closing(sqlite3.connect(":memory:")) as db:
        knowledge.init_index(db)
        asset = page()
        knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        db.execute(orphan)
        assert titles.valid(db, ["s1"])
        assert titles.valid(db, ["s1"], exact=True, sealed=False)
        assert not titles.valid(db, ["s1"], exact=True)


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM extracted WHERE asset_id='s1'",
        "UPDATE extracted SET text='short' WHERE asset_id='s1'",
        "DELETE FROM titles WHERE asset_id='s1' AND kind='document'",
        "UPDATE titles SET text_hash='bad' WHERE asset_id='s1'",
    ],
)
def test_unsealed_subset_still_requires_valid_titles_and_line_bounds(damage):
    with closing(sqlite3.connect(":memory:")) as db:
        knowledge.init_index(db)
        for sid in ("s1", "s2"):
            asset = page(asset_id=sid)
            knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        db.execute(damage)
        for sealed in (True, False):
            assert titles.valid(db, ["s2"], sealed=sealed)
            assert not titles.valid(db, ["s1", "s2"], sealed=sealed)
            assert not titles.valid(db, ["s2", "missing"], sealed=sealed)


@pytest.mark.parametrize(
    "corruption",
    [
        "DELETE FROM titles WHERE kind='field'",
        "DELETE FROM titles WHERE kind='section' AND line=9",
        "DELETE FROM title_seals",
        "UPDATE table_headers SET header_line=1",
        "UPDATE titles SET breadcrumb='unexpected' WHERE kind='section'",
    ],
)
def test_a_plausible_but_incomplete_title_catalog_is_not_a_rollback_candidate(corruption):
    with closing(sqlite3.connect(":memory:")) as db:
        knowledge.init_index(db)
        asset = page()
        knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        assert titles.valid(db, ["s1"], exact=True)
        db.execute(corruption)
        assert not titles.valid(db, ["s1"], exact=True)
        assert not titles.valid(db, ["s1"])
        assert titles.valid(db, ["s1"], sealed=False)


def test_table_fields_count_only_in_title_bm25_and_coverage():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        asset = page()
        knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        for q, channel, unused in [("产品重量", "title", "content"), ("7.1g", "content", "title")]:
            rows, _ = knowledge._passages(db, {"s1": asset}, q, 8)
            titles.score(db, q, rows, knowledge._tokens)
            hit = rows[0]
            assert hit["title_source"]["field"] == "产品重量"
            assert hit["scores"][channel] == 1 and hit["scores"][unused] == 0
            assert hit["scores"]["bm25_" + channel] == hit["score"] > 0
            assert hit["scores"]["bm25_" + unused] == 0


@pytest.mark.parametrize(
    "text",
    [
        "请求参数为" + "kb_" + "A" * 48,
        "使用" + "sk-" + "B" * 24,
        "请读https://example.invalid",
        "Authorization：mock",
        "令牌为测试",
        "ｓｋ－" + "D" * 21,
        "a\u200bb",
        "\x80",
    ],
)
def test_sensitive_text_adjacent_to_cjk_is_kept_local(text):
    assert not titles.public_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "M5.begin() and time.localtime()",
        "K128 SHT40 accuracy ±1.8% RH at 25 °C",
        "100% duty cycle at 2 kHz",
        "ESP32 GPIO output 0/1",
        "U153 的 I2C 时序图",
        "UIFlow2 M5Label 怎么改文字？",
        "Unit %E6%B8%A9%E5%BA%A6",
    ],
)
def test_technical_titles_remain_available(text):
    assert titles.public_text(text)


@pytest.mark.parametrize(
    "text",
    ["token%25253Ddemo", "ABC%00DEF", "invalid%80", "测试%EF%BD%93%EF%BD%8B-" + "Z" * 20],
)
def test_malformed_or_repeatedly_escaped_input_stays_local(text):
    assert not titles.public_text(text)


def test_heading_and_paragraph_share_one_citation_but_no_heading_body_terms():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        asset = page()
        knowledge.init_index(db)
        knowledge.publish(db, asset, knowledge.parse(asset, DOC.encode()))
        rows, _ = knowledge._passages(db, {"s1": asset}, "Details", 8)
        titles.score(db, "Details", rows, knowledge._tokens)
        both = rows[0]
        assert both["snippet"].startswith("## Details\nThis")
        assert both["scores"]["title"] == 1
        assert both["scores"]["content"] == both["scores"]["bm25_content"] == 0
        assert both["scores"]["bm25_title"] == both["score"] > 0
        assert titles.body("# in code\nexample", False) == "# in code\nexample"
        assert titles.body("#{x}", True) == "#{x}"
