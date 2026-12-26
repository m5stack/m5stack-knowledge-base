"""Synthetic bookmarks, cached suggestions and immutable layout publication."""

import io
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace

import pytest
from pypdf import PdfWriter

from kb import originals, pdf_text
from kb.db import digest, transaction
from kb.pdf_review import Review
from ops import pdf_layout, pdf_mineru

PAGES = [
    "Custom Controls\n\nExtra switches\nPin Name Function\n1 VDD P",
    "",
    "Calibration Modes\nNormal mode.",
]
HINTS = {
    3: [
        {"text": "Calibration Modes", "level": 1, "source": "mineru"},
        {"text": "Title on another page", "level": 2, "source": "mineru"},
    ]
}


@pytest.fixture
def source(store, tmp_path):
    store.migrate()
    writer = PdfWriter()
    for _ in PAGES:
        writer.add_blank_page(width=110, height=90)
    parent = writer.add_outline_item(title="Custom Controls", page_number=0)
    writer.add_outline_item(title="Extra switches", page_number=0, parent=parent)
    writer.add_outline_item(title="Calibration Modes", page_number=1)
    raw = io.BytesIO()
    writer.write(raw)
    pdf = originals.stage(store, "sample.pdf", raw.getvalue())
    encoded, summary = pdf_text.encode(pdf.sha256, PAGES, [])
    extraction = originals.stage(store, "text.json.gz", encoded)
    media = {**summary, "text_sha256": extraction.sha256}
    with store.connect() as db, transaction(db):
        for name, status in (("A", "ready"), ("B", "ready"), ("C", "pending")):
            path = name + ".pdf"
            meta = {"source": "product-media", "path": path, "media": media}
            db.execute(
                "INSERT INTO documents VALUES(?, 'datasheets', ?, ?, 1, NULL)", (name, name, path)
            )
            db.execute(
                "INSERT INTO assets VALUES(?, ?, 1, ?, ?, ?, 'available', ?, '', NULL)",
                (name, name, json.dumps(meta), pdf.sha256, len(raw.getvalue()), status),
            )
    hints = tmp_path / "hints"
    hints.mkdir()
    pdf_mineru.persist(hints, {"sha256": pdf.sha256, "media": media}, HINTS)
    return (
        replace(store, pdf_review=Review({pdf.sha256: "approved"})),
        pdf.sha256,
        extraction.sha256,
        hints,
    )


def test_cli_and_round_trip(source, tmp_path, monkeypatch, capsys):
    store, sha, extraction, hints = source
    out = tmp_path / "output.sqlite"
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({sha: "approved"}))
    monkeypatch.setenv("KB_PDF_REVIEW_FILE", str(policy))
    monkeypatch.setenv("KB_HOME", str(store.root))
    monkeypatch.setattr(sys, "argv", ["ops.pdf_layout", str(out), "--hints", str(hints)])
    pdf_layout.main()
    stats = json.loads(capsys.readouterr().out)
    assert (stats["records"], stats["files"], stats["pages"]) == (2, 1, 3)
    assert (stats["bookmark_candidates"], stats["bookmark_anchored"]) == (3, 2)
    assert (stats["mineru_candidates"], stats["mineru_anchored"], stats["mineru_added_pages"]) == (
        2,
        1,
        1,
    )
    assert stats["heading_pages"] == 2 and stats["header_blocks"] == stats["blocks"]["table"] == 1
    with closing(sqlite3.connect(out)) as db:
        rows = db.execute("SELECT * FROM layout ORDER BY page").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    for n, row in enumerate(rows, 1):
        assert row[:4] == (sha, extraction, n, digest(PAGES[n - 1]))
        assert all(b["page"] == n for b in json.loads(row[4]))
    assert rows[1][4] == "[]"
    table = json.loads(rows[0][4])[-1]
    assert (
        table["header"] == "Pin Name Function"
        and table["heading"] == "Custom Controls › Extra switches"
    )
    assert (table["first"], table["last"]) == (4, 5)
    assert json.loads(rows[2][4])[0]["heading"] == "Calibration Modes"
    with pytest.raises(FileExistsError):
        pdf_layout.build(store, out)


