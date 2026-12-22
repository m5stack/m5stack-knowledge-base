"""Render reader-visible handbook material without running scripts or following links.

The output is a private acquisition artifact. It must be reviewed before indexing.
An item that only lives in upstream history must never become a current criterion.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser


class SourceError(ValueError):
    """Machine-readable failure codes must not contain data taken from documents."""


def require(condition, reason="invalid_source"):
    if not condition:
        raise SourceError(reason)


def key(kind, stable_id):
    require(isinstance(stable_id, str) and stable_id.strip())
    digest = hashlib.sha256(stable_id.encode()).hexdigest()
    return f"{kind}-{digest[:24]}"


def clean(value, *, empty=False):
    require(isinstance(value, str))
    value = " ".join(value.split())
    require((empty or value) and not re.search(r"[\x00-\x08\x0e-\x1f\x7f]", value))
    return value


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,150}", value))
    return value


def route(value):
    """A provenance path is not permission to fetch it."""
    require(isinstance(value, str) and re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)*", value))
    return value


def positive(value):
    require(type(value) is int and value > 0)
    return value


def updated(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[-+]\d\d:\d\d)", value)
    )
    return value


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node | str] = field(default_factory=list)

    def walk(self, tag=None):
        for child in self.children:
            if isinstance(child, Node):
                if tag is None or child.tag == tag:
                    yield child
                yield from child.walk(tag)

    def one(self, tag):
        items = list(self.walk(tag))
        require(len(items) == 1, "layout_changed")
        return items[0]

    def has(self, name):
        return name in self.attrs.get("class", "").split()


_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)
_DROP = frozenset(
    [
        "script",
        "style",
        "iframe",
        "noscript",
        "template",
        "object",
        "embed",
        "svg",
        "button",
        "form",
        "textarea",
    ]
)
_BLOCK = frozenset(
    [
        "main",
        "article",
        "section",
        "header",
        "footer",
        "p",
        "div",
        "pre",
        "ul",
        "ol",
        "li",
        "table",
        "aside",
        "figure",
        "figcaption",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "details",
        "summary",
        "nav",
        "blockquote",
        "dl",
        "dt",
        "dd",
        "hr",
    ]
)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = [Node("root")]

    def handle_starttag(self, tag, attrs):
        require(len(self.stack) < 64, "source_nesting")
        values = {k: v or "" for k, v in attrs}
        require(len(values) == len(attrs), "duplicate_attribute")
        node = Node(tag, values)
        if tag not in _DROP and "hidden" not in values and values.get("aria-hidden") != "true":
            self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag not in _VOID:
            require(len(self.stack) > 1 and self.stack[-1].tag == tag, "malformed_markup")
            self.stack.pop()

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse(markup):
    parser = _Parser()
    parser.feed(markup)
    parser.close()
    require(len(parser.stack) == 1, "malformed_markup")
    return parser.stack[0]


# Strip active links, query strings and private pathnames. Retain the surrounding
# label, code and table cells. Do not rely on this to detect other private data.
_LINK = re.compile(r"""(?i)(?:https?|ftp)://[^\s<>"'，。；、）\]]+""")


def text(node):
    if isinstance(node, str):
        return _LINK.sub("〔链接见原文〕", node)
    if node.tag == "br":
        return "\n"
    if node.tag == "img":
        return "〔附图 " + _LINK.sub("附图", node.attrs.get("alt", "")).strip() + "〕"
    value = "".join(text(child) for child in node.children)
    if node.tag in _BLOCK:
        return "\n" + value + "\n"
    return value


def _label(node):
    return clean(text(node), empty=True)


