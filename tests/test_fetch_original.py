"""Exercise both command transports on a disposable service with synthetic bytes."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

import httpx
import pytest

from benchmarks.replay_files import FIXTURE, seed, service
from kb.access import revoke
from kb.client import fetch_original as cli
from kb.db import Store, transaction
from kb.originals import blob_path


@pytest.mark.parametrize("hint", ["1", "7", "60", "0", "61", "-3", "012", "7, 7", "secret", "9" * 400])
@pytest.mark.parametrize("status", [429, 503])
def test_retry_delay_only_accepts_the_numeric_budget_window(hint, status):
    with pytest.raises(cli.Failure) as caught:
        cli.checked(httpx.Response(status, headers={"Retry-After": hint}, text="private message"))
    report = {"error": "http_error", "status": status}
    if status == 429 and hint in {"1", "7", "60"}:
        report["retry_after_seconds"] = int(hint)
    assert caught.value.report == report


@pytest.fixture
def live(tmp_path, monkeypatch):
    store = Store(tmp_path / "isolated")
    fixture = json.loads(FIXTURE.read_text())
    fixture["principals"]["librarian"].update(
        scopes=["files.read", "search"], search_collections=["products-docs"]
    )
    keys, assets = seed(store, fixture)
    key = keys["librarian"]
    auth = tmp_path / "reader"
    auth.write_text(key["token"] + "\n")
    with service(store, live=True) as svc:
        env = {"BASE_URL": str(svc.base_url), "KB_TOKEN_FILE": str(auth), "KB_CA_FILE": ""}
        for name, value in env.items():
            monkeypatch.setenv(name, value)

        def run(*args, code=0):
            done = subprocess.run(
                [sys.executable, "-m", "ops.fetch_original", *args],
                check=False,
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            text = done.stdout + done.stderr
            for private in (key["token"], str(tmp_path), env["BASE_URL"], "/api/", "links", "doc_key"):
                assert private not in text
            assert done.returncode == code, text
            assert not (done.stdout if code else done.stderr)
            assert not list(tmp_path.glob(".kb-*"))
            return json.loads(text)

        yield run, store, assets, key["id"]


def download(receipt, data, output):
    sha = hashlib.sha256(data).hexdigest()
    return ["get", "--asset-id", receipt["asset_id"], "--sha256", sha, "--output", str(output)]


@pytest.mark.parametrize("mode", [[], ["--mcp"]], ids=["http", "mcp"])
def test_cli_find_and_explicit_retrieval(live, tmp_path, mode):
    run, store, assets, _ = live
    query = [
        "find",
        *mode,
        "--q",
        "DemoBoard 原理图",
        "--collection",
        "schematics",
        "--filters",
        '{"kind":"schematic_pdf"}',
        "--selection",
        "one",
        "--evidence-collection",
        "products-docs",
        "--limit",
        "1",
    ]
    first = run(*query)
    second = run(*query, "--cursor", first["next_cursor"])
    assert first["total"] == second["total"] == 2
    assert first["outcome"] == second["outcome"] == "ambiguous"
    assert first["clarification"] and "next_cursor" not in second
    assert first["results"][0]["hardware_version"] == "v1.0"
    row = second["results"][0]
    _, receipt, data = assets["a02"]
    assert row["asset_id"] == receipt["asset_id"]
    assert row["size_bytes"] == len(data) and row["sha256"] == hashlib.sha256(data).hexdigest()
    assert row["hardware_version"] == "v2.0" and row["filename"] == "schematic.pdf"
    assert not {"path", "author_id", "links", "source", "evidence_path"} & row.keys()
    with store.connect() as db:
        actions = [r[0] for r in db.execute("SELECT action FROM audit ORDER BY rowid")]
        assert not any("original" in action for action in actions)
        assert actions[-1] == ("mcp.find_files" if mode else "POST /api/v1/files/search")

    output = tmp_path / "chosen.pdf"
    verified = run(
        *mode,
        "get",
        "--asset-id",
        row["asset_id"],
        "--sha256",
        row["sha256"].upper(),
        "--output",
        str(output),
    )
    assert verified == {
        "outcome": "verified",
        "asset_id": row["asset_id"],
        "sha256": row["sha256"],
        "size_bytes": len(data),
    }
    assert output.read_bytes() == data
    assert output.stat().st_mode & 0o077 == 0
    with store.connect() as db:
        actions = [r[0] for r in db.execute("SELECT action FROM audit ORDER BY rowid")]
        assert actions[-2] == ("mcp.get_original_file" if mode else "GET /api/v1/files/{asset_id}")
        assert actions[-1] == "GET /api/v1/files/{asset_id}/original"
    assert run(*mode, *download(receipt, data, output), code=1) == {"error": "output_exists"}
    assert output.read_bytes() == data


def test_filters_only_and_byte_exact_source(live, tmp_path):
    run, _, assets, _ = live
    found = run(
        "--mcp",
        "find",
        "--filters",
        '{"filename":"main.cpp"}',
        "--selection",
        "list",
        "--collection",
        "code:fixture",
        "--collection",
        "schematics",
    )
    assert found["outcome"] == "found" and found["total"] == 2
    _, receipt, data = assets["a04"]
    output = tmp_path / "source.cpp"
    assert run(*download(receipt, data, output))["outcome"] == "verified"
    assert b"\r\n" in data and output.read_bytes() == data
    assert run("find", "--q", "DemoBoard", "--filters", '{"version":"v8.9"}') == {
        "outcome": "not_found",
        "total": 0,
        "results": [],
    }


def test_no_implicit_original_or_unsupported_route(live, tmp_path):
    run, store, assets, _ = live
    for key, q, state in (
        ("a08", "DemoSensor 数据手册", "reference_only"),
        ("a09", "DemoBoard 固件", "unavailable"),
    ):
        body = run("find", "--q", q)
        assert body["outcome"] == "found" and body["results"][0]["availability"] == state
        _, receipt, data = assets[key]
        assert run("--mcp", *download(receipt, data or b"", tmp_path / key), code=1) == {
            "error": "not_available"
        }
        assert not (tmp_path / key).exists()
    _, receipt, data = assets["a01"]
    assert run(*download(receipt, data + b"x", tmp_path / "wrong"), code=1) == {
        "error": "digest_mismatch"
    }
    assert not (tmp_path / "wrong").exists()
    assert run("find", "--q", "DemoBoard", "--collection", "rules", code=1) == {
        "error": "http_error",
        "status": 403,
    }
    assert run("find", "--mcp", "--q", "DemoBoard", "--evidence-collection", "rules", code=1) == {
        "error": "tool_error",
        "status": 403,
    }
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM audit WHERE action LIKE '%/original'").fetchone()


@pytest.mark.parametrize("mode", [[], ["--mcp"]], ids=["http", "mcp"])
def test_real_revocation_after_metadata(live, tmp_path, monkeypatch, capsys, mode):
    run, store, assets, key = live
    _, receipt, data = assets["a01"]
    output = tmp_path / "denied.pdf"
    args = [*mode, *download(receipt, data, output)]
    original = cli.metadata

    def revoke_between_requests(*args):
        info = original(*args)
        with store.connect() as db, transaction(db):
            revoke(db, "local", key)
        return info

    monkeypatch.setattr(cli, "metadata", revoke_between_requests)
    assert cli.main(args) == 1
    assert json.loads(capsys.readouterr().err) == {"error": "http_error", "status": 401}
    assert run(*args, code=1) == {"error": "http_error", "status": 401}
    assert not output.exists()


def test_server_verification_failure_after_selection(live, tmp_path):
    run, store, assets, _ = live
    _, receipt, data = assets["a01"]
    target = blob_path(store, hashlib.sha256(data).hexdigest())
    target.unlink()
    target.write_bytes(b"!" * len(data))
    output = tmp_path / "bad.pdf"
    assert run("--mcp", *download(receipt, data, output), code=1) == {
        "error": "http_error",
        "status": 503,
    }
    assert not output.exists()


def test_competing_file_and_broken_symlink(live, tmp_path, monkeypatch, capsys):
    run, _, assets, _ = live
    _, receipt, data = assets["a01"]
    output = tmp_path / "competing.pdf"
    args = download(receipt, data, output)
    output.symlink_to(tmp_path / "absent")
    assert run(*args, code=1) == {"error": "output_exists"}
    assert output.is_symlink() and not output.exists()
    output.unlink()
    link = os.link

    def race(source, destination, **kwargs):
        assert not output.exists()
        output.write_bytes(b"another writer")
        return link(source, destination, **kwargs)

    monkeypatch.setattr(os, "link", race)
    assert cli.main(args) == 1
    assert json.loads(capsys.readouterr().err) == {"error": "output_exists"}
    assert output.read_bytes() == b"another writer" and not list(tmp_path.glob(".kb-*"))


@pytest.mark.parametrize(
    ("body", "label"),
    [
        (b"short", "size_mismatch"),
        (b"too long!", "size_mismatch"),
        (b"altered", "digest_mismatch"),
    ],
)
def test_client_verifies_stream_before_creating_destination(tmp_path, body, label):
    output = tmp_path / "new.bin"
    response = httpx.Response(200, stream=httpx.ByteStream(body))
    with pytest.raises(cli.Failure) as exc:
        cli.save(response, output, hashlib.sha256(b"correct").hexdigest(), 7)
    assert exc.value.report == {"error": label}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.invalid",
        "https://user:pass@remote.invalid",
        "https://remote.invalid/?hidden=1",
        "https://remote.invalid/#private",
        "file:///tmp/file",
    ],
)
def test_invalid_addresses_rejected_without_network(monkeypatch, capsys, tmp_path, url):
    auth = tmp_path / "temporary"
    auth.write_text("test-only")
    monkeypatch.setenv("BASE_URL", url)
    monkeypatch.setenv("KB_TOKEN_FILE", str(auth))
    monkeypatch.setenv("KB_CA_FILE", "")
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("Unexpected HTTP client"))
    assert cli.main(["find", "--q", "Example"]) == 2
    assert json.loads(capsys.readouterr().err) == {"error": "invalid_configuration"}


@pytest.mark.parametrize("redirect", [True, False])
def test_foreign_redirect_and_link_are_never_followed(tmp_path, monkeypatch, capsys, redirect):
    args = download({"asset_id": "a_test"}, b"x", tmp_path / "result")
    calls = []
    foreign = "https://foreign.invalid/forbidden"

    def handler(request):
        calls.append(request.url.path)
        assert request.url.host == "localhost" and len(calls) == 1
        if redirect:
            return httpx.Response(307, headers={"Location": foreign})
        return httpx.Response(
            200,
            json={
                "asset_id": "a_test",
                "size_bytes": 1,
                "sha256": hashlib.sha256(b"x").hexdigest(),
                "availability": "available",
                "links": {"original": foreign},
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    auth = tmp_path / "temporary"
    auth.write_text("test-only")
    monkeypatch.setenv("BASE_URL", "http://localhost")
    monkeypatch.setenv("KB_TOKEN_FILE", str(auth))
    monkeypatch.setenv("KB_CA_FILE", "")
    assert cli.main(args) == 1
    error = json.loads(capsys.readouterr().err)
    assert error == (
        {"error": "http_error", "status": 307} if redirect else {"error": "invalid_response"}
    )
    assert calls == ["/api/v1/files/a_test"] and not (tmp_path / "result").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["get", "--asset-id", "a_test", "--output", "new"],
        ["get", "--sha256", "0" * 64, "--output", "new"],
        ["get", "--asset-id", "a_test", "--sha256", "0" * 64],
        ["get", "--asset-id", "../name", "--sha256", "0" * 64, "--output", "new"],
        ["get", "--asset-id", "a_test", "--sha256", "123", "--output", "new"],
        ["find", "--q", "Demo", "--output", "new"],
        ["find", "--filters", "[]"],
        ["find"],
    ],
)
def test_arguments_rejected_before_configuration(argv):
    with pytest.raises(SystemExit) as exc:
        cli.parse(argv)
    assert exc.value.code == 2
