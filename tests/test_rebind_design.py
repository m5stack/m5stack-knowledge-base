"""A product page can change without publishing a different piece of hardware."""

import pytest
from fastapi import HTTPException

from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run
from ops import rebind_design as links
from tests.test_structures import FOLDER, NAME, PAGE, PATH, PRODUCT, RAW, SKU, TEXT, mesh, stl


def test_encoded_nonbreaking_hyphen_keeps_exact_identity():
    path = "Products/A‑B/Structures/A-B.stl"
    meta = {"role": "mechanical", "sku": "A", "product": "Probe", "path": path}
    url = links.HOST + path.replace("‑", "%E2%80%91")
    text = f'# Probe\n\n<span class="product-sku">SKU:A</span>\n## 结构文件\n<StlItem src="{url}" />'
    assert links._section(text, meta, "A")[0] == 5
    for bad in [text.replace("%E2%80%91", "-"), text + "\n" + links.HOST + path]:
        with pytest.raises(ValueError, match="missing or repeated"):
            links._section(bad, meta, "A")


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
    assert original["source_references"] == [
        {
            "purpose": "design_directory",
            "citation": dict(original["source_citation"], line_start=10, line_end=10),
        }
    ]
    edition(sku=SKU + "/X456")
    (stale,) = fetch()
    assert "source_citation" not in stale and "source_references" not in stale
    preview = links.refresh(store)
    assert preview["changes"][0]["to_line"] == 14 and not preview["blocked"]
    assert "source_citation" not in fetch()[0]
    result = links.refresh(store, expected=preview["preview_sha256"])
    assert result["published"] == 1 and links.refresh(store)["changes"] == []
    (updated,) = fetch()
    assert updated["source_citation"]["line_start"] == 14
    assert updated["source_references"] == [
        {
            "purpose": "design_directory",
            "citation": dict(updated["source_citation"], line_start=11, line_end=11),
        }
    ]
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
    assert not row.keys() & {"source_citation", "source_references", "evidence_path"}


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


@pytest.mark.parametrize(
    "before,after",
    [
        (f"[{NAME} 结构文件]", "[A different model 结构文件]"),
        ("tree/master/", "tree/other/"),
        ("tree/master/", "tree/master/Elsewhere/"),
        ("## 结构文件", "## 结构文件\n## Other"),
        ("## 结构文件", "## 结构文件\n## 结构文件"),
        ("## 描述", "<!--"),
        ("## 描述", "```"),
        ("## 描述", "~~~"),
        ("## 描述", "<template>"),
        ("<StlViewer>", "<!--"),
        ("</StlViewer>", ""),
        ('<StlItem src="', '<StlItem hidden src="'),
        ('<StlItem src="', '<StlItem src="../Other.stl" />\n<StlItem src="'),
        ("SKU:" + SKU, "SKU:" + SKU + "-B"),
        ("## 描述", "## 描述\n- New lines move the file"),
    ],
)
def test_folder_reference_never_recasts_an_unverified_section(before, after):
    from kb.design_directory import folder_line

    data = dict(PRODUCT, path=PATH, evidence_line=13)
    assert folder_line(TEXT, data, SKU) == 10
    assert before in TEXT
    assert folder_line(TEXT.replace(before, after), data, SKU) is None


def test_folder_requires_page_bytes_and_exact_revision(tmp_path):
    from types import SimpleNamespace

    from kb.design_directory import reference
    from kb.originals import blob_path

    store = SimpleNamespace(root=tmp_path)
    sha = stl.sha(RAW)
    page = blob_path(store, sha)
    page.parent.mkdir(parents=True)
    ref = {"size_bytes": len(RAW), "sha256": sha, "sku": SKU}
    cite = {"source_rev": stl.DOCS, "line_start": 13, "line_end": 13}
    data = dict(
        PRODUCT,
        collection="design-sources",
        role="mechanical",
        kind="design_source",
        path=PATH,
        ext="stl",
        evidence_line=13,
        evidence_collection="products-docs",
        evidence_source_rev=stl.DOCS,
        evidence_sha256=sha,
    )
    assert reference(store, data, ref, cite) is None
    page.write_bytes(RAW)
    assert reference(store, data, ref, cite)["citation"]["line_start"] == 10
    assert reference(store, data, ref, dict(cite, source_rev="6" * 40)) is None
    assert reference(store, data, dict(ref, size_bytes=20000000), cite) is None
    assert reference(store, dict(data, evidence_sha256="0" * 64), ref, cite) is None
    page.write_bytes(RAW[:-1] + b"X")
    assert reference(store, data, ref, cite) is None
    real = tmp_path / "other"
    real.write_bytes(RAW)
    page.unlink()
    page.symlink_to(real)
    assert reference(store, data, ref, cite) is None


def test_structures_on_guest_http_and_mcp(edition, store, monkeypatch):
    from kb.app import create_app
    from tests.test_lan import HOST, session
    from tests.test_unified import ask

    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", "products-docs,design-sources,licenses")
    with session(create_app(store)) as http:
        for q in (
            f"装到面板上前想确认一下干涉，可以给我 {NAME} 的 STL 文件吗？",
            f"Can you share the {NAME} STL file for a fit check?",
            f"{NAME} の STL ファイルはどこですか？",
            f"{NAME}.stl",
        ):
            files = ask(http, q=q)["files"]
            assert files["outcome"] == "found"
            (row,) = files["results"]
            assert row["source_references"][0]["citation"]["line_start"] == 10
            assert row["source_citation"]["line_start"] == 13
            assert http.get(row["links"]["original"]).content == mesh()
            [scoped] = ask(
                http,
                mode="files",
                collections=["design-sources"],
                filters={"asset_id": row["asset_id"]},
                evidence_collections=["design-sources"],
            )["files"]["results"]
            assert scoped["asset_id"] == row["asset_id"]
            assert not {
                "source_references",
                "source_citations",
                "source_citation",
                "evidence_line",
                "evidence_path",
            } & set(scoped)
            [restored] = ask(http, q=q, evidence_collections=["products-docs"])["files"]["results"]
            assert restored["source_citation"] == row["source_citation"]
            assert restored["source_references"] == row["source_references"]
        for query in [
            {"q": f"{NAME}.stl", "filters": {"sku": "Q999"}},
            {"q": f"{NAME}.stl", "filters": {"ext": "step"}},
            {"q": f"{NAME}.stl", "filters": {"filename": f"{NAME}.stl"}},
            {"q": f"{NAME}.stl", "collections": ["products-docs"]},
            {"q": f"{NAME} A 的 STL 文件"},
            {"q": f"给我 {NAME} 的左臂 STL 文件"},
            {"q": f"给我 {NAME} 的 STL 文件", "filters": {"ext": "step"}},
            {"q": f"给我 {NAME} 的 STL 文件", "collections": ["products-docs"]},
        ]:
            result = ask(http, **query)
            assert not result.get("files", {}).get("results")
