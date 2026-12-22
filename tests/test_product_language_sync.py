"""Publish an actual fixed three-locale Git tree and exercise reader and sync boundaries."""

import hashlib
import json

import pytest
from fastapi import HTTPException

from kb import parsers, vectors, worker
from kb.app import create_app
from kb.center import LANGUAGES
from kb.client import fetch_original, query
from kb.db import transaction
from kb.originals import metadata
from kb.product_languages import _field_order, _support, rank_files, search
from ops import product_language_source as source
from ops import product_language_sync as sync
from ops import product_sync
from tests.test_center_api import tool
from tests.test_lan import HOST, session
from tests.test_mcp_write import rpc
from tests.test_product_language_source import BODY, JA, SUFFIX, _put, _snapshot
from tests.test_product_language_source import docs as docs  # noqa: PLC0414 - re-export the shared pytest fixture

PRODUCTS = "products-docs"
EN = "en/" + SUFFIX
JP = "ja/" + SUFFIX


def revision(docs, tmp_path, parents=()):
    commit = _snapshot(docs)
    folder = tmp_path / commit
    result = source.prepare(folder, docs, commit, parents)
    return folder, result["bundle_sha256"]


def publish_chinese(store, docs, folder, parents=()):
    out = folder.parent / ("zh-" + folder.name)
    product_sync.prepare(out, docs, folder.name, parents)
    report = product_sync.refresh(store, out)
    assert not report["blocked"]
    return product_sync.refresh(store, out, expected=report["preview_sha256"])


def apply(store, folder, pin):
    report = sync.refresh(store, folder, bundle_sha256=pin)
    assert not report["blocked"]
    return sync.refresh(store, folder, bundle_sha256=pin, expected=report["preview_sha256"])


def current(store):
    with store.connect() as db:
        return {
            r["path"]: dict(r)
            for r in db.execute(
                """
          SELECT d.path,d.doc_id,a.asset_id,a.revision,a.metadata FROM assets a JOIN documents d USING(doc_id)
          WHERE d.collection=? AND d.current_revision=a.revision AND d.deleted_at IS NULL""",
                (LANGUAGES,),
            )
        }


def test_publication_pins_both_catalogs_and_rechecks_revision(store, admin, docs, tmp_path):
    folder, pin = revision(docs, tmp_path)
    with pytest.raises(HTTPException) as missing:
        sync.refresh(store, folder, bundle_sha256=pin)
    assert missing.value.status_code == 409
    assert publish_chinese(store, docs, folder)["published"] == 1
    for invalid in (None, "", "a" * 64):
        with pytest.raises((HTTPException, ValueError)):
            sync.refresh(store, folder, bundle_sha256=invalid)
    plan = sync.refresh(store, folder, bundle_sha256=pin)
    assert len(plan["dependency_sha256"]) == 64 and plan["counts"] == {"added": 2}
    assert not current(store)
    assert apply(store, folder, pin)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 3}
    first = current(store)
    assert set(first) == {EN, JP}
    stable = apply(store, folder, pin)
    assert stable["published"] == 0 and stable["unchanged"] == 2 and not stable["snapshot_changed"]
    with pytest.raises(HTTPException) as stale:
        sync.refresh(store, folder, bundle_sha256=pin, expected=plan["preview_sha256"])
    assert stale.value.status_code == 409
    _put(docs, JP, JA + "\n追加されたデータです。\n")
    parents = [folder.name]
    second, newpin = revision(docs, tmp_path, parents)
    with pytest.raises(HTTPException) as different:
        sync.refresh(store, second, bundle_sha256=newpin)
    assert different.value.status_code == 409
    assert publish_chinese(store, docs, second, parents)["published"] == 0
    updated = apply(store, second, newpin)
    assert (updated["published"], updated["unchanged"]) == (1, 1)
    assert current(store)[EN] == first[EN]
    assert current(store)[JP]["revision"] == 2
    assert worker.run(store, once=True) == {"ready": 1}
    assert apply(store, second, newpin)["unchanged"] == 2


