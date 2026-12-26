"""Operator-only MinerU jobs with synthetic references, storage and an in-memory HTTP transport."""

import hashlib
import io
import json
import sys
import zipfile
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest

from ops import pdf_mineru as jobs

TOKEN = "synthetic-token"
BATCH = "synthetic-batch-123"
UPLOAD = f"https://{jobs.OSS}/input/"
RESULT = f"https://{jobs.CDN}/output/"
POLL = jobs.API + "extract-results/batch/" + BATCH


def asset(label, pages=3, *, ocr=False, role="manual"):
    body = b"%PDF-1.7\n%" + label.encode() + b"\n%%EOF\n"
    return {
        "sha256": hashlib.sha256(body).hexdigest(),
        "size_bytes": len(body),
        "ext": "pdf",
        "collection": "product-pdfs",
        "source": "product-media",
        "evidence_collection": "products-docs",
        "filename": label + ".pdf",
        "parse_status": "ready",
        "availability": "available",
        "media": {"method": "text", "pages": pages, "ocr_pages": [1] if ocr else [], "role": role},
        "body": body,
    }


def policy(*rows):
    return SimpleNamespace(
        max_bytes=1024,
        pdf_review=SimpleNamespace(decisions={row["sha256"]: "approved" for row in rows}),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "b" * 64},
        {"ext": "md"},
        {"collection": "internal-docs"},
        {"source": "upload"},
        {"evidence_collection": "other"},
        {"availability": "reference_only"},
        {"parse_status": "pending"},
        {"distribution_notice": "restricted"},
        {"size_bytes": 0},
        {"size_bytes": 1025},
        {"media": {}},
        {"media": {"pages": 0}},
        {"media": {"method": "text", "pages": 8193}},
        {"media": {"method": "restricted", "pages": 3}},
        {"media": {"pages": 2}},
    ],
)
def test_one_ineligible_reference_blocks_shared_pdf(change):
    a = asset("shared")
    store = policy(a)
    shared = a | {"collection": "datasheets"}
    assert jobs.eligible(store, [a, shared])
    assert not jobs.eligible(store, [a, shared | change])


def test_approval_is_required_for_the_exact_digest():
    a = asset("original")
    store = policy(a)
    assert not jobs.eligible(store, [])
    assert not jobs.eligible(store, [asset("replacement")])
    for decisions in (None, {}, {a["sha256"]: "review"}):
        store.pdf_review.decisions = decisions
        assert not jobs.eligible(store, [a])


def test_plan_counts_physical_pages_and_skips_completed_or_oversized_files(tmp_path):
    ready = asset("cached", 2, ocr=True)
    (tmp_path / (ready["sha256"] + ".json")).write_text("{}")
    first = asset("scanned", 1, ocr=True)
    second = asset("scanned-part", 3, role="component", ocr=True)
    third = asset("reference", 4)
    last = asset("part", 2, role="component")
    rows = [last, third, ready, second, first, asset("cover", 1), asset("huge", 600, ocr=True)]
    by_hash = {row["sha256"]: row for row in rows}
    assert jobs.plan(by_hash, tmp_path, 10) == [first, second, third, last]
    assert jobs.plan(by_hash, tmp_path, 6) == [first, second, last]
    assert jobs.plan(by_hash, tmp_path, 0) == []


@pytest.mark.parametrize(
    "url",
    [
        UPLOAD.replace("https:", "http:"),
        RESULT,
        "https://" + jobs.OSS,
        "https://" + jobs.OSS + ".example.test/file",
        "https://user@" + jobs.OSS + "/file",
        "https://" + jobs.OSS + ":8443/file",
        "/relative/file",
    ],
)
def test_checked_requires_exact_https_storage_host(url):
    signed = UPLOAD + "file?signature=synthetic"
    assert jobs.checked(signed, jobs.OSS) == signed
    with pytest.raises(ValueError):
        jobs.checked(url, jobs.OSS)


