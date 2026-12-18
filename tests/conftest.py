import pytest
from fastapi.testclient import TestClient

from kb.access import bootstrap
from kb.app import create_app
from kb.db import Store


def bearer(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "db")


@pytest.fixture
def admin(store):
    return bearer(bootstrap(store)["token"])


@pytest.fixture
def client(store, admin):
    with TestClient(create_app(store)) as client:
        yield client


@pytest.fixture
def key(client, admin):
    def create(**policy):
        response = client.post("/api/v1/admin/keys", headers=admin, json={"name": "tester", **policy})
        assert response.status_code == 201, response.text
        return bearer(response.json()["token"])

    return create
