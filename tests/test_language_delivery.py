"""Exercise independent localized media acceptance through the normal guest HTTP and MCP paths."""

import json
import sys
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from benchmarks import check_media_delivery as check
from benchmarks import check_pdf_previews as visual
from kb import pdf_previews
from kb.app import create_app
from kb.db import transaction
from kb.pdf_review import Review
from kb.worker import run
from ops import pdf_previews as render
from ops import product_media_protocol
from tests import test_media_supplement as language
from tests import test_media_sync as media
from tests.test_media_delivery import SITE, put, sha


@pytest.fixture
def localized(tmp_path, monkeypatch):
    # Add synthetic bindings in all six public collections, including
    # Markdown, HTML, reference-style and encoded relative Git links.
    source = (
        language.PHOTO
        + '<img alt="Sample" src="detail%20A.png">\n'
        + media.CHIP
        + "## 原理图\n[Main][board]\n[board]: ../core/board.PDF\n"
        + media.EMBED
    )
    monkeypatch.setattr(language, "PHOTO", source)
    fixture = language.make(tmp_path, monkeypatch)
    folder = fixture.basis
    monkeypatch.setattr(product_media_protocol, "read_git", lambda *a: media.PROTOCOL)
    product_media_protocol.prepare(folder / "products", tmp_path, folder / "protocols")
    manifest, _ = media.pack(
        folder,
        {
            "front.png": media.png(2),
            "detail A.png": media.png(4),
            "Chip7.PDF": media.pdf("Spec"),
            "board.PDF": media.pdf("Main"),
        },
    )
    media.pack(folder, {"commands.pdf": media.pdf("Command")}, part="protocol-media")
    for name in ("large", "exceptions", "legacy-media"):
        media.seal(folder, manifest | {"entries": []}, {}, name)
    pins = fixture.prepare()
    path = fixture.location / "supplement.json"
    spec = json.loads(path.read_bytes())
    return SimpleNamespace(
        package=fixture,
        folder=folder,
        pins=pins,
        path=path,
        spec=spec,
        pdf=sha(fixture.originals[language.JA]),
        image=sha(fixture.originals[language.EN]),
    )


@pytest.fixture
def delivered(localized, store, monkeypatch):
    p = localized
    store.migrate()
    media.sync_products(store, p.folder)
    language.apply(store, p.package, p.pins)
    assert run(store, once=True) == {"ready": 5}
    monkeypatch.setenv("KB_LAN_HOSTS", "guest.invalid")
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", ",".join(check.COLLECTIONS))
    p.bundle = check.Bundle(p.folder, **p.pins)
    return p


def session(store):
    return TestClient(create_app(store), base_url=SITE, client=("127.0.0.1", 12345))


def reader(http):
    check.verify_reader(http)
    return check.Reader(http, check.Pace(70))


@pytest.mark.parametrize("show", [False, True])
def test_supplement_guest_original_binding_and_pages(delivered, store, monkeypatch, show):
    p = delivered
    bare = check.Bundle(p.folder)
    assert bare.seal != p.bundle.seal
    assert p.bundle.stats["accepted_positions"][check.LANGUAGE] == 2
    assert p.bundle.stats["language_pages"] == 2
    assert p.bundle.stats["markdown"] == bare.stats["markdown"] == 3
    assert p.bundle.stats["bindings"] == bare.stats["bindings"] + 2
    assert p.bundle.stats["supplement_sha256"] == p.pins["supplement_sha256"]
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=? WHERE id='products-docs'", (int(show),))
    monkeypatch.setattr(check, "CHUNK", 7)
    with session(store) as http:
        view = reader(http)
        check.run(
            view, p.bundle, originals="all" if show else "sample", pdf_pages="all" if show else "sample"
        )
        assert view.counts["language_bindings"] == view.counts["language_originals"] == 2
        assert view.counts["language_pdf_pages"] == 2
        assert view.counts["markdown_texts"] == 3
        assert view.counts["ocr_pages"] == 4
        with pytest.raises(check.Mismatch, match="unexpected_language_binding"):
            check.run(reader(http), bare)


@pytest.mark.parametrize("mode", ["source_only", "intranet_only"])
def test_independent_language_decision(delivered, store, tmp_path, mode):
    p = delivered
    decisions = dict.fromkeys(p.bundle.receipts, "approved")
    receipt = tmp_path / "review.json"
    del decisions[p.pdf]
    put(receipt, decisions)
    with pytest.raises(check.Mismatch, match="incomplete_pdf_review"):
        check.Bundle(p.folder, review=receipt, **p.pins)
    decisions[p.pdf] = mode
    put(receipt, decisions)
    bundle = check.Bundle(p.folder, review=receipt, **p.pins)
    with session(replace(store, pdf_review=Review(decisions))) as http:
        view = reader(http)
        check.run(view, bundle, originals="all", pdf_pages="all")
        assert view.counts["language_bindings"] == 2
        assert view.counts["language_originals"] == (1 if mode == "source_only" else 2)
        assert view.counts["language_pdf_pages"] == (0 if mode == "source_only" else 2)
        assert view.counts["source_only_denied"] == int(mode == "source_only")


