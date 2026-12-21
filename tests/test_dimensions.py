"""The part, cited line, role and both byte identities must agree before using a drawing."""

import re
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from kb import dimensions as dim
from kb.client.fetch_original import Failure, dimension_fields, file_results
from kb.client.query import evidence
from tests import test_media_sync as sync


def test_pinned_drawings_and_subjects():
    data = Path(dim.__file__).with_name("dimension_reviews.tsv").read_bytes()
    assert (
        sha256(data).hexdigest() == "4729a2f65f888a17397d27837d7334faf70dca9079a78f2d94964c4e426c8034"
    )
    assert len(dim._PAGES) == 42
    reviews = list(dim._BINDINGS.values())
    assert Counter(r.scope for r in reviews) == {
        "numeric_conflict": 30,
        "component_only": 28,
        "scope_conflict": 6,
        "measurement_endpoints": 20,
    }
    for item in reviews:
        row = {
            "source": "product-media",
            "role": "dimension",
            "sku": item.sku,
            "collection": item.collection,
            "sha256": item.sha256,
            "evidence_sha256": item.page_sha256,
            "evidence_line": item.line,
            "evidence_path": item.page,
            "availability": "available",
            "media": {"role": "dimension", "link_sha256": item.link_sha256},
        }
        assert dim.binding(row) is item
        for change in (
            {"source": "other"},
            {"sku": "Other"},
            {"collection": "schematics"},
            {"evidence_path": "x.md"},
            {"evidence_line": item.line + 100},
            {"role": "diagram"},
            {"sha256": "a" * 64},
            {"evidence_sha256": "b" * 64},
            {"evidence_collection": "product-protocols"},
            {"media": row["media"] | {"link_sha256": "c" * 64}},
            {"availability": "reference_only"},
            {"distribution_notice": "source_only"},
        ):
            assert dim.binding(row | change) is None


@pytest.mark.parametrize(
    ("q", "tag"),
    [
        ("A173 挂墙底座尺寸图", "wall"),
        ("A173 底座尺寸图", "base"),
        ("A173 积木底座尺寸图", "brick"),
        ("A173 乐高底座尺寸图", "brick"),
        ("K016-H2 主机产品尺寸", "host"),
        ("U182 本体尺寸图", "body"),
        ("K016-H2 主机厚度", "host"),
        ("K016-H2 主机尺寸图", "host"),
        ("U182 电机尺寸图", "motor"),
        ("U188-Lite 直角支架尺寸图", "bracket"),
        ("U139 控制器PDF尺寸图", "controller"),
        ("U140 控制板尺寸图 PDF", "controller"),
        ("K016-H 表带夹座尺寸图", "clip"),
        ("A145-V033 主控模组尺寸图", "module"),
        ("Unit RollerCAN 圆盘部件尺寸图", "disc"),
        ("K016-H2 BRICK 积木适配件尺寸图", "brick"),
        ("U188 本体尺寸图", "body"),
        ("U188 转盘尺寸图", None),
        ("U188-Lite2 电机尺寸图", None),
        ("其他型号 直角支架尺寸图", None),
        ("U139 继电器尺寸图", "relay"),
    ],
)
def test_specific_drawing_has_both_an_owner_and_a_part(q, tag):
    target = dim.file_part(q)
    assert (target.lastgroup if target else None) == tag


@pytest.fixture
def paired(store, client, tmp_path, monkeypatch):
    spec = "# Point\n## 规格参数\n| 规格 | 参数 |\n|---|---|\n| 产品尺寸 | 58 x 24 x 10mm |\n"
    page = spec + "## 尺寸图\n![尺寸图](wall.png)\n![尺寸图](host.png)\n"
    folder = sync.bundle(tmp_path, monkeypatch, page, page)
    sync.sync_products(store, folder)
    sync.pack(folder, {"wall.png": sync.png(), "host.png": sync.png(2)})
    sync.apply(store, folder)
    items = sorted(
        (r for r in sync.current(store, "product-images") if r["sku"] == "T1"),
        key=lambda r: r["evidence_line"],
    )
    assert len(items) == 2
    entries = []
    for raw, part, line, scope, note in zip(
        items,
        ("wall", "host"),
        (7, 8),
        ("numeric_conflict", "component_only"),
        ("规格长 58 mm，图中长 56 mm。", "主机不含底座。"),
        strict=True,
    ):
        key = ("T1", raw["evidence_path"], raw["evidence_sha256"])
        ref = (*key, line, raw["media"]["link_sha256"], raw["collection"], raw["sha256"])
        item = dim.Review(*ref, 5, scope, part, note)
        entries.append(item)
        monkeypatch.setitem(dim._BINDINGS, ref, item)
        assert dim.binding(raw) is item
    monkeypatch.setitem(dim._PAGES, key, entries)
    return items


