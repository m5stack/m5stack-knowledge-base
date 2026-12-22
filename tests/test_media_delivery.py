"""Exercise the independent verifier using a tiny sealed bundle and real read endpoints."""

from __future__ import annotations

import gzip
import hashlib
import json
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from benchmarks import check_media_delivery as check
from kb.app import create_app
from kb.db import transaction
from kb.originals import publish, stage
from kb.worker import run

REV = "1" * 40
OLD = "2" * 40
PRODUCT = "static/zh_CN/Core/Example.md"
PROTOCOL = "static/zh_CN/protocol/X/I2C.md"
ROOT = "https://attachments.example.invalid/"
SITE = "https://guest.invalid"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def put(path, value):
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return sha(raw)


@pytest.fixture
def sealed(tmp_path, store, monkeypatch):
    folder = tmp_path / "input"
    store.migrate()
    source = {"path": PRODUCT, "product": "Example", "series": "Core", "sku": "X01"}
    older = {**source, "sku": "X01-OLD"}
    protocol = {"path": PROTOCOL, "product": "Wire protocol", "series": "Protocol", "sku": "X01"}
    current = (
        "\r\n".join(
            [
                ROOT + "part.pdf",
                ROOT + "large.gif",
                ROOT + "extra.pdf",
                '<MarkdownPreview src="/zh_CN/protocol/X/I2C" />',
                ROOT + "part.pdf",
            ]
        )
        + "\r\n"
    ).encode("utf-8-sig")
    previous = (ROOT + "legacy.pdf").encode()
    embedded = (ROOT + "spec.pdf").encode()
    older["sha256"] = sha(previous)
    source["sha256"] = put(folder / "products/pages" / PRODUCT, current)
    protocol["sha256"] = put(folder / "protocols/pages" / PROTOCOL, embedded)
    product_seal = put(
        folder / "products/products.json", {"format": "products-v1", "target": REV, "pages": [source]}
    )

    def origin(page, line):
        return {
            **{k: v for k, v in page.items() if k != "sha256"},
            "line": line,
            "column": 1,
            "page_sha256": page["sha256"],
            "source_rev": OLD if page is older else REV,
        }

    embed = {
        **origin(source, 4),
        "column": len('<MarkdownPreview src="') + 1,
        "protocol_path": PROTOCOL,
        "protocol_sha256": protocol["sha256"],
    }
    protocol_seal = put(
        folder / "protocols/products.json",
        {
            "format": "products-protocol-v1",
            "target": REV,
            "pages": [protocol],
            "products_sha256": product_seal,
            "references": [embed],
        },
    )

    with store.connect() as db, transaction(db):
        publish(
            db,
            "products-docs",
            "demo",
            {k: v for k, v in older.items() if k != "sha256"}
            | {"locale": "zh_CN", "source": "fixture", "source_rev": OLD},
            stage(store, PRODUCT, previous),
            expected=0,
        )
    assert run(store, once=True) == {"ready": 1}
    with store.connect() as db, transaction(db):
        db.executemany(
            "INSERT INTO collections VALUES(?,'sync',1)",
            [(k,) for k in ("product-protocols", "product-images", "product-pdfs", "pdf-extractions")],
        )

        def save(collection, key, meta, raw, revision=0):
            publish(db, collection, key, meta, stage(store, meta["path"], raw), expected=revision)

        save(
            "products-docs",
            "demo",
            {k: v for k, v in source.items() if k != "sha256"}
            | {"locale": "zh_CN", "source": "fixture", "source_rev": REV},
            current,
            1,
        )

        def cite(page, line):
            return {
                "product": page["product"],
                "sku": page["sku"],
                "series": page["series"],
                "evidence_collection": "product-protocols" if page is protocol else "products-docs",
                "evidence_path": page["path"],
                "evidence_line": line,
                "evidence_sha256": page["sha256"],
                "evidence_source_rev": OLD if page is older else REV,
            }

        save(
            "product-protocols",
            "spec",
            {
                "path": PROTOCOL,
                "source": "product-media",
                "role": "protocol",
                "source_rev": REV,
                "locale": "zh_CN",
                "title": protocol["product"],
                **cite(source, 4),
            },
            embedded,
        )
        entries = {k: [] for k in check.PACKS}
        receipts = {k: [] for k in check.PACKS}

        def file(part, page, line, name, role, collection, kind, method, pages=(), validation=None):
            image = method == "image"
            raw = b"GIF89aTEST" if image else f"%PDF-1.7\n%fixture {name}\n%%EOF\n".encode()
            h = sha(raw)
            put(folder / part / "objects" / h[:2] / h, raw)
            url = ROOT + name
            row = {
                **origin(page, line),
                "url": url,
                "filename": name,
                "role": role,
                "label": name,
                "sha256": h,
                "status": "ok",
                "kind": "image" if image else "pdf",
                "mime": "image/gif" if image else "application/pdf",
                "size_bytes": len(raw),
            }
            media = {
                "filename": name,
                "role": role,
                "method": method,
                "label": name,
                "legacy": page is older,
                "link_sha256": sha(url.encode()),
            }
            if image:
                row.update(width=12, height=7)
                media.update(width=12, height=7)
            else:
                restricted = method == "restricted"
                pdf = {"pages": len(pages), "encrypted": restricted, "copyable": not restricted}
                row.update(pdf)
                media.update(pages=len(pages))
                report = {**pdf, "sha256": h, "method": method}
                if not restricted:
                    ocr = [3] if method == "mixed" else []
                    side = gzip.compress(
                        json.dumps(
                            {"format": "m5kb-pdf-1", "sha256": h, "pages": pages, "ocr_pages": ocr}
                        ).encode()
                    )
                    report.update(text_sha256=sha(side), ocr_pages=ocr, size_bytes=len(side))
                    media.update(text_sha256=sha(side), ocr_pages=ocr)
                    put(folder / "text/objects" / h[:2] / (h + ".json.gz"), side)
                    save(
                        "pdf-extractions",
                        "pdf-" + h,
                        {"path": h + ".json.gz", "source": "pdf-extractions", "role": "pdf-text"},
                        side,
                    )
                receipts[part].append(report)
            if validation:
                entries["media"].append(
                    {**row, "status": "invalid", "reason": "too_large" if image else "missing_pdf_eof"}
                )
                row["validation"] = media["validation"] = validation
            entries[part].append(row)
            if part == "media":
                entries[part].append({**row, "line": 5})
            item = {
                "path": "nested/" + name,
                "media": media,
                "source": "product-media",
                "source_rev": row["source_rev"],
                "kind": kind,
                "role": "protocol" if page is protocol else role,
                **cite(page, line),
            }
            save(collection, part, item, raw)

        file(
            "media",
            source,
            1,
            "part.pdf",
            "datasheet",
            "datasheets",
            "datasheet",
            "mixed",
            ["Cover\nIntro", "", "OCR 数据\ncontinued", "Last", ""],
        )
        file(
            "large",
            source,
            2,
            "large.gif",
            "illustration",
            "product-images",
            "image",
            "image",
            validation="gif_frames",
        )
        file(
            "exceptions",
            source,
            3,
            "extra.pdf",
            "manual",
            "product-pdfs",
            "document",
            "text",
            ["A\nB"],
            "reviewed_xref_tail",
        )
        file(
            "legacy-media",
            older,
            1,
            "legacy.pdf",
            "schematic",
            "schematics",
            "schematic_pdf",
            "text",
            ["Historical"],
        )
        file(
            "protocol-media",
            protocol,
            1,
            "spec.pdf",
            "manual",
            "product-pdfs",
            "document",
            "restricted",
            ["", ""],
        )
        entries["media"].append(
            {"status": "blocked", "source_rev": REV, "path": PRODUCT, "line": 8, "column": 8}
        )
        for part, links in entries.items():
            products = protocol_seal if part == "protocol-media" else product_seal
            seal = put(
                folder / part / "manifest.json",
                {
                    "format": "product-media-v1",
                    "products_sha256": products,
                    "source_rev": OLD if part == "legacy-media" else REV,
                    "entries": links,
                },
            )
            if receipts[part]:
                put(
                    folder / "text" / (seal + ".json"),
                    {"manifest_sha256": seal, "results": receipts[part]},
                )
    assert run(store, once=True) == {"ready": 5}
    monkeypatch.setenv("KB_LAN_HOSTS", "guest.invalid")
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_COLLECTIONS", ",".join(check.COLLECTIONS))
    return folder


