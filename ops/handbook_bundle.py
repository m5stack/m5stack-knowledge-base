"""Build a sanitized update without giving a public reader access to the acquisition tree.

The acquisition and the two decision files are pinned separately. No attachment
URL, tag from a spreadsheet, or HTML string becomes a file location on the server.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from kb import handbook, pdf_text
from kb import handbook_safety as safety
from kb import handbook_source as acquire
from kb.access import Model, Short
from kb.db import canonical, digest
from kb.handbook import Binding, Hash, Positive, Provenance, Token
from kb.handbook_render import key, require
from kb.manual_identity import fingerprint
from kb.manual_review import load_decisions, resolve
from kb.originals import Media
from ops import media_extract


class Page(Model):
    path: str
    title: Short
    family: Short
    role: handbook.Role
    aliases: list[Short] = Field(default_factory=list, max_length=50)
    locale: Literal["zh_CN"] = "zh_CN"
    sha256: Hash
    size: Positive
    original_sha256: Hash | None = None
    handbook: Provenance
    media: Media | None = None

    @property
    def kind(self):
        return {"manual": "datasheet", "illustration": "image"}.get(self.role, "document")


class ArchiveNote(Model):
    """Operator-written plain text, never an archive member or download instruction."""

    slug: Token
    revision: Positive
    markdown: str = Field(min_length=10, max_length=16_384)


class ArchiveReview(Model):
    format: Literal["handbook-notes-v1"]
    decision: Literal["lan_only"]
    source_key: str = Field(pattern=r"^page-[a-f0-9]{24}$")
    source_sha256: Hash
    archive_sha256: Hash
    notes: list[ArchiveNote] = Field(min_length=1, max_length=64)


class Manual(Model):
    key: str = Field(pattern=r"^manual-[a-f0-9]{24}$")
    page_key: str = Field(pattern=r"^chip-[a-f0-9]{24}$")
    status: Literal["ready", "pending", "mismatch"]
    sha256: str = Field(pattern=r"^([a-f0-9]{64})?$")
    pages: int = Field(ge=0, le=pdf_text.MAX_PAGES, strict=True)
    bytes: int = Field(ge=0, le=32 * 1024**2, strict=True)

    @model_validator(mode="after")
    def stored(self):
        if (self.status == "ready") != bool(self.sha256 and self.pages and self.bytes):
            raise ValueError("Manual status conflicts with source")
        if self.status != "ready" and (self.sha256 or self.pages or self.bytes):
            raise ValueError("Unresolved identifier has a binary")
        return self


class Edition(Model):
    format: Literal["handbook-v1"] = "handbook-v1"
    acquisition: Hash
    approvals: Hash
    images: Hash
    pages: list[Page] = Field(min_length=1, max_length=10000)
    manuals: list[Manual] = Field(max_length=10000)
    skipped: dict[Short, int]

    def identity(self):
        return digest(canonical(self.model_dump(mode="json", include=set(Edition.model_fields))))


class Bundle(Edition):
    parents: list[Hash] = Field(max_length=1)
    target: Hash

    @model_validator(mode="after")
    def receipts(self):
        if self.target != self.identity():
            raise ValueError("Snapshot does not match content")
        ids = [p.handbook.key for p in self.pages]
        tests = [t.test_id for p in self.pages for t in p.handbook.tests]
        media = [p.sha256 for p in self.pages if p.media]
        for keys in (ids, tests, media, [p.path for p in self.pages], [m.key for m in self.manuals]):
            if len(keys) != len(set(keys)):
                raise ValueError("Duplicate handbook identity")
        origins = {(m.page_key, m.key) for m in self.manuals}
        links = set()
        binaries = {p.handbook.key: p for p in self.pages if p.media}
        owners = set()
        for p in self.pages:
            for binding in p.handbook.bindings:
                if binding.key.startswith("manual-"):
                    links.add((p.handbook.key, binding.key))
                if binding.action == "new":
                    if binding.key not in binaries or binding.sha256 != binaries[binding.key].sha256:
                        raise ValueError("Unmatched original")
                    owners.add(binding.key)
                if binding.key.startswith("image-") and binding.action != "new":
                    raise ValueError("Missing local illustration")
        if set(binaries) != owners or origins != links:
            raise ValueError("Incomplete attachment coverage")
        return self


def _read(folder, filename, expected=None, maximum=32 * 1024**2):
    root = folder.resolve(strict=True)
    path = root / filename
    if (
        root not in path.parents
        or path.resolve(strict=True) != path
        or not path.is_file()
        or path.stat().st_size > maximum
    ):
        raise ValueError("Invalid bundle path")
    data = path.read_bytes()
    if expected is not None and acquire.digest(data) != expected:
        raise ValueError("Changed input")
    return data


def read_page(folder, page):
    raw = _read(folder, "objects/" + page.sha256, page.sha256)
    require(len(raw) == page.size, "size_changed")
    if page.media is None:
        text = raw.decode()
        require("\r" not in text and "\0" not in text, "invalid_markdown")
        lines = text.split("\n")
        if not lines or lines[0] != "# " + page.title:
            raise ValueError("Page title changed")
        statuses = {"confirmed": "已确认", "review": "待确认", "unreviewed": "待核对"}
        for point in page.handbook.tests:
            rows = lines[point.line_start - 1 : point.line_end]
            if (
                len(rows) != 3 + int(point.important)
                or not rows[0].startswith("## ")
                or not rows[1].startswith("判定标准：")
                or (point.important and rows[2] != "重点测试项")
                or rows[-1] != "审核状态：" + statuses[page.handbook.status]
            ):
                raise ValueError("Test coordinates changed")
    return raw


def read_text(folder, page):
    sha = page.media.text_sha256
    raw = _read(folder, "objects/" + sha, sha)
    pdf_text.decode(raw, page.sha256, page.media.model_dump())
    return raw


def _check_image(page, raw, decisions):
    row = decisions.get(page.sha256, {})
    require(
        row.get("status") == "approved"
        and row.get("scope") == "lan_only"
        and row.get("sha256") == page.sha256
        and row.get("bytes") == page.size
        and row.get("truncated", False) == page.handbook.truncated
        and row.get("size") == [page.media.width, page.media.height]
        and raw.startswith(b"\x89PNG\r\n\x1a\n")
        and raw[12:16] == b"IHDR"
        and int.from_bytes(raw[16:20], "big") == page.media.width
        and int.from_bytes(raw[20:24], "big") == page.media.height
        and raw.endswith(b"IEND\xaeB\x60\x82"),
        "unapproved_image",
    )


def image_rules(data):
    review = acquire._json(data)
    require(review["decision"] == "lan_only" and isinstance(review["images"], dict), "missing_images")
    return review["images"]


def load_bundle(folder):
    raw = _read(folder, "bundle.json")
    bundle = Bundle.model_validate(acquire._json(raw))
    require(raw == canonical(bundle.model_dump(mode="json")).encode(), "noncanonical_bundle")
    images = image_rules(_read(folder, "images.json", bundle.images))
    for page in bundle.pages:
        if page.role == "illustration":
            _check_image(page, read_page(folder, page), images)
        if page.media and page.media.text_sha256:
            read_text(folder, page)
    return bundle


def _store(folder, raw):
    sha = acquire.digest(raw)
    dest = folder / "objects" / sha
    if dest.exists():
        require(dest.read_bytes() == raw, "digest_collision")
    else:
        acquire._put(dest, raw)
    return sha


def _page(row, data, mentions, bindings):
    meta = row["meta"]

    def label(value):
        return safety.sanitize_label(value, mentions=mentions)

    original = acquire.digest(data)
    data, _ = safety.sanitize(row, data, mentions=mentions)
    role = handbook.ROLES[row["kind"]]
    title = label(row["title"])
    categories = {"sources": "原始参考", "skills": "工具与技能", "home": "概览"}
    group = (
        meta.get("group")
        or meta.get("category")
        or meta.get("topic_title")
        or categories.get(row["topic"], "综合")
    )
    aliases = [
        label(meta[k]) for k in ("name", "model", "interface", "stage", "testing_stage") if meta.get(k)
    ]
    tests = []
    for t in meta.get("tests", []):
        require(t["status"] == row["status"], "inconsistent_review")
        point = {k: t[k] for k in ("seq", "anchor", "revision", "important", "line_start", "line_end")}
        tests.append({"test_id": t["id"], **point})
    evidence = Provenance(
        key=row["key"],
        route=row["path"],
        anchor=row["anchor"] or None,
        status=row["status"],
        revision=row["revision"],
        tests=tests,
        bindings=bindings,
        code=label(meta["code"]) if meta.get("code") else None,
        scope=label(meta["scope"]) if meta.get("scope") else None,
    )
    return Page(
        path=f"{role}/{evidence.key}.md",
        title=title,
        role=role,
        family=label(group),
        aliases=list(dict.fromkeys(aliases)),
        sha256=acquire.digest(data),
        size=len(data),
        original_sha256=original if original != acquire.digest(data) else None,
        handbook=evidence,
    ), data


def _binary(folder, source, ref, sha, title, role, token, **media):
    name = ref["filename"]
    require(re.fullmatch(r"[\w.-]{1,196}", name, re.ASCII), "invalid_attachment")
    provenance = Provenance(
        key=token,
        route=source["path"],
        anchor=source["anchor"] or None,
        status="published",
        revision=1,
        truncated=media.pop("truncated", False),
    )
    return Page(
        path=f"{role}/{token}/{name}",
        title=title,
        family="芯片手册" if role == "manual" else "附图",
        role=role,
        aliases=[ref["model"]] if role == "manual" else [],
        sha256=sha,
        size=ref["bytes"],
        media=Media(filename=name, role=role, link_sha256=digest(ref["path"]), **media),
        handbook=provenance,
    )


def _pdf(source, folder, row, raw):
    # Only an offline, explicitly approved owner can introduce a new binary.
    sha = row["sha256"]
    receipt = fingerprint(source.absolute() / "blobs" / sha, sha, render=False)
    require(
        receipt["page_count"] == row["pages"]
        and not {"script", "non_page_content"}.intersection(receipt["warnings"]),
        "review_pdf",
    )
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        proof = media_extract.produce(
            raw, {**row, "copyable": receipt["copyable"], "encrypted": False}, None, Path(tmp)
        )
        if proof.get("text_sha256"):
            data = (Path(tmp) / "objects" / sha[:2] / (sha + ".json.gz")).read_bytes()
            require(_store(folder, data) == proof["text_sha256"], "changed_text")
    return {k: v for k, v in proof.items() if k in ("method", "pages", "text_sha256")}


def _source_blob(folder, row):
    sha = row["sha256"]
    require(acquire._SHA.fullmatch(sha), "invalid_digest")
    raw = _read(folder, "blobs/" + sha, sha)
    require(len(raw) == row["bytes"], "source_size_changed")
    return raw


def _notes(folder, snap, evidence, originals, labels, review):
    # A different edition or attachment always requires a new review. The
    # publisher gets only the approved text. It never opens or executes a ZIP.
    parent = evidence.get(review.source_key)
    require(
        parent and parent["kind"] == "page" and parent["sha256"] == review.source_sha256,
        "changed_note_source",
    )
    archives = {
        row["path"]
        for row in snap["assets"]
        if row["page_key"] == review.source_key
        and row["kind"] == "archive"
        and row["status"] == "reference"
    }
    require(len(archives) == 1, "ambiguous_archive")
    text = originals[review.source_key].decode()
    require(
        re.search(r"(?<![a-fA-F0-9])" + re.escape(review.archive_sha256) + r"(?![a-fA-F0-9])", text),
        "archive_digest_not_listed",
    )
    notes = [item.markdown.encode() for item in review.notes]
    labels = labels | safety.collect_mentions(notes)
    seen = {raw.partition(b"\n")[2].strip() for raw in originals.values()}
    for item, raw in zip(review.notes, notes, strict=True):
        title, _, body = item.markdown.partition("\n")
        require(
            title.startswith("# ")
            and title[2:].strip()
            and body.strip()
            and not re.search(
                r"(?im)\r|^# |<[/a-z!]|!\[|\]\(|^\s*(?:\x60{3}|~{3})|(?:https?|file|data):", body
            )
            and not re.search(r"<|>|\[|\]|\r|(?:https?|file|data):", title, re.IGNORECASE),
            "invalid_note",
        )
        require(safety.sanitize({}, raw, mentions=labels)[0] == raw, "note_needs_redaction")
        require(body.strip().encode() not in seen, "duplicate_note")
        seen.add(body.strip().encode())
        token = key("page", f"note:{review.source_key}:{item.slug}")
        data = (
            f"{title}\n\n仅限内网查阅。工具包整理稿，待复核。\n\n{body.strip()}\n\n"
            f"来源包 SHA-256：{review.archive_sha256}\n"
        ).encode()
        yield Page(
            path=f"reference/{token}.md",
            title=title[2:],
            role="reference",
            family="工具包说明",
            handbook=Provenance(
                key=token, route=parent["path"], status="review", revision=item.revision
            ),
            sha256=_store(folder, data),
            size=len(data),
        )


def _build(source, folder, snap, images, plans, notes=None):
    pages = []
    evidence = {r["key"]: r for r in snap["pages"]}
    require(len(evidence) == len(snap["pages"]), "duplicate_source")
    originals = {k: _source_blob(source, r) for k, r in evidence.items()}
    labels = safety.collect_mentions(originals.values())

    def clean(text):
        return safety.sanitize_label(text, mentions=labels)

    refs = defaultdict(list)
    seen = {}
    ignored = Counter()
    for row in snap["assets"]:
        if row["kind"] in {"archive", "workbook"} and row["status"] == "reference":
            ignored[row["kind"]] += 1
            continue
        require(row["kind"] == "image" and row["status"] == "ready", "unsupported_attachment")
        raw = _source_blob(source, row)
        sha = _store(folder, raw)
        if sha not in seen:
            token = key("image", row["path"])
            proof = images.get(sha, {})
            require(len(proof.get("size", [])) == 2, "image_needs_review")
            width, height = proof["size"]
            title = "附图 · " + clean(row["filename"])
            page = _binary(
                folder,
                evidence[row["page_key"]],
                row,
                sha,
                title,
                "illustration",
                token,
                method="image",
                width=width,
                height=height,
                truncated=proof.get("truncated", False),
            )
            _check_image(page, raw, images)
            pages.append(page)
            seen[sha] = Binding(key=token, title=title, action="new", sha256=sha, source_sha256=sha)
        if seen[sha] not in refs[row["page_key"]]:
            refs[row["page_key"]].append(seen[sha])
    for row in snap["manuals"]:
        plan = plans[row["key"]]
        require(plan["action"] != "review", "manual_needs_review")
        if row["status"] == "ready":
            raw = _source_blob(source, row)
        title = clean(row["name"])
        refs[row["page_key"]].append(
            Binding(
                key=row["key"],
                title=title,
                action=plan["action"],
                source_sha256=plan["source_sha256"] or None,
                sha256=plan["sha256"] or None,
            )
        )
        if plan["action"] == "new":
            data = _pdf(source, folder, row, raw)
            sha = _store(folder, raw)
            pages.append(
                _binary(
                    folder,
                    evidence[row["page_key"]],
                    dict(row, model=clean(row["model"])),
                    sha,
                    clean(row["model"]) + " · " + title,
                    "manual",
                    row["key"],
                    **data,
                )
            )
    require(set(refs) <= set(evidence), "unattached_file")
    for token, row in evidence.items():
        page, raw = _page(row, originals[token], labels, refs[token])
        _store(folder, raw)
        pages.append(page)
    if notes is not None:
        pages.extend(_notes(folder, snap, evidence, originals, labels, notes))
    ignored["source_only_tests"] = snap["counts"]["skipped_tests"]
    return sorted(pages, key=lambda p: p.path), dict(ignored)


def prepare(
    source: Path,
    output: Path,
    *,
    acquisition: str,
    approvals: Path,
    approval_sha256: str,
    images: Path,
    image_sha256: str,
    existing: set[str],
    previous=None,
    notes: Path | None = None,
    notes_sha256: str | None = None,
):
    """The review hashes come from the operator, independently of the candidate input."""
    raw = _read(source, "handbook.json", acquisition)
    snapshot = acquire._json(raw)
    require(snapshot["format"] == acquire.FORMAT, "unknown_format")
    image_data = _read(images.parent, images.name, image_sha256)
    require((notes is None) == (notes_sha256 is None), "unpaired_notes")
    review = None
    if notes is not None:
        data = _read(notes.parent, notes.name, notes_sha256, maximum=2 * 1024**2)
        review = ArchiveReview.model_validate(acquire._json(data))
    decisions = load_decisions(
        _read(approvals.parent, approvals.name, approval_sha256), approval_sha256
    )
    plans = resolve(snapshot["manuals"], decisions, existing)
    require(not output.is_symlink() and not output.exists(), "output_exists")
    staging = Path(tempfile.mkdtemp(dir=output.parent, prefix=".handbook-ready-"))
    try:
        (staging / "objects").mkdir(mode=0o700)
        pages, skipped = _build(source, staging, snapshot, image_rules(image_data), plans, review)
        manuals = [
            Manual.model_validate({k: r[k] for k in Manual.model_fields}) for r in snapshot["manuals"]
        ]
        e = Edition(
            acquisition=acquisition,
            approvals=approval_sha256,
            images=image_sha256,
            pages=pages,
            manuals=manuals,
            skipped=skipped,
        )
        b = Bundle(**e.model_dump(), target=e.identity(), parents=[previous] if previous else [])
        acquire._put(staging / "bundle.json", canonical(b.model_dump(mode="json")).encode())
        acquire._put(staging / "images.json", image_data)
        load_bundle(staging)
        for page in pages:
            read_page(staging, page)
        require(not output.is_symlink() and not output.exists(), "output_exists")
        staging.rename(output)
    except BaseException:
        shutil.rmtree(staging)
        raise
    return {
        "target": b.target,
        "pages": len(pages),
        "manuals": dict(Counter(v["action"] for v in plans.values())),
        "redacted": sum(bool(p.original_sha256) for p in pages),
        "skipped": skipped,
    }
