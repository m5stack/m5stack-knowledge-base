"""Offline fixtures for private handbook acquisition. No real documents or service."""

import hashlib
import html
import json
import os
from collections import Counter

import httpx
import pytest

from kb import handbook_render as render
from kb import handbook_source as source

_DATE = "2026-03-01T14:00:01.000Z"
_ORIGIN = "http://10.255.255.254"
_PDF = b"%PDF-1.4\nsynthetic source bytes only\n%%EOF\n"
_PNG = b"\x89PNG\r\n\x1a\nsynthetic source bytes only\nIEND\xaeB\x60\x82"


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _wrap(x):
    if isinstance(x, list):
        return [1, [_wrap(v) for v in x]]
    return [0, {k: _wrap(v) for k, v in x.items()} if isinstance(x, dict) else x]


def _catalog(chips):
    props = html.escape(json.dumps({"chips": _wrap(chips)}))
    rows = []
    for chip in chips:
        rows.append(f'<details id="{chip["id"]}" class="chip-record"></details>')
        rows.extend(f'<a href="{m["local"]}">file</a>' for m in chip["manuals"] if m.get("local"))
    return f'<astro-island props="{props}">{"".join(rows)}</astro-island>'


class Handbook:
    def __init__(self):
        self.calls = Counter()
        self.chips = [
            {
                "id": "mux",
                "model": "MUX-9",
                "category": "Routing",
                "interface": "serial",
                "sourceRow": 2,
                "note": "Turn off before disconnecting.",
                "manuals": [
                    {
                        "name": "V1",
                        "status": "ready",
                        "local": "/manuals/chips/demo.pdf",
                        "filename": "demo.pdf",
                        "bytes": len(_PDF),
                        "sha256": _sha(_PDF),
                        "pages": 1,
                    },
                    {"name": "V2", "status": "pending", "url": "https://elsewhere.invalid/sample"},
                    {"name": "Unknown", "status": "mismatch"},
                ],
            }
        ]
        item = {
            "id": "initial",
            "seq": 1,
            "revision": 2,
            "anchor": "first",
            "feature_id": "f5",
            "updated_at": _DATE,
            "title": "Check idle voltage",
            "criterion": "1.5 V ± 0.2 V",
            "important": True,
            "source": {"criterion": "obsolete upper bound"},
        }
        self.feature = {
            "id": "f5",
            "name": "Line driver",
            "row": 5,
            "code": "T5",
            "source_scope": "At 18 °C",
            "tests": [
                item,
                dict(
                    item,
                    id="large",
                    anchor="second",
                    seq=2,
                    revision=1,
                    title="High level",
                    criterion="≥ 3 V",
                    important=False,
                ),
                dict(item, source_only=True, criterion="obsolete value"),
                {"source_only": True},
                {"deleted_at": _DATE},
                {"draft": True},
            ],
            "references": [
                {"label": "Provider", "url": "https://elsewhere.invalid/", "note": "revision C"}
            ],
        }
        self.group = {
            "product_status": "confirmed",
            "name": "Outputs",
            "slug": "output",
            "features": [self.feature],
        }
        self.doc = {
            "id": "one",
            "topic": "testing",
            "topicTitle": "Quality",
            "title": "Summary",
            "href": "/testing/summary/",
            "revision": 2,
            "updated_at": _DATE,
            "html": (
                "<h2>First section</h2><p>One &lt; two</p><ol><li>Prepare</li><li>Read</li></ol>"
                '<a href="/downloads/sheet.xlsx">Read sheet</a>'
                '<img alt="Chart" src="/media/plots/ex.png">'
                '<a href="https://elsewhere.invalid/?q=excluded">Companion file</a>'
                "<script>unwanted()</script><p hidden>private field</p>"
                '<style>unwanted css</style><a href="javascript:excluded">link</a>'
                "<pre><code>flag=true\n  test</code></pre>"
            ),
        }
        self.docs = [self.doc, {"isIndex": True}, {"deleted_at": _DATE}, {"draft": True}]
        root = "".join(
            f'<a href="/{path}/"></a>'
            for path in (
                "sources",
                "skills",
                "development",
                "firmware",
                "records",
                "tools",
                "cases",
                "testing/product",
                "library",
                "library/chips",
            )
        )
        self.files = {
            "/": root,
            "/sources/": '<nav><a href="/sources/sample/">copy</a></nav><main><h1>Sources</h1>'
            "<article>Snapshot</article></main>",
            "/sources/sample/": "<main><h1>Full source</h1><article><p>Current text</p></article></main>",
            "/skills/": '<main><h1>Tools</h1><article><a href="/downloads/demo.zip">Kit</a></article></main>',
            "/development/": '<section class="pending-documents"><details><summary>'
            "<span>Not imported</span></summary></details></section>",
            "/firmware/": "<main></main>",
            "/records/": "<main></main>",
            "/tools/": "<main></main>",
            "/cases/": "<main></main>",
            "/manuals/chips/demo.pdf": _PDF,
            "/media/plots/ex.png": _PNG,
        }
        self.override = {}

    def send(self, request):
        assert request.method == "GET"
        assert request.url.host == httpx.URL(_ORIGIN).host and not request.url.query
        assert not {"authorization", "cookie", "proxy-authorization"}.intersection(request.headers)
        path = request.url.path
        self.calls[path] += 1
        if path in self.override:
            return self.override[path]
        if path == "/api/documents":
            payload = json.dumps(self.docs)
        elif path == "/api/testing/catalog":
            payload = json.dumps({"groups": [self.group]})
        elif path == "/library/chips/":
            payload = _catalog(self.chips)
        else:
            payload = self.files[path]
        mime = {"pdf": "application/pdf", "png": "image/png"}.get(path.split(".")[-1], "text/html")
        if path.startswith("/api/"):
            mime = "application/json"
        return httpx.Response(
            200,
            headers={"content-type": mime, "set-cookie": "unexpected=1"},
            stream=httpx.ByteStream(payload.encode() if isinstance(payload, str) else payload),
        )

    def acquire(self, folder):
        receipt = source.prepare(_ORIGIN, folder, transport=httpx.MockTransport(self.send))
        data = (folder / "handbook.json").read_bytes()
        assert receipt["sha256"] == _sha(data)
        snapshot = json.loads(data)
        assert receipt["counts"] == snapshot["counts"]
        return snapshot


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(source.time, "sleep", lambda _: None)
    return Handbook()