@pytest.mark.parametrize(
    "field,value", [("pages", 4), ("sha256", "a" * 64), ("model", "wrong"), ("hints", {"0": []})]
)
def test_mismatched_hints_are_not_used(source, tmp_path, field, value):
    store, sha, _, hints = source
    cache = hints / (sha + ".json")
    cache.write_text(json.dumps({**json.loads(cache.read_text()), field: value}))
    stats = pdf_layout.build(store, tmp_path / "layout.sqlite", hints)
    assert stats["rejected_hint_files"] == 1 and stats["mineru_candidates"] == 0
    assert stats["heading_pages"] == 1


def test_local_only_and_restricted_records(source, tmp_path):
    store, sha, _, hints = source
    local = replace(store, pdf_review=Review({sha: "intranet_only"}))
    stats = pdf_layout.build(local, tmp_path / "local.sqlite", hints)
    assert stats["bookmark_anchored"] == 2 and stats["mineru_files"] == 0
    hidden = replace(store, pdf_review=Review({sha: "source_only"}))
    stats = pdf_layout.build(hidden, tmp_path / "hidden.sqlite", hints)
    assert stats["files"] == stats["records"] == stats["pages"] == 0


@pytest.mark.parametrize("corrupt", ["pdf", "extraction"])
def test_corruption_does_not_publish_or_clobber(source, tmp_path, corrupt):
    store, sha, extraction, _ = source
    out = tmp_path / "bad.sqlite"
    blob = originals.blob_path(store, sha if corrupt == "pdf" else extraction)
    blob.unlink()
    blob.write_bytes(b"bad")
    with pytest.raises(ValueError, match="digest"):
        pdf_layout.build(store, out)
    assert not out.exists() and not list(tmp_path.glob(".pdf-layout-*"))


def test_bookmark_free_and_mineru_repeats_do_not_inflate_gains():
    from collections import Counter

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=120)
    buf = io.BytesIO()
    writer.write(buf)
    stats = Counter()
    assert not pdf_layout.bookmarks(buf.getvalue(), 1, stats)
    original = {"text": "Custom Controls", "level": 1, "source": "bookmark"}
    repeated = [
        {"text": "Custom Controls", "level": 1, "source": "mineru"},
        {"text": "Examples", "level": 3, "source": "mineru"},
    ]
    pdf_layout.layout("Custom Controls\nExamples\nConnect the cable.", 2, [original], repeated, stats)
    assert stats["bookmark_anchored"] == 1 and stats["mineru_anchored"] == 2
    assert stats["mineru_added_pages"] == 0


def test_existing_target_race_cannot_be_overwritten(source, tmp_path, monkeypatch):
    store, _, _, _ = source
    output = tmp_path / "published.sqlite"
    populate = pdf_layout.populate

    def simultaneous(*args):
        stats = populate(*args)
        output.write_bytes(b"winner")
        return stats

    monkeypatch.setattr(pdf_layout, "populate", simultaneous)
    with pytest.raises(FileExistsError):
        pdf_layout.build(store, output)
    assert output.read_bytes() == b"winner"
    assert not list(tmp_path.glob(".pdf-layout-*"))


def test_model_depth_disagreement_cannot_erase_publisher_title():
    from collections import Counter

    label = "Custom Controls"
    book = {"text": label, "source": "bookmark", "level": 2}
    inferred = {"text": label, "source": "mineru", "level": 1}
    stats = Counter()
    blocks = pdf_layout.layout(
        "Overview\nCustom Controls\nConnect the cable.", 1, [book], [inferred], stats
    )
    assert blocks[-1]["heading"] == "Overview › Custom Controls"
    assert stats["bookmark_anchored"] == 1 and not stats["mineru_added_pages"]
