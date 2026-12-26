"""Line-preserving, offline excerpts of the published UIFlow2 programming guide.

No Sphinx extensions, Python modules, project data or include directives are run.
"""

from __future__ import annotations

import ast
import html
import json
import posixpath
import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

from ops.center_safety import MARKER, screen

# Also cover short demo passwords, EUIs, LAN examples, credentials embedded in
# links and encrypted/private keys. Drop whole projects rather than editing code.
_PRIVATE = re.compile(
    r"""(?ix)
    (?<![\d.])(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01])|127\.\d+|169\.254)\.\d+\.\d+(?![\d.])
    |(?<![\da-f])(?:[\da-f]{2}[:-]){5}[\da-f]{2}(?![\da-f])
    |(?<![\da-f])[\da-f]{16,}(?![\da-f])
    |(?:https?|mqtts?)://[^\s/?#'"]+@[^\s/'"]+
    |(?:https?|mqtts?)://[^\s/'"]+\.(?:lan|local|internal)(?=[\s/:?'"])
    |-----BEGIN[ A-Z]*PRIVATE[ ]KEY-----
    |(?:[?&](?:token|access_token|key|api_?key|password|auth)=)[^&\s'"<>]+
    |(?:/Users/|/home/|[a-z]:\\Users\\)[a-z0-9._-]+
    |(?<![\w.-])[\w.+-]+@[\w.-]+\.[a-z]{2,}(?![\w.-])
    """
)
_VALUE = re.compile(
    r"""(?ix)(?:\b\w*(?:api_?key|access_?key|passw(?:or)?d|password|pwd|passphrase|ssid|psk|token|secret|app_?key|nwkskey|appskey|deveui|appeui|authorization)\b['"]?\s*[:=]\s*
    |(?:wlan|wifi|sta)\w*\.connect\(\s*|(?:config_?otaa|set_?otaa)\(\s*)
    (?P<quote>['"])(?P<value>[^'"\n]{1,512})(?P=quote)"""
)
_PLACEHOLDER = re.compile(
    r"(?i)(?:\[REDACTED\]|<?(?:your|example|placeholder|replace|enter)[\w\s<>.-]*|[x*]{3,}|<[^<>]+>)"
)
_BLOCK_CREDENTIAL = re.compile(
    r"(?i)(?:wifi_?)?(?:ssid|password|passphrase|secret|token|api_?key|app_?key|psk|appeui|deveui)"
)
_BOARD = re.compile(
    r"(?:^|[_-])(cores3|core2|airq|dial|atoms3|tab5|cardputer|stickc|stampc5|stackchan|corep4x)(?:[_-]|$)"
)


def screened(text: str) -> str:
    def redact_literal(match):
        value = match["value"]
        if _PLACEHOLDER.fullmatch(value):
            return match[0]
        return match[0][: match.start("value") - match.start()] + MARKER + match["quote"]

    return _PRIVATE.sub(MARKER, _VALUE.sub(redact_literal, screen(text)))


def safe_example(path: str, text: str) -> bool:
    if screened(text) != text:
        return False
    if path.endswith(".py"):
        try:
            ast.parse(text)
        except (SyntaxError, RecursionError):
            return False
    if path.endswith(".m5f2"):
        project = json.loads(text)
        model = re.sub("[^a-z0-9]", "", project["type"].casefold())
        named = _BOARD.search(PurePosixPath(path).stem.casefold())
        if named and named[1] not in model:
            return False
        # Blockly stores an XML fragment. Reject declarations, entities and
        # scripts before parsing. Never resolve resources or instantiate blocks.
        block = project.get("blockly")
        if not isinstance(block, str) or not block.strip():
            return False
        decoded = html.unescape(block)
        if screened(decoded) != decoded or re.search(r"(?i)<!DOCTYPE|<!ENTITY|<script\b", decoded):
            return False
        try:
            nodes = ET.fromstring("<blocks>" + block + "</blocks>")
        except ET.ParseError:
            return False
        for node in nodes.iter():
            if _BLOCK_CREDENTIAL.fullmatch(node.get("name", "")):
                value = "".join(node.itertext()).strip()
                if value and not _PLACEHOLDER.fullmatch(value):
                    return False
    return True


_RULE = re.compile(r"^([#*=\-^~+`])\1{2,}\s*$")
_DIRECTIVE = re.compile(r"^(\s*)\.\.\s+(?:py:)?([a-zA-Z_-]+)::\s*(.*)$")
_DECLARATIONS = {
    "method",
    "class",
    "data",
    "function",
    "attribute",
    "property",
    "staticmethod",
    "classmethod",
}
_ASSET = re.compile(r"(?i)\|[^|\n]+\.(?:png|jpe?g|gif|webp|svg)\|")
_FIELD = re.compile(r"^:(param(?:eter)?(?: [^:]+)?|return[s]?|rtype|raises?(?: [^:]+)?):\s*(.*)$")
_EXAMPLE = re.compile(r"^examples/(?:[\w.+-]+/)+[\w.+-]+\.py$")


