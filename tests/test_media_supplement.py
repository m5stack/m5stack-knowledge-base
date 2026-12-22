"""Public localized links join the media snapshot without creating new product documents."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from kb import pdf_text, recovery, worker
from kb.app import create_app
from kb.db import Store, transaction
from kb.originals import blob_path
from ops import media_policy, media_supplement, media_sync, product_media
from ops.media_bundle import IMAGES, PDFS, PRODUCTS
from ops.product_media import sha
from ops.product_sync import Page
from tests import test_media_sync as media
from tests import test_product_sync as products

URL = "/api/v1"
JA = "static/ja/core/Point.md"
EN = "static/en/core/Tool.md"
PHOTO = "# Tool\n\n\n\n\n\n<PictureViewer>\n![Front](front.png)\n</PictureViewer>\nA product.\n"
ROOT = "https://static-cdn.m5stack.com/resource/docs/"
TIMING = f"[I2Cタイミング図]({ROOT}I2C%20timing%20diagram.pdf)"
CARTON = f"<PictureViewer>\n![Box]({ROOT}case.webp)\n</PictureViewer>"
PRIVATE = pdf_text.COLLECTION


def make(tmp_path, monkeypatch, *, version="1", diagram=TIMING):
    basis = tmp_path / ("bundle-" + version)
    pages = products.make(
        basis,
        monkeypatch,
        rev=version,
        parents=[] if version == "1" else [str(int(version) - 1)],
        extra={products.path(products.BASE[1]): PHOTO.encode()},
    )
    pages.rename(basis / "products")
    media.pack(basis, {"front.png": media.png(2)})
    review = tmp_path / ("review" + version)
    review.mkdir()
    target = version * 40
    package = {
        "format": "product-media-v1",
        "source_rev": target,
        "products_sha256": "a" * 64,
        "entries": [],
    }
    choices, originals, receipts = [], {}, {}
    git = {
        media_supplement.CATALOG: json.dumps({"Products": products.BASE}).encode(),
        products.path(products.BASE[0]): b"# Point\nThis is a bench document.",
        products.path(products.BASE[1]): PHOTO.encode(),
    }
    for path, purpose, item, body, data in (
        (JA, "timing_diagram", products.BASE[0], diagram, media.pdf("Diagram")),
        (EN, "packaging_reference", products.BASE[1], CARTON, media.png(3)),
    ):
        locale = path.split("/")[1]
        text = f'# {item["name"]}\n<span class="product-sku">SKU:{item["sku"]}</span>\nDescription.\n{body}\n'
        doc = git[path] = text.encode()
        translated = item | {"link": path[6:-3], "series": "Localized"}
        git[f"static/json/product_collection_{locale}.json"] = json.dumps(
            {"Products": [translated]}
        ).encode()
        page = Page(
            path=path, product=item["name"], sku=item["sku"], series="Localized", sha256=sha(doc)
        )
        (row,) = product_media.extract(page, target, text)
        choices.append((purpose, path, row["line"], row["column"]))
        h = sha(data)
        originals[path] = data
        dest = media.object_path(review, h, part="package")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        row.update(status="ok", sha256=h, size_bytes=len(data))
        if path == JA:
            attrs = {"pages": 2, "copyable": True, "encrypted": False}
            row.update(mime="application/pdf", **attrs)
            raw, info = pdf_text.encode(h, media.PAGES, [2])
            dest = media.object_path(review, h, text=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            receipts[h] = {
                **attrs,
                **info,
                "sha256": h,
                "size_bytes": len(raw),
                "text_sha256": sha(raw),
            }
        else:
            row.update(mime="image/png", width=1, height=1)
        package["entries"].append(row)
    media.seal(review, package, receipts, part="package")
    pin = sha((review / "package/manifest.json").read_bytes())
    report = sha((review / "text" / (pin + ".json")).read_bytes())

    def read_git(root, revision, path, limit):
        assert revision == target
        return git[path]

    monkeypatch.setattr(media_supplement, "read_git", read_git)
    location = tmp_path / ("overlay" + version)

    def prepare():
        result = media_supplement.prepare(
            basis / "products",
            tmp_path,
            review,
            location,
            choices=choices,
            manifest_sha256=pin,
            text_sha256=report,
        )
        assert result["proofs"] == 2 and result["summary"]["accepted"] == 2
        return {"supplement": location, "supplement_sha256": result["supplement_sha256"]}

    return SimpleNamespace(
        basis=basis, location=location, git=git, choices=choices, prepare=prepare, originals=originals
    )


def apply(store, package, pins):
    preview = media_sync.refresh(store, package.basis, **pins)
    assert not preview["blocked"]
    return media_sync.refresh(store, package.basis, expected=preview["preview_sha256"], **pins)


def ask(client, auth, **kwargs):
    return client.post(URL + "/search", headers=auth, json=kwargs).raise_for_status().json()


def credentials(key, with_products):
    files = [PDFS, IMAGES]
    return key(
        scopes=["files.read", "search", "text.read"],
        files_collections=files,
        search_collections=files,
        text_collections=files + ([PRODUCTS] if with_products else []),
    )


def test_same_entry_permissions_bookmarks_and_restore(store, client, key, tmp_path, monkeypatch):
    p = make(tmp_path, monkeypatch)
    pins = p.prepare()
    media.sync_products(store, p.basis)
    media.apply(store, p.basis)
    (original,) = media.current(store, IMAGES)
    pages = products.rows(store)
    receipt = apply(store, p, pins)
    assert receipt["published"] == 5 and receipt["counts"] == {"added": 5, "unchanged": 1}
    assert receipt["collections"] == {IMAGES: 2, PDFS: 1, PRIVATE: 3}
    assert receipt["summary"]["packages"]["language-media"] == pins["supplement_sha256"]
    assert worker.run(store, once=True) == {"ready": 1}
    assert products.rows(store) == pages
    assert original in media.current(store, IMAGES)
    assert apply(store, p, pins)["published"] == 0
    proofs = [r for r in media.current(store, PRIVATE) if r["role"] == "language-proof"]
    assert {r["path"] for r in proofs} == {JA, EN}
    auth, limited = credentials(key, True), credentials(key, False)
    (file,) = ask(client, auth, q="I2C timing diagram.pdf")["files"]["results"]
    assert "path_in_repo" not in file["source_reference"]
    scoped = ask(client, auth, q="T1 时序图", evidence_collections=[PDFS])
    assert "source_reference" not in scoped["files"]["results"][0]
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=1 WHERE id=?", (PRODUCTS,))
    for r in proofs:
        assert r["parse_status"] == "skipped" and r["source"] == "product-media"
        assert r["commit"] == "1" * 40
        assert blob_path(store, r["sha256"]).read_bytes() == p.git[r["path"]]
        assert (
            client.get(URL + "/files/" + r["asset_id"] + "/original", headers=auth).status_code == 404
        )
        ref = {k: r[k] for k in ("asset_id", "doc_id", "revision")}
        assert client.post(URL + "/search", headers=auth, json={"read": ref}).status_code == 404

    def exercise(api):
        images = ask(api, auth, q="列出 Tool 产品相册中的原图")["files"]["results"]
        assert [r["asset_id"] for r in images][:1] == [original["asset_id"]]
        _, box = images
        assert box["match_scope"] == "packaging_reference"
        assert box["filename"] == "case.png" and box["media"]["filename"] == "case.webp"
        assert "包装外观参考" in box["title"] and "不代表当前标配" in box["media"]["label"]
        (diagram,) = ask(api, auth, q="I2C timing diagram.pdf")["files"]["results"]
        for path, r in ((JA, diagram), (EN, box)):
            where = r["source_reference"]
            assert where["path_in_repo"] == path and where["sha256"] == sha(p.git[path])
            assert where["locale"] == path.split("/")[1]
            assert where["source_rev"] == "1" * 40 and where["repo"] == "nuxt-m5-docs"
            assert (where["line"], where["column"]) == next(
                loc[2:] for loc in p.choices if loc[1] == path
            )
            assert where["line_sha256"] == sha(p.git[path].splitlines()[where["line"] - 1])
            assert "source_citation" not in r and "evidence_path" not in r
            assert api.get(r["links"]["original"], headers=auth).content == p.originals[path]
            detail = api.get(URL + "/files/" + r["asset_id"], headers=limited).raise_for_status().json()
            assert "source_reference" not in detail and "language_proof" not in detail["media"]
            assert where["sha256"] not in json.dumps(detail) and path not in json.dumps(detail)
        ref = {k: diagram[k] for k in ("asset_id", "doc_id", "revision")}
        page = ask(api, auth, read={**ref, "page": 2})["read"]
        assert page["text"] == media.PAGES[1] and page["citation"]["extraction"] == "ocr"
        assert page["citation"]["sha256"] == sha(p.originals[JA])
        return images, diagram

    before = exercise(client)
    archive = tmp_path / "backup"
    pin = recovery.backup(store, archive)["manifest_sha256"]
    other = Store(tmp_path / "restored")
    recovery.restore(store, archive, other.root, expected=pin)
    assert recovery.verify(other)["indexed_revisions"] == 3
    with TestClient(create_app(other)) as restored:
        after = exercise(restored)
    assert before == after


def test_attachment_intents_and_pdf_review(store, client, key, tmp_path, monkeypatch):
    from dataclasses import replace

    from kb.pdf_review import Review

    p = make(tmp_path, monkeypatch)
    media.sync_products(store, p.basis)
    apply(store, p, p.prepare())
    worker.run(store, once=True)
    auth = credentials(key, True)
    for q in (
        "T1 时序图",
        "Point 日文页的 I2C 时序图 PDF",
        "T1 I2C timing diagram",
        "T1 I2Cタイミング図",
        "T1 通信时序图",
        "T1 IIC 时序图",
        "T1 I²C 通讯时序图",
    ):
        (diagram,) = ask(client, auth, q=q)["files"]["results"]
        assert diagram["sha256"] == sha(p.originals[JA])
    for q in (
        "Tool 包装图",
        "U1 英文相册中的包装图",
        "U1 packaging photo",
        "Tool 包装盒外观图",
        "Tool 包装盒外观",
        "U1 产品包装什么样",
        "Tool 包装盒长什么样？",
    ):
        (carton,) = ask(client, auth, q=q)["files"]["results"]
        assert carton["sha256"] == sha(p.originals[EN])
    for q in ("Tool 产品首图", "Tool 产品主图", "Tool 产品相册第一张图"):
        (first,) = ask(client, auth, q=q)["files"]["results"]
        assert first["filename"] == "front.png"
    for q in (
        "T1 SPI 时序图",
        "T1 V2 时序图",
        "T2 时序图",
        "Point 包装图",
        "U1-2 包装图",
        "U1 包装图 PDF",
        "Tool 时序图",
        "U1 包装尺寸图",
        "U1 标配清单",
        "T1 I2C 时序图第 2 页有 Cover 吗",
        "T1 SPI 时序图第 2 页",
        "T2 时序图第 2 页",
        "T1 时序图第 3 页",
        "T1 SPI 时序图中的 ready 在第几页",
        "T2 I2C 时序图 ready 在哪一页",
        "T1 I2C 时序图中的 unknown 在第几页",
        "T1 I2C 时序图 V2 ready 在第几页",
        "T1 I2C 时序图提到 Pin 8 在哪一页",
        "T1 时序图第 2 页提到 Pin 8 吗",
        "T1 时序图在第几页",
        "T1 哪页提到 I2C 时序图和 ready",
        "T1 未知.pdf 中的 I2C 时序图 Pin 在哪页",
    ):
        result = ask(client, auth, q=q)
        assert not result.get("files", result)["results"], q
    physical = ask(client, auth, q="T1 I2C 时序图第 2 页")
    assert physical["results"][0]["citation"]["page"] == 2
    assert physical["results"][0]["citation"]["extraction"] == "ocr"
    for q, page in (
        ("Point 的通信时序图里 Cover 在第几页", 1),
        ("T1 时序图 提到 ready 在哪一页", 2),
        ("T1 I2C 时序图 Pin 7 在第几页", 2),
        ("T1 IIC 时序图中的 ready 在哪一页", 2),
        ("Which page of the T1 I2C timing diagram contains ready?", 2),
    ):
        result = ask(client, auth, q=q)
        assert result["outcome"] == "found", q
        (match,) = result["results"]
        assert match["citation"]["page"] == page and match["citation"]["sha256"] == sha(p.originals[JA])
        assert result["resolved_filters"]["role"] == "other"
    limits = replace(store, pdf_review=Review({}))
    with TestClient(create_app(limits)) as restricted:
        (file,) = ask(restricted, auth, q="T1 时序图")["files"]["results"]
        assert file["distribution_notice"] == "source_only" and "links" not in file
        assert restricted.get(diagram["links"]["original"], headers=auth).status_code != 200
        ref = {k: diagram[k] for k in ("asset_id", "doc_id", "revision")}
        assert (
            restricted.post(
                URL + "/search", headers=auth, json={"read": {**ref, "page": 2}}
            ).status_code
            != 200
        )


@pytest.mark.parametrize(
    "problem",
    [
        "not_public",
        "conflict",
        "sku",
        "heading",
        "hidden_sku",
        "chinese_page",
        "chinese_catalog",
        "private",
        "query",
        "signed",
        "secret",
        "position",
        "missing",
        "path",
        "revision",
    ],
)
def test_prepare_excludes_unproved_sources(store, admin, tmp_path, monkeypatch, problem):
    p = make(tmp_path, monkeypatch)
    page = p.git[JA]
    catalog_key = "static/json/product_collection_ja.json"
    names = json.loads(p.git[catalog_key])["Products"]
    if problem == "not_public":
        names[0]["public"] = False
    if problem == "conflict":
        names.append(names[0] | {"public": False})
    if problem == "sku":
        names[0]["sku"] = "T1/T2"
    p.git[catalog_key] = json.dumps({"Products": names}).encode()
    if problem == "heading":
        p.git[JA] = page.replace(b"SKU:T1", b"SKU:T1/T2")
    if problem == "hidden_sku":
        p.git[JA] = page.replace(b"<span", b"<!-- <span").replace(b"</span>", b"</span> -->")
    if problem == "chinese_page":
        p.git[products.path(products.BASE[0])] += b"\nChanged"
    if problem == "chinese_catalog":
        p.git[media_supplement.CATALOG] += b"\n"
    if problem == "private":
        p.git[JA] = b"<!-- private -->\n" + page
    if problem == "query":
        p.git[JA] = page + b"\n[Other](https://example.test/x?signature=fixture)"
    if problem == "signed":
        p.git[JA] = page + b"\n[Other](https://example.test/x?user=1&amp;sig%6eature=fixture)"
    if problem == "secret":
        p.git[JA] = page + b"\npassword=fixture"
    if problem == "position":
        p.choices[0] = ("timing_diagram", JA, 4, 1)
    if problem == "missing":
        p.git[JA] = page.replace(TIMING.encode(), b"No link")
    if problem == "path":
        p.choices[0] = ("timing_diagram", JA.replace("/ja/", "/zh_CN/"), 4, 1)
    if problem == "revision":
        previous = media_supplement.media_bundle.manifest

        def changed(root):
            data, pin = previous(root)
            return data | {"source_rev": "2" * 40}, pin

        monkeypatch.setattr(media_supplement.media_bundle, "manifest", changed)
    unsafe = problem in {"heading", "hidden_sku", "private", "query", "signed", "secret"}
    with pytest.raises(HTTPException, match="screened public product" if unsafe else None):
        p.prepare()
    assert not (p.location / "pages" / JA).exists()
    assert not list((store.root / "sources").glob("*/*"))


@pytest.mark.parametrize(
    "problem",
    [
        "pin",
        "object",
        "page",
        "scope",
        "sku",
        "line",
        "column",
        "url",
        "hash",
        "digest",
        "receipt",
        "copy",
        "policy",
        "base",
        "symlink",
        "duplicate",
    ],
)
def test_preview_rechecks_every_binding_and_original(store, admin, tmp_path, monkeypatch, problem):
    p = make(tmp_path, monkeypatch)
    opts = p.prepare()
    media.sync_products(store, p.basis)
    before = products.counts(store)
    overlay = p.location / "supplement.json"
    data = json.loads(overlay.read_bytes())
    link = next(i for i in data["entries"] if i["row"]["path"] == JA)
    row = link["row"]
    h = row["sha256"]
    if problem == "object":
        (p.location / "objects" / h[:2] / h).write_bytes(b"changed")
    if problem == "page":
        (p.location / "pages" / JA).write_bytes(p.git[JA] + b"\n")
    if problem == "scope":
        link["purpose"] = "packaging_reference"
    if problem == "sku":
        row["sku"] = "T2"
    if problem in ("line", "column"):
        row[problem] += 1
    if problem == "url":
        row["url"] = ROOT + "other.pdf"
    if problem == "hash":
        link["line_sha256"] = "d" * 64
    if problem == "digest":
        row["page_sha256"] = "d" * 64
    if problem == "receipt":
        link["receipt"]["sha256"] = "a" * 64
    if problem == "copy":
        row["copyable"] = False
    if problem == "policy":
        monkeypatch.setitem(media_policy.REJECTED, h, "mislabeled_report")
    if problem == "base":
        data["products_sha256"] = "e" * 64
    if problem == "symlink":
        proof = p.location / "pages" / JA
        proof.rename(tmp_path / "outside")
        proof.symlink_to(tmp_path / "outside")
    if problem == "duplicate":
        data["entries"].append(link)
    overlay.write_bytes(product_media.encoded(data))
    opts["supplement_sha256"] = "0" * 64 if problem == "pin" else sha(overlay.read_bytes())
    with pytest.raises((HTTPException, OSError)):
        media_sync.refresh(store, p.basis, **opts)
    assert products.counts(store) == before and not blob_path(store, h).exists()


def test_increment_requires_pin_blocks_omissions_and_relinks(store, client, key, tmp_path, monkeypatch):
    p = make(tmp_path, monkeypatch)
    extra = p.prepare()
    media.sync_products(store, p.basis)
    for field, value in extra.items():
        with pytest.raises(HTTPException, match="Supply both"):
            media_sync.refresh(store, p.basis, **{field: value})
    baseline = media_sync.refresh(store, p.basis)
    with pytest.raises(HTTPException, match="Review the current media preview"):
        media_sync.refresh(store, p.basis, expected=baseline["preview_sha256"], **extra)
    apply(store, p, extra)
    missing = media_sync.refresh(store, p.basis)
    assert missing["preview_sha256"] is None
    assert len(missing["blocked"]) == 4
    assert {i["reason"] for i in missing["blocked"]} == {"review_removed_link"}
    with pytest.raises(HTTPException):
        media_sync.refresh(store, p.basis, expected=baseline["preview_sha256"])
    (former,) = media.current(store, PDFS)
    revised = make(tmp_path, monkeypatch, version="2", diagram="\n" + TIMING)
    assert products.apply(store, revised.basis / "products")["published"] == 0
    with pytest.raises(HTTPException, match="another product snapshot"):
        media_sync.refresh(store, revised.basis, **extra)
    newer = revised.prepare()
    result = apply(store, revised, newer)
    assert not result["blocked"]
    (current,) = media.current(store, PDFS)
    assert current["doc_id"] == former["doc_id"] and current["revision"] == former["revision"] + 1
    assert current["evidence_line"] == former["evidence_line"] + 1
    auth = credentials(key, True)
    for row in (former, current):
        detail = client.get(URL + "/files/" + row["asset_id"], headers=auth).raise_for_status().json()
        assert detail["source_reference"]["line"] == row["evidence_line"]
        assert detail["source_reference"]["sha256"] == row["evidence_sha256"]
    moved = make(tmp_path, monkeypatch, version="3", diagram=TIMING.replace("%20diagram", "%20chart"))
    assert products.apply(store, moved.basis / "products")["published"] == 0
    proposal = media_sync.refresh(store, moved.basis, **moved.prepare())
    assert {"path": current["path"], "reason": "review_removed_link"} in proposal["blocked"]
    assert not proposal["preview_sha256"]


def test_offline_capture_requires_both_digests_and_selected_position(
    store, admin, tmp_path, monkeypatch
):
    p = make(tmp_path, monkeypatch)
    product_dir = p.basis / "products"
    cache = tmp_path / "review1" / "package"
    entry = next(r for r in p.choices if r[1] == EN)
    data = sha(p.originals[EN])
    url = sha((ROOT + "case.webp").encode())

    def capture(path, link, h):
        return media_supplement.capture(product_dir, tmp_path, cache, path, choices=[(*entry, link, h)])

    with pytest.raises(HTTPException, match="URL and original"):
        capture(tmp_path / "wrong-link", "0" * 64, data)
    with pytest.raises(HTTPException, match="URL and original"):
        capture(tmp_path / "wrong-source", url, "invalid")
    result = capture(tmp_path / "closed", url, data)
    approved = media_supplement.prepare(
        product_dir,
        tmp_path,
        tmp_path / "closed",
        p.location,
        choices=[entry],
        manifest_sha256=result["manifest_sha256"],
    )
    media.sync_products(store, p.basis)
    pins = {"supplement": p.location, "supplement_sha256": approved["supplement_sha256"]}
    assert apply(store, p, pins)["collections"] == {PRIVATE: 1, IMAGES: 2}


def test_proof_staging_must_finish_without_replacement(store, admin, tmp_path, monkeypatch):
    p = make(tmp_path, monkeypatch)
    pins = p.prepare()
    media.sync_products(store, p.basis)
    preview = media_sync.refresh(store, p.basis, **pins)
    stage = media_sync._stage

    def stage_without_proof(*args):
        staged = stage(*args)
        blob_path(store, sha(p.git[JA])).unlink()
        return staged

    monkeypatch.setattr(media_sync, "_stage", stage_without_proof)
    with pytest.raises(HTTPException, match="Media changed during staging"):
        media_sync.refresh(store, p.basis, expected=preview["preview_sha256"], **pins)
    assert media.current(store, PRIVATE) == [] and media.current(store, PDFS) == []


def test_does_not_add_a_second_copy_of_an_existing_product_photo(store, admin, tmp_path, monkeypatch):
    p = make(tmp_path, monkeypatch)
    pins = p.prepare()
    media.pack(p.basis, {"front.png": p.originals[EN]})
    media.sync_products(store, p.basis)
    with pytest.raises(HTTPException, match="duplicates an existing attachment"):
        media_sync.refresh(store, p.basis, **pins)


def test_already_published_proof_is_immutable_even_if_new_plan_is_pinned(
    store, admin, tmp_path, monkeypatch
):
    p = make(tmp_path, monkeypatch)
    pins = p.prepare()
    media.sync_products(store, p.basis)
    apply(store, p, pins)
    overlay = p.location / "supplement.json"
    manifest = json.loads(overlay.read_bytes())
    item = next(x for x in manifest["entries"] if x["row"]["path"] == EN)
    raw = p.git[EN] + b"\nChanged at the same alleged Git source.\n"
    item["row"]["page_sha256"] = sha(raw)
    (p.location / "pages" / EN).write_bytes(raw)
    overlay.write_bytes(product_media.encoded(manifest))
    pins["supplement_sha256"] = sha(overlay.read_bytes())
    preview = media_sync.refresh(store, p.basis, **pins)
    assert preview["blocked"] == [{"path": EN, "reason": "review_changed_git_page"}]
    assert preview["preview_sha256"] is None