def test_relative_address_requires_exact_link_no_url_fetch():
    row = {
        "path": "static/zh_CN/core/First.md",
        "line": 1,
        "column": 10,
        "url": "/zh_CN/core/cover%20A.png",
        "filename": "cover A.png",
    }
    check.verify_line("![Front](../core/cover%20A.png)", row)
    check.verify_line("![Front][ref]\n[ref]: ./cover%20A.png", row | {"column": 1})
    for bad in (
        "cover%20A.png?other",
        "cover%20A.pngX",
        "other/cover%20A.png",
        "../../../zh_CN/core/cover%20A.png",
        "../core%2fcover%20A.png",
    ):
        with pytest.raises(check.Mismatch, match="unmatched_relative_link"):
            check.verify_line(f"![Front]({bad})", row)
    with pytest.raises(check.Mismatch, match="unmatched_relative_link"):
        check.verify_line("![Front](./cover%20A.png)", row | {"column": 12})


def test_supplement_digest_cli_before_network(localized, monkeypatch, capsys):
    p = localized
    directory = ["--supplement", str(p.package.location)]
    digest = ["--supplement-sha256", p.pins["supplement_sha256"]]
    monkeypatch.setattr(check, "client", lambda **kw: pytest.fail("unexpected network"))

    def cli(*extra, status=1):
        monkeypatch.setattr(sys, "argv", ["check", str(p.folder), *extra])
        assert check.main() == status
        return json.loads(capsys.readouterr().out)

    assert cli(*directory)["error"] == cli(*digest)["error"] == "supplement_pin_pair"
    assert cli(*directory, digest[0], "0" * 64)["error"] == "wrong_supplement_digest"
    old = cli("--offline", status=0)["input"]["input_sha256"]
    args = [*directory, *digest]
    assert cli(*args, "--expect", old)["error"] == "different_bundle"
    result = cli("--offline", *args, status=0)["input"]
    assert result["supplement_sha256"] == digest[-1]
    assert cli("--offline", *args, "--expect", result["input_sha256"], status=0)["passed"]


def test_public_proof_must_be_unmodified_and_local(localized, tmp_path):
    p = localized
    src = p.package.location / "pages" / language.JA
    kept = tmp_path / "copy.md"
    src.rename(kept)
    src.symlink_to(kept)
    with pytest.raises(check.Mismatch, match="symlink_input"):
        check.Bundle(p.folder, **p.pins)
    src.unlink()
    page = kept.read_bytes().replace(b"SKU:T1", b"SKU:T1-B")
    src.write_bytes(page)
    with pytest.raises(check.Mismatch, match="language_page_digest"):
        check.Bundle(p.folder, **p.pins)
    entry = next(e for e in p.spec["entries"] if e["row"]["sha256"] == p.pdf)
    entry["row"]["page_sha256"] = sha(page)
    pin = put(p.path, p.spec)
    with pytest.raises(check.Mismatch, match="language_page_sku"):
        check.Bundle(p.folder, supplement=p.package.location, supplement_sha256=pin)


def test_offline_refuses_changed_proof_object_or_receipt(localized, tmp_path):
    p = localized
    entry = next(item for item in p.spec["entries"] if item["row"]["sha256"] == p.pdf)
    for override, expected in (
        ({"purpose": "packaging_reference"}, "language_pdf"),
        ({"line_sha256": "0" * 64}, "language_line_digest"),
        ({"row": entry["row"] | {"source_rev": "a" * 40}}, "language_owner"),
        ({"row": entry["row"] | {"sku": "T1/V2"}}, "language_owner"),
        ({"row": entry["row"] | {"label": "other"}}, "language_link_metadata"),
        ({"row": entry["row"] | {"column": 1}}, "unmatched_source_line"),
        ({"row": entry["row"] | {"url": "https://invalid.example/a.pdf"}}, "unmatched_source_line"),
        ({"row": entry["row"] | {"page_sha256": "3" * 64}}, "language_page_digest"),
        ({"row": entry["row"] | {"sha256": p.image}}, "duplicate_language_binding"),
        ({"receipt": entry["receipt"] | {"sha256": p.image}}, "language_receipt"),
        ({"receipt": entry["receipt"] | {"copyable": False}}, "pdf_permission_mismatch"),
    ):
        # Put the image first so duplicate bytes must be refused, not read.
        photo = next(e for e in p.spec["entries"] if e["row"]["sha256"] == p.image)
        pin = put(p.path, p.spec | {"entries": [photo, entry | override]})
        with pytest.raises(check.Mismatch, match=expected):
            check.Bundle(p.folder, supplement=p.package.location, supplement_sha256=pin)
    for override in ({"source_rev": "0" * 40}, {"products_sha256": "0" * 64}):
        pin = put(p.path, p.spec | override)
        with pytest.raises(check.Mismatch, match="language_snapshot"):
            check.Bundle(p.folder, supplement=p.package.location, supplement_sha256=pin)
    pins = p.pins | {"supplement_sha256": put(p.path, p.spec)}
    bundle = check.Bundle(p.folder, **pins)
    text = p.package.location / "text/objects" / p.pdf[:2] / (p.pdf + ".json.gz")
    text.write_bytes(b"unverified")
    with pytest.raises(check.Mismatch, match="changed_extraction"):
        bundle.pdf(p.pdf)
    with pytest.raises(check.Mismatch, match="input_length_mismatch"):
        check.Bundle(p.folder, **pins)
    original = p.package.location / "objects" / p.pdf[:2] / p.pdf
    original.write_bytes(b"\0" * original.stat().st_size)
    with pytest.raises(check.Mismatch, match="input_hash_mismatch"):
        check.Bundle(p.folder, **pins)
    policy = tmp_path / "rejected.json"
    put(policy, {p.pdf: "model_conflict"})
    original.unlink()
    text.unlink()
    with pytest.raises(check.Mismatch, match="rejected_language_object"):
        check.Bundle(p.folder, rejected=policy, **pins)