def _search(client, auth, **body):
    return client.post(sync.URL + "/search", headers=auth, json=body).raise_for_status().json()


def test_dimension_drawings_follow_permissions_and_current_bytes(paired, client, key, store):
    wall, host = paired
    policy = {"search_collections": ["products-docs"], "text_collections": ["products-docs"]}
    reader = key(
        scopes=["search", "text.read", "files.read"], files_collections=["product-images"], **policy
    )
    result = _search(client, reader, q="T1 产品尺寸")
    assert result["outcome"] == "conflict"
    row = evidence(result["results"][0])
    assert row["review_required"] and row["value"].startswith("58")
    cite = row["citation"]
    assert cite["dimension_scope"] == "numeric_conflict" and "56 mm" in cite["dimension_note"]
    pin = cite["dimension_drawing"]
    assert pin["line"] == 7 and pin["asset_id"] == wall["asset_id"]
    detail = (
        client.get(sync.URL + "/files/" + pin["asset_id"], headers=reader).raise_for_status().json()
    )
    returned = file_results({"outcome": "found", "total": 1, "results": [detail]})["results"][0]
    assert returned["dimension_note"] == cite["dimension_note"] and returned["shared_dimension_bytes"]
    assert detail["source_citation"]["line_start"] == 7
    sibling = _search(client, reader, q="U1 产品尺寸")["results"][0]["citation"]
    assert "dimension_scope" not in sibling
    for change in (
        {"line": True},
        {"size_bytes": 0},
        {"asset_id": "../x"},
        {"sha256": "a" * 63},
        {"collection": "design-sources"},
        {"links": {}},
        {"source_rev": "tag"},
    ):
        with pytest.raises(Failure):
            dimension_fields(cite | {"dimension_drawing": pin | change}, citation=True)
    for change in (
        {"dimension_scope": "unknown"},
        {"dimension_note": "\nraw"},
        {"role": "manual"},
        {"availability": "unavailable"},
    ):
        with pytest.raises(Failure):
            dimension_fields(detail | change)
    passage = _search(client, reader, q="T1 主机尺寸是多少？")["results"][0]
    assert passage["type"] == "passage" and passage["review_required"] and "value" not in passage
    assert passage["citation"]["dimension_drawing"]["asset_id"] == host["asset_id"]
    assert passage["citation"]["line_start"] == 8
    assert _search(client, reader, q="T1 主机和底座尺寸")["outcome"] == "ambiguous"
    assert _search(client, reader, q="T1 继电器安装尺寸")["outcome"] == "insufficient_evidence"
    for n in (7, 8):
        read = {k: cite[k] for k in ("asset_id", "doc_id", "revision")}
        where = _search(client, reader, read=dict(read, line=n, before=5))["read"]["citation"]
        assert where["dimension_drawing"]["line"] == n
    # A search-only or files-only caller does not learn the other source's values or IDs.
    limited = key(scopes=["search", "text.read"], **policy)
    no_file = _search(client, limited, q="T1 产品尺寸")["results"][0]["citation"]
    assert no_file["dimension_scope"] == "unconfirmed" and "56" not in no_file["dimension_note"]
    assert _search(client, limited, q="T1 主机尺寸")["outcome"] == "insufficient_evidence"
    assert "dimension_drawing" not in no_file
    files = key(scopes=["files.read"], files_collections=["product-images"])
    other = client.get(sync.URL + "/files/" + pin["asset_id"], headers=files).raise_for_status().json()
    assert other["dimension_scope"] == "unconfirmed" and "58" not in other["dimension_note"]
    assert "source_citation" not in other
    # A same-size replacement cannot keep the old citation active.
    path = sync.blob_path(store, wall["sha256"])
    assert _search(client, reader, q="T1 挂墙底座尺寸")["results"][0]["citation"]["line_start"] == 7
    path.unlink()
    path.write_bytes(b"x" * wall["size_bytes"])
    assert _search(client, reader, q="T1 挂墙底座尺寸")["outcome"] == "insufficient_evidence"
    stale = _search(client, reader, q="T1 产品尺寸")["results"][0]["citation"]
    assert "dimension_drawing" not in stale and "56" not in stale.get("dimension_note", "")
    item = client.get(sync.URL + "/files/" + pin["asset_id"], headers=reader).raise_for_status().json()
    assert item.get("dimension_scope") == "unconfirmed" and "56" not in item["dimension_note"]


