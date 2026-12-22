"""Directory pages must reflect current permissions and the full release selection."""

from dataclasses import replace

from kb import files
from kb.access import identify, revoke
from kb.db import Store, advance, transaction
from kb.guide_review import GuideReview
from kb.originals import publish, stage

DOCS = "products-docs"
API = "uiflow2-docs"


def seed(store, collection, *records):
    blob = stage(store, "sample.md", b"sample")
    with store.connect() as db, transaction(db):
        for i, row in enumerate(records):
            publish(db, collection, f"doc{i}", row, blob)
    return blob


def listing(client, headers, *, collection=DOCS, status=200, **options):
    args = {"collection": collection, **options}
    response = client.get("/api/v1/files", params=args, headers=headers)
    rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_files", "arguments": args},
    }
    result = client.post("/mcp", json=rpc, headers=headers).raise_for_status().json()["result"]
    assert response.status_code == status
    assert result["isError"] == (status != 200)
    if status == 200:
        assert response.json() == result["structuredContent"]
        return response.json()
    assert result["structuredContent"]["status"] == status
    assert "results" not in result["structuredContent"] and "results" not in response.json()


def test_order_mixed_pages_and_cursor_grants(store, client, key):
    reader = key(scopes=["files.read"], files_collections=[DOCS, API])
    other = key(scopes=["files.read"], files_collections=[DOCS])
    denied = key(scopes=["files.read"], files_collections=["progress"])
    seed(
        store,
        DOCS,
        {"path": "01.md", "path_in_repo": "A/z.md"},
        {"path": "02.md", "path_in_repo": "A/a.md"},
        {"path": "A/子/extra/deep.md"},
        {"path": "A-other/sibling.md"},
        {"path": "root.md"},
    )
    seed(store, API, {"path": "blocks/unit.md", "path_in_repo": "static/ignored.md"})
    root = listing(client, reader)
    assert [f["name"] for f in root["directories"]] == ["A", "A-other"]
    assert [r["path"] for r in root["results"]] == ["root.md"]
    first = listing(client, reader, path="A/", limit=2)
    assert first["total"] == 3 and first["directories"] == [{"name": "子", "path": "A/子"}]
    assert first["results"][0]["path"] == "01.md"
    args = {"path": "A/", "limit": 2, "cursor": first["next_cursor"]}
    last = listing(client, reader, **args)
    assert last["results"][0]["path"] == "02.md" and last["next_cursor"] is None
    listing(client, other, status=409, **args)
    listing(client, reader, status=409, **(args | {"limit": 1}))
    listing(client, denied, status=403, **args)
    listing(client, reader, path="A/../B", status=400)
    assert listing(client, reader, path="A/子")["directories"][0]["name"] == "extra"
    assert listing(client, reader, collection=API)["directories"][0]["name"] == "blocks"


def test_filter_before_grouping_across_paths_and_pinned_releases(store, client, key):
    reader = key(scopes=["files.read"], files_collections=[DOCS])
    old, new = "a" * 40, "b" * 40
    common = {"product": "Sample", "family": "release"}
    earlier = {"author_id": "first", "doc_date": "2025-01-01", "commit": old}
    seed(
        store,
        DOCS,
        common | earlier | {"path": "old/a.md", "version": "1"},
        common | {"path": "current/b.md", "version": "2", "author_id": "second", "commit": new},
        earlier | {"path": "other/c.md", "is_current": False},
    )
    assert listing(client, reader, path="old")["total"] == 0
    assert listing(client, reader, commit=old)["total"] == 2
    assert listing(client, reader, author="first")["directories"] == [{"name": "old", "path": "old"}]
    assert listing(client, reader, doc_date="2025-01-01")["total"] == 1
    assert listing(client, reader, commit=new, author="first")["total"] == 0
    listing(client, reader, doc_date="invalid", status=400)
    assert listing(client, reader)["directories"] == [{"name": "current", "path": "current"}]
    # Legacy display names remain ambiguous across directories.
    with store.connect() as db, transaction(db):
        db.execute("""UPDATE assets SET metadata=json_set(metadata,'$.author','same')""")
        advance(db, collection=DOCS)
    listing(client, reader, path="old", author="same", status=400)


