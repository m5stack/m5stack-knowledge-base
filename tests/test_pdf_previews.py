"""Render real, local two-page PDFs and follow the public product-media path."""

import io
import json
import sys
from dataclasses import replace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from benchmarks import check_media_delivery as checks
from benchmarks import check_pdf_previews as visual
from benchmarks.replay_files import service
from kb import pdf_previews as lib
from kb.app import create_app
from kb.client import fetch_original as files
from kb.client import query, read
from kb.pdf_review import Review
from ops import pdf_previews as offline
from tests import test_media_supplement as localized
from tests import test_media_sync as sync
from tests.test_lan import HOST, session
from tests.test_mcp_write import rpc


def colored():
    pdf = PdfWriter()
    for color in ["1 0 0", "0 0 1"]:
        page = pdf.add_blank_page(width=50, height=30)
        stream = DecodedStreamObject()
        stream.set_data(f"{color} rg 0 0 50 30 re f".encode())
        page[NameObject("/Contents")] = pdf._add_object(stream)
    out = io.BytesIO()
    pdf.write(out)
    return out.getvalue()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    raw = colored()
    source = sync.bundle(tmp_path, monkeypatch, sync.CHIP)
    manifest, receipts = sync.pack(source, {"Chip7.PDF": raw})
    manifest["entries"][0]["printable"] = True
    sync.seal(source, manifest, receipts, "media")
    path = source / "text" / (lib.sha((source / "media/manifest.json").read_bytes()) + ".json")
    info = json.loads(path.read_bytes())
    path.write_bytes(lib.serialize({**info, "version": offline.VERSION}))
    return source, raw, Review({lib.sha(raw): "approved"})


@pytest.fixture
def prepared(bundle, tmp_path, store, admin):
    source, raw, review = bundle
    sync.sync_products(store, source)
    sync.apply(store, source)
    assert sync.worker.run(store, once=True) == {"ready": 1}
    (asset,) = sync.current(store, "datasheets")
    dest = (tmp_path / "pages").resolve()
    src, row = offline.sources(source, review)[0][lib.sha(raw)]
    digest, doc = offline.prepare((dest, src, row))
    manifest = dest / "previews.json"
    contents = lib.serialize(
        {"format": lib.FORMAT, "renderer": lib.RENDERER, "documents": {digest: doc.model_dump()}}
    )
    manifest.write_bytes(contents)
    index = lib.Library.load(manifest, lib.sha(contents))
    ready = replace(store, pdf_previews=index, pdf_review=review)
    return (
        ready,
        asset,
        sync.URL + "/files/" + asset["asset_id"],
        {"revision": "1", "sha256": digest},
        raw,
    )


def test_allow_aliased_parent_but_reject_manifest_symlink(prepared, tmp_path):
    library = prepared[0].pdf_previews
    alias = tmp_path / "alias"
    alias.symlink_to(library.root, target_is_directory=True)
    pin = lib.sha((alias / "previews.json").read_bytes())
    assert lib.Library.load(offline.local_path(alias / "previews.json"), pin) == library
    (alias / "second.json").symlink_to("previews.json")
    with pytest.raises(ValueError):
        lib.Library.load(offline.local_path(alias / "second.json"), pin)
    with pytest.raises(ValueError):
        offline.local_path(alias / "..")


def test_pack_verify_and_reuse(tmp_path, bundle):
    source, _, review = bundle
    first = (tmp_path / "first").resolve()
    r = offline.build(source, first, review, 1)
    assert r["pages"] == 2 and r["documents"] == 1 and r["reused"] == 0
    old = lib.Library.load(first / "previews.json", r["manifest_sha256"])
    second = (tmp_path / "second").resolve()
    reused = offline.build(source, second, review, 1, reuse=old)
    assert reused == {**r, "reused": 1}
    with pytest.raises(ValueError):
        offline.build(source, second, review, 1)
    with pytest.raises(ValueError):
        offline.verify(second / "previews.json", "0" * 64)


@pytest.fixture
def localized_pdf(tmp_path, monkeypatch):
    package = localized.make(tmp_path, monkeypatch)
    pins = package.prepare()
    supplement = package.location, pins["supplement_sha256"]
    digest = lib.sha(package.originals[localized.JA])
    return package.basis, supplement, digest