def test_product_change_during_staging_rejects_transfer(store, admin, docs, tmp_path, monkeypatch):
    folder, pin = revision(docs, tmp_path)
    publish_chinese(store, docs, folder)
    pre = sync.refresh(store, folder, bundle_sha256=pin)
    original = sync.center_sync.stage

    def changed(*args, **kwargs):
        with store.connect() as db, transaction(db):
            db.execute(
                "UPDATE snapshots SET coverage=? WHERE source=?", ("c" * 64, product_sync.SOURCES[0])
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(sync.center_sync, "stage", changed)
    with pytest.raises(HTTPException) as e:
        sync.refresh(store, folder, bundle_sha256=pin, expected=pre["preview_sha256"])
    assert e.value.status_code == 409
    assert current(store) == {}


@pytest.mark.parametrize(
    "field,update",
    [
        ("availability", "unavailable"),
        ("sha256", "d" * 64),
        ("product", "Another"),
        ("series", "Private"),
        ("sku", "Q71"),
        ("locale", "en"),
    ],
)
def test_unverified_chinese_owner_blocks_publication(store, admin, docs, tmp_path, field, update):
    folder, pin = revision(docs, tmp_path)
    publish_chinese(store, docs, folder)
    with store.connect() as db, transaction(db):
        if field in ("availability", "sha256"):
            db.execute("UPDATE assets SET " + field + "=?", (update,))
        else:
            db.execute("UPDATE assets SET metadata=json_set(metadata,?,?)", ("$." + field, update))
    with pytest.raises(HTTPException) as error:
        sync.refresh(store, folder, bundle_sha256=pin)
    assert error.value.status_code == 409
    assert not current(store)


def test_comparison_approval_follows_changed_chinese_bytes_even_if_translation_is_unchanged(
    live, store, docs, tmp_path
):
    query = "Q7 英文产品页"
    old = ask(live, q=query)["results"][0]["citation"]
    before = old["zh_reference"]
    parents = [old["source_rev"]]
    changed = BODY + "\nFull label instructions in the revised catalog.\n"
    _put(docs, "zh_CN/" + SUFFIX, changed)
    new, pin = revision(docs, tmp_path, parents)
    assert publish_chinese(store, docs, new, parents)["published"] == 1
    assert worker.run(store, once=True) == {"ready": 1}
    assert "zh_reference" not in ask(live, q=query)["results"][0]["citation"]
    preview = sync.refresh(store, new, bundle_sha256=pin)
    assert preview["counts"] == {"metadata": 2}
    assert all(c["fields"] == ["language_parent_sha256"] for c in preview["changes"])
    assert apply(store, new, pin)["published"] == 2
    assert worker.run(store, once=True) == {"ready": 2}
    fresh = ask(live, q=query)["results"][0]["citation"]
    assert fresh["sha256"] == old["sha256"] and fresh["revision"] == old["revision"] + 1
    assert fresh["zh_reference"]["revision"] == before["revision"] + 1
    assert fresh["zh_reference"]["sha256"] == hashlib.sha256(changed.encode()).hexdigest()
    history = {k: old[k] for k in ("doc_id", "asset_id", "revision")}
    assert "zh_reference" not in ask(live, read=history)["read"]["citation"]
    assert apply(store, new, pin)["unchanged"] == 2


@pytest.fixture
def live(store, docs, tmp_path, admin, monkeypatch):
    folder, pin = revision(docs, tmp_path)
    publish_chinese(store, docs, folder)
    apply(store, folder, pin)
    assert worker.run(store, once=True) == {"ready": 3}
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{PRODUCTS},{LANGUAGES}")
    with session(create_app(store)) as h:
        yield h


def ask(h, **params):
    response = h.post("/api/v1/search", json=params)
    assert response.status_code == 200, response.text
    value = response.json()
    via_mcp = tool(h, "search", **params)
    assert value["outcome"] == via_mcp["outcome"]
    assert value.get("clarification") == via_mcp.get("clarification")
    assert value.get("results") == via_mcp.get("results")
    return value


def test_localized_passages_with_exact_identity_and_no_facts(live, store):
    catalog = ask(live, mode="catalog", collections=[LANGUAGES])["catalog"]
    assert catalog["indexed"] == catalog["total"] == 2
    assert catalog["facets"]["locale"] == {"en": 1, "ja": 1}
    for q, expected in (
        ("Q7 英文产品页", EN),
        ("Q7 日文产品说明", JP),
        ("Sample One 的英文产品文档", EN),
        ("Show the English product page for Q7", EN),
        ("Q7 の日本語製品ページ", JP),
        ("Q7 日文产品页 電源", JP),
        ("Q7 产品页英文版 labelled", EN),
        ('Q7 英文产品页 "labelled input"', EN),
    ):
        result = ask(live, q=q)
        assert result["retrieval"]["reason"] == "product_languages"
        entry = result["results"][0]
        cite = entry["citation"]
        assert entry["type"] == "passage" and entry["review_required"]
        assert query.evidence(entry)["review_required"] is True
        assert query.evidence(entry)["reference_match"] == (
            "passage" if "電源" in q or "labelled" in q else "catalog"
        )
        assert cite["path"] == "static/" + expected and cite["collection"] == LANGUAGES
        assert (cite["product"], cite["sku"]) == ("Sample One", "Q7")
        assert cite["locale"] == expected.split("/")[0] and cite["review_required"]
        assert cite["source_url"].endswith(expected[:-3].replace(" ", "%20"))
    assert {r["citation"]["locale"] for r in ask(live, q="Q7 英文和日文产品页")["results"]} == {
        "en",
        "ja",
    }
    identity = current(store)[EN]
    for filters in (
        {"locale": "en", "sku": "Q7"},
        {"path": EN},
        {"path": "static/" + EN},
        {"path_in_repo": "static/" + EN},
        {"asset_id": identity["asset_id"]},
    ):
        assert ask(live, filters=filters)["results"][0]["citation"]["asset_id"] == identity["asset_id"]
    for q in ("Q7", "Sample One"):
        result = ask(live, q=q)
        assert result["results"] and all(
            r["citation"]["collection"] == PRODUCTS for r in result["results"]
        )
    with store.connect(index=True) as db:
        for row in current(store).values():
            aid = row["asset_id"]
            assert not db.execute("SELECT 1 FROM facts WHERE asset_id=?", (aid,)).fetchone()
            for table in ("language_fts", "chunks_fts", "center_fts", "portal_fts"):
                hit = db.execute(
                    f"SELECT 1 FROM {table} WHERE rowid IN (SELECT id FROM chunks WHERE asset_id=?)",
                    (aid,),
                ).fetchone()
                assert bool(hit) == (table == "language_fts")
    with store.connect() as db:
        from types import SimpleNamespace

        assert vectors.allowed_sources(db, SimpleNamespace(collections=[LANGUAGES, PRODUCTS])) == {
            PRODUCTS
        }


def test_distinct_commands_for_the_same_function_require_context_even_at_limit_one(
    store, docs, tmp_path, admin, monkeypatch
):
    extra = (
        "\n## Prepare\n\n"
        "| No | Function | command |\n"
        "| -- | -- | -- |\n"
        "| 1 | Set Offset | 0x10 |\n"
        "| 2 | Read Offset | 0x21 |\n"
        "| 3 | Query Depth | 0x30 |\n"
        "| 4 | Begin Line | 0x20 |\n"
        "\n## Execute\n\n"
        "| Command | FUNCTION |\n"
        "| -- | -- |\n"
        "| 0x11 | Set Offset |\n"
        "| 0x21 | Read Offset |\n"
        "| 0x31 | Query Depth | extra |\n"
        "| 0x22 | Begin Linear |\n"
        "\n## Appendix\n\n"
        "| Function | Result |\n"
        "| -- | -- |\n"
        "| Query Depth | 0x31 |\n"
    )
    _put(docs, EN, BODY + extra)
    folder, pin = revision(docs, tmp_path)
    publish_chinese(store, docs, folder)
    apply(store, folder, pin)
    assert worker.run(store, once=True) == {"ready": 3}
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", LANGUAGES)
    lines = [i for i, line in enumerate((BODY + extra).splitlines(), 1) if "Set Offset" in line]
    with session(create_app(store)) as client:
        for limit in (1, 5):
            result = ask(client, q='Q7 英文产品页 "Set Offset"', limit=limit)
            assert result["total"] == 2 and len(result["results"]) == min(limit, 2)
            assert result["outcome"] == "ambiguous"
            assert all(str(n) in result["clarification"] for n in lines)
            assert "candidate_products" not in result
            for row in result["results"]:
                assert row["citation"]["line_start"] in lines and row.get("table_header")
                assert row["review_required"] and row["reference_match"] == "passage"
                assert "value" not in row
        for i, heading in enumerate(("Prepare", "Execute")):
            exact = ask(client, q=f'Q7 英文产品页 "{heading}" "Set Offset"')
            assert exact["outcome"] == "found" and exact["total"] == 1
            assert exact["results"][0]["citation"]["line_start"] == lines[i]
        for name in ("Read Offset", "Query Depth", "Begin"):
            distinct = ask(client, q=f"Q7 英文产品页 {name}")
            assert distinct["total"] >= 2 and distinct["outcome"] == "found"
            assert "clarification" not in distinct


def test_localized_columns_pin_the_printed_sku_row_and_reject_ambiguous_shapes(
    store, docs, tmp_path, admin, monkeypatch
):
    extra = (
        "\n## Product Comparison\n\n"
        "| Device | Sample One | Sample One |\n"
        "| -- | -- | -- |\n"
        "| SKU | Q7 | Q7-V1 |\n"
        "| Sensor | present | absent |\n"
        "| Unknown | missing cell |\n"
        "\n## Another table\n\n"
        "| Property | Sample | Sample |\n"
        "| -- | -- | -- |\n"
        "| Ambiguous | left | right |\n"
        "\n## Incomplete tables\n\n"
        "| Property | Sample One | Sample Two |\n"
        "| -- | -- | -- |\n"
        "| Indicator | VCC |\n"
        "| Warning | 1 | 2 | 3 |\n"
        "| Separator | left \\| middle | right |\n"
        "| Duplicate | **first** | second |\n"
    )
    _put(docs, EN, BODY + extra)
    folder, pin = revision(docs, tmp_path)
    publish_chinese(store, docs, folder)
    apply(store, folder, pin)
    assert worker.run(store, once=True) == {"ready": 3}
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", LANGUAGES)
    with session(create_app(store)) as client:
        row = ask(client, q="Q7 英文产品页 Sensor")["results"][0]
        labels = query.evidence(row)
        assert labels["table_header"] == "| Device | Sample One | Sample One |"
        assert labels["table_skus"] == "| SKU | Q7 | Q7-V1 |"
        citation = labels["citation"]
        assert citation["line_start"] == citation["sku_line"] + 1 == citation["header_line"] + 3
        raw = (BODY + extra).splitlines()
        for k, pos in (
            ("snippet", "line_start"),
            ("table_header", "header_line"),
            ("table_skus", "sku_line"),
        ):
            assert row[k] == raw[citation[pos] - 1]
        assert row["review_required"] and "value" not in row
        for invalid in (
            {"table_skus": "| SKU | Q7 |"},
            {"table_skus": "| SKU | Q7 | Ｑ７ |"},
            {"table_skus": "| SKU | Q7 | |"},
            {"table_skus": None},
            {"table_header": "| Device | One | |"},
            {"table_header": "| Device | Q7 | Q7-V1"},
            {"table_notice": "verify_columns"},
            {"citation": row["citation"] | {"header_line": None}},
        ):
            with pytest.raises(query.Failure):
                query.evidence(row | invalid)
        with pytest.raises(query.Failure):
            query.evidence(row | {"citation": row["citation"] | {"sku_line": citation["line_start"]}})
        for term in ("Unknown", "Ambiguous", "Indicator", "Warning", "Separator"):
            entry = ask(client, q=f"Q7 英文产品页 {term}")["results"][0]
            assert query.evidence(entry)["table_notice"] == "verify_columns"
            assert not {"table_skus", "table_header"}.intersection(entry)
        clean = query.evidence(ask(client, q="Q7 英文产品页 Duplicate")["results"][0])
        assert clean["snippet"] == "| Duplicate | first | second |"
        assert clean["table_header"] == "| Property | Sample One | Sample Two |"


def test_translations_accept_a_short_alignment_divider_without_reinterpreting_existing_collections():
    text = (
        b"| register | len | meaning | values |\n"
        b"| :--: | :-: | :----------- | :-- |\n"
        b"| 0x40 | 3 | read status | X <br> Y <br> state |\n"
        b"\n"
        b"~~~\n"
        b"| pin | gpio |\n"
        b"| :-: | :-: |\n"
        b"| CS | 22 |\n"
        b"~~~\n"
        b"\n"
        b"| setting | value |\n"
        b"| : | :-: |\n"
        b"| CS | 33 |\n"
    )
    localized = parsers.parse({"ext": "md", "collection": LANGUAGES}, text)
    assert localized.table_headers == {3: 1}
    assert not localized.facts
    row = next(p for p in localized.passages if p.line_start == 3)
    assert row.line_end == 3 and row.snippet == "| 0x40 | 3 | read status | X / Y / state |"
    for existing in (PRODUCTS, "docs-center", "uiflow2-docs", "internal-docs"):
        parsed = parsers.parse({"ext": "md", "collection": existing}, text)
        assert not parsed.table_headers
        assert parsed.passages[0].line_end == 3


def test_conflicts_scopes_and_unknown_edition_are_not_ignored(live, key, store):
    for q in (
        "Q70 英文产品页",
        "Q7 英文产品页 Z888",
        "Q7 V99 日文产品页",
        "Q7 Pro 英文产品页",
        "Q7 英文产品页 2.6 版",
        'Q7 英文产品页 "on the input"',
        "Q7 日文产品页 labelled",
        'Q7 英文产品页 "unclosed',
    ):
        assert not ask(live, q=q)["results"], q
    assert not ask(live, q="Q7 英文产品页", filters={"locale": "ja"})["results"]
    assert not ask(live, q="Q7", collections=[LANGUAGES], filters={"product": "Unknown"})["results"]
    only = key(scopes=["search"], search_collections=[LANGUAGES])
    description = rpc(live, only)["search"]["description"]
    assert LANGUAGES in description and "filters.locale" in description
    assert "filters.product" in description and "docs-center" not in description
    inventory = rpc(live, only, "search", {"collections": [LANGUAGES], "mode": "catalog"})
    assert inventory["catalog"]["facets"]["locale"] == {"en": 1, "ja": 1}
    target = live.post("/api/v1/search", json={"q": "Q7 英文产品页"}, headers=only).json()["results"][0]
    assert "links" not in target["citation"]
    assert "zh_reference" not in target["citation"]
    assert "language_parent_sha256" not in json.dumps(target)
    zh = key(scopes=["search"], search_collections=[PRODUCTS])
    assert LANGUAGES not in rpc(live, zh)["search"]["description"]
    denied = live.post("/api/v1/search", headers=zh, json={"q": "Q7", "collections": [LANGUAGES]})
    assert denied.status_code == 403
    found = live.post("/api/v1/search", headers=zh, json={"q": "Q7 英文产品页"})
    assert LANGUAGES not in found.text


def test_compare_pinned_chinese_product_without_leaking_an_ungranted_hash(live, store, key):
    # English and Chinese use identical fixture bytes. Choose the Japanese
    # reference so the reader's own file digest cannot mask a disclosure.
    identity = current(store)[JP]
    entry = ask(live, q="Q7 日文产品页")["results"][0]
    pin = entry["citation"]["zh_reference"]
    assert entry["citation"]["sha256"] != pin["sha256"]
    assert query.evidence(entry)["citation"]["zh_reference"] == pin
    assert pin["collection"] == PRODUCTS and pin["locale"] == "zh_CN"
    assert pin["sha256"] == hashlib.sha256(BODY.encode()).hexdigest()
    assert "path" not in pin
    read = {k: pin[k] for k in ("doc_id", "asset_id", "revision")}
    assert ask(live, read=read)["read"]["citation"]["sha256"] == pin["sha256"]
    localized = {k: identity[k] for k in read}
    evidence = ask(live, read=localized)["read"]["citation"]
    assert evidence["zh_reference"] == pin
    from collections import Counter
    from types import SimpleNamespace

    from benchmarks.check_product_languages import Mismatch, _comparison

    reader = SimpleNamespace(http=live, counts=Counter())
    page = SimpleNamespace(zh_sha256=pin["sha256"], path=JP, sku="Q7")
    _comparison(reader, page, evidence)
    assert reader.counts["chinese_reference_pairs"] == 1
    assert reader.counts["chinese_paths"] == 0
    page.sku = "Q75"
    with pytest.raises(Mismatch, match="wrong_chinese_reference"):
        _comparison(reader, page, evidence)
    page.sku = "Q7"
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=1 WHERE id=?", (PRODUCTS,))
    _comparison(reader, page, evidence)
    assert reader.counts["chinese_paths"] == 1
    page.path = "ja/unit/Another.md"
    with pytest.raises(Mismatch, match="wrong_chinese_path"):
        _comparison(reader, page, evidence)
    page.zh_sha256 = "3" * 64
    with pytest.raises(Mismatch, match="missing_or_stale_chinese_reference"):
        _comparison(reader, page, evidence)
    assert reader.counts["chinese_reference_pairs"] == 2
    for changes in ({"collection": LANGUAGES}, {"line_end": 2}, {"sha256": "bad"}, {"locale": "en"}):
        with pytest.raises(query.Failure):
            fetch_original.guide_fields(evidence | {"zh_reference": pin | changes})
    only = key(
        scopes=["text.read", "files.read"],
        text_collections=[LANGUAGES],
        files_collections=[LANGUAGES],
    )
    path = "/api/v1/files/" + identity["asset_id"]
    file = live.get(path, headers=only).raise_for_status().json()
    text = rpc(live, only, "search", {"read": localized})
    for body in (file, text):
        encoded = json.dumps(body)
        assert "zh_reference" not in encoded and "language_parent_sha256" not in encoded
        assert pin["doc_id"] not in encoded and pin["sha256"] not in encoded


@pytest.mark.parametrize(
    "update",
    [
        "UPDATE assets SET sha256=lower(hex(randomblob(32)))",
        "UPDATE assets SET metadata=json_set(metadata,'$.product','Other Product')",
        "UPDATE assets SET availability='unavailable'",
        "UPDATE assets SET parse_status='pending'",
        "UPDATE documents SET deleted_at='withdrawn'",
    ],
)
def test_historical_or_changed_product_is_not_a_comparison_target(live, store, update):
    question = "Q7 日文产品页"
    original = ask(live, q=question)["results"][0]["citation"]
    parent = original["zh_reference"]["doc_id"]
    with store.connect() as db, transaction(db):
        db.execute(update + " WHERE doc_id=?", (parent,))
    citation = ask(live, q=question)["results"][0]["citation"]
    assert citation["doc_id"] == original["doc_id"]
    assert "zh_reference" not in citation


def test_language_files_paths_and_notices(live, store):
    owner = current(store)[EN]
    for request in (
        {"q": "Q7 英文产品页"},
        {"q": EN},
        {"q": "static/" + EN},
        {"filters": {"path": EN}},
        {"filters": {"locale": "en", "sku": "Q7"}},
    ):
        row = tool(live, "find_files", collections=[LANGUAGES], **request)["results"][0]
        assert row["asset_id"] == owner["asset_id"]
        assert fetch_original.guide_fields(row)["review_required"]
        raw = live.get("/api/v1/files/" + row["asset_id"] + "/original")
        assert raw.content == BODY.encode() and hashlib.sha256(raw.content).hexdigest() == row["sha256"]
    props = json.loads(owner["metadata"])
    props["original_sha256"] = "e" * 64
    with pytest.raises(HTTPException):
        metadata(LANGUAGES, "check", props)
    props["language_notices"] = ["redacted"]
    assert metadata(LANGUAGES, "check", props)
    for invalid in (["typo"], ["redacted", "redacted"], ["shared_sku"]):
        with pytest.raises(HTTPException):
            metadata(LANGUAGES, "check", props | {"language_notices": invalid})
        with pytest.raises(fetch_original.Failure):
            fetch_original.guide_fields(row | {"redacted": True, "language_notices": invalid})


def test_scoped_title_and_shared_sku_do_not_hide_independent_owners(monkeypatch):
    a = {
        "sku": "A123",
        "product": "Adapter",
        "locale": "ja",
        "title": "アダプタ",
        "path": "ja/x",
        "revision": 1,
    }
    b = a | {"product": "Adapter Plus", "title": "新アダプタ", "path": "ja/x2"}
    c = a | {"sku": "A125/A126", "product": "Cable", "title": "ケーブル", "path": "ja/c"}
    assert rank_files([a, b, c], "ケーブル 日文产品页") == [c]
    assert rank_files([a, b, c], "A126 日文产品页") == [c]
    assert rank_files([a, b, c], "A123 Adapter Plus 日文产品页") == [b]
    assert rank_files([a, b, c], "A123 Cable 日文产品页") == []
    assert rank_files([a, b, c], "Adapter V3 日文产品页") == []
    for asset in (a, b, c):
        asset["asset_id"] = asset["path"]

    def introductions(db, assets, rest, limit, *, only_first, support, prefer_row):
        assert only_first and not rest and support is None and prefer_row is None
        assert set(assets) == {a["path"], b["path"]}
        return [{"product": row["product"]} for row in assets.values()][:limit], len(assets)

    monkeypatch.setattr("kb.knowledge._passages", introductions)
    for scope, q in [([a, b, c], "A123 日文产品页"), ([a, b], ""), ([a, b], "Flash")]:
        result = search(None, scope, q, 2)
        assert len(result["results"]) == result["total"] == 2
        assert all(item["review_required"] for item in result["results"])
        assert all(item["reference_match"] == "candidate" for item in result["results"])
        assert result["outcome"] == "ambiguous" and result["candidate_products"] == [
            "Adapter",
            "Adapter Plus",
        ]


@pytest.mark.parametrize(
    ("heading", "property_name"),
    [
        ("Technical Specifications", "Max Input Current"),
        ("仕様", "温度センサー"),
    ],
)
def test_prefer_printed_specification_labels_to_repeated_words(heading, property_name):
    order = _field_order(property_name)
    field = f"| **{property_name}** | 1 |"
    direct = {"heading": heading, "snippet": field}
    descriptive = {"heading": "Other", "snippet": property_name + " " + property_name}
    other_table = {"heading": "Pin table", "snippet": field}
    prefix = {"heading": heading, "snippet": "| " + property_name + " / MIC | CLK |"}
    assert order(direct) < order(other_table) < order(descriptive)
    assert order(direct) < order(prefix)


def test_japanese_link_title_keeps_a_mixed_script_compound():
    accepts = _support("Guide3-増設部分 回路図 PDF")
    assert accepts({"heading": "回路図", "snippet": "Guide3-増設部分 回路図 PDF"}, None)
    assert not accepts({"heading": "回路図", "snippet": "Guide3-Pro 増設部分 回路図 PDF"}, None)
    assert not accepts({"heading": "回路図", "snippet": "Guide3.2 増設部分 回路図 PDF"}, None)
