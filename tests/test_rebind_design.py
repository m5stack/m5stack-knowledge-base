"""A product page can change without publishing a different piece of hardware."""

import pytest
from fastapi import HTTPException

from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from ops import rebind_design as links
from tests.test_structures import FOLDER, NAME, PAGE, PATH, PRODUCT, RAW, SKU, TEXT, mesh, stl


@pytest.fixture
def edition(store, admin):
    license_path = stl.LICENSE["path"]
    license_bytes = b"License terms"
    with store.connect() as db, transaction(db):
        db.execute("INSERT INTO collections(id,channel) VALUES ('licenses','sync')")
        publish(
            db,
            "licenses",
            "terms",
            {"path": license_path, "source_rev": stl.MECH, "role": "license"},
            stage(store, license_path, license_bytes),
        )
        publish(
            db,
            "products-docs",
            "board",
            dict(PRODUCT, path=PAGE, source_rev=stl.DOCS, role="guide"),
            stage(store, PAGE, RAW),
        )
        publish(
            db,
            "design-sources",
            "shape",
            dict(
                PRODUCT,
                kind="design_source",
                path=PATH,
                source=stl.SOURCE,
                source_rev=stl.MECH,
                role="mechanical",
                subject=NAME,
                evidence_collection="products-docs",
                evidence_path=PAGE,
                evidence_line=13,
                evidence_sha256=stl.sha(RAW),
                evidence_source_rev=stl.DOCS,
                license_ref={"path": license_path, "sha256": stl.sha(license_bytes)},
            ),
            stage(store, PATH, mesh()),
        )
    run(store, once=True)

    def update(text=TEXT, sku=SKU, rev="e" * 40):
        body = text.replace(f"SKU:{SKU}<", f"SKU:{sku}<").replace("## 描述", "新一版\n## 描述")
        with store.connect() as db, transaction(db):
            info = dict(PRODUCT, sku=sku, path=PAGE, source_rev=rev, role="guide")
            current = db.execute(
                "SELECT current_revision FROM documents WHERE collection='products-docs' AND doc_key='board'"
            ).fetchone()[0]
            publish(
                db, "products-docs", "board", info, stage(store, PAGE, body.encode()), expected=current
            )
        run(store, once=True)

    return update


def test_move_only_the_citation_preserving_design_scope(edition, store, client, key):
    rights = key(
        scopes=["files.read", "text.read"],
        files_collections=["design-sources", "licenses"],
        text_collections=["products-docs"],
    )

    def fetch(code=SKU):
        return (
            client.post("/api/v1/files/search", headers=rights, json={"filters": {"sku": code}})
            .raise_for_status()
            .json()["results"]
        )

    (original,) = fetch()
    assert original["source_citation"]["line_start"] == 13
    edition(sku=SKU + "/X456")
    assert "source_citation" not in fetch()[0]
    preview = links.refresh(store)
    assert preview["changes"][0]["to_line"] == 14 and not preview["blocked"]
    assert "source_citation" not in fetch()[0]
    result = links.refresh(store, expected=preview["preview_sha256"])
    assert result["published"] == 1 and links.refresh(store)["changes"] == []
    (updated,) = fetch()
    assert updated["source_citation"]["line_start"] == 14
    assert updated["source_citation"]["source_rev"] == "e" * 40
    assert updated["doc_id"] == original["doc_id"] and updated["revision"] == 2
    for field in ("sha256", "sku", "source_rev", "license_file"):
        assert updated[field] == original[field]
    assert not fetch("X456")
    assert client.get(updated["links"]["original"], headers=rights).content == mesh()
    limited = key(scopes=["files.read"], files_collections=["design-sources"])
    (row,) = client.post(
        "/api/v1/files/search", headers=limited, json={"filters": {"sku": SKU}}
    ).json()["results"]
    assert "source_citation" not in row and "evidence_path" not in row


@pytest.mark.parametrize(
    "broken",
    [
        TEXT.replace("## 结构文件", "## Other"),
        TEXT.replace("## 结构文件", "<!--\n## 结构文件"),
        TEXT.replace("## 结构文件", "```md\n## 结构文件"),
        TEXT.replace(PATH, PATH.upper()),
        TEXT.replace(FOLDER, FOLDER + "changed"),
        TEXT.replace("<StlViewer>", "<StlViewer>\n**not for this model**"),
        TEXT.replace("</StlViewer>", f'</StlViewer>\n  <StlItem src="{links.HOST}{PATH}" />'),
        TEXT.replace(NAME, NAME + " V3"),
    ],
)
def test_changed_sections_are_never_rebound(edition, store, broken):
    edition(broken)
    preview = links.refresh(store)
    assert preview["preview_sha256"] is None and preview["blocked"] and not preview["changes"]
    with pytest.raises(HTTPException):
        links.refresh(store, expected="0" * 64)


def test_preview_is_bound_to_reviewed_pair(edition, store):
    edition()
    preview = links.refresh(store)
    edition(rev="f" * 40)
    with pytest.raises(HTTPException):
        links.refresh(store, expected=preview["preview_sha256"])
    edition(sku=SKU + "0", rev="a" * 40)
    assert links.refresh(store)["blocked"]