@pytest.fixture
def guest(sealed, store):
    with TestClient(create_app(store), base_url=SITE, client=("127.0.0.1", 12345)) as h:
        check.verify_reader(h)
        yield check.Reader(h, check.Pace(70))


@pytest.mark.parametrize("mode", ["sample", "unique", "all"])
def test_each_public_directory_and_original_with_ocr_and_history(sealed, guest, mode, monkeypatch):
    bundle = check.Bundle(sealed)
    assert bundle.stats["bindings"] == 5
    assert bundle.stats["accepted_positions"]["media"] == 2
    assert bundle.stats["excluded_positions"] == {"blocked": 1}
    assert bundle.stats["pdf_methods"] == {"mixed": 1, "text": 2, "restricted": 1}
    monkeypatch.setattr(check, "CHUNK", 7)
    check.run(guest, bundle, originals="all", pdf_pages=mode)
    counts = guest.counts
    assert counts["direct_bindings"] == 5 and counts["protocol_bindings"] == 1
    assert counts["markdown_texts"] == 3 and counts["legacy_pages"] == 1
    assert counts["originals"] == counts["get_original_file_pairs"] == 8
    assert counts["read_pairs"] > counts["pdf_pages"] + counts["markdown_texts"]
    assert counts["ocr_pages"] == 1 and counts["blank_pages"] == 2
    assert counts["restricted_pdfs_skipped"] == 1
    assert counts["pdf_pages"] == (6 if mode == "sample" else 7)


