"""Catalog scope, byte identities and repeat imports for the opt-in product expansion."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from kb.importer import import_plan
from kb.worker import run
from ops import expand_products as expand


def row(name="Beta", path="unit/Beta", series="测量", public=True):
    return {
        "name": name,
        "sku": "TEST-" + name,
        "series": series,
        "link": "/zh_CN/" + path,
        "public": public,
    }


def test_default_selection_is_a_public_path_whitelist():
    catalog = [
        row(),
        row(),
        row("Unit CamS3", "unit/Unit_CamS3"),
        row("Hidden", "unit/Hidden", public=False),
        row("Unknown", "unit/Unknown", public=None),
        row("Uno", "unit/Uno", public="true"),
        row("Pilot", "core/Pilot", "Core"),
        row("Stack", "stack/Stack"),
        row("Text", "schematic/Text"),
        row("Code", "github/Code"),
        row("Api", "uiflow2-docs/Api"),
        row("Aside", "unit/../module/Aside"),
        row("Other", "unit-old/Other"),
        row("Root", "CardputerZero"),
        row("Delta", "atom/Delta"),
        {**row(), "link": "https://example.invalid"},
    ]
    selected, skipped, scope = expand.select(catalog)
    assert scope == {"paths": ["unit"], "series": [], "all": False}
    assert len(selected) == 1 and selected[0]["path"] == "static/zh_CN/unit/Beta.md"
    assert Counter(x["reason"] for x in skipped) == {
        "in_pilot": 2,
        "duplicate_path": 1,
        "outside_product_paths": 7,
        "not_public": 3,
        "outside_path_filter": 2,
    }
    all_rows, _, _ = expand.select(catalog, all_products=True)
    assert {x["metadata"]["product"] for x in all_rows} == {"Beta", "Delta", "Root"}


def test_series_paths_and_conflicting_metadata():
    catalog = [
        row(),
        row("Mini", "unit/Beta-Mini"),
        row("Gamma", "atom/Gamma"),
        row("Z", "unit/Z", "其他"),
    ]
    selected, _, _ = expand.select(catalog, paths=["/zh_CN/unit/"], series=["测量"])
    assert {x["metadata"]["product"] for x in selected} == {"Beta", "Mini"}
    selected, _, _ = expand.select(catalog, paths=["static/zh_CN/unit/Beta.md", "atom/Gamma"])
    assert {x["metadata"]["product"] for x in selected} == {"Gamma", "Beta"}
    selected, _, _ = expand.select(catalog, series=["测量"])
    assert {x["metadata"]["product"] for x in selected} == {"Gamma", "Beta", "Mini"}
    selected, skipped, _ = expand.select([row(), {**row(), "sku": "TEST-DIFFERENT"}])
    assert selected == []
    assert skipped[0]["reason"] == "metadata_conflict"
    for opts in (
        {"paths": ["unit"], "all_products": True},
        {"paths": ["github"]},
        {"series": ["unlisted"]},
    ):
        with pytest.raises(ValueError):
            expand.select(catalog, **opts)


def test_prepare_incremental_repeat_and_real_worker(store, admin, monkeypatch, tmp_path):
    placeholder = '# Unreleased\n<span class="product-sku">SKU:TEST</span>\n\nComing Soon...\n'
    beta = "# Beta\n## 规格参数\n规格|参数\n---|---\nFlash|128 MB\n\n- BLE coming soon.\n"
    catalog = [
        row(),
        row("Soon", "unit/Soon"),
        row("Gamma", "atom/Gamma"),
        row("CoreInk", "core/CoreInk"),
        row("Never", "unit/Never", public=False),
    ]
    payloads = {
        expand.CATALOG: json.dumps({"Products": catalog}).encode(),
        "static/zh_CN/unit/Beta.md": beta.encode(),
        "static/zh_CN/unit/Soon.md": placeholder.encode(),
        "static/zh_CN/atom/Gamma.md": b"# Gamma\nText\n",
    }

    def get_git(root, revision, path, limit):
        assert root == tmp_path and revision == expand.DOCS and limit == expand.LIMIT
        return payloads[path]

    monkeypatch.setattr(expand, "read_git", get_git)
    unit_dir = tmp_path / "unit"
    summary = expand.prepare(unit_dir, tmp_path)
    assert summary["included"] == 1 and summary["size_bytes"] == len(beta.encode())
    assert summary["skipped"] == {
        "empty_or_placeholder": 1,
        "outside_path_filter": 1,
        "not_public": 1,
        "in_pilot": 1,
    }
    local = json.loads((unit_dir / "report.json").read_text())
    assert len(local["skipped_rows"]) + 1 == local["catalog_count"]
    plan = unit_dir / "plan.json"
    source = json.loads(plan.read_text())["sources"][0]
    assert source["source_rev"] == expand.DOCS
    assert str(tmp_path) not in plan.read_text()
    entry = source["entries"][0]
    assert entry["metadata"] == {
        "product": "Beta",
        "sku": "TEST-Beta",
        "series": "测量",
        "locale": "zh_CN",
        "role": "guide",
    }
    assert entry["sha256"] == hashlib.sha256(beta.encode()).hexdigest()
    assert (unit_dir / source["root"] / entry["path"]).read_bytes() == beta.encode()
    assert next(import_plan(store, plan))["changed"] == 1
    assert run(store, once=True) == {"ready": 1}
    assert next(import_plan(store, plan))["changed"] == 0
    assert run(store, once=True) == {}
    other = tmp_path / "all"
    expand.prepare(other, tmp_path, all_products=True)
    assert next(import_plan(store, other / "plan.json"))["changed"] == 1
    assert run(store, once=True) == {"ready": 1}
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2


def test_missing_git_object_cannot_publish_partial_plan(monkeypatch, tmp_path):
    def broken(root, revision, path, limit):
        if path == expand.CATALOG:
            return json.dumps({"Products": [row()]}).encode()
        raise FileNotFoundError

    monkeypatch.setattr(expand, "read_git", broken)
    out = tmp_path / "broken"
    with pytest.raises(FileNotFoundError):
        expand.prepare(out, Path("docs-clone"))
    assert not (out / "plan.json").exists()
    with pytest.raises(FileExistsError):
        expand.prepare(out, Path("docs-clone"))
