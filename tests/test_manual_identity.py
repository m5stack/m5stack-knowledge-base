"""Offline manual comparison with synthetic, rendered PDFs only."""

import hashlib
import io
import json
import subprocess
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.generic import DecodedStreamObject, NameObject

from kb import manual_identity as identity
from tests.test_knowledge import _pdf


def export(
    pages=("Sensor 10A version 1.0",), *, producer="A", title="Data sheet", mark=False, permissions=None
):
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_pdf(pages))))
    writer.add_metadata({"/Producer": producer, "/Title": title})
    if mark:
        page = writer.pages[-1]
        stream = DecodedStreamObject()
        stream.set_data(page.get_contents().get_data() + b"\n0 0 1 rg 40 40 3 3 re f")
        page[NameObject("/Contents")] = writer._add_object(stream)
    if permissions is not None:
        writer.encrypt("", owner_password="fixture", permissions_flag=permissions)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def inspect(path, raw, **kwargs):
    path.write_bytes(raw)
    return identity.fingerprint(path, hashlib.sha256(raw).hexdigest(), **kwargs)


@pytest.fixture
def sample(tmp_path):
    return inspect(tmp_path / "sample.pdf", export())


def test_receipts_are_path_independent_and_preserve_both_digests(tmp_path, sample):
    another = inspect(tmp_path / "another.pdf", export())
    assert sample == another
    assert "Sensor" not in json.dumps(sample) and "sample.pdf" not in json.dumps(sample)
    assert sample["page_count"] == 1 and sample["pages"][0]["text_sha256"]
    assert sample["pages"][0]["pixels_sha256"]
    result = identity.compare(another, sample)
    assert result["decision"] == "identical" and not result["differing_pages"]
    assert result["new"]["sha256"] == another["sha256"]
    assert result["old"]["evidence_sha256"] == sample["evidence_sha256"]
    assert result["new"]["tools"] == result["old"]["tools"]


def test_reexport_only_proposes_a_match_for_review(tmp_path, sample):
    result = identity.compare(inspect(tmp_path / "same.pdf", export(producer="B")), sample)
    assert result["same_sha256"] is False
    assert result["same_text"] and result["same_pixels"]
    assert result["decision"] == "equivalent_candidate" and result["reasons"] == []


@pytest.mark.parametrize("title", ["Sensor 10E", "Revision 1.2", "Development Partners Only"])
def test_label_changes_are_not_a_positive_match(tmp_path, sample, title):
    result = identity.compare(inspect(tmp_path / "same.pdf", export(title=title)), sample)
    assert result["same_text"] and result["same_pixels"]
    assert result["decision"] == "review"
    assert "different_labels" in result["reasons"]


@pytest.mark.parametrize("title", ["Sensor 10E version 1.0", "Sensor 10A version 1.1"])
def test_same_path_and_page_count_different_chip_or_revision(tmp_path, sample, title):
    result = identity.compare(inspect(tmp_path / "sample.pdf", export([title])), sample)
    assert result["decision"] == "distinct"
    assert result["differing_pages"] == [1] and not result["same_text"] and not result["same_pixels"]


def test_mark_only_change_to_second_page_and_extra_page(tmp_path):
    name = tmp_path / "drawing.pdf"
    pages = ["Permitted data", "Wiring diagram"]
    plain = inspect(name, export(pages))
    result = identity.compare(inspect(name, export(pages, mark=True)), plain)
    assert result["same_text"] and not result["same_pixels"] and result["decision"] == "review"
    assert result["differing_pages"] == [2]
    result = identity.compare(inspect(name, export(pages + ["New footnote"])), plain)
    assert result["decision"] == "distinct" and result["differing_pages"] == [3]


@pytest.mark.parametrize(
    ("page", "flag"), [("", "incomplete_text"), ("Confidential: note", "notice"), ("Draft", "notice")]
)
def test_empty_or_marked_pages_always_require_review(tmp_path, page, flag):
    a = inspect(tmp_path / "old.pdf", export([page]))
    b = inspect(tmp_path / "new.pdf", export([page], producer="B"))
    result = identity.compare(b, a)
    assert result["decision"] == "review" and flag in result["reasons"]


