from benchmarks.replay_files import service
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run

BASE = "/api/v1"


def test_product_page_projection_uses_its_own_grants_and_snapshot(store, key, admin):
    limited = key(scopes=["files.read"], files_collections=["datasheets"])
    with_text = key(
        scopes=["files.read", "text.read"],
        files_collections=["datasheets"],
        text_collections=["products-docs"],
    )
    combined = key(
        scopes=["files.read", "search"],
        files_collections=["datasheets"],
        search_collections=["products-docs"],
    )
    page_path = "products/board.md"
    with store.connect() as db, transaction(db):
        page = publish(
            db,
            "products-docs",
            "board",
            {"path": page_path, "source_rev": "batch-1"},
            stage(store, page_path, b"Manual link\n"),
        )
        manual = publish(
            db,
            "datasheets",
            "chip",
            {
                "path": "chip.pdf",
                "source_rev": "batch-1",
                "kind": "datasheet",
                "evidence_path": page_path,
                "evidence_line": 1,
            },
            None,
        )
        different = publish(
            db,
            "datasheets",
            "other",
            {
                "path": "other.pdf",
                "source_rev": "batch-2",
                "kind": "datasheet",
                "evidence_path": page_path,
                "evidence_line": 1,
            },
            None,
        )
    with service(store, live=True) as http:
        url = BASE + "/files/" + manual["asset_id"]
        body = {"collections": ["datasheets"], "filters": {"filename": "chip.pdf"}}

        def project_all(identity):
            found = http.post(BASE + "/files/search", headers=identity, json=body).json()["results"][0]
            if identity != with_text:
                assert "source_citation" not in found
            assert found == http.get(url, headers=identity).json()
            directory = http.get(BASE + "/files", params={"collection": "datasheets"}, headers=identity)
            assert found in directory.json()["results"]
            for name, arguments in (
                ("find_files", body),
                ("list_files", {"collection": "datasheets"}),
                ("get_original_file", {"asset_id": manual["asset_id"]}),
            ):
                result = http.post(
                    "/mcp",
                    headers=identity,
                    json={
                        "id": 1,
                        "jsonrpc": "2.0",
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                ).json()["result"]["structuredContent"]
                assert found in result.get("results", [result])
            return {k: v for k, v in found.items() if k.startswith("evidence_")}

        assert project_all(limited) == {}
        assert "source_citation" not in http.get(url, headers=with_text).json()
        assert run(store, once=True)["ready"] == 1
        assert project_all(combined) == {"evidence_line": 1, "evidence_collection": "products-docs"}
        assert project_all(with_text) == {"evidence_line": 1, "evidence_collection": "products-docs"}
        citation = http.get(url, headers=with_text).json()["source_citation"]
        assert citation["doc_id"] == page["doc_id"] and citation["asset_id"] == page["asset_id"]
        assert citation["source_rev"] == "batch-1" and citation["revision"] == 1
        assert citation["line_start"] == citation["line_end"] == 1
        http.patch(
            BASE + "/admin/collections/products-docs", headers=admin, json={"show_path": True}
        ).raise_for_status()
        assert project_all(combined) == {
            "evidence_line": 1,
            "evidence_path": page_path,
            "evidence_collection": "products-docs",
        }
        assert project_all(limited) == {}
        other = http.get(BASE + "/files/" + different["asset_id"], headers=combined).json()
        assert "evidence_line" not in other and "evidence_path" not in other
        assert (
            "source_citation"
            not in http.get(BASE + "/files/" + different["asset_id"], headers=with_text).json()
        )
        http.delete(
            BASE + "/admin/docs/" + page["doc_id"], headers={**admin, "If-Match": '"1"'}
        ).raise_for_status()
        assert project_all(combined) == {}
        assert "source_citation" not in http.get(url, headers=with_text).json()


def test_no_blob_written_for_sync_or_rules_channel(client, store, key):
    writer = key(scopes=["write"], write_collections=["products-docs", "rules"])
    for collection in ("products-docs", "rules"):
        request = client.put(
            BASE + "/collections/" + collection + "/docs/first",
            headers=writer,
            json={"markdown": "rejected"},
        )
        assert request.status_code == 403
    assert not list((store.root / "sources").glob("*/*"))