def _table(table):
    """Preserve merged section labels, empty cells and every printed data row."""
    rows = []
    headers = []
    for row in table.walk("tr"):
        columns = []
        cells = [v for v in row.children if isinstance(v, Node) and v.tag in ("td", "th")]
        for cell in cells:
            require(cell.attrs.get("rowspan", "1") == "1", "unsupported_row_span")
            span = cell.attrs.get("colspan", "1")
            require(re.fullmatch(r"[1-9][0-9]?", span), "unsupported_column_span")
            value = _label(cell).replace("\\", "\\\\").replace("|", "\\|")
            columns.extend([value] + [""] * (int(span) - 1))
        require(0 < len(columns) <= 128, "unsupported_table")
        rows.append(columns)
        headers.append(all(v.tag == "th" for v in cells))
    require(rows and len(set(map(len, rows))) == 1, "unsupported_table")
    width = len(rows[0])
    if not headers[0]:
        rows.insert(0, [f"第 {i + 1} 列" for i in range(width)])
    rows.insert(1, ["---"] * width)
    return ["| " + " | ".join(row) + " |" for row in rows]


def markdown(node):
    """Keep paragraph boundaries, lists, headings and whitespace-sensitive code."""
    result = []

    def append(line):
        if line or (result and result[-1]):
            result.append(line)

    def emit(block):
        if block.tag == "table":
            append("")
            result.extend(_table(block))
            append("")
            return
        if block.tag == "pre":
            body = text(block).strip("\n")
            if body.strip():
                fence = "~" * max(3, 1 + max(map(len, re.findall("~+", body)), default=0))
                append("")
                result.extend([fence, *body.splitlines(), fence])
                append("")
            return
        if re.fullmatch("h[1-6]", block.tag):
            value = _label(block)
            if value:
                append("")
                append("#" * max(2, int(block.tag[1])) + " " + value)
                append("")
            return
        if block.tag == "nav" and block.has("sheet-tabs"):
            return
        if block.tag in ("ul", "ol"):
            for i, item in enumerate(block.walk("li"), 1):
                require(not list(item.walk("li")), "nested_list")
                append((f"{i}. " if block.tag == "ol" else "- ") + _label(item))
            append("")
            return
        pending = []

        def flush():
            for line in "".join(pending).splitlines():
                line = clean(line, empty=True)
                if line:
                    append(line)
            pending.clear()

        for child in block.children:
            if isinstance(child, Node) and child.tag in _BLOCK:
                flush()
                emit(child)
            else:
                pending.append(text(child))
        flush()
        if block.tag == "p":
            append("")

    emit(node)
    while result and not result[-1]:
        result.pop()
    require(result, "empty_document")
    return result


@dataclass
class Page:
    key: str
    kind: str
    title: str
    topic: str
    path: str
    anchor: str = ""
    status: str = "published"
    revision: int = 1
    updated_at: str = ""
    meta: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)

    def render(self):
        return ("\n".join(self.lines).strip() + "\n").encode()

    def manifest(self):
        raw = self.render()
        require(len(raw) < 1_048_576, "oversized_page")
        return {
            **{k: v for k, v in vars(self).items() if k != "lines"},
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }


def article(document):
    topic = identifier(document["topic"])
    title = clean(document["title"])
    stage = clean(document.get("stage") or "", empty=True)
    page = Page(
        key("doc", document["id"]),
        "doc",
        title,
        topic,
        route(document["href"]),
        revision=positive(document["revision"]),
        updated_at=updated(document["updated_at"]),
        meta={
            "stage": stage,
            "topic_title": clean(document["topicTitle"]),
            "testing_stage": clean(document.get("testing_stage") or "", empty=True),
        },
    )
    if "待确认" in stage or "待核对" in stage:
        page.status = "review"
    page.lines = ["# " + title, "", "栏目：" + page.meta["topic_title"]]
    if stage:
        page.lines.append("阶段：" + stage)
    content = parse(document["html"])
    page.lines += ["", *markdown(content)]
    return page, content


def static_page(path, main):
    topic = identifier(path.split("/")[1])
    title = clean(_label(main.one("h1")))
    page = Page(key("page", path), "page", title, topic, route(path))
    if topic == "sources":
        content = main.one("article")
        page.status = "review"
        page.lines = ["# " + title, "", "来源快照。现行要求请核对对应栏目中的最新条款。", ""]
        page.lines += markdown(content)
    else:
        page.lines = ["# " + title, ""]
        for section in main.walk("article"):
            page.lines += markdown(section)
            page.lines += [""]
        require(any(line for line in page.lines[1:]), "empty_document")
    return page