def test_part_queries_cannot_take_the_whole_product_value(paired, client, key, monkeypatch):
    wall, host = paired
    reader = key(
        scopes=["search", "text.read", "files.read"],
        files_collections=["product-images"],
        text_collections=["products-docs"],
        search_collections=["products-docs"],
    )
    for request in (
        {"q": "请给我 T1 主机尺寸是多少 mm？"},
        {"q": "能告诉我 T1 主机的尺寸有多大吗？"},
        {"q": "T1 主机有多厚？"},
        {"q": "主机尺寸", "filters": {"sku": "T1"}},
    ):
        result = _search(client, reader, **request)
        assert result["outcome"] == "found"
        (row,) = result["results"]
        assert row["type"] == "passage"
        assert row["citation"]["dimension_drawing"]["asset_id"] == host["asset_id"]
    for options in ({"mode": "facts"}, {"include_history": True}, {"attribute": "产品尺寸"}):
        result = _search(client, reader, q="T1 主机尺寸", **options)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]
    assert not _search(client, reader, q="T1 继电器本体尺寸是多少mm")["results"]
    # Product text can change even when all the named drawing files stay the same.
    monkeypatch.delitem(dim._PAGES, ("T1", wall["evidence_path"], wall["evidence_sha256"]))
    assert not _search(client, reader, q="T1 主机尺寸")["results"]
    assert _search(client, reader, q="T1 产品尺寸")["results"][0]["key"] == "dimensions"


def test_delivery_words_cannot_bypass_part_proofs(paired, client, key, store, monkeypatch):
    wall, brick = paired
    monkeypatch.setattr(dim, "_OWNERS", re.compile(r"\bT1\b"))
    ref = next(k for k, row in dim._BINDINGS.items() if row == dim.binding(brick))
    tag = replace(dim._BINDINGS[ref], part="brick")
    monkeypatch.setitem(dim._BINDINGS, ref, tag)
    monkeypatch.setitem(dim._PAGES, ref[:3], [dim.binding(wall), tag])
    limited = key(scopes=["files.read"], files_collections=["product-images"])
    reader = key(
        scopes=["files.read", "text.read"],
        files_collections=["product-images"],
        text_collections=["products-docs"],
    )
    for query in ("T1 积木底座原始尺寸图", "T1 乐高底座 PNG 原始尺寸图"):
        assert _search(client, limited, q=query)["files"]["outcome"] == "not_found"
        result = _search(client, reader, q=query)["files"]
        assert result["outcome"] == "found" and result["results"][0]["asset_id"] == brick["asset_id"]
    assert _search(client, reader, q="T1 底座尺寸图")["files"]["outcome"] == "ambiguous"
    path = sync.blob_path(store, brick["sha256"])
    path.unlink()
    path.write_bytes(b"x" * brick["size_bytes"])
    assert not _search(client, reader, q="T1 积木底座原始尺寸图")["files"]["results"]
    result = _search(client, reader, q="T1 底座尺寸图")["files"]
    assert result["outcome"] == "ambiguous" and "积木" in result["clarification"]
    assert all("links" not in row for row in result["results"])


def test_file_details_require_the_current_revision_and_intact_product(paired, client, key, store):
    wall, _ = paired
    reader = key(
        scopes=["text.read", "files.read"],
        files_collections=["product-images"],
        text_collections=["products-docs"],
    )
    detail_url = sync.URL + "/files/" + wall["asset_id"]
    detail = client.get(detail_url, headers=reader).raise_for_status().json()
    assert detail["dimension_scope"] == "numeric_conflict"
    stale = {"availability": "available", "source_citation": detail["source_citation"]}
    dim.file_notice(store, None, None, wall | {"current_revision": wall["revision"] + 1}, stale)
    assert stale["dimension_scope"] == "unconfirmed" and "历史版本" in stale["dimension_note"]
    page = sync.blob_path(store, wall["evidence_sha256"])
    size = page.stat().st_size
    page.unlink()
    page.write_bytes(b"0" * size)
    info = client.get(detail_url, headers=reader).raise_for_status().json()
    assert info["dimension_scope"] == "unconfirmed"
    assert "56" not in info["dimension_note"] and "reviewed_caption" not in info["media"]
