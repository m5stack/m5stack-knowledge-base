"""Synthetic identity boundaries and transformations of the public catalog only."""

import json
import os
import re
import subprocess
from collections import defaultdict
from copy import deepcopy

import pytest

from kb import catalog, knowledge, originals, variants, worker
from kb.db import transaction


def guide(name, sku, **extra):
    return {
        "asset_id": sku,
        "collection": "products-docs",
        "product": name,
        "sku": sku,
        "path": sku + ".md",
        "revision": 1,
        "series": "仪器",
        **extra,
    }


METERS = [
    guide("Unit FluxPad3", "ZZ901"),
    guide("Unit FluxPad3-Lite", "ZZ901-L"),
    guide("Unit FluxPad3R", "ZZ901-R"),
    guide("Unit FluxPad3R v3.2", "ZZ901-R-V32"),
]


@pytest.mark.parametrize(
    "label",
    [
        "unitfluxpad3lite",
        "UNIT FLUXPAD3 LITE",
        "Unit-FluxPad3-Lite",
        "Unit Flux Pad 3 Lite",
        "Unit FluxPad3 - Lite",
        "Ｕｎｉｔ ＦｌｕｘＰａｄ３－Ｌｉｔｅ",
        "Unit FluxPad3–Lite",
        "ＺＺ９０１－Ｌ",
        "ZZ901‑L",
    ],
)
def test_aliases_consume_the_whole_visible_identity_only(label):
    rows = deepcopy(METERS)
    target = rows[1]
    question = label + " 的 USB-C DC 5V 充电电流"
    assert catalog.names_in_query(rows, question) == [target["product"]]
    assert catalog.select_files(rows, {"q": label})["results"] == [target]
    active, names, _, unknown, _, rest, _ = knowledge._scope(rows, question, {}, rows)
    assert names == [target["product"]] and len(active) == 1
    assert "USB-C DC 5V" in rest and "充电电流" in rest
    direct = target["product"] + " 的 USB-C DC 5V 充电电流"
    assert unknown == knowledge._scope(rows, direct, {}, rows)[3]
    assert catalog.filter_assets(rows, {"product": label}) == []
    assert rows == METERS


def test_keep_decimal_slash_degree_and_roman_qualifiers():
    for label, title in [
        ("UnitLaser90°", "Unit Laser-90°"),
        ("Unit-Cyan/Amber", "Unit Cyan/Amber"),
        ("Panel Ⅲ", "Panel-Ⅲ"),
        ("PanelIII", "Panel-Ⅲ"),
        ("RangeMeter2.5", "Range Meter 2.5"),
    ]:
        assert catalog.names_in_query([guide(title, "ZE120")], label) == [title]
    for text in (
        "UnitLaser90",
        "UnitCyanAmber",
        "RangeMeter25",
        "Unit FluxPad3Ⅸ",
        "Unit FluxPad3–Unknown",
        "ZZ901L",
        "sku ZZ901–Unknown",
        "UnitFluxPad3/Other",
        "Uni tFluxPad3",
        "Z-Z901",
    ):
        assert not catalog.names_in_query(
            [
                *METERS,
                guide("Unit Laser-90°", "ZE121"),
                guide("Unit Cyan/Amber", "ZE122"),
                guide("Range Meter 2.5", "ZE123"),
            ],
            text,
        )


def test_field_after_a_known_name_is_not_a_second_inferred_product():
    rows = [guide("Probe", "ZY001"), guide("PacketReader", "ZY002")]
    assert catalog.names_in_query(rows, "Probe 的 Packet Reader 控制器参数") == ["Probe"]
    assert catalog.names_in_query(rows, "Probe 与 Packet Reader") == ["Probe", "PacketReader"]
    assert catalog.names_in_query(rows, "Packet Reader and Probe") == ["PacketReader", "Probe"]


def test_competing_spellings_never_borrow_invisible_or_unrelated_rows():
    a, b = guide("Echo Pad", "ZR105"), guide("Echo-Pad", "ZR106")
    canonical = guide("EchoPad", "ZR107")
    ambiguous = [a, b]
    assert catalog.select_files(ambiguous, {"q": "EchoPad"})["outcome"] == "ambiguous"
    assert catalog.names_in_query([a, b, canonical], "EchoPad") == ["EchoPad"]
    for change in (
        {"deleted": True},
        {"deleted_at": "withdrawn"},
        {"current_revision": 2},
        {"collection": "firmware"},
        {"lifecycle": "deleted"},
    ):
        assert catalog.names_in_query([dict(a, **change)], "EchoPad") == []
        assert catalog.names_in_query([dict(a, **change), b], "EchoPad") == ["Echo-Pad"]
    explicit = guide("Notebook", "ZR108", aliases=["EchoPad"])
    assert catalog.names_in_query([a, b, explicit], "EchoPad") == ["Notebook"]
    assert not catalog.names_in_query([guide("Plain", "ZR109", aliases=["Echo Pad"])], "EchoPad")


