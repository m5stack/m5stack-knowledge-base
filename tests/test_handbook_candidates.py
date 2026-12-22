"""Same-name product sheets are separate from verified handbook attachments."""

from dataclasses import replace

import pytest

from kb import handbook
from kb.client import handbook as client
from kb.client.fetch_original import Failure
from kb.pdf_review import Review
from tests.handbook_fixture import D, H, ask, dataset, identity, key, makepdf, publish, sha


def sheet(store, db, name, raw, *, slot="other", rev=0):
    return publish(
        store,
        db,
        D,
        slot,
        raw,
        expected=rev,
        path=f"manual/{slot}/{name}",
        role="component",
        source="product-media",
        kind="datasheet",
        title=name,
        source_rev=str(rev + 1) * 40,
    )


def chip(store, db, who):
    q = ask(store, db, who, q="Nebula93", collections=[H])
    assert q["outcome"] == "found" and q["results"][0]["citation"]["role"] == "chip"
    return q["results"][0]["citation"]


def test_suggestions_follow_current_catalog_digest_grants_and_disposition():
    with dataset() as (base, db, _):
        raw, other = makepdf("candidate"), makepdf("newer")
        store = replace(base, pdf_review=Review({sha(raw): "intranet_only"}))
        who = identity(db, [H], [D, H])
        assert "catalog_matches" not in chip(store, db, who)["handbook"]
        item = sheet(store, db, "Nebula-93-v2.pdf", raw)
        full = chip(store, db, who)
        info = full["handbook"]
        assert not {"manuals", "manual_status", "attachments"} & info.keys()
        (pin,) = info["catalog_matches"]
        assert pin["sha256"] == sha(raw) and pin["asset_id"] == item["asset_id"]
        assert pin["distribution_notice"] == "intranet_only" and pin["match"] == "model"
        assert pin["review_required"] is True and pin["filename"] == "Nebula-93-v2.pdf"
        assert client.fields(full)["handbook"]["catalog_matches"] == [pin]
        for scope in ([], [H]):
            assert "catalog_matches" not in chip(store, db, identity(db, [H], scope))["handbook"]
        for review in (Review(None), Review({}), Review({sha(raw): "source_only"})):
            denied = chip(replace(store, pdf_review=review), db, who)
            assert "catalog_matches" not in denied["handbook"]
        updated = sheet(store, db, "Nebula-93-v2.pdf", other, rev=1)
        assert "catalog_matches" not in chip(store, db, who)["handbook"]
        store = replace(store, pdf_review=Review({sha(other): "approved"}))
        (new,) = chip(store, db, who)["handbook"]["catalog_matches"]
        assert new["asset_id"] == updated["asset_id"] and "distribution_notice" not in new
        assert new["sha256"] != pin["sha256"] and new["revision"] == 2
        assert not store.models.called


def test_duplicate_bytes_prefer_named_match_without_resolving_a_pending_entry():
    with dataset() as (base, db, _):
        raw = makepdf("candidate")
        store = replace(base, pdf_review=Review({sha(raw): "approved"}))
        both = identity(db, [H], [D, H])
        sheet(store, db, "Nebula93_v1.pdf", raw)
        named = sheet(store, db, "Nebula93_v2.pdf", raw, slot="second")
        item = chip(store, db, both)
        item.update(aliases=["Nebula93"], current_revision=item["revision"])
        binding = {"key": key("manual", 20), "title": "NEBULA93_v2.PDF", "action": "pending"}
        item["handbook"] = {
            "key": key("chip", 5),
            "revision": 2,
            "status": "published",
            "bindings": [binding],
        }

        def details(**values):
            return handbook.details(store, db, both, item | values, show_path=False)["handbook"]

        data = details()
        assert data["manual_status"] == "pending" and "attachments" not in data
        (pin,) = data["catalog_matches"]
        assert pin["asset_id"] == named["asset_id"] and pin["match"] == "filename"
        assert "catalog_matches" not in details(original_sha256="d" * 64)
        assert "catalog_matches" not in details(current_revision=item["revision"] + 1)
        for action in ("mismatch", "review"):
            binding["action"] = action
            assert "catalog_matches" not in details()


@pytest.mark.parametrize("name", ["Nebula93B.pdf", "Nebula930.pdf", "MyNebula93.pdf", "Nebula9-3.pdf"])
def test_similar_name_alone_is_not_a_match(name):
    with dataset() as (base, db, _):
        raw = makepdf("candidate")
        store = replace(base, pdf_review=Review({sha(raw): "approved"}))
        sheet(store, db, name, raw)
        assert "catalog_matches" not in chip(store, db, identity(db, [H], [D, H]))["handbook"]


@pytest.mark.parametrize(
    "change",
    [
        {"role": "manual"},
        {"match": "verified"},
        {"collection": "private"},
        {"review_required": False},
        {"review_required": 1},
        {"pages": 0},
        {"filename": "../file.pdf"},
        {"distribution_notice": "source_only"},
        {"source_rev": "Unknown"},
        {"match": "filename"},
    ],
)
def test_client_rejects_invalid_candidate_metadata(change):
    with dataset() as (base, db, _):
        raw = makepdf("candidate")
        store = replace(base, pdf_review=Review({sha(raw): "approved"}))
        sheet(store, db, "Nebula93.pdf", raw)
        row = chip(store, db, identity(db, [H], [D, H]))
        row["handbook"]["catalog_matches"][0].update(change)
        with pytest.raises(Failure):
            client.fields(row)
