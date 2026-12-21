"""Build a separate non-previewable subset for validated product GIFs over 64 MiB."""

from __future__ import annotations

import argparse
import io
import json
import os
import time
from pathlib import Path

from kb.importer import read_local
from ops.product_media import describe, dump, encoded, inventory, sha
from ops.product_media_io import (
    INVENTORY_LIMIT,
    LIMIT,
    _dir,
    _file,
    _metadata,
    _sidecar,
    _write,
    read_object,
    require,
)

MAX_GIF = 100 * 1024**2


def gif_metadata(body):
    """Decode one frame at a time for validation only. Do not generate previews."""
    from PIL import Image

    require(
        body.startswith((b"GIF87a", b"GIF89a")) and body.endswith(b";"), "Invalid GIF header or trailer"
    )
    deadline = time.monotonic() + 30
    with Image.open(io.BytesIO(body), formats=["GIF"]) as image:
        width, height = image.size
        require(0 < width * height <= 16_000_000, "GIF dimensions exceed limit")
        n = duration = area = 0
        while True:
            try:
                image.seek(n)
            except EOFError:
                break
            require(time.monotonic() <= deadline, "GIF validation timed out")
            require(n < 256 and width * height * (n + 1) <= 512_000_000, "GIF frame budget exceeded")
            require(image.size == (width, height) and len(image.tile) == 1, "Unexpected GIF frame")
            left, top, right, bottom = image.tile[0][1]
            require(
                0 <= left < right <= width and 0 <= top < bottom <= height, "Invalid GIF frame extent"
            )
            area += (right - left) * (bottom - top)
            duration += image.info.get("duration", 0)
            image.load()
            n += 1
        require(n > 0 and time.monotonic() <= deadline, "Invalid or slow GIF")
    return {
        "mime": "image/gif",
        "width": width,
        "height": height,
        "frames": n,
        "total_pixels": width * height * n,
        "encoded_pixels": area,
        "duration_ms": duration,
        "auto_preview": False,
        "validation": "gif_frames",
    }


def package(products, media, out, expected, verify=False, manifest_sha256=None):
    source = inventory(products)
    if manifest_sha256 is not None:
        require(
            verify and sha(read_local(out, "manifest.json", INVENTORY_LIMIT)) == manifest_sha256,
            "Unexpected restricted manifest digest",
        )
    main = read_local(media, "manifest.json", INVENTORY_LIMIT)
    require(sha(main) == expected, "Wrong parent manifest digest")
    original = json.loads(main)
    require(original | {"entries": source["entries"]} == source, "Wrong parent product bundle")
    require(
        sha(read_local(media, "inventory.json", INVENTORY_LIMIT)) == sha(encoded(source)),
        "Wrong inventory",
    )
    selected = []
    for row, src in zip(original["entries"], source["entries"], strict=True):
        if row.get("reason") != "too_large" or not src["filename"].lower().endswith(".gif"):
            continue
        require(
            row == src | {"status": "invalid", "reason": "too_large"} and src["status"] == "pending",
            "Unbound GIF",
        )
        selected.append(src)
    require(selected, "No oversized GIFs found")
    if not verify:
        out.mkdir(mode=0o700, exist_ok=False)
        _dir(out / "objects")
    rows = []
    review = media / ".review"
    for src in selected:
        key = sha((source["source_rev"] + "\0" + src["url"]).encode())
        record = json.loads(read_local(review, "items/" + key + ".json", 4096))
        require(record["reason"] == "too_large" and record["source_key"] == key, "Wrong review record")
        h = record["sha256"]
        body = read_object(out if verify else review, h, MAX_GIF)
        require(LIMIT < len(body) == record["size_bytes"], "Not an oversized GIF")
        attrs = gif_metadata(body)
        rows.append(
            src
            | _metadata(
                src["url"], source["source_rev"], attrs, h, len(body), record["fetched_utc"], ""
            )
        )
        if not verify:
            dest = _file(out, h)
            _dir(dest.parent)
            if not dest.exists():
                _write(dest, body)
            read_object(out, h, MAX_GIF)
    data = source | {"entries": selected}
    report = source | {"entries": rows}
    summary = {
        "parent_manifest_sha256": expected,
        "inventory_sha256": sha(encoded(data)),
        "manifest_sha256": sha(encoded(report)),
        **describe(report),
    }
    for name, payload in (
        ("inventory.json", data),
        ("manifest.json", report),
        ("summary.json", summary),
    ):
        if not verify:
            dump(out, name, payload)
        require(
            read_local(out, name, INVENTORY_LIMIT) == encoded(payload), "Oversize manifest mismatch"
        )
        _sidecar(out, name, sha(encoded(payload)))
    return summary


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("products", "media", "out"):
        p.add_argument(name, type=Path)
    p.add_argument("--expect", required=True, help="approved parent manifest SHA-256")
    p.add_argument("--manifest-sha256", help="approved restricted GIF manifest SHA-256")
    p.add_argument("--verify", action="store_true")
    args = p.parse_args()
    print(
        json.dumps(
            package(args.products, args.media, args.out, args.expect, args.verify, args.manifest_sha256)
        )
    )


if __name__ == "__main__":
    main()