def test_pinned_language_preview_rechecks_permission_before_reuse(localized_pdf, tmp_path, monkeypatch):
    source, supplement, digest = localized_pdf
    review = Review({digest: "approved"})
    first = (tmp_path / "first").resolve()
    result = offline.build(source, first, review, 1, supplement=supplement)
    assert result["pages"] == 2 and result["documents"] == 1
    old = lib.Library.load(first / "previews.json", result["manifest_sha256"])
    assert list(old.index.documents) == [digest]
    second = (tmp_path / "second").resolve()
    for verdict in ("intranet_only", "source_only"):
        with pytest.raises(ValueError, match="No eligible"):
            offline.build(
                source, second, Review({digest: verdict}), 1, reuse=old, supplement=supplement
            )
    monkeypatch.setattr(offline.media_verify, "pdf", lambda raw, row: False)
    with pytest.raises(ValueError, match="No eligible"):
        offline.build(source, second, review, 1, reuse=old, supplement=supplement)
    assert not second.exists()


@pytest.mark.parametrize("damage", ["pin", "file", "receipt", "source"])
def test_language_preview_requires_reviewed_snapshot_and_text(localized_pdf, damage):
    source, (root, pin), digest = localized_pdf
    if damage == "pin":
        pin = "b" * 64
    elif damage == "source":
        (root / "pages" / localized.JA).write_bytes(b"other")
    else:
        path = root / "objects" / digest[:2] / digest
        if damage == "receipt":
            path = (root / "text" / path.relative_to(root)).with_suffix(".json.gz")
        assert path.is_file()
        path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises(HTTPException):
        offline.sources(source, Review({digest: "approved"}), supplement=(root, pin))


def test_page_bytes_and_metadata(prepared, key, monkeypatch):
    store, asset, route, pin, raw = prepared
    headers = key(scopes=["files.read"], files_collections=["datasheets"])
    with TestClient(create_app(store)) as h:
        details = h.get(route, headers=headers).raise_for_status().json()
        assert rpc(h, headers, "get_original_file", {"asset_id": asset["asset_id"]}) == details
        assert details["pdf_preview"] == {"pages": 2, "format": "webp", "max_edge": 3072}
        assert details["links"] == {"original": route + "/original"}
        found = rpc(h, headers, "find_files", {"q": "Chip7.PDF", "collections": ["datasheets"]})
        assert found["results"][0]["pdf_preview"] == details["pdf_preview"]
        assert h.get(route + "/original", headers=headers).content == raw
        for i, color in enumerate([(255, 0, 0), (0, 0, 255)], 1):
            res = h.get(route + f"/pdf-pages/{i}", params=pin, headers=headers).raise_for_status()
            meta = res.headers
            assert meta["cache-control"] == "private, no-store"
            assert meta["cross-origin-resource-policy"] == "same-origin"
            assert meta["content-type"] == "image/webp"
            assert int(meta["content-length"]) == len(res.content)
            assert meta["x-page-sha256"] == lib.sha(res.content)
            assert meta["x-original-sha256"] == lib.sha(raw)
            assert (
                meta["x-revision"] == "1"
                and meta["x-pdf-page"] == str(i)
                and meta["x-pdf-pages"] == "2"
            )
            with Image.open(io.BytesIO(res.content)) as image:
                assert (
                    image.size == (int(meta["x-page-width"]), int(meta["x-page-height"])) == (300, 180)
                )
                assert image.getpixel((150, 90)) == color
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "datasheets")
    with session(create_app(store)) as h:
        assert h.get(route + "/pdf-pages/2", params=pin).raise_for_status().content == res.content
        assert (
            h.get(
                route + "/pdf-pages/2", params=pin, headers={"Forwarded": "for=127.0.0.1"}
            ).status_code
            == 401
        )


