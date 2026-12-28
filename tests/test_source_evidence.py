"""Exercise source joins through the regular web and tool contracts."""

import hashlib
import json
import subprocess

import pytest

from kb import agent_view, source_evidence, worker
from kb.db import transaction
from kb.evidence_sources import WEB, public_url
from kb.originals import publish, stage
from ops.public_references import Visible, prepare
from tests.test_center_api import tool
from tests.test_unified import ask

PRODUCTS = "products-docs"
CODE = "code:M5GFX"
URL = "/api/v1/search"

PINS = """# Magnolia

- PORT.A

| SOCKET | Black | Red | Yellow | White |
| --- | --- | --- | --- | --- |
| PORT.CUSTOM | GND | 5V | G51 | G52 |

### Hat2-Bus

| PIN | LEFT | RIGHT | PIN |
| --- | --- | --- | --- |
| G51 | 1 | 2 | G20 |
| GND | 3 | 4 | G52 |

## 尺寸图

![outline](outline.png)

## 规格参数

| 规格 | 数据 |
| --- | --- |
| 产品尺寸 | 23 mm |
| 电池容量 | 437 mAh |
"""
DECL = """#define MAKE(api, core) \\
  bool api(Buffer buf, int limit=68); \\
  bool api(Reader& r, int limit=45);
  MAKE(drawOrbit, draw_orbit)
"""
QUERY = "Magnolia 排针和 Port A 对应的 GPIO 有哪些"
CALL = "M5GFX drawOrbit overloads and default parameters"


def _product(store, text=PINS, *, model="Magnolia", sku="K765", expected=None):
    with store.connect() as db, transaction(db):
        path = "static/zh_CN/core/" + model + ".md"
        return publish(
            db,
            PRODUCTS,
            sku,
            {"product": model, "sku": sku, "path": path},
            stage(store, path, text.encode()),
            expected=expected,
        )


def _read(key, *collections):
    return key(
        scopes=["search", "files.read", "text.read"],
        search_collections=list(collections),
        files_collections=list(collections),
        text_collections=list(collections),
    )