def _inline(value):
    value = re.sub(r":(?:py:)?\w+:`([^`]+)`", r"`\1`", value)
    value = _ASSET.sub("", value).replace("``", "`")
    return re.sub(r"\|([^|\n]+\.m5f2)\|", r"`\1`", value).rstrip()


def _list_table(lines, start, indent):
    """Read only rectangular, single-header Sphinx tables. Keep complex tables literal."""
    rows = []
    header = False
    for index in range(start + 1, len(lines)):
        line = lines[index]
        value = line.strip()
        if not value:
            continue
        if len(line) - len(line.lstrip()) <= indent:
            break
        if value.startswith(":") and not rows:
            header |= value == ":header-rows: 1"
        elif value.startswith("* - "):
            rows.append((index, [_inline(value[4:])]))
        elif rows and value.startswith("- "):
            rows[-1][1].append(_inline(value[2:]))
        elif rows:
            rows[-1][1][-1] += " " + _inline(value)
        else:
            return {}
    if not header or len(rows) < 2 or len({len(row) for _, row in rows}) != 1:
        return {}
    return {i: list(zip(rows[0][1], row, strict=True)) for i, row in rows[1:]}


def _format_row(cells):
    return "- " + " | ".join(key + ": " + value for key, value in cells)


def _class_name(declaration):
    name = declaration.partition("(")[0].strip()
    if not re.fullmatch(r"[A-Za-z_][\w.]*", name):
        return None
    return name if name.startswith("M5.") else name.rsplit(".", 1)[-1]


def render_rst(path: str, text: str, tables=None, withheld=()) -> str:
    """Write a single Markdown line per source line, including omitted lines."""
    lines = text.splitlines()
    output = [""] * len(lines)
    title = False
    skip_indent = None
    owner = None
    for i, line in enumerate(lines):
        value = line.strip()
        if not value:
            continue
        indent = len(line) - len(line.lstrip())
        if skip_indent is not None:
            if indent > skip_indent:
                continue
            skip_indent = None
        if _RULE.fullmatch(line):
            continue
        if i + 1 < len(lines) and not indent and _RULE.fullmatch(lines[i + 1]):
            prefix = "#" if not title else ("###" if lines[i + 1][0] in "^~" else "##")
            output[i] = prefix + " " + _inline(value)
            title = True
            continue
        if match := _DIRECTIVE.match(line):
            directive, args = match[2].lower(), match[3]
            if directive in {"class", "autoclass"}:
                owner = _class_name(args)
            if (
                owner
                and directive in {"method", "staticmethod", "classmethod"}
                and re.match(r"^\w+\(", args)
            ):
                args = owner + "." + args
            if directive == "autoclass" and owner:
                output[i] = f"> `{owner}` — generated API members unavailable in this excerpt."
            elif directive in _DECLARATIONS and args:
                label = "class " if directive == "class" else ""
                output[i] = "### `" + label + args + "`"
            elif directive == "list-table":
                if rows := _list_table(lines, i, indent):
                    for row, cells in rows.items():
                        output[row] = _format_row(cells)
                    if tables is not None:
                        tables.update(rows)
                    skip_indent = indent
            elif directive == "literalinclude":
                source = posixpath.normpath(posixpath.join(str(PurePosixPath(path).parent), args))
                if _EXAMPLE.fullmatch(source) and source not in withheld:
                    output[i] = "Python example source: `" + source + "`"
                skip_indent = indent
            elif directive in {"toctree", "include", "image", "figure", "raw"}:
                skip_indent = indent
            elif directive in {"note", "important", "tip", "warning", "deprecated", "versionadded"}:
                output[i] = ("> " + directive.capitalize() + ": " + _inline(args)).rstrip()
            elif directive in {"currentmodule", "module"} and args:
                output[i] = "Module: `" + args + "`"
            continue
        if value.startswith(".. "):
            if value.lower().startswith(".. sku:"):
                output[i] = "SKU: " + value.partition(":")[2].strip()
            continue
        if match := _FIELD.match(value):
            output[i] = "- " + match[1] + ": " + _inline(match[2])
        elif re.match(r"^:[\w-]+:", value) or value.lower() in {
            "uiflow2:",
            "uiflow2 code block:",
            "uiflow2 example:",
        }:
            continue
        else:
            # Indented code remains indented. Never turn its comments into headings.
            if ".m5f2" in value and any(
                name in withheld for name in re.findall(r"\|([^|]+\.m5f2)\|", value)
            ):
                continue
            output[i] = _inline(line)
    return "\n".join(output) + "\n"


def qualify(markdown):
    """Attach explicit parent class names without guessing signatures or changing code."""
    lines = markdown.splitlines()
    owner = None
    fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and re.match(r"^#{1,2}\s", line):
            heading = re.fullmatch(r"## `([A-Z][\w.]*)`\s*", line)
            owner = _class_name(heading[1]) if heading else None
        elif owner and not fence and re.match(r"^### `\w+(?:\(|`)", line):
            lines[i] = line.replace("### `", "### `" + owner + ".", 1)
    return "\n".join(lines) + ("\n" if markdown.endswith("\n") else "")


