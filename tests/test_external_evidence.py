"""A design, its license and the referring page have independent lifetimes and grants."""

import hashlib
import json

import pytest
from fastapi import HTTPException

from benchmarks.replay_files import service
from kb.access import identify, revoke
from kb.client import fetch_original as cli
from kb.db import transaction
from kb.originals import metadata, publish, stage
from kb.worker import run

SHAPE = b"STL sample"
LICENSE = b"Fixture license\n"
PAGE = b"# Alpha\nReference to Alpha.stl\n"
EVIDENCE = "docs/alpha.md"
NOTICE = "Hardware/LICENSE"
ATTRIBUTION = b"Generated credits for the unmodified fixture\n"
CREDIT_PATH = "Hardware/ATTRIBUTION.txt"
DOCS = "a" * 40
SOURCE = "b" * 40
PRODUCT = {"product": "Unit Alpha", "sku": "T450"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def original(**changes):
    return dict(
        {
            "path": "Products/T450/Alpha.stl",
            "source": "Hardware",
            "source_rev": SOURCE,
            "role": "mechanical",
            "kind": "design_source",
            **PRODUCT,
            "evidence_collection": "products-docs",
            "evidence_source_rev": DOCS,
            "evidence_sha256": sha(PAGE),
            "evidence_path": EVIDENCE,
            "evidence_line": 2,
            "license_ref": {"path": NOTICE, "sha256": sha(LICENSE)},
        },
        **changes,
    )


def paper(store, data=PAGE, expected=0, **changes):
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "products-docs",
            "alpha",
            {"path": EVIDENCE, "source_rev": DOCS, **PRODUCT, **changes},
            stage(store, EVIDENCE, data),
            expected=expected,
        )


def terms(store, data=LICENSE, expected=0, **changes):
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "licenses",
            "terms",
            {"path": NOTICE, "source_rev": SOURCE, "role": "license", **changes},
            stage(store, NOTICE, data),
            expected=expected,
        )


def shape(store):
    with store.connect() as db, transaction(db):
        return publish(db, "design-sources", "body", original(), stage(store, "Alpha.stl", SHAPE))


def test_distinct_design_paths_with_identical_bytes_remain_independent(store, roles, client, tmp_path):
    paper(store)
    terms(store)
    alpha = shape(store)
    client.headers.update(roles[0])

    def details():
        return cli.metadata(client, False, "get_original_file", {"asset_id": alpha["asset_id"]})

    assert "shared_design_bytes" not in details()
    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "same-content",
            {"path": "other.md", "product": "Other"},
            stage(store, "other.md", SHAPE),
        )
    assert "shared_design_bytes" not in details()
    beta_page = b"# Beta\nReference to Beta.stl\n"
    meta = original(
        product="Unit Beta",
        sku="T460",
        path="Products/T460/Beta.stl",
        evidence_path="docs/beta.md",
        evidence_sha256=sha(beta_page),
    )
    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "beta",
            {"path": "docs/beta.md", "product": "Unit Beta", "sku": "T460", "source_rev": DOCS},
            stage(store, "beta.md", beta_page),
        )
        beta = publish(db, "design-sources", "beta", meta, stage(store, "Beta.stl", SHAPE))
    for mcp in (True, False):
        result = cli.metadata(
            client, mcp, "find_files", {"q": "Alpha.stl", "collections": ["design-sources"]}
        )
        assert result["total"] == 1
        assert cli.file_results(result)["results"][0]["shared_design_bytes"] is True
        a = cli.original(client, mcp, alpha["asset_id"], sha(SHAPE))
        assert a["shared_design_bytes"] is True and a["sku"] == "T450"
        assert "T460" not in json.dumps(a) and beta["asset_id"] not in json.dumps(a)
        assert cli.deliver(client, a, tmp_path / ("get-" + str(mcp)))["shared_design_bytes"] is True
        invalid = dict(result["results"][0], shared_design_bytes=1)
        with pytest.raises(cli.Failure):
            cli.file_results({**result, "results": [invalid]})
    with store.connect() as db, transaction(db):
        publish(
            db, "design-sources", "beta", meta, stage(store, "Beta.stl", b"replacement"), expected=1
        )
    assert "shared_design_bytes" not in details()


@pytest.fixture
def roles(store, key, admin):
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES('licenses','sync')")
    return [
        key(
            scopes=["files.read"] + (["text.read"] if page else []),
            files_collections=["design-sources"] + (["licenses"] if license else []),
            text_collections=["products-docs"] if page else [],
        )
        for page, license in ((False, False), (True, False), (False, True), (True, True))
    ]


