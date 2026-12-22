"""Pinned, synthetic Git fixtures for product translations, never real secrets or downloads."""

import hashlib
import json
import subprocess

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from kb.db import canonical
from kb.parsers import parse
from ops import product_language_source as source
from ops.center_safety import MARKER

SUFFIX = "unit/Sample One.md"
TAG = '<span class="product-sku">SKU:Q7</span>'
BODY = "# Sample One\n\n" + TAG + "\n\nRead the labelled input before turning on the controller.\n"
JA = BODY.replace(
    "Read the labelled input before turning on the controller.",
    "電源を入れる前に、本体の横に表示された入力電圧をよく確認してください。",
)
SHARE = "https://burner.m5stack.com/share/firmware/a1B2c3"


def _git(docs, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(docs),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.autocrlf=false",
                *args,
            ]
        )
        .decode()
        .strip()
    )


def _put(docs, route, data):
    dst = docs / "static" / route
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data if isinstance(data, bytes) else data.encode())
    return dst


def _catalog(docs, loc, rows):
    path = docs / source.CATALOGS[loc]
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps({"Products": rows}))


def _row(loc, **changes):
    return {
        "name": "Sample One",
        "sku": "Q7",
        "series": "Alpha" if loc == "zh_CN" else "Translated",
        "link": f"/{loc}/unit/Sample One",
        "public": True,
        **changes,
    }


def _snapshot(docs):
    _git(docs, "add", "-A")
    _git(docs, "commit", "-qm", "Fixture")
    return _git(docs, "rev-parse", "HEAD")


