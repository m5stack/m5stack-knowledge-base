"""A page rendition cannot outlive the authorized file or a reader's permissions."""

import io
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from kb import pdf_previews as lib
from kb.access import revoke
from kb.app import create_app
from kb.client import preview
from kb.client.fetch_original import Failure
from kb.db import transaction
from kb.pdf_review import Review
from ops import pdf_previews as offline
from tests.test_pdf_previews import bundle, prepared  # noqa: F401


@pytest.mark.parametrize("cancel", ["key", "document"])
def test_withdrawal_during_read(prepared, key, monkeypatch, cancel):  # noqa: F811
    store, asset, base, pin, _ = prepared
    reader = key(scopes=["files.read"], files_collections=["datasheets"])
    with TestClient(create_app(store)) as h:
        original = lib.Library.frame
        identity = h.get("/api/v1/me", headers=reader).raise_for_status().json()["id"]

        def withdraw(*args):
            result = original(*args)
            with store.connect() as db, transaction(db):
                if cancel == "key":
                    revoke(db, "test", identity)
                else:
                    db.execute(
                        "UPDATE documents SET deleted_at='withdrawn' WHERE doc_id=?", (asset["doc_id"],)
                    )
            return result

        monkeypatch.setattr(lib.Library, "frame", withdraw)
        res = h.get(base + "/pdf-pages/2", headers=reader, params=pin)
        assert res.status_code == (401 if cancel == "key" else 404)
        assert "x-page-sha256" not in res.headers and b"WEBP" not in res.content


def test_fail_closed_when_the_approved_index_is_replaced(prepared, monkeypatch):  # noqa: F811
    store, _, _, _, _ = prepared
    path = store.pdf_previews.root / "previews.json"
    raw = path.read_bytes()
    monkeypatch.setenv("KB_PDF_PREVIEW_MANIFEST", str(path))
    monkeypatch.delenv("KB_PDF_PREVIEW_SHA256", raising=False)
    assert lib.Library.from_env() is None
    monkeypatch.setenv("KB_PDF_PREVIEW_SHA256", lib.sha(raw))
    assert lib.Library.from_env() == store.pdf_previews
    path.write_bytes(raw + b" ")
    assert lib.Library.from_env() is None
    path.write_bytes(raw)
    alt = path.with_suffix(".alt")
    alt.symlink_to(path)
    with pytest.raises(ValueError):
        lib.Library.load(alt, lib.sha(raw))
    a = json.loads(raw)
    bad = next(iter(a["documents"].values()))
    for obj in [
        {**a, "renderer": "other"},
        {**a, "documents": {"../preview": bad}},
        {**a, "documents": {"1" * 64: {"pages": [], "size_bytes": 1}}},
        {**a, "documents": {"1" * 64: {**bad, "size_bytes": True}}},
        {**a, "documents": {"1" * 64: {**bad, "pages": [{**bad["pages"][0], "width": 3073}]}}},
    ]:
        payload = lib.serialize(obj)
        path.write_bytes(payload)
        with pytest.raises(ValueError):
            lib.Library.load(path, lib.sha(payload))


@pytest.mark.parametrize("decision", ["source_only", "intranet_only", "unknown"])
def test_do_not_render_a_pdf_without_explicit_distribution_rights(bundle, decision):  # noqa: F811
    folder, raw, _ = bundle
    with pytest.raises(ValueError):
        offline.sources(folder, Review({lib.sha(raw) if decision != "unknown" else "5" * 64: decision}))


def test_never_render_on_inconsistent_permissions(bundle):  # noqa: F811
    folder, _, review = bundle
    path = folder / "media/manifest.json"
    report = folder / "text" / (lib.sha(path.read_bytes()) + ".json")
    before = json.loads(report.read_bytes())
    manifest = json.loads(path.read_bytes())
    for permissions in ({"printable": False}, {"copyable": False}, {"encrypted": True}):
        row = {**manifest["entries"][0], **permissions}
        payload = lib.serialize({**manifest, "entries": [row]})
        path.write_bytes(payload)
        new = folder / "text" / (lib.sha(payload) + ".json")
        new.write_bytes(lib.serialize({**before, "manifest_sha256": lib.sha(payload)}))
        with pytest.raises(ValueError):
            offline.sources(folder, review)


@pytest.mark.parametrize(
    "mistake",
    [
        "alternate",
        "size",
        "wrong_digest",
        "page",
        "pages",
        "revision",
        "original",
        "mime",
        "animated",
        "frame_size",
        "extra_bytes",
        "no_preview",
        "redirect",
        "restricted",
    ],
)
def test_consumer_rejects_mixed_assets_or_http_errors(tmp_path, mistake):
    digest = "1" * 64
    buf = io.BytesIO()
    im = Image.new("RGB", (10, 7), "red")
    if mistake == "animated":
        im.save(
            buf, "WEBP", lossless=True, save_all=True, append_images=[Image.new("RGB", im.size, "blue")]
        )
    else:
        im.save(buf, "WEBP", lossless=True)
    data = buf.getvalue()
    if mistake == "extra_bytes":
        data += b"0"
    response = {
        "content-type": "image/webp",
        "content-length": str(len(data)),
        "x-page-width": "10",
        "x-page-height": "7",
        "x-page-sha256": lib.sha(data),
        "x-original-sha256": digest,
        "x-revision": "2",
        "x-pdf-page": "1",
        "x-pdf-pages": "2",
    }
    changes = {
        "size": {"content-length": str(lib.MAX_FRAME + 1)},
        "wrong_digest": {"x-page-sha256": digest},
        "page": {"x-pdf-page": "2"},
        "pages": {"x-pdf-pages": "3"},
        "revision": {"x-revision": "3"},
        "original": {"x-original-sha256": "a" * 64},
        "mime": {"content-type": "image/png"},
        "frame_size": {"x-page-width": "9"},
    }
    response.update(changes.get(mistake, {}))
    calls = []

    def handle(req):
        calls.append(req)
        assert req.url.path == "/api/v1/files/A/pdf-pages/1"
        return httpx.Response(
            302 if mistake == "redirect" else 200, headers=response, stream=httpx.ByteStream(data)
        )

    dest = tmp_path / "example.webp"
    asset = {
        "asset_id": "A",
        "revision": 2,
        "sha256": digest,
        "availability": "available",
        "media": {"pages": 2, "method": "text"},
        "source": "product-media",
        "ext": "pdf",
        "links": {"original": "/api/v1/files/A/original"},
        "pdf_preview": {"format": "webp", "pages": 2, "max_edge": 3072},
    }
    if mistake == "no_preview":
        asset.pop("pdf_preview")
    if mistake == "alternate":
        asset["links"]["original"] = "https://unrelated.invalid/original"
    if mistake == "restricted":
        asset["media"]["method"] = "restricted"
    with (
        httpx.Client(base_url="https://test.invalid", transport=httpx.MockTransport(handle)) as h,
        pytest.raises(Failure),
    ):
        preview.image(h, asset, 1, dest)
    assert len(calls) == (0 if mistake in {"no_preview", "alternate", "restricted"} else 1)
    assert not dest.exists() and not any(tmp_path.iterdir())
