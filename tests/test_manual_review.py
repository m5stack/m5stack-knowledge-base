"""No database or live service. All original files and decisions are synthetic."""

import copy
import hashlib
import json

import pytest
from pypdf.constants import UserAccessPermissions

from kb.manual_review import load_decisions, resolve
from tests.test_manual_identity import export, inspect

A, B, C = (c * 64 for c in "abc")


def item(key, digest, status="ready"):
    return {"key": key, "sha256": digest, "status": status, "model": "Sensor"}


def approve(key, digest, action="new"):
    return {"key": key, "sha256": digest, "action": action}


def alias(key, new, old):
    return {
        **approve(key, new["sha256"], "reference"),
        "target_sha256": old["sha256"],
        "evidence": {"new": new, "old": old},
    }


@pytest.fixture(scope="module")
def papers(tmp_path_factory):
    folder = tmp_path_factory.mktemp("manuals")
    rows = {}
    for name, options in [
        ("origin", {}),
        ("export", {}),
        ("third", {}),
        ("marked", {"mark": True}),
        ("suffix", {"title": "Sensor 10E"}),
        ("release", {"pages": ["Sensor 10A version 1.1"]}),
        ("empty", {"pages": [""]}),
        ("empty2", {"pages": [""]}),
        ("print", {"permissions": UserAccessPermissions.PRINT}),
        ("print2", {"permissions": UserAccessPermissions.PRINT}),
        ("notice", {"pages": ["Confidential manual"]}),
        ("notice2", {"pages": ["Confidential manual"]}),
    ]:
        rows[name] = inspect(folder / f"{name}.pdf", export(producer=name, **options))
    return rows


def test_pending_mismatch_and_unknown_status_never_become_downloads():
    manuals = [item(k, A, k) for k in ("pending", "mismatch", "draft")]
    manuals.append(item("bad", ""))
    result = resolve(manuals, [], {A})
    assert [result[k]["action"] for k in ("pending", "mismatch", "draft", "bad")] == [
        "pending",
        "mismatch",
        "review",
        "review",
    ]
    assert all(v["sha256"] == v["source_sha256"] == "" for v in result.values())


def test_exact_reuse_does_not_require_the_same_filename_or_model():
    batch = [item("old", A), {**item("other", A), "model": "Sensor-Pro"}, item("update", B)]
    result = resolve(batch, [], {A})
    for k in ("old", "other"):
        assert result[k]["action"] == "reference"
        assert result[k]["sha256"] == A and not result[k]["owner_key"]
    assert result["update"]["action"] == "review" and result["update"]["sha256"] == ""


def test_repeat_owner_idempotent_and_independent_of_input_order():
    docs = [item("also", A), item("canonical", A)]
    approvals = [approve("canonical", A)]
    first = resolve(docs, approvals, set())
    assert first == resolve(docs[::-1], approvals, set())
    assert first["canonical"]["action"] == "new" and first["also"]["action"] == "reference"
    assert all(v["sha256"] == A and v["owner_key"] == "canonical" for v in first.values())
    assert all(v["action"] == "reference" for v in resolve(docs, approvals, {A}).values())
    assert resolve(docs[:1], approvals, set())["also"]["action"] == "review"


def test_source_change_requires_approval_and_no_implicit_alias_to_former_owner():
    docs = [item("update", B), item("also", A)]
    approvals = [approve("update", A)]
    assert all(v["action"] == "review" for v in resolve(docs, approvals, set()).values())
    approvals.extend([approve("update", B), approve("parallel", C)])
    results = resolve([*docs, item("parallel", C)], approvals, set())
    assert results["update"]["action"] == "new" and results["update"]["sha256"] == B
    assert results["parallel"]["action"] == "new" and results["parallel"]["sha256"] == C
    assert results["also"]["action"] == "review"
    assert resolve([item("update", A)], approvals, set())["update"]["sha256"] == A


def test_revocation_dominates_available_exact_and_aliased_targets(papers):
    row = alias("replacement", papers["export"], papers["origin"])
    a, b = row["sha256"], row["target_sha256"]
    docs = [item("replacement", a), item("first", b), item("third", b)]
    decisions = [row, approve("first", b, "revoke")]
    result = resolve(docs, decisions, {b})
    assert result["replacement"]["reason"] == "target_unavailable"
    assert result["first"]["reason"] == result["third"]["reason"] == "revoked"
    assert all(v["action"] == "review" and not v["sha256"] for v in result.values())