def _git(folder, *args):
    return subprocess.check_output(
        [
            "git",
            "-C",
            folder,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.test",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        text=True,
    ).strip()


def _source(tmp_path, code=DECL):
    root = tmp_path / "M5GFX.git"
    root.mkdir(exist_ok=True)
    _git(root, "init", "-q")
    path = "src/lgfx/v1/LGFXBase.hpp"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(code)
    (root / "LICENSE").write_text("fixture terms\n")
    _git(root, "add", path, "LICENSE")
    _git(root, "commit", "-qm", "fixture")
    rev = _git(root, "rev-parse", "HEAD")
    plan = [{"repo": "M5GFX", "commit": rev, "license": "LICENSE", "paths": [path]}]
    (tmp_path / "sources.json").write_text(json.dumps(plan))
    return rev


def _apply(store, tmp_path):
    preview = prepare(store, tmp_path)
    assert "published" not in preview
    outcome = prepare(store, tmp_path, preview["sha256"])
    assert outcome["sha256"] == preview["sha256"]
    assert str(tmp_path) not in json.dumps(outcome)
    worker.run(store, once=True)
    return sum(s["changed"] for s in outcome["published"])


def test_joined_pins_preserve_both_original_ranges(client, store, key):
    _product(store, PINS.replace("\n", "\r\n"))
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    result = ask(client, q=QUERY)
    assert result["outcome"] == "found" and result["evidence_scope"] == "port_and_header"
    assert result["retrieval"]["reason"] == "source_evidence"
    assert not result["retrieval"]["judge"] and not result["retrieval"]["embedding"]
    assert len(result["results"]) == 2
    for row in result["results"]:
        c = row["citation"]
        assert row["snippet"] == "\n".join(PINS.splitlines()[c["line_start"] - 1 : c["line_end"]])
        doc = client.get("/api/v1/files/" + c["asset_id"] + "/original").raise_for_status()
        assert hashlib.sha256(doc.content).hexdigest() == c["sha256"]
        assert c["revision"] == 1 and c["sku"] == "K765"
    one = tool(client, "search", q=QUERY, limit=1, detail="compact")
    assert one["outcome"] == "insufficient_evidence" and one["has_more"]
    assert one["results"][0]["review_required"]
    assert one["total"] == 2
    assert len(agent_view.compact("search", result)["results"]) == 2


def test_pending_updated_and_inconsistent_indexes_cannot_supply_a_join(client, store, key):
    _product(store)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    first = ask(client, q=QUERY)["results"][0]["citation"]
    _product(store, PINS.replace("G51", "G47"), expected=1)
    assert "evidence_scope" not in ask(client, q=QUERY)
    worker.run(store, once=True)
    now = ask(client, q=QUERY)
    for r in now["results"]:
        assert "G51" not in r["snippet"]
        assert r["citation"]["asset_id"] != first["asset_id"]
        assert r["citation"]["revision"] == 2
    with store.connect(index=True) as db, transaction(db):
        db.execute("UPDATE extracted SET text=replace(text,'G47','G93')")
    stale = ask(client, q=QUERY)
    assert "evidence_scope" not in stale
    assert "G93" not in json.dumps(stale)


@pytest.mark.parametrize(
    "extra",
    [
        {"q": QUERY + " K753"},
        {"q": QUERY + " 别的版本 v5.7"},
        {"q": QUERY + " 和 CoreX99"},
        {"q": QUERY + " 以及 Port B 的两个信号"},
        {"q": "仅限 Magnolia 的历史版本，排针对应 Port A 吗"},
        {"q": "Compare Magnolia Port A with the other header"},
        {"q": "排除 Magnolia，只看其他型号的 Port A 排针"},
        {"q": "Magnolia header and Port A power requirements"},
        {"collections": [PRODUCTS]},
        {"filters": {"sku": "K765"}},
        {"mode": "facts"},
        {"retrieval": "semantic"},
        {"include_history": True},
        {"related": True},
    ],
)
def test_do_not_reinterpret_explicit_scope_or_unresolved_models(client, store, key, extra):
    _product(store)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    data = client.post(URL, json={"q": QUERY, **extra}).raise_for_status().json()
    assert "evidence_scope" not in data


def test_ratings_and_drawings_are_leads_only(store, client, key):
    _product(store)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    data = ask(client, q="How long is Magnolia battery life?")
    assert data["outcome"] == "insufficient_evidence" and data["review_required"]
    assert "437 mAh" in data["results"][0]["snippet"]
    q = "下载 Magnolia K765 的 3D 模型文件"
    lead = ask(client, q=q)
    assert lead["evidence_scope"] == "dimensions_only"
    assert lead["files"]["outcome"] == "not_found" and not lead["files"]["results"]
    assert lead["related"] and all(r["review_required"] for r in lead["results"])
    assert "evidence_scope" not in ask(client, q=q, mode="files")
    client.headers.update(key(scopes=["files.read"], files_collections=[PRODUCTS]))
    assert not ask(client, q=q)["results"]


def test_do_not_substitute_accessory_capacity_or_generic_dimensions(client, store, key):
    body = PINS.replace("| 电池容量", "| 背板 | Base DIN |\n| 焊盘间距 | 1.27 mm |\n| 电池容量")
    _product(store, body)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    for q in ("Magnolia 一次充电能撑多久", "K765 焊盘间距", "Magnolia 推荐焊盘尺寸"):
        assert "evidence_scope" not in ask(client, q=q)
    assert ask(client, q="Magnolia 的排针是不是对应 Port A")["evidence_scope"] == "port_and_header"


@pytest.mark.parametrize(
    ("q", "partial", "missing"),
    [
        ("How can I set up MCP with stdio?", "MCP setup", "stdio"),
        ("K765 和 K766 是否兼容", "K765-V2 K766", "K765"),
        ("StickS3 排针的 Port A 和 Port B", "PORT.A", "PORT.B"),
        ("StickS3 Speaker.playRaw 如何用", "Speaker.tone", "Speaker.playRaw"),
        ("K765 的 IMU getAccel 单位", "IMU.getAccel()", "K765"),
        ("Chain Alpha 外接 Chain Beta 的串口地址", "Chain Alpha UART", "Chain Beta"),
    ],
)
def test_related_passages_keep_unmatched_constraints(q, partial, missing):
    from types import SimpleNamespace

    body = SimpleNamespace(
        q=q,
        filters={},
        collections=[],
        related=False,
        attribute="",
        criteria=None,
        include_history=False,
        retrieval="auto",
    )
    for text, ok in ((partial, False), (partial + " " + missing, True)):
        result = {"outcome": "found", "results": [{"type": "passage", "snippet": text}]}
        source_evidence.check_conditions(body, result)
        assert (result["outcome"] == "found") == ok
        assert bool(result["results"][0].get("review_required")) != ok
    fact = {"outcome": "found", "results": [{"type": "fact", "snippet": partial}]}
    source_evidence.check_conditions(body, fact)
    assert fact["outcome"] == "found"


def test_matching_uart_requires_both_directions_and_exact_positions(client, store, key):
    host = """# Magnolia

### M5-Bus

| FUNC | PIN | LEFT | RIGHT | PIN | FUNC |
| --- | --- | --- | --- | --- | --- |
| RXD1 | G19 | 11 | 12 | G20 | TXD1 |
::
"""
    module = """# Module13.2 Barcode

- USB 和 UART 通讯接口切换开关

### M5-Bus

| PIN | LEFT | RIGHT | PIN |
| --- | --- | --- | --- |
| QR_TX / NC (SW) | 11 | 12 | QR_RX / NC (SW) |
::
"""
    _product(store, host)
    path = "static/zh_CN/module/Module13.2_Barcode.md"
    with store.connect() as db, transaction(db):
        publish(
            db,
            PRODUCTS,
            "M789",
            {"product": "Module13.2 Barcode", "sku": "M789", "path": path},
            stage(store, path, module.encode()),
            expected=0,
        )
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    query = "Module13.2 Barcode 和 Magnolia 可以连接吗"
    for q in (query, "M789 K765 连接总线"):
        result = ask(client, q=q)
        assert result.get("evidence_scope") == "uart_pin_mapping"
        assert result["outcome"] == "found" and len(result["results"]) == 3
    for extra in ("，供电和机械兼容吗", " and example code"):
        limited = ask(client, q=query + extra)
        assert limited["outcome"] == "insufficient_evidence", (
            extra,
            limited.get("retrieval"),
            limited.get("files", {}).get("outcome"),
        )
        assert all(item["review_required"] for item in limited["results"])
    for expected, invalid in enumerate(
        (
            host.replace("RXD1", "TXD1"),
            host.replace("11 | 12", "13 | 14"),
            host.replace("G19", "NC"),
        ),
        1,
    ):
        _product(store, invalid, expected=expected)
        worker.run(store, once=True)
        assert "evidence_scope" not in ask(client, q=query)


def test_public_git_blobs_are_rechecked_and_release_bound(client, store, key, tmp_path):
    rev = _source(tmp_path)
    assert _apply(store, tmp_path) == 2
    assert _apply(store, tmp_path) == 0
    client.headers.update(_read(key, CODE, "licenses"))
    result = ask(client, q=CALL)
    assert result["outcome"] == "found" and result["evidence_scope"] == "macro_declaration"
    assert len(result["results"]) == 2
    for row in result["results"]:
        c = row["citation"]
        assert c["commit"] == rev and c["collection"] == CODE
        assert c["source_url"].endswith(
            f"/{rev}/src/lgfx/v1/LGFXBase.hpp#L{c['line_start']}"
            + (f"-L{c['line_end']}" if c["line_start"] != c["line_end"] else "")
        )
        assert row["snippet"] == "\n".join(DECL.splitlines()[c["line_start"] - 1 : c["line_end"]])
        assert c["sha256"] == hashlib.sha256(DECL.encode()).hexdigest()
    assert "limit=45" in result["results"][0]["snippet"]
    assert "evidence_scope" not in ask(client, q=CALL.replace("Orbit", "Other"))
    assert "evidence_scope" not in ask(client, q=CALL + " with TFT_eSPI")
    assert "evidence_scope" not in ask(client, q=CALL + " and drawOther")
    assert "evidence_scope" not in ask(client, q=CALL + " v1.0.2")
    assert not ask(client, q="limit 45")["results"]
    _source(tmp_path, DECL.replace("drawOrbit", "drawMoon"))
    assert _apply(store, tmp_path) == 2
    assert not ask(client, q=CALL)["results"]
    assert ask(client, q=CALL.replace("Orbit", "Moon"))["evidence_scope"] == "macro_declaration"


def test_caller_permissions_are_checked_even_after_a_cache_hit(client, store, key, tmp_path):
    _source(tmp_path)
    _apply(store, tmp_path)
    allowed = key(scopes=["search"], search_collections=[CODE])
    blocked = key(scopes=["search"], search_collections=[PRODUCTS])
    got = client.post(URL, json={"q": CALL}, headers=allowed).raise_for_status().json()
    assert got["outcome"] == "found" and "links" not in got["results"][0]["citation"]
    for body in [{"q": CALL}, {"q": CALL, "mode": "search"}]:
        hidden = client.post(URL, json=body, headers=blocked).raise_for_status().json()
        assert not hidden["results"] and "LGFXBase" not in json.dumps(hidden)
    assert client.post(URL, json={"q": CALL, "collections": [CODE]}, headers=blocked).status_code == 403
    assert client.post(URL, json={"q": CALL, "context_chars": 300}, headers=allowed).status_code == 403
    assert (
        client.post(
            URL, json={"q": CALL}, headers=key(scopes=["files.read"], files_collections=[CODE])
        ).status_code
        == 403
    )


def test_web_capture_is_static_and_bound_to_the_approved_bytes(client, store, key, tmp_path):
    markup = """<head><title>hide me</title></head>
    <p>Source test text without user input or network fetch. Page heading for the public guide.</p>
    <script>send_offsite()</script><noscript>fallback</noscript>
    <div>MCP server</div><p>https://mcp.m5stack.com/sse</p>
    <p>Add an SSE server in the client, then reconnect.</p>"""
    page = tmp_path / "MCP.html"
    page.write_text(markup)
    (tmp_path / "sources.json").write_text(json.dumps([{"site": "chat.m5stack.com", "subject": "MCP"}]))
    preview = prepare(store, tmp_path)
    page.write_text(markup + "<p>changes</p>")
    with pytest.raises(ValueError, match="changed"):
        prepare(store, tmp_path, preview["sha256"])
    assert _apply(store, tmp_path) == 1
    assert _apply(store, tmp_path) == 0
    text = Visible.extract(page.read_bytes())
    assert not any(b in text for b in (b"send_offsite", b"fallback", b"hide me"))
    client.headers.update(_read(key, WEB))
    result = ask(client, q="M5Stack MCP setup")
    assert result["evidence_scope"] == "service_setup"
    citation = result["results"][0]["citation"]
    assert citation["source_url"] == "https://chat.m5stack.com/"
    assert citation["source_rev"] == hashlib.sha256(page.read_bytes()).hexdigest()
    assert hashlib.sha256(text).hexdigest() == citation["sha256"]
    assert "evidence_scope" not in ask(client, q="M5Stack MCP server local setup via Docker")
    assert (
        public_url(
            {
                "collection": WEB,
                "role": "web_reference",
                "subject": "MCP",
                "source": "https://internal.invalid/",
            },
            {},
        )
        is None
    )
    assert (
        public_url(
            {
                "collection": CODE,
                "role": "implementation",
                "source": "M5GFX",
                "repo": "M5GFX",
                "path_in_repo": "../elsewhere",
                "commit": "3" * 40,
                "source_rev": "3" * 40,
            },
            {},
        )
        is None
    )


@pytest.mark.parametrize(
    "source",
    [
        {"repo": "unknown", "commit": "8" * 40, "paths": ["test.py"]},
        {"repo": "M5GFX", "commit": "8" * 40, "paths": ["test.py", "test.py"]},
        {"repo": "nuxt-m5-docs", "commit": "8" * 40, "paths": ["static/internal/file.json"]},
        {"repo": "ha-mcp-for-xiaozhi", "commit": "8" * 40, "paths": ["config.py"]},
        {"site": "chat.m5stack.com", "subject": "other"},
        {"site": "tech.alpsalpine.com", "subject": "../other"},
    ],
)
def test_public_intake_scope_is_closed(store, admin, tmp_path, source):
    (tmp_path / "sources.json").write_text(json.dumps([source]))
    with pytest.raises(ValueError):
        prepare(store, tmp_path)


def test_length_variant_selects_an_original_row_without_mixing_metrics(store, client, key):
    table = """| 长度 / 毛重 | 3m / 188g，0.5m / 32g，1m / 62g |
| 长度 / 产品重量 | 1m / 48g，3m / 146g，0.5m / 26g |"""
    _product(store, PINS + table)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    for prompt, index in [
        ("半米款的毛重", 0),
        ("100cm 净重几克", 1),
        ("三米含包装重量", 0),
        ("3m net weight", 1),
    ]:
        r = ask(client, q="Magnolia " + prompt)
        assert r.get("evidence_scope") == "length_and_mass"
        assert r["outcome"] == "found" and [a["snippet"] for a in r["results"]] == [
            table.splitlines()[index]
        ]
    for prompt in (
        "50m 毛重",
        "1m 净重和毛重",
        "2m 毛重",
        "1m 包装盒重量",
        "1m 和 3m 毛重",
        "1m 每米毛重",
        "一米不带包装重量",
        "K765 1m 毛重",
        "1m 包装有几克",
    ):
        assert "evidence_scope" not in ask(client, q="Magnolia " + prompt)
    _product(store, PINS + table.replace("3m / 188g", "100cm / 98g"), expected=1)
    worker.run(store, once=True)
    assert "evidence_scope" not in ask(client, q="Magnolia 1m 毛重")


def test_paired_specifications_must_be_distinct_current_lines(store, client, key):
    fields = "| 驱动芯片 | MT567 |\n| 分辨率 | 40 × 44 |\n"
    _product(store, PINS + fields)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    prompt = "K765 屏幕驱动芯片和分辨率"
    result = ask(client, q=prompt)
    assert result.get("evidence_scope") == "paired_specs"
    assert [r["snippet"] for r in result["results"]] == fields.splitlines()
    assert ask(client, q=prompt, limit=1)["outcome"] == "insufficient_evidence"
    assert "evidence_scope" not in ask(client, q=prompt + "，以及功耗")
    for n, body in enumerate(
        [fields + fields, fields.replace("40 × 44", "TBD"), fields.replace("驱动芯片", "触摸芯片")], 1
    ):
        _product(store, PINS + body, expected=n)
        worker.run(store, once=True)
        assert "evidence_scope" not in ask(client, q=prompt)


def test_translation_of_joint_requests_only_returns_original_table_rows(client, store, key):
    fields = "| 图像格式 | RGB   / YUV |\n| 分辨率 | 600 × 400 |\n| 刷新率 | 18 Hz |\n"
    _product(store, PINS + fields)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    prompt = "Which image formats and refresh rates are listed for Magnolia?"
    opts = {"q": prompt, "collections": [PRODUCTS], "retrieval": "local"}
    rows = ask(client, **opts)
    assert rows["outcome"] == "found"
    assert rows["evidence_scope"] == "paired_specs"
    assert rows == tool(client, "search", **opts)
    assert {r["snippet"] for r in rows["results"]} == set(fields.splitlines()[::2])
    for item in rows["results"]:
        assert item["citation"]["collection"] == PRODUCTS
        assert item["citation"]["line_start"] == item["citation"]["line_end"]
    assert ask(client, q="K765 刷新率与图像格式", limit=1)["outcome"] == "insufficient_evidence"
    for q in (prompt + " and software compatibility", prompt + " 玉米板", prompt + " or M789"):
        assert "evidence_scope" not in ask(client, q=q)
    # A partial table does not imply support for the missing feature.
    partial = ask(client, q="Magnolia image format and sensor")
    assert partial["outcome"] == "insufficient_evidence"
    assert partial["review_required"] and len(partial["results"]) == 1
    assert "evidence_scope" not in ask(client, q=prompt, filters={"sku": "K765"})
    _product(store, PINS + fields + "| 传感器 | TBD |\n", expected=1)
    worker.run(store, once=True)
    assert ask(client, q="Magnolia image format and sensor")["outcome"] == "insufficient_evidence"
    _product(store, PINS + fields + fields, expected=2)
    worker.run(store, once=True)
    assert "evidence_scope" not in ask(client, **opts)
    client.headers.update(key(scopes=["files.read"], files_collections=[PRODUCTS]))
    catalog = ask(client, **opts)
    assert "files" in catalog and not catalog["results"] and "evidence_scope" not in catalog
    assert client.post(URL, json={**opts, "mode": "search"}).status_code == 403


def test_current_measurements_do_not_move_between_states_or_setpoints(client, store, key):
    readings = "| 待机功耗 | DC 3.6V@40uA |\n| 工作功耗 | PWM70%:DC 3.6V@3mA<br/>PWM85%:DC 3.6V@5mA |\n"
    _product(store, PINS + readings)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    q = "K765 在 3.6V 下待机和 PWM 70% 的电流"
    complete = ask(client, q=q)
    assert complete["outcome"] == "found" and complete["evidence_scope"] == "paired_specs"
    assert {row["snippet"] for row in complete["results"]} == set(readings.splitlines())
    missing = ask(client, q=q.replace("70%", "60%"))
    assert missing["outcome"] == "insufficient_evidence"
    assert [r["snippet"] for r in missing["results"]] == readings.splitlines()[:1]
    assert "evidence_scope" not in ask(client, q=q.replace("3.6V", "3V"))
    assert "evidence_scope" not in ask(client, q=q + " 最大电压")
    plain = "| 工作电流 | DC 3.6V@7.2mA |\n"
    _product(store, PINS + plain, expected=1)
    worker.run(store, once=True)
    partial = ask(client, q="K765 在 3.6V 和 3V 时工作电流分别是多少")
    assert partial["outcome"] == "insufficient_evidence" and partial["total"] == 1
    mixed = plain + "| 休眠电流 | DC 3V@3.5uA |\n"
    _product(store, PINS + mixed, expected=2)
    worker.run(store, once=True)
    assert "evidence_scope" not in ask(client, q="K765 工作和休眠电流")
    for query in ["K765 sleep and operating currents at 3 V", "K765 3.6V 工作和休眠电流"]:
        r = ask(client, q=query)
        assert r.get("review_required") and r["total"] == 1


def test_address_sharing_requires_an_explicit_order_instruction(client, store, key):
    note = "同地址模块需要切换通道，注意先后顺序。"
    raw = PINS + "\n## 操作说明\n\n" + note + "\n"
    _product(store, raw)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    q = "Magnolia 接同地址设备，编程顺序有要求吗？"
    for prompt in [q, "K765: In what order should I switch channels for identical addresses?"]:
        r = ask(client, q=prompt)
        assert r.get("evidence_scope") == "address_order" and r["outcome"] == "found"
        assert [v["snippet"] for v in r["results"]] == [note]
    for suffix in ("和最大电压", " 寄存器", " and example code"):
        assert "evidence_scope" not in ask(client, q=q + suffix)
    _product(store, raw.replace("先后顺序", "电压"), expected=1)
    worker.run(store, once=True)
    assert "evidence_scope" not in ask(client, q=q)


def test_controller_settings_and_pin_limits_are_not_interchangeable(store, client, key):
    fields = (
        "| 工作功耗 | 背光亮度30%:DC 6V@26mA<br>白灯亮度80%:DC 6V@78mA |\n"
        "| 通信接口 | I2C @ 0x39 |\n"
        "| 单引脚最大拉电流 | 10mA |\n"
    )
    _product(store, PINS + fields)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    msg = "K765 背光亮度 30% 和 80% 工作电流"
    lead = ask(client, q=msg)
    assert lead["outcome"] == "insufficient_evidence" and lead["total"] == 1
    en = "Magnolia I2C address and maximum sink current per pin"
    pin = ask(client, q=en)
    assert pin["outcome"] == "insufficient_evidence" and pin["total"] == 1
    assert "10mA" not in str(pin)
    assert ask(client, q=en.replace("sink", "source"))["outcome"] == "found"
    _product(store, PINS + fields.replace("白灯", "背光"), expected=1)
    worker.run(store, once=True)
    result = ask(client, q=msg)
    assert result["outcome"] == "found" and result["total"] == 1
    assert "背光亮度80%" in result["results"][0]["snippet"]


def test_header_numbers_may_run_down_columns_but_both_columns_must_be_complete(store, client, key):
    column_order = PINS.replace("1 | 2", "1 | 3").replace("3 | 4", "2 | 4")
    _product(store, column_order)
    worker.run(store, once=True)
    client.headers.update(_read(key, PRODUCTS))
    result = ask(client, q=QUERY)
    assert result["outcome"] == "found" and result["evidence_scope"] == "port_and_header"
    assert "| G51 | 1 | 3 | G20 |" in result["results"][1]["snippet"]
    _product(store, column_order.replace("2 | 4", "2 | 5"), expected=1)
    worker.run(store, once=True)
    assert ask(client, q=QUERY)["outcome"] == "insufficient_evidence"