def test_code_head_switch_never_reuses_pinned_paths(store, admin, client, key):
    collection = "code:Sample"
    old, new = "a" * 40, "b" * 40
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES(?,'sync')", (collection,))
    reader = key(scopes=["files.read"], files_collections=[collection])
    source = {"kind": "source_code", "repo": "Sample", "path_in_repo": "src/module.py"}
    seed(store, collection, *(source | {"commit": c, "path": c + "/module.py"} for c in (old, new)))
    for head, pinned in ((old, new), (new, old)):
        with store.connect() as db, transaction(db):
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("head:" + collection, head))
            advance(db, collection=collection)
        args = {"collection": collection, "path": "src"}
        (row,) = listing(client, reader, **args)["results"]
        assert row["commit"] == head and row["is_current"]
        (other,) = listing(client, reader, commit=pinned, **args)["results"]
        assert other["commit"] == pinned and not other["is_current"]
        assert listing(client, reader, **args)["results"] == [row]


def test_index_growth_depends_on_source_parents_not_queries(store, key, monkeypatch):
    reader = key(scopes=["files.read"], files_collections=[DOCS])
    root = "static/zh_CN"
    path = root + "/notes.md"
    blob = seed(store, DOCS, {"path": path}, {"path": root + "/more.md"})
    original = files.filter_assets
    builds = []

    def count(rows, filters):
        if not filters:
            builds.append(len(rows))
        return original(rows, filters)

    monkeypatch.setattr(files, "filter_assets", count)
    with store.connect() as db:
        user = identify(db, token=reader["Authorization"].split()[1])

        def get(source=store, name=root):
            return files.directory(source, db, user, files.Directory(collection=DOCS, path=name))

        assert get()["total"] == 2
        for i in range(30):
            assert get(name=f"missing/{i}")["total"] == 0
        assert builds == [2]
        assert store.catalog["directories"][DOCS].parents == (root,)
        changed = replace(store, guide_review=GuideReview({path: {blob.sha256: "wrong_link"}}))
        assert get(changed)["results"][-1]["guide_notice"] == "wrong_link"
        assert "guide_notice" not in get()["results"][-1]
        for counter in ("index_generation", "catalog_generation"):
            with transaction(db):
                advance(db, counter, collection="progress")
            get()
        with transaction(db):
            db.execute("UPDATE settings SET v=hex(randomblob(32)) WHERE k='cursor_secret'")
        get()
        assert builds == [2] * 6


def test_sync_during_page_retries_and_expires_old_cursor(store, client, key, monkeypatch):
    reader = key(scopes=["files.read"], files_collections=[DOCS])
    blob = seed(store, DOCS, {"path": "a.md"}, {"path": "b.md"})
    cursor = listing(client, reader, limit=1)["next_cursor"]
    sync = Store(store.root)
    page = files.page
    generations = []

    def replace_during_page(db, user, query, generation, rows):
        result = page(db, user, query, generation, rows)
        generations.append(generation)
        if len(generations) == 1:
            with sync.connect() as other, transaction(other):
                publish(other, DOCS, "doc0", {"path": "moved/a.md"}, blob, expected=1)
        return result

    monkeypatch.setattr(files, "page", replace_during_page)
    result = listing(client, reader)
    assert generations[0] < generations[1] == generations[2]
    assert result["directories"] == [{"name": "moved", "path": "moved"}]
    assert [r["path"] for r in result["results"]] == ["b.md"]
    assert listing(client, reader, path="moved")["results"][0]["revision"] == 2
    listing(client, reader, limit=1, cursor=cursor, status=409)


def test_warm_page_rechecks_revocation_before_disclosure(store, client, key, monkeypatch):
    reader = key(scopes=["files.read"], files_collections=[DOCS])
    seed(store, DOCS, {"path": "visible.md"})
    assert listing(client, reader)["total"] == 1
    page = files.page

    def revoke_while_paging(db, user, *args):
        with store.connect() as other, transaction(other):
            revoke(other, "local", user.id)
        return page(db, user, *args)

    monkeypatch.setattr(files, "page", revoke_while_paging)
    response = client.get("/api/v1/files", params={"collection": DOCS}, headers=reader)
    assert response.status_code == 401 and "visible.md" not in response.text