def _page(manifest, kind):
    return next(p for p in manifest["pages"] if p["kind"] == kind)


def _read(folder, row):
    data = (folder / "blobs" / row["sha256"]).read_bytes()
    assert len(data) == row["bytes"] and _sha(data) == row["sha256"]
    return data.decode()


def test_complete_readback_visibility_and_provenance(site, tmp_path):
    folder = tmp_path / "ready"
    m = site.acquire(folder)
    assert {
        k: m["counts"][k]
        for k in (
            "tests",
            "tests_confirmed",
            "skipped_tests",
            "skipped_docs",
            "doc",
            "chip",
            "page",
            "pending",
        )
    } == {
        "tests": 2,
        "tests_confirmed": 2,
        "skipped_tests": 4,
        "skipped_docs": 3,
        "doc": 1,
        "chip": 1,
        "page": 3,
        "pending": 1,
    }
    assert m["pending"] == [{"path": "/development/", "name": "Not imported"}]
    assert m["format"] == "m5kb-handbook-1"
    for entry in m["sources"]:
        path = entry["path"]
        binary = path.endswith((".pdf", ".png"))
        assert site.calls[path] == (1 if binary else 2)
        raw = (folder / ("blobs" if binary else "raw") / entry["sha256"]).read_bytes()
        assert len(raw) == entry["bytes"] and _sha(raw) == entry["sha256"]
    feature = _page(m, "feature")
    assert feature["status"] == "confirmed" and feature["revision"] == 2
    assert feature["path"] == "/testing/product/output/" and feature["meta"]["scope"] == "At 18 °C"
    text = _read(folder, feature)
    assert "obsolete" not in text and "1.5 V ± 0.2 V" in text and "At 18 °C" in text
    for i, t in enumerate(feature["meta"]["tests"]):
        original = site.feature["tests"][i]
        section = text.splitlines()[t["line_start"] - 1 : t["line_end"]]
        assert section[:2] == ["## " + original["title"], "判定标准：" + original["criterion"]]
        assert section[-1] == "审核状态：已确认"
        assert t["important"] == ("重点测试项" in section)
        assert t["status"] == "confirmed" and t["anchor"] == original["anchor"]
    doc = _read(folder, _page(m, "doc"))
    assert "1. Prepare\n2. Read" in doc and "One < two" in doc and "flag=true\n  test" in doc
    assert "Companion file" in doc and "Chart" in doc
    assert all(k not in doc for k in ("unwanted", "excluded", "private field", "<script>"))
    assert {r["kind"]: r["status"] for r in m["assets"]} == {
        "image": "ready",
        "archive": "reference",
        "workbook": "reference",
    }
    assert all(not p.startswith("/downloads/") for p in site.calls)
    assert {r["status"] for r in m["manuals"]} == {"ready", "pending", "mismatch"}
    assert all(bool(r["sha256"]) == (r["status"] == "ready") for r in m["manuals"])
    assert {r["page_key"] for r in m["manuals"]} == {_page(m, "chip")["key"]}
    assert not any(b"elsewhere" in p.read_bytes() for p in (folder / "blobs").iterdir())
    assert b"elsewhere" not in (folder / "handbook.json").read_bytes()
    if os.name == "posix":
        assert all(not p.stat().st_mode & 0o077 for p in [folder, *folder.rglob("*")])


