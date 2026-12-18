"""One component manual can point to different lines on each approved product page."""

import hashlib
import io
import json
import sys

import pytest
from fastapi import HTTPException

from benchmarks.replay_files import service
from kb.client import read
from kb.client.fetch_original import Failure, find, metadata, parse
from kb.db import transaction
from kb.originals import metadata as validate
from kb.originals import publish, stage
from kb.worker import run

BOARDS = (
    ("Scope Alpha", "A120", "boards/alpha.md", "# One\nLink to PB22 on Alpha\n", 2),
    ("Scope Beta", "B340", "boards/beta.md", "# Two\nHeading\nLink to PB22 on Beta\n", 3),
)


def entry():
    return {
        "path": "parts/PB22.pdf",
        "kind": "datasheet",
        "role": "component",
        "subject": "PB22",
        "source_rev": "frozen",
        "related_products": [r[0] for r in BOARDS],
        "product_sources": [
            {
                "product": n,
                "sku": code,
                "evidence_path": p,
                "evidence_line": line,
                "evidence_sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
            for n, code, p, text, line in BOARDS
        ],
    }


def put(store, idx, *, raw=None, expected=0, **extra):
    name, sku, path, text, _ = BOARDS[idx]
    values = {"path": path, "product": name, "sku": sku, "source_rev": "frozen", **extra}
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "products-docs",
            sku,
            values,
            stage(store, path, (raw or text).encode()),
            expected=expected,
        )


@pytest.fixture
def shared(store, key):
    headers = key(
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=["products-docs"],
    )
    files_only = key(scopes=["files.read"], files_collections=["datasheets"])
    first, second = (put(store, i) for i in (0, 1))
    with store.connect() as db, transaction(db):
        manual = publish(db, "datasheets", "part", entry(), None)
    assert run(store, once=True) == {"ready": 2}
    return headers, files_only, first, second, manual


@pytest.mark.parametrize("mcp", [False, True])
def test_shared_lookup_read_each_line_and_recheck_every_grant(store, shared, monkeypatch, mcp):
    reader, limited, first, second, manual = shared
    options = ["--mcp"] if mcp else []
    with service(store, live=True) as http:
        http.headers.update(reader)

        def lookup(**filters):
            result = find(
                http, parse(["find", "--q", "PB22.pdf", "--filters", json.dumps(filters), *options])
            )
            assert result["outcome"] == "found" and result["total"] == 1
            assert result["results"][0]["asset_id"] == manual["asset_id"]
            return result

        def choose(result, *args):
            stream = io.BytesIO(json.dumps(result).encode())
            monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stream))
            return read.parse(["--from-file", "1", *args, *options])

        neutral = lookup()
        (row,) = neutral["results"]
        assert "source_citation" not in row
        assert [s["sku"] for s in row["source_citations"]] == ["A120", "B340"]
        with pytest.raises(SystemExit, match="2"):
            choose(neutral)
        with pytest.raises(SystemExit, match="2"):
            choose(neutral, "--source-sku", "B34")
        for (name, sku, _, _, line), target in zip(BOARDS, [first, second], strict=True):
            direct = lookup(product=name)
            cite = direct["results"][0]["source_citation"]
            assert cite["asset_id"] == target["asset_id"] and cite["line_start"] == line
            assert lookup(sku=sku)["results"] == direct["results"]
            by_name = read.request(http, choose(direct))
            by_sku = read.request(http, choose(neutral, "--source-sku", sku.lower()))
            assert by_name == by_sku and by_name["source_for"] == manual["asset_id"]
            assert by_name["source_product"] == name and by_name["source_sku"] == sku
            assert by_name["text"] == "Link to PB22 on " + name.split()[-1] + "\n"
        before = choose(lookup(product="Scope Alpha"))
        http.headers.update(limited)
        assert "source_citations" not in lookup()["results"][0]
        with pytest.raises(Failure, match="source_changed"):
            read.request(http, before)
        http.headers.update(reader)
        put(store, 0, raw="# One\nReplaced\nLink to PB22 on Alpha\n", expected=1)
        for _ in range(2):
            detail = metadata(http, mcp, "get_original_file", {"asset_id": manual["asset_id"]})
            assert "source_citation" not in detail
            assert [s["sku"] for s in detail["source_citations"]] == ["B340"]
            stale = lookup(product="Scope Alpha")["results"][0]
            assert "source_citation" not in stale and "source_citations" not in stale
            assert stale["source_unavailable"] is True
            assert "source_unavailable" not in detail
            with pytest.raises(Failure, match="source_changed"):
                read.request(http, before)
            assert read.request(http, choose(neutral, "--source-sku", "B340"))["source_sku"] == "B340"
            run(store, once=True)


