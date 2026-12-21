"""A move of a reviewed guide needs a separate decision at the new route."""

from dataclasses import replace

import pytest
from fastapi import HTTPException

from kb.db import Store, canonical, digest
from kb.guide_review import GuideReview
from kb.originals import ASSET, as_asset, lookup
from ops import center_source as source
from ops.center_sync import refresh

OLD, NEW, OTHER = ("en/guide/" + s + ".md" for s in ("pin-map", "wiring", "diagram"))
PEER = "ja/guide/diagram.md"
TEXT = "# Pin map\n\nConnect the switch before testing.\n"
DIFFERENT = "# Overview\n\nLearn about the available interfaces.\n"
SHA = digest(TEXT)


def candidate(tmp_path, rev, items):
    folder = tmp_path / str(rev)
    pages = []
    for path, text in sorted(items.items()):
        p = folder / "pages" / path
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(text, encoding="utf-8")
        pages.append(
            source.Page(
                path=path,
                sha256=digest(text),
                title=source._title(path, text.encode()),
                family=source._family(path),
                role=source._role(path),
                locale=path.split("/")[0],
                source_url=source._url(path),
            )
        )
    doc = source.Bundle(
        format="center-v1",
        target=str(rev) * 40,
        parents=[str(rev - 1) * 40] if rev > 1 else [],
        catalog_sha256={lang: digest("catalog") for lang in source.CATALOGS},
        pages=pages,
        skipped={},
    )
    (folder / "center.json").write_text(canonical(doc.model_dump()), encoding="utf-8")
    return folder


def publish(store, folder, *, withdraw=False):
    p = refresh(store, folder)
    assert not p["blocked"] and p["preview_sha256"]
    return refresh(store, folder, expected=p["preview_sha256"], allow_withdrawals=withdraw)


def live(store):
    with store.connect() as db:
        rows = db.execute(ASSET + " AND a.revision=d.current_revision AND d.collection='docs-center'")
        return {r["path"]: store.serving_asset(r) for r in map(as_asset, rows)}


def initial(tmp_path, decisions, entries=None):
    store = Store(tmp_path / "db", guide_review=GuideReview(decisions))
    store.migrate()
    publish(store, candidate(tmp_path, 1, entries or {OLD: TEXT}))
    return store


@pytest.mark.parametrize("target", [{}, {"b" * 64: "approved"}, {SHA: "check_title"}])
def test_held_move_needs_a_decision_for_this_route_and_digest(tmp_path, target):
    decisions = {OLD: {SHA: "wrong_product"}, OTHER: {SHA: "approved"}}
    if target:
        decisions[NEW] = target
    store = initial(tmp_path, decisions, {OLD: TEXT, OTHER: TEXT, PEER: TEXT})
    before = live(store)
    assert before[OLD]["availability"] == "reference_only"
    assert all(before[p]["availability"] == "available" for p in (OTHER, PEER))
    folder = candidate(tmp_path, 2, {NEW: TEXT, OTHER: TEXT, PEER: TEXT})
    check = refresh(store, folder)
    assert check["counts"] == {"renamed": 1}
    assert check["preview_sha256"] is None
    assert [r["reason"] for r in check["blocked"]] == ["review_moved_guide"]
    with pytest.raises(HTTPException):
        refresh(store, folder, expected="stale", allow_withdrawals=True)
    assert live(store) == before


@pytest.mark.parametrize("destination", ["approved", "wrong_example", "wrong_product"])
def test_approved_or_still_held_move_preserves_lineage_and_old_decision(tmp_path, destination):
    table = {OLD: {SHA: "wrong_product"}, NEW: {SHA: destination}}
    store = initial(tmp_path, table)
    prev = live(store)[OLD]
    folder = candidate(tmp_path, 2, {NEW: TEXT})
    preview = refresh(store, folder)
    assert not preview["blocked"]
    cleared = replace(store, guide_review=GuideReview())
    with pytest.raises(HTTPException):
        refresh(cleared, folder, expected=preview["preview_sha256"])
    publish(store, folder)
    item = live(store)[NEW]
    assert item["doc_id"] == prev["doc_id"] and item["revision"] == 2
    assert item["availability"] == ("available" if destination == "approved" else "reference_only")
    with store.connect() as db:
        assert store.serving_asset(lookup(db, prev["asset_id"]))["guide_review"] == "wrong_product"
    assert publish(store, folder)["published"] == 0