def test_rejections_are_sealed_skip_denied_inputs_and_forbid_served_copies(sealed, guest, tmp_path):
    original = check.Bundle(sealed)
    rejected = next(sha for sha, r in original.receipts.items() if r["method"] == "mixed")
    review = tmp_path / "review.json"
    put(review, {rejected: "mislabeled_report"})
    (sealed / "media/objects" / rejected[:2] / rejected).unlink()
    (sealed / "text/objects" / rejected[:2] / (rejected + ".json.gz")).unlink()
    approved = check.Bundle(sealed, review)
    assert approved.seal != original.seal
    assert approved.stats["bindings"] == 4 and approved.stats["rejected_hashes"] == 1
    assert approved.excluded["reviewed_rejection"] == 2
    assert rejected not in approved.receipts and rejected not in approved.objects
    with pytest.raises(check.Mismatch, match="rejected_original_visible"):
        check.run(guest, approved)
    assert guest.counts["read_pairs"] == guest.counts["originals"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        '{"invalid":"code"}',
        '{"' + "f" * 64 + '":false}',
        '{"' + "e" * 64 + '":"unreviewed"}',
        '{"' + "a" * 64 + '":"first","' + "a" * 64 + '":"second"}',
    ],
)
def test_rejection_schema_cannot_drop_or_override_a_review(tmp_path, bad):
    review = tmp_path / "review.json"
    review.write_text(bad)
    with pytest.raises(check.Mismatch):
        check.rejections(review)