def test_never_substitute_unknown_text_or_pixels(tmp_path, sample):
    printed = inspect(tmp_path / "print.pdf", export(permissions=UserAccessPermissions.PRINT))
    assert printed["copyable"] is False and printed["pages"][0]["text_sha256"] is None
    result = identity.compare(printed, sample)
    assert result["decision"] == "review" and result["same_text"] is None
    assert result["same_pixels"] and "restricted" in result["reasons"]
    copied = inspect(tmp_path / "copy.pdf", export(permissions=UserAccessPermissions.EXTRACT))
    assert copied["printable"] is False and copied["pages"][0]["pixels_sha256"] is None
    result = identity.compare(copied, sample)
    assert result["decision"] == "review" and result["same_pixels"] is None and result["same_text"]
    plain = inspect(tmp_path / "plain.pdf", export(producer="B"), render=False)
    assert identity.compare(plain, sample)["decision"] == "review"


def test_tampered_receipt_or_different_renderer(tmp_path, sample):
    altered = json.loads(json.dumps(sample))
    altered["tools"]["pdfium"] = "other"
    with pytest.raises(ValueError, match="evidence"):
        identity.compare(altered, sample)
    other = inspect(tmp_path / "other.pdf", export(producer="B"))
    other["tools"]["pdfium"] = "other"
    del other["evidence_sha256"]
    other["evidence_sha256"] = identity._seal(other)
    comparison = identity.compare(other, sample)
    assert comparison["decision"] == "review" and "different_tools" in comparison["reasons"]


def test_refuse_wrong_digest_symlink_relative_path_and_malformed_pdf(tmp_path):
    p = tmp_path / "fake.pdf"
    p.write_bytes(export())
    link = tmp_path / "redirect"
    link.symlink_to(p)
    for path in (p, link, Path("relative.pdf")):
        with pytest.raises(ValueError):
            identity.fingerprint(path, "0" * 64)
    with pytest.raises(ValueError):
        inspect(p, b"bad file")
    with pytest.raises(ValueError, match="inspection failed"):
        inspect(p, b"%PDF-1.5\n%%EOF")


def test_child_timeout_and_environment_do_not_leak_input(tmp_path, monkeypatch):
    def fail(cmd, **kwargs):
        assert "-I" in cmd and not any("manual.pdf" in arg for arg in cmd)
        assert kwargs["timeout"] == 1 and set(kwargs["env"]) == {"PATH"}
        assert kwargs["input"].startswith(b"%PDF")
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(identity.subprocess, "run", fail)
    with pytest.raises(ValueError, match="inspection failed"):
        inspect(tmp_path / "manual.pdf", export(), timeout=1)


def _legacy():
    raw = export()
    header, body = raw.split(b"\nxref\n0 ", 1)
    count, table = body.split(b"\n", 1)
    new_count = str(int(count) + 300).encode()
    extra = b"0000000000 65535 f\r\n" * 300
    table = table.replace(b"trailer\n", extra + b"trailer\n")
    table = table.replace(b"/Size " + count + b"\n", b"/Size " + new_count + b"\n")
    return header + b"\nxref\n0 " + new_count + b"\n" + table, extra[1:-8]


def test_xref_duplicate_preserves_original_digest_only_for_existing_catalog(tmp_path):
    base, repeated = _legacy()
    original = base + b"\r\n" + repeated
    with pytest.raises(ValueError, match="format or digest"):
        inspect(tmp_path / "new.pdf", original)
    doc = inspect(tmp_path / "legacy.pdf", original, catalog=True)
    assert doc["sha256"] == hashlib.sha256(original).hexdigest()
    assert doc["size_bytes"] == len(original) and "repeated_xref_tail" in doc["warnings"]
    assert (tmp_path / "legacy.pdf").read_bytes() == original
    regular = inspect(tmp_path / "base.pdf", base)
    pair = identity.compare(doc, regular)
    assert pair["same_text"] and pair["same_pixels"] and pair["decision"] == "review"
    with pytest.raises(ValueError, match="Incomplete"):
        inspect(tmp_path / "incomplete.pdf", original, catalog=True, render=False)


def test_xref_duplicate_must_already_exist_and_reparse_identically(tmp_path, monkeypatch):
    base, repeated = _legacy()
    for raw in (
        export() + repeated,
        base + repeated + b"trailer",
        base + repeated.replace(b"65535", b"65534", 1),
        base + b"0" * 5000,
        base + repeated * 12,
    ):
        with pytest.raises(ValueError, match="format or digest"):
            inspect(tmp_path / "broken.pdf", raw, catalog=True)
    isolate = identity._isolated

    def different(raw, render, timeout):
        item = isolate(raw, render, timeout)
        if raw.endswith(b"%%EOF"):
            item["pages"][0]["rotation"] += 90
        return item

    monkeypatch.setattr(identity, "_isolated", different)
    with pytest.raises(ValueError, match="changed the document"):
        inspect(tmp_path / "unequal.pdf", base + repeated, catalog=True)
