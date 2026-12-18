import hashlib
import json

import pytest

from benchmarks.replay_files import service
from kb.client import query as query_client
from kb.client.fetch_original import Failure, find, metadata, parse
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
    page_sha = hashlib.sha256(b"Manual link\n").hexdigest()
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
                "evidence_sha256": page_sha,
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
                assert page_sha not in json.dumps(found)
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


@pytest.mark.parametrize("mcp", [False, True], ids=["http", "mcp"])
def test_same_source_revision_must_not_move_an_old_reference(store, key, mcp):
    reader = key(
        scopes=["files.read", "text.read"],
        files_collections=["schematics"],
        text_collections=["products-docs"],
    )
    limited = key(scopes=["files.read"], files_collections=["schematics"])
    path = "sample/page.md"
    original = b"# Alpha\nDrawing reference\n"
    changed = b"# Alpha\nOther content\nDrawing reference\n"
    original_sha = hashlib.sha256(original).hexdigest()
    changed_sha = hashlib.sha256(changed).hexdigest()

    def page(raw, expected, location=path, doc="board"):
        with store.connect() as db, transaction(db):
            item = publish(
                db,
                "products-docs",
                doc,
                {"path": location, "source_rev": "one", "subject": str(expected)},
                stage(store, location, raw),
                expected=expected,
            )
        assert run(store, once=True) == {"ready": 1}
        return item

    def lead(name, sha=None, number=2, expected=0):
        data = {
            "path": name + ".pdf",
            "kind": "schematic_pdf",
            "source_rev": "one",
            "evidence_path": path,
            "evidence_line": number,
        }
        if sha:
            data["evidence_sha256"] = sha
        with store.connect() as db, transaction(db):
            return publish(db, "schematics", name, data, None, expected=expected)

    page(original, 0)
    legacy = lead("legacy")
    pinned = lead("pinned", original_sha)
    with service(store, True) as http:

        def detail(item):
            row = metadata(http, mcp, "get_original_file", {"asset_id": item["asset_id"]})
            assert "evidence_sha256" not in row
            return row

        def hidden(item):
            row = detail(item)
            assert not any(k.startswith("evidence_") or k == "source_citation" for k in row)
            assert original_sha not in json.dumps(row) and changed_sha not in json.dumps(row)

        query = parse(["find", "--q", "pinned.pdf", *(["--mcp"] if mcp else [])])
        http.headers.update(limited)
        hidden(pinned)
        assert original_sha not in json.dumps(find(http, query))
        options = query_client.parse(["board", "--files", "pinned.pdf", *(["--mcp"] if mcp else [])])
        assert original_sha not in json.dumps(query_client.files(http, options))
        http.headers.update(reader)
        assert detail(legacy)["source_citation"]["sha256"] == original_sha
        assert detail(pinned)["source_citation"]["sha256"] == original_sha
        # Metadata-only updates keep the exact page bytes usable, including legacy references.
        page(original, 1)
        assert detail(legacy)["source_citation"]["revision"] == 2
        assert detail(pinned)["source_citation"]["revision"] == 2
        correction = page(changed, 2)
        hidden(legacy)
        hidden(pinned)
        assert "source_citation" not in find(http, query)["results"][0]
        rebuilt = lead("pinned", changed_sha, 3, 1)
        assert rebuilt["revision"] == 2
        cite = detail(rebuilt)["source_citation"]
        assert cite["sha256"] == changed_sha and cite["asset_id"] == correction["asset_id"]
        assert cite["line_start"] == cite["line_end"] == 3
        assert find(http, query)["results"][0]["source_citation"]["sha256"] == changed_sha
        args = {"asset_id": cite["asset_id"], "line": cite["line_start"]}
        if mcp:
            listing = metadata(http, True, "list_files", {"collection": "schematics"})
            args.update(doc_id=cite["doc_id"], revision=cite["revision"])
            text = metadata(http, True, "read", args)
        else:
            listing = http.get(BASE + "/files", params={"collection": "schematics"}).json()
            url = BASE + f"/docs/{cite['doc_id']}/revisions/{cite['revision']}/text"
            text = http.get(url, params=args).json()
        assert text["text"] == "Drawing reference\n"
        # Both use the same source. Only the reviewed pin resolves this ambiguity.
        linked = [r["asset_id"] for r in listing["results"] if "source_citation" in r]
        assert linked == [rebuilt["asset_id"]]
        assert "evidence_sha256" not in json.dumps(listing)
        hidden(legacy)
        hidden(pinned)
        # Reusing a path on a different document does not remove the old ambiguity.
        page(changed, 3, "sample/old.md")
        page(original, 0, doc="replacement")
        hidden(legacy)
        hidden(rebuilt)
        assert detail(pinned)["source_citation"]["sha256"] == original_sha


def test_user_writes_cannot_supply_source_digest(store, client, key):
    client.headers.update(key(scopes=["write"], write_collections=["progress"]))
    fields = {"evidence_sha256": "1" * 64}
    upload = BASE + "/collections/progress"
    result = client.put(upload + "/docs/entry", json={"markdown": "no", "metadata": fields})
    assert result.status_code == 400 and "reserved" in result.json()["detail"]
    response = client.post(
        upload + "/files", files={"file": ("entry.md", b"no")}, data={"metadata": json.dumps(fields)}
    )
    assert response.status_code == 400 and "reserved" in response.json()["detail"]
    with pytest.raises(Failure) as denied:
        metadata(
            client,
            True,
            "write_document",
            {"collection": "progress", "doc_key": "entry", "markdown": "no", "metadata": fields},
        )
    assert denied.value.report["status"] == 400
    assert not list((store.root / "sources").glob("*/*"))