def test_fail_on_missing_changed_or_ambiguous_reference(delivered, store):
    p = delivered
    with session(store) as http:
        view = reader(http)
        rows = view.catalog()
        image = next(r for r in rows if r["sha256"] == p.image)
        rest = [r for r in rows if r != image]
        altered = deepcopy(image)
        reference = altered["source_reference"]
        if "path_in_repo" in reference:
            del reference["path_in_repo"]
        else:
            reference["path_in_repo"] = language.EN
        with pytest.raises(check.Mismatch, match="language_path_visibility"):
            check.reconcile(view, p.bundle, [*rest, altered])
        with pytest.raises(check.Mismatch, match="incomplete_media_coverage"):
            check.reconcile(view, p.bundle, rest)
        with pytest.raises(check.Mismatch, match="duplicate_language_binding"):
            check.reconcile(view, p.bundle, [*rows, image])
        for key, value in (
            ("sku", "U1-B"),
            ("product", "Other"),
            ("match_scope", "timing_diagram"),
            ("source_reference", None),
            ("title", "Standard accessories"),
            ("related_products", ["Other"]),
            ("source_citation", {"collection": check.PRODUCTS}),
            ("source_unavailable", True),
            ("ext", "webp"),
            ("series", "Wrong group"),
        ):
            with pytest.raises(check.Mismatch, match="language"):
                check.reconcile(view, p.bundle, [*rest, image | {key: value}])
        for key, value in (
            ("path_in_repo", language.JA),
            ("locale", "zh_CN"),
            ("line", 0),
            ("column", 1),
            ("sha256", p.pdf),
            ("line_sha256", p.image),
            ("source_rev", "3" * 40),
            ("collection", "pdf-extractions"),
            ("asset_id", "unexpected"),
        ):
            altered = deepcopy(image)
            altered["source_reference"][key] = value
            with pytest.raises(check.Mismatch, match="wrong_language_reference"):
                check.reconcile(view, p.bundle, [*rest, altered])
        for key, value in (
            ("language_proof", {}),
            ("filename", "wrong.png"),
            ("label", "Standard accessories"),
            ("width", 9),
        ):
            altered = deepcopy(image)
            altered["media"][key] = value
            with pytest.raises(check.Mismatch):
                check.reconcile(view, p.bundle, [*rest, altered])


def test_previews_require_each_approved_language_page(delivered, tmp_path, store):
    p = delivered
    folder = (tmp_path / "rendered").resolve()
    entry = next(e for e in p.spec["entries"] if e["row"]["sha256"] == p.pdf)
    digest, doc = render.prepare((folder, p.package.location, entry["row"]))
    decisions = dict.fromkeys(p.bundle.receipts, "source_only") | {digest: "approved"}
    index = folder / "previews.json"
    pin = put(
        index,
        pdf_previews.serialize(
            {
                "format": pdf_previews.FORMAT,
                "renderer": pdf_previews.RENDERER,
                "documents": {digest: doc.model_dump()},
            }
        ),
    )
    docs = visual.index(index, pin)
    active = replace(
        store, pdf_previews=pdf_previews.Library.load(index, pin), pdf_review=Review(decisions)
    )
    with session(active) as http:
        with pytest.raises(check.Mismatch, match="missing_from_manifest"):
            visual.verify(reader(http), {})
        view = reader(http)
        visual.verify(view, docs, all_bindings=True)
        assert view.counts["unique_physical_pages"] == view.counts["frames"] == 2
        assert view.counts["denied"] == 3
        assert view.counts["eligible_bindings"] == 1
        docs[digest]["pages"][1]["sha256"] = "0" * 64
        with pytest.raises(check.Mismatch, match="wrong_header_x-page-sha256"):
            visual.verify(reader(http), docs)
