"""Synthetic MinerU archives only. No upload, downloads or original document needed."""

import io
import json
import stat
import zipfile

import pytest

from kb import pdf_hints as hints
from kb.pdf_sections import segment

NAME = "auto/board_content_list.json"


def heading(text="Signal Conditioning", level=1, page=0):
    return {"type": "text", "text": text, "text_level": level, "page_idx": page}


def archive(*members, compression=zipfile.ZIP_DEFLATED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as package:
        for name, payload in members:
            package.writestr(name, payload)
    return stream.getvalue()


def test_extract_and_unpack_keep_physical_pages_and_require_printed_text(monkeypatch):
    entries = [
        heading("Signal\nConditioning"),
        heading("Signal  Conditioning"),
        heading("滤波参数", 2),
        heading("Missing From Page", 3),
        {"type": "table", "table_caption": ["Table 3. Gain"], "page_idx": 0},
        heading("Timing Limits", 4, 2),
    ]
    expected = {
        1: [
            {"text": "Signal Conditioning", "level": 1, "source": "mineru"},
            {"text": "滤波参数", "level": 2, "source": "mineru"},
            {"text": "Missing From Page", "level": 3, "source": "mineru"},
        ],
        3: [{"text": "Timing Limits", "level": 4, "source": "mineru"}],
    }
    assert hints.extract(entries, 3) == expected
    raw = archive(
        ("auto/full.md", "A different file"),
        ("images/s.png", b"not an image"),
        ("auto/layout.json", b"not JSON"),
        (NAME, json.dumps(entries, ensure_ascii=False).encode("utf-8-sig")),
    )
    opened = []
    original = zipfile.ZipFile.open

    def track(self, member, *args, **kwargs):
        opened.append(member.filename)
        return original(self, member, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", track)
    result = hints.unpack(raw, 3)
    assert opened == [NAME]
    assert result == expected
    parts = segment(["Signal  Conditioning\n滤 波 参 数\nGain.", "", "Timing Limits"], result)
    assert [p["heading"] for p in parts] == [
        "Signal  Conditioning",
        "Signal  Conditioning › 滤 波 参 数",
        "Timing Limits",
    ]


def test_skip_non_titles_and_ambiguous_levels():
    entries = [
        *[
            heading(text)
            for text in [
                "",
                "3",
                "Page 1 of 2",
                "第 1 页",
                "Page Footer",
                "© Example Ltd",
                "www.example.com",
                "FOOTNOTE 2",
                "注1：电流",
                "Notes: range",
                "TCP ... 22",
                "表 1 电流",
                "Figure 2. Gain",
                "Name Type Description",
                "def main()",
                "3.3 V",
                "A" * 151,
                "no\0anchor",
                "\ud800surrogate",
                None,
            ]
        ],
        *[heading(level=lvl) for lvl in [True, False, 0, -1, 5, "1", 1.5, None]],
        *[
            {**heading(), "type": kind}
            for kind in ("table", "image", "page_footnote", "page_header", "header", "footer")
        ],
        {"type": "text", "page_idx": 0, "text": "No level"},
        heading("Ambiguous", 1),
        heading("Ambiguous", 2),
        heading("Ambiguous", 1),
    ]
    assert hints.extract(entries, 1) == {}
    assert hints.unpack(archive((NAME, "[]"), compression=zipfile.ZIP_STORED), 1) == {}


@pytest.mark.parametrize("page", [-1, 2, 3.0, True, "1", None])
def test_reject_wrong_page_even_after_valid_heading(page):
    entries = [heading(), {"type": "image", "page_idx": page}]
    with pytest.raises(ValueError):
        hints.extract(entries, 2)
    with pytest.raises(ValueError):
        hints.unpack(archive((NAME, json.dumps(entries))), 2)


@pytest.mark.parametrize("count", [0, -1, True, "3", 3.0, hints.MAX_PAGES + 1])
def test_invalid_page_count(count):
    with pytest.raises(ValueError):
        hints.extract([], count)


@pytest.mark.parametrize(
    "payload",
    [
        b"{",
        b"{}",
        b"\xff",
        b"null",
        b"[[]]",
        b"[{}]",
        b'[{"type":"text"}]',
        b'[{"page_idx":0,"type":"text","page_idx":0}]',
        b'[{"page_idx":0,"type":"text","text_level":NaN}]',
        b"[" * 3000 + b"]" * 3000,
    ],
)
def test_reject_invalid_content_list(payload):
    with pytest.raises(ValueError):
        hints.unpack(archive((NAME, payload)), 1)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not a zip",
        archive((NAME, "[]"))[:-9],
        archive(("auto/layout.json", "[]")),
        archive((NAME, "[]"), ("other/another_content_list.json", "[]")),
        archive(("../bad_content_list.json", "[]")),
        archive(("/bad_content_list.json", "[]")),
        archive(("C:\\bad_content_list.json", "[]")),
        archive((NAME, "[   ]"), compression=zipfile.ZIP_STORED).replace(b"[   ]", b"[ 1 ]"),
    ],
)
def test_reject_invalid_ambiguous_or_corrupt_archive(raw):
    with pytest.raises(ValueError):
        hints.unpack(raw, 1)


def test_reject_symbolic_link():
    member = zipfile.ZipInfo(NAME)
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError):
        hints.unpack(archive((member, "[]")), 1)


def test_bounded_input_and_expansion(monkeypatch):
    raw = archive((NAME, "[" + " " * 4096 + "]"), ("image.png", "data"))
    for key, cap in [("MAX_ZIP", len(raw) - 1), ("MAX_JSON", 512), ("MAX_MEMBERS", 1)]:
        with monkeypatch.context() as m:
            m.setattr(hints, key, cap)
            with pytest.raises(ValueError):
                hints.unpack(raw, 1)
    with pytest.raises(ValueError):
        hints.extract([heading(f"Heading {n}") for n in range(hints.MAX_PER_PAGE + 1)], 1)
    monkeypatch.setattr(hints, "MAX_LINES", 1)
    with pytest.raises(ValueError):
        hints.extract([heading(), heading()], 1)
