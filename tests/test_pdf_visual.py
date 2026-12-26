"""Pinned visual labels on synthetic, approved PDF previews and OCR pages."""

import json
from dataclasses import replace

import pytest

from kb import media, pdf_previews
from kb.pdf_review import Review

pytest_plugins = ("tests.test_pdf_previews",)

LABELS = {
    "MOSI": "MOSI    G13",
    "buffer[6+i]": "data += buffer[6+i];",
    "14.14": "14.14",
    "Ionospheric": "Ionospheric parameters), basing this selection on the configured GNSS.",
    "PLMN11": "(PLMN11)",
}
ASK = "Chip7.PDF 中哪一页写了“{}”？"
QUESTION = ASK.format("MOSI")


@pytest.fixture
def sample(prepared, tmp_path, monkeypatch):
    store, asset, *_ = prepared
    digest = asset["sha256"]
    frame, _ = store.pdf_previews.frame(digest, 2)
    entry = {
        "sha256": digest,
        "page": 2,
        "image_sha256": frame.sha256,
        "lines": list(LABELS.values()),
    }
    path = (tmp_path / "labels.json").resolve()

    def install(*items):
        raw = json.dumps(items, ensure_ascii=False).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("KB_PDF_VISUAL_FILE", str(path))
        monkeypatch.setenv("KB_PDF_VISUAL_SHA256", pdf_previews.sha(raw))

    def ask(q=QUESTION, assets=(asset,), service=store):
        with store.connect(index=True) as db:
            result = media.page_hits(db, list(assets), {"q": q}, 3, store=service)
            return result["results"]

    install(entry)
    return ask, install, store, asset, entry, path


def test_visual_match_keeps_the_physical_ocr_excerpt_and_citation(sample):
    ask, _, _, asset, *_ = sample
    (ocr,) = ask("Chip7.PDF 第 2 页")
    for word, line in LABELS.items():
        (hit,) = ask(ASK.format(word))
        assert hit["visual_match"] == line
        assert hit["match_scope"] == "pdf_visual" and hit["review_required"]
        assert hit["type"] == "passage"
        assert hit["snippet"] == ocr["snippet"] == "Pin 7: ready"
        assert hit["citation"] == ocr["citation"]
        assert hit["citation"]["page"] == 2
        assert hit["citation"]["asset_id"] == asset["asset_id"]
    (english,) = ask('Which page of Chip7.PDF mentions "PLMN11"?')
    assert english["visual_match"] == "(PLMN11)"


def test_never_override_a_text_hit_or_relax_an_extra_constraint(sample):
    ask, install, _, _, entry, _ = sample
    install({**entry, "lines": [*entry["lines"], "Cover"]})
    (hit,) = ask(ASK.format("Cover"))
    assert hit["citation"]["page"] == 1 and "visual_match" not in hit
    for query in (
        "Chip7.PDF 哪一页提到 MOSI？",
        "Chip7.PDF 第 1 页提到“MOSI”吗？",
        "Chip7.PDF 第 2 页提到“MOSI”吗？",
        "Chip7.PDF 哪一页同时有“MOSI”和“G13”？",
        "Chip7.PDF 哪一页写了“MOSI”和 G13？",
        "Chip7.PDF 哪一页写了“MOSI” v3.0？",
        "Chip7.PDF 未知型号XG2 哪一页写了“MOSI”？",
        "Chip7 用户手册哪一页写了“MOSI”？",
        "Other/Chip7.PDF 中哪一页写了“MOSI”？",
    ):
        assert not ask(query), query
    for word in ("MOS", "buffer", "6+i", "buffer[6-i]", "14", "4.14", "PLMN1", "plmn11", "+="):
        assert not ask(ASK.format(word)), word
    install({**entry, "lines": ["MOSI0   G13", "X-MOSI", "MOSI_EXT"]})
    assert not ask()


def test_approved_authorized_original_and_ocr_are_all_required(sample):
    ask, install, store, asset, entry, _ = sample
    assert not ask(assets=())
    assert not ask(service=None)
    assert not ask(service=replace(store, pdf_previews=None))
    for status in ("intranet_only", "source_only"):
        review = Review({entry["sha256"]: status})
        assert not ask(service=replace(store, pdf_review=review))
    for change in (
        {"source_review": "marked_nonpublic"},
        {"distribution_notice": "intranet_only"},
        {"availability": "reference_only"},
        {"size_bytes": 3},
        {"media": {**asset["media"], "ocr_pages": []}},
        {"media": {**asset["media"], "method": "text"}},
        {"media": {**asset["media"], "text_sha256": None}},
    ):
        assert not ask(assets=[{**asset, **change}]), change
    shared = dict(asset, asset_id="z" + asset["asset_id"], path="z/" + asset["path"])
    assert len(ask(assets=[asset, shared])) == 1
    assert not ask(assets=[asset, dict(shared, sha256="e" * 64)])
    assert not ask(assets=[dict(asset, asset_id="no-matching-chunks")])
    for change in (
        {"sha256": "a" * 64},
        {"image_sha256": "b" * 64},
        {"page": 1},
        {"page": 3},
        {"page": True},
        {"lines": ["MOSI\nG13"]},
        {"lines": ["MOSI", ""]},
        {"unexpected": True},
    ):
        install({**entry, **change})
        assert not ask(), change
    install(entry, entry)
    assert not ask()
    install(entry, {"invalid": True})
    assert not ask()


def test_corrupt_or_removed_sidecar_and_preview_fail_closed_after_a_hit(sample, monkeypatch):
    ask, install, store, _, entry, path = sample
    assert ask()
    monkeypatch.delenv("KB_PDF_VISUAL_SHA256")
    assert not ask()
    monkeypatch.setenv("KB_PDF_VISUAL_SHA256", "f" * 64)
    assert not ask()
    install(entry)
    monkeypatch.setenv("KB_PDF_VISUAL_FILE", path.name)
    assert not ask()
    install(entry)
    path.write_bytes(path.read_bytes() + b" ")
    assert not ask()
    path.write_bytes(b"{")
    monkeypatch.setenv("KB_PDF_VISUAL_SHA256", pdf_previews.sha(b"{"))
    assert not ask()
    path.unlink()
    assert not ask()
    install(entry)
    assert ask()
    image = pdf_previews.object_dir(store.pdf_previews.root, entry["sha256"]) / "2.webp"
    image.write_bytes(b"z" * image.stat().st_size)
    assert not ask()
    image.unlink()
    assert not ask()