def test_reviewed_reference_requires_no_download_page_or_ambiguous_owner(
    sealed, guest, tmp_path, monkeypatch
):
    rows = guest.catalog()
    row = next(x for x in rows if x["collection"] == "datasheets")
    review = tmp_path / "rejected.json"
    put(review, {row["sha256"]: "mislabeled_report"})
    bundle = check.Bundle(sealed, review)
    row.update(
        sha256=None,
        size_bytes=None,
        parse_status="skipped",
        availability="reference_only",
        source_review="mislabeled_report",
    )
    for key in ("links", "media"):
        row.pop(key)
    original = guest.detail
    monkeypatch.setattr(guest, "detail", lambda sid: row if sid == row["asset_id"] else original(sid))
    check.check_file(row)
    check.reconcile(guest, bundle, rows)
    assert guest.counts["reference_only"] == 1
    for corrupt in (
        {"links": {"original": "/other"}},
        {"media": {}},
        {"size_bytes": 42},
        {"sha256": "a" * 64},
        {"page": 1},
    ):
        with pytest.raises(check.Mismatch, match="unexpected_reference_content"):
            check.check_file(row | corrupt)
    row["source_citation"]["page"] = 1
    with pytest.raises(check.Mismatch, match="rejected_pdf_citation"):
        check.reconcile(guest, bundle, rows)


def test_changed_or_corrupt_local_inputs_never_become_the_oracle(sealed):
    bundle = check.Bundle(sealed)
    h = next(sha for sha, info in bundle.receipts.items() if info["method"] == "mixed")
    side = sealed / "text/objects" / h[:2] / (h + ".json.gz")
    side.write_bytes(gzip.compress(b"[]"))
    with pytest.raises(check.Mismatch, match="changed_extraction"):
        bundle.pdf(h)
    with pytest.raises(check.Mismatch, match="input_length_mismatch|input_hash_mismatch"):
        check.Bundle(sealed)


def test_line_requires_whole_link_and_exact_column():
    row = {"column": 8, "line": 2, "url": ROOT + "file.pdf"}
    check.verify_line("Title\n[Demo](" + ROOT + "file.pdf)", row)
    check.verify_line("[abc]: " + ROOT + "file.pdf\n[Demo][abc]", row | {"column": 1})
    for bad in ("file.pdfx", "file.pdf?a=1", "file.pdf/bytes", "other.pdf"):
        with pytest.raises(check.Mismatch, match="unmatched_source_line"):
            check.verify_line("Title\n[Demo](" + ROOT + bad + ")", row)
    with pytest.raises(check.Mismatch, match="bad_coordinates"):
        check.verify_line(ROOT + "file.pdf", row | {"column": 0})


def test_only_narrow_to_known_models_and_prefer_the_longest_explicit_sku():
    ref = {"sku": "SKU: A1 / A1-V2 / A1B", "filename": "a1-v2_manual.pdf"}
    assert check.specific_sku("A1-V2", ref)
    assert not check.specific_sku("A1", ref)
    assert not check.specific_sku("A1B", ref)
    assert not check.specific_sku("A1-V3", ref)
    assert check.specific_sku("A1", ref | {"filename": "power_diagram.pdf"})
    assert check.specific_sku("A1B", ref | {"filename": "A1B.pdf"})
    assert not check.specific_sku("A1", ref | {"filename": "A1B.pdf"})


def test_base_owner_preserves_full_sources_in_unfiltered_directory():
    primary = {
        "product": "Dock",
        "sku": "D1",
        "citation": {"collection": check.PRODUCTS, "line_start": 1},
    }
    others = [
        {
            "product": f"Board{i}",
            "sku": f"B{i}",
            "citation": {"collection": check.PRODUCTS, "line_start": i + 1},
        }
        for i in (1, 2)
    ]
    doc = {
        "collection": "schematics",
        "role": "base",
        "product": "Dock",
        "sku": "D1",
        "source_citation": primary["citation"],
        "evidence_collection": check.PRODUCTS,
        "evidence_line": 1,
        "source_citations": [primary, *others],
        "related_products": ["Board1", "Board2"],
    }
    assert check.sources(doc) == [primary, *others]
    for override in (
        {"source_citations": others},
        {"source_citations": [primary, others[0]]},
        {"sku": "B1"},
    ):
        with pytest.raises(check.Mismatch, match="ambiguous_"):
            check.sources(doc | override)
    shared = {"source_citations": others, "related_products": ["Board1", "Board2"]}
    assert check.sources(shared) == others