def additional_methods(path, rst, markdown):
    """Project just the explicit Sphinx declarations missing from the rendered Skill."""
    if not re.search(r"(?m)^\s*\.\. (?:py:)?method::", rst):
        return ""
    source = rst.splitlines()
    rendered = render_rst(path, rst).splitlines()
    existing = set(re.findall(r"(?m)^### `([\w.]+)(?:\(|`)", markdown))
    extra = [""] * len(source)
    count = 0
    for i, line in enumerate(source):
        if rendered[i].startswith("# "):
            extra[i] = rendered[i] + " · Additional declarations"
        match = re.match(r"^(\s+)\.\. (?:py:)?method::", line)
        method = re.match(r"^### `([\w.]+)\(", rendered[i])
        if not match or not method or method[1] in existing:
            continue
        end = i + 1
        while end < len(source) and (
            not source[end].strip() or len(source[end]) - len(source[end].lstrip()) > len(match[1])
        ):
            end += 1
        extra[i:end] = rendered[i:end]
        count += 1
    return "\n".join(extra) + "\n" if count else ""


def _key(value):
    return " ".join(_inline(value).replace("`", "").split())


def _translations(po):
    """Parse Sphinx's singular gettext entries only. Ignore stale, plural and fuzzy rows."""
    entries = {}
    for block in re.split(r"\n\s*\n", po):
        lines = block.splitlines()
        if not any(line.startswith("#: ") for line in lines) or any(
            line.startswith(("#~", "msgctxt", "msgid_plural"))
            or (line.startswith("#,") and "fuzzy" in line)
            for line in lines
        ):
            continue
        parts = ["", ""]
        field = None
        for line in lines:
            if line.startswith("msgid "):
                field, line = 0, line[6:]
            elif line.startswith("msgstr "):
                field, line = 1, line[7:]
            if field is not None and line.startswith('"'):
                parts[field] += json.loads(line)
        key = _key(parts[0])
        value = " ".join(_inline(parts[1]).split())
        if not key or not re.search(r"[\u4e00-\u9fff]", value) or value.startswith(("..", "#")):
            continue
        # A normalized key with two conflicting translations has no safe match.
        if entries.setdefault(key, value) != value:
            entries[key] = None
    return entries


def localized(markdown: str, po: str, tables=None) -> tuple[str, int]:
    """Use exact same-topic English paragraphs only, independent of stale PO line numbers.

    Omit code, unmatched text and empty sections. Leave the source line count
    intact. Preserve the nearest API declaration when it has translated prose.
    """
    translations = _translations(po)
    lines = markdown.splitlines()
    result = [""] * len(lines)
    pending = {}
    in_fence = False
    count = 0
    i = 0
    while i < len(lines):
        start = i
        value = lines[i].strip()
        i += 1
        if value.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not value:
            continue
        if match := re.match(r"^(#{1,6})\s+(.+)", lines[start]):
            level = len(match[1])
            pending = {n: row for n, row in pending.items() if n < level}
            name = match[2]
            translated = translations.get(_key(name))
            if level == 1:
                label = name + (" · " + translated if translated else "")
                result[start] = "# " + label + " · 中文译文摘录"
            else:
                title = translated or name
                if "(" in name and name.startswith("`"):
                    title = "说明 · " + name
                pending[level] = (start, match[1] + " " + title)
            continue
        if tables and start in tables:
            # Keep units, board names and values attached to the translated
            # headers, including literal pin numbers without a gettext entry.
            cells = tables[start]
            translated = [
                (translations.get(_key(a)) or a, translations.get(_key(b)) or b) for a, b in cells
            ]
            if translated != cells:
                result[start] = _format_row(translated)
                for row, heading in pending.values():
                    result[row] = heading
                count += 1
            continue
        prefix = ""
        if match := re.match(r"^(- (?:[Pp]aram\w*|[Rr]eturns?|rtype|raises?)[^:]*: )(.+)", value):
            prefix, value = match.groups()
        elif value.startswith(("* ", "- ")):
            prefix, value = value[:2], value[2:]
        elif value.startswith("> "):
            value = re.sub(r"^> (?:Note|Warning|Tip|Important): ", "", value)
        if value.startswith(("|", "+-", "```", ".. ")):
            continue
        # Do not translate a fragment just because it occurs somewhere inside
        # a longer paragraph. Match a whole rendered block or discrete list item.
        while (
            i < len(lines)
            and lines[i].strip()
            and not lines[i].strip().startswith(("- ", "* ", "> ", "#", "```", "~~~", "|", "+-"))
        ):
            value += " " + lines[i].strip()
            i += 1
        translation = translations.get(_key(value))
        if not translation or len(translation) < 4:
            continue
        result[start] = prefix + translation
        for row, heading in pending.values():
            result[row] = heading
        count += 1
    return "\n".join(result) + "\n", count
