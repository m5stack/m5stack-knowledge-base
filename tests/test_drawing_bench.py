"""Exercise both transports with an isolated synthetic lead and its exact Markdown source."""

import hashlib
import json

import httpx
import pytest

from benchmarks import check_drawing_refs as check
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from ops import prepare_drawing_refs as refs

NAME = "Unit Probe-1A"
SKU = "U300-1A"
FILE = "Sch_Unit_Probe-1A_V0.3.pdf"
PATH = "static/zh_CN/unit/UnitProbe.md"
URL = refs.HOST + "302/" + FILE
RAW = (
    (
        f'# {NAME}\n\n<span class="product-sku">SKU:{SKU}</span>\n\n## 描述\n样例。\n\n'
        f"## 原理图\n\n- [{NAME} 原理图 PDF]({URL})\n\n"
        f'<img src="{URL[:-4]}_page_01.png">\n'
    )
    .replace("\n", "\r\n")
    .encode()
)
PAGE = {"path": PATH, "metadata": {"product": NAME, "sku": SKU, "series": "传感器"}}


def reviewed(raw):
    entries, _, _ = refs.review([(PAGE, raw.decode(), hashlib.sha256(raw).hexdigest())])
    return entries[0]


ITEM = reviewed(RAW)
CASE = check.evidence(ITEM, RAW)


def no_disclosure(report, *extra):
    text = json.dumps(report, ensure_ascii=False)
    for value in (NAME, SKU, FILE, PATH, "https://", "/api/", CASE.sha, *extra):
        assert value not in text


@pytest.fixture
def reader(store, client, key):
    grant = key(
        scopes=["files.read", "text.read"],
        files_collections=["schematics"],
        text_collections=["products-docs"],
    )
    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "product",
            dict(PAGE["metadata"], path=PATH, source_rev=refs.DOCS),
            stage(store, PATH, RAW),
        )
        publish(
            db,
            "schematics",
            "drawing",
            dict(ITEM["metadata"], path=ITEM["path"], source=refs.SOURCE, source_rev=refs.DOCS),
            None,
        )
    assert run(store, once=True) == {"ready": 1}
    client.headers.update(grant)
    return client


def test_both_protocols_use_the_exact_line_and_reject_the_original(reader, store):
    report = check.evaluate(reader, [CASE])
    assert report["status"] == "PASS" and report["requests"] == 17 and report["passed"] == 1
    assert report["checks"]["download_410"] == {"total": 1, "http": 1}
    for label in (
        "sku",
        "product",
        "filename",
        "filename_version",
        "wrong_version",
        "wrong_hardware",
        "source_citation",
        "source_line",
        "reference_only",
        "same_asset",
    ):
        assert report["checks"][label] == {"total": 1, "http": 1, "mcp": 1, "same": 1}
    with store.connect() as db:
        identifiers = [
            value for row in db.execute("SELECT asset_id,doc_id FROM assets") for value in row
        ]
    no_disclosure(report, *identifiers, reader.headers["Authorization"].split()[1])


def test_live_option_only_reads_an_existing_library(reader, store, tmp_path, monkeypatch, capsys):
    token = tmp_path / "ephemeral"
    token.write_text(reader.headers["Authorization"].split()[1])
    monkeypatch.setenv("KB_TOKEN_FILE", str(token))
    monkeypatch.delenv("KB_CA_FILE", raising=False)
    monkeypatch.setattr(check, "preflight", lambda *_: ({}, [CASE]))
    with check.service(store, True) as loopback:
        monkeypatch.setenv("BASE_URL", str(loopback.base_url))
        assert check.main(["plan", "--docs", "docs", "--live", "--rpm", "6000"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["passed"] == 1
        no_disclosure(report, token.read_text(), str(loopback.base_url))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (NAME, "Other"),
        (SKU, "U399"),
        ("原理图", "数据手册"),
        (FILE, "other.pdf"),
        ("302/", "bad/"),
        (refs.HOST, "https://example.invalid/"),
    ],
)
def test_git_preflight_checks_the_actual_markdown_link(old, new):
    raw = RAW.replace(old.encode(), new.encode())
    changed = dict(
        ITEM, metadata=dict(ITEM["metadata"], evidence_sha256=hashlib.sha256(raw).hexdigest())
    )
    with pytest.raises(ValueError):
        check.evidence(changed, raw)


def test_git_preflight_rejects_a_changed_page_even_if_the_link_still_matches():
    with pytest.raises(ValueError):
        check.evidence(ITEM, RAW.replace(b"\r\n", b"\n"))