def test_replay_deterministic_stable_ids_and_content_dedup(site, tmp_path):
    clone = dict(site.chips[0], id="second", model="Shared", manuals=site.chips[0]["manuals"][:1])
    site.chips.append(clone)
    first = site.acquire(tmp_path / "first")
    assert site.calls["/manuals/chips/demo.pdf"] == 1
    assert len([x for x in first["manuals"] if x["sha256"] == _sha(_PDF)]) == 2
    assert (tmp_path / "first" / "blobs" / _sha(_PDF)).read_bytes() == _PDF
    assert first == site.acquire(tmp_path / "replay")
    site.doc.update(title="Renamed", revision=3)
    site.feature["name"] = "Other name"
    test = site.feature["tests"][1]
    test.update(criterion="3.6 V", revision=3)
    site.feature["tests"].reverse()
    site.group["product_status"] = "review"
    second = site.acquire(tmp_path / "second")
    for kind in ("doc", "feature"):
        prev, now = _page(first, kind), _page(second, kind)
        assert prev["key"] == now["key"] and prev["sha256"] != now["sha256"]
        assert now["revision"] == 3
    old = _page(first, "feature")["meta"]["tests"]
    new = _page(second, "feature")["meta"]["tests"]
    assert [v["id"] for v in old] == [v["id"] for v in reversed(new)]
    assert all(v["status"] == "review" for v in new)
    del site.group["product_status"]
    assert _page(site.acquire(tmp_path / "third"), "feature")["status"] == "unreviewed"


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_type",
        "redirect",
        "too_many_items",
        "drift",
        "bad_pdf",
        "lost_anchor",
        "unsupported_state",
        "missing_field",
        "duplicate_field",
        "bad_path",
        "bad_link",
    ],
)
def test_malformed_snapshot_never_published(site, tmp_path, fault):
    if fault == "wrong_type":
        site.override["/"] = httpx.Response(200, headers={"content-type": "application/octet-stream"})
    elif fault == "redirect":
        site.override["/"] = httpx.Response(302, headers={"location": "https://elsewhere.invalid/"})
    elif fault == "too_many_items":
        site.feature["tests"].append(site.feature["tests"][0])
    elif fault == "drift":
        send = site.send

        def update(req):
            if site.calls[req.url.path]:
                site.doc["revision"] += 1
            return send(req)

        site.send = update
    elif fault == "bad_pdf":
        site.files["/manuals/chips/demo.pdf"] = b"not a pdf"
    elif fault == "lost_anchor":
        site.feature["tests"][0]["anchor"] = ""
    elif fault == "unsupported_state":
        site.group["product_status"] = "unexpected"
    elif fault == "missing_field":
        del site.feature["tests"][0]["criterion"]
    elif fault == "duplicate_field":
        site.override["/api/documents"] = httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=httpx.ByteStream(b'[{"id":1,"id":2}]'),
        )
    elif fault == "bad_path":
        site.doc["href"] = "/test/?secret"
    elif fault == "bad_link":
        site.chips[0]["manuals"][0]["local"] = "//elsewhere.invalid/file.pdf"
    dest = tmp_path / "incoming"
    with pytest.raises((render.SourceError, KeyError)):
        site.acquire(dest)
    assert not dest.exists() and not list(tmp_path.glob(".handbook-*"))


