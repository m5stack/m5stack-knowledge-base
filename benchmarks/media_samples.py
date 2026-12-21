"""Frozen public media for the optional embedding study. No KB service or user uploads."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pypdf import PdfReader, PdfWriter

from kb import knowledge, titles
from kb.db import canonical
from ops.product_sync import LIMIT, Bundle, _bytes

from .check_cells import REVISION, SNAPSHOT, fingerprint

FIXTURE = json.loads(Path(__file__).with_name("multimodal-v2.json").read_text(encoding="utf-8"))
HOSTS = {
    "static-cdn.m5stack.com",
    "m5stack.oss-cn-shenzhen.aliyuncs.com",
    "m5stack-doc.oss-cn-shenzhen.aliyuncs.com",
}
MiB = 1024**2


def sha(data):
    return hashlib.sha256(data).hexdigest()


def directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected a private cache outside the repository")
    return path


def read(path, limit):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("Expected a bounded local file")
    return path.read_bytes()


def checked(data, digest):
    if sha(data) != digest:
        raise ValueError("Media changed. Review the source before running the benchmark.")
    return data


def picture_type(data):
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise ValueError("Unrecognized picture")


def fetch_public(path, url, client, limit):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in HOSTS or parsed.query or parsed.fragment:
        raise ValueError("Unexpected source")
    if not path.exists():
        if not client:
            raise ValueError("Missing public asset. Use --fetch to download the frozen sources.")
        data = bytearray()
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                raise ValueError("Public asset unavailable")
            for part in response.iter_bytes(65536):
                data.extend(part)
                if len(data) > limit:
                    raise ValueError("Asset exceeds size limit")
        directory(path.parent)
        with path.open("xb") as output:
            output.write(data)
    return read(path, limit)


def catalog(bundle, root, client=None):
    plan = Bundle.model_validate_json((bundle / "products.json").read_bytes())
    if plan.target != REVISION or fingerprint(plan.pages) != SNAPSHOT:
        raise ValueError("Use the reviewed 661-page catalog")
    names, pictures, videos, rows = {}, {}, {}, []
    for page in plan.pages:
        data = _bytes(bundle, page, LIMIT)
        source = data.decode("utf-8-sig")
        asset = page.model_dump()
        name = titles.document(asset, knowledge.parse(asset, data)).label
        if not titles.public_text(name):
            raise ValueError("Unapproved title")
        names[page.product] = name
        match = re.search(r"<PictureViewer>(.*?)</PictureViewer>", source, re.IGNORECASE | re.DOTALL)
        urls = re.findall(r'<img[^>]*src="(https://[^"]+)"', match[1] if match else "", re.IGNORECASE)
        for index, url in enumerate(list(dict.fromkeys(urls))[:2]):
            path = root / "catalog" / (sha(url.encode()) + ".asset")
            content = fetch_public(path, url, client, 5 * MiB)
            mime = picture_type(content)
            pictures[page.product, index] = (mime, content)
            rows.append((page.product, index, mime, sha(content)))
        clip = re.search(r'https://[^ )"><]+?\.mp4', source, re.IGNORECASE)
        if clip:
            videos[page.product] = clip[0]
    checked(canonical(sorted(rows)).encode(), FIXTURE["images_sha256"])
    return names, pictures, videos


def run(*cmd):
    subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=120)


def prepare_extras(root, originals, movies, client=None):
    """Generate only from the two approved PDFs, exact excerpts and fixed TTS strings."""
    for sheet in FIXTURE["sheets"]:
        path = originals / sheet["pdf"]
        raw = checked(read(path, 10 * MiB), sheet["sha256"])
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages) != sheet["pages"]:
            raise ValueError("Unexpected schematic input")
        for i, page in enumerate(reader.pages, start=1):
            writer = PdfWriter()
            writer.add_page(page)
            out = root / "sheets" / f"{path.stem}-{i}.pdf"
            if not out.exists():
                with out.open("xb") as f:
                    writer.write(f)
        dest = root / "pages" / path.stem
        if not all(
            (root / "pages" / f"{path.stem}-{i + 1}.png").exists() for i in range(len(reader.pages))
        ):
            run("pdftoppm", "-scale-to", "1500", "-png", path, dest)
    for i, row in enumerate(FIXTURE["appearance"]):
        stem = root / "tts" / f"{i:02d}"
        if not stem.with_suffix(".wav").exists():
            run("say", "-v", "Tingting", "-r", "180", "-o", stem.with_suffix(".aiff"), row["text"])
            run(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-i",
                stem.with_suffix(".aiff"),
                "-ar",
                "16000",
                "-ac",
                "1",
                stem.with_suffix(".wav"),
            )
    for i, row in enumerate(FIXTURE["video"]):
        raw = root / "movie" / f"{i:02d}.mp4"
        clip = root / "movie" / f"clip-{i:02d}.mp4"
        checked(fetch_public(raw, movies[row["product"]], client, 110 * MiB), row["source_sha256"])
        if not clip.exists():
            run(
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-threads",
                "2",
                "-protocol_whitelist",
                "file",
                "-n",
                "-ss",
                str(row["offset"]),
                "-i",
                raw,
                "-t",
                "8",
                "-map",
                "0:v:0",
                "-an",
                "-sn",
                "-map_metadata",
                "-1",
                "-vf",
                "fps=3,scale=640:-2",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-crf",
                "24",
                "-movflags",
                "+faststart",
                clip,
            )


def extras(root):
    """Fail before contacting the model if the toolchain produced different bytes."""
    files = {}
    for i, row in enumerate(FIXTURE["appearance"]):
        data = read(root / "tts" / f"{i:02d}.wav", MiB)
        files["voice", i] = ("audio/wav", checked(data, row["wav_sha256"]))
    for i, row in enumerate(FIXTURE["video"]):
        data = read(root / "movie" / f"clip-{i:02d}.mp4", 10 * MiB)
        files["video", row["product"]] = ("video/mp4", checked(data, row["clip_sha256"]))
    sheets = [f"{Path(s['pdf']).stem}-{i + 1}" for s in FIXTURE["sheets"] for i in range(s["pages"])]
    for i, (stem, row) in enumerate(zip(sheets, FIXTURE["drawing"], strict=True)):
        pdf = read(root / "sheets" / f"{stem}.pdf", 10 * MiB)
        png = read(root / "pages" / f"{stem}.png", 10 * MiB)
        files["pdf", i] = ("application/pdf", checked(pdf, row["pdf_sha256"]))
        files["raster", i] = ("image/png", checked(png, row["png_sha256"]))
    return files


def load(args):
    os.umask(0o077)
    if args.work.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Cache must be outside the repository")
    directory(args.work)
    for name in ("catalog", "pages", "sheets", "movie", "tts", "embs"):
        folder = directory(args.work / name)
        if any(p.is_symlink() for p in folder.iterdir()):
            raise ValueError("Unexpected cache link")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=30) as client:
        fetch = client if args.fetch else None
        names, pictures, movies = catalog(args.bundle, args.work, fetch)
        if args.prepare_extras:
            prepare_extras(args.work, args.prepare_extras, movies, fetch)
        return names, pictures, extras(args.work) if args.extras else {}
