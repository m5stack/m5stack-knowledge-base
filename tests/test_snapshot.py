from kb.db import Store, transaction
from kb.originals import publish, stage
from kb.worker import run


def test_shared_manifest_never_reuses_grants_or_old_revisions(store, client, key, admin):
    open_reader = key(
        scopes=["search", "files.read"],
        files_collections=["products-docs", "progress"],
        search_collections=["products-docs"],
    )
    snippet = key(scopes=["search"], search_collections=["products-docs"])
    limited = key(scopes=["files.read"], files_collections=["progress"])
    writer = key(scopes=["write"], write_collections=["progress"])
    url = "/api/v1/files/search"

    def lookup(who):
        return client.post(url, headers=who, json={"filters": {"filename": "guide.md"}}).json()

    other = Store(store.root)
    raw = (
        b"# Document\n## Specifications\n| Specification | Parameter |\n|---|---|\n| Flash | 321 MB |\n"
    )
    meta = {"path": "guide.md", "product": "Scout7"}
    with other.connect() as db, transaction(db):
        publish(db, "products-docs", "one", meta, stage(other, "guide.md", raw))
    assert lookup(open_reader)["results"][0]["parse_status"] == "pending"
    assert lookup(limited)["results"] == []
    assert run(other, once=True) == {"ready": 1}
    public = lookup(open_reader)["results"][0]
    assert public["parse_status"] == "ready"

    def ask(identity):
        return client.post("/api/v1/search", headers=identity, json={"q": "Scout7 Flash"}).json()

    assert "links" in ask(open_reader)["results"][0]["citation"]
    assert "links" not in ask(snippet)["results"][0]["citation"]
    receipt = client.put(
        "/api/v1/collections/progress/docs/current",
        headers=writer,
        json={"markdown": "hello", "metadata": {"path": "guide.md"}},
    ).json()
    assert lookup(open_reader)["outcome"] == "ambiguous"
    assert lookup(limited)["results"][0]["doc_id"] == receipt["doc_id"]
    assert (
        client.delete(
            "/api/v1/admin/docs/" + receipt["doc_id"], headers={**admin, "If-Match": '"1"'}
        ).status_code
        == 200
    )
    assert lookup(limited)["results"] == []
    assert lookup(open_reader)["results"] == [public]
    identifier = client.get("/api/v1/me", headers=open_reader).json()["id"]
    client.post("/api/v1/admin/keys/" + identifier + "/revoke", headers=admin).raise_for_status()
    assert client.post(url, headers=open_reader, json={"q": "guide.md"}).status_code == 401
    assert client.get(public["links"]["original"], headers=open_reader).status_code == 401


def test_refresh_inflight_metadata_or_stop_during_continuous_change(store, client, key, monkeypatch):
    from kb import files
    from kb.db import advance

    reader = key(scopes=["files.read"], files_collections=["products-docs"])
    meta = {"path": "guide.md", "product": "Scout7"}
    with store.connect() as db, transaction(db):
        publish(db, "products-docs", "one", meta, stage(store, "guide.md", b"first"))
    original = files.select_files
    attempts = []

    def change(rows, request):
        attempts.append(len(rows))
        result = original(rows, request)
        if len(attempts) == 1:
            with store.connect() as other, transaction(other):
                publish(
                    other,
                    "products-docs",
                    "one",
                    meta,
                    stage(store, "guide.md", b"changed"),
                    expected=1,
                )
        return result

    url = "/api/v1/files/search"
    body = {"filters": {"filename": "guide.md"}}
    monkeypatch.setattr(files, "select_files", change)
    r = client.post(url, headers=reader, json=body).raise_for_status().json()
    assert attempts == [1, 1] and r["results"][0]["revision"] == 2
    assert client.get(r["results"][0]["links"]["original"], headers=reader).content == b"changed"

    def invalidate(rows, request):
        attempts.append(len(rows))
        with store.connect() as other, transaction(other):
            advance(other)
        return original(rows, request)

    attempts.clear()
    monkeypatch.setattr(files, "select_files", invalidate)
    response = client.post(url, headers=reader, json=body)
    assert response.status_code == 409 and len(attempts) == 3
    assert "results" not in response.json()


def test_retry_checks_revoke_even_on_empty_index(store, client, key, monkeypatch):
    from kb import knowledge
    from kb.access import revoke
    from kb.db import advance

    reader = key(scopes=["search"], search_collections=["products-docs"])
    who = client.get("/api/v1/me", headers=reader).json()["id"]
    query = knowledge.query
    attempts = []

    def change(*args, **kwargs):
        attempts.append(True)
        result = query(*args, **kwargs)
        with store.connect() as other, transaction(other):
            advance(other, "index_generation")
            if len(attempts) == 2:
                revoke(other, "local", who)
        return result

    monkeypatch.setattr(knowledge, "query", change)
    r = client.post("/api/v1/search", headers=reader, json={"q": "Scout7 Flash"})
    assert len(attempts) == 2 and r.status_code == 401 and "results" not in r.json()


def test_scope_hints_never_extend_the_lifetime_of_changed_rows(store, admin):
    from kb.db import advance
    from kb.files import by_collection
    from kb.worker import reindex

    other = Store(store.root)

    def add(name, key, rev=0):
        path = key + ".md"
        with other.connect() as db, transaction(db):
            publish(
                db,
                name,
                key,
                {"path": path},
                stage(other, path, f"# {key} {rev}".encode()),
                expected=rev,
            )

    def view(*names):
        with store.connect() as db:
            return by_collection(store, db, names, indexed=True)

    product = "products-docs"
    api = "uiflow2-docs"
    add(product, "item")
    add(api, "guide")
    first = view(product)
    empty = view("schematics")
    joined = view(product, api)
    assert [r["parse_status"] for r in joined] == ["pending", "pending"]
    assert run(other, once=True) == {"ready": 2}
    ready = view(product)
    assert first is not ready and ready[0]["parse_status"] == "ready"
    assert joined is not view(product, api) and view("schematics") is empty
    with other.connect() as db, transaction(db):
        assert reindex(db, "local", collection=api) == 1
    assert view(product) is ready
    assert view(product, api)[1]["parse_status"] == "pending"
    assert run(other, once=True) == {"ready": 1}
    assert view(product, api)[1]["parse_status"] == "ready"
    assert view(product) is ready
    add(api, "guide", 1)
    assert view(product, api)[1]["revision"] == 2
    assert view(product) is ready
    add(product, "item", 1)
    assert view(product)[0]["revision"] == 2
    assert joined[0]["revision"] == 1
    with other.connect() as db, transaction(db):
        # Simulate an uninstrumented, older writer mixed with new writes.
        db.execute("UPDATE documents SET deleted_at='now' WHERE collection=?", (product,))
        advance(db)
    add(api, "guide", 2)
    assert not view(product)
    assert view("schematics") is not empty


def test_staff_terms_are_dropped_on_index_and_catalog_changes(store, admin):
    from kb import portal
    from kb.db import advance
    from kb.files import by_collection

    def access():
        with store.connect() as db:
            by_collection(store, db, [portal.COLLECTION])
        return portal.document_index(store)

    for generation in ("index_generation", "catalog_generation"):
        terms = access()
        terms("old", "旧版本")
        assert access() is terms
        with store.connect() as db, transaction(db):
            advance(db, generation, collection=portal.COLLECTION)
        assert access() is not terms
        assert not access().rows