@pytest.mark.parametrize(("left", "right"), [("export", "origin"), ("print2", "print")])
def test_reviewed_visual_alias_requires_current_reference_target(papers, left, right):
    row = alias("alternate", papers[left], papers[right])
    src, target = row["sha256"], row["target_sha256"]
    docs = [item("alternate", src), item("second", src)]
    assert all(v["action"] == "review" for v in resolve(docs, [], {target}).values())
    assert all(v["action"] == "review" for v in resolve(docs, [row], set()).values())
    results = resolve(docs, [row], {target})
    for v in results.values():
        assert v["source_sha256"] == src and v["sha256"] == target
        assert v["action"] == "reference" and v["reason"] == "reviewed_alias"
    owned = resolve([*docs, item("owner", target)], [row, approve("owner", target)], set())
    assert owned["alternate"]["owner_key"] == "owner"
    assert owned["owner"]["action"] == "new"
    assert resolve([item("alternate", C)], [row], {target})["alternate"]["action"] == "review"


def test_target_must_not_chain_through_another_alias(papers):
    one = alias("first", papers["third"], papers["export"])
    two = alias("second", papers["export"], papers["origin"])
    result = resolve(
        [item("first", one["sha256"]), item("second", two["sha256"])],
        [one, two],
        {two["target_sha256"]},
    )
    assert result["first"]["action"] == "review" and result["second"]["action"] == "reference"


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("release", "origin"),
        ("marked", "origin"),
        ("suffix", "origin"),
        ("origin", "print"),
        ("empty", "empty2"),
        ("notice", "notice2"),
    ],
)
def test_unsupported_visual_alias_fails_closed(papers, left, right):
    row = alias("unsafe", papers[left], papers[right])
    with pytest.raises(ValueError, match="evidence"):
        resolve([item("unsafe", row["sha256"])], [row], {row["target_sha256"]})


def test_alias_receipts_cannot_be_reused_for_different_content(papers):
    row = alias("alt", papers["export"], papers["origin"])
    for key in ("sha256", "target_sha256"):
        with pytest.raises(ValueError):
            resolve([item("alt", row["sha256"])], [{**row, key: C}], {C, row["target_sha256"]})
    corrupt = copy.deepcopy(row)
    corrupt["evidence"]["new"]["pages"][0]["pixels_sha256"] = C
    with pytest.raises(ValueError):
        resolve([item("alt", row["sha256"])], [corrupt], {row["target_sha256"]})
    with pytest.raises(ValueError):
        resolve([{**item("alt", row["sha256"]), "pages": 99}], [row], {row["target_sha256"]})


def test_reject_duplicates_and_ambiguous_instructions():
    for conflict in [approve("owner", A), approve("second", A), approve("owner", A, "revoke")]:
        with pytest.raises(ValueError):
            resolve([item("owner", A)], [approve("owner", A), conflict], {A})
    for conflict in [item("owner", A, "pending"), item("owner", B)]:
        with pytest.raises(ValueError):
            resolve([item("owner", A), conflict], [], {A})
    for row in [
        approve("owner", A, "unknown"),
        approve("owner", A, "reference"),
        {**approve("owner", A), "approved": False},
        approve("owner", "short"),
    ]:
        with pytest.raises(ValueError):
            resolve([item("owner", A)], [row], set())
    with pytest.raises(ValueError):
        resolve([], [], {"bad"})


def test_decision_file_must_be_pinned_and_unambiguous():
    decision = [approve("owner", A)]
    raw = json.dumps(decision).encode()
    assert load_decisions(raw, hashlib.sha256(raw).hexdigest()) == decision
    with pytest.raises(ValueError):
        load_decisions(raw, B)
    for invalid in (b"{}", b'[{"key":"one","key":"two"}]', b"[true]"):
        with pytest.raises(ValueError):
            load_decisions(invalid, hashlib.sha256(invalid).hexdigest())
