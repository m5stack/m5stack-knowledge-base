import json

from benchmarks.replay_files import run as replay
from kb import knowledge
from kb.importer import Source, sync
from kb.originals import lookup
from kb.worker import claim, ensure_index, finish, process, run

UPDATE = "/api/v1/collections/progress/docs/spec"
FACTS = "/api/v1/facts"
FIND = "/api/v1/files/search"
SPEC = "# Scout7\n## 规格参数\n|规格|参数|\n|--|--|\n|Flash|{} MB|\n|电源管理芯片|PX2238|\n"


def edit(client, user, n, **metadata):
    return (
        client.put(
            UPDATE,
            headers=user,
            json={
                "markdown": SPEC.format(n * 8),
                "expected_revision": n - 1,
                "metadata": {"product": "Scout7", **metadata},
            },
        )
        .raise_for_status()
        .json()
    )


def facts(client, user):
    return client.post(FACTS, headers=user, json={"q": "Scout7 Flash"}).raise_for_status().json()


def text_url(row):
    return f"/api/v1/docs/{row['doc_id']}/revisions/{row['revision']}/text"


def test_out_of_order_and_separate_grants(store, client, key, admin):
    writer = key(scopes=["write"], write_collections=["progress"])
    reader = key(scopes=["search"], search_collections=["progress"])
    text = key(scopes=["text.read"], text_collections=["progress"])
    ensure_index(store)
    one = edit(client, writer, 1)
    assert not facts(client, reader)["results"]
    assert run(store, once=True) == {"ready": 1}
    row = facts(client, reader)["results"][0]
    assert "8 MB" in row["value"] and row["citation"]["line_start"] == 5
    assert "links" not in row["citation"] and "path" not in row["citation"]
    assert client.get(text_url(one), headers=reader).status_code == 403
    assert client.post(FACTS, headers=text, json={"q": "Scout7 Flash"}).status_code == 403
    with store.connect() as db:
        two = edit(client, writer, 2)
        ticket = claim(db)
        pending = knowledge.parse(lookup(db, two["asset_id"]), SPEC.format(16).encode())
        assert not facts(client, reader)["results"]
        three = edit(client, writer, 3)
        assert process(store, db, claim(db)) == "ready"
        assert finish(store, db, ticket, pending) == "superseded"
        item = facts(client, reader)["results"][0]
        assert item["value"] == "24 MB" and item["citation"]["asset_id"] == three["asset_id"]
        assert client.get(text_url(one), headers=text).json()["text"] == SPEC.format(8)
        assert client.get(text_url(two), headers=text).status_code == 409
        assert client.get(text_url(three), headers=text).json()["text"] == SPEC.format(24)
        reindex = "/api/v1/admin/reindex"
        assert client.post(reindex, headers=admin, json={}).json() == {"queued": 1}
        stale = claim(db)
        client.post(reindex, headers=admin, json={}).raise_for_status()
        assert process(store, db, stale) == "superseded"
        assert run(store, once=True) == {"ready": 1}
        assert facts(client, reader)["results"][0] == item
        client.post(reindex, headers=admin, json={}).raise_for_status()
        late = claim(db)
        url = "/api/v1/admin/docs/" + one["doc_id"]
        assert client.delete(url, headers={**admin, "If-Match": '"3"'}).status_code == 200
        assert process(store, db, late) == "superseded"
        assert client.get(text_url(one), headers=text).status_code == 404
        assert not facts(client, reader)["results"]


