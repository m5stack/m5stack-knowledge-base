"""Read an admitted handbook rendition and a pre-existing catalog manual."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from kb import pdf_previews, worker
from kb.app import create_app
from kb.center import HANDBOOK
from kb.client import fetch_original, preview
from kb.pdf_review import Review
from ops import pdf_previews as offline
from tests import test_handbook_sync as sync

site = sync.site
candidate = sync.candidate
reviewed = sync.reviewed


def test_manual_preview_requires_approved_source(candidate, reviewed, site, tmp_path, admin):
    item = candidate()
    item.prepare()
    raw = site.files[sync.PDF]
    sha = sync.digest(raw)
    policy = Review({sha: "approved"})
    folder = (tmp_path / "preview").resolve()
    index = pdf_previews.Manifest(
        format=pdf_previews.FORMAT,
        renderer=pdf_previews.RENDERER,
        documents={sha: offline._render_pdf(folder, sha, raw)},
    )
    library = pdf_previews.Library(folder, index)
    store = replace(reviewed, pdf_review=policy, pdf_previews=library)
    item.apply(store)
    worker.run(store, once=True)
    with TestClient(create_app(store)) as http:
        http.headers.update(sync._reader(http, admin))
        args = fetch_original.parse(
            ["find", "--collection", HANDBOOK, "--filters", '{"role":"manual"}']
        )
        (pin,) = fetch_original.find(http, args)["results"]
        assert pin["pdf_preview"]["pages"] == 1
        manual = fetch_original.original(http, True, pin["asset_id"], pin["sha256"])
        output = tmp_path / "verified.webp"
        preview.image(http, manual, 1, output)
        assert output.read_bytes() == library.frame(pin["sha256"], 1)[1]
        for bad in (
            {"role": "component"},
            {"source": "product-media"},
            {"collection": "datasheets"},
            {"media": "invalid"},
            {"links": ["invalid"]},
            {"asset_id": None},
            {"distribution_notice": "intranet_only"},
            {"media": manual["media"] | {"method": "restricted"}},
        ):
            with pytest.raises(fetch_original.Failure):
                preview.available(manual | bad)


def test_catalog_revision_is_still_a_checked_attachment_field(candidate, reviewed, site, admin):
    raw = site.files[sync.PDF]
    sync._external(reviewed, raw)
    item = candidate(approve=False)
    item.prepare(existing=sync._inventory(reviewed))
    item.apply(reviewed)
    worker.run(reviewed, once=True)
    with TestClient(create_app(reviewed)) as http:
        http.headers.update(sync._reader(http, admin, files=(HANDBOOK, "datasheets")))
        chip = sync._one(reviewed, "chip")
        view = fetch_original.metadata(http, True, "read", sync._ref(chip))["citation"]
    (link,) = fetch_original.guide_fields(view)["handbook"]["attachments"]
    assert link["source_rev"] == "1" and link["sha256"] == sync.digest(raw)
    for bad in ("0", "01", "-1", "1.0", "unsafe/path", "a" * 39, str(2**63), True):
        view["handbook"]["attachments"][0]["source_rev"] = bad
        with pytest.raises(fetch_original.Failure):
            fetch_original.guide_fields(view)
    for collection in (HANDBOOK, "product-pdfs"):
        view["handbook"]["attachments"][0] = link | {"collection": collection, "target_role": "manual"}
        with pytest.raises(fetch_original.Failure):
            fetch_original.guide_fields(view)
