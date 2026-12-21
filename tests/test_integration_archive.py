"""Exercise authorized distribution through browser sessions, Bearer and installed layouts."""

import hashlib
import io
import json
import shutil
import ssl
import stat
import tomllib
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest

from kb import integration
from kb.access import revoke
from kb.app import create_app
from kb.db import transaction
from tests.test_agent_setup import DRAWING, QUESTION, READER, Trial, https_service

ROOT = Path(__file__).resolve().parents[1]
ROUTE = "/api/v1/integrations/skill.zip"
NAME = "m5stack-knowledge-base"
FILES = {
    "AGENT-SETUP.md": "docs/AGENT-SETUP.md",
    f"{NAME}/SKILL.md": f"skills/{NAME}/SKILL.md",
    f"{NAME}/agents/openai.yaml": f"skills/{NAME}/agents/openai.yaml",
    f"{NAME}/scripts/mcp_client.py": f"skills/{NAME}/scripts/mcp_client.py",
}


def register(app, store):
    if not any(getattr(route, "path", None) == ROUTE for route in app.routes):
        integration.register_integration(app, store)


@pytest.fixture
def portal(client, store):
    register(client.app, store)
    return client


def verify(response):
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == f'attachment; filename="{NAME}.zip"'
    assert "no-store" in response.headers["cache-control"]
    data = response.content
    assert 0 < len(data) == int(response.headers["content-length"]) <= 1024**2
    sha = hashlib.sha256(data).hexdigest()
    assert response.headers["x-content-sha256"] == sha
    assert response.headers["etag"] == f'"{sha}"'
    with ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == list(FILES)
        for entry in archive.infolist():
            assert stat.S_ISREG(entry.external_attr >> 16)
            assert not entry.extra and not entry.comment
            assert archive.read(entry) == (ROOT / FILES[entry.filename]).read_bytes()
    return data


def test_download_requires_effective_grant_and_observes_session_revocation(portal, key, admin, store):
    assert portal.get(ROUTE).status_code == 401
    for denied in (
        admin,
        key(scopes=["files.read", "search"]),
        key(scopes=["text.read"], text_collections=["products-docs"]),
        key(scopes=["write"], write_collections=["progress"]),
        key(scopes=[], search_collections=["products-docs"]),
    ):
        assert portal.get(ROUTE, headers=denied).status_code == 403
    search = key(scopes=["search"], search_collections=["products-docs"])
    files = key(scopes=["files.read"], files_collections=["schematics"])
    data = verify(portal.get(ROUTE, headers=search))
    assert verify(portal.get(ROUTE, headers=files)) == data
    token = search["Authorization"].split()[1]
    login = portal.post("/api/v1/session", headers={"X-KB-Request": "web"}, json={"token": token})
    assert login.status_code == 200
    assert verify(portal.get(ROUTE)) == data
    assert token.encode() not in data
    actor = login.json()["id"]
    with store.connect() as db, transaction(db):
        sizes = db.execute(
            "SELECT size_bytes FROM audit WHERE actor=? AND action=? AND result=200",
            (actor, "GET " + ROUTE),
        )
        assert [r[0] for r in sizes] == [len(data), len(data)]
        revoke(db, "test", actor)
    assert portal.get(ROUTE).status_code == portal.get(ROUTE, headers=search).status_code == 401


def test_release_rechecks_identity_after_assembly(portal, key, store, monkeypatch):
    headers = key(scopes=["search"], search_collections=["products-docs"])
    actor = portal.get("/api/v1/me", headers=headers).json()["id"]
    original = integration.skill_archive

    def rotate():
        data = original()
        with store.connect() as db, transaction(db):
            revoke(db, "test", actor, rotate=True)
        return data

    monkeypatch.setattr(integration, "skill_archive", rotate)
    response = portal.get(ROUTE, headers=headers)
    assert response.status_code == 401 and "x-content-sha256" not in response.headers


@pytest.fixture
def installed(tmp_path, monkeypatch):
    package = tmp_path / "installed" / "kb"
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    resources = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    release = {k: v for k, v in resources.items() if v.startswith("kb/_integration/")}
    assert release == {source: f"kb/_integration/{source}" for source in FILES.values()}
    for source, target in release.items():
        p = package.parent / target
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / source, p)
    monkeypatch.setattr(integration, "PACKAGE", package)
    return package / "_integration"


def test_wheel_layout_does_not_package_settings_or_other_files(installed, portal, key, monkeypatch):
    secret = "LocalOnlyValue"
    for extra in ("agent.json", f"skills/{NAME}/reader.token", f"skills/{NAME}/scripts/extra.py"):
        (installed / extra).write_text(secret)
    monkeypatch.setenv("BASE_URL", "https://example.invalid")
    monkeypatch.setenv("KB_TOKEN_FILE", str(installed / "agent.json"))
    headers = key(scopes=["search"], search_collections=["products-docs"])
    data = verify(portal.get(ROUTE, headers=headers))
    for raw in (secret, "example.invalid", str(installed)):
        assert raw.encode() not in data


@pytest.mark.parametrize(
    "damage", ["changed", "missing", "linked_file", "linked_parent", "linked_root"]
)
def test_incomplete_or_unapproved_packages_fail_closed(installed, portal, key, damage):
    guide = installed / "docs" / "AGENT-SETUP.md"
    if damage == "changed":
        guide.write_text("private local instructions")
    elif damage == "missing":
        guide.unlink()
    else:
        # Even a link to identical, approved bytes must be rejected.
        original = {
            "linked_file": guide,
            "linked_parent": installed / "skills",
            "linked_root": installed,
        }[damage]
        moved = installed.parent / "moved"
        original.rename(moved)
        original.symlink_to(moved, target_is_directory=moved.is_dir())
    headers = key(scopes=["files.read"], files_collections=["schematics"])
    response = portal.get(ROUTE, headers=headers)
    assert response.status_code == 503 and response.json() == {"detail": "Skill package unavailable"}
    assert "content-disposition" not in response.headers


def test_download_unpack_and_use_over_tls(tmp_path):
    trial = Trial(tmp_path)
    app = create_app(trial.store)
    register(app, trial.store)
    with https_service(app, tmp_path) as (trial.url, trial.ca):
        headers = {"Authorization": "Bearer " + trial.keys["reader"]["token"]}
        response = httpx.get(
            trial.url + ROUTE,
            headers=headers,
            verify=ssl.create_default_context(cafile=trial.ca),
            trust_env=False,
        )
        archive = verify(response)
        with ZipFile(io.BytesIO(archive)) as z:
            z.extractall(tmp_path / "download")
        trial.script = tmp_path / "download" / NAME / "scripts" / "mcp_client.py"
        assert trial.invoke("check")["tools"] == READER
        body = trial.invoke("call", "facts", stdin=json.dumps(QUESTION))
        assert body["results"][0]["value"] == "12MB"
        row = trial.invoke("call", "find_files", stdin=json.dumps(DRAWING))["results"][0]
        dest = tmp_path / "test.pdf"
        result = trial.invoke(
            "get", "--asset-id", row["asset_id"], "--sha256", row["sha256"], "--output", dest
        )
        assert result["outcome"] == "verified" and dest.read_bytes() == trial.assets["a02"][2]