@pytest.fixture
def docs(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    _git(root, "init", "-q")
    for lang in source.CATALOGS:
        _catalog(root, lang, [_row(lang)])
        _put(root, lang + "/" + SUFFIX, JA if lang == "ja" else BODY)
    return root


def _prepare(docs, out):
    receipt = source.prepare(out, docs, _snapshot(docs))
    return receipt, source.load_bundle(out, expected_sha256=receipt["bundle_sha256"])


def test_original_bytes_pinned_paths_catalog_and_determinism(docs, tmp_path):
    raw = b"\xef\xbb\xbf" + BODY.replace("\n", "\r\n").encode() + b"More\r\r\nDetails\n"
    local = _put(docs, "en/" + SUFFIX, raw)
    _put(docs, "en/unit/Unknown.md", "Unlisted")
    first = _snapshot(docs)
    local.write_bytes(b"working-copy changes are not Git evidence")
    out = tmp_path / "initial"
    receipt = source.prepare(out, docs, first)
    assert receipt == source.prepare(tmp_path / "again", docs, first)
    assert receipt["locales"] == {"en": 1, "ja": 1}
    assert source.COLLECTION == source.SOURCE == "product-languages"
    manifest = source.load_bundle(out, expected_sha256=receipt["bundle_sha256"])
    assert sorted(manifest.catalog_sha256) == ["en", "ja", "zh_CN"]
    en, ja = manifest.pages
    assert en.path == "en/" + SUFFIX and en.source_url.endswith("en/unit/Sample%20One")
    assert en.locale == "en" and en.sku == "Q7" and en.series == "Alpha" and en.product == "Sample One"
    assert en.role == "product_reference" and en.family == "product"
    assert en.zh_sha256 == hashlib.sha256(BODY.encode()).hexdigest()
    assert not en.notices and not en.original_sha256
    assert source.read_page(out, en) == raw
    assert parse({"path": en.path}, raw).text == BODY + "More\n\nDetails\n"
    assert source.read_page(out, ja) == JA.encode()
    assert not (out / "pages" / "zh_CN").exists()
    assert not (out / "pages" / "en" / "unit" / "Unknown.md").exists()
    later = _snapshot(docs)
    for label, rev in enumerate(("HEAD", first[:12], "-h")):
        with pytest.raises(HTTPException):
            source.prepare(tmp_path / f"bad-{label}", docs, rev)
    with pytest.raises(HTTPException):
        source.prepare(tmp_path / "backward", docs, first, parents=[later])
    _put(docs, "en/" + SUFFIX, BODY + "English edition.\n")
    new = _snapshot(docs)
    source.prepare(tmp_path / "next", docs, new, parents=[first, first])
    assert source.load_bundle(tmp_path / "next").parents == [first]


def test_grouped_sku_shortening_translation_and_partial_feature(docs, tmp_path):
    for lang in source.CATALOGS:
        text = (JA if lang == "ja" else BODY).replace("SKU:Q7", "SKU:Q7/Q7-B")
        if lang == "ja":
            text = text.replace("span", "el-tag")
            _catalog(docs, lang, [_row(lang, name="見本 一号")])
        _put(docs, lang + "/" + SUFFIX, text + "\n## Coming soon\n")
    _, bundle = _prepare(docs, tmp_path / "out")
    en, ja = bundle.pages
    assert en.notices == ["grouped_sku", "partial_placeholder", "sku_shorthand"]
    assert set(ja.notices) == set(en.notices) | {"localized_name", "nonstandard_sku_tag"}
    assert ja.sku == "Q7" and ja.zh_sku == "Q7/Q7-B" and ja.product == en.product
    assert ja.aliases == ["見本 一号"] and not ja.related_products


def test_shared_code_requires_printed_label(docs, tmp_path):
    for loc in source.CATALOGS:
        _catalog(docs, loc, [_row(loc), _row(loc, name="Sample Two", link=f"/{loc}/unit/Two.md")])
        _put(docs, loc + "/unit/Two.md", BODY.replace("Sample One", "Sample Two"))
    _, bundle = _prepare(docs, tmp_path / "out")
    assert len(bundle.pages) == 4 and all("shared_sku" in p.notices for p in bundle.pages)
    _put(docs, "ja/" + SUFFIX, BODY.replace(TAG, ""))
    with pytest.raises(HTTPException):
        _prepare(docs, tmp_path / "missing")


def test_catalog_only_requires_matching_name_and_sets_notice(docs, tmp_path):
    _put(docs, "ja/" + SUFFIX, BODY.replace(TAG, ""))
    _, bundle = _prepare(docs, tmp_path / "out")
    ja = next(p for p in bundle.pages if p.locale == "ja")
    assert ja.notices == ["catalog_sku_only", "mixed_language"]


@pytest.mark.parametrize(
    "edit", ["catalog", "printed", "group", "multiple", "other", "comment", "hidden", "collision"]
)
def test_identity_conflicts_do_not_publish(docs, tmp_path, edit):
    out = tmp_path / "out"
    if edit == "catalog":
        _catalog(docs, "en", [_row("en", sku="Q8")])
    elif edit == "collision":
        _catalog(docs, "en", [_row("en"), _row("en", public=False)])
    else:
        body = {
            "printed": BODY.replace("Q7", "Q8"),
            "group": BODY.replace("Q7", "Q7/Q7-B"),
            "multiple": BODY + "\n" + TAG,
            "other": BODY.replace(TAG, "").replace("Sample One", "Sample Two"),
            "comment": BODY.replace(TAG, "<!-- " + TAG + " -->"),
            "hidden": BODY.replace(TAG, "```\n" + TAG + "\n```"),
        }[edit]
        _put(docs, "en/" + SUFFIX, body)
    with pytest.raises((HTTPException, ValueError)):
        source.prepare(out, docs, _snapshot(docs))
    assert not (out / source.MANIFEST).exists()


@pytest.mark.parametrize(
    "route",
    [
        "/en/../unit/a",
        "/ja/unit/a",
        "/en/unit/a%20b",
        "/en/unit/a?b",
        "/en/unit/a#b",
        "/en/unit/../../a",
    ],
)
def test_malformed_catalog_routes(docs, tmp_path, route):
    _catalog(docs, "en", [_row("en", link=route)])
    with pytest.raises((HTTPException, ValueError)):
        _prepare(docs, tmp_path / "out")


def test_exclusion_does_not_open_unpublished_objects(docs, tmp_path):
    _catalog(
        docs,
        "en",
        [
            _row("en"),
            _row("en", link="/en/unit/No blob", public=False),
            _row("en", link="/en/unit/_drafts/Private"),
            _row("en", link="/en/tutorial/Post"),
            _row("en", link="/en/unit/Orphan"),
        ],
    )
    _put(docs, "ja/" + SUFFIX, "# Sample One\n\n" + TAG + "\n\n準備中…")
    receipt, bundle = _prepare(docs, tmp_path / "out")
    assert len(bundle.pages) == 1
    assert receipt["skipped"] == {
        "not_public": 1,
        "outside_catalog": 2,
        "owner_withheld": 1,
        "empty_or_placeholder": 1,
    }


def test_selective_redaction_protects_repeats_and_retains_byte_evidence(docs, tmp_path):
    example = "sample_value_034"
    text = BODY + "SSID: <device> pwd: " + example + "\n\nRepeat " + example + " here.\n"
    raw = text.replace("\n", "\r\n").encode()
    _put(docs, "en/" + SUFFIX, raw)
    out = tmp_path / "out"
    receipt, bundle = _prepare(docs, out)
    en = bundle.pages[0]
    assert receipt["screened"] == 1 and en.notices == ["redacted"]
    assert en.original_sha256 == hashlib.sha256(raw).hexdigest()
    redacted = source.read_page(out, en)
    assert redacted == raw.replace(example.encode(), MARKER.encode())
    assert redacted.count(b"\r\n") == raw.count(b"\r\n")
    assert en.sha256 == hashlib.sha256(redacted).hexdigest()
    assert all(example.encode() not in f.read_bytes() for f in out.rglob("*") if f.is_file())


@pytest.mark.parametrize(
    "extra",
    [
        "public: false",
        "<!-- internal only -->",
        "<!-- draft: true -->",
        "https://person:sample@invalid.example/other",
        "https://example.invalid/files?%2574oken%253Dsample",
        "https://example.invalid/files?X-Amz-Signature=0123456789ABCDEFGHIJK&X-Amz-Expires=30&X-Amz-Date=20190910T012300Z&X-Amz-Credential=demo%2Ftest",
        "https://example.invalid/files?sig=short",
        "https://localhost/internal",
        "```\napi_key = sample_secret_42\n```",
        '<img src="image.jpg" onerror="void(0)">',
        "[click](javascript:void(0))",
        "password=ab",
        "pwd: sample1234\nRepeat %73ample1234",
    ],
)
def test_unsafe_source_is_withheld_without_writing_original(docs, tmp_path, extra):
    _put(docs, "en/" + SUFFIX, BODY + "\n" + extra + "\n")
    out = tmp_path / "out"
    receipt, bundle = _prepare(docs, out)
    assert sum(receipt["skipped"].values()) == 1
    assert [p.locale for p in bundle.pages] == ["ja"]
    assert not (out / "pages" / "en" / SUFFIX).exists()


def test_identical_official_firmware_link_is_a_reference_only(docs, tmp_path):
    for lang in source.CATALOGS:
        _put(docs, lang + "/" + SUFFIX, BODY + f"\n[Download]({SHARE})\n")
    out = tmp_path / "out"
    _, bundle = _prepare(docs, out)
    for p in bundle.pages:
        assert p.firmware_links == [hashlib.sha256(SHARE.encode()).hexdigest()]
        assert SHARE.encode() in source.read_page(out, p)
        assert not p.original_sha256
    # Removing the Chinese witness also invalidates the two matching translations.
    _put(docs, "zh_CN/" + SUFFIX, BODY)
    changed = tmp_path / "changed"
    _, bundle = _prepare(docs, changed)
    for p in bundle.pages:
        assert not p.firmware_links
        assert SHARE.encode() not in source.read_page(changed, p)
        assert p.original_sha256


@pytest.mark.parametrize(
    "link",
    [
        SHARE + "?preview=1",
        SHARE + "#entry",
        SHARE + "/more",
        SHARE + "X",
        SHARE.replace(".com/", ".com.invalid/"),
        SHARE.replace("https:", "http:"),
        SHARE.replace("https://", "https://person@"),
    ],
)
def test_redirect_or_unproved_firmware_share_is_never_published_verbatim(docs, tmp_path, link):
    for lang in source.CATALOGS:
        _put(docs, lang + "/" + SUFFIX, BODY + f"\n[Unproven]({link})\n")
    out = tmp_path / "out"
    _, bundle = _prepare(docs, out)
    for p in bundle.pages:
        data = source.read_page(out, p)
        assert link.encode() not in data and MARKER.encode() in data and not p.firmware_links


def test_malicious_hidden_copy_cannot_borrow_a_firmware_approval(docs, tmp_path):
    for lang in source.CATALOGS:
        data = BODY + f"\n[Download]({SHARE})\n"
        if lang == "en":
            data += f"<!-- {SHARE}?view=1 -->"
        _put(docs, lang + "/" + SUFFIX, data)
    out = tmp_path / "out"
    _, bundle = _prepare(docs, out)
    assert all(SHARE.encode() not in source.read_page(out, p) for p in bundle.pages)


def test_manifest_pin_body_and_provenance_must_agree(docs, tmp_path):
    out = tmp_path / "out"
    receipt, bundle = _prepare(docs, out)
    en = bundle.pages[0]
    for field, value in {
        "path": "../bundle.json",
        "title": "Wrong",
        "sku": "Z999",
        "notices": ["redacted"],
        "series": "Different series",
        "sha256": "0" * 64,
    }.items():
        with pytest.raises(HTTPException):
            source.read_page(out, en.model_copy(update={field: value}))
    with pytest.raises(HTTPException):
        source.load_bundle(out, expected_sha256="1" * 64)
    manifest = out / source.MANIFEST
    forged = bundle.model_dump()
    forged["pages"][0]["title"] = "Wrong"
    manifest.write_text(canonical(forged) + "\n")
    with pytest.raises(HTTPException):
        source.load_bundle(out, expected_sha256=receipt["bundle_sha256"])
    with pytest.raises(HTTPException):
        source.read_page(out, source.load_bundle(out).pages[0])
    tampered = (BODY + "\n<!-- secret = not_for_public -->").encode()
    (out / "pages" / en.path).write_bytes(tampered)
    with pytest.raises(HTTPException):
        source.read_page(out, en)
    forged = bundle.model_dump()
    forged["pages"][0]["sha256"] = hashlib.sha256(tampered).hexdigest()
    manifest.write_text(canonical(forged) + "\n")
    with pytest.raises(HTTPException):
        source.read_page(out, source.load_bundle(out).pages[0])


def test_invalid_manifest_repeated_objects_and_skipped_claims(docs, tmp_path):
    out = tmp_path / "out"
    _, bundle = _prepare(docs, out)
    en, ja = bundle.model_dump()["pages"]
    for updates in [
        {"pages": [en, en]},
        {"pages": [ja, en]},
        {"pages": [en, {**ja, "series": "Wrong"}]},
        {"pages": [{**en, "path": "en/guide/NotProduct.md"}]},
        {"pages": [{**en, "locale": "ja"}]},
        {"pages": [{**en, "source_url": "https://example.invalid"}]},
        {"catalog_sha256": {}},
        {"skipped": {"unpublished": -1}},
        {"skipped": {"odd": 1}},
        {"pages": [{**en, "notices": ["unsupported"]}]},
        {"pages": [{**en, "notices": ["redacted"] * 2}]},
    ]:
        with pytest.raises(ValidationError):
            source.Bundle.model_validate({**bundle.model_dump(), **updates})
    manifest = out / source.MANIFEST
    # JSON parsers otherwise accept duplicate keys with last-value-wins.
    manifest.write_bytes(b'{"skipped":{},' + manifest.read_bytes()[1:])
    with pytest.raises(HTTPException):
        source.load_bundle(out)


def test_symlinks_git_lfs_and_read_path(docs, tmp_path):
    out = tmp_path / "out"
    _, bundle = _prepare(docs, out)
    en = bundle.pages[0]
    packed = out / "pages" / en.path
    real = docs / "static" / en.path
    packed.unlink()
    packed.symlink_to(real)
    with pytest.raises(OSError):
        source.read_page(out, en)
    (out / "pages").rename(out / "old")
    (out / "pages").symlink_to(docs / "static")
    with pytest.raises(OSError):
        source.read_page(out, en)
    duplicate = tmp_path / "another"
    duplicate.symlink_to(out)
    with pytest.raises(OSError):
        source.load_bundle(duplicate)
    real.unlink()
    real.symlink_to(docs / "static" / "zh_CN" / SUFFIX)
    with pytest.raises(HTTPException):
        _prepare(docs, tmp_path / "git-symlink")
    real.unlink()
    real.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    with pytest.raises(HTTPException):
        _prepare(docs, tmp_path / "lfs")


def test_reused_sku_does_not_license_another_products_title(docs, tmp_path):
    for loc in source.CATALOGS:
        _catalog(docs, loc, [_row(loc), _row(loc, name="Sample Two", link=f"/{loc}/unit/Two")])
        _put(docs, loc + "/unit/Two.md", BODY.replace("Sample One", "Sample Two"))
    _put(docs, "en/" + SUFFIX, BODY.replace("Sample One", "Sample Two"))
    with pytest.raises(ValidationError):
        _prepare(docs, tmp_path / "out")


def test_integrity_of_sku_and_supplemental_css_elements(docs, tmp_path):
    # The site may reuse this class on a link far below the product header.
    tag = '<span class="product-sku"><a href="/en/guide/intro">Read more</a></span>'
    for loc in source.CATALOGS:
        _catalog(docs, loc, [_row(loc, sku="SKU:Q7/Q7-B")])
        _put(docs, loc + "/" + SUFFIX, BODY.replace("Q7", "Q7/Q7-B") + tag)
    _, bundle = _prepare(docs, tmp_path / "out")
    assert all(
        p.sku == "SKU:Q7/Q7-B" and p.zh_sku == "Q7/Q7-B" and "grouped_sku" in p.notices
        for p in bundle.pages
    )


@pytest.mark.parametrize(
    "extra", ["ssid: office_wifi", "account: staff", "credential=fake", "cookie=sid", "https://[::1]/"]
)
def test_unapproved_configuration_requires_review(extra):
    assert source._protect(BODY + extra, set()) is None


def test_untrusted_label_or_issuer_is_not_replayed_in_output(docs, tmp_path):
    _catalog(docs, "ja", [_row("ja", name="credential = forbidden_sample")])
    out = tmp_path / "out"
    with pytest.raises(HTTPException):
        _prepare(docs, out)
    assert not (out / source.MANIFEST).exists()
    assert source._protect(BODY + "https://internalhost/operations", set()) is None