@pytest.fixture
def job(tmp_path, monkeypatch):
    cache = tmp_path / "output"
    token = tmp_path / "synthetic"
    state = cache / "pending.json"
    one, two = asset("synthetic-first", 2), asset("synthetic-second", 3)
    store = policy(one, two)
    rows = [two, one]
    calls = []

    def execute(_sql, args=()):
        return [a for a in rows if not args or a["sha256"] == args[0]]

    def blob(_store, digest):
        return SimpleNamespace(
            read_bytes=lambda: next(a["body"] for a in rows if a["sha256"] == digest)
        )

    monkeypatch.setattr(jobs.pdf_public, "linked", lambda *_: True)
    store.connect = lambda: nullcontext(SimpleNamespace(execute=execute))
    store.serving_asset = lambda a: a
    monkeypatch.setattr(jobs, "Store", SimpleNamespace(from_env=lambda: store))
    monkeypatch.setattr(jobs, "review_policy", SimpleNamespace(require_loaded=lambda *_: None))
    monkeypatch.setattr(
        jobs, "originals", SimpleNamespace(ASSET="", as_asset=lambda a: a, blob_path=blob)
    )
    monkeypatch.setattr(jobs, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(jobs.os, "umask", lambda _: None)

    def run(handler=None, *, apply=True, pages=5):
        def transport(request):
            url = str(request.url)
            assert TOKEN not in url and TOKEN.encode() not in request.content
            if url.startswith(jobs.API):
                assert request.headers["authorization"] == "Bearer " + TOKEN
            else:
                assert "authorization" not in request.headers
            calls.append((request.method, url))
            return handler(request)

        def client(**options):
            assert handler is not None, "Unexpected HTTP client"
            assert options["trust_env"] is False and options["follow_redirects"] is False
            return httpx.Client(transport=httpx.MockTransport(transport), **options)

        monkeypatch.setattr(jobs, "httpx", SimpleNamespace(Client=client, HTTPError=httpx.HTTPError))
        args = ["pdf_mineru", str(cache), "--pages", str(pages), "--token-file", str(token)]
        if apply:
            args.append("--apply")
        monkeypatch.setattr(sys, "argv", args)
        jobs.main()

    return SimpleNamespace(
        cache=cache,
        token=token,
        state=state,
        one=one,
        two=two,
        store=store,
        rows=rows,
        calls=calls,
        run=run,
    )


def test_default_is_offline_without_token_or_cache(job, capsys):
    job.run(apply=False)
    assert "files 2 pages 5" in capsys.readouterr().out
    assert not job.cache.exists() and not job.token.exists() and not job.calls
    job.rows.append(job.one | {"collection": "internal-docs"})
    job.run(apply=False)
    assert "files 1 pages 3" in capsys.readouterr().out
    job.run(pages=0)
    assert not job.cache.exists()
    job.cache.mkdir()
    job.state.write_text("not read by a dry run")
    job.run(apply=False)
    assert not job.calls and job.state.read_text() == "not read by a dry run"


def token_file(job):
    job.token.write_text(TOKEN + "\n")
    job.token.chmod(0o600)


def test_apply_requires_private_token_before_creating_client(job):
    token_file(job)
    job.token.chmod(0o644)
    with pytest.raises(SystemExit):
        job.run()
    assert not job.calls and not job.cache.exists()


def api(data):
    return httpx.Response(200, json={"code": 0, "data": data})


def result(key, state="done"):
    return {
        "data_id": key,
        "file_name": key + ".pdf",
        "state": state,
        "full_zip_url": RESULT + key + "?signature=synthetic",
    }


def output(text, index):
    entry = {"type": "text", "text_level": 2, "text": text, "page_idx": index}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr("full_content_list.json", json.dumps([entry]))
    return httpx.Response(200, content=stream.getvalue())


def test_resume_rebinds_out_of_order_results_without_resubmission(job, capsys):
    token_file(job)
    expected = {"batch": BATCH, "keys": {"d0": job.one["sha256"], "d1": job.two["sha256"]}}

    def submit(req):
        if req.method == "POST":
            assert str(req.url) == jobs.API + "file-urls/batch"
            assert json.loads(req.content)["files"] == [
                {"name": "d0.pdf", "data_id": "d0"},
                {"name": "d1.pdf", "data_id": "d1"},
            ]
            return api({"batch_id": BATCH, "file_urls": [UPLOAD + "d0", UPLOAD + "d1"]})
        if req.method == "PUT":
            assert req.content == {"/input/d0": job.one, "/input/d1": job.two}[req.url.path]["body"]
            return httpx.Response(200)
        assert str(req.url) == POLL
        raise httpx.ReadTimeout("temporary signature=synthetic " + TOKEN)

    with pytest.raises(SystemExit) as stopped:
        job.run(submit)
    assert str(stopped.value) == "MinerU batch stopped: ReadTimeout"
    assert json.loads(job.state.read_text()) == expected
    assert [method for method, _ in job.calls] == ["POST", "PUT", "PUT", "GET"]

    def resume(req):
        assert req.method == "GET"
        if str(req.url) == POLL:
            return api({"extract_result": [result("other"), result("d1"), result("d0")]})
        label, index = {"/output/d1": ("Second heading", 2), "/output/d0": ("First heading", 1)}[
            req.url.path
        ]
        return output(label, index)

    job.run(resume)
    assert not job.state.exists() and len(list(job.cache.iterdir())) == 2
    for row, title in [(job.one, "First heading"), (job.two, "Second heading")]:
        data = json.loads((job.cache / (row["sha256"] + ".json")).read_text())
        assert data == {
            "sha256": row["sha256"],
            "model": jobs.MODEL,
            "pages": row["media"]["pages"],
            "hints": {str(row["media"]["pages"]): [{"text": title, "level": 2, "source": "mineru"}]},
        }
    job.run()
    logs = capsys.readouterr()
    assert TOKEN not in logs.out + logs.err and "signature" not in logs.out + logs.err


@pytest.mark.parametrize("failure", ["review", "body", "batch_id", "count", "host"])
def test_recheck_policy_bytes_and_batch_before_upload(job, failure):
    token_file(job)

    def submit(req):
        assert req.method == "POST"
        response = {"batch_id": BATCH, "file_urls": [UPLOAD + "d0", UPLOAD + "d1"]}
        if failure == "review":
            job.store.pdf_review.decisions.clear()
        elif failure == "body":
            job.one["body"] = b"!" * job.one["size_bytes"]
        elif failure == "batch_id":
            response["batch_id"] = "invalid"
        elif failure == "count":
            response["file_urls"].pop()
        else:
            response["file_urls"][0] = RESULT + "d0"
        return api(response)

    with pytest.raises(SystemExit, match="ValueError"):
        job.run(submit)
    assert len(job.calls) == 1 and not job.state.exists()


@pytest.mark.parametrize("failure", ["wrong-name", "changed-review", "oversized"])
def test_resume_refuses_unbound_results_and_preserves_checkpoint(job, failure, monkeypatch):
    token_file(job)
    job.cache.mkdir()
    job.state.write_text(json.dumps({"batch": BATCH, "keys": {"d0": job.one["sha256"]}}))
    if failure == "changed-review":
        job.store.pdf_review.decisions.clear()
    if failure == "oversized":
        monkeypatch.setattr(jobs.pdf_hints, "MAX_ZIP", 16)

    def reply(req):
        item = result("d0")
        if failure == "wrong-name":
            item["file_name"] = "d1.pdf"
        if str(req.url) == POLL:
            return api({"extract_result": [item]})
        assert failure == "oversized"
        return output("Example", 0)

    with pytest.raises(SystemExit):
        job.run(reply)
    assert len(job.calls) == {"changed-review": 0, "wrong-name": 1, "oversized": 2}[failure]
    assert list(job.cache.iterdir()) == [job.state]


def test_partial_batch_polls_running_files_and_never_caches_failures(job, capsys):
    token_file(job)
    job.cache.mkdir()
    keys = {"d0": job.one["sha256"], "d1": job.two["sha256"]}
    job.state.write_text(json.dumps({"batch": BATCH, "keys": keys}))
    polls = iter(
        [
            [result("d0", "failed"), result("d1", "running")],
            [result("d0", "failed"), result("d1")],
        ]
    )

    def reply(req):
        assert req.method == "GET"
        if str(req.url) == POLL:
            return api({"extract_result": next(polls)})
        assert req.url.path == "/output/d1"
        return output("Successful heading", 0)

    job.run(reply)
    assert list(job.cache.iterdir()) == [job.cache / (keys["d1"] + ".json")]
    assert "batch done, failed 1" in capsys.readouterr().out


@pytest.mark.parametrize("status, code", [(503, 0), (200, 40001)])
def test_failed_api_response_cannot_authorize_a_transfer(job, status, code):
    token_file(job)

    def reject(req):
        assert req.method == "POST"
        return httpx.Response(status, json={"code": code, "msg": TOKEN})

    with pytest.raises(SystemExit) as stopped:
        job.run(reject)
    assert str(stopped.value) == "MinerU batch stopped: ValueError"
    assert len(job.calls) == 1 and not job.state.exists()


def test_split_preserves_page_order_and_does_not_publish_incomplete_results(job, monkeypatch):
    from pypdf import PdfReader, PdfWriter

    token_file(job)
    writer = PdfWriter()
    for width in (200, 300, 400):
        writer.add_blank_page(width=width, height=300)
    body = io.BytesIO()
    writer.write(body)
    data = body.getvalue()
    a = job.two
    a.update(body=data, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    job.store.pdf_review.decisions[a["sha256"]] = "approved"
    job.store.max_bytes = 100000
    job.rows[:] = [a]
    monkeypatch.setattr(jobs, "PART_PAGES", 2)
    path = job.cache / (a["sha256"] + ".json")

    def upload(req):
        if req.method == "POST":
            return api({"batch_id": BATCH, "file_urls": [UPLOAD + "d0", UPLOAD + "d0p2"]})
        if req.method == "PUT":
            widths = [float(p.mediabox.width) for p in PdfReader(io.BytesIO(req.content)).pages]
            assert widths == ([400] if req.url.path.endswith("p2") else [200, 300])
            return httpx.Response(200)
        if str(req.url) == POLL:
            return api({"extract_result": [result("d0p2"), result("d0")]})
        assert not path.exists()
        return output("Printed title", 0)

    job.run(upload)
    assert set(json.loads(path.read_bytes())["hints"]) == {"1", "3"}