@pytest.mark.parametrize(
    "value",
    [
        "https://example.invalid/",
        "file:///ignored",
        "http://127.0.0.1",
        _ORIGIN + "/ignored",
        _ORIGIN + "/?private",
        _ORIGIN + "#fragment",
        "http://nobody@10.255.255.254",
        "http://169.254.0.1",
    ],
)
def test_local_origin_is_explicit_and_narrow(value):
    with pytest.raises(ValueError):
        source._origin(value)


def test_refuse_existing_directory(site, tmp_path):
    with pytest.raises(render.SourceError, match="output_exists"):
        site.acquire(tmp_path)
    assert not site.calls


def test_tables_preserve_labels_rows_and_column_positions():
    markup = (
        "<h2>Readings</h2><table>"
        "<tr><th>Input</th><th>Note</th><th>Result</th></tr>"
        '<tr><td colspan="3">Variant</td></tr>'
        "<tr><td>A | B</td><td></td><td>1 ± 0.5<br>V</td></tr></table>"
    )
    lines = render.markdown(render.parse(markup))
    assert lines[-4:] == [
        "| Input | Note | Result |",
        "| --- | --- | --- |",
        "| Variant |  |  |",
        "| A \\| B |  | 1 ± 0.5 V |",
    ]
    plain = render.markdown(render.parse("<table><tr><td>5</td></tr></table>"))
    assert plain == ["| 第 1 列 |", "| --- |", "| 5 |"]
    with pytest.raises(render.SourceError, match="unsupported_row_span"):
        render.markdown(render.parse('<table><tr><td rowspan="2">Unsupported</td></tr></table>'))
    with pytest.raises(render.SourceError, match="malformed_markup"):
        render.parse("<div>unclosed")
    with pytest.raises(render.SourceError, match="duplicate_attribute"):
        render.parse('<a href="/one" href="/two">Ambiguous</a>')


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([("content-length", "8000000")], "invalid_size"),
        ([("content-length", "123")], "incomplete_response"),
        ([("content-encoding", "gzip")], "encoded_response"),
        ([("content-type", "application/pdf")], "wrong_type"),
    ],
)
def test_failure_on_ambiguous_or_incomplete_response(site, tmp_path, headers, expected):
    site.override["/"] = httpx.Response(
        200,
        headers=[("content-type", "text/html; charset=utf-8"), *headers],
        stream=httpx.ByteStream(b"<main></main>"),
    )
    with pytest.raises(render.SourceError, match=expected):
        site.acquire(tmp_path / "failed")
    assert not list(tmp_path.iterdir())


def test_distinct_but_identical_attachments_then_in_place_revision(site, tmp_path):
    first = site.chips[0]["manuals"][0]
    mirror = dict(first, local="/manuals/chips/copy.pdf", filename="copy.pdf", name="Mirror")
    site.files[mirror["local"]] = _PDF
    site.chips[0]["manuals"].append(mirror)
    site.docs.append({"source_only": True})
    original = site.acquire(tmp_path / "a")

    def ready(catalog):
        return {entry["path"]: entry for entry in catalog["manuals"] if entry["status"] == "ready"}

    initial = ready(original)
    assert len(initial) == 2 and {v["sha256"] for v in initial.values()} == {_sha(_PDF)}
    assert sum(blob.read_bytes() == _PDF for blob in (tmp_path / "a" / "blobs").iterdir()) == 1
    edited = _PDF.replace(b"synthetic", b"synthetic revision")
    site.files[first["local"]] = edited
    first.update(name="Revised", sha256=_sha(edited), bytes=len(edited))
    revised = ready(site.acquire(tmp_path / "b"))
    assert {k: v["key"] for k, v in initial.items()} == {k: v["key"] for k, v in revised.items()}
    assert revised[first["local"]]["sha256"] == _sha(edited)
    assert revised[mirror["local"]]["sha256"] == _sha(_PDF)
    assert (
        len(
            [
                blob
                for blob in (tmp_path / "b" / "blobs").iterdir()
                if blob.read_bytes().startswith(b"%PDF-")
            ]
        )
        == 2
    )


def test_cli_does_not_print_inputs_on_failure(tmp_path, capsys):
    rc = source.main(["--origin", _ORIGIN + "/?opaque-token", "--output", str(tmp_path / "out")])
    assert rc == 2 and json.loads(capsys.readouterr().out) == {"error": "invalid_origin"}
    with pytest.raises(SystemExit):
        source.main(["--origin", _ORIGIN, "--output", str(tmp_path / "out"), "opaque-token"])
    assert "opaque-token" not in capsys.readouterr().err