_STATUS = {"confirmed": "已确认", "review": "待确认", "unreviewed": "待核对"}


def feature(group, record, tests):
    status = group.get("product_status") or "unreviewed"
    require(status in _STATUS, "new_review_state")
    name = clean(record["name"])
    category = clean(group["name"])
    group_id = identifier(group["slug"])
    code = clean(record["code"])
    page = Page(
        key("feature", record["id"]),
        "feature",
        f"产品测试 · {category} · {name}",
        "testing",
        route(f"/testing/product/{group_id}/"),
        status=status,
        # Per-test revisions are independent. The content digest binds this entire page.
        revision=max(positive(t["revision"]) for t in tests),
        updated_at=max(updated(t["updated_at"]) for t in tests),
        meta={
            "group": category,
            "group_id": group_id,
            "name": name,
            "code": code,
            "row": positive(record["row"]),
            "scope": clean(record.get("source_scope") or "", empty=True),
            "tests": [],
        },
    )
    page.lines = [
        "# " + page.title,
        "",
        f"分类：{category}",
        f"功能：{code} {name}",
        "审核状态：" + _STATUS[status],
    ]
    if page.meta["scope"]:
        page.lines.append("适用范围：" + page.meta["scope"])
    for test in tests:
        require(test["feature_id"] == record["id"], "feature_changed")
        require(type(test["important"]) is bool)
        anchor = identifier(test["anchor"])
        seq = positive(test["seq"])
        title = clean(test["title"])
        criterion = clean(test["criterion"])
        page.lines.append("")
        start = len(page.lines) + 1
        page.lines += ["## " + title, "判定标准：" + criterion]
        if test["important"]:
            page.lines.append("重点测试项")
        page.lines.append("审核状态：" + _STATUS[status])
        page.meta["tests"].append(
            {
                "id": key("test", test["id"]),
                "seq": seq,
                "anchor": anchor,
                "title": title,
                "criterion": criterion,
                "important": test["important"],
                "status": status,
                "revision": test["revision"],
                "updated_at": test["updated_at"],
                "line_start": start,
                "line_end": len(page.lines),
            }
        )
    refs = record.get("references") or []
    if refs:
        page.lines += ["", "## 参考资料", ""]
        for ref in refs:
            label = _LINK.sub("〔链接见原文〕", clean(ref["label"]))
            note = _LINK.sub("〔链接见原文〕", clean(ref.get("note") or "", empty=True))
            page.lines.append("- " + label + (" · " + note if note else ""))
    return page


def chip(record):
    model = clean(record["model"])
    page = Page(
        key("chip", record["id"]),
        "chip",
        "芯片与方案 · " + model,
        "chips",
        "/library/chips/",
        anchor=identifier(record["id"]),
        meta={
            "model": model,
            "category": clean(record["category"]),
            "interface": clean(record["interface"], empty=True),
            "row": positive(record["sourceRow"]),
        },
    )
    page.lines = [
        "# " + page.title,
        "",
        "类别：" + page.meta["category"],
        "接口：" + (page.meta["interface"] or "未提供"),
    ]
    note = clean(record.get("note") or "", empty=True)
    if note:
        page.lines += ["", "## 使用提醒", "", _LINK.sub("〔链接见原文〕", note)]
    if record["manuals"]:
        page.lines += ["", "## 手册", ""]
    for item in record["manuals"]:
        status = item["status"]
        labels = {
            "ready": "来源站提供原件",
            "pending": "仅有文件名，未迁入",
            "mismatch": "型号不符，待核对",
        }
        require(status in labels, "new_manual_state")
        page.lines.append("- " + clean(item["name"]) + " · " + labels[status])
        if item.get("description"):
            page.lines.append("  " + _LINK.sub("〔链接见原文〕", clean(item["description"])))
    return page