def test_independent_reader_checks_both_catalogs_and_original_digest(prepared, monkeypatch):
    store = prepared[0]
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setattr(checks, "COLLECTIONS", ("datasheets",))
    monkeypatch.setattr(visual, "PDFS", "datasheets")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "datasheets")
    idx = store.pdf_previews.root / "previews.json"
    with pytest.raises(checks.Mismatch, match="wrong_manifest_digest"):
        visual.index(idx, "0" * 64)
    docs = visual.index(idx, lib.sha(idx.read_bytes()))
    with session(create_app(store)) as h:
        verify = checks.Reader(h, checks.Pace(73))
        visual.verify(verify, docs)
        assert verify.counts["unique_physical_pages"] == verify.counts["frames"] == 2
        assert verify.counts["eligible_bindings"] == verify.counts["get_original_file_pairs"] == 1
        assert verify.counts["stale_denied"] == 2
        next(iter(docs.values()))["pages"][0]["sha256"] = "1" * 64
        with pytest.raises(checks.Mismatch, match="wrong_header_x-page-sha256"):
            visual.verify(checks.Reader(h, checks.Pace(73)), docs)
    with session(
        create_app(replace(store, pdf_review=Review({prepared[3]["sha256"]: "source_only"})))
    ) as h:
        verify = checks.Reader(h, checks.Pace(73))
        visual.verify(verify, {})
        assert verify.counts["denied"] == 1 and verify.counts["frames"] == 0


def test_pins_and_collection_permissions(prepared, key):
    store, _, route, pin, _ = prepared
    reader = key(scopes=["files.read"], files_collections=["datasheets"])
    other = key(scopes=["files.read"], files_collections=["products-docs"])
    text = key(scopes=["text.read"], text_collections=["datasheets"])
    url = route + "/pdf-pages/1"
    with TestClient(create_app(store)) as h:
        for who, status in [({}, 401), (other, 404), (text, 403)]:
            assert h.get(url, headers=who, params=pin).status_code == status
        for extra, status in [
            ({"revision": "2"}, 409),
            ({"sha256": "1" * 64}, 409),
            ({"sha256": "bad"}, 400),
            ({"revision": "01"}, 400),
            ({"q": "other"}, 400),
        ]:
            assert h.get(url, headers=reader, params={**pin, **extra}).status_code == status
        assert (
            h.get(
                url + "?revision=2", params=[*pin.items(), ("revision", "2")], headers=reader
            ).status_code
            == 400
        )
        assert h.get(route + "/pdf-pages/3", headers=reader, params=pin).status_code == 404
        for page in ("0", "-2", "01", "a", "1.5", "1234567"):
            assert h.get(route + "/pdf-pages/" + page, headers=reader, params=pin).status_code == 400


@pytest.mark.parametrize("decision", [None, "unknown", "intranet_only", "source_only", "missing"])
def test_fails_closed_without_affirmative_review(prepared, key, decision):
    store, _, route, pin, raw = prepared
    headers = key(scopes=["files.read"], files_collections=["datasheets"])
    if decision == "missing":
        store = replace(store, pdf_previews=None)
    else:
        decisions = {} if decision == "unknown" else {pin["sha256"]: decision}
        store = replace(store, pdf_review=Review(decisions if decision else None))
    with TestClient(create_app(store)) as h:
        assert "pdf_preview" not in h.get(route, headers=headers).raise_for_status().json()
        assert h.get(route + "/pdf-pages/1", params=pin, headers=headers).status_code == 404
        if decision not in ("unknown", "source_only"):
            assert h.get(route + "/original", headers=headers).content == raw


@pytest.mark.parametrize("problem", ["changed", "missing", "swapped", "link", "dirlink"])
def test_damaged_preview_does_not_disable_original(prepared, key, problem):
    store, _, route, pin, raw = prepared
    reader = key(scopes=["files.read"], files_collections=["datasheets"])
    folder = lib.object_dir(store.pdf_previews.root, pin["sha256"])
    first = folder / "1.webp"
    if problem == "dirlink":
        copy = folder.rename(folder.with_name("copy"))
        folder.symlink_to(copy, target_is_directory=True)
    elif problem == "link":
        first.symlink_to(first.rename(folder / "copy"))
    elif problem == "missing":
        first.unlink()
    elif problem == "changed":
        first.write_bytes(bytes(first.stat().st_size))
    else:
        first.write_bytes((folder / "2.webp").read_bytes())
    with TestClient(create_app(store)) as h:
        r = h.get(route + "/pdf-pages/1", headers=reader, params=pin)
        assert r.status_code == 503 and b"RIFF" not in r.content
        assert h.get(route + "/original", headers=reader).content == raw


