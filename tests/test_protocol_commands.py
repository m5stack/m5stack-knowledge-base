"""A conflict belongs to one table edition regardless of catalog access."""

from dataclasses import replace

import pytest

from kb.app import create_app
from kb.client import fetch_original
from kb.db import transaction
from kb.guide_review import GuideReview
from kb.originals import publish, stage
from kb.worker import run
from tests.test_lan import session
from tests.test_protocol_search import PROTOCOLS


@pytest.mark.parametrize("same", [False, True])
@pytest.mark.parametrize("topic", ["UART", "UART 协议"])
def test_command_collision_with_limit_one(store, key, same, topic):
    name = "zh_CN/protocol/K991/UART.md"
    path = "static/" + name
    source = """# SamplePrinter UART 控制协议

## Setting

| 序号 | 功能 | 指令字节串 | 参数说明 |
| --- | --- | --- | --- |
| 1 | Set Print Position X mm | `0x1B,0x24,X` | 设置位置 |

## Print

| 序号 | 功能 | 指令字节串 | 参数说明 |
| --- | --- | --- | --- |
| 2 | Set Print Position X mm | `0x1D,0x28,X` | 设置纠错 |
"""
    if same:
        source = source.replace("0x1D,0x28", "0x1B,0x24")
    blob = stage(store, path, source.encode())
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections VALUES(?, 'sync', 1)", (PROTOCOLS,))
        asset = publish(
            db,
            PROTOCOLS,
            "k991-uart",
            {
                "path": path,
                "source": "product-media",
                "title": "SamplePrinter UART 控制协议",
                "source_rev": "b" * 40,
                "role": "protocol",
                "sku": "K991",
                "product": "SamplePrinter",
            },
            blob,
            expected=0,
        )
    assert run(store, once=True) == {"ready": 1}
    auth = key(
        scopes=["search", "text.read", "files.read"],
        search_collections=[PROTOCOLS],
        text_collections=[PROTOCOLS],
        files_collections=[PROTOCOLS],
    )
    policy = GuideReview({name: {blob.sha256 if not same else "e" * 64: "check_printer_commands"}})
    with session(create_app(replace(store, guide_review=policy))) as c:
        params = {
            "q": f"K991 {topic} Set Print Position",
            "collections": [PROTOCOLS],
            "retrieval": "local",
            "limit": 1,
        }
        d = c.post("/api/v1/search", headers=auth, json=params).raise_for_status().json()
        assert d["outcome"] == ("found" if same else "ambiguous"), (
            d["outcome"],
            d.get("resolved_filters"),
        )
        (first,) = d["results"]
        assert first["citation"]["line_start"] in (7, 13)
        assert first["citation"]["header_line"] in (5, 11)
        if not same:
            assert all(f"第 {n} 行" in d["clarification"] for n in (7, 13))
        row = c.get("/api/v1/files/" + asset["asset_id"], headers=auth).raise_for_status().json()
        for item in (row, first["citation"]):
            if same:
                assert "guide_notice" not in item
            else:
                assert fetch_original.guide_fields(item) == {
                    "guide_notice": "check_printer_commands",
                    "review_required": True,
                }
                assert first["review_required"]
                with pytest.raises(fetch_original.Failure):
                    fetch_original.guide_fields({**item, "review_required": False})