@pytest.mark.parametrize("mcp", [False, True])
def test_two_repositories_and_independent_license_path(store, roles, tmp_path, mcp):
    page = paper(store)
    license = terms(store)
    design = shape(store)
    assert run(store, once=True) == {"ready": 2}
    out, notice = tmp_path / "a.stl", tmp_path / "notice"
    args = cli.parse(
        [
            "get",
            "--asset-id",
            design["asset_id"],
            "--sha256",
            sha(SHAPE),
            "--output",
            str(out),
            "--license-output",
            str(notice),
            *(["--mcp"] if mcp else []),
        ]
    )
    with service(store, True) as http:
        for i, actor in enumerate(roles):
            http.headers.update(actor)
            row = cli.metadata(http, mcp, "get_original_file", {"asset_id": design["asset_id"]})
            assert row["source_rev"] == SOURCE and row["sha256"] == sha(SHAPE)
            assert not set(row).intersection({"evidence_source_rev", "license_ref", "evidence_sha256"})
            if i % 2:
                cite = row["source_citation"]
                assert cite["asset_id"] == page["asset_id"] and cite["sha256"] == sha(PAGE)
                assert cite["source_rev"] == DOCS and cite["line_start"] == 2
            else:
                assert all(
                    value not in json.dumps(row)
                    for value in (DOCS, EVIDENCE, sha(PAGE), page["asset_id"])
                )
            if i >= 2:
                assert row["license_file"]["asset_id"] == license["asset_id"]
                assert row["license_file"]["sha256"] == sha(LICENSE) and NOTICE not in json.dumps(row)
            else:
                assert all(
                    value not in json.dumps(row)
                    for value in ("license_file", sha(LICENSE), NOTICE, license["asset_id"])
                )
                with pytest.raises(cli.Failure, match="license_unavailable"):
                    cli.get(http, args)
                assert not out.exists() and not notice.exists()
        pair = cli.get(http, args)
        assert pair["sha256"] == sha(SHAPE) and pair["license_file"]["sha256"] == sha(LICENSE)
        assert out.read_bytes() == SHAPE and notice.read_bytes() == LICENSE
        args.output = tmp_path / "new.stl"
        with pytest.raises(cli.Failure, match="output_exists"):
            cli.get(http, args)
        assert not args.output.exists() and notice.read_bytes() == LICENSE
        found = cli.find(http, cli.parse(["find", "--q", "Alpha.stl", *(["--mcp"] if mcp else [])]))
        assert found["results"][0]["license_file"]["asset_id"] == license["asset_id"]
        terms(store, data=LICENSE + b"revised", expected=1)
        row = cli.metadata(http, mcp, "get_original_file", {"asset_id": design["asset_id"]})
        assert row["source_citation"] == cite and "license_file" not in row
        args.license_output = tmp_path / "new-notice"
        with pytest.raises(cli.Failure, match="license_unavailable"):
            cli.get(http, args)
        assert not args.output.exists() and not args.license_output.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"source_rev": SOURCE},
        {"sku": "T450X"},
        {"product": "Unit Gamma"},
        {"data": b"# Alpha\nChanged\n"},
    ],
)
def test_new_page_cannot_retarget_design(store, roles, client, change):
    paper(store)
    terms(store)
    design = shape(store)
    run(store, once=True)
    paper(store, expected=1, **change)
    run(store, once=True)
    client.headers.update(roles[-1])
    row = cli.metadata(client, False, "get_original_file", {"asset_id": design["asset_id"]})
    assert not any(k.startswith("evidence_") or k == "source_citation" for k in row)
    assert row["license_file"]["sha256"] == sha(LICENSE)
    assert client.get(row["links"]["original"]).content == SHAPE


@pytest.mark.parametrize(
    "change", [None, {"source_rev": DOCS}, {"role": "guide"}, {"data": b"Other\n"}]
)
def test_unconfirmed_license_blocks_publication(store, roles, change):
    if change is not None:
        terms(store, **change)
    with pytest.raises(HTTPException, match="Missing license"):
        shape(store)


@pytest.mark.parametrize(
    "change",
    [
        {"evidence_sha256": None},
        {"evidence_collection": None},
        {"source_rev": None},
        {"evidence_source_rev": " "},
        {"evidence_line": None},
        {"sku": None},
        {"product": None},
        {"license_ref": {"path": "../terms", "sha256": sha(LICENSE)}},
    ],
)
def test_explicit_revision_cannot_be_unbound(change):
    with pytest.raises((ValueError, HTTPException)):
        metadata("design-sources", "x", original(**change))


@pytest.mark.parametrize("name", ["license_ref", "attribution_ref", "evidence_source_rev"])
def test_non_connector_cannot_supply_related_revision(client, key, name):
    auth = key(scopes=["write"], write_collections=["progress"])
    response = client.put(
        "/api/v1/collections/progress/docs/item",
        headers=auth,
        json={"markdown": "# Report", "metadata": {name: original().get(name, {})}},
    )
    assert response.status_code == 400 and "reserved" in response.text


def test_no_alias_for_license_output(tmp_path):
    with pytest.raises(SystemExit, match="2"):
        cli.parse(
            [
                "get",
                "--asset-id",
                "sample",
                "--sha256",
                sha(SHAPE),
                "--output",
                str(tmp_path / "p"),
                "--license-output",
                str(tmp_path / "sub/../p"),
            ]
        )