@pytest.mark.parametrize(
    "field,value,label",
    [
        ("sha256", "0" * 64, "missing_or_duplicate_binding"),
        ("sku", "WRONG", "unrelated_sku"),
        ("line", 43, "missing_or_duplicate_binding"),
        ("page_id", "wrong", "source_citation"),
        ("related", ["Dock"], "incomplete_media_coverage"),
        ("label", "other", "attachment_label"),
        ("method", "ocr", "media_binding"),
        ("context", "comparison", "media_context"),
        ("disclosure", "0" * 64, "media_disclosure"),
    ],
)
def test_digest_alone_cannot_certify_ownership(sealed, guest, field, value, label):
    rows = guest.catalog()
    row = next(x for x in rows if x["collection"] == "datasheets")
    if field == "line":
        row["source_citation"]["line_start"] = row["evidence_line"] = value
    elif field == "page_id":
        row["source_citation"]["asset_id"] = value
    elif field == "related":
        row["related_products"] = value
    elif field == "disclosure":
        row["media"]["text_sha256"] = value
    elif field in ("label", "method", "context"):
        row["media"][field] = value
    else:
        row[field] = value
    with pytest.raises(check.Mismatch, match=label):
        check.reconcile(guest, check.Bundle(sealed), rows)


def test_retained_revisions_require_independent_matching_pin(sealed, guest):
    rows = guest.catalog()
    bundle = check.Bundle(sealed)
    row = next(x for x in rows if x["collection"] == "datasheets")
    row["source_rev"] = "e" * 40
    with pytest.raises(check.Mismatch, match="media_metadata"):
        check.reconcile(guest, bundle, rows)
    witness = [row[k] for k in ("collection", "doc_id", "asset_id", "revision", "sha256", "source_rev")]
    bundle.reuse_pin = hashlib.sha256(
        json.dumps([bundle.target, [witness]], separators=(",", ":")).encode()
    ).hexdigest()
    check.reconcile(guest, bundle, rows)
    assert guest.counts["retained_revisions"] == 1
    row["revision"] += 1
    with pytest.raises(check.Mismatch, match="retained_revision_mismatch"):
        check.reconcile(guest, bundle, rows)


@pytest.mark.parametrize(
    "fault,label",
    [
        ("ocr", "wrong_text_citation"),
        ("offset", "wrong_text_range"),
        ("boundary", "wrong_page_boundary"),
        ("text", "text_mismatch"),
    ],
)
def test_both_transports_must_agree_with_page_text_and_physical_offsets(
    sealed, guest, monkeypatch, fault, label
):
    row = next(x for x in guest.catalog() if x["collection"] == "datasheets")
    pair = guest.pair

    def corrupt(tool, args):
        body = pair(tool, args)
        if args["page"] == 3:
            if fault == "ocr":
                body["citation"]["extraction"] = "text"
            if fault == "offset":
                body["offset"] = 0
            if fault == "boundary":
                body["page_end_offset"] += 1
            if fault == "text":
                body["text"] = "different"
        return body

    monkeypatch.setattr(guest, "pair", corrupt)
    with pytest.raises(check.Mismatch, match=label):
        check.read_pages(guest, check.Bundle(sealed), row, True)