@pytest.mark.parametrize(
    "query,targets",
    [
        ("ZZ901 尾码不完整", [0, 1, 2, 3]),
        ("SKU：ZZ901 的后缀可能是 -L", [0, 1]),
        ("ZZ901-R 型号没拍全", [2, 3]),
        ("标号 ZZ901，后缀可能是 -R-V32", [0, 3]),
        ("两款 Unit FluxPad3 混在一起，记不清是否带 R 后缀", [0, 2]),
        ("UnitFluxPad3 的尾码磨损", [0, 1, 2, 3]),
        ("ZZ901 系列", [0, 1, 2, 3]),
    ],
)
def test_partial_codes_never_replace_explicit_exact_defaults(query, targets):
    q = query + "，负载 40g 时的电流？"
    options = variants.partial_family(METERS, q, series=knowledge.series_in_query(METERS, q))
    assert options and set(options[0]) == {METERS[i]["product"] for i in targets}
    assert "负载 40g" in options[1]
    assert catalog.names_in_query(METERS, "ZZ901 的额定电压") == [METERS[0]["product"]]
    assert variants.partial_family(METERS, "ZZ901 的额定电压") is None


def test_fullwidth_shared_sku_inherits_exact_coverage_and_is_not_a_missing_suffix():
    rows = [guide("PondA", "AB700"), guide("PondB", "AB700", asset_id="other")]
    for token in ("AB700", "ＡＢ７００"):
        _, names, _, unknown, _, rest, family = knowledge._scope(rows, token + " 的通信方式", {}, rows)
        assert names == ["PondA", "PondB"] and not family and not unknown
        assert rest.strip() == "的通信方式"
    models = [guide("Field", "AR100"), guide("FieldLite", "AR100-B"), guide("FieldMax", "AR100-C")]
    assert variants.partial_family(models, "Field 系列，版本看不清", series="Field")[0] == [
        "Field",
        "FieldLite",
        "FieldMax",
    ]


def test_a_suffix_listed_on_the_same_page_does_not_invent_a_second_product():
    rows = [guide("Flow", "ZY013/ZY013-R"), guide("FlowMax", "ZY013-M")]
    for suffix, expected in (("R", ["Flow"]), ("M", ["Flow", "FlowMax"])):
        q = f"货号 ZY013 的后缀可能是 -{suffix}，想查工作温度"
        _, names, _, _, _, _, family = knowledge._scope(rows, q, {}, rows)
        assert names == expected
        assert family == (len(expected) > 1)


def test_masked_codes_retain_the_visible_dash_and_nested_prefix():
    rows = METERS + [guide("Other Probe", "ZZ901-R-ALT")]
    q = "ZZ901-??? 什么尺寸？"
    assert variants.partial_family(rows, q)[0] == sorted(
        (p["product"] for p in rows[1:]), key=str.casefold
    )
    q = "ZZ901-R-***，额定电压？"
    expected = sorted([rows[3]["product"], rows[4]["product"]], key=str.casefold)
    assert variants.partial_family(rows, q)[0] == expected
    assert variants.partial_family(rows[:1], q)[0] == []
    assert variants.partial_family(rows[3:4], q, selected=True)[0] == [rows[3]["product"]]
    assert variants.partial_family(rows, q + "还有 ZZ901")[0] == []
    assert variants.partial_family(rows, "ZZ901，环境温度 -20℃ 时功耗？") is None
    nested = [guide("North", "ZX-32-Z-01"), guide("South", "ZX-32-Z-02")]
    assert variants.variant_candidates(nested, "ZX-32-Z 的宽度")[0] == ["North", "South"]


def test_unknown_conflicting_and_unauthorized_skus_do_not_resolve():
    q = "ZZ901 的后缀可能是 -Unknown"
    assert variants.partial_family(METERS, q)[0] == []
    q = "ZZ901 尾码不清"
    assert variants.partial_family(METERS + [guide("Alien", "ZZ901-V", series="其他")], q)[0] == []
    for change in (
        {"deleted": True},
        {"lifecycle": "deleted"},
        {"current_revision": 2},
        {"collection": "firmware"},
    ):
        assert variants.partial_family([METERS[0], dict(METERS[1], **change)], q) is None
    assert variants.partial_family(METERS, "ZZ901 固件版本不清") is None
    assert variants.partial_family(METERS, "请比较 ZZ901 和 ZZ901-L") is None
    assert variants.partial_family(METERS, "仪器系列", series="仪器") is None
    assert variants.partial_family([METERS[1]], q, selected=True)[0] == [METERS[1]["product"]]