@pytest.mark.parametrize("field", ["text", "offset", "line_start", "sha256", "asset_id", "source_rev"])
def test_two_identically_wrong_protocols_are_not_correct(reader, monkeypatch, field):
    original = check.call

    def mutate(http, mcp, tool, args):
        result = original(http, mcp, tool, args)
        if tool == "read":
            record = result if field in ("text", "offset") else result["citation"]
            record[field] = record[field] + 1 if isinstance(record[field], int) else "wrong"
        return result

    monkeypatch.setattr(check, "call", mutate)
    report = check.evaluate(reader, [CASE])
    assert report["checks"]["source_line"] == {"total": 1, "http": 0, "mcp": 0, "same": 1}
    assert report["status"] == "FAIL" and report["failed_rows"] == {1: ["source_line"]}
    no_disclosure(report)


@pytest.mark.parametrize("field", ["sku", "sha256", "line_start"])
def test_a_wrong_mcp_result_is_counted_separately(reader, monkeypatch, field):
    original = check.call

    def mutate(http, mcp, tool, args):
        result = original(http, mcp, tool, args)
        if mcp and tool == "find_files" and args.get("q") == f"找一下 {SKU} 的原理图":
            row = result["results"][0]
            if field == "sku":
                row[field] = "wrong"
            else:
                row["source_citation"][field] = "wrong"
        return result

    monkeypatch.setattr(check, "call", mutate)
    report = check.evaluate(reader, [CASE])
    label = "sku" if field == "sku" else "source_citation"
    assert report["checks"][label] == {"total": 1, "http": 1, "mcp": 0, "same": 0}
    assert report["status"] == "FAIL" and "same_asset" in report["failed_rows"][1]
    no_disclosure(report)


def test_never_follow_or_probe_an_unexpected_download(reader, monkeypatch):
    original = check.call

    def mutate(http, mcp, tool, args):
        result = original(http, mcp, tool, args)
        for row in result.get("results", []):
            row["links"] = {"original": URL}
        return result

    monkeypatch.setattr(check, "call", mutate)
    monkeypatch.setattr(check, "denied", lambda *_: pytest.fail("Unexpected download probe"))
    report = check.evaluate(reader, [CASE])
    assert {"download_410", "reference_only"} <= set(report["failed_rows"][1])
    no_disclosure(report)


def test_rate_limit_stops_the_run(monkeypatch):
    requests = []

    def limited(*args):
        requests.append(True)
        raise check.Failure("http_error", 429)

    monkeypatch.setattr(check, "call", limited)
    with pytest.raises(check.Limited):
        check.evaluate(None, [CASE, CASE])
    assert len(requests) == 1


def test_invalid_reader_is_not_retried():
    calls = []

    def reject(request):
        calls.append(request.method)
        return httpx.Response(401, json={"detail": "invalid"})

    with (
        httpx.Client(transport=httpx.MockTransport(reject), base_url="http://localhost") as http,
        pytest.raises(check.Failure),
    ):
        check.evaluate(http, [CASE, CASE])
    assert calls == ["POST"]


def test_changed_plan_never_opens_a_client(tmp_path, monkeypatch, capsys):
    plan = tmp_path / "unapproved"
    plan.write_text(json.dumps({"sources": [{"entries": [ITEM]}]}))
    monkeypatch.setattr(check, "client", lambda: pytest.fail("Unauthorized input"))
    assert check.main([str(plan), "--docs", str(tmp_path), "--live"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ERROR"
    no_disclosure(report, str(tmp_path))


@pytest.mark.parametrize("code", [200, 302, 401, 403, 404])
def test_wrong_denial_status_is_not_success(code):
    transport = httpx.MockTransport(lambda _: httpx.Response(code, json={"detail": "error"}))
    with httpx.Client(transport=transport, base_url="http://localhost") as http:
        assert not check.denied(http, "synthetic")


def test_no_text_grant_cannot_pass_source_line_verification(reader, key):
    reader.headers.update(key(scopes=["files.read"], files_collections=["schematics"]))
    report = check.evaluate(reader, [CASE])
    assert report["status"] == "FAIL" and report["requests"] == 15
    assert set(report["failed_rows"][1]) == {"source_citation", "source_line"}
    assert report["checks"]["reference_only"]["http"] == report["checks"]["download_410"]["http"] == 1
    no_disclosure(report)


def test_unversioned_filenames_do_not_acquire_a_version():
    raw = RAW.replace(b"_V0.3", b"")
    item = reviewed(raw)
    queries = dict(check.queries(check.evidence(item, raw)))
    assert "filename_version" not in queries
    assert set(queries["filename"]["filters"]) == {"filename"}
    assert "version" in queries["wrong_version"]["filters"]
    assert "hardware_version" in queries["wrong_hardware"]["filters"]
