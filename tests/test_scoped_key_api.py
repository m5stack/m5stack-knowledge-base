"""Exercise the documented administrator and reader requests against a temporary library."""

from tests.test_models import DOC, PRODUCTS, seed

KEYS = "/api/v1/admin/keys"
OPERATION = "/api/v1/admin/key-operation"
SEARCH = "/api/v1/search"
POLICY = {
    "name": "product-reader",
    "scopes": ["search", "text.read"],
    "search_collections": [PRODUCTS],
    "text_collections": [PRODUCTS],
}


def text_url(item):
    return f"/api/v1/docs/{item['doc_id']}/revisions/{item['revision']}/text"


def test_product_reader_access_and_revocation(client, store, admin):
    product = seed(store)
    other = seed(store, DOC.replace("7.1g", "9.8g"), key="other", collection="uiflow2-docs")
    created = client.post(KEYS, headers=admin, json=POLICY)
    assert created.status_code == 201
    issued = created.json()
    reader = {"Authorization": "Bearer " + issued["token"]}
    profile = client.get("/api/v1/me", headers=reader).raise_for_status().json()
    assert profile["id"] == issued["id"]
    assert {field: profile[field] for field in POLICY} == POLICY
    assert profile["collections"] == [{"id": PRODUCTS, "channel": "sync"}]
    for field in ("files_collections", "write_collections", "write_docs", "write_prefixes"):
        assert profile[field] == []

    query = {"q": "Board Seven 产品重量", "retrieval": "local"}
    for body in (query, {**query, "collections": [PRODUCTS]}):
        result = client.post(SEARCH, headers=reader, json=body).raise_for_status().json()
        refs = [row["citation"] for row in result["results"]]
        assert {ref["asset_id"] for ref in refs} == {product["asset_id"]}
        assert all("links" not in ref for ref in refs)
    section = client.get(text_url(product), headers=reader).raise_for_status().json()
    assert "7.1g" in section["text"]
    for collections in (["uiflow2-docs"], [PRODUCTS, "uiflow2-docs"]):
        denied = client.post(SEARCH, headers=reader, json={**query, "collections": collections})
        assert denied.status_code == 403
    assert client.get(text_url(other), headers=reader).status_code == 404
    original = f"/api/v1/files/{product['asset_id']}/original"
    assert client.get(original, headers=reader).status_code == 403
    write_url = "/api/v1/collections/progress/docs/new"
    assert client.put(write_url, headers=reader, json={"markdown": "draft"}).status_code == 403
    assert client.get(KEYS, headers=reader).status_code == 403
    assert client.post(KEYS, headers=reader, json=POLICY).status_code == 403

    revoke = f"{KEYS}/{issued['id']}/revoke"
    assert client.post(revoke, headers=admin).raise_for_status().json()["status"] == "revoked"
    assert client.get("/api/v1/me", headers=reader).status_code == 401
    assert client.post(SEARCH, headers=reader, json=query).status_code == 401
    assert client.get(text_url(product), headers=reader).status_code == 401


def test_product_reader_receipt_never_reissues_token(client, admin):
    headers = {**admin, "Idempotency-Key": "product-reader-1"}
    created = client.post(KEYS, headers=headers, json=POLICY)
    assert created.status_code == 201
    issued = created.json()
    assert issued["token"]
    receipt = {"id": issued["id"], "status": "committed"}
    for response in (
        client.get(OPERATION, headers=headers),
        client.post(KEYS, headers=headers, json=POLICY),
    ):
        assert response.status_code == 200
        assert response.json() == receipt
    changed = {**POLICY, "text_collections": ["progress"]}
    assert client.post(KEYS, headers=headers, json=changed).status_code == 409
    listing = client.get(KEYS, headers=admin).raise_for_status().json()["results"]
    assert [row["id"] for row in listing if row["name"] == POLICY["name"]] == [issued["id"]]
    assert all("token" not in row for row in listing)