def test_clock_never_bursts_or_exceeds_client_limit(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(check.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(check.time, "sleep", lambda d: now.__setitem__(0, now[0] + d))
    for bad in (0, 75, -1, True):
        with pytest.raises(check.Mismatch, match="invalid_rate"):
            check.Pace(bad)
    pace = check.Pace(70)
    pace(None)
    now[0] += 1
    for _ in range(71):
        pace(None)
    assert now[0] >= 1.99999 and pace.requests == 72


def test_http_and_mcp_disagreement_is_fatal(guest, monkeypatch):
    original = check.metadata

    def other(http, mcp, tool, args):
        body = original(http, mcp, tool, args)
        if mcp:
            body["total"] += 1
        return body

    monkeypatch.setattr(check, "metadata", other)
    with pytest.raises(check.Mismatch, match="http_mcp_disagree"):
        guest.catalog()


@pytest.mark.parametrize(
    "fault,label",
    [("generation", "catalog_changed"), ("cursor", "invalid_cursor"), ("total", "truncated_directory")],
)
def test_catalog_cannot_mix_snapshots_or_truncate_a_page(guest, monkeypatch, fault, label):
    original = guest.pair

    def damaged(tool, args):
        body = original(tool, args)
        if fault == "generation" and args.get("path"):
            body["catalog_generation"] += 1
        if fault == "cursor":
            body.update(next_cursor="suspicious")
        if fault == "total":
            body["total"] += 1
        return body

    monkeypatch.setattr(guest, "pair", damaged)
    with pytest.raises(check.Mismatch, match=label):
        guest.catalog()


def test_original_verification_rejects_corruption_and_never_follows_a_link():
    good = b"12345"

    def reply(request):
        assert request.url.path == "/api/v1/files/known/original"
        return httpx.Response(
            200,
            headers={"ETag": '"' + sha(good) + '"', "X-Content-SHA256": sha(good)},
            content=b"12340",
        )

    with httpx.Client(transport=httpx.MockTransport(reply), base_url=SITE) as http:
        peer = check.Reader(http, check.Pace(70))
        row = {
            "asset_id": "known",
            "sha256": sha(good),
            "size_bytes": len(good),
            "links": {"original": ROOT + "other"},
        }
        with pytest.raises(check.Mismatch, match="download_corrupt"):
            peer.original(row, history=True)


def test_bad_seal_fails_before_network_without_echoing_input(sealed, monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "argv", ["check", str(sealed), "--lan-readonly", "--expect", "never-echo-untrusted"]
    )
    monkeypatch.setattr(check, "client", lambda **kw: pytest.fail("unexpected HTTP client"))
    assert check.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["error"] == "different_bundle"
    assert "never-echo-untrusted" not in output.out + output.err


def test_independent_pdf_review_checks_every_binding_and_denial(sealed, tmp_path, store, guest):
    from dataclasses import replace

    from kb.pdf_review import Review

    policy = tmp_path / "policy.json"
    unreviewed = check.Bundle(sealed)
    by_digest = {h: "approved" for h in unreviewed.receipts}
    blocked = next(h for h, v in unreviewed.receipts.items() if v["method"] == "mixed")
    allowed = next(h for h, v in unreviewed.receipts.items() if v["method"] == "text")
    by_digest.update({blocked: "source_only", allowed: "intranet_only"})
    put(policy, by_digest)
    bundle = check.Bundle(sealed, review=policy)
    assert bundle.seal != unreviewed.seal
    with pytest.raises(check.Mismatch, match="wrong_pdf_decision"):
        check.run(guest, bundle)
    policy_store = replace(store, pdf_review=Review(by_digest))
    with TestClient(create_app(policy_store), base_url=SITE, client=("127.0.0.1", 12345)) as h:
        view = check.Reader(h, check.Pace(70))
        check.run(view, bundle, originals="all", pdf_pages="all")
        assert view.counts["source_only_denied"] == view.counts["intranet_only"] == 1
        assert view.counts["direct_bindings"] == 5
        assert view.counts["originals"] == 7
        assert view.counts["ocr_pages"] == 0
    put(policy, {allowed: "intranet_only"})
    with pytest.raises(check.Mismatch, match="incomplete_pdf_review"):
        check.Bundle(sealed, review=policy)