def test_bad_pdf_and_denied_binding_cannot_reuse_page(prepared, key):
    store, asset, route, pin, raw = prepared
    for extra in (
        {"availability": "reference_only"},
        {"source_review": "model_conflict"},
        {"source": "manual"},
        {"ext": "png"},
        {"size_bytes": len(raw) + 1},
        {"distribution_notice": "source_only"},
    ):
        assert lib.metadata(store, {**asset, **extra}) is None
    for extra in ({"pages": 3}, {"method": "restricted"}, {"method": "empty"}, {"text_sha256": None}):
        assert lib.metadata(store, {**asset, "media": {**asset["media"], **extra}}) is None
    reader = key(scopes=["files.read"], files_collections=["datasheets"])
    path = sync.blob_path(store, pin["sha256"])
    with TestClient(create_app(store)) as h:
        assert h.get(route + "/pdf-pages/2", params=pin, headers=reader).status_code == 200
        path.unlink()
        path.write_bytes(bytes(len(raw)))
        assert h.get(route + "/pdf-pages/1", params=pin, headers=reader).status_code == 503


def test_read_and_get_clients_require_a_verified_page(prepared, key, tmp_path, monkeypatch):
    store, asset, _route, pin, _ = prepared
    reader = key(
        scopes=["files.read", "text.read", "search"],
        files_collections=["datasheets"],
        text_collections=["datasheets"],
        search_collections=["datasheets"],
    )
    with service(store, True) as h:
        h.headers.update(reader)
        for mcp in (False, True):
            flags = ["--mcp"] if mcp else []
            meta = files.metadata(h, mcp, "get_original_file", {"asset_id": asset["asset_id"]})
            assert (
                files.file_results({"outcome": "found", "results": [meta], "total": 1})["results"][0][
                    "pdf_preview"
                ]["pages"]
                == 2
            )
            dest = tmp_path / f"from-file{mcp}.webp"
            args = files.parse(
                [
                    "get",
                    *flags,
                    "--asset-id",
                    asset["asset_id"],
                    "--sha256",
                    pin["sha256"],
                    "--output",
                    str(dest),
                    "--pdf-page",
                    "2",
                ]
            )
            receipt = files.get(h, args)
            assert receipt["page"] == 2 and receipt["page_sha256"] == lib.sha(dest.read_bytes())
            with pytest.raises(files.Failure):
                files.get(h, args)
            results = query.content(
                h, query.parse(["ready", *flags, "--collection", "datasheets", "--retrieval", "local"])
            )
            assert results["outcome"] == "found" and results["results"][0]["citation"]["page"] == 2
            quoted = {"content": results}
            pipe = io.TextIOWrapper(io.BytesIO(json.dumps(quoted).encode()))
            output = tmp_path / f"from-query{mcp}.webp"
            monkeypatch.setattr(sys, "stdin", pipe)
            parsed = read.parse([*flags, "--from-query", "1", "--page-image", str(output)])
            assert parsed.page == 2 and parsed.line is None
            expected = results["results"][0]["citation"]["sha256"]
            assert expected == pin["sha256"] and parsed.page_pin == (expected, "datasheets")
            for invalid in [("a" * 64, "datasheets"), (expected, "wrong")]:
                parsed.page_pin = invalid
                with pytest.raises(files.Failure) as rejected:
                    read.request(h, parsed)
                assert rejected.value.report["error"] == "identity_mismatch"
                assert not output.exists()
            parsed.page_pin = (expected, "datasheets")
            result = read.request(h, parsed)
            assert result["page_image"] == receipt and result["text"].startswith("Pin 7")
            assert result["citation"]["sha256"] == expected
            assert output.read_bytes() == dest.read_bytes()
            h1 = tmp_path / f"from-ids{mcp}.webp"
            params = read.parse(
                [
                    *flags,
                    "--doc-id",
                    asset["doc_id"],
                    "--asset-id",
                    asset["asset_id"],
                    "--revision",
                    "1",
                    "--page",
                    "1",
                    "--page-image",
                    str(h1),
                ]
            )
            assert (
                read.request(h, params)["page_image"]["page"] == 1
                and h1.read_bytes() != dest.read_bytes()
            )
            with pytest.raises(files.Failure):
                read.request(h, params)
