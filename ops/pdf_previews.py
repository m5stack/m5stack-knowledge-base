"""Prepare and verify an optional page-image library outside the serving process."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from kb.importer import read_local
from kb.pdf_previews import (
    FORMAT,
    MAX_FRAME,
    METHODS,
    RENDERER,
    Document,
    Library,
    Page,
    edge,
    object_dir,
    require,
    serialize,
    sha,
)
from kb.pdf_review import Review
from ops import media_bundle, media_verify
from ops.media_extract import VERSION
from ops.media_policy import REJECTED


def sources(bundle: Path, review: Review, *, supplement=None):
    """Join inspected originals, extraction receipts and affirmative review decisions."""
    require(bool(review.decisions), "A PDF review file is required")
    selected, omitted, seen = {}, {}, {}
    for part in ("media", "protocol-media", "exceptions", "legacy-media"):
        root = bundle / part
        if part != "media" and not root.exists():
            continue
        manifest, key = media_bundle.manifest(root)
        rows = [v for v in manifest["entries"] if v["kind"] == "pdf" and v["status"] == "ok"]
        if not rows:
            continue
        parsed = json.loads(read_local(bundle, f"text/{key}.json", media_bundle.MANIFEST_LIMIT))
        require(
            parsed["manifest_sha256"] == key and parsed["version"] == VERSION,
            "Wrong PDF extraction report",
        )
        records = {r["sha256"]: r for r in parsed["results"]}
        require(len(records) == len(parsed["results"]), "Duplicate extraction receipt")
        for row in rows:
            digest = row["sha256"]
            if digest in REJECTED or review.decisions.get(digest) != "approved":
                omitted[digest] = "not_approved"
                continue
            receipt = records[digest]
            require(
                receipt["copyable"] is row["copyable"]
                and receipt["encrypted"] is row["encrypted"]
                and type(receipt["pages"]) is int
                and receipt["pages"] == row["pages"],
                "PDF receipt mismatch",
            )
            identity = (
                row["size_bytes"],
                row["pages"],
                row["encrypted"],
                row["copyable"],
                row.get("printable"),
                receipt["method"],
            )
            require(seen.setdefault(digest, identity) == identity, "Inconsistent PDF metadata")
            if row["copyable"] is not True or row.get("printable") is not True:
                omitted[digest] = "restricted"
                continue
            if receipt["method"] not in METHODS or not receipt.get("text_sha256"):
                omitted[digest] = "no_text_receipt"
                continue
            selected.setdefault(digest, (root, row))
    if supplement:
        from ops.media_supplement import load_references

        root, pin = supplement
        primary, _ = media_bundle.manifest(bundle / "media")
        additions, reports, _ = load_references(
            bundle / "products", root, pin, primary["products_sha256"]
        )
        for row in additions:
            if row["kind"] != "pdf":
                continue
            digest = row["sha256"]
            require(digest not in seen and digest not in omitted, "Duplicate localized PDF")
            if digest in REJECTED or review.decisions.get(digest) != "approved":
                omitted[digest] = "not_approved"
                continue
            # A language supplement does not attest print permission. Inspect
            # the pinned original again even if a previous frame pack exists.
            raw = media_bundle.Object(
                root, f"objects/{digest[:2]}/{digest}", digest, row["size_bytes"]
            ).read()
            if not media_verify.pdf(raw, row):
                omitted[digest] = "restricted"
                continue
            media_bundle.verify_text(root, reports, row, {})
            selected[digest] = (root, row)
    require(bool(selected), "No eligible PDF originals")
    return selected, Counter(omitted.values())


def decode(page: Page, data: bytes):
    from PIL import Image

    page.check(data)
    with Image.open(io.BytesIO(data), formats=["WEBP"]) as im:
        require(
            im.size == (page.width, page.height) and im.mode == "RGB" and im.n_frames == 1,
            "Invalid page image",
        )
        im.load()
        return im.tobytes()


def render(page, longest: int) -> tuple[Page, bytes]:
    width, height = page.get_size()
    require(all(math.isfinite(i) and 0 < i <= 100000 for i in (width, height)), "Invalid page extent")
    # Use the unmodified physical page, without interacting with form fields.
    bitmap = page.render(
        scale=min(6.0, (longest - 0.01) / max(width, height)),
        may_draw_forms=False,
        draw_annots=True,
        rev_byteorder=True,
    )
    try:
        im = bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()
    require(max(im.size) <= longest, "Page exceeded render limit")
    out = io.BytesIO()
    im.save(out, "WEBP", lossless=True, quality=90, method=2)
    data = out.getvalue()
    require(len(data) <= MAX_FRAME, "Rendered page exceeds delivery limit")
    result = Page(width=im.width, height=im.height, size_bytes=len(data), sha256=sha(data))
    require(decode(result, data) == im.tobytes(), "Page changed in transit through encoder")
    return result, data


def write(path, data):
    with path.open("xb") as f:
        f.write(data)


def prepare(job):
    target, root, row = job
    digest = row["sha256"]
    raw = read_local(root, f"objects/{digest[:2]}/{digest}", media_bundle.NORMAL)
    require(len(raw) == row["size_bytes"] and sha(raw) == digest, "PDF original changed")
    media_verify.pdf(raw, row)
    return digest, _render_pdf(target, digest, raw)


def _render_pdf(target, digest, raw):
    import pypdfium2 as pdfium

    dest = object_dir(target, digest)
    dest.mkdir(parents=True)
    pages = []
    with pdfium.PdfDocument(raw) as doc:
        permissions = pdfium.raw.FPDF_GetDocUserPermissions(doc)
        require(permissions & 16 and permissions & 4, "Copy and print permission required")
        for index in range(len(doc)):
            page = doc[index]
            try:
                meta, data = render(page, edge(len(doc)))
            finally:
                page.close()
            write(dest / f"{index + 1}.webp", data)
            pages.append(meta)
    return Document(size_bytes=len(raw), pages=pages)


def verify(path, expected):
    library = Library.load(path, expected)
    files = pages = total = 0
    for digest, doc in library.index.documents.items():
        files += 1
        for index in range(len(doc.pages)):
            page, raw = library.frame(digest, index + 1)
            decode(page, raw)
            pages += 1
            total += page.size_bytes
    return {"manifest_sha256": expected, "documents": files, "pages": pages, "frame_bytes": total}


def build(bundle: Path, dest: Path, review: Review, workers=2, *, reuse=None, supplement=None):
    require(
        not dest.exists() and not dest.is_symlink() and dest.parent.is_dir(), "Use a fresh output path"
    )
    require(1 <= workers <= 6, "Choose 1 to 6 workers")
    selected, omitted = sources(bundle, review, supplement=supplement)
    documents = {}
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".preview-") as folder:
        root = Path(folder)
        jobs = []
        for digest, (source, row) in sorted(selected.items()):
            prior = reuse.index.documents.get(digest) if reuse else None
            if prior:
                require(
                    prior.size_bytes == row["size_bytes"] and len(prior.pages) == row["pages"],
                    "Original and prior page count disagree",
                )
                raw = read_local(source, f"objects/{digest[:2]}/{digest}", media_bundle.NORMAL)
                require(
                    sha(raw) == digest and len(raw) == prior.size_bytes, "Reused PDF original changed"
                )
                target = object_dir(root, digest)
                target.mkdir(parents=True)
                for index in range(1, len(prior.pages) + 1):
                    _, data = reuse.frame(digest, index)
                    write(target / f"{index}.webp", data)
                documents[digest] = prior.model_dump()
            else:
                jobs.append((root, source, row))
        print(
            json.dumps({"eligible": len(selected), "render": len(jobs), "omitted": omitted}), flush=True
        )
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for digest, document in pool.map(prepare, jobs):
                documents[digest] = document.model_dump()
                if len(documents) % 25 == 0:
                    print(json.dumps({"completed": len(documents), "total": len(selected)}), flush=True)
        require(documents.keys() == selected.keys(), "Incomplete page library")
        manifest = serialize({"format": FORMAT, "renderer": RENDERER, "documents": documents})
        path = root / "previews.json"
        write(path, manifest)
        summary = verify(path, sha(manifest))
        require(not dest.exists() and not dest.is_symlink(), "Preview path is in use")
        root.rename(dest)
    return {**summary, "reused": len(selected) - len(jobs), "omitted": omitted}


def extend_handbook(folder, expected, dest, review, products):
    """Combine the pinned product-only library with this exact handbook edition."""
    from ops.handbook_bundle import load_bundle, read_page

    require(not dest.exists() and not dest.is_symlink(), "Preview path is in use")
    edition = load_bundle(folder)
    require(edition.target == expected, "Handbook snapshot changed")
    decisions = review.decisions or {}
    omitted = Counter()
    documents = {}
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".preview-") as stage:
        root = Path(stage)
        for digest, document in products.index.documents.items():
            require(
                decisions.get(digest) == "approved" and digest not in REJECTED,
                "Rebuild product previews after a policy change",
            )
            target = object_dir(root, digest)
            target.mkdir(parents=True)
            for n in range(1, len(document.pages) + 1):
                _, raw = products.frame(digest, n)
                write(target / f"{n}.webp", raw)
            documents[digest] = document.model_dump()
        for page in edition.pages:
            if page.role != "manual":
                continue
            digest = page.sha256
            require(digest not in documents, "Duplicate manual in handbook")
            if digest in REJECTED or decisions.get(digest) != "approved":
                omitted["not_approved"] += 1
                continue
            if page.media.method not in METHODS or not page.media.text_sha256:
                omitted["no_text_receipt"] += 1
                continue
            raw = read_page(folder, page)
            inspection = {"pages": page.media.pages, "encrypted": False, "copyable": True}
            if not media_verify.pdf(raw, inspection):
                omitted["restricted"] += 1
                continue
            documents[digest] = _render_pdf(root, digest, raw).model_dump()
        data = serialize({"format": FORMAT, "renderer": RENDERER, "documents": documents})
        path = root / "previews.json"
        write(path, data)
        summary = verify(path, sha(data))
        require(not dest.exists() and not dest.is_symlink(), "Preview path is in use")
        root.rename(dest)
    return {**summary, "reused": len(products.index.documents), "omitted": dict(omitted)}


def local_path(path: Path):
    # Canonicalize parents (e.g. macOS /tmp), never follow the final entry.
    require(path.name not in ("", ".", ".."), "Expected a filename")
    return path.parent.resolve(strict=True) / path.name


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("build", allow_abbrev=False)
    create.add_argument("bundle", type=Path)
    create.add_argument("output", type=Path)
    create.add_argument("--review-file", required=True, type=Path)
    create.add_argument("--workers", type=int, default=2)
    create.add_argument("--reuse", type=Path)
    create.add_argument("--reuse-sha256")
    create.add_argument("--supplement", type=Path)
    create.add_argument("--supplement-sha256")
    extra = sub.add_parser("handbook", allow_abbrev=False)
    extra.add_argument("bundle", type=Path)
    extra.add_argument("output", type=Path)
    extra.add_argument("--target", required=True)
    extra.add_argument("--review-file", required=True, type=Path)
    extra.add_argument("--products", required=True, type=Path)
    extra.add_argument("--products-sha256", required=True)
    validate = sub.add_parser("verify", allow_abbrev=False)
    validate.add_argument("manifest", type=Path)
    validate.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.action == "verify":
        summary = verify(local_path(args.manifest), args.sha256)
    elif args.action == "handbook":
        summary = extend_handbook(
            local_path(args.bundle),
            args.target,
            local_path(args.output),
            Review.load(local_path(args.review_file)),
            Library.load(local_path(args.products), args.products_sha256),
        )
    else:
        require(
            bool(args.reuse) == bool(args.reuse_sha256), "Reuse requires both a manifest and its digest"
        )
        prior = Library.load(local_path(args.reuse), args.reuse_sha256) if args.reuse else None
        require(
            bool(args.supplement) == bool(args.supplement_sha256),
            "Use both the localized supplement and its digest",
        )
        supplement = None
        if args.supplement:
            source = local_path(args.supplement)
            require(source.is_dir() and not source.is_symlink(), "Expected a supplement directory")
            supplement = source, args.supplement_sha256
        summary = build(
            args.bundle.resolve(),
            local_path(args.output),
            Review.load(args.review_file.resolve()),
            args.workers,
            reuse=prior,
            supplement=supplement,
        )
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
