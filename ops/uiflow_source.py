"""Create an offline, digest-pinned UIFlow2 guide and examples bundle."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, model_serializer, model_validator

from kb.access import Model, Short, relative
from kb.db import canonical, check, digest
from kb.importer import read_local
from kb.originals import validate_file
from kb.parsers import MAX_TEXT
from kb.titles import public_text
from ops import uiflow_navigation as nav
from ops.center_safety import MARKER
from ops.center_source import _blobs, _git, _reason, _title
from ops.expand_uiflow import BASE, LIMIT, NOTICES, PAGES, SKILL
from ops.product_sync import Checksum, Revision
from ops.signed_links import checked_public_text
from ops.uiflow_text import additional_methods, localized, qualify, render_rst, safe_example, screened

COLLECTION = "uiflow2-docs"
SOURCE = "UIFlow2 programming guide"
REPO = "uiflow_micropython"
RST = "docs/source/"
PO = "docs/locales/zh_CN/LC_MESSAGES/"
EN = BASE.removesuffix("hardware")  # Keep the historical route even for English originals.
ZH = "localized/zh_CN/uiflow2-docs/"
BOARDS = RST + "quick-reference/board-capabilities.json"
EXAMPLE_GUIDE = "examples/controllers/corep4x/README.md"
FAMILIES = frozenset(
    [
        "addon",
        "advanced",
        "base",
        "cap",
        "chain",
        "controllers",
        "get-started",
        "hardware",
        "hat",
        "iot-devices",
        "m5ui",
        "module",
        "quick-reference",
        "software",
        "stamp",
        "stamplc",
        "system",
        "tab5",
        "unit",
        "widgets",
    ]
)
_OVERVIEWS = {"advanced/usb", "get-started", "m5ui", "widgets"}
# These exact upstream files reproduce another example byte for byte. A new
# version is eligible for review without taking the whole topic out of service.
_MISLABELED = {
    # Dial Rotary under AirQ SCD40.
    "examples/hardware/scd40/airq_scd40_example.py": "b973e87c6d2fbe3e4e3e740fb9f572af05e4925c1ca49ee4320b3289213ef589",
    # Switch under Arc and CoreS3 temperature meter under Core2 Window.
    "examples/m5ui/arc/cores3_arc_event_example.py": "ddca9d31feeee60478bacacb32d35275bc110c388924146a90b175eac7b5cc2a",
    "examples/m5ui/arc/cores3_arc_event_example.m5f2": "5527fc169d2e9e78b6ea9a4940988b34a45485ccf8ea2ceca79970e81af3d1d1",
    "examples/m5ui/window/window_core2_example.m5f2": "98757ae9cdffaeef73f352eaa5e1d145b294f2474063563bae48aead5d5d90b0",
}
_PATH = re.compile(r"^[A-Za-z0-9][\w.+-]*(?:/[A-Za-z0-9][\w.+-]*)+$", re.ASCII)
_RESTRICTED = re.compile(
    r"(?i)(?:^|[-._/])(?:internal|private|draft|hidden|tmp|backup|wip|unpublished)(?:[-._/]|$)"
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _topic(source):
    if source.startswith("examples/"):
        return source.removeprefix("examples/")
    if source.startswith(RST):
        return source.removeprefix(RST).removesuffix(".rst")
    if source.startswith(SKILL + "/"):
        return source.removeprefix(SKILL + "/").removesuffix(".md")
    raise ValueError("Unknown UIFlow2 input")


def _approved(path):
    if not _PATH.fullmatch(path) or _RESTRICTED.search(path) or relative(path) != path:
        return False
    if path in (EXAMPLE_GUIDE, BOARDS):
        return True
    if path.startswith("examples/"):
        return path.endswith((".py", ".m5f2")) and _topic(path).split("/")[0] in FAMILIES
    if path.startswith(PO):
        return path.endswith(".po") and _approved(RST + path[len(PO) : -3] + ".rst")
    if not (
        (path.startswith(RST) and path.endswith(".rst"))
        or (path.startswith(SKILL + "/") and path.endswith(".md"))
    ):
        return False
    topic = _topic(path)
    if topic.endswith("/index") and topic.removesuffix("/index") not in _OVERVIEWS:
        return False
    return topic.split("/")[0] in FAMILIES


def _route(source, translated, edition):
    if source.startswith("examples/"):
        return source
    topic = _topic(source)
    if topic.endswith("/index"):
        topic = topic.removesuffix("index") + "_overview"
    if edition == "supplement":
        topic += ".additional"
    return (ZH if translated else EN) + topic + ("" if source == BOARDS else ".md")


class Page(Model):
    path: Short
    sha256: Checksum
    input_path: Short
    input_sha256: Checksum
    translation_sha256: Checksum | None = None
    title: Short
    redacted: bool = Field(strict=True)
    edition: Literal["git", "rst", "qualified", "supplement"]

    @model_validator(mode="after")
    def check_page(self):
        if not _approved(self.input_path) or self.input_path.startswith(PO):
            raise ValueError("Unsupported UIFlow2 source")
        if self.path != _route(self.input_path, bool(self.translation_sha256), self.edition):
            raise ValueError("Mismatched UIFlow2 route")
        if (self.edition in {"rst", "supplement"}) != self.input_path.endswith(".rst"):
            raise ValueError("Missing source declaration")
        if self.edition == "qualified" and not self.input_path.startswith(SKILL + "/"):
            raise ValueError("Expected pre-rendered API guide")
        if _MISLABELED.get(self.input_path) == self.input_sha256:
            raise ValueError("Mislabeled upstream example")
        if self.translation_sha256 and (
            self.input_path.startswith("examples/") or self.input_path == BOARDS
        ):
            raise ValueError("Unsupported translation")
        if self.redacted and not self.path.endswith(".md"):
            raise ValueError("Cannot modify an example or reference attachment")
        if self.derived != (self.input_sha256 != self.sha256):
            raise ValueError("Inconsistent source digest")
        return self

    @property
    def derived(self):
        return self.redacted or bool(self.translation_sha256) or self.edition != "git"

    @property
    def rst_source(self):
        return RST + _topic(self.input_path) + ".rst"

    @property
    def family(self):
        return _topic(self.input_path).split("/", 1)[0]

    @property
    def subject(self):
        if self.input_path.startswith("examples/"):
            return PurePosixPath(self.input_path).parent.name
        if self.family == "hardware" and (name := PurePosixPath(self.path).stem) in PAGES:
            return PAGES[name][0]
        return self.title.removesuffix(" · 中文译文摘录")

    @property
    def locale(self):
        if self.translation_sha256 or self.input_path == EXAMPLE_GUIDE:
            return "zh_CN"
        return "en"

    @property
    def role(self):
        if self.path.startswith("examples/"):
            return "example"
        if self.family == "get-started":
            return "tutorial"
        if self.family == "quick-reference":
            return "reference"
        return "api_reference"

    @property
    def source(self):
        if self.translation_sha256:
            suffix = "official zh_CN excerpts"
        else:
            suffix = {
                "git": "Git",
                "rst": "RST to Markdown",
                "qualified": "class-qualified Markdown",
                "supplement": "additional RST declarations",
            }[self.edition]
        return SOURCE + " / " + suffix + (" / screened copy" if self.redacted else "")


class Bundle(Model):
    format: Literal["uiflow-v1"]
    target: Revision
    parents: list[Revision]
    notices: dict[str, Checksum]
    duplicates: dict[Short, Short]
    pages: list[Page] = Field(min_length=1, max_length=10000)
    skipped: dict[Short, int]
    topic_examples: dict[Short, nav.Topic] | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Byte-for-byte compatibility with previously reviewed bundle digests.
        data = handler(self)
        if self.topic_examples is None:
            data.pop("topic_examples", None)
        return data

    @model_validator(mode="after")
    def check_bundle(self):
        paths = {p.path: p for p in self.pages}
        if (
            self.notices != {name: sha for name, (_, sha) in NOTICES.items()}
            or self.parents != sorted(set(self.parents))
            or [p.path for p in self.pages] != sorted(paths)
            or len({p.path.casefold() for p in self.pages}) != len(self.pages)
            or any(n < 0 for n in self.skipped.values())
            or not any(p.role == "api_reference" and p.locale == "en" for p in self.pages)
        ):
            raise ValueError("Invalid UIFlow2 snapshot")
        for page in self.pages:
            if page.translation_sha256:
                parent = paths.get(_route(page.input_path, False, page.edition))
                if not parent or (parent.input_path, parent.input_sha256) != (
                    page.input_path,
                    page.input_sha256,
                ):
                    raise ValueError("Unmatched translation source")
            if page.edition == "supplement" and _route(page.input_path, False, "rst") not in paths:
                raise ValueError("Missing primary rendered page")
        if self.topic_examples is not None:
            nav.validate(self.topic_examples, self.pages, self.duplicates)
        for alias, target in self.duplicates.items():
            if (
                not _approved(alias)
                or not alias.startswith("examples/")
                or alias in paths
                or target not in paths
                or not target.startswith("examples/")
                or not target.endswith((".py", ".m5f2"))
                or PurePosixPath(alias).suffix != PurePosixPath(target).suffix
            ):
                raise ValueError("Invalid duplicate example")
        return self


def _inputs(repo, target, parents, skipped):
    for commit in [target, *parents]:
        check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit), 400, "Pin a full Git revision")
        check(
            _git(repo, "rev-parse", "--verify", commit + "^{commit}").strip() == commit.encode(),
            400,
            "Expected a commit",
        )
    for parent in parents:
        try:
            _git(repo, "merge-base", "--is-ancestor", parent, target)
        except subprocess.CalledProcessError:
            check(False, 409, "Previous release is not an ancestor")
    tree = _git(repo, "ls-tree", "-r", "-z", "-l", target, "--", "LICENSE", RST, PO, SKILL, "examples/")
    entries = []
    notices = {path for path, _ in NOTICES.values()}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        info, raw = entry.split(b"\t", 1)
        mode, kind, oid, length = info.split()
        path = raw.decode("utf-8")
        if path not in notices and not _approved(path):
            if path.startswith("examples/") and path.endswith((".py", ".m5f2")):
                skipped["excluded_example_path"] += 1
            elif path.startswith(RST) and path.endswith(".rst"):
                skipped["excluded_rst_path"] += 1
            continue
        check(kind == b"blob" and mode in {b"100644", b"100755"}, 415, "Expected a regular Git file")
        check(0 <= int(length) <= LIMIT, 413, "Oversized Git input")
        # .po is a build-time UTF-8 input. Validate it as text inside the shared
        # cat-file reader without ever making .po a supported upload format.
        entries.append((path + ".txt" if path.endswith(".po") else path, oid, int(length)))
    check(
        len(entries) <= 15000 and sum(row[2] for row in entries) <= 128 * 1024**2,
        413,
        "UIFlow2 snapshot too large",
    )
    files = {name.removesuffix(".txt"): data for name, data in _blobs(repo, entries)}
    check(len(files) == len(entries), 409, "Duplicate UIFlow2 source")
    for path, sha in NOTICES.values():
        check(path in files and _sha(files[path]) == sha, 409, "Review updated UIFlow2 notices")
    return files


def _heading(path, data):
    if path.endswith((".py", ".m5f2")):
        title = PurePosixPath(path).stem.replace("_", " ").replace("-", " ")
        return title + (" · MicroPython" if path.endswith(".py") else " · Blockly")
    if path.endswith(".json"):
        return "Board capabilities · JSON"
    return _title(path, data)


def _documents(files, skipped, duplicates):
    withheld = set()
    originals = {}
    for path, raw in sorted(files.items()):
        if path.startswith("examples/") and path.endswith((".py", ".m5f2")):
            wrong = _MISLABELED.get(path) == _sha(raw)
            if wrong or not raw.strip() or not safe_example(path, raw.decode("utf-8-sig")):
                skipped["mislabeled" if wrong else "held_" + path.rsplit(".", 1)[1]] += 1
                withheld.update([path, PurePosixPath(path).name])
                continue
            # Identical upstream exports can appear in both the old and new
            # example trees. One stable path per body keeps search unambiguous.
            identity = (PurePosixPath(path).suffix, _sha(raw))
            if identity in originals:
                duplicates[path] = originals[identity]
                skipped["duplicate_example"] += 1
                continue
            originals[identity] = path
            yield path, raw, "git", {}
        if path in (BOARDS, EXAMPLE_GUIDE):
            yield path, raw, "git", {}
    for path, raw in sorted(files.items()):
        if not path.endswith(".rst"):
            continue
        rst = raw.decode("utf-8-sig")
        tables = {}
        if re.search(r"^\s*\.\. autoclass::", rst, re.MULTILINE):
            # Do not import firmware code to populate Sphinx autodoc. The
            # official pre-rendered API pages live at this same Git commit.
            source = f"{SKILL}/{_topic(path)}.md"
            if source not in files:
                # Keep the authored text and example references. Never invent
                # signatures or execute upstream firmware to fill autodoc.
                text = render_rst(path, rst, tables, withheld)
                check(
                    re.search(r"^SKU: [A-Z]\d+", text, re.MULTILINE)
                    and "Python example source: " in text
                    and not re.search(r"^\s*\.\. (?:py:)?\w*method::", rst, re.MULTILINE),
                    409,
                    "Missing pre-rendered API",
                )
                skipped["missing_autodoc_members"] += 1
                yield path, text.encode(), "rst", tables
                continue
            original = files[source].decode("utf-8-sig")
            text = qualify(original)
            if _topic(path) == "m5ui/arc" and "m5ui.M5Switch(" in text:
                # The same mismatched Switch project is inlined in the Skill.
                text = re.sub(
                    r"(?ms)^## MicroPython Example.*?(?=^## \*\*API\*\*)",
                    lambda match: "\n" * match[0].count("\n"),
                    text,
                )
                check("m5ui.M5Switch(" not in text, 409, "Review changed Arc example")
            if text != original:
                yield source, text.encode(), "qualified", {}
            else:
                yield source, files[source], "git", {}
            if extra := additional_methods(path, rst, text):
                yield path, extra.encode(), "supplement", {}
        else:
            yield path, render_rst(path, rst, tables, withheld).encode(), "rst", tables


def _assemble(files, skipped, duplicates):
    for path, raw, edition, tables in _documents(files, skipped, duplicates):
        if path.endswith((".py", ".m5f2", ".json")):
            checked_public_text(raw.decode("utf-8-sig"))
            yield path, raw, None, False, edition
            continue
        text = raw.decode("utf-8-sig")
        if reason := _reason(text):
            skipped[reason] += 1
            continue
        cleaned = screened(checked_public_text(text))
        data = cleaned.encode() if cleaned != text else raw
        yield path, data, None, cleaned != text, edition
        if path == EXAMPLE_GUIDE:
            continue
        translation = files.get(PO + _topic(path) + ".po")
        if not translation:
            skipped["missing_zh"] += 1
            continue
        excerpt, count = localized(text, translation.decode("utf-8-sig"), tables)
        if not count or _reason(excerpt):
            skipped["no_aligned_zh"] += 1
            continue
        cleaned = screened(checked_public_text(excerpt))
        yield path, cleaned.encode(), _sha(translation), cleaned != excerpt, edition


def _write(root, relative_path, data):
    target = root / relative(relative_path)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with target.open("xb") as stream:
        stream.write(data)
    target.chmod(0o600)


def summary(bundle):
    return {
        "target": bundle.target,
        **({"example_topics": len(bundle.topic_examples)} if bundle.topic_examples is not None else {}),
        "selected": len(bundle.pages),
        "skipped": bundle.skipped,
        "locales": dict(Counter(p.locale for p in bundle.pages)),
        "roles": dict(Counter(p.role for p in bundle.pages)),
        "formats": dict(Counter(p.path.rsplit(".", 1)[1] for p in bundle.pages)),
        "derived": sum(p.derived for p in bundle.pages),
        "redacted": sum(p.redacted for p in bundle.pages),
        "unique_blobs": len({p.sha256 for p in bundle.pages}),
        "bundle_sha256": digest(canonical(bundle.model_dump(mode="json")) + "\n"),
    }


def prepare(output: Path, repo: Path, target: str, parents=(), *, topic_examples=False):
    check(
        not output.resolve().is_relative_to(repo.resolve()), 400, "Keep output outside the source tree"
    )
    parents = sorted(set(parents))
    skipped = Counter()
    files = _inputs(repo, target, parents, skipped)
    pages, blobs, duplicates = [], {}, {}
    for source, data, translation, redacted, edition in _assemble(files, skipped, duplicates):
        path = _route(source, bool(translation), edition)
        page = Page(
            path=path,
            sha256=_sha(data),
            input_path=source,
            input_sha256=_sha(files[source]),
            translation_sha256=translation,
            title=_heading(path, data),
            redacted=redacted,
            edition=edition,
        )
        pages.append(page)
        blobs[page.sha256] = data
    bundle = Bundle(
        format="uiflow-v1",
        target=target,
        parents=parents,
        notices={name: sha for name, (_, sha) in NOTICES.items()},
        duplicates=duplicates,
        pages=sorted(pages, key=lambda p: p.path),
        skipped=dict(skipped),
        topic_examples=nav.collect(files, pages, duplicates) if topic_examples else None,
    )
    for source, sha in NOTICES.values():
        blobs[sha] = files[source]
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for sha, data in blobs.items():
        _write(output, "blobs/" + sha, data)
    for page in bundle.pages:
        read_page(output, page)
    _write(output, "uiflow.json", (canonical(bundle.model_dump(mode="json")) + "\n").encode())
    return summary(bundle)


def load_bundle(folder: Path):
    data = read_local(folder, "uiflow.json", MAX_TEXT)
    bundle = Bundle.model_validate_json(data)
    check(
        data == (canonical(bundle.model_dump(mode="json")) + "\n").encode(),
        400,
        "Expected an unmodified UIFlow2 manifest",
    )
    return bundle


def read_blob(folder, sha):
    data = read_local(folder, "blobs/" + sha, LIMIT)
    check(_sha(data) == sha, 409, "UIFlow2 source digest mismatch")
    check(not data.startswith(b"version https://git-lfs.github.com/spec/"), 415, "Missing LFS")
    return data


def read_page(folder, page):
    data = read_blob(folder, page.sha256)
    validate_file(page.path, data, LIMIT)
    text = checked_public_text(data.decode("utf-8-sig"))
    check(
        data.strip() and page.title == _heading(page.path, data) and public_text(page.title),
        400,
        "Invalid UIFlow2 title",
    )
    if page.path.endswith((".py", ".m5f2")):
        check(safe_example(page.path, text), 400, "Unscreened UIFlow2 example")
    else:
        check(
            screened(text) == text and (not page.redacted or MARKER in text),
            400,
            "Unscreened UIFlow2 document",
        )
        if page.path.endswith(".json"):
            content = json.loads(text)
            check(
                isinstance(content, dict) and isinstance(content.get("boards"), list),
                400,
                "Invalid board list",
            )
        else:
            check(not _reason(text), 400, "Excluded UIFlow2 document")
            if page.translation_sha256:
                check(
                    "中文译文摘录" in text and "中文译文摘录" in page.title,
                    400,
                    "Translation marker missing",
                )
    return data