@pytest.mark.parametrize("mcp", [False, True])
def test_listing_and_detail_never_return_raw_bindings(store, shared, mcp):
    reader, limited, first, second, manual = shared
    with service(store, live=True) as http:
        for actor, expected in ((reader, 2), (limited, 0)):
            http.headers.update(actor)
            detail = metadata(http, mcp, "get_original_file", {"asset_id": manual["asset_id"]})
            args = {"collection": "datasheets", "path": "parts"}
            page = (
                metadata(http, True, "list_files", args)
                if mcp
                else http.get("/api/v1/files", params=args).raise_for_status().json()
            )
            (listed,) = page["results"]
            assert listed == detail
            assert "source_citation" not in listed and "links" not in listed
            assert len(listed.get("source_citations", [])) == expected
            text = json.dumps(listed)
            for banned in ("product_sources", "evidence_", "boards/"):
                assert banned not in text
            if not expected:
                for pin in (
                    first["asset_id"],
                    second["asset_id"],
                    entry()["product_sources"][0]["evidence_sha256"],
                ):
                    assert pin not in text


@pytest.mark.parametrize(
    "change", [{"sku": "C912"}, {"product": "Scope Gamma"}, {"source_rev": "later"}]
)
def test_no_retargeting_even_when_page_bytes_did_not_change(store, client, shared, change):
    reader, _, _, _, manual = shared
    put(store, 0, expected=1, **change)
    run(store, once=True)
    response = (
        client.get("/api/v1/files/" + manual["asset_id"], headers=reader).raise_for_status().json()
    )
    assert [s["sku"] for s in response["source_citations"]] == ["B340"]
    assert "source_citation" not in response


@pytest.mark.parametrize(
    "changes",
    [
        {"related_products": ["Scope Alpha"]},
        {"product": "Scope Alpha"},
        {"sku": "A120"},
        {"subject": None},
        {"source_rev": None},
        {"role": "mainboard"},
        {"aliases": ["Alpha"]},
        {"evidence_path": "boards/a.md"},
        {"evidence_line": 2},
        {"evidence_collection": "products-docs"},
    ],
)
def test_shared_metadata_rejects_implicit_or_conflicting_default(changes):
    with pytest.raises((HTTPException, ValueError)):
        validate("datasheets", "part", {**entry(), **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"sku": "a120"},
        {"sku": "B340/A120"},
        {"sku": "Scope Alpha"},
        {"sku": " "},
        {"evidence_path": "boards/alpha.md"},
        {"evidence_path": "../other.md"},
        {"product": "Scope Alpha"},
        {"evidence_sha256": "ab"},
        {"evidence_line": True},
    ],
)
def test_shared_metadata_rejects_ambiguous_or_incomplete_mapping(changes):
    values = entry()
    values["product_sources"][1].update(changes)
    with pytest.raises((HTTPException, ValueError)):
        validate("datasheets", "part", values)


def test_source_sku_cannot_retarget_other_input_types():
    for raw in (["--from-query", "1"], ["--doc-id", "d", "--revision", "2"], []):
        with pytest.raises(SystemExit, match="2"):
            read.parse([*raw, "--source-sku", "A120"])