def test_search_and_mcp_clarify_before_paging_and_accept_an_explicit_choice(client, store, key):
    for i, entry in enumerate(METERS):
        body = f"## 规格参数\n| 规格 | 参数 |\n| --- | --- |\n| 产品重量 | {i + 1}g |\n".encode()
        meta = {field: entry[field] for field in ("path", "sku", "product", "series")}
        blob = originals.stage(store, meta["path"], body)
        with store.connect() as db, transaction(db):
            originals.publish(db, entry["collection"], entry["sku"], meta, blob, create=True)
    assert worker.run(store, once=True) == {"ready": 4}
    headers = key(scopes=["search"], search_collections=["products-docs"])

    def ask(q, **filters):
        body = {"q": q, "limit": 1, "filters": filters}
        http = client.post("/api/v1/search", json=body, headers=headers)
        assert http.status_code == 200
        packet = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "search", "arguments": body},
        }
        tool = client.post("/mcp", json=packet, headers=headers).json()["result"]
        assert tool["isError"] is False
        assert http.json() == tool["structuredContent"] == json.loads(tool["content"][0]["text"])
        return http.json()

    q = "ZZ901 尾码不清，产品重量？"
    ambiguous = ask(q)
    assert ambiguous["outcome"] == "ambiguous" and len(ambiguous["results"]) == 1
    assert set(ambiguous["candidate_products"]) == {p["product"] for p in METERS}
    assert ask(q, sku="ZZ901-R")["results"][0]["value"] == "3g"
    assert ask("UnitFluxPad3Lite 的产品重量？")["results"][0]["value"] == "2g"
    assert ask("UnitFluxPad3Lite 的产品重量？", sku="ZZ901-R")["results"] == []
    assert ask("ZZ901 的后缀可能是 -None，产品重量？")["results"] == []
    assert ask("ZZ901 产品重量？")["results"][0]["value"] == "1g"


def test_complete_spellings_and_truncated_skus_from_public_catalog(docs_repository):
    """Generate identity checks independently of any question or answer fixture."""
    rev = "d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810"
    catalog_path = "static/json/product_collection_cn.json"
    if not (docs_repository / ".git").exists():
        pytest.skip("Public catalog Git checkout unavailable")
    proc = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(docs_repository),
            "cat-file",
            "blob",
            f"{rev}:{catalog_path}",
        ],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True,
        timeout=20,
        check=False,
    )
    if proc.returncode:
        pytest.skip("Pinned public catalog unavailable")
    records = [
        guide(p["name"], p["sku"], series=p["series"])
        for p in json.loads(proc.stdout)["Products"]
        if p.get("public") is True
    ]
    assert len(records) == 661
    exact = defaultdict(set)
    longer = defaultdict(set)
    series = {p["product"]: p["series"] for p in records}
    for p in records:
        exact[p["product"].casefold()].add(p["product"])
        for sku in p["sku"].removeprefix("SKU:").split("/"):
            exact[sku.casefold()].add(p["product"])
            for dash in re.finditer("-", sku):
                stem = sku[: dash.start()]
                if any(c.isdigit() for c in stem):
                    longer[stem].add((p["product"], sku[dash.end() :]))
    transformed = 0
    for p in records:
        name = p["product"]
        for spelling in (
            name.replace("-", " "),
            name.replace(" ", "-"),
            name.replace("-", "").replace(" ", ""),
            re.sub(r"([a-z])([A-Z])", r"\1 \2", name),
            name.replace("-", "–"),
            "".join(chr(ord(c) + 0xFEE0) if c.isascii() and c.isalnum() else c for c in name),
        ):
            if spelling.casefold() in exact:
                continue
            assert catalog.names_in_query(records, spelling + " 的工作温度？") == [name]
            transformed += 1
    assert transformed == 2276
    roots = branches = conflicts = 0
    for stem, pairs in longer.items():
        base = exact.get(stem.casefold())
        if not base:
            continue
        names = base | {name for name, tail in pairs}
        if len(names) < 2:
            continue
        candidates = variants.partial_family(records, f"货号尾码无法辨认，{stem} 产品的额定电压？")[0]
        if len({series[name] for name in names}) > 1:
            assert not candidates
            conflicts += 1
            continue
        assert set(candidates) == names
        assert (
            variants.partial_family(records, f"货号 {stem} 的后缀可能是 -Mock9，产品的额定电压？")[0]
            == []
        )
        roots += 1
        for suffix in {tail for name, tail in pairs}:
            q = f"货号 {stem} 的后缀可能是 -{suffix}，产品的额定电压？"
            assert set(variants.partial_family(records, q)[0]) == base | {
                n for n, t in pairs if t == suffix
            }
            branches += 1
    assert (roots, branches, conflicts) == (96, 137, 2)
