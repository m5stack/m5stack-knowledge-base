"""The API can retain an idle WAL connection, never a read snapshot or a grant."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from kb.app import create_app


def test_manifest_wal_survives_requests_but_allows_checkpoints_and_shutdown(store, admin):
    with TestClient(create_app(store)) as client:
        assert client.get("/api/v1/me", headers=admin).status_code == 200
        assert client.get("/api/v1/me").status_code == 401
        # Audits are still committed per request. No request connection is open here.
        assert (store.root / "manifest.sqlite-wal").stat().st_size > 0
        with store.connect() as db:
            db.execute("PRAGMA busy_timeout=0")
            results = db.execute("SELECT result FROM audit ORDER BY id DESC LIMIT 2")
            assert [r[0] for r in results] == [401, 200]
            assert tuple(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()) == (0, 0, 0)
            # Health must use its own connection and the current schema version.
            db.execute("PRAGMA user_version=2")
            assert client.get("/healthz").status_code == 503
            db.execute("PRAGMA user_version=1")
            assert client.get("/healthz").status_code == 200

    with store.connect() as db:
        db.execute("PRAGMA busy_timeout=0")
        # Changing journal mode requires the last WAL connection to have closed.
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"


@pytest.mark.parametrize("damaged", [False, True])
def test_missing_or_damaged_manifest_is_never_created_or_repaired_at_startup(store, damaged):
    path = store.root / "manifest.sqlite"
    if damaged:
        store.root.mkdir()
        path.write_bytes(b"invalid manifest" * 32)
    with TestClient(create_app(store), raise_server_exceptions=False) as client:
        assert client.get("/healthz").status_code >= 500
    if damaged:
        assert path.read_bytes() == b"invalid manifest" * 32
    else:
        assert not path.exists()


def test_busy_manifest_at_startup_does_not_disable_health_checks(store, admin):
    with ExitStack() as locks:
        writer = locks.enter_context(store.connect())
        writer.execute("PRAGMA locking_mode=EXCLUSIVE")
        writer.execute("BEGIN EXCLUSIVE")
        with TestClient(create_app(store)) as client:
            locks.close()
            assert client.get("/healthz").status_code == 200
            assert client.get("/api/v1/me", headers=admin).status_code == 200