@pytest.mark.parametrize(
    ("old", "new", "allowed"),
    [
        ("check_claim", "check_title", True),
        ("check_title", "check_claim", False),
        ("check_revision", "check_title", True),
        ("check_revision", "wrong_link", False),
        ("check_claim", "check_identifier", False),
        ("wrong_link", "wrong_product", True),
        ("approved", None, False),
        ("check_identifier", "check_identifier", True),
    ],
)
def test_move_preserves_existing_notice_restrictions(tmp_path, old, new, allowed):
    decisions = {OLD: {SHA: old}}
    if new:
        decisions[NEW] = {SHA: new}
    store = initial(tmp_path, decisions)
    preview = refresh(store, candidate(tmp_path, 2, {NEW: TEXT}))
    assert bool(preview["preview_sha256"]) is allowed


def test_identical_siblings_and_unrelated_moves_are_independent(tmp_path):
    store = initial(tmp_path, {OLD: {SHA: "wrong_title"}}, {OLD: TEXT, OTHER: DIFFERENT})
    # Same bytes elsewhere do not constitute a move while OLD remains present.
    p = publish(store, candidate(tmp_path, 2, {OLD: TEXT, NEW: TEXT, PEER: TEXT}), withdraw=True)
    assert p["counts"] == {"added": 2, "withdrawn": 1}
    rows = live(store)
    assert rows[OLD]["guide_review"] == "wrong_title"
    assert rows[NEW]["availability"] == rows[PEER]["availability"] == "available"


def test_one_of_two_distinct_moves_can_hold_the_whole_approval(tmp_path):
    store = initial(tmp_path, {OLD: {"c" * 64: "wrong_title"}}, {OLD: TEXT, OTHER: DIFFERENT})
    new_other = "en/guide/intro.md"
    folder = candidate(tmp_path, 2, {NEW: TEXT, new_other: DIFFERENT})
    p = refresh(store, folder)
    assert p["counts"] == {"renamed": 2}
    assert [r["path"] for r in p["blocked"]] == [NEW]
    assert not p["preview_sha256"]
    approved = replace(
        store,
        guide_review=GuideReview(
            {
                OLD: {"c" * 64: "wrong_title"},
                NEW: {SHA: "approved"},
            }
        ),
    )
    assert publish(approved, folder)["published"] == 2


def test_withdrawal_and_reuse_keep_original_route_review_without_cross_locale_transfer(tmp_path):
    store = initial(tmp_path, {OLD: {SHA: "wrong_title"}})
    prev = live(store)[OLD]
    first = candidate(tmp_path, 2, {PEER: TEXT})
    assert refresh(store, first)["counts"] == {"added": 1, "withdrawn": 1}
    with pytest.raises(HTTPException):
        publish(store, first)
    publish(store, first, withdraw=True)
    assert live(store)[PEER]["availability"] == "available"
    publish(store, candidate(tmp_path, 3, {OLD: TEXT, PEER: TEXT}))
    current = live(store)[OLD]
    assert current["doc_id"] != prev["doc_id"] and current["guide_review"] == "wrong_title"
    with store.connect() as db:
        assert lookup(db, prev["asset_id"]) is None


def test_duplicate_moves_still_need_explicit_withdrawal_and_independent_reviews(tmp_path):
    store = initial(tmp_path, {OLD: {SHA: "wrong_title"}}, {OLD: TEXT, OTHER: TEXT})
    folder = candidate(tmp_path, 2, {NEW: TEXT, "en/guide/reference.md": TEXT})
    check = refresh(store, folder)
    assert check["counts"] == {"added": 2, "withdrawn": 2}
    assert all("move_review" not in r for r in check["changes"])
    with pytest.raises(HTTPException):
        publish(store, folder)
    assert live(store)[OLD]["guide_review"] == "wrong_title"
