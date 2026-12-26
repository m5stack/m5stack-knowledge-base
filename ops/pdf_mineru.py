"""Operator-only MinerU V4 pass. No outbound calls from ingestion or retrieval."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from kb import originals, pdf_hints, review_policy
from kb.db import Store
from ops import pdf_public

API = "https://mineru.net/api/v4/"
OSS = "mineru.oss-cn-shanghai.aliyuncs.com"
CDN = "cdn-mineru.openxlab.org.cn"
MODEL = "vlm"


def eligible(store, rows):
    """Every live reference must be a reviewed public product PDF."""
    if not rows:
        return False
    digest = rows[0]["sha256"]
    return (store.pdf_review.decisions or {}).get(digest) == "approved" and all(
        a["sha256"] == digest
        and a["ext"] == "pdf"
        and a.get("source") == "product-media"
        and (
            a.get("evidence_collection") in {"products-docs", "product-protocols", "pdf-extractions"}
            or a.get("product_sources")
        )
        and a["collection"] in {"datasheets", "product-pdfs", "schematics"}
        and a["availability"] == "available"
        and a["parse_status"] == "ready"
        and not a.get("distribution_notice")
        and 0 < a["size_bytes"] <= store.max_bytes
        and (a.get("media") or {}).get("method") in {"text", "ocr", "mixed"}
        and 1 <= a["media"].get("pages", 0) <= 8192
        and a["media"]["pages"] == rows[0]["media"]["pages"]
        for a in rows
    )


def _public(store, db, rows):
    # Corrected references have lost the blob binding. They cannot provide
    # evidence, and they must never become the group's representative.
    active = [a for a in rows if a.get("sha256")]
    if eligible(store, active):
        return next((a for a in active if pdf_public.linked(store, db, a)), None)
    return None


def inventory(store, db):
    review_policy.require_loaded(store, db)
    groups = defaultdict(list)
    for row in db.execute(
        originals.ASSET
        + """AND d.current_revision=a.revision
        AND a.sha256 IN (SELECT a.sha256 FROM assets a JOIN documents d USING(doc_id)
        WHERE d.deleted_at IS NULL AND d.current_revision=a.revision AND d.path LIKE '%.pdf')"""
    ):
        groups[row["sha256"]].append(store.serving_asset(originals.as_asset(row)))
    return {h: a for h, g in groups.items() if (a := _public(store, db, g))}


def plan(candidates, dest, budget):
    def priority(a):
        m = a["media"]
        return (not m.get("ocr_pages"), m.get("role") != "manual", m["pages"], a["sha256"])

    selected = []
    for a in sorted(candidates.values(), key=priority):
        m = a["media"]
        if m["pages"] < 2 and not m.get("ocr_pages"):
            continue
        if (dest / (a["sha256"] + ".json")).exists() or m["pages"] > budget:
            continue
        selected.append(a)
        budget -= m["pages"]
    return selected


def api(client, key, endpoint, payload=None):
    response = client.request(
        "POST" if payload else "GET",
        API + endpoint,
        headers={"Authorization": "Bearer " + key},
        **({"json": payload} if payload else {}),
    )
    if response.status_code != 200:
        raise ValueError("MinerU request failed")
    result = response.json()
    if result.get("code") != 0:
        raise ValueError("MinerU rejected request")
    return result["data"]


def checked(url, *hosts):
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc not in hosts or not u.path.startswith("/"):
        raise ValueError("Invalid storage location")
    return url


def output(client, url, count):
    raw = bytearray()
    with client.stream("GET", checked(url, CDN, OSS)) as r:
        if r.status_code != 200:
            raise ValueError("Download failed")
        for chunk in r.iter_bytes(64 * 1024):
            if len(raw) + len(chunk) > pdf_hints.MAX_ZIP:
                raise ValueError("Result too large")
            raw.extend(chunk)
    return pdf_hints.unpack(bytes(raw), count)


def persist(dest, asset, hints):
    h = asset["sha256"]
    data = {"sha256": h, "pages": asset["media"]["pages"], "model": MODEL, "hints": hints}
    tmp = dest / (h + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, dest / (h + ".json"))


# VLM enforcement can be lower than the API-wide file limit.
PART_PAGES = 200


def _piece(body, pages, start):
    if not 0 <= start < pages or start % PART_PAGES:
        raise ValueError("Invalid page offset")
    if pages <= PART_PAGES:
        return body
    import pypdfium2 as pdfium

    stream = io.BytesIO()
    with pdfium.PdfDocument(body) as source, pdfium.PdfDocument.new() as part:
        if len(source) != pages:
            raise ValueError("Original page count changed")
        indices = list(range(start, min(pages, start + PART_PAGES)))
        part.import_pages(source, pages=indices)
        if len(part) != len(indices):
            raise ValueError("Wrong split length")
        part.save(stream)
    return stream.getvalue()


def _start(key):
    if not re.fullmatch(r"d[0-9]+(?:p[0-9]+)?", key):
        raise ValueError("Invalid upload id")
    return int(key.partition("p")[2] or 0)


def batch(client, key, store, assets, dest):
    pending = {
        f"d{i}" + (f"p{n}" if n else ""): a
        for i, a in enumerate(assets)
        for n in range(0, a["media"]["pages"], PART_PAGES)
    }
    data = api(
        client,
        key,
        "file-urls/batch",
        {
            "files": [{"name": k + ".pdf", "data_id": k} for k in pending],
            "model_version": MODEL,
            "enable_table": True,
        },
    )
    batch_id = data["batch_id"]
    if not re.fullmatch("[a-zA-Z0-9-]{10,80}", batch_id) or len(data["file_urls"]) != len(pending):
        raise ValueError("Invalid MinerU batch")
    sent = {}
    for (name, a), url in zip(pending.items(), data["file_urls"], strict=True):
        h = a["sha256"]
        with store.connect() as db:
            review_policy.require_loaded(store, db)
            matches = [
                store.serving_asset(originals.as_asset(row))
                for row in db.execute(
                    originals.ASSET + "AND a.revision=d.current_revision AND a.sha256=?", (h,)
                )
            ]
            if (
                not (current := _public(store, db, matches))
                or current["media"]["pages"] != a["media"]["pages"]
            ):
                raise ValueError("Review changed")
            body = originals.blob_path(store, h).read_bytes()
        if (
            len(body) != a["size_bytes"]
            or hashlib.sha256(body).hexdigest() != h
            or client.put(
                checked(url, OSS), content=_piece(body, a["media"]["pages"], _start(name))
            ).status_code
            != 200
        ):
            raise ValueError("Upload failed")
        sent[name] = h
        tmp = dest / "pending.tmp"
        tmp.write_text(json.dumps({"batch": batch_id, "keys": sent}))
        os.replace(tmp, dest / "pending.json")
    print("submitted", len(assets), flush=True)
    collect(client, key, batch_id, pending, dest)


def collect(client, key, batch_id, pending, dest):
    if not re.fullmatch("[a-zA-Z0-9-]{10,80}", batch_id):
        raise ValueError("Invalid batch")
    failed = 0
    pieces = defaultdict(dict)
    for _ in range(150):
        time.sleep(6)
        state = api(client, key, "extract-results/batch/" + batch_id)
        for part in state["extract_result"]:
            k = part.get("data_id")
            if k not in pending or part["state"] not in {"done", "failed"}:
                continue
            if part["state"] == "failed":
                failed += 1
                pending.pop(k)
                continue
            if part.get("file_name") != k + ".pdf":
                raise ValueError("Failed or mismatched result")
            a = pending.pop(k)
            pages = a["media"]["pages"]
            start = _start(k)
            count = min(PART_PAGES, pages - start)
            hints = output(client, part["full_zip_url"], count)
            chunks = pieces[a["sha256"]]
            chunks[start] = hints
            if set(chunks) == set(range(0, pages, PART_PAGES)):
                persist(
                    dest,
                    a,
                    {
                        offset + n: items
                        for offset, chunk in chunks.items()
                        for n, items in chunk.items()
                    },
                )
        if not pending:
            (dest / "pending.json").unlink()
            print("batch done, failed", failed, flush=True)
            return
    raise ValueError("Timed out")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--pages", type=int, required=True)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    store = Store.from_env()
    with store.connect() as db:
        selected = plan(inventory(store, db), args.cache, args.pages)
    print("files", len(selected), "pages", sum(a["media"]["pages"] for a in selected), flush=True)
    state = args.cache / "pending.json"
    if not args.apply or not (selected or state.exists()):
        return
    f = args.token_file
    if (
        not f
        or not stat.S_ISREG(f.lstat().st_mode)
        or f.stat().st_mode & 0o077
        or f.stat().st_uid != os.getuid()
    ):
        parser.error("Expected a private token file")
    key = f.read_text().strip()
    if not key or not key.isascii() or any(c.isspace() for c in key):
        parser.error("Invalid token file")
    args.cache.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(timeout=65, trust_env=False, follow_redirects=False) as client:
            if state.exists():
                prev = json.loads(state.read_text())
                with store.connect() as db:
                    candidates = inventory(store, db)
                pending = {k: candidates[h] for k, h in prev["keys"].items()}
                collect(client, key, prev["batch"], pending, args.cache)
                return
            for pos in range(0, len(selected), 24):
                batch(client, key, store, selected[pos : pos + 24], args.cache)
    except (
        httpx.HTTPError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        # Even HTTP exceptions can include signed URLs and temporary storage keys.
        raise SystemExit("MinerU batch stopped: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()