def test_hop_is_scoped_and_requires_verifiable_relationship(store, client, key, tmp_path):
    editor = key(scopes=["write"], write_collections=["progress"])
    both = key(
        scopes=["files.read", "search"],
        files_collections=["datasheets"],
        search_collections=["progress"],
    )
    only = key(scopes=["files.read"], files_collections=["datasheets"])
    edit(client, editor, 1)
    source = Source(
        collection="datasheets",
        source="demo",
        source_rev="1",
        connector="references",
        entries=[
            {
                "path": part + ".pdf",
                "metadata": {"kind": "datasheet", "subject": part, "product": model},
            }
            for part, model in (("PX2238", "Scout7"), ("PX2238X", "Scout7"), ("PX2238-ALT", "Scout8"))
        ],
    )
    sync(store, source, tmp_path)
    run(store, once=True)
    body = {"q": "找 Scout7 管供电的芯片手册", "collections": ["datasheets"]}

    def search(user, **params):
        return client.post(FIND, headers=user, json={**body, **params})

    result = search(both).json()
    assert result["outcome"] == "found" and result["results"][0]["subject"] == "PX2238"
    assert result["results"][0]["availability"] == "reference_only"
    assert result["evidence"][0]["citation"]["line_start"] == 6
    assert "links" not in json.dumps(result)
    assert search(only).json()["outcome"] == "not_found"
    assert "evidence" not in search(only).json()
    assert search(both, evidence_collections=["products-docs"]).status_code == 403
    assert search(both, filters={"version": "v8.0"}).json()["outcome"] == "not_found"
    assert search(both, filters={"filename": "missing.pdf"}).json()["outcome"] == "not_found"
    assert search(both, filters={"product": "Scout8"}).json()["outcome"] == "not_found"
    assert search(both, q="找 Scout7 管供电的芯片手册 v8.0").json()["outcome"] == "not_found"

    for suffix in ("？手册也给我", "，再给我它的数据手册", "，顺便把手册发给我"):
        payload = {"q": "Scout7 的电源管理芯片是什么" + suffix}
        packet = client.post("/api/v1/search", headers=both, json=payload).raise_for_status().json()
        assert packet["results"][0]["value"] == "PX2238"
        assert packet["files"]["outcome"] == "found"
        assert [r["subject"] for r in packet["files"]["results"]] == ["PX2238"]
        assert packet["files"]["evidence"][0]["citation"]["line_start"] == 6
        assert "links" not in json.dumps(packet)
        assert client.post("/api/v1/search", headers=only, json=payload).status_code == 403


def test_bad_pdf_and_lost_index_leave_catalog_usable(store, client, key):
    user = key(
        scopes=["search", "write", "files.read"],
        search_collections=["progress"],
        write_collections=["progress"],
        files_collections=["progress"],
    )
    edit(client, user, 1)
    raw = b"%PDF-1.7\nbroken\n%%EOF"
    uploaded = client.post(
        "/api/v1/collections/progress/files", headers=user, files={"file": ("bad.pdf", raw)}
    )
    assert uploaded.status_code == 202
    assert run(store, once=True) == {"failed": 1, "ready": 1}
    (store.root / "index.sqlite").unlink()
    assert facts(client, user)["degraded"] == "index_unavailable"
    bad = client.post(FIND, headers=user, json={"q": "bad.pdf"}).json()["results"][0]
    assert bad["parse_status"] == "failed"
    assert client.get(bad["links"]["original"], headers=user).content == raw


def test_both_protocols():
    report = replay(live=True)
    assert report["passed"]
    assert report["protocols"]["mcp"]["cases_passed"] == 18


def test_uploaded_pdf_uses_physical_pages_without_media(store, client, key):
    from tests.test_knowledge import _pdf

    user = key(
        scopes=["write", "search"], write_collections=["progress"], search_collections=["progress"]
    )
    client.post(
        "/api/v1/collections/progress/files",
        headers=user,
        files={"file": ("Manual.pdf", _pdf(["alpha start", "beta middle", "gamma end"]))},
        data={"metadata": json.dumps({"product": "Kale"})},
    ).raise_for_status()
    assert run(store, once=True) == {"ready": 1}

    def search(q):
        return (
            client.post(
                "/api/v1/search",
                headers=user,
                json={"q": q, "limit": 1, "retrieval": "local"},
            )
            .raise_for_status()
            .json()
        )

    for q in (
        "Kale PDF 第2页的原文",
        "Page 2 of Manual.pdf",
        "Manual.pdf 第2页是否包含 beta",
        "Manual.pdf 第2页是否包含 “beta”",
        "Manual.pdf 第2页是否提到 beta middle？",
    ):
        result = search(q)
        assert result["outcome"] == "found"
        (hit,) = result["results"]
        assert hit["citation"]["page"] == 2 and "beta middle" in hit["snippet"]
    for q in (
        "Kale PDF 第20页的 alpha",
        "Kale PDF 第2页是否包含 alpha",
        "Page 1 of Missing.pdf",
        "Manual.pdf 第2页是否包含 delta",
        "Manual.pdf 第2页是否包含 bet",
        "Manual.pdf 第2页是否包含 beta 和 gamma",
        "Manual.pdf 第2页 K999 是否包含 beta",
    ):
        result = search(q)
        assert result["outcome"] == "insufficient_evidence" and not result["results"]