@pytest.mark.parametrize("mcp", [False, True])
def test_conflicting_question_filter_must_not_redirect_component_or_fact(store, key, mcp):
    # Both products legitimately use the same part. Its presence is not
    # evidence that an explicit request for product A also names B.
    values = entry()
    for i, source in enumerate(values["product_sources"]):
        spec = BOARDS[i][3] + "\n## 规格参数\n|规格|参数|\n|--|--|\n|电源管理芯片|PB22|\n"
        put(store, i, raw=spec)
        source["evidence_sha256"] = hashlib.sha256(spec.encode()).hexdigest()
    with store.connect() as db, transaction(db):
        publish(db, "datasheets", "part", values, None)
    assert run(store, once=True) == {"ready": 2}
    reader = key(
        scopes=["files.read", "search", "text.read"],
        files_collections=["datasheets"],
        search_collections=["products-docs", "datasheets"],
        text_collections=["products-docs"],
    )
    with service(store, live=True) as http:
        http.headers.update(reader)

        def manual(query, **filters):
            return metadata(
                http, mcp, "find_files", {"q": f"找 {query} 管供电的芯片手册", "filters": filters}
            )

        result = manual("Scope Alpha")
        assert result["outcome"] == "found"
        (row,) = result["results"]
        assert row["source_citation"]["line_start"] == 2
        assert [item["sku"] for item in row["source_citations"]] == ["A120"]
        assert manual("A120", product="Scope Alpha")["results"] == [row]
        for query in ("Scope Beta", "B340"):
            for filters in ({"product": "Scope Alpha"}, {"sku": "A120"}):
                wrong = manual(query, **filters)
                assert wrong["outcome"] == "not_found" and not wrong["results"]
                assert not wrong.get("evidence")
                for mode in ("search", "facts"):
                    args = {"q": f"{query} 的电源管理芯片是什么", "filters": filters}
                    result = (
                        metadata(http, True, mode, args)
                        if mcp
                        else http.post("/api/v1/" + mode, json=args).raise_for_status().json()
                    )
                    assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_upload_cannot_declare_product_sources(client, key):
    writer = key(scopes=["write"], write_collections=["progress"])
    response = client.put(
        "/api/v1/collections/progress/docs/report",
        headers=writer,
        json={
            "markdown": "# Draft",
            "expected_revision": 0,
            "metadata": {"product_sources": entry()["product_sources"]},
        },
    )
    assert response.status_code == 400
    assert "reserved" in response.text


@pytest.mark.parametrize("mcp", [False, True])
def test_manual_lookup_respects_identifiers_across_all_searchable_collections(store, key, mcp):
    model, sku = "Gyro Base v1.2", "S321-V12"
    scope = ["products-docs", "datasheets", "uiflow2-docs"]
    reader = key(scopes=["files.read", "search"], files_collections=scope, search_collections=scope)
    with store.connect() as db, transaction(db):
        board = {"product": model, "sku": sku}
        spec = f"# {model}\n## 规格参数\n|规格|参数|\n|--|--|\n|IMU|ZX240|\n"
        publish(
            db,
            "products-docs",
            "gyro",
            dict(board, path="gyro.md"),
            stage(store, "gyro.md", spec.encode()),
        )
        for chip in ("ZX240", "ZX240B"):
            publish(
                db,
                "datasheets",
                chip,
                dict(board, path=chip + ".pdf", kind="datasheet", subject=chip),
                None,
            )
        guide = {"path": "imu.md", "subject": "IMU"}
        publish(db, "uiflow2-docs", "imu", guide, stage(store, "imu.md", b"# IMU\nGuide"))
    assert run(store, once=True) == {"ready": 2}
    with service(store, live=True) as http:
        http.headers.update(reader)

        def find_manual(q, **filters):
            return metadata(http, mcp, "find_files", {"q": q, "filters": filters})

        for label in (model, sku):
            q = f"找 {label} 的 IMU 数据手册"
            result = find_manual(q)
            assert result["outcome"] == "found" and result["total"] == 1
            assert result["results"][0]["subject"] == "ZX240"
            assert result["evidence"][0]["citation"]["line_start"] == 5
            assert result["evidence"][0]["product"] == model
            for key_name, value in (("subject", "IMU"), ("version", "v7"), ("sku", "S321-V13")):
                assert find_manual(q, **{key_name: value})["outcome"] == "not_found"
            assert find_manual(q + " v7")["outcome"] == "not_found"
            assert find_manual(f"{label} 的 ZX240B 手册")["results"][0]["subject"] == "ZX240B"
            # The named part is not the board's IMU. Do not silently substitute
            # the known IMU or treat another component as evidence for that role.
            assert find_manual(q + " ZX240B")["outcome"] == "not_found"
