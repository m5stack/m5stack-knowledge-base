"""Conservative OCR baselines on synthetic product views."""

import json

import pytest

from benchmarks import photo_text as diagnostic


def test_each_digest_requires_one_revision_three_observation_even_without_text():
    def encode(**changes):
        entry = {"sha256": "a", "revision": 3, "lines": []} | changes
        return json.dumps(entry).encode() + b"\n"

    assert diagnostic.read_text(encode(), {"a"}) == {"a": []}
    for body in (
        b"",
        encode() * 2,
        encode(revision=2),
        encode(sha256="b"),
        encode(lines="A123"),
        encode(lines=[42]),
        encode(lines=[], name="correct answer"),
    ):
        with pytest.raises(ValueError):
            diagnostic.read_text(body, {"a"})


def test_whole_labels_do_not_smuggle_in_the_parent_sku_or_join_lines():
    lookup = diagnostic.labels({"Basic": "A001", "Addon": "A001-X", "Version": "a001x", "Test": None})

    def identify(*lines):
        return diagnostic.candidates(diagnostic.terms(lines), lookup)

    assert identify("ＳＫＵ A001") == {"Basic"}
    assert identify("A001-X") == {"Addon", "Version"}
    assert identify("M5Stack Version") == {"Version"}
    assert not identify("Test", "A001X1", "A00", "1")
    assert not identify("battery holder for A001")


def test_ocr_cosine_no_overlap_blank_and_tied_rank():
    search = diagnostic.text_bank({"A": {"ABC"}, "B": {"ABC", "XYZ"}, "C": set()})
    assert search({"ABC", "QQQ"})["A"] == pytest.approx(1)
    assert 0 < search({"ABC"})["B"] < 1
    assert set(search(set()).values()) == {0}
    assert set(search({"ZZZ"}).values()) == {0}
    assert diagnostic.votes({"A": 0.7, "B": 0.7, "C": 0}) == {"A": 1 / 22, "B": 1 / 22, "C": 0}


def test_promoting_a_read_label_can_help_or_harm_and_blank_text_keeps_image_rank():
    x, y, z = (1, 0, 0), (0, 1, 0), (0, 0, 1)
    groups = {"One": [x, y], "Two": [y, y], "Three": [z, z], "Four": [(-1, 0, 0)]}
    text = {("One", 1): ["A001"], ("Two", 1): ["A001"], ("Three", 1): []}
    catalog = {"One": "A001", "Two": "A002", "Three": "A003", "Four": "A004"}
    text.update({(name, 0): [code] for name, code in catalog.items()})
    series = {"One": "X", "Two": "Y", "Three": "Y", "Four": "Y"}
    report = diagnostic.compare(groups, text, catalog, series)
    assert report["by_query"]["ocr_tokens"]["first"] == 1
    assert report["by_query_known_series"]["ocr_tokens"]["first"] == 2
    with pytest.raises(ValueError):
        diagnostic.compare(groups, text, catalog, {})
    assert report["label_decisions"] == {"correct": 1, "wrong": 1, "ambiguous": 0, "unknown": 1}
    assert report["by_query"]["no_ocr_tokens"]["first"] == 1
    assert report["by_query"]["target_label_not_read"]["n"] == 2
    assert report["methods"]["label_then_image"]["gained_first"] == 1
    assert report["methods"]["label_then_image"]["lost_first"] == 1
    assert report["methods"]["ocr"]["first"] == 1
    # Two conflicting first places tie. The blank query keeps its visual rank.
    assert report["methods"]["rrf"]["first"] == 1


def test_empty_ocr_keeps_negative_image_similarities_ordered():
    scores = {"A": -0.1, "B": -0.2}
    visual = diagnostic.votes(scores, visual=True)
    assert visual["A"] > visual["B"] > 0
    assert not any(diagnostic.votes({"A": 0, "B": 0}).values())
