"""Source annotations do not override delivery policy or rewrite stored citations."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from kb import media, worker
from kb import media_corrections as fixes
from kb.client.fetch_original import file_results
from kb.pdf_review import Review
from tests import test_media_sync as sync


def test_role_overrides_are_narrow_and_keep_source_metadata():
    data = Path(fixes.__file__).with_name("media_roles.tsv").read_bytes()
    assert (
        sha256(data).hexdigest() == "b7a6c2658c36d9ab22a7e18b90154ef2a6e7f957f3cb8296b3defda7888b0728"
    )
    assert len(fixes._IMAGES) == 86
    for sha, (role, category, caption) in fixes._IMAGES.items():
        row = {
            "source": "product-media",
            "collection": "product-images",
            "role": role,
            "product": "Example",
            "sha256": sha,
            "media": {"role": role, "label": "schematics"},
            "path": f"X/{role}/file.png",
        }
        before = deepcopy(row)
        result = fixes.project(row)
        assert row == before and result["path"] == row["path"]
        assert result["media"]["source_role"] == role
        assert (
            result["role"]
            == result["media"]["role"]
            == ("illustration" if category == "comparison" else category)
        )
        assert result["media"]["label"] == row["media"]["label"]
        assert result["media"]["reviewed_caption"] == caption
        assert result["title"] == "Example · " + caption
        assert (result["media"].get("context") == "comparison") == (category == "comparison")
        assert fixes.project(result) == result
        for change in (
            {"sha256": "f" * 64},
            {"source": "custom"},
            {"collection": "product-pdfs"},
            {"role": "gallery"},
        ):
            other = row | change
            assert fixes.project(other) == other


@pytest.mark.parametrize(
    ("q", "label"),
    [
        ("Scout7 的 IMU 三轴方向图", "IMU 三轴方向"),
        ("Scout7 进入下载模式动图", "进入下载模式"),
        ("Scout7 download mode GIF", "进入下载模式"),
        ("Scout7 机械装配示意图", "机械装配步骤"),
        ("Scout7 装配图", "机械装配步骤"),
        ("Scout7 高电平接线示意图", "高电平信号输入传感器接线方式"),
        ("Scout7 低电平传感器接线图", "低电平信号输入传感器接线方式"),
        ("Scout7 编码电机接线图", "编码电机接线示例"),
        ("Scout7 模组尺寸图", "模组尺寸"),
    ],
)
def test_specific_image_requires_matching_review(q, label):
    rows = [
        fixes.project(
            {
                "source": "product-media",
                "collection": media.IMAGES,
                "product": "Scout7",
                "role": role,
                "sha256": sha,
                "media": {"role": role},
            }
        )
        for sha, (role, _, _) in fixes._IMAGES.items()
    ]
    where, terms, rest, _ = media.media_terms(q)
    unverified = {
        "source": "product-media",
        "collection": media.IMAGES,
        "title": label,
        "role": terms["role"],
        "media": {"label": label},
    }
    results = media.matching_attachments([*rows, unverified], where, q)
    assert "Scout7" in rest and results
    expected = {label}
    if label == "IMU 三轴方向":
        expected.add("BMM150 和 MPU6886 三轴方向")
    assert all(row["role"] == terms["role"] for row in results)
    assert {row["media"]["reviewed_caption"] for row in results} == expected
    assert not media.matching_attachments([unverified], where, q)


def test_sequenced_photos_keep_page_order_across_tens():
    rows = [
        {"collection": media.IMAGES, "product": "Clip", "role": "illustration", "evidence_line": n}
        for n in range(63, 49, -1)
    ]
    for number, line in (
        ("十", 59),
        ("十一", 60),
        ("14", 63),
        ("十四", 63),
        ("十五", None),
        ("零", None),
    ):
        result = {"results": rows[:], "outcome": "found"}
        media.order_attachments(result, f"Clip 第{number}张装配图")
        assert [r["evidence_line"] for r in result["results"]] == ([line] if line else [])
        assert result["outcome"] == ("found" if line else "not_found")


@pytest.mark.parametrize("sha", [fixes.ESP32, fixes.IP5306])
def test_pdf_under_pin_table_preserves_policy(sha):
    row = {
        "source": "product-media",
        "collection": "product-pdfs",
        "role": "pinout",
        "product": "Board",
        "sha256": sha,
        "media": {"role": "pinout"},
        "parse_status": "ready",
        "availability": "available",
        "ext": "pdf",
    }
    for mode in ("source_only", "intranet_only", "approved"):
        protected = Review({sha: mode}).project(row)
        result = fixes.project(protected)
        assert result["role"] == "datasheet"
        assert result["media"]["source_role"] == "pinout"
        for field in ("sha256", "availability", "parse_status", "distribution_notice"):
            assert protected.get(field) == result.get(field)
    for change in ({"role": "manual"}, {"sha256": "1" * 64}, {"collection": "datasheets"}):
        other = row | change
        assert fixes.project(other) == other


def test_model_conflict_is_a_link_decision_not_a_global_pdf_rejection():
    base = {
        "collection": "datasheets",
        "source": "product-media",
        "kind": "datasheet",
        "sku": "K162",
        "subject": "ESP32-C5",
        "sha256": fixes.ESP32,
        "product": "ToughC5",
        "availability": "available",
        "media": {"role": "datasheet"},
        "parse_status": "ready",
        "links": {"original": "/example"},
        "size_bytes": 17,
    }
    for status in ("approved", "intranet_only", "source_only"):
        view = fixes.project(Review({fixes.ESP32: status}).project(base))
        assert view["source_review"] == "model_conflict"
        assert view["availability"] == "reference_only" and view["parse_status"] == "skipped"
        assert view["sha256"] is None and view["size_bytes"] is None
        assert not {"links", "media", "subject", "distribution_notice"}.intersection(view)
        assert fixes.project(view) == view
    for change in ({"sha256": "a" * 64}, {"subject": "ESP32"}, {"sku": "K001"}, {"source": "import"}):
        row = base | change
        assert fixes.project(row) == row


def test_mislabeled_manual_is_inaccessible_even_using_an_existing_link(
    store, client, key, tmp_path, monkeypatch
):
    pdf = sync.pdf("ESP32")
    monkeypatch.setattr(fixes, "ESP32", sync.sha(pdf))
    folder = sync.bundle(
        tmp_path,
        monkeypatch,
        "## 数据手册\n[ESP32-C5](real.pdf)\n",
        "## 数据手册\n[ESP32](real.pdf)\n",
        sku="K162",
    )
    sync.sync_products(store, folder)
    sync.pack(folder, {"real.pdf": pdf})
    sync.apply(store, folder)
    worker.run(store, once=True)
    before = sync.current(store, "datasheets")
    assert len(before) == 2
    auth = key(
        scopes=["search", "files.read", "text.read"],
        files_collections=["datasheets"],
        search_collections=["datasheets", "products-docs"],
        text_collections=["datasheets", "products-docs"],
    )
    for raw in before:
        denied = raw["sku"] == "K162"
        url = sync.URL + "/files/" + raw["asset_id"]
        meta = client.get(url, headers=auth).raise_for_status().json()
        download = client.get(url + "/original", headers=auth)
        text = client.post(
            sync.URL + "/search",
            headers=auth,
            json={"read": {**{k: raw[k] for k in ("asset_id", "doc_id", "revision")}, "page": 1}},
        )
        assert download.status_code == (410 if denied else 200)
        assert text.status_code == (409 if denied else 200)
        if denied:
            assert meta["source_citation"]["line_start"] == 2
            assert not meta.get("sha256") and "links" not in meta
            assert (
                file_results({"outcome": "found", "total": 1, "results": [meta]})["results"][0][
                    "source_review"
                ]
                == "model_conflict"
            )
        else:
            assert download.content == pdf and meta["sha256"] == sync.sha(pdf)
            assert text.json()["read"]["citation"]["page"] == 1
    assert sync.current(store, "datasheets") == before


def test_shared_dimension_requires_a_distinct_product_in_the_visible_collection(
    store, client, key, tmp_path, monkeypatch
):
    from kb.client.fetch_original import Failure

    page = "## 尺寸图\n![尺寸图](dims.png)\n[尺寸图](size.pdf)\n"
    folder = sync.bundle(tmp_path, monkeypatch, page, page)
    sync.sync_products(store, folder)
    sync.pack(folder, {"dims.png": sync.png(), "size.pdf": sync.pdf("drawing")})
    sync.apply(store, folder)
    for col in ("product-images", "product-pdfs"):
        auth = key(scopes=["files.read"], files_collections=[col])
        rows = sync.current(store, col)
        assert len(rows) == 2
        for row in rows:
            item = (
                client.get(sync.URL + "/files/" + row["asset_id"], headers=auth)
                .raise_for_status()
                .json()
            )
            assert item["shared_dimension_bytes"] is True and "source_citation" not in item
            assert not item.get("related_products")
            results = {"outcome": "found", "total": 1, "results": [item]}
            assert file_results(results)["results"][0]["shared_dimension_bytes"] is True
            for change in (
                {"role": "gallery"},
                {"collection": "datasheets"},
                {"shared_dimension_bytes": 1},
            ):
                with pytest.raises(Failure, match="invalid_response"):
                    file_results(results | {"results": [item | change]})
    assert not any("shared_dimension_bytes" in x for x in sync.current(store, "product-images"))


def test_activity_annotation_requires_exact_page_image_position_and_role():
    assert len(fixes._CAPTIONS) >= 40
    for (sha, page, line, role), caption in fixes._CAPTIONS.items():
        asset = {
            "source": "product-media",
            "collection": "product-images",
            "product": "Scout7",
            "role": role,
            "sha256": sha,
            "media": {"role": role, "label": "anonymous.png"},
            "availability": "available",
            "evidence_collection": "products-docs",
            "evidence_source_rev": "2" * 40,
            "evidence_sha256": page,
            "evidence_line": line,
        }
        before = deepcopy(asset)
        reviewed = fixes.project(asset)
        assert asset == before and reviewed["title"] == "Scout7 · " + caption
        assert reviewed["media"] == dict(
            asset["media"], reviewed_caption=caption, caption_basis="product_page"
        )
        assert reviewed["role"] == asset["role"]
        assert fixes.project(reviewed) == reviewed
        for edit in [
            {"collection": "product-pdfs"},
            {"source": "incoming"},
            {"availability": "reference_only"},
            {"sha256": "e" * 64},
            {"evidence_collection": "other"},
            {"evidence_line": line + 1},
            {"evidence_sha256": "f" * 64},
            {"evidence_source_rev": None},
            {"role": "gallery", "media": {"role": "gallery"}},
            {"media": dict(asset["media"], legacy=True)},
            {"media": dict(asset["media"], grouped=True)},
            {"media": dict(asset["media"], context="comparison")},
            {"media": dict(asset["media"], reviewed_caption="prior")},
        ]:
            changed = {**asset, **edit}
            assert fixes.project(changed) == changed