@pytest.mark.parametrize("mcp", [False, True])
def test_revocation_between_license_and_original(store, roles, tmp_path, monkeypatch, mcp):
    terms(store)
    design = shape(store)
    out, notice = tmp_path / "a.stl", tmp_path / "notice"
    args = cli.parse(
        [
            "get",
            "--asset-id",
            design["asset_id"],
            "--sha256",
            sha(SHAPE),
            "--output",
            str(out),
            "--license-output",
            str(notice),
            *(["--mcp"] if mcp else []),
        ]
    )
    deliver = cli.deliver

    def interrupted(http, asset, output):
        receipt = deliver(http, asset, output)
        if output == notice:
            with store.connect() as db, transaction(db):
                actor = identify(db, token=roles[-1]["Authorization"].split(" ", 1)[1])
                revoke(db, "local", actor.id)
        return receipt

    monkeypatch.setattr(cli, "deliver", interrupted)
    with service(store, True) as http:
        http.headers.update(roles[-1])
        with pytest.raises(cli.Failure) as denied:
            cli.get(http, args)
        assert denied.value.report["status"] == 401
        assert notice.read_bytes() == LICENSE and not out.exists()


def credits(store, data=ATTRIBUTION, expected=0, **changes):
    with store.connect() as db, transaction(db):
        return publish(
            db,
            "licenses",
            "credit",
            {"path": CREDIT_PATH, "role": "generated_attribution", "source_rev": sha(data), **changes},
            stage(store, CREDIT_PATH, data),
            expected=expected,
        )


def linked(store, **changes):
    with store.connect() as db, transaction(db):
        ref = {"path": CREDIT_PATH, "sha256": sha(ATTRIBUTION)}
        meta = original(attribution_ref=ref, **changes)
        return publish(db, "design-sources", "body", meta, stage(store, "Alpha.stl", SHAPE))


@pytest.mark.parametrize("mcp", [False, True])
def test_generated_credits_are_pinned_separately_and_preflighted_before_any_file(
    store, roles, tmp_path, mcp
):
    terms(store)
    credit = credits(store)
    design = linked(store)
    out, notice, by = (tmp_path / f for f in ("out", "notice", "credits"))
    flags = ["--mcp"] if mcp else []
    args = cli.parse(
        [
            "get",
            "--asset-id",
            design["asset_id"],
            "--sha256",
            sha(SHAPE),
            "--output",
            str(out),
            "--license-output",
            str(notice),
            "--attribution-output",
            str(by),
            *flags,
        ]
    )
    with service(store, True) as http:
        for i, actor in enumerate(roles):
            http.headers.update(actor)
            row = cli.metadata(http, mcp, "get_original_file", {"asset_id": design["asset_id"]})
            summary = cli.find(http, cli.parse(["find", "--q", "Alpha.stl", *flags]))["results"][0]
            for result in (row, summary):
                assert "attribution_ref" not in result and CREDIT_PATH not in json.dumps(result)
                if i < 2:
                    assert all(
                        value not in json.dumps(result)
                        for value in (sha(ATTRIBUTION), credit["asset_id"], "attribution_file")
                    )
                else:
                    pin = result["attribution_file"]
                    assert pin["source_rev"] == pin["sha256"] == sha(ATTRIBUTION)
                    assert pin["asset_id"] == credit["asset_id"]
                    assert result["license_file"]["source_rev"] == SOURCE
        by.write_bytes(b"existing")
        with pytest.raises(cli.Failure, match="output_exists"):
            cli.get(http, args)
        assert not out.exists() and not notice.exists() and by.read_bytes() == b"existing"
        by.unlink()
        receipt = cli.get(http, args)
        assert receipt["attribution_file"]["sha256"] == sha(ATTRIBUTION)
        assert [p.read_bytes() for p in (notice, by, out)] == [LICENSE, ATTRIBUTION, SHAPE]
        for path in (out, notice, by):
            path.unlink()
        credits(store, data=b"new credits", expected=1)
        with pytest.raises(cli.Failure, match="attribution_unavailable"):
            cli.get(http, args)
        assert not any(p.exists() for p in (notice, by, out))


@pytest.mark.parametrize(
    "change", [None, {"role": "license"}, {"source_rev": SOURCE}, {"data": b"wrong"}]
)
def test_credits_require_their_own_generated_role_snapshot_and_content(store, roles, change):
    terms(store)
    if change:
        credits(store, **change)
    with pytest.raises(HTTPException, match="Missing attribution"):
        linked(store)
    with pytest.raises(HTTPException, match="separate license"):
        linked(store, license_ref=None)


def test_credits_cannot_share_an_output_path():
    with pytest.raises(SystemExit, match="2"):
        cli.parse(
            [
                "get",
                "--asset-id",
                "a",
                "--sha256",
                sha(SHAPE),
                "--output",
                "out",
                "--license-output",
                "notice",
                "--attribution-output",
                "other/../notice",
            ]
        )
