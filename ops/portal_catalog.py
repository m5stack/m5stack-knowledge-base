"""Read a small, literal navigation catalog. No JavaScript runtime or URL fetches."""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter, defaultdict

from ops.center_safety import screen_internal

_FILE = "public/catalog.js"
_MAX_BYTES = 256 * 1024
_MAX_TAG_CHARS = 512
_SECTIONS = ("topics", "tools", "tasks")
_TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\r\n]*|/\*.*?\*/)"""
    r"""|"(?:[^"\\\n\r]|\\.)*"|'(?:[^'\\\n\r]|\\.)*'|[A-Za-z_$][\w$]*|.""",
    re.ASCII | re.DOTALL,
)
_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_LABEL = re.compile(r"[a-zA-Z0-9\u3400-\u9fff][a-zA-Z0-9\u3400-\u9fff 、，,+&()（）·-]{1,31}")
_UNSAFE = re.compile(
    r"(?i)https?|localhost|password|passwd|secret|bearer|credential|token|prompt|"
    r"授权码|密码|口令|账号|帐号|密钥|令牌|秘钥|用户名|地址|端口|提示词|公告|"
    r"(?<![a-z])(?:key|auth|config|username|pwd|curl|ssh|wget|sk-)|[0-9]{4,}|[a-z0-9-]{18,}"
)
MAX_ADDED = 18


def read_bytes(git, docs, target):
    """Read the pinned regular blob without losing its BOM or following links."""
    entry = git(docs, "ls-tree", "-z", "-l", target, "--", _FILE)
    if not entry:
        return None
    meta, path = entry.split(b"\t", 1)
    mode, kind, oid, size = meta.split()
    if path != _FILE.encode() + b"\0" or mode not in (b"100644", b"100755") or kind != b"blob":
        raise ValueError
    if int(size) > _MAX_BYTES:
        raise ValueError
    raw = git(docs, "cat-file", "blob", oid.decode())
    if len(raw) != int(size):
        raise ValueError
    return raw


def _read(git, docs, target):
    raw = read_bytes(git, docs, target)
    return None if raw is None else raw.decode("utf-8-sig")


def _statements(text):
    # Keep quoted semicolons, comment openers and fake declarations inert.
    tokens = []
    for m in _TOKEN.finditer(text):
        if m.lastgroup == "skip":
            continue
        if m[0] in {"'", '"', "\x60", "/"}:
            raise ValueError
        if m[0] == ";":
            yield tokens
            tokens = []
        else:
            tokens.append(m[0])
    if tokens:
        yield tokens


def _literal(tokens):
    """Convert just quoted strings, identifier keys and trailing commas to JSON."""
    out = []
    for word, following in zip(tokens, [*tokens[1:], ""], strict=True):
        if word.startswith("'"):
            # Translate JS single quotes without interpreting expressions or escapes.
            value = re.sub(
                r'\\.|"',
                lambda m: "'" if m[0] == "\\'" else '\\"' if m[0] == '"' else m[0],
                word[1:-1],
            )
            word = '"' + value + '"'
        elif word == "," and following in {"}", "]"}:
            continue
        elif word.isidentifier() and following == ":":
            word = json.dumps(word)
        out.append(word)

    def fields(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return {k: v for k, v in pairs if k in {"name", "id", "text"}}

    data = json.loads(" ".join(out), object_pairs_hook=fields)
    if not isinstance(data, list):
        raise TypeError
    return data


def _sections(text):
    result = {}
    for statement in _statements(text):
        if statement[:1] == ["export"]:
            statement = statement[1:]
        if len(statement) < 4 or statement[0] != "const" or statement[1] not in _SECTIONS:
            continue
        name = statement[1]
        if name in result or statement[2] != "=":
            result[name] = None
            continue
        try:
            result[name] = _literal(statement[3:])
        except (ValueError, TypeError, RecursionError):
            result[name] = None
    return result


def permitted(label):
    return bool(
        isinstance(label, str)
        and _LABEL.fullmatch(label)
        and not label.isdigit()
        and not _UNSAFE.search(label)
        and screen_internal(label) == label
    )


def _match(sections, paths, counts, issues):
    # Only topic IDs with an exact existing Markdown path may anchor a tool or
    # a task. Never infer a route from a name, URL, related-tool link or prompt.
    topics = []
    for group in sections["topics"]:
        if not isinstance(group, list) or len(group) != 3 or not isinstance(group[2], list):
            issues["catalog_invalid"] += 1
            continue
        for row in group[2]:
            counts["topics"]["total"] += 1
            if not (
                isinstance(row, list)
                and len(row) in {3, 4}
                and all(isinstance(v, str) for v in row)
                and _ID.fullmatch(row[0])
            ):
                issues["catalog_invalid"] += 1
                continue
            topics.append(row)
    ids, routes = Counter(row[0] for row in topics), Counter(row[1] for row in topics)
    pages, tags = {}, {}
    labels = defaultdict(list)
    for row in topics:
        key, path, name = row[:3]
        if path not in paths or ids[key] != 1 or routes[path] != 1:
            issues["catalog_unmatched"] += 1
            continue
        pages[key] = path
        labels[path].append(name)
        counts["topics"]["matched"] += 1
        if len(row) == 4:
            tags[path] = row[3]
    if not pages:
        issues["catalog_no_topics"] += 1
    for kind in ("tools", "tasks"):
        for row in sections[kind]:
            counts[kind]["total"] += 1
            if not (
                isinstance(row, dict)
                and isinstance(row.get("id"), str)
                and isinstance(row.get("name"), str)
                and (kind != "tools" or isinstance(row.get("text", ""), str))
            ):
                issues["catalog_invalid"] += 1
                continue
            path = pages.get(row["id"])
            if path is None:
                issues["catalog_unmatched"] += 1
                continue
            counts[kind]["matched"] += 1
            labels[path].append(row["name"])
            if kind == "tools" and "text" in row:
                labels[path].append(row["text"])
    for path, text in tags.items():
        if len(text) > _MAX_TAG_CHARS or screen_internal(text) != text or re.search(r"[:=@/#%]", text):
            issues["catalog_filtered"] += 1
        else:
            labels[path].extend(text.split())
    return labels


def navigation(git, docs, target, paths):
    """Return only safe candidate aliases and aggregate diagnostics for private review."""
    counts = {k: {"total": 0, "matched": 0} for k in _SECTIONS}
    issues = Counter()
    try:
        text = _read(git, docs, target)
        if text is None:
            return {}, {"status": "absent", **counts}, issues
        sections = _sections(text)
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
        sections = {}
    for section in _SECTIONS:
        if sections.get(section) is None:
            issues["catalog_unparsed"] += 1
            sections[section] = []
    groups = _match(sections, paths, counts, issues)
    safe = {}
    for path, labels in groups.items():
        unique = {}
        for name in labels:
            if not permitted(name):
                issues["catalog_filtered"] += 1
                continue
            unique.setdefault(name.casefold(), name)
        safe[path] = list(unique.values())
    if groups and len(groups) < len(paths):
        issues["catalog_unlisted"] = len(paths) - len(groups)
    status = "unavailable" if not groups else "partial" if set(issues) - {"catalog_filtered"} else "ok"
    return safe, {"status": status, **counts}, issues
