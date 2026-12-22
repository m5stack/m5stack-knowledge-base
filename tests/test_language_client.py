"""Keep the localized origin without exposing the private source as a text link."""

from types import SimpleNamespace

import pytest

from kb import worker
from kb.client import fetch_original as cli
from kb.client.query import content, parse
from kb.db import transaction
from tests import test_media_supplement as media


@pytest.fixture
def sample(store, client, key, tmp_path, monkeypatch):
    p = media.make(tmp_path, monkeypatch)
    media.media.sync_products(store, p.basis)
    media.apply(store, p, p.prepare())
    worker.run(store, once=True)
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=1 WHERE id=?", (media.PRODUCTS,))
    limited = media.credentials(key, False)
    client.headers.update(media.credentials(key, True))
    return p, limited


@pytest.mark.parametrize(
    ("query", "origin", "purpose"),
    [
        ("T1 时序图", media.JA, "timing_diagram"),
        ("U1 包装图", media.EN, "packaging_reference"),
    ],
)
@pytest.mark.parametrize("mcp", [False, True])
def test_localized_location_survives_file_lookup_and_download(
    sample, client, tmp_path, query, origin, purpose, mcp
):
    p, limited = sample

    def search():
        flags = ["--mcp"] if mcp else []
        return content(client, parse([*flags, "--retrieval", "local", query]))["files"]["results"][0]

    row = search()
    assert row["match_scope"] == purpose
    assert row["source_reference"]["path_in_repo"] == origin
    assert "source_citation" not in row
    if purpose == "packaging_reference":
        assert row["review_required"] is True
    output = tmp_path / "copy.bin"
    args = SimpleNamespace(asset_id=row["asset_id"], sha256=row["sha256"], output=output, mcp=mcp)
    receipt = cli.get(client, args)
    assert output.read_bytes() == p.originals[origin]
    assert receipt["source_reference"] == row["source_reference"] and receipt["match_scope"] == purpose
    client.headers.update(limited)
    other = search()
    assert "source_reference" not in other and other["match_scope"] == purpose


@pytest.mark.parametrize(
    "bad",
    [
        {"repo": "other"},
        {"source_rev": "0" * 40},
        {"locale": "en"},
        {"sha256": "invalid"},
        {"line": True},
        {"column": 0},
        {"url": "outside"},
        {"path_in_repo": "static/ja/../other.md"},
    ],
)
def test_invalid_language_origin_fails_closed(sample, client, bad):
    row = cli.metadata(client, True, "search", {"q": "T1 时序图"})["files"]["results"][0]
    assert cli.language_fields(row)["source_reference"]
    with pytest.raises(cli.Failure):
        cli.language_fields({**row, "source_citation": {}})
    with pytest.raises(cli.Failure):
        cli.language_fields({**row, "source_reference": {**row["source_reference"], **bad}})
    with pytest.raises(cli.Failure):
        cli.language_fields({**row, "match_scope": "other"})