def test_revision_is_strict_and_fits_sqlite(store, client, key, admin):
    user = key(
        scopes=["write", "text.read"], write_collections=["progress"], text_collections=["progress"]
    )
    item = edit(client, user, 1)
    assert run(store, once=True) == {"ready": 1}
    doc = item["doc_id"]
    for revision, status in (
        (1, 200),
        (2**63 - 1, 404),
        (2**63, 400),
        (0, 400),
        (True, 400),
        ("1", 400),
        (1.0, 400),
    ):
        pin = {"doc_id": doc, "revision": revision}
        assert client.post("/api/v1/search", headers=user, json={"read": pin}).status_code == status
        if type(revision) is int:
            path = f"/api/v1/docs/{doc}/revisions/{revision}/text"
            assert client.get(path, headers=user).status_code == status
        if status == 400:
            assert (
                client.post(
                    f"/api/v1/admin/docs/{doc}/rollback",
                    headers=admin,
                    json={"revision": revision, "expected_revision": 1},
                ).status_code
                == 400
            )


def test_text_offset_cannot_cite_past_end(store, client, key):
    user = key(
        scopes=["write", "text.read"], write_collections=["progress"], text_collections=["progress"]
    )
    item = edit(client, user, 1)
    assert run(store, once=True) == {"ready": 1}
    url = text_url(item)
    info = client.get(url, headers=user).json()
    assert client.get(url, headers=user, params={"offset": 999}).status_code == 400
    assert (
        client.get(url, headers=user, params={"line": info["citation"]["line_end"] + 1}).status_code
        == 400
    )
    assert client.get(url, headers=user, params={"offset": info["total"]}).json()["text"] == ""


def test_component_cursor_expires_after_index_only_change(store, client, key, tmp_path):
    from kb.db import generation

    editor = key(scopes=["write"], write_collections=["progress"])
    reader = key(
        scopes=["files.read", "search"],
        files_collections=["datasheets"],
        search_collections=["progress"],
    )
    edit(client, editor, 1)
    source = Source(
        collection="datasheets",
        source="demo",
        source_rev="1",
        connector="references",
        entries=[
            {
                "path": f"{name}.pdf",
                "metadata": {"kind": "datasheet", "subject": "PX2238", "product": "Scout7"},
            }
            for name in ("manual", "reference")
        ],
    )
    sync(store, source, tmp_path)
    run(store, once=True)
    client.put(
        UPDATE + "-other",
        headers=editor,
        json={
            "markdown": SPEC.format(8).replace("PX2238", "PX9000"),
            "expected_revision": 0,
            "metadata": {"product": "Scout7"},
        },
    ).raise_for_status()
    body = {
        "q": "找 Scout7 管供电的芯片手册",
        "collections": ["datasheets"],
        "limit": 1,
        "selection": "list",
    }
    with store.connect() as db:
        before = generation(db)
        first = client.post(FIND, headers=reader, json=body).raise_for_status().json()
        assert first["total"] == 2 and first["next_cursor"]
        next_page = {**body, "cursor": first["next_cursor"]}
        second = client.post(FIND, headers=reader, json=next_page).raise_for_status().json()
        assert first["results"][0]["path"] != second["results"][0]["path"]
        assert run(store, once=True) == {"ready": 1}
        after = generation(db)
        assert before.catalog == after.catalog and before.index < after.index
        assert client.post(FIND, headers=reader, json=body).json()["total"] == 0
        assert client.post(FIND, headers=reader, json=next_page).status_code == 409
